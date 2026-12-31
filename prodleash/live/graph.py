"""What depends on what in a cluster: "if this changes, who may notice?"

Follows selectors, volume and configuration references, routes, and service names in settings. It cannot see
dependencies that exist only inside a program or outside the cluster.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from prodleash.live.api import ApiError, KubeApi

WORKLOADS = {
    "Deployment": "apps/v1",
    "StatefulSet": "apps/v1",
    "DaemonSet": "apps/v1",
    "CronJob": "batch/v1",
    "Job": "batch/v1",
    "Pod": "v1",
}
OTHERS = {
    "Service": "v1",
    "ConfigMap": "v1",
    "PersistentVolumeClaim": "v1",
    "Ingress": "networking.k8s.io/v1",
    "HTTPRoute": "gateway.networking.k8s.io/v1",
}
# Kinds whose dependents this module can work out. For any other kind they are reported as unknown.
UNDERSTOOD = {
    *WORKLOADS, "Service", "ConfigMap", "PersistentVolumeClaim", "PersistentVolume", "ServiceAccount",
    "Namespace", "Node", "Ingress", "HTTPRoute", "HorizontalPodAutoscaler", "PodDisruptionBudget",
    "NetworkPolicy",
}  # fmt: skip


class Ref(NamedTuple):
    kind: str
    namespace: str
    name: str

    def __str__(self) -> str:
        return f"{self.kind}/{self.name}"


def ref(kind: str, obj: dict[str, Any]) -> Ref:
    meta = obj.get("metadata") or {}
    return Ref(kind, meta.get("namespace") or "", meta.get("name") or "")


def pod_template(kind: str, obj: dict[str, Any]) -> dict[str, Any]:
    if kind == "Pod":
        return obj
    spec = obj.get("spec") or {}
    if kind == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    template: dict[str, Any] = spec.get("template") or {}
    return template


def labels(obj: dict[str, Any]) -> dict[str, str]:
    return (obj.get("metadata") or {}).get("labels") or {}


def matches(selector: dict[str, Any] | None, have: dict[str, str]) -> bool:
    """A LabelSelector. An empty one selects everything; a missing one selects nothing."""
    if selector is None:
        return False
    if any(have.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for rule in selector.get("matchExpressions") or []:
        key, values = rule.get("key"), rule.get("values") or []
        ok = {
            "In": have.get(key) in values,
            "NotIn": have.get(key) not in values,
            "Exists": key in have,
            "DoesNotExist": key not in have,
        }.get(rule.get("operator"), True)
        if not ok:
            return False
    return True


def _walk(value: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from _walk(item)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def mentions(service: Ref, namespace: str, value: Any) -> bool:
    """Does any text contain the service's address, as it would be written in this namespace?"""
    name, space = re.escape(service.name), re.escape(service.namespace)
    address = rf"{name}\.{space}"
    if namespace == service.namespace:
        address = rf"{name}(\.{space}|(?!\.))"
    pattern = re.compile(rf"(?<![\w.-]){address}(?![\w-])", re.IGNORECASE)
    return any(pattern.search(text) for text in _strings(value))


def _hosts(route: dict[str, Any]) -> set[str]:
    """Host names a route answers to. "*" when it names none, because it then answers to all of them."""
    spec = route.get("spec") or {}
    if "hostnames" in spec or "parentRefs" in spec:
        return set(spec.get("hostnames") or ["*"])
    return {rule.get("host") or "*" for rule in spec.get("rules") or [{}]}


def _overlap(ours: set[str], theirs: set[str]) -> bool:
    def covers(a: str, b: str) -> bool:
        return a == b or (a.startswith("*") and b.endswith(a[1:]))

    return any(covers(a, b) or covers(b, a) for a in ours for b in theirs)


