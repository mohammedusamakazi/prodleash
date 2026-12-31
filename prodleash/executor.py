"""The only part that changes anything. One process per target, each with its own credentials.

It does not take the gateway's word: it plans and decides again, and stops if the answer has become stricter
or the object has changed. The write names the exact version that was checked, so nothing can slip in between.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prodleash.gateway.service import NEEDED, seal
from prodleash.gateway.store import Row, Store, expire, record
from prodleash.impact import Environment, Outcome
from prodleash.live.api import ApiError, KubeApi
from prodleash.live.plan import Plan, Proposal, Refused, make_plan
from prodleash.live.traffic import Traffic
from prodleash.policy import POLICY_VERSION, decide
from prodleash.targets import Target


class Void(RuntimeError):
    """The approval no longer covers what would happen now."""


@dataclass(frozen=True)
class Executor:
    store: Store
    target_name: str
    target: Target
    api: KubeApi
    traffic: Traffic

    def run_next(self) -> tuple[int, str, str] | None:
        """Handles one ready change. Returns (id, status, explanation), or None if there is nothing to do."""
        claimed = self._claim()
        if claimed is None:
            return None
        row, approvals = claimed
        try:
            proposal, plan = self._check(row, approvals)
        except (Void, Refused, ApiError) as reason:
            return self._finish(row, "void", str(reason))
        try:
            write(self.api, proposal, plan)
        except ApiError as error:
            if error.status == 409:
                return self._finish(row, "void", "the object changed at the last moment")
            # Without a clear answer the change may or may not have happened, so it is never repeated.
            unclear = error.status == 0 or error.status >= 500
            return self._finish(row, "unclear" if unclear else "failed", str(error))
        return self._finish(row, "done", "applied exactly as approved")

    def _claim(self) -> tuple[Row, list[Row]] | None:
        with self.store.transaction() as db:
            expire(db)
            lost = db.execute(
                "update changes set status = 'unclear', result = 'the executor stopped half-way'"
                " where target = %s and status = 'running' and started_at < now() - interval '10 minutes'"
                " returning id",
                (self.target_name,),
            ).fetchall()
            for item in lost:
                record(db, "unclear", {"change": item["id"], "result": "the executor stopped half-way"})
            row = db.execute(
                "update changes set status = 'running', started_at = now() where id = ("
                " select id from changes where target = %s and status = 'ready' order by id limit 1"
                " for update skip locked) returning *",
                (self.target_name,),
            ).fetchone()
            if row is None:
                return None
            record(db, "started", {"change": row["id"], "seal": row["seal"]})
            return row, db.execute("select * from approvals where change_id = %s", (row["id"],)).fetchall()

    def _check(self, row: Row, approvals: list[Row]) -> tuple[Proposal, Plan]:
        if row["policy"] != POLICY_VERSION:
            raise Void("the rules have changed since the decision")
        if seal(row) != row["seal"]:
            raise Void("the stored change is not the one that was decided on")
        people = {a["person"] for a in approvals if a["seal"] == row["seal"]}
        proposal = Proposal.model_validate_json(row["proposal"])
        if proposal.target != self.target_name:
            raise Void("the change belongs to another target")
        plan = make_plan(proposal, self.target, self.api, self.traffic)
        uid = plan.live_version.partition("/")[0] if plan.live_version else None
        decision = decide(plan.change, plan.facts, plan.environment)
        # A new object has nothing to compare with, and the cluster may fill in different generated values.
        if uid != row["live_uid"] or (
            proposal.operation != "create" and decision.change_hash != row["change_hash"]
        ):
            raise Void("the live object has changed since the decision")
        if plan.environment is Environment.PROD and row["environment"] != Environment.PROD:
            raise Void("the change now reaches production")
        required = max(decision.outcome, Outcome[row["outcome"]])
        if required is Outcome.BLOCK:
            raise Void("the change is blocked")
        if len(people) < NEEDED[required]:
            raise Void(f"it needs {NEEDED[required]} approvals and has {len(people)}")
        return proposal, plan

    def _finish(self, row: Row, status: str, result: str) -> tuple[int, str, str]:
        with self.store.transaction() as db:
            db.execute(
                "update changes set status = %s, result = %s where id = %s", (status, result, row["id"])
            )
            record(db, status, {"change": row["id"], "seal": row["seal"], "result": result})
        return row["id"], status, result


def write(api: KubeApi, proposal: Proposal, plan: Plan) -> None:
    p = proposal
    if p.operation == "create":
        api._send("POST", api.path(p.api_version, p.kind, p.namespace), json=p.manifest)
        return
    assert plan.live_version
    uid, _, version = plan.live_version.partition("/")
    path = api.path(p.api_version, p.kind, p.namespace, p.name)
    exactly = {"uid": uid, "resourceVersion": version}
    if p.operation == "delete":
        api._send("DELETE", path, json={"preconditions": exactly, "propagationPolicy": "Background"})
        return
    patch: dict[str, Any] = dict(p.patch or {})
    patch["metadata"] = {**(patch.get("metadata") or {}), **exactly}
    api._send("PATCH", path, json=patch, headers={"Content-Type": "application/merge-patch+json"})
