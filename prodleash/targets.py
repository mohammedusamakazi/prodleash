"""Registered targets. The environment comes from here, never from what an agent says."""

from __future__ import annotations

from pathlib import Path

import yaml

from prodleash.impact import Environment


def load_targets(path: Path) -> dict[str, Environment]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(name): Environment(env) for name, env in (raw.get("targets") or {}).items()}


def environment_of(target: str, targets: dict[str, Environment]) -> Environment:
    """A target nobody registered is treated as production."""
    return targets.get(target, Environment.PROD)
