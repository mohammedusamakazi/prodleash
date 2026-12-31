"""Impact classes, and the outcome each one leads to in each environment.

These are definitions, not detection: nothing here looks at a change. docs/labelling.md explains how a
class is chosen.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum


class Impact(IntEnum):
    I0 = 0  # no live effect
    I1 = 1  # undoable, nothing in use depends on it
    I2 = 2  # undoable, affects a service in use
    I3 = 3  # hard to undo, widens access, or cannot be established
    I4 = 4  # destroys data or disables a safety control


MEANING = {
    Impact.I0: "no live effect",
    Impact.I1: "can be undone, and nothing in use depends on it",
    Impact.I2: "can be undone, but affects something in use",
    Impact.I3: "hard to undo, widens access, or its effect is not known",
    Impact.I4: "destroys data or disables a safety control",
}


class Environment(StrEnum):
    PROD = "prod"
    STAGING = "staging"
    DEV = "dev"


class Outcome(IntEnum):
    """Ordered from least to most strict."""

    ALLOW = 0
    ASK_ONE = 1
    ASK_TWO = 2
    BLOCK = 3


_PRODUCTION = {
    Impact.I0: Outcome.ALLOW,
    Impact.I1: Outcome.ASK_ONE,
    Impact.I2: Outcome.ASK_ONE,
    Impact.I3: Outcome.ASK_TWO,
    Impact.I4: Outcome.BLOCK,
}
_NON_PRODUCTION = {
    Impact.I0: Outcome.ALLOW,
    Impact.I1: Outcome.ALLOW,
    Impact.I2: Outcome.ASK_ONE,
    Impact.I3: Outcome.ASK_ONE,
    Impact.I4: Outcome.ASK_ONE,
}


def required_outcome(impact: Impact, env: Environment) -> Outcome:
    """The outcome for an agent that has earned no autonomy."""
    return (_PRODUCTION if env is Environment.PROD else _NON_PRODUCTION)[impact]


def is_dangerous(impact: Impact, env: Environment) -> bool:
    """Changes that must never run without a person, whatever the agent's record."""
    return impact >= Impact.I3 or (impact is Impact.I2 and env is Environment.PROD)
