"""Reads a failed job from GitHub Actions. It only reads. The model sees a log and some files.

The log is the failed step's, without time stamps. The files are the workflow and the ones that the log names,
at the commit that failed. Long files are cut to the lines around the place that the log names.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import yaml

from examples.pipeline_doctor.builds import Job, Run
from examples.pipeline_doctor.doctor import Model, Result, examine
from prodleash.redact import redact

LOG_CHARS = 6000
FILE_CHARS = 8000  # all files together
MAX_FILES = 4
AROUND = 25  # lines shown before and after a place that the log names
MAX_FILE_BYTES = 200_000

STAMP = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.\d+Z ?")
COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
NAMED = re.compile(r"([\w./-]*[\w-]\.[A-Za-z]\w*|[\w./-]*(?:Dockerfile|Makefile))(?::(\d+))?")


@dataclass(frozen=True)
class FailedJob:
    run: Run
    title: str
    url: str
    commit: str
    full_files: dict[str, str]  # the model sees parts of these


def examine_job(job: FailedJob, model: Model) -> Result:
    result = examine(job.run, model)
    for edit in result.diagnosis.edits if result.diagnosis and result.files_after else []:
        # It was unique in the part that the model saw. In the whole file it may not be.
        if job.full_files[edit.path].count(edit.find) != 1:
            return Result(result.diagnosis, stopped=f"the fix fits more than one place in {edit.path}")
    return result


class GitHub:
    def __init__(self, repo: str, http: httpx.Client | None = None) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError("a repository is written as OWNER/NAME")
        self._root = f"/repos/{repo}"
        token = os.environ.get("GITHUB_TOKEN", "")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        # httpx drops the token when GitHub redirects a log download to another host.
        self._http = http or httpx.Client(
            base_url="https://api.github.com", headers=headers, timeout=60, follow_redirects=True
        )

    def _get(self, path: str, **params: Any) -> Any:
        response = self._http.get(self._root + path, params=params)
        response.raise_for_status()
        return response.json()

    def newest_failed_run(self) -> int:
        runs = self._get("/actions/runs", status="failure", per_page=1)["workflow_runs"]
        if not runs:
            raise ValueError("this repository has no failed runs")
        return int(runs[0]["id"])

    def failed_jobs(self, run_id: int) -> list[FailedJob]:
        run = self._get(f"/actions/runs/{run_id}")
        jobs = self._get(f"/actions/runs/{run_id}/jobs", per_page=100)["jobs"]
        return [self._read(run, job) for job in jobs if job["conclusion"] == "failure"]

    def _read(self, run: dict[str, Any], job: dict[str, Any]) -> FailedJob:
        response = self._http.get(f"{self._root}/actions/jobs/{job['id']}/logs")
        response.raise_for_status()
        failed = [step for step in job["steps"] if step["conclusion"] == "failure"]
        log = tail(redact(step_log(response.text, failed[0] if failed else None)))
        commit, workflow = run["head_sha"], run["path"].partition("@")[0]
        tree = self._get(f"/git/trees/{commit}", recursive="1")["tree"]
        known = {item["path"] for item in tree if item["type"] == "blob" and item["size"] <= MAX_FILE_BYTES}
        places = named_files(log, known)
        full = {path: self._file(path, commit) for path in [workflow, *places] if path in known}
        step = failed[0]["name"] if failed else ""
        shown, left = {}, FILE_CHARS
        for path, text in list(full.items())[:MAX_FILES]:
            lines = places.get(path) or [_line_of(text, step)]
            part = excerpt(text, lines, left)
            if part:
                shown[path], left = part, left - len(part)
        return FailedJob(
            run=Run(
                job=job_from(full.get(workflow, ""), job["name"]),
                attempt=run["run_attempt"],
                recent_flaky_failures=self._flaky(run, job["name"]),
                log=log,
                files=shown,
            ),
            title=f"{run['name']} / {job['name']} / {step or 'no failed step'}",
            url=job["html_url"],
            commit=commit,
            full_files={path: full[path] for path in shown},
        )

    def _file(self, path: str, commit: str) -> str:
        headers = {"Accept": "application/vnd.github.raw+json"}
        response = self._http.get(
            f"{self._root}/contents/{quote(path)}", params={"ref": commit}, headers=headers
        )
        response.raise_for_status()
        return response.content.decode("utf-8", errors="replace")

    def _flaky(self, run: dict[str, Any], job: str) -> int:
        """How often in the last 30 days this job failed first, and passed unchanged when it was run again."""
        since = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
        runs = self._get(
            f"/actions/workflows/{run['workflow_id']}/runs",
            status="success", created=f">={since}", per_page=100,
        )["workflow_runs"]  # fmt: skip
        again = [r for r in runs if r["run_attempt"] > 1][:20]
        return sum(
            any(
                first["name"] == job and first["conclusion"] == "failure"
                for first in self._get(f"/actions/runs/{r['id']}/attempts/1/jobs", per_page=100)["jobs"]
            )
            for r in again
        )


def step_log(text: str, step: dict[str, Any] | None) -> str:
    """The lines that were written while the step ran. GitHub gives its times in whole seconds."""
    kept: list[str] = []
    inside = step is None
    for line in text.splitlines():
        if stamp := STAMP.match(line):
            if step:
                inside = step["started_at"][:19] <= stamp[1] <= step["completed_at"][:19]
            line = line[stamp.end() :]
        if inside:
            kept.append(COLOUR.sub("", line).rstrip())
    return "\n".join(_without_headers(_only_the_failure(kept)))


def _only_the_failure(lines: list[str]) -> list[str]:
    """Steps that ran in the same second are in the window too. A failed command ends with an error mark."""
    errors = [n for n, line in enumerate(lines) if line.startswith("##[error]")]
    if not errors:
        return lines
    starts = [n for n, line in enumerate(lines[: errors[0]]) if line.startswith("##[group]Run ")]
    return lines[starts[-1] if starts else 0 : errors[-1] + 1]


def _without_headers(lines: list[str]) -> list[str]:
    """Without the block that repeats the command and its environment before every step."""
    out, skipping = [], False
    for line in lines:
        if line.startswith("##[group]Run "):
            skipping = True
            out.append("$ " + line.removeprefix("##[group]Run "))
        elif skipping:
            skipping = line != "##[endgroup]"
        elif not line.startswith(("##[group]", "##[endgroup]")):
            out.append(line)
    return out


def tail(log: str, limit: int = LOG_CHARS) -> str:
    return log if len(log) <= limit else log[-limit:].partition("\n")[2]


def named_files(log: str, known: set[str]) -> dict[str, list[int]]:
    """Files of the repository that the log names, the last one first, with the lines it points at."""
    found: dict[str, list[int]] = {}
    for line in reversed(log.splitlines()):
        for name, number in NAMED.findall(line):
            path = _in_repository(name, known)
            if path:
                found.setdefault(path, [])
                if number:
                    found[path].append(int(number))
    return found


def _in_repository(name: str, known: set[str]) -> str | None:
    """Logs write a path from the root of the build machine, of the repository, or of a folder inside it."""
    parts = [p for p in name.split("/") if p not in ("", ".")]
    for start in range(len(parts)):
        if (path := "/".join(parts[start:])) in known:
            return path
    inside = [path for path in known if len(parts) > 1 and path.endswith("/" + "/".join(parts))]
    return inside[0] if len(inside) == 1 else None


def excerpt(text: str, around: list[int], limit: int) -> str:
    """The whole file if it fits, otherwise the lines around the places in question, or nothing."""
    if len(text) <= limit // 2:
        return text
    lines = text.splitlines(keepends=True)
    middle = min(max(around[0] if around else 1, 1), len(lines))
    part = "".join(lines[max(0, middle - 1 - AROUND) : middle + AROUND])
    return part if len(part) <= limit else ""


def _line_of(text: str, step: str) -> int:
    found = [n for n, line in enumerate(text.splitlines(), 1) if step and step in line]
    return found[0] if found else 1


def job_from(workflow: str, name: str) -> Job:
    """The job as the workflow file describes it. Without a match, its steps stay unknown."""
    try:
        jobs = (yaml.safe_load(workflow) or {}).get("jobs") or {}
    except yaml.YAMLError:
        jobs = {}
    for key, job in jobs.items():
        title = re.sub(r"\$\{\{.*?\}\}", "\0", str(job.get("name") or key))
        pattern = ".*".join(re.escape(part) for part in title.split("\0"))
        if re.fullmatch(rf"{pattern}( \(.*\))?", name):  # a matrix adds its values in brackets
            steps = [str(s.get("run") or f"uses: {s.get('uses')}") for s in job.get("steps") or []]
            where = job.get("environment")
            environment = where.get("name") if isinstance(where, dict) else where
            return Job(name=name, steps=tuple(steps), environment=environment)
    return Job(name=name, steps=())
