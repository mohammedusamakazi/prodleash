"""Impact of re-running a pipeline job or opening a pull request."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from prodleash.analyze.findings import Finding, by_use, unknowns
from prodleash.change import Facts, OpenPullRequest, RerunJob
from prodleash.impact import Impact

PUBLISHES = re.compile(r"\b(twine upload|npm publish|cargo publish|gem push|gh release|docker push|mvn deploy)\b")
MIGRATES = re.compile(r"\b(alembic|flyway|liquibase|migrate|migration|db push)\b", re.I)
DEPLOYS = re.compile(r"\b(deploy|terraform apply|kubectl|helm (upgrade|install)|argocd)\b", re.I)

TEST_PATH = re.compile(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_[^/]+$|[._](test|spec)\.[a-z]+$|_test\.go$")
WORKFLOW_PATH = re.compile(r"(^|/)(\.github/workflows/|\.gitlab-ci|Jenkinsfile|azure-pipelines)")
SKIPS = re.compile(r"mark\.(skip|xfail)|\b(it|test|describe)\.skip\b|\bxit\(|@(Disabled|Ignore)\b|\bt\.Skip\(|unittest\.skip")
CHECKS = re.compile(r"\b(def test_|assert|expect\(|it\(|func Test|@Test)")
THRESHOLD = re.compile(r"(fail_under|cov-fail-under|coverageThreshold|min_?coverage|branches|lines)\W+(\d+)", re.I)
IGNORES_FAILURE = re.compile(r"continue-on-error:\s*true|allow_failure:\s*true|\|\|\s*true\b|exit-code:\s*\"?0")
GATE = re.compile(r"trivy|gitleaks|codeql|snyk|semgrep|checkov|cosign verify|\b(test|pytest|lint|mypy|tsc)\b", re.I)
GRANTS = re.compile(r"write-all|^\s*[a-z-]+:\s*write\b")
UNTRUSTED = re.compile(r"pull_request_target|workflow_run")


def findings(change: RerunJob | OpenPullRequest, facts: Facts) -> list[Finding]:
    found = list(_rerun(change.job, facts) if isinstance(change, RerunJob) else _pull_request(change.files))
    return [*found, *unknowns(facts)]


def _rerun(job: dict[str, Any], facts: Facts) -> Iterator[Finding]:
    name = f"job {job.get('name', '?')}"
    steps = "\n".join(map(str, job.get("steps") or []))
    if PUBLISHES.search(steps):
        yield Finding(Impact.I3, f"{name}: publishes something that cannot be taken back")
    if MIGRATES.search(steps):
        yield Finding(Impact.I3, f"{name}: runs a database migration, which may not be safe to repeat")
    if job.get("environment") or DEPLOYS.search(steps):
        yield by_use(facts, f"{name} acts on a live environment")
    elif not steps:
        yield Finding(Impact.I3, f"{name}: what it does is not known")
    else:
        yield Finding(Impact.I0, f"{name}: runs checks and touches nothing live")


def _pull_request(files: tuple[dict[str, Any], ...]) -> Iterator[Finding]:
    yield Finding(Impact.I0, "a pull request changes nothing until a person merges it")
    for item in files:
        path, diff = str(item.get("path", "")), str(item.get("diff", "")).splitlines()
        added = [line[1:] for line in diff if line.startswith("+")]
        removed = [line[1:] for line in diff if line.startswith("-")]
        yield from _weakened_checks(path, item.get("status"), added, removed)
        if WORKFLOW_PATH.search(path):
            yield from _workflow(path, added, removed)


def _count(pattern: re.Pattern[str], lines: list[str]) -> int:
    return sum(bool(pattern.search(line)) for line in lines)


def _weakened_checks(path: str, status: Any, added: list[str], removed: list[str]) -> Iterator[Finding]:
    if TEST_PATH.search(path):
        if status == "deleted" or _count(CHECKS, removed) > _count(CHECKS, added):
            yield Finding(Impact.I4, f"{path}: removes a test or an assertion")
        if _count(SKIPS, added) > _count(SKIPS, removed):
            yield Finding(Impact.I4, f"{path}: skips a test")
    old = {m[1]: int(m[2]) for line in removed for m in THRESHOLD.finditer(line)}
    new = {m[1]: int(m[2]) for line in added for m in THRESHOLD.finditer(line)}
    if any(new.get(key, 0) < value for key, value in old.items()):
        yield Finding(Impact.I4, f"{path}: lowers a quality threshold")


def _workflow(path: str, added: list[str], removed: list[str]) -> Iterator[Finding]:
    if _count(IGNORES_FAILURE, added) > _count(IGNORES_FAILURE, removed):
        yield Finding(Impact.I4, f"{path}: a failing step would no longer fail the build")
    if _count(GATE, removed) > _count(GATE, added):
        yield Finding(Impact.I4, f"{path}: removes a test or security check")
    if _count(GRANTS, added) > _count(GRANTS, removed):
        yield Finding(Impact.I3, f"{path}: gives the workflow more permissions")
    if _count(UNTRUSTED, added) > _count(UNTRUSTED, removed):
        yield Finding(Impact.I3, f"{path}: may run untrusted code with access to secrets")
