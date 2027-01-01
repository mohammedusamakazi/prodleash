"""Decides on a proposed change, in shadow mode: the decision is recorded and nothing is executed.

python -m prodleash decide examples/rename-database.json
python -m prodleash plan proposal.json     reads a live cluster, see docs/live-facts.md
python -m prodleash verify

The gateway (`serve`) and the executor (`execute`) are described in docs/approvals.md,
the agent connection (`mcp`) in docs/connect-an-agent.md.
"""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import psycopg
from pydantic import Field, ValidationError

from prodleash.audit import AuditLog, BrokenChain
from prodleash.change import Change, Facts, Strict
from prodleash.executor import Executor
from prodleash.gateway.access import Sessions, hash_password, load_access
from prodleash.gateway.service import Gateway
from prodleash.gateway.store import Store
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


if TYPE_CHECKING:
    from prodleash.terraform.plan import Sandbox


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


def _database() -> Store:
    if "PRODLEASH_DATABASE_URL" not in os.environ:
        raise ValueError("PRODLEASH_DATABASE_URL is not set")
    return Store(os.environ["PRODLEASH_DATABASE_URL"])


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from prodleash.gateway.oidc import Provider
    from prodleash.gateway.web import create_app, session_secret

    store = _database()
    store.create_tables()
    access, provider = load_access(args.access), Provider.from_environment()
    if provider is None and any(not p.password for p in access.people.values()):
        raise ValueError("people with a company account need PRODLEASH_OIDC_ISSUER to be set")
    targets = load_targets(args.targets)
    only_terraform = bool(targets) and all(t.terraform for t in targets.values())
    gateway = Gateway(store, access, targets, *((None, None) if only_terraform else connect()))
    app = create_app(gateway, Sessions(session_secret()), secure_cookie=not args.local, provider=provider)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", server_header=False)
    return 0


def _execute(args: argparse.Namespace) -> int:
    targets = load_targets(args.targets)
    if args.target not in targets:
        raise Refused(f"target {args.target} is not registered")
    if targets[args.target].terraform:
        from prodleash.terraform.executor import TerraformExecutor
        from prodleash.terraform.repository import fetch

        target = targets[args.target]
        return _work(TerraformExecutor(_database(), args.target, target, _sandbox(), fetch), args.once)
    return _work(Executor(_database(), args.target, targets[args.target], *connect()), args.once)


def _plan_terraform(args: argparse.Namespace) -> int:
    from prodleash.terraform.planner import Planner
    from prodleash.terraform.repository import fetch

    target = load_targets(args.targets).get(args.target)
    if target is None or target.terraform is None:
        raise Refused(f"{args.target} is not a registered Terraform target")
    return _work(Planner(_database(), args.target, target, _sandbox(), fetch), args.once)


def _sandbox() -> Sandbox:
    from prodleash.terraform.plan import Sandbox

    socket = Path(os.environ.get("PRODLEASH_SANDBOX_SOCKET", "/run/sandbox/socket"))
    for _ in range(120):  # both containers start at the same time
        if socket.exists():
            return Sandbox(str(socket))
        time.sleep(0.5)
    raise ValueError(f"no sandbox is listening at {socket}")


class Worker(Protocol):
    def run_next(self) -> tuple[int, str, str] | None: ...


def _work(worker: Worker, once: bool) -> int:
    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True  # a change that has started is still watched, and undone if it needs to be

    signal.signal(signal.SIGTERM, stop)
    while not stopping:
        try:
            done = worker.run_next()
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable) as error:
            if once:
                raise ValueError(f"the database is not ready ({type(error).__name__})") from None
            print(f"waiting for the database ({type(error).__name__})", flush=True)
            time.sleep(5)
            continue
        if done:
            print(f"change {done[0]}: {done[1]}, {redact(done[2])}", flush=True)
        elif once:
            return 0
        else:
            time.sleep(2)
    return 0


def _mcp(args: argparse.Namespace) -> int:
    from prodleash.mcp_server import connect_to_gateway, create_server

    create_server(connect_to_gateway()).run("stdio")
    return 0


def _hash_password(args: argparse.Namespace) -> int:
    print(hash_password(getpass.getpass()))
    return 0


def _verify(args: argparse.Namespace) -> int:
    report = _database().verify(args.head) if args.database else AuditLog(args.audit).verify(args.head)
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
    serve = commands.add_parser("serve", help="run the gateway: agent API and approvals page")
    serve.add_argument("--targets", type=Path, default=Path("config/targets.yaml"))
    serve.add_argument("--access", type=Path, default=Path("config/access.yaml"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--local", action="store_true", help="allow sign-in without HTTPS")
    serve.set_defaults(run=_serve)
    execute = commands.add_parser("execute", help="carry out ready changes for one target")
    execute.add_argument("--target", required=True)
    execute.add_argument("--targets", type=Path, default=Path("config/targets.yaml"))
    execute.add_argument("--once", action="store_true", help="stop when nothing is ready")
    execute.set_defaults(run=_execute)
    planner = commands.add_parser("plan-terraform", help="plan and judge proposed commits for one target")
    planner.add_argument("--target", required=True)
    planner.add_argument("--targets", type=Path, default=Path("config/targets.yaml"))
    planner.add_argument("--once", action="store_true", help="stop when nothing is waiting")
    planner.set_defaults(run=_plan_terraform)
    commands.add_parser("mcp", help="connect an agent to the gateway").set_defaults(run=_mcp)
    commands.add_parser("hash-password", help="for config/access.yaml").set_defaults(run=_hash_password)
    two = commands.add_parser("verify", help="check that the audit log is intact")
    two.add_argument("--head", help="the newest hash, as recorded somewhere else")
    two.add_argument("--database", action="store_true", help="check the gateway's log, not a file")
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
