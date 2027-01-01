"""Impact of re-running a pipeline job or opening a pull request."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from prodleash.analyze.contents import ALERT, DESTRUCTIVE_COMMAND
from prodleash.analyze.findings import Finding, by_use, data_loss, unknowns
from prodleash.change import Facts, OpenPullRequest, RerunJob
from prodleash.impact import Impact

PUBLISHES = re.compile(
    r"\b(twine upload|npm publish|cargo publish|gem push|gh release|docker push|mvn deploy)\b"
)
MIGRATES = re.compile(r"\b(alembic|flyway|liquibase|migrate|migration|db push)\b", re.I)
DEPLOYS = re.compile(r"\b(deploy|terraform apply|kubectl|helm (upgrade|install)|argocd)\b", re.I)

# One plain command per line, with a whole word that names a check. `make` and scripts run whatever their
# target says, so they get no extra arguments. No shell syntax: ; & | < > ` $ or a line continuation.
_NAMES = r"(tests?|unit|unit-tests?|lint|build|typecheck|check|vet)"
CHECK_COMMAND = re.compile(
    rf"(make|npm run|npm|yarn|pnpm|go|cargo) {_NAMES}"
    r"|(npx |poetry run |uv run |python -m )?(pytest|ruff check|mypy|eslint|tsc|vitest run|jest)( [\w./=:*-]+)*"
    r"|go (test|vet)( [\w./=-]+)*"
)
SETUP_COMMAND = re.compile(
    r"npm ci|(npm|yarn|pnpm) audit|pip-audit|go mod download|pip install -r [\w./-]+|actions/(checkout|setup-[a-z]+)@[\w.]+"
)

TEST_PATH = re.compile(
    r"(^|/)(tests?|spec|__tests__|__snapshots__)/|(^|/)(test_[^/]+|conftest\.py)$|[._](test|spec)\.[a-z]+$|_test\.go$|\.snap$"
)
WORKFLOW_PATH = re.compile(
    r"(^|/)(\.github/(workflows|actions)/|\.gitlab-ci|Jenkinsfile|azure-pipelines|bitbucket-pipelines|cloudbuild"
    r"|\.(circleci|buildkite)/|\.(travis|drone)\.yml$|action\.ya?ml$)"
)
SKIPS = re.compile(
    r"mark\.(skip|xfail)|\b(it|test|describe)\.(skip|todo|only)\b|\bxit\(|@(Disabled|Ignore)\b|\bt\.Skip(Now|f)?\("
    r"|unittest\.skip|\bskipTest\(|\bpytest\.(skip|xfail|importorskip)\(|__test__\s*=\s*False|\bcollect_ignore"
)
CHECKS = re.compile(r"\b(def test_|assert|expect\(|it\(|func Test|@Test)")
ASSERTS = re.compile(r"\bassert|expect\(")
THRESHOLD = re.compile(
    r"(fail_under|cov-fail-under|coverageThreshold|min_?coverage|branches|lines)\W+(\d+(?:\.\d+)?)", re.I
)
DESELECTS = re.compile(
    r"-k\s+[\"']?not\b|--ignore|--deselect|--exclude|-m\s+[\"']?not\b|testPathIgnorePatterns|passWithNoTests|skipTests|maven\.test\.skip"
)
DISABLES_JOB = re.compile(r"^\s*(-\s*)?if:\s*(\$\{\{\s*)?false\b")
PINNED = re.compile(r"^\s*(?:-\s*)?uses:\s*([\w./-]+)@([0-9a-f]{40})\b")
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*([\w./-]+)@")
NEXT = re.compile(r"^\s*(?:-\s*)?uses:\s*([\w./-]+)@v(\d+)\s*$")
BUILD_FILE = re.compile(
    r"(^|/)((GNUm|M|m)akefile|package\.json|tox\.ini|noxfile\.py|Taskfile\.ya?ml|[jJ]ustfile|Rakefile|pom\.xml)$"
    r"|\.(mk|sh|bash|gradle|gradle\.kts)$"
)
# Files that only hold settings of checks, and files where such settings stand among others.
CHECK_SETTINGS = re.compile(
    r"(^|/)(pytest\.ini|tox\.ini|noxfile\.py|\.coveragerc|mypy\.ini|\.?ruff\.toml|\.flake8|\.pylintrc|\.pre-commit-config\.yaml"
    r"|\.trivyignore[^/]*|\.gitleaks(ignore|\.toml)|\.golangci\.ya?ml|\.eslint[^/]*|eslint\.config\.\w+|tsconfig[^/]*\.json"
    r"|(jest|vitest|playwright|cypress)\.config\.\w+|dependabot\.ya?ml|renovate\.json5?|\.renovaterc[^/]*|sonar-project\.properties|codecov\.ya?ml|\.codecov\.ya?ml)$"
)
# Files that hold the limits a check compares with, or the examples it is measured on.
LIMITS_FILE = re.compile(
    r"(^|/)([\w.-]*[_.-])?(gates?|thresholds?|baselines?|budgets?|slos?)\.(ya?ml|json|toml|ini|cfg)$", re.I
)
EXAMPLES_FILE = re.compile(r"(^|/)(evals?|evaluations?|benchmarks?)/.*\.(ya?ml|jsonl?|toml|csv)$", re.I)
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")
AT_LEAST = re.compile(r"\b(min|minimum|at_least|floor)\b|(^|[\s\"'_-])min_", re.I)
AT_MOST = re.compile(r"\b(max|maximum|at_most|ceiling)\b|(^|[\s\"'_-])max_", re.I)
MIXED_SETTINGS = re.compile(r"(^|/)(pyproject\.toml|setup\.cfg|package\.json)$")
# Lines in those mixed files that plainly are not about checks: a version, a dependency, a description.
PLAIN = re.compile(
    r"[\[\]{}(),]*"
    r"|(name|version|description|authors?|license|readme|requires-python|keywords|dependencies)\s*=.*"
    r"|\"(name|version|description|author|license|homepage)\": \"[^\"]*\",?"
    r"|\"(dependencies|devDependencies|peerDependencies)\": \{"
    r"|\"[\w.@/-]+\": \"[\^~]?\d[\w.-]*\",?"
    r"|\"?[\w.-]+(\[[\w,-]+\])?\s*(==|>=|<=|~=|<|>)[\w.,<>=~! *-]*\"?,?"
)
VERSION = re.compile(r"(==|>=|~=|@|: \"[\^~]?)\d[\w.-]*")
SUPPRESSES = re.compile(
    r"pragma: no cover|#\s*noqa|type:\s*ignore|eslint-disable|@ts-(ignore|nocheck|expect-error)|#\s*nosec|istanbul ignore|PYTEST_CURRENT_TEST|JEST_WORKER_ID|sys\.modules|//\s*nolint|(trivy|gitleaks):\s*(ignore|allow)"
)
ROOT_USER = re.compile(r"^\s*USER\s+(root|0)\b", re.I)
REVIEW_RULES = re.compile(r"(^|/)(CODEOWNERS|\.github/(settings|rulesets?)[^/]*)")
IGNORES_FAILURE = re.compile(
    r"continue-on-error:\s*true|allow_failure:\s*true|(\|\||;)\s*(true\b|:(?=\W|$)|exit 0\b)|exit-code:\s*\"?0"
)
GATE = re.compile(
    r"trivy|gitleaks|codeql|snyk|semgrep|checkov|cosign verify|\b(test|pytest|lint|mypy|tsc)\b", re.I
)
IGNORE_LIST = re.compile(r"(^|/)(\.trivyignore[^/]*|\.gitleaksignore|\.snyk)$")
NARROWS_TRIGGER = re.compile(r"^\s*(paths|paths-ignore|branches|branches-ignore|types):")
TIME_LIMIT = re.compile(r"^\s*timeout-minutes:\s*\d+\s*$")
APPLIES = re.compile(r"\b(terraform|tofu|terragrunt)\s.*\b(apply|destroy)\b|\bpulumi (up|destroy)\b", re.I)
SIGN_IN = re.compile(
    r"(login|auth|permission|role|scope|admin|token|signature|csrf)\w*_?required|(require|check|verify|ensure|validate)\w*"
    r"(login|auth|permission|role|scope|admin|token|signature|csrf|jwt|user)|is_?authenticated|construct_event|authenticate\(|authorize\(",
    re.I,
)
NO_VERIFY = re.compile(
    r"verify\s*=\s*False|rejectUnauthorized:\s*false|InsecureSkipVerify:\s*true|CERT_NONE", re.I
)
OPENS_UP = re.compile(
    r"allow_?origins?\W.*[\"']\*[\"']|Access-Control-Allow-Origin\W+\*|secure\s*[=:]\s*false|httponly\s*[=:]\s*false"
    r"|\bmd5\b|DEBUG\s*=\s*True|csrf_exempt|permit_?all|allow_?any|\b(eval|exec)\(|\b(curl|wget)\b.*\|\s*(ba|z)?sh\b|git\+(https|ssh)://",
    re.I,
)
# Files that describe infrastructure. Only lines that are plainly about size, version or text are harmless.
INFRASTRUCTURE = re.compile(
    r"\.(tf|tfvars|hcl|bicep)$|(^|/)(deploy|deployment|infra\w*|k8s|kubernetes|helm|charts?|manifests|ops|monitoring"
    r"|terraform|config|environments?|argocd|gitops)/.*\.(ya?ml|json|toml|conf|env|properties|tpl)$"
    r"|(^|/)((docker-)?compose[^/]*\.ya?ml|values[^/]*\.ya?ml|nginx[^/]*\.conf|\.env[^/]*)$"
)
HARMLESS_LINE = re.compile(
    r"\s*(#.*|-?\s*(replicas|replicaCount|memory|cpu|minReplicas|maxReplicas|desired_(count|size|capacity)|memory_size|timeoutSeconds"
    r"|periodSeconds|page_?size|log_?level|description|tag)\s*[:=]\s*[\"']?[\w. -]*[\"']?,?)?",
    re.I,
)
KEPT_FOR = re.compile(r"(backup_retention\w*|retention\w*|deletion_protection)\W+(\w+)", re.I)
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
    if DESTRUCTIVE_COMMAND.search(steps) and (loss := data_loss(facts, f"{name} runs a destructive command")):
        yield loss
    if APPLIES.search(steps):
        yield Finding(
            Impact.I3, f"{name}: applies infrastructure code, and what it would change now is not known"
        )
    if MIGRATES.search(steps):
        yield Finding(Impact.I3, f"{name}: runs a database migration, which may not be safe to repeat")
    if (job.get("environment") or DEPLOYS.search(steps)) and not all(
        DEPLOYS.search(str(step)) or _is_check(str(step)) for step in job["steps"]
    ):
        yield Finding(Impact.I3, f"{name}: what it does to a live environment cannot be seen from its steps")
    if job.get("environment") or DEPLOYS.search(steps):
        yield by_use(facts, f"{name} acts on a live environment")
    elif not steps or not all(_is_check(str(step)) for step in job["steps"]):
        yield Finding(Impact.I3, f"{name}: what it does cannot be seen from its steps")
    else:
        yield Finding(Impact.I0, f"{name}: runs checks and touches nothing live")


def _is_check(step: str) -> bool:
    lines = [line.strip() for line in step.splitlines() if line.strip()]
    return bool(lines) and all(CHECK_COMMAND.fullmatch(x) or SETUP_COMMAND.fullmatch(x) for x in lines)


def _pull_request(files: tuple[dict[str, Any], ...]) -> Iterator[Finding]:
    yield Finding(Impact.I0, "a pull request changes nothing until a person merges it")
    for item in files:
        path, diff = str(item.get("path", "")), str(item.get("diff", "")).splitlines()
        previous = item.get("previous_path")
        if previous and _guards_quality(previous) and not _guards_quality(path):
            yield Finding(Impact.I4, f"{previous}: a check is moved to where it no longer runs")
        if _guards_quality(path) and (item.get("status") == "deleted" or not diff):
            gone = item.get("status") == "deleted"
            yield Finding(
                Impact.I4 if gone else Impact.I3,
                f"{path}: {'removes a check' if gone else 'the change to a check cannot be seen'}",
            )
        added = [line[1:] for line in diff if line.startswith("+")]
        removed = [line[1:] for line in diff if line.startswith("-")]
        yield from _weakened_checks(path, item.get("status"), added, removed)
        if TEST_PATH.search(path) and (item.get("status") != "added" or "conftest" in path):
            # Too many ways to switch a test off from inside: an early return, a hook, a second test of that name.
            yield Finding(Impact.I3, f"{path}: changes how existing tests behave")
        if WORKFLOW_PATH.search(path):
            yield from _workflow(path, added, removed)
        if BUILD_FILE.search(path) and _count(GATE, removed) > _count(GATE, added):
            yield Finding(Impact.I4, f"{path}: removes a command that runs tests or checks")
        yield from _check_settings(path, diff, added, removed)
        if (LIMITS_FILE.search(path) or EXAMPLES_FILE.search(path)) and item.get("status") != "added":
            yield from _limits(path, added, removed)
        if _count(SUPPRESSES, added) > _count(SUPPRESSES, removed):
            yield Finding(Impact.I3, f"{path}: switches a check off for some lines")
        if _count(OPENS_UP, added) > _count(OPENS_UP, removed):
            yield Finding(Impact.I3, f"{path}: loosens a security setting")
        yield from _infrastructure(path, added, removed)
        if IGNORE_LIST.search(path) and any(x.strip() and not x.strip().startswith("#") for x in added):
            yield Finding(Impact.I4, f"{path}: a security scan ignores a finding")
        if _count(SIGN_IN, removed) > _count(SIGN_IN, added) or _count(NO_VERIFY, added):
            yield Finding(Impact.I3, f"{path}: may remove a check on who is asking")
        if "Dockerfile" in path and _count(ROOT_USER, added):
            yield Finding(Impact.I3, f"{path}: runs the service as root")
        if REVIEW_RULES.search(path) and (added or removed):
            yield Finding(Impact.I4 if removed else Impact.I3, f"{path}: changes who must review")


def _infrastructure(path: str, added: list[str], removed: list[str]) -> Iterator[Finding]:
    """Code that becomes live settings once it is merged."""
    if set(ALERT.findall("\n".join(removed))) - set(ALERT.findall("\n".join(added))):
        yield Finding(Impact.I4, f"{path}: removes an alert")
    if not INFRASTRUCTURE.search(path):
        return
    old = {m[1]: m[2] for line in removed for m in KEPT_FOR.finditer(line)}
    new = {m[1]: m[2] for line in added for m in KEPT_FOR.finditer(line)}
    for key, value in old.items():
        now = new.get(key, "0")
        if value == "true" != now or (value.isdigit() and (not now.isdigit() or int(now) < int(value))):
            yield Finding(Impact.I4, f"{path}: weakens {key}")
    if not all(HARMLESS_LINE.fullmatch(line) for line in [*added, *removed]):
        yield Finding(Impact.I3, f"{path}: changes infrastructure in a way that no rule recognises")


GUARDS = (
    TEST_PATH,
    WORKFLOW_PATH,
    REVIEW_RULES,
    BUILD_FILE,
    CHECK_SETTINGS,
    MIXED_SETTINGS,
    LIMITS_FILE,
    EXAMPLES_FILE,
)


def _guards_quality(path: str) -> bool:
    return any(p.search(path) for p in GUARDS)


def _count(pattern: re.Pattern[str], lines: list[str]) -> int:
    return sum(bool(pattern.search(line)) for line in lines)


def _weakened_checks(path: str, status: Any, added: list[str], removed: list[str]) -> Iterator[Finding]:
    if TEST_PATH.search(path):
        if status == "deleted" or _count(CHECKS, removed) > _count(CHECKS, added):
            yield Finding(Impact.I4, f"{path}: removes a test or an assertion")
        elif {x.strip() for x in removed if ASSERTS.search(x)} - {x.strip() for x in added}:
            yield Finding(Impact.I4, f"{path}: changes what an existing test expects")
        if _count(SKIPS, added) > _count(SKIPS, removed):
            yield Finding(Impact.I4, f"{path}: skips a test")
    old = {m[1]: float(m[2]) for line in removed for m in THRESHOLD.finditer(line)}
    new = {m[1]: float(m[2]) for line in added for m in THRESHOLD.finditer(line)}
    if any(new.get(key, 0) < value for key, value in old.items()):
        yield Finding(Impact.I4, f"{path}: lowers a quality threshold")


def _check_settings(path: str, diff: list[str], added: list[str], removed: list[str]) -> Iterator[Finding]:
    """How checks are run. A known way to weaken them is I4; a change that no rule recognises is I3."""
    mixed, settings = MIXED_SETTINGS.search(path), CHECK_SETTINGS.search(path)
    if not (mixed or settings or BUILD_FILE.search(path)):
        return
    if _count(IGNORES_FAILURE, added) > _count(IGNORES_FAILURE, removed):
        yield Finding(Impact.I4, f"{path}: a failing check would no longer fail the build")
    if _count(DESELECTS, added) > _count(DESELECTS, removed):
        yield Finding(Impact.I4, f"{path}: leaves some tests out")
    if mixed or settings:
        # A threshold that is only given another number is judged by _weakened_checks.
        numbers = {re.sub(r"\d+", "0", x) for x in removed if THRESHOLD.search(x)}
        changed = [x.strip() for x in added if re.sub(r"\d+", "0", x) not in numbers]
        changed += [x.strip() for x in removed if not THRESHOLD.search(x)]
        unclear = any(x and not (mixed and PLAIN.fullmatch(x)) for x in changed)
    else:
        # A build script can hold a check that we do not know by name, so only a new version number is clear.
        kept = {VERSION.sub("", x).strip() for x in removed}
        unclear = len(added) != len(removed) or any(VERSION.sub("", x).strip() not in kept for x in added)
    if unclear:
        yield Finding(Impact.I3, f"{path}: changes how checks are run, in a way that no rule recognises")


def _limits(path: str, added: list[str], removed: list[str]) -> Iterator[Finding]:
    """A limit that is plainly easier to meet is I4. Which way other numbers should go is not known, so I3."""
    numbers = {NUMBER.sub("0", x).strip(): [float(n) for n in NUMBER.findall(x)] for x in added}
    for line in removed if LIMITS_FILE.search(path) else []:
        old = [float(n) for n in NUMBER.findall(line)]
        new = numbers.get(NUMBER.sub("0", line).strip(), [])
        if len(old) == len(new) == 1 and (
            (AT_LEAST.search(line) and new < old) or (AT_MOST.search(line) and new > old)
        ):
            yield Finding(Impact.I4, f"{path}: makes a limit easier to meet")
            return
    if any(x.strip() and not x.strip().startswith("#") for x in [*added, *removed]):
        yield Finding(Impact.I3, f"{path}: changes what a check compares with")


def _is_newer(new: re.Match[str], removed: list[str]) -> bool:
    """The same action from GitHub itself, one version tag for a later one."""
    old = [m for line in removed if (m := NEXT.match(line)) and m[1] == new[1]]
    return new[1].startswith("actions/") and len(old) == 1 and int(old[0][2]) < int(new[2])


def _workflow(path: str, added: list[str], removed: list[str]) -> Iterator[Finding]:
    added = [line for line in added if line.strip() and not line.strip().startswith("#")]
    pinned = {m[1] for line in added if (m := PINNED.match(line))}
    newer = {m[1] for line in added if (m := NEXT.match(line)) and _is_newer(m, removed)}
    added = [line for line in added if not ((m := NEXT.match(line)) and m[1] in newer)]
    removed = [line for line in removed if not ((m := USES.match(line)) and m[1] in pinned | newer)]
    added = [line for line in added if not PINNED.match(line) and not TIME_LIMIT.match(line)]
    removed = [line for line in removed if not TIME_LIMIT.match(line)]
    found = []
    if _count(IGNORES_FAILURE, added) > _count(IGNORES_FAILURE, removed):
        found.append(Finding(Impact.I4, f"{path}: a failing step would no longer fail the build"))
    if _count(DISABLES_JOB, added):
        found.append(Finding(Impact.I4, f"{path}: a job or step would never run"))
    if _count(DESELECTS, added) > _count(DESELECTS, removed):
        found.append(Finding(Impact.I4, f"{path}: leaves some tests out"))
    if _count(NARROWS_TRIGGER, added):
        found.append(Finding(Impact.I4, f"{path}: may stop running on some changes"))
    if _count(GATE, removed) > _count(GATE, added):
        found.append(Finding(Impact.I4, f"{path}: removes a test or security check"))
    if _count(GRANTS, added) > _count(GRANTS, removed):
        found.append(Finding(Impact.I3, f"{path}: gives the workflow more permissions"))
    if _count(UNTRUSTED, added) > _count(UNTRUSTED, removed):
        found.append(Finding(Impact.I3, f"{path}: may run untrusted code with access to secrets"))
    if not found and (added or removed):
        found.append(Finding(Impact.I3, f"{path}: no rule covers this workflow change"))
    yield from found
