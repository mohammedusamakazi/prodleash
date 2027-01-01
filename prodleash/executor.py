"""The only part that changes anything. One process per target, each with its own credentials.

It does not take the gateway's word: it plans and decides again, and stops if the answer has become stricter
or the object has changed. The write names the exact version that was checked, so nothing can slip in between.

Then it watches. If something that was healthy before gets worse, it takes the change back.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, ClassVar

from prodleash.autonomy import BAD, Level, outcome_for
from prodleash.gateway.service import NEEDED, seal
from prodleash.gateway.store import Row, Store, expire, record
from prodleash.gateway.trust import Key, demote, level_of, lock, stopped_by
from prodleash.impact import Environment, Outcome
from prodleash.live.api import ApiError, KubeApi
from prodleash.live.graph import Ref
from prodleash.live.health import ROLLS_OUT, Baseline, Reading, baseline, compare
from prodleash.live.plan import Plan, Proposal, Refused, make_plan
from prodleash.live.traffic import Traffic
from prodleash.policy import POLICY_VERSION, decide
from prodleash.targets import Target
from prodleash.undo import Applied, CannotUndo

DOWN_SECONDS = 10  # long enough not to be a hiccup


class Void(RuntimeError):
    """The approval no longer covers what would happen now."""


@dataclass(frozen=True)
class Worker:
    """What every executor does, whatever it changes."""

    store: Store
    target_name: str
    target: Target

    lost_minutes: ClassVar[int] = 10  # a change that shows no progress for so long has lost its executor

    def _claim(self) -> tuple[Row, list[Row]] | None:
        with self.store.transaction() as db:
            # One change at a time per target. Otherwise a problem could be blamed on the wrong one.
            db.execute("select pg_advisory_xact_lock(hashtextextended(%s, 1))", (self.target_name,))
            expire(db)
            lost = db.execute(
                "update changes set status = 'unclear', result = 'the executor stopped half-way'"
                " where target = %s and status in ('running', 'checking', 'undoing')"
                " and started_at < now() - %s * interval '1 minute' returning id",
                (self.target_name, self.lost_minutes),
            ).fetchall()
            for item in lost:
                record(db, "unclear", {"change": item["id"], "result": "the executor stopped half-way"})
            if stopped_by(db):
                return None
            busy = db.execute(
                "select 1 from changes where target = %s and status in ('running', 'checking', 'undoing')",
                (self.target_name,),
            ).fetchone()
            if busy:
                return None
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

    def _approvals(self, row: Row, approvals: list[Row]) -> int:
        """How many people approved exactly this change."""
        if row["policy"] != POLICY_VERSION:
            raise Void("the rules have changed since the decision")
        if seal(row) != row["seal"]:
            raise Void("the stored change is not the one that was decided on")
        return len({a["person"] for a in approvals if a["seal"] == row["seal"]})

    def _level(self, row: Row, environment: Environment) -> Level:
        """Asked at the last moment, because a person may have said stop."""
        with self.store.transaction() as db:
            if stopped_by(db):
                raise Void("a person has stopped all agent changes")
            level = level_of(db, Key.of({**row, "environment": environment.value}))
        if level is Level.SHADOW:
            raise Void("the agent is no longer trusted with this kind of change")
        return level

    @staticmethod
    def _enough(required: Outcome, people: int) -> None:
        if required is Outcome.BLOCK:
            raise Void("the change is blocked")
        if people < NEEDED[required]:
            raise Void(f"it needs {NEEDED[required]} approvals and has {people}")

    def _progress(self, row: Row, status: str, result: str) -> None:
        with self.store.transaction() as db:
            db.execute(
                "update changes set status = %s, result = %s, started_at = now() where id = %s",
                (status, result, row["id"]),
            )
            record(db, status, {"change": row["id"], "seal": row["seal"], "result": result})

    def _finish(self, row: Row, status: str, result: str) -> tuple[int, str, str]:
        with self.store.transaction() as db:
            lock(db, Key.of(row))  # before the audit lock, in the same order as everywhere else
            db.execute(
                "update changes set status = %s, result = %s where id = %s", (status, result, row["id"])
            )
            record(db, status, {"change": row["id"], "seal": row["seal"], "result": result})
            if status in BAD:
                demote(db, row, status)
        return row["id"], status, result


@dataclass(frozen=True)
class Executor(Worker):
    api: KubeApi
    traffic: Traffic
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep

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
            healthy = baseline(self._watched(proposal, plan), self.api, self.traffic)
            if proposal.operation == "create" and proposal.kind in ROLLS_OUT:  # it has to start as well
                new = Ref(proposal.kind, proposal.namespace or "", proposal.name)
                healthy = replace(healthy, rolled_out=(*healthy.rolled_out, new))
        except ApiError as error:
            return self._finish(row, "void", f"the health before the change could not be read ({error})")
        try:
            after = write(self.api, proposal, plan)
        except ApiError as error:
            if error.status == 409:
                return self._finish(row, "void", "the object changed at the last moment")
            # Without a clear answer the change may or may not have happened, so it is never repeated.
            unclear = error.status == 0 or error.status >= 500
            return self._finish(row, "unclear" if unclear else "failed", str(error))
        applied = Applied(proposal, plan.change.before, after)
        self._progress(row, "checking", "applied exactly as approved")
        return self._finish(row, *self._follow_up(row, applied, healthy))

    @staticmethod
    def _watched(proposal: Proposal, plan: Plan) -> list[Ref]:
        """What must stay healthy. An object that is being deleted is supposed to go away."""
        gone = proposal.operation == "delete"
        return [r for r in plan.affected if not (gone and (r.kind, r.name) == (proposal.kind, proposal.name))]

    def _follow_up(self, row: Row, applied: Applied, healthy: Baseline) -> tuple[str, str]:
        if not healthy:
            return "done", "applied exactly as approved; there was nothing to check"
        verdict = self._watch(healthy)
        if verdict.unknown and not verdict.worse:
            return "escalated", f"applied, but its health is not known: {'; '.join(verdict.unknown)}"
        if not verdict.worse:
            if applied.proposal.kind == "ConfigMap":
                return "done", "applied, and nothing got worse; pods may read it only when they restart"
            return "verified", "applied, and everything that was healthy still is"
        problem = "; ".join(verdict.worse)
        self._progress(row, "undoing", problem)
        try:
            applied.undo(self.api)
        except CannotUndo as reason:
            return "escalated", f"{problem}. Not undone: {reason}"
        if applied.proposal.operation == "create":  # taking it back means it is gone
            p = applied.proposal
            gone = Ref(p.kind, p.namespace or "", p.name)
            healthy = replace(healthy, rolled_out=tuple(r for r in healthy.rolled_out if r != gone))
        verdict = self._watch(healthy)
        if verdict.worse or verdict.unknown:
            still = "; ".join(verdict.worse + verdict.unknown)
            return "escalated", f"{problem}. Undone, but not healthy again: {still}"
        return "undone", f"{problem}. Undone, and healthy again"

    def _watch(self, healthy: Baseline) -> Reading:
        """Returns once all is well for long enough, or clearly is not."""
        start = up_since = self.clock()
        good_since: float | None = start
        while True:
            reading, now = compare(healthy, self.api, self.traffic), self.clock()
            if reading.worse or reading.unknown:
                good_since = None
            elif good_since is None:
                good_since = now
            if not reading.down:
                up_since = now
            if good_since is not None and now - good_since >= self.target.soak_seconds:
                return reading
            if now - up_since >= DOWN_SECONDS:
                return reading  # no need to wait while a service is down
            if good_since is None and now - start >= self.target.check_seconds:
                return reading
            self.sleep(2)

    def _check(self, row: Row, approvals: list[Row]) -> tuple[Proposal, Plan]:
        people = self._approvals(row, approvals)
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
        level = self._level(row, plan.environment)
        earned = outcome_for(level, decision.impact, plan.environment, self.target.unattended)
        self._enough(max(earned, Outcome[row["outcome"]]), people)
        return proposal, plan


def write(api: KubeApi, proposal: Proposal, plan: Plan) -> dict[str, Any] | None:
    """Makes the change, and returns the object as it is now."""
    p = proposal
    if p.operation == "create":
        return api._send("POST", api.path(p.api_version, p.kind, p.namespace), json=p.manifest)
    assert plan.live_version
    uid, _, version = plan.live_version.partition("/")
    path = api.path(p.api_version, p.kind, p.namespace, p.name)
    exactly = {"uid": uid, "resourceVersion": version}
    if p.operation == "delete":
        api._send("DELETE", path, json={"preconditions": exactly, "propagationPolicy": "Background"})
        return None
    patch: dict[str, Any] = dict(p.patch or {})
    patch["metadata"] = {**(patch.get("metadata") or {}), **exactly}
    return api._send("PATCH", path, json=patch, headers={"Content-Type": "application/merge-patch+json"})
