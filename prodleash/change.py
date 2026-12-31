"""What an agent may propose, and the observed facts a decision is based on."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


def change_hash(change: Change) -> str:
    """Identifies the exact change. An approval will cover this hash and nothing else."""
    body = json.dumps(change.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
