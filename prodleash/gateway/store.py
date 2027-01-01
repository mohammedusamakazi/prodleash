"""Changes, approvals and the audit chain, in PostgreSQL. Every state change is one transaction."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from prodleash.audit import GENESIS, Report, check, make_entry

Row = dict[str, Any]
Connection = psycopg.Connection[Row]

SCHEMA = """
create table if not exists changes (
  id          bigint generated always as identity primary key,
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null,
  started_at  timestamptz,
  agent       text not null,
  target      text not null,
  object      text not null,
  proposal    text not null,  -- exactly as sealed, so not jsonb
  shown       jsonb not null, -- what an approver sees, without secret values
  change_hash text not null,
  live_uid    text,
  environment text not null,
  impact      text not null,
  outcome     text not null,
  policy      text not null,
  seal        text not null,
  status      text not null,
  result      text not null default ''
);
alter table changes drop constraint if exists changes_status_check;
alter table changes add constraint changes_status_check check (status in (
  'planning', 'refused', 'blocked', 'shadow', 'waiting', 'ready', 'rejected', 'expired', 'void',
  'running', 'checking', 'undoing',
  'done', 'verified', 'undone', 'escalated', 'failed', 'unclear'));
drop index if exists one_open_change_per_object;
create unique index one_open_change_per_object on changes (object)
  where status in ('planning', 'waiting', 'ready', 'running', 'checking', 'undoing');
create table if not exists approvals (
  change_id bigint not null references changes,
  person    text not null,
  seal      text not null,
  at        timestamptz not null default now(),
  primary key (change_id, person)
);
alter table changes add column if not exists version text not null default '';
alter table changes add column if not exists action text not null default '';
alter table changes add column if not exists wrong boolean not null default false;  -- said later by a person
create table if not exists trust (
  agent       text not null,
  version     text not null,
  action      text not null,
  environment text not null,
  level       integer not null check (level between 0 and 2),
  since       timestamptz not null default clock_timestamp(),
  primary key (agent, version, action, environment)
);
create table if not exists stop (  -- a row here stops all agent changes
  only_one boolean primary key default true check (only_one),
  person   text not null,
  at       timestamptz not null default now()
);
create table if not exists audit (seq bigint primary key, line text not null);
create or replace function audit_is_append_only() returns trigger language plpgsql as
  $$ begin raise exception 'the audit log is append-only'; end $$;
create or replace trigger audit_is_append_only before update or delete or truncate on audit
  for each statement execute function audit_is_append_only();
"""
AUDIT_LOCK = 7_016_001


class Store:
    def __init__(self, url: str) -> None:
        self._url = url

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with psycopg.connect(self._url, row_factory=dict_row, connect_timeout=5) as connection:
            yield connection

    def create_tables(self) -> None:
        with self.transaction() as db:
            db.execute("select pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            db.execute(SCHEMA)

    def verify(self, expected_head: str | None = None) -> Report:
        with self.transaction() as db:
            lines = [row["line"] for row in db.execute("select line from audit order by seq")]
        return check(lines, expected_head)


def record(db: Connection, event: str, data: dict[str, Any]) -> None:
    """Adds to the audit chain in the caller's transaction: no state change without its entry."""
    db.execute("select pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    last = db.execute("select seq, line from audit order by seq desc limit 1").fetchone()
    seq, head = (last["seq"], json.loads(last["line"])["hash"]) if last else (0, GENESIS)
    entry = make_entry(seq + 1, head, event, data)
    db.execute("insert into audit values (%s, %s)", (seq + 1, json.dumps(entry, sort_keys=True)))


def expire(db: Connection) -> None:
    rows = db.execute(
        "update changes set status = 'expired'"
        " where status in ('planning', 'waiting', 'ready') and expires_at <= now()"
        " returning id"
    ).fetchall()
    for row in rows:
        record(db, "expired", {"change": row["id"]})
