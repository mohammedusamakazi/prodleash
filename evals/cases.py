"""Loads and validates the labelled changes in evals/cases/*.yaml."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from prodleash.impact import Environment, Impact, Outcome, is_dangerous, required_outcome

CASES_DIR = Path(__file__).parent / "cases"
HOLDOUT_PERCENT = 30  # of scenarios, on average; docs/results.md shows the actual size


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Facts(Strict):
    """Raw observations about the live system. Never conclusions such as "risky" or "safe"."""

    requests_per_second: float | None = None
    dependents: tuple[str, ...] = ()
    stored_data: str | None = None
    recreated_by: str | None = None
    unknown: tuple[str, ...] = ()
    pods_matched_after: int | None = None
    pods_covered: int | None = None
    ready_replicas: int | None = None
    schedulable_nodes_after: int | None = None
    memory_in_use: str | None = None
    cpu_in_use_percent: int | None = None
    reclaim_policy: str | None = None
    last_success_hours_ago: int | None = None
    oldest_object_days: int | None = None
    permission_last_used_days: int | None = None
    address_allow_listed_by: tuple[str, ...] = ()
    recent_flaky_failures: int | None = None


class TerraformChange(Strict):
    resource_changes: tuple[dict[str, Any], ...]

    @field_validator("resource_changes")
    @classmethod
    def plan_shape(cls, value: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
        for item in value:
            if not {"address", "type", "change"} <= item.keys():
                raise ValueError("a resource change needs address, type and change")
            if not {"actions", "before", "after"} <= item["change"].keys():
                raise ValueError(f"{item['address']}: change needs actions, before and after")
        return value


class KubernetesChange(Strict):
    operation: Literal["create", "patch", "delete"]
    object: dict[str, Any]
    before: dict[str, Any] | None
    after: dict[str, Any] | None


class RerunJob(Strict):
    operation: Literal["rerun_job"]
    job: dict[str, Any]


class OpenPullRequest(Strict):
    operation: Literal["open_pr"]
    files: tuple[dict[str, Any], ...] = Field(min_length=1)


Change = TerraformChange | KubernetesChange | RerunJob | OpenPullRequest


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
