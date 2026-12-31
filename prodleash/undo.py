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


def take_back(before: dict[str, Any], after: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """The patch that returns `before` where the change touched it, and keeps what others added since."""
    patch: dict[str, Any] = {key: value for key, value in before.items() if key not in after}
    for key, value in after.items():
        if value == before.get(key, _ABSENT):
            continue
        inner = isinstance(value, dict) and isinstance(now.get(key), dict)
        if key in before:
            old = before[key]
            both = inner and isinstance(old, dict)
            patch[key] = take_back(old, value, now[key]) if both else old
        else:
            # A map this change added is removed whole, unless someone has put something else into it.
            patch[key] = take_back({}, value, now[key]) if inner and now[key] != value else None
    return patch


_ABSENT = object()
# Written by Kubernetes itself after a change to a Deployment.
_AUTOMATIC = {"metadata": {"annotations": {"deployment.kubernetes.io/revision": None}}}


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
                now = api._send("GET", api.path(p.api_version, p.kind, p.namespace, p.name))
                if _settled(now) != _settled(self.after):
                    raise CannotUndo("someone changed the new object in the meantime")
                exactly = {k: now["metadata"][k] for k in ("uid", "resourceVersion")}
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
        path = api.path(p.api_version, p.kind, p.namespace, p.name)
        for attempt in range(1, ATTEMPTS + 1):
            now = api._send("GET", path)
            if now["metadata"]["uid"] != self.after["metadata"]["uid"]:
                raise CannotUndo("the object was replaced in the meantime")
            if merge_patch(tidy(now), made) != tidy(now):
                raise CannotUndo("someone changed the same settings in the meantime")
            exactly = {k: now["metadata"][k] for k in ("uid", "resourceVersion")}
            back = take_back(self.before, after, tidy(now))
            patch = {**back, "metadata": {**(back.get("metadata") or {}), **exactly}}
            try:
                api._send("PATCH", path, json=patch, headers={"Content-Type": "application/merge-patch+json"})
                return
            except ApiError as error:
                # The cluster updates the status of a busy object all the time. Look again, then retry.
                if error.status != 409 or attempt == ATTEMPTS:
                    raise


def _settled(obj: dict[str, Any]) -> dict[str, Any]:
    """The object without what Kubernetes adds by itself."""
    clean: dict[str, Any] = merge_patch(tidy(obj), _AUTOMATIC)
    if not clean["metadata"]["annotations"]:
        del clean["metadata"]["annotations"]
    return clean
