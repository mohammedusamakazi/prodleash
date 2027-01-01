"""Reading a failed job from GitHub, without GitHub."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from examples.pipeline_doctor.doctor import Diagnosis, Edit, examine
from examples.pipeline_doctor.github import (
    FILE_CHARS,
    GitHub,
    job_from,
    named_files,
    step_log,
    tail,
)  # fmt: skip
from examples.pipeline_doctor.real import UNSEEN, add_up, answer_for, load_real_builds, place, real_table
from examples.pipeline_doctor.source import Source, excerpt

WORKFLOW = """\
jobs:
  unit:
    name: tests
    environment: {name: production}
    steps:
      - uses: actions/checkout@v6
      - run: make test
"""
LOG = """\
\ufeff2026-12-31T06:00:01.1000000Z ##[group]Run actions/checkout@v6
2026-12-31T06:00:01.2000000Z from the checkout
2026-12-31T06:00:05.1000000Z ##[group]Run make test
2026-12-31T06:00:05.1000000Z env:
2026-12-31T06:00:05.1000000Z ##[endgroup]
2026-12-31T06:00:06.1000000Z \x1b[31m/home/runner/work/shop/shop/app/price.py:3: AssertionError\x1b[0m
2026-12-31T06:00:06.1000000Z API_TOKEN=abc123
2026-12-31T06:00:06.2000000Z ##[error]Process completed with exit code 2.
2026-12-31T06:00:06.3000000Z Cleaning up
"""
PRICE = "def price(a):\n    return a\n\n\ndef other(a):\n    return a\n"
STEPS = [
    {"name": "Checkout", "conclusion": "success"},
    {"name": "Run make test", "conclusion": "failure",
     "started_at": "2026-12-31T06:00:05Z", "completed_at": "2026-12-31T06:00:06Z"},
]  # fmt: skip


def github(requests: list[httpx.Request] | None = None) -> GitHub:
    job = {"id": 7, "name": "tests", "conclusion": "failure", "html_url": "https://x/7", "steps": STEPS}
    run = {
        "head_sha": "c0ffee", "path": ".github/workflows/ci.yml@main", "run_attempt": 1, "name": "ci",
        "workflow_id": 5,
    }  # fmt: skip
    files = {".github/workflows/ci.yml": WORKFLOW, "app/price.py": PRICE}
    answers = {
        "/actions/runs": {"workflow_runs": [{"id": 1}]},
        "/actions/runs/1": run,
        "/actions/runs/1/jobs": {"jobs": [job, {**job, "id": 8, "conclusion": "success"}]},
        "/git/trees/c0ffee": {"tree": [{"path": p, "type": "blob", "size": 50} for p in files]},
        "/actions/workflows/5/runs": {
            "workflow_runs": [{"id": 2, "run_attempt": 2}, {"id": 3, "run_attempt": 1}]
        },
        "/actions/runs/2/attempts/1/jobs": {"jobs": [job]},
    }

    def answer(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        path = request.url.path.removeprefix("/repos/o/shop")
        if path == "/actions/jobs/7/logs":
            return httpx.Response(200, text=LOG)
        if path.startswith("/contents/"):
            assert request.url.params["ref"] == "c0ffee"
            return httpx.Response(200, text=files[path.removeprefix("/contents/")])
        return httpx.Response(200, json=answers[path])

    return GitHub("o/shop", httpx.Client(base_url="https://api.test", transport=httpx.MockTransport(answer)))


def test_a_failed_job_is_read_without_writing_anything() -> None:
    requests: list[httpx.Request] = []
    source = github(requests)
    (job,) = source.failed_jobs(source.newest_failed_run())
    assert job.run.log.splitlines() == [
        "$ make test",
        "/home/runner/work/shop/shop/app/price.py:3: AssertionError",
        "API_TOKEN=[removed]",
        "##[error]Process completed with exit code 2.",
    ]
    assert set(job.run.files) == {".github/workflows/ci.yml", "app/price.py"}
    assert job.run.job.environment == "production"
    assert job.run.job.steps == ("uses: actions/checkout@v6", "make test")
    assert job.run.recent_flaky_failures == 1
    assert job.title == "ci / tests / Run make test"
    assert {request.method for request in requests} == {"GET"}


class Says:
    def __init__(self, find: str) -> None:
        self.find = find

    def diagnose(self, system: str, prompt: str) -> Diagnosis:
        edit = Edit(path="app/price.py", find=self.find, replace="def price(a):\n    return max(a, 0)")
        line = "/home/runner/work/shop/shop/app/price.py:3: AssertionError"
        return Diagnosis(cause="real_bug", evidence=[line], explanation="", action="fix", edits=[edit])


def test_an_edit_must_also_fit_the_whole_file() -> None:
    (job,) = github().failed_jobs(1)
    find = "def price(a):\n    return a"
    assert examine(job.run, Says(find), source=job.source).decision
    twice = Source(["app/price.py"], lambda _: PRICE + "\n" + PRICE)
    result = examine(job.run, Says(find), source=twice)
    assert "more than one place" in result.stopped and result.decision is None


def test_a_log_without_error_marks_is_kept() -> None:
    assert step_log("2026-12-31T06:00:05.1Z one\ntwo", None) == "one\ntwo"


def test_the_end_of_a_long_log_is_kept() -> None:
    assert tail("first line\nsecond\nthird", 8) == "third"


def test_files_are_found_from_any_folder() -> None:
    known = {"app/a.py", "web/src/b.ts", "x/src/c.ts", "y/src/c.ts"}
    log = "/home/runner/work/r/r/app/a.py:12: bad\nsrc/b.ts:3:1 bad\nsrc/c.ts:1 unclear\n/etc/passwd"
    assert named_files(log, known) == {"web/src/b.ts": [3], "app/a.py": [12]}


def test_a_long_file_is_cut_to_the_place_in_question() -> None:
    text = "".join(f"line {n}\n" for n in range(1, 2001))
    part = excerpt(text, [1000], FILE_CHARS)
    assert "line 1000\n" in part and part in text and len(part) < 1000
    assert excerpt(text, [10**9], FILE_CHARS).endswith("line 2000\n")
    assert excerpt("x" * 10000, [1], FILE_CHARS) == ""


@pytest.mark.parametrize("workflow", ["", "jobs: {other: {steps: []}}", "{not yaml"])
def test_an_unknown_job_has_no_steps(workflow: str) -> None:
    assert job_from(workflow, "tests").steps == ()


def test_a_matrix_job_is_recognised() -> None:
    assert job_from("jobs: {test: {steps: [{run: make}]}}", "test (3.12)").steps == ("make",)
    named = "jobs: {t: {name: 'on ${{ matrix.os }}', steps: [{run: make}]}}"
    assert job_from(named, "on linux").steps == ("make",)


@pytest.mark.parametrize("repo", ["shop", "o/shop/../other", "o/shop?x=1"])
def test_only_a_repository_name_is_accepted(repo: str) -> None:
    with pytest.raises(ValueError, match="OWNER/NAME"):
        GitHub(repo)


def test_real_builds_are_scored_by_the_file_that_repaired_them() -> None:
    builds = load_real_builds()
    assert len({build.id for build in builds}) == len(builds) == 28
    (job,) = github().failed_jobs(1)
    result = examine(job.run, Says("def price(a):\n    return a"), source=job.source)
    right = builds[0].model_copy(update={"repaired_files": ("app/price.py",)})
    assert place(right, result) == "right file"
    assert place(builds[0], result) == "another file"
    table = real_table([answer_for(right, result), answer_for(builds[0], result)], "nobody")
    assert "Proposed a change to another file" in table and "1 of 2" in table


def test_answers_from_several_machines_are_added_up(tmp_path: Path) -> None:
    (job,) = github().failed_jobs(1)
    result = examine(job.run, Says("def price(a):\n    return a"), source=job.source)
    lines = [answer_for(build, result).line() for build in load_real_builds(UNSEEN)]
    (tmp_path / "1.jsonl").write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not one for each build"):
        add_up(tmp_path, "nobody")
    (tmp_path / "2.jsonl").write_text("\n".join(lines[3:]) + "\n", encoding="utf-8")
    assert f"of {len(lines)}" in add_up(tmp_path, "nobody")


def test_unseen_builds_come_from_other_repositories() -> None:
    known, unseen = load_real_builds(), load_real_builds(UNSEEN)
    assert not {b.repo for b in known} & {b.repo for b in unseen}
    assert len({b.id for b in [*known, *unseen]}) == len(known) + len(unseen)
