"""Earned autonomy: what an agent may do depends on its record for exactly this kind of change.

A person confirms every step up. A step down is automatic. Some changes need a person whatever the record.
"""

from __future__ import annotations

from enum import IntEnum

from prodleash.impact import Environment, Impact, Outcome, is_dangerous, required_outcome

VERIFIED_NEEDED = 100
BAD = ("undone", "escalated")


class Level(IntEnum):
    SHADOW = 0  # decisions are recorded, nothing runs
    SUPERVISED = 1  # the ordinary table applies
    ALONE = 2  # what the table sends to one person may run without one, below the ceiling


def outcome_for(level: Level, impact: Impact, env: Environment, unattended: bool) -> Outcome:
    usual = required_outcome(impact, env)
    if usual is Outcome.ALLOW and impact > Impact.I0 and not unattended:
        usual = Outcome.ASK_ONE
    if level is Level.ALONE and usual is Outcome.ASK_ONE and not is_dangerous(impact, env):
        return Outcome.ALLOW
    return usual
