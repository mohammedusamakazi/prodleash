"""The life of a change: proposed, decided, approved by enough people, then ready for the executor."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from prodleash.autonomy import Level, outcome_for
from prodleash.gateway.access import Access
from prodleash.gateway.store import Row, Store, expire, record
from prodleash.gateway.trust import Key, demote, level_of, promote, stopped_by
from prodleash.impact import Impact, Outcome
from prodleash.live.api import KubeApi
from prodleash.live.plan import Plan, Proposal, Refused, make_plan
from prodleash.live.traffic import Traffic
from prodleash.policy import POLICY_VERSION, Decision, decide
from prodleash.redact import HIDDEN, redact
from prodleash.targets import Target

MINUTES_TO_APPROVE = 30
MINUTES_TO_PLAN = 60  # a Terraform change that is not planned by then has expired
CHANGES_PER_HOUR = 5  # past this, a person looks even at changes that are fine one by one
NEEDED = {Outcome.ALLOW: 0, Outcome.ASK_ONE: 1, Outcome.ASK_TWO: 2}


class NotAllowed(ValueError):
    """An approval that does not count."""


@dataclass(frozen=True)
class Gateway:
    store: Store
    access: Access
    targets: dict[str, Target]
    api: KubeApi | None  # None: only Terraform targets
    traffic: Traffic | None

    def propose(self, agent: str, body: dict[str, Any]) -> Row:
        # The agent's name comes from its token, whatever the proposal says.
        name = body.get("target")
        if name not in self.access.agents[agent].targets or name not in self.targets:
            raise Refused(f"{agent} may not change {name}")
        if self.targets[name].terraform:
            return self._propose_terraform(agent, body)
        proposal = Proposal.model_validate({**body, "agent": agent})
        if self.api is None or self.traffic is None:
            raise Refused("this gateway is not connected to a cluster")
        content = proposal.patch or proposal.manifest or {}
        if redact(content) != content:
            raise Refused("the proposal seems to contain a secret value; refer to a Secret object instead")
        plan = make_plan(proposal, self.targets[proposal.target], self.api, self.traffic)
        decision = decide(plan.change, plan.facts, plan.environment)
        try:
            return self._save(proposal, plan, decision)
        except psycopg.errors.UniqueViolation:
            raise Refused("another change to this object is still open") from None

    def _propose_terraform(self, agent: str, body: dict[str, Any]) -> Row:
        """Only takes it in. The target's planner fetches the code, plans it and decides."""
        from prodleash.terraform.plan import TerraformProposal  # it builds on this module

        proposal = TerraformProposal.model_validate({**body, "agent": agent})
        target = self.targets[proposal.target]
        row: Row = {
            "agent": agent, "version": self.access.agents[agent].version, "action": "terraform apply",
            "target": proposal.target, "object": f"terraform//{proposal.target}",
            "proposal": proposal.model_dump_json(), "change_hash": "", "live_uid": None,
            "shown": Jsonb(plain(redact({
                "operation": "terraform", "commit": proposal.commit,
                "reasons": [], "facts": {}, "reaches": [],
                "agent_reason": proposal.reason, "resources": [], "lines": [], "left_out": 0,
            }))),
            "environment": target.environment.value, "impact": Impact.I3.name,
            "outcome": Outcome.BLOCK.name, "policy": POLICY_VERSION, "status": "planning",
        }  # fmt: skip
        row["seal"] = seal(row)
        try:
            with self.store.transaction() as db:
                expire(db)
                if stopped_by(db):
                    raise Refused("a person has stopped all agent changes")
                saved = _insert(db, row, MINUTES_TO_PLAN)
                about = {"agent": agent, "target": proposal.target, "commit": proposal.commit}
                record(
                    db, "proposed",
                    {"change": saved["id"], **about, "agent_reason_unverified": proposal.reason},
                )  # fmt: skip
        except psycopg.errors.UniqueViolation:
            raise Refused("another change to this target is still open") from None
        return saved

    def _save(self, proposal: Proposal, plan: Plan, decision: Decision) -> Row:
        reasons = list(decision.reasons)
        action = f"{proposal.operation} {proposal.api_version}/{proposal.kind}"
        version = self.access.agents[proposal.agent].version
        key = Key(proposal.agent, version, action, decision.environment.value)
        with self.store.transaction() as db:
            expire(db)
            if stopped_by(db):
                raise Refused("a person has stopped all agent changes")
            level = level_of(db, key)
            unattended = self.targets[proposal.target].unattended
            outcome = outcome_for(level, decision.impact, decision.environment, unattended)
            if outcome > decision.outcome:
                reasons.append(f"every change to {proposal.target} needs a person")
            if level is Level.ALONE and outcome is Outcome.ALLOW and decision.impact > Impact.I0:
                reasons.append(f"{proposal.agent} has earned doing this without approval")
            # One proposal per agent at a time, so that parallel ones cannot slip under the limit.
            db.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (proposal.agent,))
            recent = db.execute(
                "select count(*) as n from changes where agent = %s and target = %s"
                " and status not in ('blocked', 'shadow', 'waiting', 'rejected', 'expired', 'void', 'failed')"
                " and created_at > now() - interval '1 hour'",
                (proposal.agent, proposal.target),
            ).fetchone()
            if (
                outcome is Outcome.ALLOW
                and decision.impact > Impact.I0
                and recent
                and recent["n"] >= CHANGES_PER_HOUR
            ):
                outcome = Outcome.ASK_ONE
                reasons.append(f"{proposal.agent} already made {recent['n']} changes here in the last hour")
            status = {Outcome.ALLOW: "ready", Outcome.BLOCK: "blocked"}.get(outcome, "waiting")
            if level is Level.SHADOW and status != "blocked":
                status = "shadow"
            text = proposal.model_dump_json()
            uid = plan.live_version.partition("/")[0] if plan.live_version else None
            row: Row = {
                "agent": proposal.agent,
                "version": version,
                "action": action,
                "target": proposal.target,
                "object": "/".join(
                    (proposal.api_version, proposal.kind, proposal.namespace or "", proposal.name)
                ),
                "proposal": text,
                "shown": Jsonb(_shown(proposal, plan, reasons)),
                "change_hash": decision.change_hash,
                "live_uid": uid,
                "environment": decision.environment.value,
                "impact": decision.impact.name,
                "outcome": outcome.name,
                "policy": POLICY_VERSION,
                "status": status,
            }
            row["seal"] = seal(row)
            saved = _insert(db, row, MINUTES_TO_APPROVE)
            about = {
                k: row[k] for k in ("agent", "target", "object", "environment", "impact", "outcome", "seal")
            }
            about |= {"operation": proposal.operation, "reasons": reasons, "policy_version": POLICY_VERSION}
            record(
                db, "proposed", {"change": saved["id"], **about, "agent_reason_unverified": proposal.reason}
            )
        return saved

    def answer(self, change_id: int, person: str, seen_seal: str, approve: bool) -> str:
        """Records a person's decision on exactly what they were shown. Returns the new status."""
        with self.store.transaction() as db:
            expire(db)
            row = db.execute("select * from changes where id = %s for update", (change_id,)).fetchone()
            if row is None or row["status"] != "waiting":
                refusal = "this change is no longer waiting for approval"
            elif person not in self.access.people:
                refusal = "only a known person can approve"
            elif self.owner(row["agent"]) in (person, None) and approve:
                refusal = "whoever runs the agent cannot approve its changes"
            elif seen_seal != row["seal"] or seal(row) != row["seal"]:
                refusal = "this is not the change you were shown"
            else:
                return self._count(db, row, person, approve)
        raise NotAllowed(refusal)

    def mark_wrong(self, change_id: int, person: str) -> None:
        """A person found out later that a change was bad, although the checks saw nothing."""
        with self.store.transaction() as db:
            row = db.execute(
                "update changes set wrong = true where id = %s and not wrong"
                " and status in ('done', 'verified') returning *",
                (change_id,),
            ).fetchone()
            if row is None:
                raise NotAllowed("only a finished change can be marked as wrong")
            demote(db, row, f"{person} marked it as wrong")

    def raise_trust(self, key: Key, person: str, seen: Level) -> None:
        if person not in self.access.people or self.owner(key.agent) in (person, None):
            raise NotAllowed("whoever runs the agent cannot raise its trust")
        with self.store.transaction() as db:
            if problem := promote(db, key, person, seen):
                raise NotAllowed(problem)

    def owner(self, agent: str) -> str | None:
        known = self.access.agents.get(agent)
        return known.owner if known else None

    def _count(self, db: Any, row: Row, person: str, approve: bool) -> str:
        about = {"change": row["id"], "person": person, "seal": row["seal"]}
        if not approve:
            db.execute("update changes set status = 'rejected' where id = %s", (row["id"],))
            record(db, "rejected", about)
            return "rejected"
        db.execute(
            "insert into approvals (change_id, person, seal) values (%s, %s, %s) on conflict do nothing",
            (row["id"], person, row["seal"]),
        )
        given = db.execute(
            "select count(*) as n from approvals where change_id = %s", (row["id"],)
        ).fetchone()["n"]
        status = "ready" if given >= NEEDED[Outcome[row["outcome"]]] else "waiting"
        db.execute("update changes set status = %s where id = %s", (status, row["id"]))
        record(db, "approved", {**about, "approvals": given})
        return status


