"""What changes inside a workload or a ConfigMap: settings, start options, images and containers.

A setting can do anything, so a change is strict unless its name and both values are known to be harmless.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from prodleash.analyze.findings import Finding, data_loss, dig
from prodleash.change import Facts
from prodleash.impact import Impact

CONTAINERS = ("containers", "initContainers", "ephemeralContainers")
# Settings about speed, size or looks. The value must be a number, or a word that belongs to the setting.
TUNING = re.compile(
    r"(^|[_.-])(page_?size|batch_?size|pool_?size|cache_?(size|ttl|seconds)|(max_?)?(workers|threads|connections)"
    r"|concurrency|(request|read|write|connect)_?timeout(_?(ms|seconds))?|log_?level|log_?format)$",
    re.I,
)
GUARDED = re.compile(r"auth|login|session|token|audit|backup|limit|secur|tls|ssl", re.I)
HARMLESS_VALUE = re.compile(r"\d{1,9}(\.\d+)?(ms|s|m|h)?|trace|debug|info|warn|warning|error|json|text", re.I)
OFF = {"", "0", "off", "false", "no", "none", "never", "disabled", "disable"}
PROTECTS = re.compile(
    r"audit|backup|snapshot|archive_?mode|alert|fsync|full_?page_?writes|synchronous_?commit|append_?only",
    re.I,
)
PRETENDS = re.compile(r"(^|[^a-z])(dry_?run|no_?op|simulate)($|[^a-z])", re.I)
KEEPS = re.compile(r"older_?than|retention|retain|keep|expir|max_?age|purge_?after|delete_?after", re.I)
ALERT = re.compile(r"^\s*-?\s*alert:\s*(\S+)", re.M)
GUARD_CONTAINER = re.compile(r"audit|backup|snapshot|archiv", re.I)
DESTRUCTIVE_COMMAND = re.compile(
    r"\b(drop\s+(table|database|schema|collection)|truncate|delete\s+from|rm\s+-[a-z]*r[a-z]*|mkfs|wipefs|shred|dropdb"
    r"|s3\s+(rm|rb)|s3\s+sync\s.*--delete|rsync\s.*--delete\S*|s3api\s+delete-\S+|gsutil\s+(-m\s+)?r[mb]|rclone\s+(delete|purge)|kubectl\s+delete"
    r"|helm\s+(uninstall|delete)|flush(all|db)|find\s.*-delete|(az|gcloud)\s.*\bdelete(-batch)?|deleteMany|dropDatabase)\b",
    re.I,
)
BACKUP_COMMAND = re.compile(r"\b(pg_dump(all)?|pg_basebackup|mysqldump|mongodump|wal-g|restic|velero)\b")

# The only fields of a workload that may change without a second look. They affect whoever uses it, no more.
# Fields with a rule of their own, here or in kubernetes.py, are in JUDGED. Everything else is strict.
_PROBE = r"(readiness|liveness|startup)Probe\.(httpGet|tcpSocket|grpc|\w+Seconds|\w+Threshold)"
HARMLESS_FIELD = re.compile(
    # A name with a slash belongs to some other system, which may act on it.
    r"template\.metadata\.(labels|annotations)(\.([^/]+|kubectl\.kubernetes\.io/restartedAt))?|"
    r"(replicas|paused|schedule|suspend|minReadySeconds|revisionHistoryLimit|progressDeadlineSeconds|strategy|updateStrategy"
    r"|template\.spec\.(terminationGracePeriodSeconds|nodeSelector|affinity|topologySpreadConstraints"
    r"|tolerations|priorityClassName|imagePullSecrets)"
    rf"|template\.spec\.\w*[cC]ontainers\.[^.]+\.(resources|ports|imagePullPolicy|{_PROBE}))(\..*)?"
)
JUDGED = re.compile(
    r"template\.spec\.\w*[cC]ontainers\.[^.]+"  # a whole container: added or removed
    r"|(persistentVolumeClaimRetentionPolicy|template\.spec\.(serviceAccount(Name)?|host(Network|PID|IPC))"
    r"|template\.spec\.\w*[cC]ontainers\.[^.]+\.(image|env|args|command|securityContext))(\..*)?"
)
HARMLESS_VOLUMES = {"name", "emptyDir", "configMap", "downwardAPI"}
WATCHES = re.compile(
    r"audit|backup|snapshot|prometheus|alertmanager|falco|fluent|log-?(agent|collector|shipper)|promtail|velero"
    r"|kyverno|gatekeeper|trivy|otel|opentelemetry|watchdog|monitor", re.I,
)  # fmt: skip


def pod_spec(obj: dict[str, Any]) -> dict[str, Any]:
    for path in (("spec", "jobTemplate", "spec", "template", "spec"), ("spec", "template", "spec")):
        if isinstance(found := dig(obj, *path), dict):
            return found
    spec = obj.get("spec") or {}
    return spec if any(key in spec for key in CONTAINERS) else {}


def containers(obj: dict[str, Any]) -> dict[str, dict[str, Any]]:
    spec = pod_spec(obj)
    return {
        str(c.get("name", n)): c
        for key in CONTAINERS
        for n, c in enumerate(spec.get(key) or [])
        if isinstance(c, dict)
    }


def command_line(container: dict[str, Any]) -> str:
    return " ".join(map(str, [*(container.get("command") or []), *(container.get("args") or [])]))


def makes_backups(obj: dict[str, Any]) -> bool:
    return any(BACKUP_COMMAND.search(command_line(c)) for c in containers(obj).values())


def pods_changed(
    name: str, before: dict[str, Any], after: dict[str, Any], facts: Facts, backup: bool
) -> Iterator[Finding]:
    for path in _changed_fields(before.get("spec") or {}, after.get("spec") or {}):
        if not HARMLESS_FIELD.fullmatch(path) and not JUDGED.fullmatch(path):
            yield Finding(Impact.I3, f"{name}: no rule covers a change of {path}")
    old, new = containers(before), containers(after)
    for gone in sorted(old.keys() - new.keys()):
        guard = GUARD_CONTAINER.search(f"{gone} {old[gone].get('image', '')}")
        what = "a container that keeps evidence or backups" if guard else "the container"
        yield Finding(Impact.I4 if guard else Impact.I3, f"{name}: {what} {gone} is removed")
    for added in sorted(new.keys() - old.keys()):
        yield Finding(Impact.I3, f"{name}: the container {added} is added")
    for key in sorted(old.keys() & new.keys()):
        a, b = old[key], new[key]
        if _loosened(a.get("securityContext") or {}, b.get("securityContext") or {}):
            yield Finding(Impact.I3, f"{name}: a security setting of the container changes")
        yield from _image(name, str(a.get("image", "")), str(b.get("image", "")))
        if backup and command_line(a) != command_line(b):
            yield Finding(Impact.I4, f"{name}: what the backup does changes")
        yield from settings_changed(name, _env(a), _env(b), facts)
        if a.get("command") != b.get("command"):
            yield Finding(Impact.I3, f"{name}: starts a different command")
        yield from settings_changed(name, _options(a), _options(b), facts)


def settings_changed(
    name: str, before: dict[str, str], after: dict[str, str], facts: Facts
) -> Iterator[Finding]:
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        plain = key.replace("-", "_")
        if PROTECTS.search(plain) and (new is None or new.strip().lower() in OFF):
            yield Finding(Impact.I4, f"{name}: {key} turns a protection off")
        elif PRETENDS.search(plain) and PROTECTS.search(name):
            yield Finding(Impact.I4, f"{name}: {key} makes a safety control only pretend")
        elif set(ALERT.findall(old or "")) - set(ALERT.findall(new or "")):
            yield Finding(Impact.I4, f"{name}: {key} loses an alert")
        elif KEEPS.search(plain) and _shorter(old, new):
            loss = data_loss(facts, f"{name}: {key} keeps data for less time")
            yield loss or Finding(Impact.I1, f"{name}: {key} changes, and there is no data to lose")
        elif not _harmless(plain, old, new):
            yield Finding(Impact.I3, f"{name}: no rule covers what the setting {key} does")


def _harmless(key: str, old: str | None, new: str | None) -> bool:
    return bool(
        TUNING.search(key)
        and not GUARDED.search(key)
        and all(v is None or HARMLESS_VALUE.fullmatch(v.strip()) for v in (old, new))
    )


UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _shorter(old: str | None, new: str | None) -> bool:
    """Whether a period gets shorter. Anything that is not clearly longer counts as shorter."""
    sizes = [
        re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhdw]?)[a-z]*", (v or "").strip().lower()) for v in (old, new)
    ]
    if not all(sizes):
        return new is not None
    a, b = (float(m[1]) * UNITS[m[2]] for m in sizes if m)
    return b < a


def _env(container: dict[str, Any]) -> dict[str, str]:
    return {
        str(e.get("name")): str(e["value"] if "value" in e else e.get("valueFrom", ""))
        for e in container.get("env") or []
        if isinstance(e, dict)
    }


def _options(container: dict[str, Any]) -> dict[str, str]:
    """`--a=b`, `--a b`, `-c a=b` and `--a`, by name. Anything else keeps its place as its name."""
    found: dict[str, str] = {}
    words = [str(a) for a in container.get("args") or []]
    for n, word in enumerate(words):
        key, sep, value = word.partition("=")
        if sep:
            found[key.lstrip("-")] = value
        elif word.startswith("-"):
            follows = words[n + 1] if n + 1 < len(words) else ""
            takes = follows and not follows.startswith("-") and "=" not in follows
            if word.startswith("--"):
                found[word.lstrip("-")] = follows if takes else "true"
            elif takes:
                found[word] = follows
            else:
                found.setdefault(word, "")
        elif not (n and words[n - 1].startswith("-") and "=" not in words[n - 1]):
            found[f"argument {n + 1}"] = word
    return found


def _image(name: str, old: str, new: str) -> Iterator[Finding]:
    if old == new:
        return

    def parts(image: str) -> tuple[str, str]:
        rest, _, digest = image.partition("@")
        head, sep, tag = rest.rpartition(":")
        return (head, digest or tag) if sep and "/" not in tag else (rest, digest)

    (old_source, _), (new_source, version) = parts(old), parts(new)
    if old and old_source != new_source:
        yield Finding(Impact.I3, f"{name}: runs an image from a different place, {new_source}")
    elif version in ("", "latest"):
        yield Finding(Impact.I3, f"{name}: runs whatever image {new_source} points to at the time")


def _loosened(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Any change except making it stricter in a way we know."""
    strict = {"runAsNonRoot": True, "readOnlyRootFilesystem": True, "allowPrivilegeEscalation": False}
    return any(
        old.get(key) != new.get(key) and not (key in strict and new.get(key) is strict[key])
        for key in old.keys() | new.keys()
    )


def _changed_fields(old: Any, new: Any, path: str = "") -> Iterator[str]:
    """Where two objects differ, as `template.spec.containers.web.image`."""
    if old == new:
        return
    if path.rpartition(".")[2] in CONTAINERS:
        old, new = ({str(c.get("name", n)): c for n, c in enumerate(side or [])} for side in (old, new))
    if isinstance(old or {}, dict) and isinstance(new or {}, dict) and (old or new):
        old, new = old or {}, new or {}
        for key in sorted(old.keys() | new.keys()):
            yield from _changed_fields(old.get(key), new.get(key), f"{path}.{key}" if path else str(key))
    else:
        yield path


def floating_image(obj: dict[str, Any]) -> bool:
    return any(list(_image("", "", str(c.get("image") or ":1"))) for c in containers(obj).values())


def unusual_volumes(obj: dict[str, Any]) -> bool:
    return any(set(v) - HARMLESS_VOLUMES for v in pod_spec(obj).get("volumes") or [])
