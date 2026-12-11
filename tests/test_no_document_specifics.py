"""Project rule: no code or constants specific to the real test document or
to the questions in the test email. Generic rules only.

Scans the package, scripts and migrations (not tests: the gold file and
these markers are evaluation data). The markers are assembled at run time
so this file does not trip its own scan if it is ever included.
"""

from __future__ import annotations

import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ["ticketgate", "scripts", "db"]
EXTENSIONS = (".py", ".sql")

# Pieces of things that only the real document / email contain.
MARKERS = [
    "fe89016601a8",                      # the real PDF's sha256 prefix
    "a65dec29efd2",                      # the real email's sha256 prefix
    "Treas" + "ury",
    "Financial" + ".pdf",
    "Departmental " + "Group",
    "Core Department " + "and Agencies",
    "Statement of " + "Outturn",
    "Comprehensive Net " + "Expenditure",
    "at-a-" + "glance",
    "finance." + "review@",
    "analyst@example." + "invalid",
    "csiq-" + "financial",
    "8 December " + "2026",
]


def _files() -> list[str]:
    out = []
    for folder in FOLDERS:
        for root, dirs, files in os.walk(os.path.join(PROJECT_ROOT, folder)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            out += [os.path.join(root, f) for f in files if f.endswith(EXTENSIONS)]
    return sorted(out)


def test_scans_the_new_modules():
    names = {os.path.relpath(f, PROJECT_ROOT).replace(os.sep, "/") for f in _files()}
    assert {"ticketgate/adapters.py", "ticketgate/chunking.py", "ticketgate/retrieve.py",
            "scripts/build_index.py", "db/migrations/005_documents_chunks.sql"} <= names


def test_no_document_specific_strings():
    hits = []
    for path in _files():
        with open(path, encoding="utf-8") as fh:
            text = fh.read().lower()
        for m in MARKERS:
            if m.lower() in text:
                hits.append(f"{os.path.relpath(path, PROJECT_ROOT)}: {m!r}")
    assert hits == [], "document-specific content in code:\n" + "\n".join(hits)
