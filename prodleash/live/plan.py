"""Turns an agent's proposal into the exact change, plus facts read from the cluster."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from prodleash.change import Facts, KubernetesChange, Strict
from prodleash.impact import Environment
from prodleash.live.api import ApiError, KubeApi
from prodleash.live.graph import OTHERS, UNDERSTOOD, WORKLOADS, Ref, Snapshot, ref
from prodleash.live.traffic import Traffic
from prodleash.targets import Target

NAME = r"^[a-z0-9]([a-z0-9.:_-]{0,251}[a-z0-9])?$"
NOISE = ("managedFields", "resourceVersion", "generation", "uid", "creationTimestamp", "selfLink")
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


class Refused(ValueError):
    """The proposal cannot be planned, so it goes no further."""


class Proposal(Strict):
    """What an agent sends. It names a change; it cannot state facts or an environment."""

    agent: str = Field(min_length=1, max_length=100)
    target: str
    reason: str = Field(default="", max_length=500)
    operation: Literal["create", "patch", "delete"]
    api_version: str = Field(pattern=r"^([a-z0-9]([a-z0-9.-]*[a-z0-9])?/)?v[a-z0-9]+$")
    kind: str = Field(pattern=r"^[A-Z][A-Za-z0-9]+$")
    name: str = Field(pattern=NAME)
    namespace: str | None = Field(default=None, pattern=NAME)
    patch: dict[str, Any] | None = None  # JSON merge patch
    manifest: dict[str, Any] | None = None

    @model_validator(mode="after")
    def matching_body(self) -> Self:
        if (self.patch is not None) != (self.operation == "patch"):
            raise ValueError("a patch operation, and only that, needs a patch")
        if (self.manifest is not None) != (self.operation == "create"):
            raise ValueError("a create operation, and only that, needs a manifest")
        return self


@dataclass(frozen=True)
class Plan:
    change: KubernetesChange
    facts: Facts
    environment: Environment
    reaches: tuple[str, ...]  # what it touches outside its target; such a change is judged as production
    affected: tuple[Ref, ...]  # the object itself and everything that may notice
    live_version: str | None  # uid and resourceVersion the plan was made against; None for a new object


def merge_patch(target: Any, patch: Any) -> Any:
    """RFC 7386."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def tidy(obj: dict[str, Any]) -> dict[str, Any]:
    """Drops what the cluster maintains by itself, so only real differences remain."""
    clean = {k: v for k, v in copy.deepcopy(obj).items() if k != "status"}
    meta = clean.get("metadata") or {}
    for key in NOISE:
        meta.pop(key, None)
    (meta.get("annotations") or {}).pop(LAST_APPLIED, None)
    return clean


def make_plan(proposal: Proposal, target: Target, api: KubeApi, traffic: Traffic) -> Plan:
    p = proposal
    if p.kind == "Secret":
        raise Refused("secret values do not pass through ProdLeash")
    if hidden := _bookkeeping(p.patch or p.manifest or {}):
        raise Refused(f"the proposal sets {', '.join(hidden)}, which only the cluster should write")
    try:
        _, namespaced = api.resource(p.api_version, p.kind)
    except ApiError as error:
        raise Refused(f"cannot look up {p.kind}: {error}") from error
    _inside(target, p, namespaced)
    namespace = p.namespace if namespaced else None

    live: dict[str, Any] | None = None
    if p.operation != "create":
        try:
            live = api.get(p.api_version, p.kind, namespace, p.name)
        except ApiError as error:
            raise Refused(f"cannot read {p.kind}/{p.name}: {error}") from error

    unknown: list[str] = []
    standard = (WORKLOADS | OTHERS).get(p.kind)
    if standard and _group(standard) != _group(p.api_version):
        unknown.append(f"what a {p.kind} from {p.api_version} is")
    after = _after(p, namespace, live, api, unknown)
    snapshot = Snapshot(api)
    facts, affected = _facts(p, namespace, live, after, target, api, snapshot, traffic, unknown)
    outside = {r for r in affected if r.namespace and r.namespace not in target.namespaces}
    if after is not None:
        outside |= set(snapshot.reached_from(Ref(p.kind, namespace or "", p.name), after, target.namespaces))
    environment = Environment.PROD if outside else target.environment
    before = tidy(live) if live is not None else None
    labels = ((live or after or {}).get("metadata") or {}).get("labels") or {}
    named: dict[str, Any] = {"apiVersion": p.api_version, "kind": p.kind, "name": p.name, "labels": labels}
    if namespace:
        named["namespace"] = namespace
    change = KubernetesChange(operation=p.operation, object=named, before=before, after=after)
    meta = (live or {}).get("metadata") or {}
    version = f"{meta['uid']}/{meta['resourceVersion']}" if live is not None else None
    start = Ref(p.kind, namespace or "", p.name)
    return Plan(
        change=change,
        facts=facts,
        environment=environment,
        reaches=tuple(f"{r} in {r.namespace}" for r in sorted(outside)),
        affected=tuple(sorted({start, *affected, *outside})),
        live_version=version,
    )


def _bookkeeping(body: dict[str, Any]) -> list[str]:
    """Fields that `tidy` leaves out. A proposal may not set them, because nobody would see it."""
    meta = body.get("metadata", {})
    if not isinstance(meta, dict) or not isinstance(notes := meta.get("annotations") or {}, dict):
        return ["metadata"]
    found = [k for k in ("status",) if k in body] + [k for k in NOISE if k in meta]
    return found + [LAST_APPLIED] * (LAST_APPLIED in notes)


