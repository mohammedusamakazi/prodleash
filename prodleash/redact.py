"""Removes secret values before anything is stored or shown.

Works on names and on the sensitivity marks Terraform adds to a plan. A secret kept under an ordinary name
is not recognised, so the audit log stores the outcome and reasons of a decision, never the whole change.
"""

from __future__ import annotations

import re
from typing import Any

HIDDEN = "[removed]"
SECRET_NAME = re.compile(
    r"(password|passwd|passphrase|secret|token|credential|private_?key|api_?key|access_?key|connection_?string)$",
    re.I,
)
IN_TEXT = re.compile(
    r"(?P<name>\b[\w-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b[\"']?\s*[:=]\s*)(?P<value>[^\s,;}\"']+|\"[^\"]*\"|'[^']*')"
    r"|(?P<url>://[^/\s:@]+:)[^@\s/]+(?=@)"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}\b",
    re.I,
)


def _in_text(match: re.Match[str]) -> str:
    return (match["name"] or match["url"] or "") + HIDDEN


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return IN_TEXT.sub(_in_text, value)
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        whole = value.get("kind") == "Secret"
        # An environment variable is written as {name: DB_PASSWORD, value: ...}.
        named = isinstance(value.get("name"), str) and SECRET_NAME.search(value["name"])
        return {
            k: _hide(v)
            if (SECRET_NAME.search(str(k)) and not _is_reference(k, v))
            or (whole and k in ("data", "stringData"))
            or (named and k == "value")
            else redact(v)
            for k, v in value.items()
        }
    return value


def _is_reference(key: str, value: Any) -> bool:
    """Volumes point at a Secret or a token by name; the name is not secret."""
    return isinstance(value, dict) and (
        key == "serviceAccountToken" or (key == "secret" and "secretName" in value)
    )


def _hide(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _hide(v) for k, v in value.items()}
    return value if value is None or isinstance(value, bool) else HIDDEN


def redact_marked(value: Any, marks: Any) -> Any:
    """Applies Terraform's `before_sensitive` / `after_sensitive`, which mirror the value's shape."""
    if marks is True:
        return HIDDEN
    if isinstance(value, dict) and isinstance(marks, dict):
        return {k: redact_marked(v, marks.get(k)) for k, v in value.items()}
    if isinstance(value, list) and isinstance(marks, list):
        return [redact_marked(v, marks[i] if i < len(marks) else None) for i, v in enumerate(value)]
    return value