SEALED = (
    "version",
    "action",
    "proposal",
    "change_hash",
    "live_uid",
    "environment",
    "impact",
    "outcome",
    "policy",
)


def _insert(db: Any, row: Row, minutes: int) -> Row:
    columns = ", ".join(row)
    values = ", ".join(f"%({c})s" for c in row)
    saved: Row = db.execute(
        f"insert into changes ({columns}, expires_at)"
        f" values ({values}, now() + %(wait)s * interval '1 minute') returning *",
        {**row, "wait": minutes},
    ).fetchone()
    return saved


def seal(row: Row) -> str:
    """What an approval covers: the exact proposal and result, the live object, the decision and the rules."""
    body = json.dumps({k: row[k] for k in SEALED}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _shown(proposal: Proposal, plan: Plan, reasons: list[str]) -> dict[str, Any]:
    facts = plan.facts.model_dump(mode="json", exclude_defaults=True)
    before, after = plan.change.before or {}, plan.change.after or {}
    shown = {
        "operation": proposal.operation,
        "facts": facts,
        "reaches": list(plan.reaches),
        "reasons": reasons,
        "agent_reason": proposal.reason,
        "lines": [] if proposal.operation == "delete" else differences(before, after),
    }
    cleaned: dict[str, Any] = plain(redact(shown))
    return cleaned


def differences(
    before: Any, after: Any, before_shown: Any = None, after_shown: Any = None
) -> list[list[str]]:
    """[path, old, new] for every value that differs. A hidden value that changes is still listed."""
    old, new = _leaves(before), _leaves(after)
    old_shown = _leaves(redact(before) if before_shown is None else before_shown)
    new_shown = _leaves(redact(after) if after_shown is None else after_shown)

    def show(path: str, raw: dict[str, str], shown: dict[str, str]) -> str:
        return shown.get(path, HIDDEN) if path in raw else ""

    return [
        [path, show(path, old, old_shown), show(path, new, new_shown)]
        for path in sorted(old.keys() | new.keys())
        if old.get(path) != new.get(path)
    ]


def _leaves(value: Any, path: str = "") -> dict[str, str]:
    if isinstance(value, dict | list) and value:
        items = value.items() if isinstance(value, dict) else enumerate(value)
        return {p: v for k, item in items for p, v in _leaves(item, f"{path}/{k}").items()}
    return {path: value if isinstance(value, str) else json.dumps(value)}


def plain(value: Any) -> Any:
    """Makes invisible characters visible, so that text cannot be made to look like something else."""
    if isinstance(value, str):
        return "".join(
            c if c == "\n" or unicodedata.category(c)[0] != "C" else f"\\u{ord(c):04x}" for c in value
        )
    if isinstance(value, list):
        return [plain(v) for v in value]
    return {plain(k): plain(v) for k, v in value.items()} if isinstance(value, dict) else value
