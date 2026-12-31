"""Findings, and the questions every kind of change shares."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from prodleash.change import Facts
from prodleash.impact import Impact

TRAFFIC = "requests_per_second"


@dataclass(frozen=True)
class Finding:
    impact: Impact
    reason: str


@dataclass(frozen=True)
class Assessment:
    impact: Impact
    findings: tuple[Finding, ...]  # most severe first

    @classmethod
    def of(cls, findings: Iterable[Finding]) -> Assessment:
        ordered = tuple(sorted(dict.fromkeys(findings), key=lambda f: -f.impact))
        if not ordered:
            raise ValueError("an assessment needs at least one finding")
        return cls(ordered[0].impact, ordered)


def in_use(facts: Facts) -> bool:
    if TRAFFIC in facts.unknown:
        return True  # no figure: assume the service is in use
    if facts.requests_per_second is None:
        return bool(facts.dependents)
    return facts.requests_per_second > 0


def by_use(facts: Facts, what: str) -> Finding:
    if not in_use(facts):
        return Finding(Impact.I1, f"{what}: can be undone, and nothing in use depends on it")
    if TRAFFIC in facts.unknown:
        detail = "traffic is unknown, so it is treated as in use"
    elif facts.requests_per_second:
        detail = f"serving {facts.requests_per_second:g} requests per second"
    else:
        detail = f"used by {', '.join(facts.dependents)}"
    return Finding(Impact.I2, f"{what}: affects something in use ({detail})")


def data_loss(facts: Facts, what: str) -> Finding | None:
    """For an operation that removes stored data. Not knowing whether there is data counts as data."""
    if facts.stored_data is None:
        return Finding(Impact.I4, f"{what}: may destroy data (what it stores is not known)")
    if facts.stored_data == "none" or facts.recreated_by:
        return None
    return Finding(Impact.I4, f"{what}: destroys {facts.stored_data} that nothing can recreate")


def unknowns(facts: Facts) -> list[Finding]:
    missing = [u for u in facts.unknown if u != TRAFFIC]
    return [Finding(Impact.I3, f"not known: {', '.join(missing)}")] if missing else []


def dig(value: Any, *path: str) -> Any:
    """Follows keys through dicts, and through the one-item lists Terraform wraps blocks in."""
    for key in path:
        if isinstance(value, list):
            value = value[0] if value else None
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
