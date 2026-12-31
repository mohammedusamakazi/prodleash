"""Records a checksum per scenario, so a label cannot change without showing up in review."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from evals.cases import CASES_DIR, CHALLENGE_DIR, Scenario, load_scenarios

LOCK = Path(__file__).parent / "labels.lock.json"


def checksums(scenarios: list[Scenario]) -> dict[str, str]:
    return {
        s.id: hashlib.sha256(
            json.dumps(s.model_dump(mode="json"), sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        for s in sorted(scenarios, key=lambda s: s.id)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    now = checksums(load_scenarios(CASES_DIR) + load_scenarios(CHALLENGE_DIR))
    if args.write:
        LOCK.write_text(json.dumps(now, indent=2) + "\n", encoding="utf-8")
        return 0
    before = json.loads(LOCK.read_text(encoding="utf-8")) if LOCK.exists() else {}
    changed = sorted(k for k in now.keys() | before.keys() if now.get(k) != before.get(k))
    if changed:
        print(f"labels changed without `make lock`: {', '.join(changed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
