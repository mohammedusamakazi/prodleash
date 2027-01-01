"""Carries out approved Terraform changes. It never uses the plan that people saw: it makes its
own, and applies that one only if it is the same. See docs/adr/0008-the-executor-plans-again.md.

Nothing is taken back and nothing is repeated. What does not end cleanly goes to a person.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from typing import ClassVar

from prodleash.executor import Void, Worker
from prodleash.gateway.store import Row
from prodleash.impact import Outcome
from prodleash.live.plan import Refused
from prodleash.redact import redact
from prodleash.terraform.plan import (
    Fetch,
    Planned,
    Sandbox,
    SandboxFailed,
    TerraformProposal,
    make_plan,
    shown,
)
from prodleash.terraform.planner import needed

STALE = "apply failed: Error: Saved plan is stale"  # OpenTofu says this before it touches anything


@dataclass(frozen=True)
class TerraformExecutor(Worker):
    sandbox: Sandbox
    fetch: Fetch

    lost_minutes: ClassVar[int] = 120  # longer than every time limit of the sandbox together

    def run_next(self) -> tuple[int, str, str] | None:
        """Handles one approved change. Returns (id, status, explanation), or None if there is none."""
        claimed = self._claim()
        if claimed is None:
            return None
        row, approvals = claimed
        try:
            planned = self._check(row, approvals)
        except (Void, Refused) as reason:
            self._forget()
            return self._finish(row, "void", str(reason))
        return self._finish(row, *self._apply(planned))

    def _check(self, row: Row, approvals: list[Row]) -> Planned:
        people = self._approvals(row, approvals)
        proposal = TerraformProposal.model_validate_json(row["proposal"])
        if proposal.target != self.target_name:
            raise Void("the change belongs to another target")
        planned = make_plan(proposal.commit, self.target, self.sandbox, self.fetch, lock=True)
        if not planned.changes:
            raise Void("there is nothing left to do")
        if planned.hash != row["change_hash"]:
            raise Void("the plan is not the one that was approved, because the cloud has changed since")
        now = shown(proposal, planned, [])
        if any(row["shown"].get(k) != now[k] for k in ("commit", "resources", "lines", "left_out")):
            raise Void("people were shown something else than this plan")
        if planned.decision.environment.value != row["environment"]:
            raise Void("the change now reaches another environment")
        self._level(row, planned.decision.environment)
        self._enough(max(needed(planned.decision), Outcome[row["outcome"]]), people)
        return planned

    def _apply(self, planned: Planned) -> tuple[str, str]:
        try:
            answer = self.sandbox.apply(planned.id)
        except SandboxFailed as failed:
            # Without a clear answer some of it may have happened, so it is never repeated.
            return ("unclear" if failed.started else "failed"), str(redact(str(failed)))
        problem, left = str(redact(answer["problem"])), answer["left"]
        if problem.startswith(STALE):
            return "void", "the state of the cloud changed at the last moment; nothing was applied"
        if problem:
            return "escalated", f"only part of it may be applied, so a person has to look: {problem}"
        if left is not False:
            return "escalated", "applied, but a new plan still finds changes"
        return "done", "applied exactly as approved, and nothing is left to change"

    def _forget(self) -> None:
        with suppress(SandboxFailed):  # a sandbox that is gone holds no plan
            self.sandbox.forget()
