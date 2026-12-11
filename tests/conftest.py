from __future__ import annotations

import glob
import os

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pytest_collection_modifyitems(config, items):
    run_slow = os.environ["RUN_SLOW"] == "1" if "RUN_SLOW" in os.environ else False
    run_clamd = os.environ["CLAMD_TESTS"] == "1" if "CLAMD_TESTS" in os.environ else False
    for item in items:
        if "slow" in item.keywords and not run_slow:
            item.add_marker(pytest.mark.skip(reason="slow: set RUN_SLOW=1"))
        if "clamd" in item.keywords and not run_clamd:
            item.add_marker(pytest.mark.skip(reason="needs clamd: set CLAMD_TESTS=1"))


@pytest.fixture(scope="session")
def real_emails() -> list[str]:
    """Every .eml in TEST_EML_DIR (default test_email/). Read-only use."""
    folder = os.environ["TEST_EML_DIR"] if "TEST_EML_DIR" in os.environ \
        else os.path.join(PROJECT_ROOT, "test_email")
    found = sorted(glob.glob(os.path.join(folder, "*.eml")))
    if not found:
        pytest.skip(f"no .eml files in {folder}")
    return found


# --- database (separate test database; never the real one) --------------------

TEST_DATABASE = os.environ["TEST_DATABASE"] if "TEST_DATABASE" in os.environ else "tickets_test"


@pytest.fixture(scope="session")
def pg():
    """Fresh test database with all migrations applied. Skips if Postgres is down."""
    from ticketgate import db
    s = db.settings()
    if not TEST_DATABASE.endswith("_test") or TEST_DATABASE == s["database"]:
        pytest.fail(f"refusing to use {TEST_DATABASE!r} as the test database")
    import psycopg
    try:
        db.drop_test_database(s, TEST_DATABASE)
        db.ensure_database(s, TEST_DATABASE)
    except (psycopg.OperationalError, RuntimeError) as exc:  # Postgres down / not configured
        pytest.skip(f"test database unavailable: {exc!r}")
    db.apply_migrations(s, TEST_DATABASE)   # a broken migration FAILS, never skips
    return s


@pytest.fixture
def app_conn(pg):
    from ticketgate import db
    conn = db.connect(pg, database=TEST_DATABASE, role="app")
    yield conn
    conn.close()


@pytest.fixture
def worker_conn(pg):
    from ticketgate import db
    conn = db.connect(pg, database=TEST_DATABASE, role="worker")
    yield conn
    conn.close()


@pytest.fixture
def super_conn(pg):
    from ticketgate import db
    conn = db.connect(pg, database=TEST_DATABASE, role="super")
    yield conn
    conn.close()
