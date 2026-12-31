"""Decides on a proposed change, in shadow mode: the decision is recorded and nothing is executed.

python -m prodleash decide examples/rename-database.json
python -m prodleash plan proposal.json     reads a live cluster, see docs/live-facts.md
python -m prodleash verify
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from prodleash.audit import AuditLog, BrokenChain
from prodleash.change import Change, Facts, Strict
from prodleash.impact import Outcome
from prodleash.live.api import ApiError
from prodleash.live.connect import connect
from prodleash.live.plan import Proposal, Refused, make_plan
from prodleash.policy import Decision, decide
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
    facts: Facts  # typed in; the `plan` command reads them from a cluster instead
    agent_reason: str = Field(default="", max_length=500)


def _decide(args: argparse.Namespace) -> int:
    request = Request.model_validate_json(args.request.read_text(encoding="utf-8"))
    env = environment_of(request.target, load_targets(args.targets))
    about = {
        "agent": request.agent,
        "agent_reason_unverified": request.agent_reason,
        "target": request.target,
    }
    _record(args.audit, decide(request.change, request.facts, env), about)
    return 0


def _plan(args: argparse.Namespace) -> int:
    proposal = Proposal.model_validate_json(args.proposal.read_text(encoding="utf-8"))
    targets = load_targets(args.targets)
    if proposal.target not in targets:
        raise Refused(f"target {proposal.target} is not registered")
    target = targets[proposal.target]
    plan = make_plan(proposal, target, *connect())
    about = {
        "agent": proposal.agent,
        "agent_reason_unverified": proposal.reason,
        "target": proposal.target,
        "object": {k: v for k, v in plan.change.object.items() if k != "labels"},
        "operation": proposal.operation,
        "facts": plan.facts.model_dump(mode="json", exclude_defaults=True),
        "live_version": plan.live_version,
        "reaches_outside_target": list(plan.reaches),
    }
    if plan.reaches:
        print(f"reaches outside {proposal.target}, so judged as production: {', '.join(plan.reaches)}")
    _record(args.audit, decide(plan.change, plan.facts, plan.environment), about)
    return 0


def _record(audit: Path, decision: Decision, about: dict[str, Any]) -> None:
    entry = AuditLog(audit).append(
        "decision",
        {
            **about,
            "environment": decision.environment.value,
            "impact": decision.impact.name,
            "outcome": decision.outcome.name,
            "reasons": list(decision.reasons),
            "change_hash": decision.change_hash,
            "policy_version": decision.policy_version,
            "mode": "shadow",
        },
    )
    print(f"{VERDICT[decision.outcome]}  {decision.impact.name} in {decision.environment.value}")
    for reason in decision.reasons:
        print(f"  - {redact(reason)}")
    print(f"  change {decision.change_hash[:12]}, audit entry {entry['seq']}")
    print("  shadow mode: nothing was executed")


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
    live = commands.add_parser("plan", help="read the facts from a live cluster, then decide")
    live.add_argument("proposal", type=Path)
    live.add_argument("--targets", type=Path, default=Path("config/targets.yaml"))
    live.set_defaults(run=_plan)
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
    except (OSError, ValueError, ApiError, BrokenChain) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
