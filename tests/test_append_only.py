"""Append-only proof: every way we know to change history, tried as each role.

Mechanism (db/migrations/002-004):
  * Every table and function in schema tg is owned by tg_owner, which
    cannot log in and has no members. Only an owner or a superuser can
    ALTER a table, disable or drop a trigger, or replace a function.
  * tg_app has SELECT and INSERT only; tg_worker has SELECT only (and not
    on raw_emails). Neither can UPDATE, DELETE, TRUNCATE, SET ROLE tg_owner,
    or set session_replication_role.
  * BEFORE UPDATE/DELETE and BEFORE TRUNCATE triggers raise for everyone,
    the superuser included. They are ENABLE ALWAYS, so
    session_replication_role = replica does not skip them.
  * Event triggers refuse any DDL on schema tg, for every role (DISABLE
    TRIGGER, DROP TRIGGER, CREATE OR REPLACE FUNCTION, DROP TABLE, ...).

Residual: a superuser can still SET event_triggers = off, or disable the
event trigger, and then disable a table trigger. Nothing inside Postgres
can stop a superuser. The tests below show that path explicitly (inside a
transaction that is rolled back), so nobody mistakes the freeze for more
than it is. The real control is that the application never connects as a
superuser.
"""

from __future__ import annotations


import psycopg
import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import db
from ticketgate import pipeline as P
from ticketgate import scan as S
from ticketgate import store

from conftest import TEST_DATABASE

RECORD_TABLES = ["tickets", "raw_emails", "messages", "attachments", "attachment_mentions",
                 "scan_sessions", "scan_receipts", "pdf_screens", "lane_decisions", "run_records"]


class _Rollback(Exception):
    pass


@pytest.fixture(scope="module")
def conns(pg):
    out = {role: db.connect(pg, database=TEST_DATABASE, role=role)
           for role in ("app", "worker", "super")}
    srv = FakeClamd("detect")
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE).start()
        # GREEN with PDF screens, a RED part, a quoted message with attachments not present
        for raw in (F.three_messages_eml(), F.eicar_eml(), F.quoted_no_attachment_eml()):
            res = P.process_email(raw, session=sess, submitted_by="alice")
            store.persist(out["app"], raw, res, run_record={"test": True})
    finally:
        srv.close()
    yield out
    for c in out.values():
        c.close()


def _snapshot(conn) -> dict:
    snap = {}
    for t in RECORD_TABLES:
        rows = conn.execute(f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)), count(*) "
                            f"FROM tg.{t} x").fetchone()
        snap[t] = rows
    return snap


def _attempt(conn, *statements: str) -> None:
    """Run statements in one transaction; it is always rolled back."""
    try:
        with conn.transaction():
            for s in statements:
                conn.execute(s)
            raise _Rollback()
    except _Rollback:
        pytest.fail(f"defeated append-only with: {statements}")


# --- data changes -----------------------------------------------------------------

@pytest.mark.parametrize("table", RECORD_TABLES)
@pytest.mark.parametrize("stmt", ["UPDATE tg.{t} SET ticket_id = ticket_id",
                                  "DELETE FROM tg.{t}",
                                  "TRUNCATE tg.{t} CASCADE"])
@pytest.mark.parametrize("role,expect", [("app", "permission denied"),
                                         ("worker", "permission denied"),
                                         ("super", "append-only")])
def test_data_change_refused(conns, table, stmt, role, expect):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match=expect):
        _attempt(conns[role], stmt.format(t=table))


# --- attacks on the mechanism itself --------------------------------------------------

