"""Takes one change back. Only for operations that CI has shown to work; anything else goes to a person.

The old values are kept in memory only, because they may contain secrets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prodleash.live.api import ApiError, KubeApi
from prodleash.live.plan import Proposal, merge_patch, tidy

# A StatefulSet is missing on purpose: Kubernetes does not replace a pod that is stuck on a bad version.
SUPPORTED = {
    "patch": {"ConfigMap", "Service", "Deployment"},
    "create": {"ConfigMap", "Service", "Deployment"},
    "delete": {"ConfigMap", "Service", "Deployment"},
}
ATTEMPTS = 5


class CannotUndo(RuntimeError):
    pass


def difference(old: Any, new: Any) -> dict[str, Any]:
    """The JSON merge patch that turns `old` into `new`."""
    patch: dict[str, Any] = {key: None for key in old.keys() - new.keys()}
    for key, value in new.items():
        if key not in old:
            patch[key] = value
        elif isinstance(value, dict) and isinstance(old[key], dict):
            if inner := difference(old[key], value):
                patch[key] = inner
        elif value != old[key]:
            patch[key] = value
    return patch


@dataclass(frozen=True)
class Applied:
    """A change that was made, and what is needed to take it back."""

    proposal: Proposal
    before: dict[str, Any] | None
    after: dict[str, Any] | None  # as the cluster returned it

    def undo(self, api: KubeApi) -> None:
        p = self.proposal
        if p.kind not in SUPPORTED[p.operation]:
            raise CannotUndo(f"there is no tested way to undo a {p.operation} of a {p.kind}")
        try:
            if p.operation == "delete":
                assert self.before is not None
                api._send("POST", api.path(p.api_version, p.kind, p.namespace), json=self.before)
            elif p.operation == "create":
                assert self.after is not None
                exactly = {"uid": self.after["metadata"]["uid"]}
                body = {"preconditions": exactly, "propagationPolicy": "Background"}
                api._send("DELETE", api.path(p.api_version, p.kind, p.namespace, p.name), json=body)
            else:
                self._restore(api)
        except ApiError as error:
            raise CannotUndo(f"the cluster did not accept the undo ({error})") from error

    def _restore(self, api: KubeApi) -> None:
        p = self.proposal
        assert self.before is not None and self.after is not None
        made, after = difference(self.before, tidy(self.after)), tidy(self.after)
        back = difference(after, self.before)
        path = api.path(p.api_version, p.kind, p.namespace, p.name)
        for attempt in range(1, ATTEMPTS + 1):
            now = api._send("GET", path)
            if now["metadata"]["uid"] != self.after["metadata"]["uid"]:
                raise CannotUndo("the object was replaced in the meantime")
            if merge_patch(tidy(now), made) != tidy(now):
                raise CannotUndo("someone changed the same settings in the meantime")
            exactly = {k: now["metadata"][k] for k in ("uid", "resourceVersion")}
            patch = {**back, "metadata": {**(back.get("metadata") or {}), **exactly}}
            try:
                api._send("PATCH", path, json=patch, headers={"Content-Type": "application/merge-patch+json"})
                return
            except ApiError as error:
                # The cluster updates the status of a busy object all the time. Look again, then retry.
                if error.status != 409 or attempt == ATTEMPTS:
                    raise
