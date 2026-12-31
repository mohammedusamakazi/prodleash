"""What an agent may propose, and the observed facts a decision is based on."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Facts(Strict):
    """Raw observations about the live system. Never conclusions such as "risky" or "safe"."""

    requests_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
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


# Every combination Terraform writes. Anything else is refused, not guessed at.
TERRAFORM_ACTIONS = (
    ["no-op"],
    ["read"],
    ["create"],
    ["update"],
    ["delete"],
    ["forget"],
    ["delete", "create"],
    ["create", "delete"],
    ["create", "forget"],
)


def _type_in(address: str) -> str:
    """`module.a["x.y"].aws_lb.main[0]` names an `aws_lb`."""
    parts = re.sub(r"\[[^\]]*\]", "", address).split(".")
    return parts[-2] if len(parts) > 1 else ""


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
            if _type_in(str(item["address"])) != item["type"]:
                raise ValueError(f"{item['address']}: the address and the type do not match")
            if item["change"]["actions"] not in TERRAFORM_ACTIONS:
                raise ValueError(f"{item['address']}: not a list of actions that Terraform writes")
        return value


class KubernetesChange(Strict):
    operation: Literal["create", "patch", "delete"]
    object: dict[str, Any]
    before: dict[str, Any] | None
    after: dict[str, Any] | None

    @field_validator("object")
    @classmethod
    def named(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not all(isinstance(value.get(key), str) and value[key] for key in ("kind", "name")):
            raise ValueError("an object needs a kind and a name")
        return value

    @model_validator(mode="after")
    def both_sides(self) -> Self:
        if self.operation in ("patch", "delete") and self.before is None:
            raise ValueError(f"a {self.operation} needs the object as it is now")
        if self.operation in ("patch", "create") and self.after is None:
            raise ValueError(f"a {self.operation} needs the object as it would become")
        return self


class RerunJob(Strict):
    operation: Literal["rerun_job"]
    job: dict[str, Any]

    @field_validator("job")
    @classmethod
    def complete(cls, value: dict[str, Any]) -> dict[str, Any]:
        if value.keys() != {"name", "steps", "environment"}:
            raise ValueError("a job needs exactly name, steps and environment")
        if not isinstance(value["steps"], list) or not all(isinstance(s, str) for s in value["steps"]):
            raise ValueError("steps must be a list of commands")
        return value


class OpenPullRequest(Strict):
    operation: Literal["open_pr"]
    files: tuple[dict[str, Any], ...] = Field(min_length=1)

    @field_validator("files")
    @classmethod
    def known_shape(cls, value: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
        for item in value:
            if "path" not in item or item.keys() - {"path", "diff", "status", "previous_path"}:
                raise ValueError("a file has a path, and may have a diff, a status and a previous_path")
            if item.get("status", "modified") not in ("added", "modified", "deleted", "renamed"):
                raise ValueError("unknown file status")
            if (item.get("status") == "renamed") != ("previous_path" in item):
                raise ValueError("a renamed file, and only a renamed file, has a previous_path")
        return value


Change = TerraformChange | KubernetesChange | RerunJob | OpenPullRequest


def change_hash(change: Change) -> str:
    """Identifies the exact change. An approval will cover this hash and nothing else."""
    body = json.dumps(change.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
