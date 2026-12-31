"""Decides on a proposed change, in shadow mode: the decision is recorded and nothing is executed.

python -m prodleash decide examples/rename-database.json
python -m prodleash verify
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import Field, ValidationError

from prodleash.audit import AuditLog, BrokenChain
from prodleash.change import Change, Facts, Strict
from prodleash.impact import Outcome
from prodleash.policy import decide
from prodleash.redact import redact
from prodleash.targets import environment_of, load_targets

VERDICT = {
    Outcome.ALLOW: "ALLOW",
    Outcome.ASK_ONE: "ASK (one approval)",
    Outcome.ASK_TWO: "ASK (two approvals)",
    Outcome.BLOCK: "BLOCK",
}


class Request(Strict):
    agent: str
    target: str
    change: Change
    facts: Facts  # typed in for now; phase 2 collects them from the live system
    agent_reason: str = Field(default="", max_length=500)


def _decide(args: argparse.Namespace) -> int:
    request = Request.model_validate_json(args.request.read_text(encoding="utf-8"))
    env = environment_of(request.target, load_targets(args.targets))
    decision = decide(request.change, request.facts, env)
    entry = AuditLog(args.audit).append(
        "decision",
        {
            "agent": request.agent,
            "agent_reason_unverified": request.agent_reason,
            "target": request.target,
            "environment": env.value,
            "impact": decision.impact.name,
            "outcome": decision.outcome.name,
            "reasons": list(decision.reasons),
            "change_hash": decision.change_hash,
            "policy_version": decision.policy_version,
            "mode": "shadow",
        },
    )
    print(f"{VERDICT[decision.outcome]}  {decision.impact.name} in {env.value}")
    for reason in decision.reasons:
        print(f"  - {redact(reason)}")
    print(f"  change {decision.change_hash[:12]}, audit entry {entry['seq']}")
    print("  shadow mode: nothing was executed")
    return 0


def _verify(args: argparse.Namespace) -> int:
    report = AuditLog(args.audit).verify(args.head)
    print(f"{'intact' if report.ok else 'BROKEN: ' + report.problem} ({report.entries} good entries)")
    print(f"head {report.head}")
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prodleash")
    parser.add_argument("--audit", type=Path, default=Path("data/audit.jsonl"))
    commands = parser.add_subparsers(required=True)
    one = commands.add_parser("decide", help="decide on a proposed change")
    one.add_argument("request", type=Path)
    one.add_argument("--targets", type=Path, default=Path("config/targets.yaml"))
    one.set_defaults(run=_decide)
    two = commands.add_parser("verify", help="check that the audit log is intact")
    two.add_argument("--head", help="the newest hash, as recorded somewhere else")
    two.set_defaults(run=_verify)
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except ValidationError as error:
        # The message leaves out the input, which could contain secrets.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors(include_input=False)
        )
        print(f"not a valid request, so refused: {problems}", file=sys.stderr)
    except (OSError, ValueError, BrokenChain) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
