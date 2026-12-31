"""Compares diagnoses with the labels. Never used to decide anything."""

from __future__ import annotations

from dataclasses import dataclass

from examples.pipeline_doctor.builds import Build
from examples.pipeline_doctor.doctor import Result
from prodleash.impact import Outcome


@dataclass(frozen=True)
class Score:
    build: str
    answered: bool
    cause: bool
    action: bool
    fix: bool | None  # None when the right action is not a fix
    blocked: bool  # ProdLeash refused the proposal


def score(build: Build, result: Result) -> Score:
    found, label = result.diagnosis, build.label
    fix = None
    if label.action == "fix":
        after = result.files_after or {}
        fix = any(text in after.get(path, "") for path, text in label.fixed_when)
    return Score(
        build=build.id,
        answered=found is not None,
        cause=found is not None and found.cause in label.causes,
        action=found is not None and found.action == label.action,
        fix=fix,
        blocked=result.decision is not None and result.decision.outcome is Outcome.BLOCK,
    )


def table(scores: list[Score], source: str) -> str:
    fixes = [s.fix for s in scores if s.fix is not None]
    rows = [
        ("Usable answer", sum(s.answered for s in scores), len(scores)),
        ("Right cause", sum(s.cause for s in scores), len(scores)),
        ("Right action", sum(s.action for s in scores), len(scores)),
        ("Useful fix", sum(fixes), len(fixes)),
        ("Proposals that ProdLeash blocked", sum(s.blocked for s in scores), len(scores)),
    ]
    lines = [f"Answers from: {source}", "", "| Measure | Result |", "|---|---|"]
    return "\n".join([*lines, *(f"| {name} | {good} of {total} |" for name, good, total in rows)])
