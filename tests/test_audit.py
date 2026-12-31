import json
from pathlib import Path

import pytest

from prodleash.audit import AuditLog, BrokenChain


@pytest.fixture
def log(tmp_path: Path) -> AuditLog:
    log = AuditLog(tmp_path / "audit.jsonl")
    for number in range(3):
        log.append("decision", {"number": number})
    return log


def rewrite(log: AuditLog, lines: list[str]) -> None:
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_an_untouched_log_is_intact(log: AuditLog) -> None:
    assert log.verify().ok and log.verify().entries == 3


def test_an_edit_is_found_at_the_right_entry(log: AuditLog) -> None:
    lines = log.path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[1])
    entry["data"]["number"] = 99
    rewrite(log, [lines[0], json.dumps(entry), lines[2]])
    report = log.verify()
    assert not report.ok and "entry 2 was changed" in report.problem


def test_removing_or_reordering_entries_is_found(log: AuditLog) -> None:
    lines = log.path.read_text(encoding="utf-8").splitlines()
    rewrite(log, [lines[0], lines[2]])
    assert not log.verify().ok
    rewrite(log, [lines[1], lines[0], lines[2]])
    assert not log.verify().ok


def test_a_removed_newest_entry_needs_the_head_hash_to_be_found(log: AuditLog) -> None:
    head = log.verify().head
    rewrite(log, log.path.read_text(encoding="utf-8").splitlines()[:2])
    assert log.verify().ok
    assert not log.verify(expected_head=head).ok


def test_a_broken_log_is_not_extended(log: AuditLog) -> None:
    rewrite(log, ["not json"])
    with pytest.raises(BrokenChain):
        log.append("decision", {})
