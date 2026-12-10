#!/usr/bin/env python3
"""Apply db/migrations/*.sql to a database and set the limited roles' passwords.

    python scripts/db_migrate.py                 # the database in POSTGRES_DB
    python scripts/db_migrate.py --database X    # another database (created if missing)

Uses the superuser from .env only for this. Already-applied files are
skipped; a changed applied file is an error.
"""

from __future__ import annotations

import argparse
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import db  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database", default=None)
    args = ap.parse_args()
    s = db.settings()
    name = args.database or s["database"]
    if db.ensure_database(s, name):
        print(f"created database {name}")
    applied = db.apply_migrations(s, name)
    print(f"{name}: applied {applied or 'nothing (up to date)'}; role passwords set from .env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
