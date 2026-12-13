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
         "tests/test_no_dict_get.py", "tests/test_lanes.py", "tests/test_amber_index.py"]
SQL_GATE = "db/migrations/002_schema.sql"
SQL_004 = "db/migrations/004_attention_duplicates_freeze.sql"
# Task 7: 011 replaces fetch_released_source, chunk_guard and lane_decision_guard,
# so the gate mutations on those functions target 011 (the 002/004 bodies are dead).
SQL_011 = "db/migrations/011_amber_flagged.sql"

# (id, rule broken, file, old text, new text)
MUTATIONS = [
    # --- RED released ----------------------------------------------------------
    ("R1", "RED released", "ticketgate/lanes.py",
     "RELEASABLE = frozenset({GREEN, APPROVED})", "RELEASABLE = frozenset({GREEN, APPROVED, RED})"),
    ("R2", "RED released", SQL_011,
     "    IF p_decision IN ('GREEN', 'APPROVED') THEN",
     "    IF p_decision IN ('GREEN', 'APPROVED', 'RED') THEN"),
    ("R3", "RED released", SQL_011,
     "    IF cur IN ('RED', 'REJECTED') THEN", "    IF cur IN ('REJECTED') THEN"),
    ("R4", "RED released", "ticketgate/lanes.py",
     "    if receipt[\"verdict\"] == VERDICT_INFECTED:\n        return RED,",
     "    if receipt[\"verdict\"] == VERDICT_INFECTED:\n        return GREEN,"),
    # --- a part read before it is CLEAN, or a part that is not released ---------------------------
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
    ("C5", "read before CLEAN", SQL_011,
     "    IF tlane IS DISTINCT FROM 'GREEN' THEN", "    IF false THEN"),
    ("C6", "read before CLEAN", SQL_011,
     "    IF tg.part_release(p_ticket, p_part) IS NULL THEN", "    IF false THEN"),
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
    ("P4", "PENDING passable", SQL_011,
     "    IF p_decision IN ('GREEN', 'APPROVED') THEN",
     "    IF p_decision IN ('GREEN', 'APPROVED', 'NEEDS_ATTENTION') THEN"),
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
    # --- task 7: AMBER is read only with its flags; RED and humans never set lanes ---------
    ("A1", "AMBER read without its flags", SQL_011,
     "        IF NOT (need <@ NEW.quality_flags) THEN", "        IF false THEN"),
    ("A2", "AMBER with a don't-touch code released", SQL_011,
     "    IF p_decision = 'AMBER' AND coalesce(cardinality(p_codes), 0) > 0\n"
     "            AND p_codes <@ tg.amber_readable_codes() THEN",
     "    IF p_decision = 'AMBER' THEN"),
    ("A3", "a human sets a lane", SQL_011,
     "    IF NEW.actor_kind = 'human' THEN", "    IF false THEN"),
    ("A4", "AMBER with a don't-touch code stored", SQL_011,
     "            cardinality(NEW.reason_codes) > 0 AND NEW.reason_codes <@ tg.amber_readable_codes()) THEN",
     "            true) THEN"),
    ("A5", "unknown code is AMBER, not RED", "ticketgate/lanes.py",
     "    if all(c in AMBER_CODES for c in codes):", "    if True:"),
    ("A6", "index drops the AMBER flags", "scripts/build_index.py",
     "            if c.part_id in flagged:", "            if False:"),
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
    ("E1d", "OCR confusables not normalised", "ticketgate/docmodel.py",
     "    for _ in range(8):\n        t = _SN_O_DIGIT", "    for _ in range(0):\n        t = _SN_O_DIGIT"),
    ("E1e", "table cell provenance not checked", VERIFY,
     "            _check_cell(cl, ch, ctx, vraw, crec)", "            pass"),
    ("E1f", "claimed row label not compared with the stored row", VERIFY,
     "    matched = [r for r in rows if norm_label(r[\"meta\"][\"row_label\"] or \"\") == want]",
     "    matched = rows"),
    ("E2a", "answered allowed with an unsupported ask", VERIFY,
     "        if a[\"status\"] == \"answered\" and not_supported:", "        if False:"),
    ("E2b", "an ask missing from the answer counts as supported", VERIFY,
     "\"status\": \"not_supported\", \"claims\": [], \"problems\": [], \"notes\": []}",
     "\"status\": \"supported\", \"claims\": [], \"problems\": [], \"notes\": []}"),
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
    ("B4a", "page claim not compared with the chunk's page metadata", VERIFY,
     "    if matched is None:\n        p.append(f\"page {value!r} is not the cited chunk's page",
     "    if False:\n        p.append(f\"page {value!r} is not the cited chunk's page"),
    ("B4b", "'printed' qualifier ignored (physical page accepted as printed)", VERIFY,
     "    if which != \"printed\" and phys is not None and num.lstrip(\"0\") == phys:",
     "    if phys is not None and num.lstrip(\"0\") == phys:"),
    ("B4c", "page claim on an email message accepted", VERIFY,
     "    if ch is None or (ch[\"page_physical\"] is None and not ch[\"page_printed\"]):\n        p.append(f\"{c} has no page",
     "    if False:\n        p.append(f\"{c} has no page"),
]
GEOM = "ticketgate/figure_geometry.py"
CHUNKING = "ticketgate/chunking.py"
RETRIEVE = "ticketgate/retrieve.py"
MUTATIONS_5E += [
    ("B1a", "a number need not be taller than its labels to be a value", GEOM,
     "              and _h(l) >= cfg.value_height_ratio * ref_h]", "              ]"),
    ("B1b", "timeline box paired with the first month, not the nearest", GEOM,
     "            key = min(spine, key=lambda s: (abs(_cy(s) - bcy), _cy(s)))", "            key = spine[0]"),
    ("B1c", "a large vertical gap does not end a label", GEOM,
     "            if _h(l) < cur[\"_h\"] and gap <= cfg.label_gap_ratio * _h(l):",
     "            if _h(l) < cur[\"_h\"]:"),
    ("B1d", "figure text evidence not flagged as approximate", VERIFY,
     "            if ch[\"kind\"] == \"figure_text\":", "            if False:"),
    ("B2a", "exact leg reads text_norm, not the search copy", RETRIEVE,
     "c[\"text_search\"].lower()) for cid, c in", "c[\"text_norm\"].lower()) for cid, c in"),
    ("B2b", "query not search-normalised", RETRIEVE,
     "        sq = D.search_norm(query)", "        sq = query"),
    ("B3a", "header/footer/number regions chunked as text", CHUNKING,
     "        if b.label in D.FURNITURE_LABELS:\n            furniture.setdefault",
     "        if False:\n            furniture.setdefault"),
    ("B3b", "list intro not kept with its bullets", CHUNKING,
     "        return j - 1\n", "        return i\n"),
]
MUTATIONS_5E += [
    ("B4d", "a page claim needs a quote again", VERIFY,
     "    if not norm_quote(q) and vt == \"page\":", "    if False:"),
    ("B5a", "a constraint ask is checked as a deliverable (needs claims)", VERIFY,
     "        elif rec[\"kind\"] == \"constraint\":", "        elif False:"),
    ("B5b", "the unit constraint is not checked", VERIFY,
     "                if u and not unit_in_answer(u, ans):", "                if False:"),
    ("B5e", "a unit wrapped around a number is not recognised", VERIFY,
     "    return re.search(cur + r", "    return None and re.search(cur + r"),
    ("B6b", "a value's ellipsis fragments are not accepted", VERIFY,
     "            if norm_quote(value).casefold() not in nq and not quote_in(value.casefold(), q.casefold()):",
     "            if norm_quote(value).casefold() not in nq:"),
    ("B5c", "a question of constraints only is accepted", ANSWER,
     "        if not errs and not any(_ask_kind(k) == \"deliverable\" for k in asks):",
     "        if False:"),
    ("B5d", "a missing kind becomes a constraint (fail open)", ANSWER,
     "    return \"constraint\" if \"kind\" in k and k[\"kind\"] == \"constraint\" else \"deliverable\"",
     "    return \"deliverable\" if \"kind\" in k and k[\"kind\"] == \"deliverable\" else \"constraint\""),
    ("B6a", "the prompt no longer says how to join quote fragments", ANSWER,
     "never join fragments with any other punctuation or words", "join fragments as you like"),
]
REREAD = "ticketgate/reread.py"
MUTATIONS_5E += [
    ("R1", "second reading not compared (every re-read counts as agreement)", REREAD,
     "    if any(_key(kind, x) == _key(kind, v) for x in b_vals):", "    if True:"),
    ("R2", "readers differ but the answer stays answered", REREAD,
     "    if a[\"status\"] == \"answered\":\n        a[\"status\"] = \"partly\"",
     "    if False:\n        a[\"status\"] = \"partly\""),
    ("R3", "readers differ but the claim stays verified", REREAD,
     "        t[\"claim\"][\"verified\"] = False", "        pass"),
    ("R4", "the second reading is not shown in the answer text", REREAD,
     "    a[\"answer\"] = (a[\"answer\"] or \"\") + (", "    a[\"answer\"] = (a[\"answer\"] or \"\") + 0 * ("),
    ("R5", "a missing crop or failed reader is not flagged", REREAD,
     "        a[\"flags\"].append(f\"{SINGLE_FLAG}: {v} ({rec['reason']})\")", "        pass"),
    ("R6", "identifiers cited from the email body are re-read", REREAD,
     "        if c[\"kind\"] == \"email_message\" or c[\"part_id\"] is None or c[\"page_physical\"] is None:\n            continue",
     "        if c[\"page_physical\"] is None:\n            c = dict(c, part_id=\"part-0001\", page_physical=7)"),
]
LLM = "ticketgate/llm.py"
MUTATIONS_5E += [
    ("R7", "an amount with a unit suffix is taken for a code", REREAD,
     "            if kind == \"code\" and (_AMOUNT.fullmatch(v) or", "            if kind == \"code\" and (False or"),
    ("R8", "an amount after a currency symbol is taken for a code", REREAD,
     "or (s > 0 and text[s - 1] in _CURRENCY)):", "or False):"),
    ("P1", "replay-only falls through to sending", LLM,
     "        if self.replay_only:\n            raise AllModelsFailed(", "        if False:\n            raise AllModelsFailed("),
    ("P2", "replay-only uses the real provider (network)", LLM,
     "        if self.replay_only:\n            if \"replay-only\" not in self._providers:",
     "        if False:\n            if \"replay-only\" not in self._providers:"),
    ("P4", "--ticket accepts a ticket without a sealed build", "scripts/answer_ticket.py",
     "        raise TicketRefused(f\"--ticket {tid} has no sealed build ({type(exc).__name__})\") from None",
     "        chunks = [None]"),
    ("P5", "--ticket accepts another email's ticket", "scripts/answer_ticket.py",
     "    if row[0] != email_sha:", "    if False:"),
    ("P3", "replay-only still reads the key", LLM,
     "        if self.replay_only:\n            return out\n", ""),
    # task 7 review fixes (Route Review email, 13 Dec)
    ("V9", "a repeated column header is accepted without a period", VERIFY,
     "        if len(cells) > 1:", "        if False:"),
    ("V10", "any positive amount is taken to agree with a negative result", VERIFY,
     "                    if r < 0 and not n[\"neg\"] and states_decrease_before(masked, n[\"start\"]):",
     "                    if r < 0 and not n[\"neg\"]:"),
    ("V11", "questions of earlier messages are answered even when the latest asks its own", "ticketgate/answer.py",
     "    if not own or _POINTS_TO_EARLIER.search(latest[\"text\"] or \"\"):", "    if True:"),
    ("V12", "a period spelled out (Quarter 3) is not matched to Q3", VERIFY,
     "    if cl[\"period\"].strip() and f\" {norm_period(cl['period'])} \" not in f\" {where} \":",
     "    if cl[\"period\"].strip() and f\" {norm_label(cl['period'])} \" not in f\" {where} \":"),
    ("V13", "table header words are compared for unreported conflicts", VERIFY,
     "        return ch is None or ch[\"kind\"] not in (\"table\", \"table_row\")", "        return True"),
    ("V14", "an unreported conflict in the evidence is not flagged", VERIFY,
     "        flags += unreported_conflicts(a, ctx)\n", ""),
    ("V15", "per-ask search replaces the whole question's evidence", "ticketgate/answering.py",
     "    out = list(lists[0][:k]) if lists else []", "    out = []"),
    ("V16", "footnotes marked in a retrieved table are not added", "ticketgate/answering.py",
     "            if re.search(rf\"(?:(?<=[A-Za-z)\\]])|\\u0001){n}(?!\\d)\", text):", "            if False:"),
]
TESTS_5E = TESTS_5D + ["tests/test_figure_geometry.py", "tests/test_chunk_hygiene.py", "tests/test_rag_db.py",
                         "tests/test_reread.py"]
SUITES = {"gate": (TESTS, MUTATIONS), "5c": (TESTS_5C, MUTATIONS_5C), "5d": (TESTS_5D, MUTATIONS_5D),
          "5e": (TESTS_5E, MUTATIONS_5E)}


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
