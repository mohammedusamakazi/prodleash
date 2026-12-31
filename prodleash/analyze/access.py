"""Does a new rule allow something the old one did not? When unsure, the answer is yes."""

from __future__ import annotations

import ipaddress
import json
from fnmatch import fnmatchcase
from typing import Any


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, list | tuple) else [value]


def networks_widened(before: Any, after: Any) -> bool:
    try:
        old = [ipaddress.ip_network(c) for c in _list(before)]
        new = [ipaddress.ip_network(c) for c in _list(after)]
    except ValueError:
        return True
    return any(not any(n.version == o.version and n.subnet_of(o) for o in old) for n in new)  # type: ignore[arg-type]


def _grants(policy: Any) -> list[tuple[str, str]] | None:
    """(action, resource) pairs a policy allows, or None if it uses parts we do not compare."""
    try:
        document = json.loads(policy) if isinstance(policy, str) else policy
        statements = _list(document["Statement"])
        grants = []
        for statement in statements:
            if set(statement) - {"Sid", "Effect", "Action", "Resource"} or statement["Effect"] != "Allow":
                return None
            grants += [(a, r) for a in _list(statement["Action"]) for r in _list(statement["Resource"])]
        return grants
    except (KeyError, TypeError, ValueError):
        return None


def policy_widened(before: Any, after: Any) -> bool:
    if before == after:
        return False
    old, new = _grants(before), _grants(after)
    if old is None or new is None:
        return True
    return any(
        not any(fnmatchcase(a.lower(), oa.lower()) and fnmatchcase(r, o_r) for oa, o_r in old) for a, r in new
    )


def _role_grants(rules: Any) -> set[tuple[str, str, str]]:
    return {
        (group, resource, verb)
        for rule in _list(rules)
        for group in _list(rule.get("apiGroups")) or [""]
        for resource in _list(rule.get("resources")) + _list(rule.get("nonResourceURLs"))
        for verb in _list(rule.get("verbs"))
    }


def role_widened(before: Any, after: Any) -> bool:
    if any("resourceNames" in rule for rule in _list(before) + _list(after)):
        return bool(before != after)
    old = _role_grants(before)
    return any(
        not any(all(o in ("*", n) for o, n in zip(have, want, strict=True)) for have in old)
        for want in _role_grants(after)
    )