def references(template: dict[str, Any]) -> set[tuple[str, str]]:
    """(kind, name) of everything a pod template mounts, reads or runs as."""
    spec = template.get("spec") or {}
    found = {("ServiceAccount", str(spec.get("serviceAccountName") or "default"))}
    for key, item in _walk(spec):
        if key in ("configMapRef", "configMapKeyRef", "configMap") and isinstance(item, dict):
            found.add(("ConfigMap", str(item.get("name"))))
        elif key == "persistentVolumeClaim" and isinstance(item, dict):
            found.add(("PersistentVolumeClaim", str(item.get("claimName"))))
    return found


class Snapshot:
    """The objects that matter for dependencies, read once so that one decision sees one state."""

    def __init__(self, api: KubeApi) -> None:
        self.objects: dict[Ref, dict[str, Any]] = {}
        self.unreadable: list[str] = []
        for kind, version in (WORKLOADS | OTHERS).items():
            try:
                for obj in api.list(version, kind):
                    self.objects[ref(kind, obj)] = obj
            except ApiError as error:
                if error.status != 404:  # 404: this cluster does not have the kind, so there are none
                    self.unreadable.append(kind)

    def of(self, *kinds: str) -> Iterator[tuple[Ref, dict[str, Any]]]:
        return ((r, o) for r, o in self.objects.items() if r.kind in kinds)

    def workloads(self) -> Iterator[tuple[Ref, dict[str, Any]]]:
        """Every workload once: a pod or job is left out only if its maker is listed itself."""
        for r, obj in self.of(*WORKLOADS):
            owners = (obj.get("metadata") or {}).get("ownerReferences") or []
            if not any(self._owner(r.namespace, o) in self.objects for o in owners):
                yield r, pod_template(r.kind, obj)

    @staticmethod
    def _owner(namespace: str, owner: dict[str, Any]) -> Ref:
        kind, name = str(owner.get("kind")), str(owner.get("name"))
        if kind == "ReplicaSet":  # made by a Deployment, and named after it
            return Ref("Deployment", namespace, name.rpartition("-")[0])
        return Ref(kind, namespace, name)

    def affected_by(self, start: Ref, obj: dict[str, Any]) -> list[Ref]:
        """Everything that may notice a change to `start`, near and far."""
        seen, queue = {start}, [(start, obj)]
        while queue:
            current, body = queue.pop()
            for found in self._next(current, body):
                if found not in seen:
                    seen.add(found)
                    queue.append((found, self.objects.get(found, {})))
        return sorted(seen - {start})

    def _next(self, r: Ref, obj: dict[str, Any]) -> Iterator[Ref]:
        spec = obj.get("spec") or {}
        if r.kind in ("ConfigMap", "PersistentVolumeClaim", "ServiceAccount"):
            for user, template in self.workloads():
                if user.namespace == r.namespace and (r.kind, r.name) in references(template):
                    yield user
            if r.kind == "PersistentVolumeClaim":
                yield from (s for s in self._sets() if r in self.claims_of(s))
        elif r.kind == "PersistentVolume":
            claim = spec.get("claimRef") or {}
            if claim:
                yield Ref("PersistentVolumeClaim", claim.get("namespace", ""), claim.get("name", ""))
        elif r.kind == "Service":
            yield from self._routes_to(r)
            yield from self._mentions(r)
        elif r.kind == "Namespace":
            yield from (
                x for x in self.objects if x.namespace == r.name and x.kind not in ("Pod", "ConfigMap")
            )
        elif r.kind == "Node":
            for pod, body in self.of("Pod"):
                if (body.get("spec") or {}).get("nodeName") == r.name:
                    yield pod
        elif r.kind == "HorizontalPodAutoscaler":
            goal = spec.get("scaleTargetRef") or {}
            yield Ref(str(goal.get("kind")), r.namespace, str(goal.get("name")))
        elif r.kind in ("PodDisruptionBudget", "NetworkPolicy"):
            selector = spec.get("selector") if r.kind == "PodDisruptionBudget" else spec.get("podSelector")
            for user, template in self.workloads():
                if user.namespace == r.namespace and matches(selector, labels(template)):
                    yield user
        if r.kind in WORKLOADS:
            yield from self.services_for(r.namespace, labels(pod_template(r.kind, obj)))

    def users_of(self, service: Ref) -> set[Ref]:
        """Workloads that use a service directly, or through a ConfigMap they read."""
        found: set[Ref] = set()
        for user in self._mentions(service):
            found |= set(self._next(user, {})) if user.kind == "ConfigMap" else {user}
        return found

    def services_of(self, workload: Ref) -> list[Ref]:
        template = pod_template(workload.kind, self.objects.get(workload, {}))
        return list(self.services_for(workload.namespace, labels(template)))

    def _sets(self) -> Iterator[Ref]:
        return (r for r, _ in self.of("StatefulSet"))

    def services_for(self, namespace: str, pod_labels: dict[str, str]) -> Iterator[Ref]:
        for r, obj in self.of("Service"):
            selector = (obj.get("spec") or {}).get("selector")
            if r.namespace == namespace and selector and matches({"matchLabels": selector}, pod_labels):
                yield r

    def _routes_to(self, service: Ref) -> Iterator[Ref]:
        for r, obj in self.of("Ingress"):
            backends = [i for k, i in _walk(obj.get("spec")) if k == "service" and isinstance(i, dict)]
            if r.namespace == service.namespace and any(b.get("name") == service.name for b in backends):
                yield r
        for r, obj in self.of("HTTPRoute"):
            for rule in (obj.get("spec") or {}).get("rules") or []:
                for backend in rule.get("backendRefs") or []:
                    if (backend.get("namespace") or r.namespace, backend.get("name")) == service[1:]:
                        yield r

    def _mentions(self, service: Ref) -> Iterator[Ref]:
        """Workloads and ConfigMaps whose settings contain the service's address."""
        for user, template in self.workloads():
            if mentions(service, user.namespace, template.get("spec")):
                yield user
        for r, obj in self.of("ConfigMap"):
            if mentions(service, r.namespace, obj.get("data")):
                yield r

    def reached_from(self, r: Ref, after: dict[str, Any], inside: tuple[str, ...]) -> list[Ref]:
        """Services and routes outside `inside` that the new version points at or competes with."""
        body: dict[str, Any] = {k: v for k, v in after.items() if k not in ("metadata", "status")}
        if r.kind in WORKLOADS:  # the address may be in a ConfigMap that it reads
            for kind, name in references(pod_template(r.kind, after)):
                if kind == "ConfigMap":
                    body[f"ConfigMap/{name}"] = self.objects.get(Ref(kind, r.namespace, name), {}).get("data")
        found = [
            s for s, _ in self.of("Service") if s.namespace not in inside and mentions(s, r.namespace, body)
        ]
        if r.kind in ("Ingress", "HTTPRoute"):
            mine = _hosts(after)
            for other, obj in self.of("Ingress", "HTTPRoute"):
                if other.namespace not in inside and _overlap(mine, _hosts(obj)):
                    found.append(other)
        return sorted(found)

    def claims_of(self, owner: Ref) -> list[Ref]:
        """Volume claims that hold an object's data."""
        claims = [r for r, _ in self.of("PersistentVolumeClaim")]
        if owner.kind == "PersistentVolumeClaim":
            return [r for r in claims if r == owner]
        if owner.kind == "Namespace":
            return [r for r in claims if r.namespace == owner.name]
        if owner.kind == "StatefulSet":
            templates = (self.objects.get(owner, {}).get("spec") or {}).get("volumeClaimTemplates") or []
            names = [re.escape(t["metadata"]["name"]) for t in templates]
            pattern = re.compile(rf"({'|'.join(names)})-{re.escape(owner.name)}-\d+")
            return [
                r for r in claims if names and r.namespace == owner.namespace and pattern.fullmatch(r.name)
            ]
        return []

    def pods_matching(self, namespace: str, selector: dict[str, Any] | None) -> int:
        return sum(p.namespace == namespace and matches(selector, labels(o)) for p, o in self.of("Pod"))