def _group(api_version: str) -> str:
    return api_version.rpartition("/")[0]


def _inside(target: Target, p: Proposal, namespaced: bool) -> None:
    """The object must belong to the target, so an agent cannot pass production off as dev."""
    if namespaced:
        if p.namespace is None:
            raise Refused(f"{p.kind} needs a namespace")
        if p.namespace not in target.namespaces:
            raise Refused(f"namespace {p.namespace} is not part of target {p.target}")
    elif p.kind == "Namespace":
        if p.name not in target.namespaces:
            raise Refused(f"namespace {p.name} is not part of target {p.target}")
    elif not target.cluster_wide:
        raise Refused(f"{p.kind} affects the whole cluster, and target {p.target} does not cover that")


def _after(
    p: Proposal, namespace: str | None, live: dict[str, Any] | None, api: KubeApi, unknown: list[str]
) -> dict[str, Any] | None:
    if p.operation == "delete":
        return None
    if p.manifest is not None:
        meta = p.manifest.get("metadata") or {}
        stated = (p.manifest.get("apiVersion"), p.manifest.get("kind"), meta.get("name"))
        if stated != (p.api_version, p.kind, p.name) or meta.get("namespace", namespace) != namespace:
            raise Refused("the manifest describes a different object from the proposal")
        guess = tidy(p.manifest)
    else:
        guess = merge_patch(tidy(live or {}), p.patch)
    try:
        if p.manifest is not None:
            return tidy(api.dry_run_create(p.api_version, p.kind, namespace, p.manifest))
        return tidy(api.dry_run_patch(p.api_version, p.kind, namespace, p.name, p.patch or {}))
    except ApiError as error:
        if error.status != 403:
            raise Refused(f"the cluster would not accept this change: {error}") from error
    unknown.append("what the cluster would store, because a dry run is not permitted")
    return guess


def _facts(
    p: Proposal, namespace: str | None, live: dict[str, Any] | None, after: dict[str, Any] | None,
    target: Target, api: KubeApi, snapshot: Snapshot, traffic: Traffic, unknown: list[str],
) -> tuple[Facts, set[Ref]]:  # fmt: skip
    start = Ref(p.kind, namespace or "", p.name)
    affected: set[Ref] = set()
    if p.kind == "CustomResourceDefinition":
        affected |= _instances(live or {}, api, unknown)
    elif p.kind not in UNDERSTOOD:
        unknown.append(f"what depends on a {p.kind}")
    else:
        # Both sides count: an edit can disturb what it stops selecting and what it starts selecting.
        for side in (live, after):
            if side is not None:
                affected |= set(snapshot.affected_by(start, side))
    if snapshot.unreadable:
        unknown.append(f"dependencies through {', '.join(snapshot.unreadable)}")

    values: dict[str, Any] = {"dependents": tuple(sorted(str(r) for r in affected))}
    touched = affected if p.operation == "create" else affected | {start}
    rates = {r: traffic.of(r.namespace, r.name) for r in sorted(touched) if r.kind == "Service"}
    if any(rate is None and not _seen_through_others(r, rates, snapshot) for r, rate in rates.items()):
        unknown.append("requests_per_second")
    elif rates:
        values["requests_per_second"] = round(sum(r for r in rates.values() if r is not None), 2)

    values |= _stored_data(start, snapshot, target)
    spec = (after or live or {}).get("spec") or {}
    if p.kind == "Service" and after is not None:
        selector = spec.get("selector")
        if selector:
            values["pods_matched_after"] = snapshot.pods_matching(namespace or "", {"matchLabels": selector})
    return Facts(**values, unknown=tuple(unknown)), affected


def _seen_through_others(service: Ref, rates: dict[Ref, float | None], snapshot: Snapshot) -> bool:
    """A database has no request count of its own. It is covered if everything that uses it has one."""
    users = [u for u in snapshot.users_of(service) if u.kind in WORKLOADS]
    return bool(users) and all(
        any(rates.get(s) is not None for s in snapshot.services_of(user)) for user in users
    )


def _stored_data(start: Ref, snapshot: Snapshot, target: Target) -> dict[str, Any]:
    """Whether data is at risk. For kinds we cannot judge, nothing is said, and the rules assume data."""
    if start.kind not in ("PersistentVolumeClaim", "Namespace", "StatefulSet") or snapshot.unreadable:
        return {}
    bound = []
    for claim in snapshot.claims_of(start):
        status = snapshot.objects[claim].get("status") or {}
        if status.get("phase") != "Pending":  # a claim that never got a disk cannot hold anything
            bound.append((claim, (status.get("capacity") or {}).get("storage", "an unknown amount")))
    if not bound:
        return {"stored_data": "none"}
    sizes = ", ".join(f"up to {size} in {claim}" for claim, size in bound)
    recreated = [target.recreatable.get(f"{c.namespace}/{c.name}") for c, _ in bound]
    values = {"stored_data": sizes}
    if all(recreated):
        values["recreated_by"] = ", ".join(sorted({str(r) for r in recreated}))
    return values


def _instances(definition: dict[str, Any], api: KubeApi, unknown: list[str]) -> set[Ref]:
    spec = definition.get("spec") or {}
    kind = (spec.get("names") or {}).get("kind", "")
    served = [v["name"] for v in spec.get("versions") or [] if v.get("served")]
    try:
        return {ref(kind, obj) for obj in api.list(f"{spec['group']}/{served[0]}", kind)}
    except (ApiError, KeyError, IndexError):
        unknown.append(f"which {kind} objects exist")
        return set()
