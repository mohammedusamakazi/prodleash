"""Did a change make anything worse? Compares what was healthy before with the same things afterwards.

Looks at rollouts, ready pods and traffic. It does not see wrong answers, slow answers or lost data.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from prodleash.live.api import ApiError, KubeApi
from prodleash.live.graph import WORKLOADS, Ref, labels, matches, ref
from prodleash.live.traffic import Traffic

ROLLS_OUT = ("Deployment", "StatefulSet", "DaemonSet")
ENOUGH_TRAFFIC = 1.0  # requests per second; below this a drop means little
KEEPS_AT_LEAST = 0.5


@dataclass(frozen=True)
class Baseline:
    """What was healthy before the change. What was already broken is left out: the change is not to blame."""

    rolled_out: tuple[Ref, ...] = ()
    serving: tuple[Ref, ...] = ()
    traffic: dict[Ref, float] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.rolled_out or self.serving or self.traffic)


@dataclass(frozen=True)
class Reading:
    worse: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    down: bool = False  # a service that had pods has none


def baseline(refs: Iterable[Ref], api: KubeApi, traffic: Traffic) -> Baseline:
    things = sorted(set(refs))
    ready = _ready_pods(api, things)
    services = [r for r in things if r.kind == "Service"]
    rates = {
        r: rate for r in services if (rate := traffic.of(r.namespace, r.name)) and rate >= ENOUGH_TRAFFIC
    }
    return Baseline(
        rolled_out=tuple(r for r in things if r.kind in ROLLS_OUT and _problem(api, r) is None),
        serving=tuple(r for r in services if ready.get(r)),
        traffic=rates,
    )


def compare(before: Baseline, api: KubeApi, traffic: Traffic) -> Reading:
    worse, unknown, down = [], [], False
    try:
        for r in before.rolled_out:
            if problem := _problem(api, r):
                worse.append(f"{r} {problem}")
        ready = _ready_pods(api, before.serving)
        for r in before.serving:
            if not ready.get(r):
                worse.append(f"{r} has no ready pods")
                down = True
    except ApiError:
        unknown.append("the cluster could not be read")
    for r, rate in before.traffic.items():
        now = traffic.of(r.namespace, r.name)
        if now is None:
            unknown.append(f"the traffic of {r} is not known")
        elif now < rate * KEEPS_AT_LEAST:
            worse.append(f"{r} fell from {rate:.3g} to {now:.3g} requests per second")
    return Reading(tuple(worse), tuple(unknown), down)


def _problem(api: KubeApi, r: Ref) -> str | None:
    """Why a workload is not fully rolled out, or None if it is."""
    try:
        obj = api.get(WORKLOADS[r.kind], r.kind, r.namespace, r.name)
    except ApiError as error:
        if error.status == 404:
            return "is gone"
        raise
    status, spec = obj.get("status") or {}, obj.get("spec") or {}
    if status.get("observedGeneration", -1) < (obj.get("metadata") or {}).get("generation", 0):
        return "has not started rolling out"
    if r.kind == "DaemonSet":
        want = status.get("desiredNumberScheduled", 0)
        updated, ready = status.get("updatedNumberScheduled", 0), status.get("numberAvailable", 0)
    else:
        want = spec.get("replicas", 1)
        updated, ready = status.get("updatedReplicas", 0), status.get("availableReplicas", 0)
    if updated < want or ready < want or status.get("replicas", want) > want:
        return f"is not rolled out: {updated} of {want} updated, {ready} available"
    return None


def _ready_pods(api: KubeApi, things: Iterable[Ref]) -> dict[Ref, int]:
    services = [r for r in things if r.kind == "Service"]
    if not services:
        return {}
    pods = [(ref("Pod", p).namespace, labels(p)) for p in api.list("v1", "Pod") if _is_ready(p)]
    counts = {}
    for r in services:
        try:
            selector = (api.get("v1", "Service", r.namespace, r.name).get("spec") or {}).get("selector")
        except ApiError as error:
            if error.status != 404:
                raise
            selector = None
        wanted = {"matchLabels": selector} if selector else None
        counts[r] = sum(namespace == r.namespace and matches(wanted, have) for namespace, have in pods)
    return counts


def _is_ready(pod: dict[str, Any]) -> bool:
    if (pod.get("metadata") or {}).get("deletionTimestamp"):
        return False
    conditions = (pod.get("status") or {}).get("conditions") or []
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)
