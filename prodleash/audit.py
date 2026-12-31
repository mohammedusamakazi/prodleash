"""Append-only audit log in which every entry carries the hash of the one before it.

Editing, removing or reordering past entries breaks the chain, and `verify` says where. Two limits: removing
the newest entries leaves a shorter chain that is still valid, and someone who controls the file could
rebuild all of it. Both are caught only by comparing with a head hash kept somewhere else (`expected_head`).

The command line keeps one JSON object per line in a file. The gateway keeps the same chain in PostgreSQL.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prodleash.redact import redact

GENESIS = "0" * 64


class BrokenChain(RuntimeError):
    pass


@dataclass(frozen=True)
class Report:
    ok: bool
    entries: int
    head: str
    problem: str = ""


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def make_entry(
    seq: int, prev: str, event: str, data: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "seq": seq,
        "at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "event": event,
        "data": redact(data),
        "prev": prev,
    }
    entry["hash"] = _digest(entry)
    return entry


def check(lines: list[str], expected_head: str | None = None) -> Report:
    report = _check(lines)
    if report.ok and expected_head and report.head != expected_head:
        return Report(False, report.entries, report.head, "the newest entry is not the expected one")
    return report


def _check(lines: list[str]) -> Report:
    head = GENESIS
    for number, line in enumerate(lines, start=1):
        try:
            entry = json.loads(line)
            if entry["seq"] != number or entry["prev"] != head:
                return Report(False, number - 1, head, f"entry {number} does not follow the one before it")
            if entry["hash"] != _digest(entry):
                return Report(False, number - 1, head, f"entry {number} was changed after it was written")
        except (ValueError, KeyError, TypeError):
            return Report(False, number - 1, head, f"entry {number} cannot be read")
        head = entry["hash"]
    return Report(True, len(lines), head)


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: str, data: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        """Adds an entry. Refuses to extend a log that has been tampered with."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            report = _check(handle.read().splitlines())
            if not report.ok:
                raise BrokenChain(report.problem)
            entry = make_entry(report.entries + 1, report.head, event, data, now)
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return entry

    def verify(self, expected_head: str | None = None) -> Report:
        lines = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
        return check(lines, expected_head)
