#!/usr/bin/env python3
"""Mutation check for the gate: break one rule at a time, show a test fails.

Works on a throwaway COPY of the code (ticketgate/, db/, tests/, scripts/,
pytest.ini) in a temporary folder; the working tree is never edited. For
each mutation: copy is restored from the clean files, the mutation is
applied (its text must occur exactly once), and the gate tests run against
a separate database (tickets_mutation_test). A mutation is KILLED if pytest
reports at least one failed test; it SURVIVED if everything passed. Errors
in collection or setup count as neither.

The unmutated copy is run first and must pass, so a failure can only come
from the mutation.

  .venv/Scripts/python -I scripts/mutation_check.py [--only ID ...]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate.config import load_dotenv  # noqa: E402

COPY = ["ticketgate", "db", "tests", "scripts", "config", "pytest.ini", "requirements-embed.txt",
        "requirements-llm.txt"]
TESTS = ["tests/test_pipeline.py", "tests/test_store.py", "tests/test_append_only.py",
         "tests/test_no_dict_get.py"]
SQL_GATE = "db/migrations/002_schema.sql"
SQL_004 = "db/migrations/004_attention_duplicates_freeze.sql"

# (id, rule broken, file, old text, new text)
MUTATIONS = [
    # --- RED released ----------------------------------------------------------
    ("R1", "RED released", "ticketgate/lanes.py",
     "RELEASABLE = frozenset({GREEN, APPROVED})", "RELEASABLE = frozenset({GREEN, APPROVED, RED})"),
    ("R2", "RED released", SQL_GATE,
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED') THEN",
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED', 'RED') THEN"),
    ("R3", "RED released", SQL_004,
     "    IF cur IN ('RED', 'REJECTED') THEN", "    IF cur IN ('REJECTED') THEN"),
    ("R4", "RED released", "ticketgate/lanes.py",
     "    if receipt[\"verdict\"] == VERDICT_INFECTED:\n        return RED,",
     "    if receipt[\"verdict\"] == VERDICT_INFECTED:\n        return GREEN,"),
    # --- a part read before it is CLEAN or approved AMBER ---------------------------
    ("C1", "read before CLEAN", "ticketgate/vault.py",
     "        if self._verdict[part_id] != VERDICT_CLEAN:\n            self._log(part_id, purpose, False",
     "        if False:\n            self._log(part_id, purpose, False"),
    ("C2", "read before CLEAN", "ticketgate/vault.py",
     "        if verdict != VERDICT_CLEAN and part_id in self._blobs:\n            del self._blobs[part_id]",
     "        if False:\n            del self._blobs[part_id]"),
    ("C3", "read before CLEAN", "ticketgate/pipeline.py",
     "    for p in leaves:\n        if vault.verdict(p.part_id) != VERDICT_CLEAN:\n            continue\n"
     "        if p.detected_family == magic.FAMILY_PDF:",
     "    for p in leaves:\n        if p.detected_family == magic.FAMILY_PDF:"),
    ("C4", "read before CLEAN", "ticketgate/pipeline.py",
     "    if res.ticket_lane != L.GREEN:\n        # Container not admitted",
     "    if False:\n        # Container not admitted"),
    ("C5", "read before CLEAN", SQL_GATE,
     "    IF tlane IS DISTINCT FROM 'GREEN' THEN", "    IF false THEN"),
    ("C6", "read before CLEAN", SQL_GATE,
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED') THEN",
     "IF plane NOT IN ('GREEN', 'APPROVED') THEN"),
    # --- PENDING treated as passable --------------------------------------------------
    ("P1", "PENDING passable", "ticketgate/lanes.py",
     "            return NEEDS_ATTENTION, list(receipt[\"reason_codes\"])",
     "            return GREEN, list(receipt[\"reason_codes\"])"),
    ("P2", "PENDING passable", "ticketgate/lanes.py",
     "        return NEEDS_ATTENTION, list(door[\"reason_codes\"])",
     "        return GREEN, list(door[\"reason_codes\"])"),
    ("P3", "PENDING passable", "ticketgate/pipeline.py",
     "    if door[\"verdict\"] not in (VERDICT_CLEAN, VERDICT_INFECTED):",
     "    if door[\"verdict\"] not in (VERDICT_CLEAN, VERDICT_INFECTED) and not door[\"transient\"]:"),
    ("P4", "PENDING passable", SQL_GATE,
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED') THEN",
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED', 'NEEDS_ATTENTION') THEN"),
    ("P5", "PENDING has no limit", "ticketgate/pipeline.py",
     "if attempt >= self.retry.max_attempts or", "if attempt >= self.retry.max_attempts * 10 or"),
    # --- a duplicate's stale verdict reused -------------------------------------------
    ("D1", "stale duplicate", "ticketgate/scan.py",
     "    if now != original[\"signature_db_version\"]:", "    if False:"),
    ("D2", "stale duplicate", "ticketgate/scan.py",
     "    if original[\"session_id\"] != session.session_id:", "    if False:"),
    ("D3", "stale duplicate", "ticketgate/pipeline.py",
     "        ok, _why = may_inherit(orig, sc.session)", "        ok, _why = True, \"\""),
    ("D4", "stale duplicate", SQL_004,
     "        IF o.session_id <> NEW.session_id OR o.signature_db_version IS NULL\n"
     "                OR o.signature_db_version IS DISTINCT FROM NEW.signature_db_version THEN",
     "        IF false THEN"),
    # --- the AMBER approval not logged -----------------------------------------------
    ("A1", "AMBER approval not logged", "ticketgate/store.py",
     "            raise ReviewRefused(f\"only AMBER can be reviewed; lane is {cur}\")\n",
     "            raise ReviewRefused(f\"only AMBER can be reviewed; lane is {cur}\")\n        return\n"),
    ("A2", "AMBER approval not logged", SQL_GATE,
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED') THEN",
     "IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED', 'AMBER') THEN"),
    ("A3", "AMBER approval not logged", SQL_GATE,
     "    CHECK ((decision IN ('APPROVED', 'REJECTED')) = (actor_kind = 'human'))\n",
     "    CHECK (true)\n"),
    ("A4", "AMBER approval not logged", SQL_004,
     "WHERE ticket_id = NEW.ticket_id AND user_id = NEW.decided_by AND can_review) THEN",
     "WHERE ticket_id = NEW.ticket_id AND user_id = NEW.decided_by) THEN"),
    # --- rule 6: dict get --------------------------------------------------------------
    ("G1", "dict get used", "ticketgate/lanes.py",
     "RELEASABLE = frozenset({GREEN, APPROVED})",
     "RELEASABLE = frozenset({GREEN, APPROVED})\n_X = {}." + "get(\"x\")"),
]


# Task 5c: the answer verification rules (tests/test_answering.py).
TESTS_5C = ["tests/test_answering.py"]
VERIFY = "ticketgate/verify.py"
MUTATIONS_5C = [
    ("V1", "cited id not in the prompt accepted", VERIFY,
     "            elif c not in in_prompt:", "            elif False:"),
    ("V2", "number not in a cited chunk accepted", VERIFY,
     "            unsupported.append(n[\"raw\"])", "            pass"),
    ("V3", "Python arithmetic ignores the named roles (b - a)", VERIFY,
     "                r = vv[\"a\"][0] - vv[\"b\"][0]",
     "                r = vv[\"b\"][0] - vv[\"a\"][0]"),
    ("V4", "uncited answer allowed", VERIFY,
     "        if a[\"status\"] != \"abstain\" and not cites:", "        if False:"),
    ("V5", "unresolved reading shown without warning (verification)", VERIFY,
     "        if low:\n            flags.append(f\"{FLAG_LOW_CONF}", "        if False:\n            flags.append(f\"{FLAG_LOW_CONF}"),
    ("V6", "unresolved reading shown without warning (prompt)", "ticketgate/answer.py",
     "    if c[\"quality_class\"] in LOW_CONFIDENCE:\n        e[\"warning\"]",
     "    if False:\n        e[\"warning\"]"),
]

# Task 5d: status integrity, canonical calculations, false flags, charts,
# leak guard, packs (tests/test_answering.py, tests/test_charts.py).
TESTS_5D = ["tests/test_answering.py", "tests/test_charts.py"]
PACK = "ticketgate/pack.py"
MUTATIONS_5D = MUTATIONS_5C + [
    ("D1", "answered kept although missing evidence is listed", VERIFY,
     "        if a[\"status\"] == \"answered\" and [m for m in a[\"missing_evidence\"] if m.strip()]:",
     "        if False:"),
    ("D2a", "scale units (£000 / £m) not converted", VERIFY,
     "            f = sc[1] / target[1]", "            f = Decimal(1)"),
    ("D2b", "sign error in the answer text not flagged", VERIFY,
     "                            and r != 0 and n[\"neg\"] != (r < 0):",
     "                            and False:"),
    ("D3a", "page refs, citations, years, list numbers and dates not masked", VERIFY,
     "        masked, ignored = mask_non_quantities(a[\"answer\"])",
     "        masked, ignored = a[\"answer\"], []"),
    ("D3b", "rounded numbers not recognised", VERIFY,
     "            src = next((raw for v, raw in cited_nums if _rounds_to(n, v)), None)",
     "            src = None"),
    ("D4a", "chart reading not flagged approximate", VERIFY,
     "        if a[\"approximate_sources\"]:", "        if False:"),
    ("D4b", "chart reading cited without its source chart chunk", VERIFY,
     "                    cites.append(lab_of[src])", "                    pass"),
    ("D4c", "chart call cap ignored", "ticketgate/charts.py",
     "        if self.calls_sent() >= self.max_calls:", "        if False:"),
    ("D6", "leak guard off", VERIFY, "        k = leak_check([text], data_texts)\n", "        k = []\n"),
    ("D10", "an earlier pack directory can be reused", PACK,
     "        run_id = now.strftime(\"%Y%m%dT%H%M%SZ\") + \"-\" + secrets.token_hex(3)\n"
     "        path = os.path.join(ticket_root, run_id)\n"
     "        try:\n"
     "            os.makedirs(path)          # fails if it exists: an earlier pack is never overwritten",
     "        run_id = now.strftime(\"%Y%m%dT%H%M%SZ\")\n"
     "        path = os.path.join(ticket_root, run_id)\n"
     "        try:\n"
     "            os.makedirs(path, exist_ok=True)"),
]
# Task 5e: quote-backed claims, cell provenance, asks, dashes, conflicts,
# quoted-history attribution, leak guard per field.
ANSWER = "ticketgate/answer.py"
MUTATIONS_5E = MUTATIONS_5D + [
    ("E1a", "claim quote not checked against its cited item", VERIFY,
     "    elif not quote_in(q, src):", "    elif False:"),
    ("E1b", "claim numbers not checked against its quote", VERIFY,
     "            p.append(f\"the claim states {n['raw']}, which is not in its quote\")", "            pass"),
    ("E1c", "answer kept although no claim verifies", VERIFY,
     "        if a[\"status\"] != \"abstain\" and n_verified == 0:", "        if False:"),
    ("E1d", "OCR confusables not normalised", VERIFY,
     "    for _ in range(8):\n        t = _O_DIGIT", "    for _ in range(0):\n        t = _O_DIGIT"),
    ("E1e", "table cell provenance not checked", VERIFY,
     "            _check_cell(cl, ch, ctx, vraw, crec)", "            pass"),
    ("E1f", "claimed row label not compared with the stored row", VERIFY,
     "    matched = [r for r in rows if norm_label(r[\"meta\"][\"row_label\"] or \"\") == want]",
     "    matched = rows"),
    ("E2a", "answered allowed with an unsupported ask", VERIFY,
     "        if a[\"status\"] == \"answered\" and not_supported:", "        if False:"),
    ("E2b", "an ask missing from the answer counts as supported", VERIFY,
     "               \"status\": \"not_supported\", \"claims\": [], \"problems\": []}",
     "               \"status\": \"supported\", \"claims\": [], \"problems\": []}"),
    ("E2c", "unsupported asks not listed in the final text", VERIFY,
     "        if a[\"answer\"] and a[\"unsupported_asks\"] and a[\"status\"] != \"abstain\":",
     "        if False:"),
    ("E2d", "call-1 ask quotes not checked against the question", ANSWER,
     "            if not k[\"quote\"].strip() or norm_ws(k[\"quote\"]) not in norm_ws(question_quote):",
     "            if False:"),
    ("E3a", "a dash cell named by a claim may be stated as zero", VERIFY,
     "    if is_dash(cell[\"raw\"]):", "    if False:"),
    ("E3b", "answer text may state zero for a dash cell", VERIFY,
     "            if f\" {lab} \" in f\" {norm_label(snt)} \" and states_zero(snt):",
     "            if False:"),
    ("E4a", "conflict quotes not checked", VERIFY,
     "            if not quote_in(q, ctx.text_of(c)):", "            if False:"),
    ("E4b", "conflict values need not be in the answer", VERIFY,
     "            if (\"num\", vq[0][\"value\"]) not in ans_keys:", "            if False:"),
    ("E5a", "quoted message's sender and date not checked", VERIFY,
     "        if not (s_ok and d_ok):", "        if False:"),
    ("E5b", "quote from a quoted message accepted under the outer message", VERIFY,
     "        others = ctx.where_quote(q, c)", "        others = []"),
    ("F1", "a zero beside the dash sentence is exempted again", VERIFY,
     "            if f\" {lab} \" in f\" {norm_label(snt)} \" and states_zero(snt):",
     "            if f\" {lab} \" in f\" {norm_label(snt)} \" and states_zero(snt) and not has_dash_phrase(snt):"),
    ("F2a", "a quote need not hold the claimed value", VERIFY,
     "                qp.append(f\"value {value!r} is not in the quote\")\n    elif",
     "                pass\n    elif"),
    ("F2b", "a verified stored cell does not forgive the quote", VERIFY,
     "    if qp and cell_ok:", "    if False:"),
    ("F3a", "unit strings (\u00a3000) read as amounts", VERIFY,
     "    (\"unit\", re.compile(r\"[\u00a3$\u20ac]", "    (\"unit\", re.compile(r\"(?!x)x[\u00a3$\u20ac]"),
    ("F3b", "names with numbers (IFRS 17) read as amounts", VERIFY,
     "    (\"name\", re.compile(r\"", "    (\"name\", re.compile(r\"(?!x)x"),
    ("F4", "a date-typed value is checked as a number", VERIFY,
     "        if vt == \"date\":", "        if False:"),
    ("F5", "ellipsis fragments not required in order", VERIFY,
     "        i = t.find(f, pos)", "        i = t.find(f)"),
    ("E6", "refusal sentence dropped when another field leaks", VERIFY,
     "        keep = A.OUT_OF_SCOPE_ANSWER if A.OUT_OF_SCOPE_ANSWER in a[\"answer\"] else \"\"",
     "        keep = \"\""),
]
SUITES = {"gate": (TESTS, MUTATIONS), "5c": (TESTS_5C, MUTATIONS_5C), "5d": (TESTS_5D, MUTATIONS_5D),
          "5e": (TESTS_5D, MUTATIONS_5E)}


def _copy_tree(dst: str) -> None:
    ignore = shutil.ignore_patterns("__pycache__", "out", "*.pyc")
    for name in COPY:
        src = os.path.join(PROJECT_ROOT, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, name), ignore=ignore)
        else:
            shutil.copy2(src, os.path.join(dst, name))


def _env() -> dict:
    env = dict(os.environ)
    for k, v in load_dotenv(os.path.join(PROJECT_ROOT, ".env")).items():
        if k not in env:
            env[k] = v                       # passed to the child only; never printed or written
    env["TEST_DATABASE"] = "tickets_mutation_test"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _pytest(workdir: str, env: dict, tests: list[str] = TESTS) -> tuple[str, list[str], str]:
    cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-x", "-rf", *tests]
    proc = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, text=True, timeout=1800)
    out = proc.stdout + proc.stderr
    failed = re.findall(r"^FAILED (\S+)", out, flags=re.M)
    summary = out.strip().splitlines()[-1] if out.strip() else ""
    if failed:
        return "KILLED", failed, summary
    if proc.returncode == 0:
        return "SURVIVED", [], summary
    return "ERROR", [], summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--suite", choices=sorted(SUITES), default="gate")
    args = ap.parse_args()
    tests, mutations = SUITES[args.suite]
    chosen = [m for m in mutations if args.only is None or m[0] in args.only]
    env = _env()
    base = tempfile.mkdtemp(prefix="tg-mutation-")
    clean = os.path.join(base, "clean")
    work = os.path.join(base, "work")
    try:
        os.makedirs(clean)
        _copy_tree(clean)
        shutil.copytree(clean, work)
        t0 = time.monotonic()
        status, failed, summary = _pytest(work, env, tests)
        print(f"baseline (no mutation): {'PASS' if status == 'SURVIVED' else status}  [{summary}]",
              flush=True)
        for f in failed:
            print(f"     failed: {f}", flush=True)
        if status != "SURVIVED":
            return 2
        print(f"  ({time.monotonic() - t0:.0f} s)\n", flush=True)
        results = []
        for mid, rule, rel, old, new in chosen:
            shutil.rmtree(work)
            shutil.copytree(clean, work)           # restore before each mutation
            path = os.path.join(work, rel)
            with open(path, encoding="utf-8", newline="") as fh:
                text = fh.read()
            n = text.count(old)
            if n != 1:
                print(f"{mid}: mutation text found {n} times in {rel}; not applied", flush=True)
                results.append((mid, rule, "NOT APPLIED", []))
                continue
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text.replace(old, new))
            status, failed, summary = _pytest(work, env, tests)
            print(f"{mid} [{rule}] {rel}: {status}", flush=True)
            for f in failed:
                print(f"     failed: {f}", flush=True)
            if status != "KILLED":
                print(f"     {summary}", flush=True)
            results.append((mid, rule, status, failed))
        # restored copy passes again
        shutil.rmtree(work)
        shutil.copytree(clean, work)
        status, failed, summary = _pytest(work, env, tests)
        print(f"\nafter restore: {'PASS' if status == 'SURVIVED' else status}  [{summary}]")
        for f in failed:
            print(f"     failed: {f}", flush=True)
        killed = sum(1 for r in results if r[2] == "KILLED")
        print(f"killed {killed}/{len(results)}")
        return 0 if killed == len(results) and status == "SURVIVED" else 1
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
