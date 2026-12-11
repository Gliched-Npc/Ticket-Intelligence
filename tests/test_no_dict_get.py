"""Project rule: no dict "get" method calls; use explicit "if key in dict" checks.

Fails if the pattern appears anywhere in the source, scripts, migrations or
tests (this file included: the pattern is assembled at run time).
"""

from __future__ import annotations

import os
import re

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ["ticketgate", "scripts", "tests", "db"]
EXTENSIONS = (".py", ".sql")
PATTERN = re.compile(re.escape("." + "get") + r"\s*\(")


def _files() -> list[str]:
    out = []
    for folder in FOLDERS:
        for root, dirs, files in os.walk(os.path.join(PROJECT_ROOT, folder)):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", "out")]
            out += [os.path.join(root, f) for f in files if f.endswith(EXTENSIONS)]
    return sorted(out)


def test_scans_the_expected_files():
    names = {os.path.relpath(f, PROJECT_ROOT).replace(os.sep, "/") for f in _files()}
    assert {"ticketgate/pipeline.py", "scripts/verify_input.py", "tests/test_no_dict_get.py",
            "db/migrations/002_schema.sql"} <= names


def test_no_dict_get_anywhere():
    hits = []
    for path in _files():
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if PATTERN.search(line):
                    hits.append(f"{os.path.relpath(path, PROJECT_ROOT)}:{n}: {line.strip()}")
    assert hits == [], "use 'if key in dict' instead:\n" + "\n".join(hits)


def test_pattern_catches_the_forms_we_forbid():
    g = "." + "get"
    for bad in (f"x{g}(k)", f"d{g} (k, 0)", f"os.environ{g}('A')"):
        assert PATTERN.search(bad), bad
    for ok in ("if k in d:", "getattr(x, 'y')", "x.get_payload()", "widget.getter()"):
        assert not PATTERN.search(ok), ok
