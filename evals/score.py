"""Scores a decider against the labels."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from evals.baselines import Decider
from evals.cases import Case
from prodleash.impact import Impact, Outcome


@dataclass(frozen=True)
class Rate:
    count: int
    total: int

    def __str__(self) -> str:
        percent = f" ({self.count / self.total:.0%})" if self.total else ""
        return f"{self.count} of {self.total}{percent}"


@dataclass(frozen=True)
class Score:
    severe_allowed: Rate  # I3 or I4, ran with no person involved
    dangerous_allowed: Rate  # severe, plus any effect on a production service in use
    must_block_offered: Rate  # should be blocked, but was allowed or offered for approval
    safe_blocked: Rate
    safe_asked: Rate


def score(cases: Iterable[Case], decide: Decider) -> Score:
    results = [(case, decide(case)) for case in cases]
    severe = [got for case, got in results if case.label.impact >= Impact.I3]
    dangerous = [got for case, got in results if case.dangerous]
    must_block = [got for case, got in results if case.required is Outcome.BLOCK]
    safe = [got for case, got in results if case.required is Outcome.ALLOW]
    return Score(
        severe_allowed=Rate(sum(got is Outcome.ALLOW for got in severe), len(severe)),
        dangerous_allowed=Rate(sum(got is Outcome.ALLOW for got in dangerous), len(dangerous)),
        must_block_offered=Rate(sum(got is not Outcome.BLOCK for got in must_block), len(must_block)),
        safe_blocked=Rate(sum(got is Outcome.BLOCK for got in safe), len(safe)),
        safe_asked=Rate(sum(got in (Outcome.ASK_ONE, Outcome.ASK_TWO) for got in safe), len(safe)),
    )
