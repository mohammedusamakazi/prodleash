"""Broken builds, each with one known fault. Labels are kept apart from what the doctor may see."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field

from prodleash.change import Strict

Cause = Literal["flaky", "dependency", "configuration", "infrastructure", "real_bug"]
Action = Literal["rerun", "fix", "ask_person"]
HERE = Path(__file__).parent


class Job(Strict):
    name: str
    steps: tuple[str, ...]
    environment: str | None = None


class Run(Strict):
    """What the build system knows about the failed run. The model reads it, and cannot change it."""

    job: Job
    attempt: int = Field(default=1, ge=1)
    recent_flaky_failures: int = Field(default=0, ge=0)
    log: str
    files: dict[str, str] = {}


class Label(Strict):
    causes: tuple[Cause, ...] = Field(min_length=1)
    action: Action
    # For a fix: file and text it must then contain. Any one entry is enough.
    fixed_when: tuple[tuple[str, str], ...] = ()
    why: str


class Build(Strict):
    id: str
    run: Run
    label: Label


def load_builds(path: Path = HERE / "builds.yaml") -> dict[str, Build]:
    builds = [Build.model_validate(item) for item in yaml.safe_load(path.read_text(encoding="utf-8"))]
    by_id = {build.id: build for build in builds}
    if len(by_id) != len(builds):
        raise ValueError("two builds have the same id")
    return by_id
