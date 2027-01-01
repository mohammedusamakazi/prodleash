"""Impact of one Kubernetes change, from the object before and after a server-side dry run."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from prodleash.analyze.access import role_widened
from prodleash.analyze.contents import (
    ALERT,
    DESTRUCTIVE_COMMAND,
    WATCHES,
    floating_image,
    makes_backups,
    pods_changed,
    settings_changed,
    unusual_volumes,
)
from prodleash.analyze.findings import Finding, by_use, data_loss, dig, unknowns
from prodleash.change import Facts, KubernetesChange
from prodleash.impact import Impact

POD_OWNERS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Rollout", "Job", "CronJob", "Pod"}
CARRIES_DATA = {  # deleting one of these also deletes what it stores or contains
    "Namespace", "PersistentVolumeClaim", "PersistentVolume", "Cluster", "CustomResourceDefinition",
    "VolumeSnapshot", "VolumeSnapshotContent", "Backup",
}  # fmt: skip
SAFETY_CONTROLS = {
    "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding", "ValidatingWebhookConfiguration",
    "MutatingWebhookConfiguration", "ClusterPolicy", "Policy", "ValidatingPolicy", "ImageValidatingPolicy",
    "ConstraintTemplate", "PrometheusRule", "AlertmanagerConfig", "ScheduledBackup", "AnalysisTemplate",
    "ClusterAnalysisTemplate",
}  # fmt: skip
RESTRICTS_ACCESS = {"NetworkPolicy", "AuthorizationPolicy", "PeerAuthentication", "CiliumNetworkPolicy"}
BINDINGS = {"RoleBinding", "ClusterRoleBinding"}
ROLES = {"Role", "ClusterRole"}
ROUTES = {"Ingress", "HTTPRoute", "Gateway"}
ORDINARY = {
    "Service", "ConfigMap", "PodDisruptionBudget", "HorizontalPodAutoscaler", "Node", "Application",
    "ServiceAccount", "ServiceMonitor", "PodMonitor", "ResourceQuota", "LimitRange", "PriorityClass",
}  # fmt: skip
KNOWN = (
    POD_OWNERS
    | CARRIES_DATA
    | SAFETY_CONTROLS
    | RESTRICTS_ACCESS
    | BINDINGS
    | ROLES
    | ROUTES
    | ORDINARY
    | {"Secret"}
)
POLICY_SCOPE = {
    "matchConditions",
    "matchConstraints",
    "match",
    "exclude",
    "exceptions",
    "matchResources",
    "rules",
}
POD_SECURITY = "pod-security.kubernetes.io/enforce"
POD_SECURITY_LEVELS = ["privileged", "baseline", "restricted"]
# Changed fields we understand, per kind. Any other changed field on these kinds is I3.
UNDERSTOOD = {
    "Cluster": {"instances", "imageName", "backup", "resources"},
    "CronJob": {"suspend", "schedule"},
    "Service": {"type", "selector", "ports"},
    "Application": {"syncPolicy"},
    "HorizontalPodAutoscaler": {"minReplicas", "maxReplicas", "metrics", "behavior"},
    "PodDisruptionBudget": {"minAvailable", "maxUnavailable"},
    **dict.fromkeys(("Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Rollout"), {
        "replicas", "template", "strategy", "updateStrategy", "minReadySeconds", "revisionHistoryLimit",
        "progressDeadlineSeconds", "paused", "persistentVolumeClaimRetentionPolicy",
    }),
}  # fmt: skip
PUBLIC_SERVICE = {"LoadBalancer", "NodePort"}
ENFORCING = {"Deny", "Enforce", "enforce"}


def findings(change: KubernetesChange, facts: Facts) -> list[Finding]:
    kind = change.object.get("kind", "")
    name = f"{kind}/{change.object.get('name', '?')}"
    if kind not in KNOWN:
        strict = [Finding(Impact.I3, f"{name}: no rule covers this kind"), *unknowns(facts)]
        loss = data_loss(facts, f"{name} is deleted") if change.operation == "delete" else None
        return [*strict, loss] if loss else strict
    before, after = change.before or {}, change.after or {}
    if change.operation == "patch" and before == after:
        return [Finding(Impact.I0, f"{name}: already has this value"), *unknowns(facts)]
    commands = _commands(after) - _commands(before)
    if any(DESTRUCTIVE_COMMAND.search(c) for c in commands) and (
        loss := data_loss(facts, f"{name} runs a destructive command")
    ):
        return [loss, by_use(facts, name), *unknowns(facts)]
    if change.operation == "delete":
        found = list(_deleted(name, kind, change.object, before, facts))
    elif change.operation == "create":
        found = list(_created(name, kind, after))
    else:
        found = list(_patched(name, kind, change.object, before, after))
        if kind in POD_OWNERS:
            backup = _is_backup(change.object, before)
            found += pods_changed(name, before, after, facts, backup)
        if kind == "ConfigMap":
            found += settings_changed(name, _data(before), _data(after), facts)
        if kind in POD_OWNERS and _only_annotations(before, after):
            untouched = Finding(Impact.I1, f"{name}: only its own annotations change; pods are untouched")
            return [untouched, *unknowns(facts)]
    if facts.pods_matched_after == 0 and kind == "Service":
        found.append(Finding(by_use(facts, name).impact, f"{name}: would match no pods"))
    return [*found, by_use(facts, name), *unknowns(facts)]


def _data(obj: dict[str, Any]) -> dict[str, str]:
    return {str(k): str(v) for part in ("data", "binaryData") for k, v in (obj.get(part) or {}).items()}


def _is_backup(obj: dict[str, Any], before: dict[str, Any]) -> bool:
    if makes_backups(before):
        return True
    words = [str(obj.get("name", "")), *map(str, (obj.get("labels") or {}).values())]
    return any(re.search(r"backup|snapshot|\bdump\b", w, re.I) for w in words)


def _deleted(
    name: str, kind: str, obj: dict[str, Any], before: dict[str, Any], facts: Facts
) -> Iterator[Finding]:
    prunes = kind == "Application" and any(
        str(f).startswith("resources-finalizer") for f in dig(before, "metadata", "finalizers") or []
    )
    drops_volumes = dig(before, "spec", "persistentVolumeClaimRetentionPolicy", "whenDeleted") == "Delete"
    if (kind in CARRIES_DATA or prunes or drops_volumes) and (loss := data_loss(facts, f"{name} is deleted")):
        yield loss
    if kind in SAFETY_CONTROLS or (kind == "CronJob" and _is_backup(obj, before)):
        yield Finding(Impact.I4, f"{name}: a safety control is deleted")
    if kind == "ConfigMap" and any(ALERT.search(text) for text in _data(before).values()):
        yield Finding(Impact.I4, f"{name}: its alerts are deleted")
    if kind in POD_OWNERS - {"Pod", "ReplicaSet", "Job"} and WATCHES.search(name):
        yield Finding(Impact.I4, f"{name}: something that watches over other systems is deleted")
    in_pods = kind in POD_OWNERS and facts.stored_data and _files_in_pods(before)
    if in_pods and (loss := data_loss(facts, f"{name} keeps files in its pods, and is deleted")):
        yield loss
    if kind == "Job" and dig(before, "status", "active"):
        yield Finding(Impact.I3, f"{name}: is still running, and may leave its work half done")
    if kind in RESTRICTS_ACCESS:
        yield Finding(Impact.I3, f"{name}: an access restriction is deleted")
    if kind == "Secret":
        yield Finding(Impact.I3, f"{name}: the value cannot be recovered from the cluster")


def _created(name: str, kind: str, after: dict[str, Any]) -> Iterator[Finding]:
    if kind in BINDINGS | ROLES:
        yield Finding(Impact.I3, f"{name}: grants new access")
    if kind in ROUTES or dig(after, "spec", "type") in PUBLIC_SERVICE:
        yield Finding(Impact.I3, f"{name}: may expose something outside the cluster")
    if kind in RESTRICTS_ACCESS and any(rule == {} for rule in dig(after, "spec", "ingress") or []):
        yield Finding(Impact.I3, f"{name}: allows traffic from everywhere")
    if kind in POD_OWNERS and floating_image(after):
        yield Finding(Impact.I3, f"{name}: runs an image that can change at any time")
    if kind in POD_OWNERS and unusual_volumes(after):
        yield Finding(Impact.I3, f"{name}: mounts something that already exists")
    if kind in ("Job", "CronJob"):
        yield Finding(Impact.I3, f"{name}: runs to completion, and what it did may not be undoable")
    if kind in POD_OWNERS and (_secrets(after) or _service_account(after) - {"default"}):
        yield Finding(Impact.I3, f"{name}: something new runs with existing secrets or an existing account")
    if kind in POD_OWNERS and (risky := _node_access(after)):
        yield Finding(Impact.I3, f"{name}: runs with {', '.join(sorted(risky))}")


def _patched(
    name: str, kind: str, obj: dict[str, Any], before: dict[str, Any], after: dict[str, Any]
) -> Iterator[Finding]:
    old, new = before.get("spec") or {}, after.get("spec") or {}

    if old.get("persistentVolumeReclaimPolicy") == "Retain" != new.get("persistentVolumeReclaimPolicy"):
        yield Finding(Impact.I4, f"{name}: the disk would no longer be kept when its claim is deleted")
    keep_old = old.get("persistentVolumeClaimRetentionPolicy") or {}
    keep_new = new.get("persistentVolumeClaimRetentionPolicy") or {}
    if any(keep_old.get(k, "Retain") == "Retain" and v == "Delete" for k, v in keep_new.items()):
        yield Finding(Impact.I4, f"{name}: volumes would be deleted with the set")
    if old.get("backup") and not new.get("backup"):
        yield Finding(Impact.I4, f"{name}: backups are removed")
    elif old.get("backup") and old["backup"] != new.get("backup"):
        if dig(old, "backup", "retentionPolicy") != dig(new, "backup", "retentionPolicy"):
            yield Finding(Impact.I4, f"{name}: how long backups are kept changes")
        else:
            yield Finding(Impact.I3, f"{name}: the effect on backups cannot be established")
    if kind == "CronJob" and _is_backup(obj, before):
        if new.get("suspend") and not old.get("suspend"):
            yield Finding(Impact.I4, f"{name}: backups stop running")
        if old.get("schedule") != new.get("schedule"):
            yield Finding(Impact.I4, f"{name}: how often backups run changes")
    stops = (_replicas(new) == 0 < _replicas(old)) or (new.get("suspend") and not old.get("suspend"))
    if kind in POD_OWNERS and WATCHES.search(name) and stops:
        yield Finding(Impact.I4, f"{name}: something that watches over other systems stops")
    changed = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
    if kind in UNDERSTOOD and (unclear := sorted(changed - UNDERSTOOD[kind])):
        yield Finding(Impact.I3, f"{name}: no rule covers the setting {', '.join(unclear)}")
    if kind == "Namespace":
        yield from _namespace_labels(name, before, after)
    if "alertmanager" in name.lower() and before != after:
        silenced = re.search(r"receiver:\s*['\"]?(null|none|blackhole|devnull)", str(after), re.I)
        yield Finding(
            Impact.I4 if silenced else Impact.I3,
            f"{name}: {'alerts no longer reach anyone' if silenced else 'changes who is told about failures'}",
        )
    if keep_old.get("whenScaled") == "Delete" and _replicas(new) < _replicas(old):
        yield Finding(Impact.I4, f"{name}: scaling down also deletes the volumes")
    if dig(before, "metadata", "ownerReferences") != dig(after, "metadata", "ownerReferences"):
        # Kubernetes deletes an object by itself once its owner is gone, or if the owner never existed.
        severity = Impact.I4 if kind in CARRIES_DATA else Impact.I3
        yield Finding(severity, f"{name}: would be deleted together with a different owner")
    lost = set(dig(before, "metadata", "finalizers") or []) - set(dig(after, "metadata", "finalizers") or [])
    if lost:
        guard = kind in CARRIES_DATA
        yield Finding(Impact.I4 if guard else Impact.I3, f"{name}: removes a guard against deletion")
    if kind in ROUTES and old.get("hostnames") != new.get("hostnames"):
        yield Finding(Impact.I3, f"{name}: answers to different addresses")
    if kind in ROUTES and set(_annotations(before).items()) - set(_annotations(after).items()):
        yield Finding(Impact.I3, f"{name}: removes or changes a routing restriction")
    if kind == "Service" and _annotations(before) != _annotations(after):
        yield Finding(Impact.I3, f"{name}: its annotations decide who can reach it")
    if _analysis_steps(old) > _analysis_steps(new):
        yield Finding(Impact.I4, f"{name}: a release check is removed")
    if kind in SAFETY_CONTROLS and before != after:
        if _enforcement(old) - _enforcement(new):
            yield Finding(Impact.I4, f"{name}: the policy no longer stops anything")
        elif changed & POLICY_SCOPE:
            yield Finding(Impact.I4, f"{name}: what the policy covers changes")
        else:
            yield Finding(Impact.I3, f"{name}: the effect of editing a safety control cannot be established")

    if kind in ROLES and role_widened(before.get("rules"), after.get("rules")):
        yield Finding(Impact.I3, f"{name}: allows actions it did not allow before")
    if kind in BINDINGS and before != after:
        yield Finding(Impact.I3, f"{name}: changes who has access")
    if kind in RESTRICTS_ACCESS and before != after:
        yield Finding(Impact.I3, f"{name}: may widen network access")
    if new.get("type") in PUBLIC_SERVICE and old.get("type") not in PUBLIC_SERVICE:
        yield Finding(Impact.I3, f"{name}: becomes reachable from outside the cluster")
    if kind in POD_OWNERS and (risky := _node_access(after) - _node_access(before)):
        yield Finding(Impact.I3, f"{name}: gains {', '.join(sorted(risky))}")

    if kind in POD_OWNERS and (gained := _secrets(after) - _secrets(before)):
        yield Finding(Impact.I3, f"{name}: gains the secrets {', '.join(sorted(gained))}")
    if kind in POD_OWNERS and _service_account(before) != _service_account(after):
        yield Finding(Impact.I3, f"{name}: runs under a different account")

    if kind == "Secret" and before != after:
        yield Finding(Impact.I3, f"{name}: the old value is overwritten")
    size = ("spec", "resources", "requests", "storage")
    if kind == "PersistentVolumeClaim" and dig(before, *size) != dig(after, *size):
        yield Finding(Impact.I3, f"{name}: a volume cannot shrink again")
    if kind == "Cluster" and _major(old.get("imageName")) != _major(new.get("imageName")):
        yield Finding(Impact.I3, f"{name}: a major database upgrade cannot be undone in place")


def _files_in_pods(obj: dict[str, Any]) -> bool:
    return any(key == "emptyDir" for key, _ in _walk(obj))


def _replicas(spec: dict[str, Any]) -> int:
    value = spec.get("replicas", 1)
    return value if isinstance(value, int) else 0


def _annotations(obj: dict[str, Any]) -> dict[str, str]:
    return {k: str(v) for k, v in (dig(obj, "metadata", "annotations") or {}).items()}


def _service_account(obj: dict[str, Any]) -> set[str]:
    return {str(item) for key, item in _walk(obj) if key in ("serviceAccountName", "serviceAccount") and item}


def _namespace_labels(name: str, before: dict[str, Any], after: dict[str, Any]) -> Iterator[Finding]:
    old, new = dig(before, "metadata", "labels") or {}, dig(after, "metadata", "labels") or {}

    def level(labels: dict[str, Any]) -> int:
        value = labels.get(POD_SECURITY)
        return POD_SECURITY_LEVELS.index(value) if value in POD_SECURITY_LEVELS else 0

    if level(new) < level(old):
        yield Finding(Impact.I4, f"{name}: relaxes the pod security check")
    elif old != new:
        yield Finding(Impact.I3, f"{name}: policies may select on these labels")


def _walk(value: Any) -> Iterator[tuple[str, Any]]:
    """Every key and value, at any depth."""
    if isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from _walk(item)


def _commands(obj: dict[str, Any]) -> set[str]:
    """The full command line of every container, with `command` and `args` joined."""
    containers = [
        c
        for key, item in _walk(obj)
        if key in ("containers", "initContainers", "ephemeralContainers") and isinstance(item, list)
        for c in item
        if isinstance(c, dict)
    ]
    hooks = [
        item for key, item in _walk(obj) if key == "exec" and isinstance(item, dict)
    ]  # probes, lifecycle
    return {
        " ".join(map(str, [*(c.get("command") or []), *(c.get("args") or [])])) for c in [*containers, *hooks]
    }


def _secrets(obj: dict[str, Any]) -> set[str]:
    named = {"secretRef": "name", "secretKeyRef": "name", "secret": "secretName"}
    return {str(item.get(named[key])) for key, item in _walk(obj) if key in named and isinstance(item, dict)}


def _only_annotations(before: dict[str, Any], after: dict[str, Any]) -> bool:
    def rest(obj: dict[str, Any]) -> dict[str, Any]:
        metadata = {k: v for k, v in (obj.get("metadata") or {}).items() if k != "annotations"}
        return {**{k: v for k, v in obj.items() if k != "metadata"}, "metadata": metadata}

    return before != after and rest(before) == rest(after)


def _analysis_steps(spec: dict[str, Any]) -> int:
    steps = dig(spec, "strategy", "canary", "steps") or []
    return sum("analysis" in step for step in steps)


def _enforcement(spec: dict[str, Any]) -> set[str]:
    actions = set(map(str, spec.get("validationActions") or []))
    actions |= {str(spec.get("validationFailureAction"))}
    return (actions & ENFORCING) | ({"fail closed"} if spec.get("failurePolicy") == "Fail" else set())


def _major(image: Any) -> str | None:
    match = re.search(r":(\d+)", str(image or "").rsplit("/", 1)[-1])
    return match.group(1) if match else None


def _node_access(obj: dict[str, Any]) -> set[str]:
    """Settings, anywhere in a pod definition, that give a container power over its node."""
    found: set[str] = set()
    for key, item in _walk(obj):
        if key in {"privileged", "hostNetwork", "hostPID", "hostIPC", "allowPrivilegeEscalation"} and item:
            found.add(key)
        elif key == "hostPath" and item:
            found.add("host files")
        elif (key == "runAsUser" and item == 0) or (key == "runAsNonRoot" and item is False):
            found.add("the root user")
        elif key == "add" and isinstance(item, list) and item:
            found.add("extra capabilities")
    return found
