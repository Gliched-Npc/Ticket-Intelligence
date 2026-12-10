"""Database connections and migrations.

The superuser (POSTGRES_USER) is used only to create databases, apply
migrations and set role passwords. The app connects as tg_app, later
stages as tg_worker.
"""

from __future__ import annotations

import glob
import hashlib
import os

import psycopg
from psycopg import sql

from ticketgate.config import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS_DIR = os.path.join(PROJECT_ROOT, "db", "migrations")


def settings(env_file: str | None = None) -> dict[str, str]:
    env = load_dotenv(env_file or os.path.join(PROJECT_ROOT, ".env"))

    def val(key: str, default: str | None = None) -> str | None:
        if key in os.environ:
            return os.environ[key]
        if key in env:
            return env[key]
        return default

    return {
        "host": val("POSTGRES_HOST", "127.0.0.1"),
        "port": val("POSTGRES_PORT", "5433"),
        "database": val("POSTGRES_DB", "tickets"),
        "super_user": val("POSTGRES_USER"),
        "super_password": val("POSTGRES_PASSWORD"),
        "app_password": val("TG_APP_PASSWORD"),
        "worker_password": val("TG_WORKER_PASSWORD"),
    }


def connect(s: dict, *, database: str, role: str) -> psycopg.Connection:
    if role == "super":
        user, pw = s["super_user"], s["super_password"]
    elif role == "app":
        user, pw = "tg_app", s["app_password"]
    elif role == "worker":
        user, pw = "tg_worker", s["worker_password"]
    else:
        raise ValueError(role)
    if not user or not pw:
        raise RuntimeError(f"credentials for role {role!r} are not configured (.env)")
    # autocommit: every `with conn.transaction()` is a real transaction, never a
    # savepoint inside an implicit one that nobody commits.
    return psycopg.connect(host=s["host"], port=int(s["port"]), dbname=database,
                           user=user, password=pw, connect_timeout=10, autocommit=True)


def ensure_database(s: dict, name: str) -> bool:
    with connect(s, database="postgres", role="super") as conn:
        conn.autocommit = True
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            return False
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        return True


def drop_test_database(s: dict, name: str) -> None:
    """Drop a *test* database. Refuses anything that is not clearly a test DB."""
    if not name.endswith("_test") or name == s["database"]:
        raise ValueError(f"refusing to drop {name!r}: not a test database")
    with connect(s, database="postgres", role="super") as conn:
        conn.autocommit = True
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def apply_migrations(s: dict, database: str) -> list[str]:
    files = sorted(glob.glob(os.path.join(MIGRATIONS_DIR, "*.sql")))
    applied: list[str] = []
    with connect(s, database=database, role="super") as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS public.tg_schema_migrations (
                            filename text PRIMARY KEY, sha256 text NOT NULL,
                            applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        conn.commit()
        done = {r[0]: r[1] for r in conn.execute(
            "SELECT filename, sha256 FROM public.tg_schema_migrations").fetchall()}
        for path in files:
            name = os.path.basename(path)
            with open(path, "rb") as fh:
                body = fh.read()
            digest = hashlib.sha256(body).hexdigest()
            if name in done:
                if done[name] != digest:
                    raise RuntimeError(f"migration {name} changed after it was applied")
                continue
            with conn.transaction():
                conn.execute(body.decode("utf-8"))
                conn.execute("INSERT INTO public.tg_schema_migrations (filename, sha256) VALUES (%s, %s)",
                             (name, digest))
            applied.append(name)
        for role, key in (("tg_app", "app_password"), ("tg_worker", "worker_password")):
            if not s[key]:
                raise RuntimeError(f"{key.upper()} missing: set TG_{role[3:].upper()}_PASSWORD in .env")
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role),
                                                                     sql.Literal(s[key])))
        conn.commit()
    return applied