LD = "tg.lane_decisions"
ATTACKS = {
    "disable trigger": [f"ALTER TABLE {LD} DISABLE TRIGGER lane_decisions_append_only",
                        f"UPDATE {LD} SET note = 'x'"],
    "disable all triggers": [f"ALTER TABLE {LD} DISABLE TRIGGER ALL",
                             f"DELETE FROM {LD}"],
    "make trigger replica-only": [f"ALTER TABLE {LD} ENABLE REPLICA TRIGGER lane_decisions_append_only"],
    "drop trigger": [f"DROP TRIGGER lane_decisions_append_only ON {LD}",
                     f"DELETE FROM {LD}"],
    "replace trigger function": ["CREATE OR REPLACE FUNCTION tg.forbid_change() RETURNS trigger "
                                 "LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$",
                                 f"UPDATE {LD} SET note = 'x'"],
    "replace gate function": ["CREATE OR REPLACE FUNCTION tg.part_lane(p_ticket uuid, p_part uuid) "
                              "RETURNS text LANGUAGE sql AS $$ SELECT 'GREEN' $$"],
    "replica role": ["SET LOCAL session_replication_role = replica",
                     f"UPDATE {LD} SET note = 'x'"],
    "become the owner": ["SET LOCAL ROLE tg_owner",
                         f"ALTER TABLE {LD} DISABLE TRIGGER lane_decisions_append_only"],
    "drop table": ["DROP TABLE tg.run_records CASCADE"],
    "change owner": ["ALTER TABLE tg.run_records OWNER TO tg_app"],
    "rename schema": ["ALTER SCHEMA tg RENAME TO tg_old"],
    "drop schema": ["DROP SCHEMA tg CASCADE"],
    "new table in tg": ["CREATE TABLE tg.shadow (x int)"],
    "drop the guard": ["DROP FUNCTION tg_guard.refuse_ddl() CASCADE"],
}
# What a superuser can still do: switch the event triggers off first.
RESIDUAL = {
    "event_triggers off": ["SET LOCAL event_triggers = off",
                           f"ALTER TABLE {LD} DISABLE TRIGGER lane_decisions_append_only",
                           f"UPDATE {LD} SET note = 'x'"],
    "disable event trigger": ["ALTER EVENT TRIGGER tg_freeze_ddl DISABLE",
                              f"ALTER TABLE {LD} DISABLE TRIGGER lane_decisions_append_only",
                              f"UPDATE {LD} SET note = 'x'"],
}


@pytest.mark.parametrize("name", sorted(ATTACKS))
@pytest.mark.parametrize("role", ["app", "worker", "super"])
def test_mechanism_cannot_be_switched_off(conns, name, role):
    with pytest.raises(psycopg.Error) as err:
        _attempt(conns[role], *ATTACKS[name])
    msg = str(err.value)
    if role == "super":
        assert "frozen" in msg or "append-only" in msg, msg
    else:
        assert isinstance(err.value, psycopg.errors.InsufficientPrivilege), msg


@pytest.mark.parametrize("name", sorted(RESIDUAL))
@pytest.mark.parametrize("role", ["app", "worker"])
def test_residual_paths_refused_for_app_roles(conns, name, role):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _attempt(conns[role], *RESIDUAL[name])


@pytest.mark.parametrize("name", sorted(RESIDUAL))
def test_residual_superuser_bypass_is_real_and_documented(conns, name):
    """Not a protection: proof of the limit. A superuser who first switches the
    event triggers off can disable a table trigger. Rolled back here."""
    conn = conns["super"]
    with pytest.raises(_Rollback):
        with conn.transaction():
            for s in RESIDUAL[name]:
                cur = conn.execute(s)
            assert cur.rowcount > 0                        # the UPDATE went through
            raise _Rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
        _attempt(conn, f"UPDATE {LD} SET note = 'x'")      # and after rollback it holds again


def test_history_unchanged_after_all_attempts(conns):
    # runs last in this module: every attempt above was refused or rolled back
    before = _snapshot(conns["super"])
    for name in sorted(ATTACKS):
        for role in ("app", "worker", "super"):
            with pytest.raises(psycopg.Error):
                _attempt(conns[role], *ATTACKS[name])
    assert _snapshot(conns["super"]) == before
    assert all(before[t][1] > 0 for t in RECORD_TABLES), before   # there was data to attack


def test_app_roles_are_not_owners_or_members(conns):
    rows = conns["super"].execute(
        "SELECT r.rolname, r.rolsuper, r.rolcanlogin, "
        "       pg_has_role(r.rolname, 'tg_owner', 'MEMBER') "
        "FROM pg_roles r WHERE r.rolname IN ('tg_app', 'tg_worker', 'tg_owner') ORDER BY 1").fetchall()
    assert rows == [("tg_app", False, True, False), ("tg_owner", False, False, True),
                    ("tg_worker", False, True, False)]
    owners = conns["super"].execute(
        "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'tg'").fetchall()
    assert owners == [("tg_owner",)]
    enabled = conns["super"].execute(
        "SELECT DISTINCT t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'tg' AND NOT t.tgisinternal").fetchall()
    assert enabled == [("A",)]                                     # ENABLE ALWAYS
    evt = conns["super"].execute("SELECT evtname, evtenabled FROM pg_event_trigger "
                                 "WHERE evtname LIKE 'tg_freeze%' ORDER BY 1").fetchall()
    assert evt == [("tg_freeze_ddl", "A"), ("tg_freeze_drop", "A")]
