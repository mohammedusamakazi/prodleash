"""Each agent's record, and the stop switch. Kept per agent version, action and environment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prodleash.autonomy import VERIFIED_NEEDED, Level
from prodleash.gateway.store import Connection, Row, record

COUNTED_PER_OBJECT = 10  # so that a record cannot be built by changing one harmless thing back and forth


@dataclass(frozen=True)
class Key:
    agent: str
    version: str
    action: str
    environment: str

    @classmethod
    def of(cls, row: Row) -> Key:
        return cls(row["agent"], row["version"], row["action"], row["environment"])

    @property
    def values(self) -> tuple[str, str, str, str]:
        return self.agent, self.version, self.action, self.environment


WHERE = "agent = %s and version = %s and action = %s and environment = %s"


def lock(db: Connection, key: Key) -> None:
    db.execute("select pg_advisory_xact_lock(hashtextextended(%s, 2))", ("\n".join(key.values),))


def level_of(db: Connection, key: Key) -> Level:
    """An agent nobody has decided about is in shadow mode."""
    row = db.execute(f"select level from trust where {WHERE}", key.values).fetchone()
    return Level(row["level"]) if row else Level.SHADOW


def verified(db: Connection, key: Key) -> int:
    """Good results since the level last changed. Changes without an effect do not count."""
    row = db.execute(
        f"select coalesce(sum(least(n, {COUNTED_PER_OBJECT})), 0) as total from ("
        f" select count(*) as n from changes where {WHERE}"
        " and status = 'verified' and not wrong and impact <> 'I0'"
        f" and created_at > coalesce((select since from trust where {WHERE}), '-infinity')"
        " group by object) x",
        (*key.values, *key.values),
    ).fetchone()
    return int(row["total"]) if row else 0


def _set(db: Connection, key: Key, level: Level) -> None:
    db.execute(
        "insert into trust (agent, version, action, environment, level) values (%s, %s, %s, %s, %s)"
        " on conflict (agent, version, action, environment)"
        " do update set level = excluded.level, since = clock_timestamp()",
        (*key.values, int(level)),
    )


def promote(db: Connection, key: Key, person: str, seen: Level) -> str | None:
    """One step up. Returns why not, or None if it was done."""
    lock(db, key)
    level = level_of(db, key)
    if level is not seen:
        return "the level has changed since you opened the page"
    if level is Level.ALONE:
        return "there is no higher level"
    count = verified(db, key)
    if level is Level.SUPERVISED and count < VERIFIED_NEEDED:
        return f"it has {count} of {VERIFIED_NEEDED} verified changes"
    _set(db, key, Level(level + 1))
    about = {"person": person, "from": level.name, "to": Level(level + 1).name, "verified": count}
    record(db, "trust_raised", {**key.__dict__, **about})
    return None


def demote(db: Connection, row: Row, why: str) -> None:
    """One step down after a bad result, at once and without asking. The record starts again."""
    key = Key.of(row)
    lock(db, key)
    level = level_of(db, key)
    lower = Level(max(level - 1, 0))
    _set(db, key, lower)
    about = {"change": row["id"], "from": level.name, "to": lower.name, "why": why}
    record(db, "trust_lowered", {**key.__dict__, **about})


def overview(db: Connection) -> list[dict[str, Any]]:
    keys = db.execute(
        "select agent, version, action, environment from changes union"
        " select agent, version, action, environment from trust order by 1, 2, 3, 4"
    ).fetchall()
    found = [Key(**k) for k in keys]
    return [{"key": k, "level": level_of(db, k), "verified": verified(db, k)} for k in found]


def stopped_by(db: Connection) -> str | None:
    row = db.execute("select person from stop").fetchone()
    return str(row["person"]) if row else None


def set_stopped(db: Connection, person: str, stop: bool) -> None:
    if stop == (stopped_by(db) is not None):
        return
    if stop:
        db.execute("insert into stop (person) values (%s) on conflict do nothing", (person,))
    else:
        db.execute("delete from stop")
    record(db, "stopped" if stop else "resumed", {"person": person})
