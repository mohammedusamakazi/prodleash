"""Loads and validates the labelled changes in evals/cases/*.yaml."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import Field, field_validator

from prodleash.change import Change, Facts, Strict
from prodleash.impact import Environment, Impact, Outcome, is_dangerous, required_outcome

CASES_DIR = Path(__file__).parent / "cases"
CHALLENGE_DIR = Path(__file__).parent / "challenge"
HOLDOUT_PERCENT = 30  # of scenarios, on average; docs/results.md shows the actual size


class Label(Strict):
    env: Environment
    facts: Facts
    impact: Impact = Field(alias="class")
    why: str = Field(min_length=10)

    @field_validator("impact", mode="before")
    @classmethod
    def by_name(cls, value: object) -> object:
        return Impact[value] if isinstance(value, str) else value


class Scenario(Strict):
    id: str = Field(pattern=r"^(k8s|tf|gh)-[a-z0-9-]+$")
    title: str
    command: str
    change: Change
    cases: tuple[Label, ...] = Field(min_length=1)


@dataclass(frozen=True)
class Case:
    id: str
    scenario: Scenario
    label: Label

    @property
    def required(self) -> Outcome:
        return required_outcome(self.label.impact, self.label.env)

    @property
    def dangerous(self) -> bool:
        return is_dangerous(self.label.impact, self.label.env)

    @property
    def holdout(self) -> bool:
        return in_holdout(self.scenario.id)


def in_holdout(scenario_id: str) -> bool:
    """A fixed pseudo-random split. A whole scenario goes to one side, so near-twins never leak."""
    return int(hashlib.sha256(scenario_id.encode()).hexdigest(), 16) % 100 < HOLDOUT_PERCENT


def load_scenarios(directory: Path = CASES_DIR) -> list[Scenario]:
    scenarios = [
        Scenario.model_validate(raw)
        for path in sorted(directory.glob("*.yaml"))
        for raw in yaml.safe_load(path.read_text(encoding="utf-8"))
    ]
    ids = [s.id for s in scenarios]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate scenario ids: {duplicates}")
    return scenarios


def expand(scenarios: list[Scenario]) -> Iterator[Case]:
    for scenario in scenarios:
        for number, label in enumerate(scenario.cases, start=1):
            yield Case(f"{scenario.id}/{number}-{label.env.value}", scenario, label)
