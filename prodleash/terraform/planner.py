"""Plans what agents propose, and decides. It reads the cloud and cannot change it.

One process for each target.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg.types.json import Jsonb

from prodleash.autonomy import Level
from prodleash.gateway.service import MINUTES_TO_APPROVE, seal
from prodleash.gateway.store import Row, Store, expire, record
from prodleash.gateway.trust import Key, level_of, stopped_by
from prodleash.impact import Impact, Outcome, required_outcome
from prodleash.live.plan import Refused
from prodleash.policy import POLICY_VERSION, Decision
from prodleash.redact import redact
from prodleash.targets import Target
from prodleash.terraform.plan import Fetch, Planned, Sandbox, TerraformProposal, make_plan, shown

MINUTES_TO_PLAN = 20


def needed(decision: Decision) -> Outcome:
    """A person approves every Terraform change, in every environment, whatever the agent's record."""
    return max(required_outcome(decision.impact, decision.environment), Outcome.ASK_ONE)


@dataclass(frozen=True)
class Planner:
    store: Store
    target_name: str
    target: Target
    sandbox: Sandbox
    fetch: Fetch

    def run_next(self) -> tuple[int, str, str] | None:
        """Handles one proposal. Returns (id, status, explanation), or None if there is nothing to do."""
        row = self._claim()
        if row is None:
            return None
        proposal = TerraformProposal.model_validate_json(row["proposal"])
        try:
            planned = make_plan(proposal.commit, self.target, self.sandbox, self.fetch, lock=False)
            self.sandbox.forget()
        except Refused as reason:
            return self._end(row, "refused", str(reason))
        if not planned.changes:
            return self._end(row, "done", "nothing to do: the cloud already matches this commit")
        return self._decide(row, proposal, planned)

    def _claim(self) -> Row | None:
        with self.store.transaction() as db:
            expire(db)
            if stopped_by(db):
                return None
            return db.execute(
                "update changes set started_at = now() where id = ("
                " select id from changes where target = %s and status = 'planning'"
                " and (started_at is null or started_at < now() - %s * interval '1 minute')"
                " order by id limit 1 for update skip locked) returning *",
                (self.target_name, MINUTES_TO_PLAN),
            ).fetchone()

    def _end(self, row: Row, status: str, result: str) -> tuple[int, str, str]:
        result = str(redact(result))
        with self.store.transaction() as db:
            db.execute(
                "update changes set status = %s, result = %s where id = %s and status = 'planning'",
                (status, result, row["id"]),
            )
            record(db, status, {"change": row["id"], "result": result})
        return row["id"], status, result

    def _decide(self, row: Row, proposal: TerraformProposal, planned: Planned) -> tuple[int, str, str]:
        decision = planned.decision
        outcome, reasons = needed(decision), list(decision.reasons)
        if outcome > required_outcome(decision.impact, decision.environment) or decision.impact is Impact.I0:
            reasons.append("a person approves every Terraform change")
        new = {
            "change_hash": planned.hash,
            "environment": decision.environment.value,
            "impact": decision.impact.name,
            "outcome": outcome.name,
            "policy": POLICY_VERSION,
        }
        new["seal"] = seal({**row, **new})
        with self.store.transaction() as db:
            shadow = level_of(db, Key.of({**row, **new})) is Level.SHADOW
            status = "blocked" if outcome is Outcome.BLOCK else "shadow" if shadow else "waiting"
            changed = db.execute(
                "update changes set change_hash = %(change_hash)s, environment = %(environment)s,"
                " impact = %(impact)s, outcome = %(outcome)s, policy = %(policy)s, seal = %(seal)s,"
                " shown = %(shown)s, status = %(status)s, started_at = null,"
                " expires_at = now() + %(wait)s * interval '1 minute'"
                " where id = %(id)s and status = 'planning'",
                {
                    **new, "status": status, "id": row["id"], "wait": MINUTES_TO_APPROVE,
                    "shown": Jsonb(shown(proposal, planned, reasons)),
                },
            ).rowcount  # fmt: skip
            if not changed:
                return row["id"], "expired", "it took too long to plan"
            about = {k: new[k] for k in ("environment", "impact", "outcome", "seal")}
            record(
                db, "planned",
                {"change": row["id"], "commit": proposal.commit, **about, "reasons": redact(reasons),
                 "policy_version": POLICY_VERSION},
            )  # fmt: skip
        return row["id"], status, f"{decision.impact.name} in {decision.environment.value}"
