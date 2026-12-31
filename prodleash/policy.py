"""Turns an impact class into a decision. Fixed limits live in prodleash/impact.py, not in configuration."""

from __future__ import annotations

from dataclasses import dataclass

from prodleash.analyze import assess
from prodleash.change import Change, Facts, change_hash
from prodleash.impact import Environment, Impact, Outcome, required_outcome

POLICY_VERSION = "1"


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    impact: Impact
    environment: Environment
    reasons: tuple[str, ...]  # most severe first
    change_hash: str
    policy_version: str = POLICY_VERSION


def decide(change: Change, facts: Facts, env: Environment) -> Decision:
    assessment = assess(change, facts)
    return Decision(
        outcome=required_outcome(assessment.impact, env),
        impact=assessment.impact,
        environment=env,
        reasons=tuple(f"{f.impact.name}: {f.reason}" for f in assessment.findings),
        change_hash=change_hash(change),
    )
