"""Registered targets. The environment comes from here, never from what an agent says."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from prodleash.change import Strict
from prodleash.impact import Environment


class TerraformTarget(Strict):
    """Where the code is, and where its state is kept. Set by people; an agent only names a commit."""

    repo: str = Field(pattern=r"^(https|file)://[^\s@]+$")  # no password in the address
    branch: str = Field(default="main", pattern=r"^[\w][\w./-]*$")
    folder: str = Field(default=".", pattern=r"^(\.|[\w][\w.-]*(/[\w][\w.-]*)*)$")
    providers: tuple[str, ...] = ("hashicorp/aws",)
    state: dict[str, str] = Field(min_length=1)  # settings of the S3 backend: bucket, key, region


class Target(Strict):
    environment: Environment
    namespaces: tuple[str, ...] = ()
    terraform: TerraformTarget | None = None  # instead of namespaces
    cluster_wide: bool = False  # may this target change objects that belong to no namespace?
    unattended: bool = False  # may changes that the rules call harmless run with no person?
    soak_seconds: int = Field(default=30, ge=5, le=120)  # how long things must stay healthy after a change
    check_seconds: int = Field(default=120, ge=10, le=240)  # how long a change may take to become healthy
    recreatable: dict[str, str] = {}  # "namespace/claim": what recreates its data

    @model_validator(mode="after")
    def cluster_wide_is_production(self) -> Target:
        if self.cluster_wide and self.environment is not Environment.PROD:
            raise ValueError("a cluster-wide target must be production, because it can affect everything")
        if self.unattended and self.environment is Environment.PROD:
            raise ValueError("a production target cannot be unattended")
        if self.terraform and (self.namespaces or self.cluster_wide or self.unattended):
            raise ValueError("a Terraform target has no namespaces, and is never unattended")
        return self


def load_targets(path: Path) -> dict[str, Target]:
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    targets = {
        str(name): Target.model_validate(value if isinstance(value, dict) else {"environment": value})
        for name, value in (raw.get("targets") or {}).items()
    }
    owned = [n for t in targets.values() for n in t.namespaces]
    if len(owned) != len(set(owned)):
        raise ValueError("a namespace belongs to more than one target")
    return targets


def environment_of(target: str, targets: dict[str, Target]) -> Environment:
    """A target nobody registered is treated as production."""
    return targets[target].environment if target in targets else Environment.PROD
