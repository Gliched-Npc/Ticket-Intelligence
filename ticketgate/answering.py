"""Answering run for one ticket: extraction call, retrieval, evidence pack,
one consolidated answering call, Python verification, readback.

Used by scripts/answer_ticket.py and by the tests (with the fake provider
and the hash embedder). Writes nothing but tg.llm_calls rows (through
ticketgate.llm); the submission pack is written by ticketgate.pack.
"""

from __future__ import annotations

import inspect
import json
import math
import re
import time
from collections import Counter

from ticketgate import answer as A
from ticketgate import asked as K
from ticketgate import facts as F
from ticketgate import llm as L
from ticketgate import quality as QI
from ticketgate import verify as V

CUT_OFF = "the model's reply was cut off at its output limit, also after one repair: abstain"
FLAG_UNLISTED = "the latest message also asks this, and it is not answered here: "


class AnsweringError(Exception):
    pass


def _extract_prompt_fn(thread, repair_note: str | None):
    def make(budget, count, spec):
        p = A.prompt_extract(thread)
        if repair_note:
            p = p.replace("TASK: extract\n", "TASK: extract_repair\n" + repair_note + "\n", 1)
        n = count(p)
        if n > budget:
            return None, {"reason": f"thread prompt {n} tokens > budget {budget}", "tokens_counted": n}
        return p, {"tokens_counted": n, "chunk_ids": [m["chunk_id"] for m in thread]}
    return make


def _answer_prompt_fn(pack: A.Pack, repair_note: str | None, *, purpose: str = "answer"):
    def make(budget, count, spec):
        if len(pack.questions) > int(spec.opt("questions_per_call", len(pack.questions))):
            return None, {"reason": f"takes {spec.opt('questions_per_call')} question(s) per call; split per question",
                          "tokens_counted": None}

        def whole(p: str) -> str:
            if repair_note:
                p = p.replace("TASK: answer\n", f"TASK: {purpose}\n" + repair_note + "\n", 1)
            return p
        p = pack.fit(budget, lambda s: count(whole(s)))     # what is added must fit too
        if p is None:
            return None, {"reason": f"even one evidence item per question exceeds the budget {budget}",
                          "tokens_counted": pack.tokens_counted}
        p = whole(p)
        return p, {"tokens_counted": pack.tokens_counted, "chunk_ids": pack.chunk_ids_in_prompt(),
                   "labels": dict(pack.labels), "kept": {k: list(v) for k, v in pack.kept.items()},
                   "reduced": sorted(pack.reduced), "prompt": p}
    return make


def _restore(pack: A.Pack, meta: dict) -> str:
    pack.labels = dict(meta["labels"])
    pack.kept = {k: list(v) for k, v in meta["kept"].items()}
    pack.reduced = set(meta["reduced"])
    return meta["prompt"]


ASK_EXTRA = 3        # best hits of each ask added after the whole question's evidence
MANY_ASKS = 4        # a question with this many asks to search for is a broad one ...
MANY_EXTRA = 5       # ... and gets this many hits per ask; with 3, evidence that came 4th was missed


def merge_ranked(lists: list[list[str]], k: int, per_ask: int = ASK_EXTRA) -> list[str]:
    """The whole question's top k (lists[0]) unchanged, then the top per_ask
    of each ask's list (lists[1:]) that are not in yet. Never drops evidence
    the whole-question search found: on the real ticket, sharing k slots
    in turn pushed a question's rank-6 evidence out."""
    out = list(lists[0][:k]) if lists else []
    for lst in lists[1:]:
        for c in lst[:per_ask]:
            if c not in out:
                out.append(c)
    return out


def whole_tables(hits: list[dict]) -> list[str]:
    """The tables the search added whole because one of their rows was found. They stand last in its list, so a cut
    at the best hits would always drop them."""
    return [h["chunk_id"] for h in hits if "expanded" in h["scores"] and h["scores"]["expanded"] == "parent_table"]


def other_tables(ids: list[str], chunks: dict) -> list[str]:
    """The tables not in ids of each page that ids hold two or more pieces of: the tables of one page mostly belong to
    one subject, and which of them ranks well changes with small changes in the wording of a question."""
    def page(c): return c["part_id"], c["page_physical"]
    found = Counter(page(chunks[c]) for c in ids if c in chunks and chunks[c]["page_physical"] is not None)
    return [cid for cid, c in chunks.items() if c["kind"] == "table" and cid not in ids and found[page(c)] >= 2]


BESIDE_CHARS = 12_000    # of text beside the evidence, per question: about an eighth of what a question sends already


def text_beside(ids: list[str], best: int, chunks: dict) -> list[str]:
    """The paragraphs not in ids of each page that ids hold two or more pieces of, or that one of the best tables stands on:
    the sentence that explains a table ("the scheme holds these assets") seldom ranks well itself. Fullest pages first."""
    def page(c): return c["part_id"], c["page_physical"]
    found = Counter(page(chunks[c]) for c in ids if c in chunks and chunks[c]["page_physical"] is not None)
    found.update({page(chunks[c]): 1 for c in ids[:best] if c in chunks and chunks[c]["kind"] in ("table", "table_row")})
    out, left = [], BESIDE_CHARS
    for cid, c in sorted(((cid, c) for cid, c in chunks.items() if c["kind"] == "paragraph" and cid not in ids and found[page(c)] >= 2
                          and len(_own_text(c)) >= 60), key=lambda x: -found[page(x[1])]):
        if len(c["text"]) <= left:
            out.append(cid)
            left -= len(c["text"])
    return out


def ask_queries(q: dict) -> list[tuple[dict, list[str]]]:
    """What to search for each deliverable ask of a question with two or more: the ask written out in full, then its
    own words, which alone can lose the topic. Nothing for an ask that only says how to present the answer (search "")."""
    whole = q["quote"].strip()
    asks = [k for k in (q["asks"] if "asks" in q else [])
            if k["kind"] == "deliverable" and k["quote"].strip() and k["quote"].strip() != whole]
    if len(asks) < 2:
        return []
    out = []
    for k in asks:
        full = k["search"] if "search" in k else None
        if full != "":
            out.append((k, [x for x in dict.fromkeys([full, k["quote"]]) if x and x.strip() != whole]))
    return out


_SUPERSCRIPT = {"¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁰": "0"}
_FOOTNOTE_START = re.compile(r"^\s*(\d{1,3})\s+[A-Z]")


def _own_text(c: dict) -> str:
    lines = c["text"].splitlines()
    return "\n".join(lines[1:]) if lines and lines[0].startswith("Section:") else c["text"]


def footnotes_for(ids: list[str], chunks: dict, limit: int = 3) -> list[str]:
    """Footnotes of the tables in ids: a paragraph on the same page of the same
    part that starts with a number ("72 Prior periods have been restated...")
    which the table text carries as a marker (a number glued to a word or a
    bracket, "(Restated)72", or a superscript, "Total³"). The plan's "footnote
    linked to its parent"; found on the real ticket, where footnote 72 ranked
    1,099th for the question that asked about it."""
    out: list[str] = []
    for cid in ids:
        t = chunks[cid] if cid in chunks else None
        if t is None or t["kind"] not in ("table", "table_row"):
            continue
        text = t["text"]
        for sup, d in _SUPERSCRIPT.items():
            text = text.replace(sup, "\u0001" + d)        # a superscript digit is always a marker
        for cand_id, c in chunks.items():
            if len(out) >= limit:
                return out
            if cand_id in ids or cand_id in out or c["kind"] != "paragraph" \
                    or c["page_physical"] != t["page_physical"] or c["part_id"] != t["part_id"]:
                continue
            m = _FOOTNOTE_START.match(_own_text(c))
            if not m:
                continue
            n = m.group(1)
            if re.search(rf"(?:(?<=[A-Za-z)\]])|\u0001){n}(?!\d)", text):
                out.append(cand_id)
    return out


_FIGURE_REF = re.compile(r"\b(figure|fig\.?|chart|graph|exhibit)\s*(\d{1,3}[a-z]?)\b", re.I)
_CAPTION = re.compile(r"^Nearby caption:\s*(.*)$", re.M)
CHART_TOP_N = 3      # a chart this high in a question's evidence is read (when chart reading is on)


def named_figures(text: str, chunks: dict, ids: list[str]) -> list[str]:
    """Chart chunks whose caption starts with a figure the text names
    ("Compare ... shown in Figure 2" -> the chart captioned "Figure 2: ...").
    Found on the real ticket: Q5 names Figure 2, whose chart chunk (page 49)
    was not in Q5's evidence."""
    want = {(("figure" if k.lower().startswith("fig") else k.lower()), n.lower())
            for k, n in _FIGURE_REF.findall(text)}
    if not want:
        return []
    out = []
    for cid, c in chunks.items():
        if c["kind"] != "chart" or cid in ids:
            continue
        m = _CAPTION.search(c["text"])
        cap = _FIGURE_REF.match(m.group(1).strip()) if m else None
        if cap and (("figure" if cap.group(1).lower().startswith("fig") else cap.group(1).lower()),
                    cap.group(2).lower()) in want:
            out.append(cid)
    return out


_PAGE_REF = re.compile(
    r"\b(?:(?P<end>first|last|final)\s+(?:physical\s+)?(?:pdf\s+)?page\b"
    r"|(?P<printed>printed\s+)?(?:pages\s+(?:numbers?\s+|nos?\.?\s*)?|pp\.\s*)(?P<many>\d+(?:(?:\s*(?:,|and|&|to|[-\u2013])\s*)+\d+)*)"
    r"|(?P<printed1>printed\s+)?(?:page\s+(?:number\s+|no\.?\s*)?|p\.\s*)(?P<one>\d+))", re.I)
MAX_NAMED_PAGES = 10     # shortcut: a question naming more pages gets none of them; raise it if such questions are missed


def named_pages(text: str, chunks: dict, ids: list[str]) -> list[str]:
    """The stored text of the pages the text names ("the final page", "pages 4-6"), top of the page first.
    Search ranks by words and a chunk does not say which page it is on. A page number is the physical one
    unless the text says "printed page 4"; a table comes whole, without its rows."""
    physical, printed, last = set(), set(), False
    for m in _PAGE_REF.finditer(text):
        if m["end"]:
            if m["end"].lower() == "first":
                physical.add(1)
            else:
                last = True
            continue
        found = printed if m["printed"] or m["printed1"] else physical
        for a, b in re.findall(r"(\d+)(?:\s*(?:to|[-\u2013])\s*(\d+))?", m["many"] or m["one"], re.I):
            found.update(range(int(a), min(int(b or a), int(a) + MAX_NAMED_PAGES) + 1))
    if not (physical or printed or last) or len(physical) + len(printed) > MAX_NAMED_PAGES:
        return []
    out = [c for cid, c in chunks.items() if cid not in ids and c["page_physical"] is not None
           and (c["page_physical"] in physical or last and c["page_physical"] == A.page_count(c)
                or c["page_printed"] in {str(n) for n in printed})
           and not (c["kind"] == "table_row" and "table_chunk_id" in c["meta"] and c["meta"]["table_chunk_id"] in chunks)]
    out.sort(key=lambda c: (c["part_id"], c["page_physical"], c["bbox"][1] if c["bbox"] else 0, c["chunk_id"]))
    return [c["chunk_id"] for c in out]


def _accepts_kw(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _retrieve(retriever, query: str) -> dict:
    if _accepts_kw(retriever.retrieve, "include_email"):
        return retriever.retrieve(query, include_email=False)
    return retriever.retrieve(query)


def _batch_questions(questions: list[dict], ranked: dict, chunks: dict, thread: list[dict],
                     client: L.LLMClient) -> list[list[dict]]:
    if len(questions) <= 1:
        return [list(questions)]
    chain = client.chain()
    first_budget = int(chain[0].opt("prompt_token_budget")) if chain and chain[0].opt("prompt_token_budget") else 200_000
    max_q = int(chain[0].opt("questions_per_call", 3)) if chain else 3
    if first_budget <= 20_000 or max_q == 1:
        return [[q] for q in questions]
    base_est = math.ceil((len(A.RULES_ANSWER) + sum(len(m["text"]) + 120 for m in thread)) / 3) + 500
    target_tokens = 16_000
    batches: list[list[dict]] = []
    cur: list[dict] = []
    cur_est = base_est
    for q in questions:
        q_chars = len(q["quote"]) + 250 + sum(
            len(chunks[cid]["text"]) + 250 for cid in ranked[q["qid"]] if cid in chunks
        )
        q_est = math.ceil(q_chars / 3)
        if cur and (len(cur) >= max_q or cur_est + q_est > target_tokens):
            batches.append(cur)
            cur = []
            cur_est = base_est
        cur.append(q)
        cur_est += q_est
    if cur:
        batches.append(cur)
    return batches


def _instructions_for(instructions: list[dict], qs: list[dict]) -> list[dict]:
    qids = {q["qid"] for q in qs}
    return [k for k in instructions
            if "ALL" in k["applies_to"] or not k["applies_to"] or any(qid in qids for qid in k["applies_to"])]


def _amounts(text: str) -> set[tuple]:
    return {(n["value"], n["neg"]) for n in V.numbers_in(text) if n["value"] is not None}


def _wrong_amounts(a: dict) -> set[tuple]:
    """The amounts of the answer our checks doubt: in no source, or with a wrong sign, size, currency or owner."""
    told = [f"{x}: the answer " for x in (V.WRONG_SIGN, V.ADDED_MINUS, V.WRONG_CURRENCY)] + [f"{V.FLAG_OWNER}: "]
    said = [f[len(x):] for f in a["flags"] for x in told if f.startswith(x)] + list(a["numbers_unsupported"])
    return {(n["value"], n["neg"]) for s in said for n in V.numbers_in(s)[:1] if n["value"] is not None}


def _wrong_results(a: dict) -> int:
    return sum(c["matches_model"] is False for c in a["calculations"]) + sum("(sign differs)" in f for f in a["flags"])


def _takes_repair(old: dict, new: dict) -> bool:
    """A corrected answer replaces the first one only when it has no more problems, no more wrong results and brings
    no doubted amount of its own. One the first answer states too is not new: with better proof a check only sees it now."""
    n = len(_actionable_verify_problems(new))
    return n <= len(_actionable_verify_problems(old)) and _wrong_results(new) <= _wrong_results(old) \
        and _wrong_amounts(new) <= _amounts(old["answer"]) | _wrong_amounts(old) \
        and not (old["status"] != "abstain" and new["status"] == "abstain" and n > 0)


def _actionable_verify_problems(a: dict) -> list[str]:
    if any(f.startswith(V.FLAG_LEAK) for f in a["flags"]):
        return []
    if a["model_status"] == "abstain" and a["status"] == "abstain" \
            and not any(V.PROBLEM_FACTS_NO_CLAIM in k["problems"] for k in a["asks"]) \
            and not any(f.startswith(V.WRONG_SIGN) for f in a["flags"]):
        return []
    probs: list[str] = []
    if "repair_candidates" in a and isinstance(a["repair_candidates"], list):
        for item in a["repair_candidates"]:
            if isinstance(item, str) and item.strip():
                probs.append(item.strip())
            elif isinstance(item, dict):
                if "detail" in item and item["detail"]:
                    msg = str(item["detail"])
                    if "hint" in item and item["hint"]:
                        msg += f" ({item['hint']})"
                    probs.append(msg)
                elif "problem" in item and item["problem"]:
                    probs.append(str(item["problem"]))
    for u in a["numbers_unsupported"]:
        probs.append(f"number {u} is not in any cited chunk")
    for c in a["calculations"]:
        for p in c["problems"]:
            probs.append(f"calculation {c['description']!r}: {p}")
        if c["matches_model"] is False:
            probs.append(f"calculation {c['description']!r}: model result {c['model_result']!r} "
                         f"differs from Python {c['python_result']}")
    for f in a["flags"]:
        if "(sign differs)" in f or V.FLAG_DASH in f or "dash rule:" in f:
            probs.append(f)
    for k in a["asks"]:
        for p in k["problems"]:
            if not p.startswith("status "):
                probs.append(f"ask {k['ask_id']}: {p}")
        for i, r in enumerate(k["claims"]):
            for p in r["problems"]:
                probs.append(f"ask {k['ask_id']} claim {i + 1}: {p}")
    for i, cf in enumerate(a["conflicts"]):
        for p in cf["problems"]:
            probs.append(f"conflict {i + 1}: {p}")
    if a["model_status"] != "abstain":
        for fl in (V.FLAG_UNCITED, V.FLAG_NO_CLAIM):
            if fl in a["flags"] and not probs:
                probs.append(fl)
    seen, out = set(), []
    for p in probs:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _chart_context(cid: str, chunks: dict, questions: list[dict], ranked: dict) -> tuple[list[str], list[str]]:
    ch = chunks[cid]
    page_key = (ch["part_id"] if "part_id" in ch else None, ch["page_physical"])
    ctx: list[str] = []
    if page_key[1] is not None:
        for ocid, oc in chunks.items():
            if ocid == cid or oc["kind"] in ("chart", "chart_reading", "email_message"):
                continue
            opart = oc["part_id"] if "part_id" in oc else None
            if opart == page_key[0] and oc["page_physical"] == page_key[1]:
                t = oc["text"].strip()
                if t:
                    ctx.append(t[:600])
                if len(ctx) >= 3:
                    break
    qs = [q["quote"] for q in questions if cid in ranked[q["qid"]] or any(
        (chunks[x]["part_id"] if "part_id" in chunks[x] else None, chunks[x]["page_physical"]) == page_key
        for x in ranked[q["qid"]][:3] if x in chunks and chunks[x]["page_physical"] is not None
    )]
    return ctx, qs


def _read_chart(chart_reader, chunk: dict, page_context: list[str], questions: list[str]):
    if _accepts_kw(chart_reader.read, "page_context") and _accepts_kw(chart_reader.read, "questions"):
        return chart_reader.read(chunk, page_context=page_context, questions=questions)
    return chart_reader.read(chunk)


def run(*, conn, user_id: str, ticket_id: str, retriever, client: L.LLMClient,
        evidence_k: int | None = None, log=print, after_retrieval=None, chart_reader=None,
        earlier_questions: str = "skip", retrieval_mode: str = "question+asks",
        quality_issues: list[dict] | None = None, database_step: str = "pick") -> dict:
    """evidence_k: pieces of evidence per question; None: the setting of the profile's first model, else 8.
    after_retrieval(): called once retrieval is done and before call 2,
    e.g. to release GPU workers so a local model has the memory.
    chart_reader: a ticketgate.charts.ChartReader to read the chart that is a
    question's top evidence (off when None).
    earlier_questions: "skip" (answer.select_questions) or "answer" (every
    question of the thread, as before task 7; for replaying older runs).
    retrieval_mode: "question+asks" (default) also searches with each
    deliverable ask of a question that has two or more, adds each ask's best
    hits (merge_ranked) and the footnotes of retrieved tables
    (footnotes_for) and the text of pages the question names (named_pages); "question" searches with the whole question only
    (as before task 7, for replaying older runs).
    quality_issues: the ticket's document issues (Task 8, ticketgate.quality):
    listed on their evidence chunks in the prompt as known source issues, and
    a flag on every answer that cites such a chunk.
    database_step: "pick" (default): after retrieval the model names the stored
    table cell that answers a question and Python copies its number
    (facts.hit_from_pick); it is delivered when RAG gives the same number
    (facts.same_number), otherwise the RAG answer stays; "exact": only questions worded like the table are
    answered from the database (for replaying older runs)."""
    if database_step not in ("pick", "exact"):
        raise ValueError("database_step must be 'pick' or 'exact'")
    if earlier_questions not in ("skip", "answer"):
        raise ValueError("earlier_questions must be 'skip' or 'answer'")
    if retrieval_mode not in ("question", "question+asks"):
        raise ValueError("retrieval_mode must be 'question' or 'question+asks'")
    if evidence_k is None:
        evidence_k = int(client.chain()[0].opt("evidence_k", 8))
    t_all = time.perf_counter()
    times: dict[str, float] = {}
    calls: list[dict] = []

    def tick(name, t0):
        times[name] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    chunks = dict(retriever.chunks())      # a copy: chart readings are added to it, never to the build
    chunks = QI.units_from_same_rows(chunks)
    if quality_issues:
        chunks = QI.annotate_chunks(chunks, quality_issues)
    emails = [c for c in chunks.values() if c["kind"] == "email_message"]
    if not emails:
        raise AnsweringError("the build has no email message chunks")
    thread = A.thread_from_chunks(emails)
    tick("load", t0)

    # --- call 1: questions and instructions --------------------------------
    t0 = time.perf_counter()
    res = client.call("extract", A.SYSTEM_EXTRACT, A.EXTRACT_SCHEMA, _extract_prompt_fn(thread, None))
    calls.append(_call_info(res, "extract"))
    ext, parse_problem = _parse_extract(res.text, thread, unlisted=earlier_questions == "skip")
    # a typed question is known without the model: only a reply that cannot be read is worth asking again
    typed = A.typed_message(thread) is not None and K.pointer(A.typed_message(thread)["text"]) is None
    if parse_problem or (ext.problems and not typed):
        note = ("Your previous output had these problems; output a corrected JSON object:\n- "
                + "\n- ".join(([parse_problem] if parse_problem else []) + ext.problems[:30]))
        log(f"extraction: {len(ext.problems) + bool(parse_problem)} problems; one repair call")
        res2 = client.call("extract_repair", A.SYSTEM_EXTRACT, A.EXTRACT_SCHEMA,
                           _extract_prompt_fn(thread, note))
        calls.append(_call_info(res2, "extract_repair"))
        ext2, parse_problem2 = _parse_extract(res2.text, thread, unlisted=earlier_questions == "skip")
        if parse_problem2 is None and ext2.questions and (
            parse_problem is not None
            or not ext.questions
            or len(ext2.problems) < len(ext.problems)
            or (len(ext2.problems) == len(ext.problems) and len(ext2.questions) >= len(ext.questions))
        ):
            ext, parse_problem = ext2, None
    unlisted = []
    if earlier_questions == "skip":
        unlisted = A.unlisted_requests(ext.questions, thread)
        ext.questions, ext.earlier = A.select_questions(ext.questions, thread)
    if unlisted:
        log(f"extraction: {len(unlisted)} request(s) of the latest message could not be taken up as questions")
    if ext.earlier:
        log(f"extraction: {len(ext.earlier)} question(s) from earlier messages not answered separately: "
            + ", ".join(q["qid"] for q in ext.earlier))
    if not ext.questions:
        raise AnsweringError("no valid question could be extracted from the thread: "
                             + "; ".join(([parse_problem] if parse_problem else []) + ext.problems[:10]))
    tick("call1_extract", t0)
    log(f"extraction: {len(ext.questions)} questions, {len(ext.instructions)} instructions, "
        f"{len(ext.dropped)} items dropped")

    # --- database first: one stored cell per question, verified like any answer
    t0 = time.perf_counter()
    db_order, db_answers, db_hits = _database_answers(ext, thread, chunks)
    rag_qs = [q for q in ext.questions if q["qid"] not in db_answers]
    if db_answers:
        log(f"database: {len(db_answers)} question(s) answered from stored table cells: "
            + ", ".join(db_answers) + "; RAG for the rest")
    tick("database_answers", t0)

    # --- retrieval per question ---------------------------------------------
    t0 = time.perf_counter()
    if hasattr(retriever, "embed_texts"):
        batch_q: list[str] = []
        for q in rag_qs:
            if q["quote"] not in batch_q:
                batch_q.append(q["quote"])
            if retrieval_mode == "question+asks":
                batch_q += [x for x in dict.fromkeys(x for _, xs in ask_queries(q) for x in xs) if x not in batch_q]
        if batch_q:
            retriever.embed_texts(batch_q)
    ranked, retrieval = {}, {}
    for qid, h in db_hits.items():
        ranked[qid] = [h["chunk_id"]]
        retrieval[qid] = {"mode": "database", "evidence": [h["chunk_id"]], "asks": {}, "tables_added": [], "footnotes_added": [],
                          "named_figures_added": [], "top_weak": False, "weak_reason": None, "rounds": 0,
                          "rerank": None, "timings_ms": {}, "round_log": [], "hits": [],
                          "database_cell": _database_cell(h)}
    names = F.row_names(chunks)
    for q in rag_qs:
        r = _retrieve(retriever, q["quote"])
        ids = [h["chunk_id"] for h in r["hits"] if h["kind"] != "email_message"][:evidence_k]
        ask_recs, tables = {}, whole_tables(r["hits"])
        asks = ask_queries(q) if retrieval_mode == "question+asks" else []
        if asks:
            lists, per_ask = [ids], MANY_EXTRA if len(asks) >= MANY_ASKS else ASK_EXTRA
            for k, queries in asks:
                for i, query in enumerate(queries):
                    rk = _retrieve(retriever, query)
                    lk = [h["chunk_id"] for h in rk["hits"] if h["kind"] != "email_message"][:evidence_k]
                    lists.append(lk)
                    tables += whole_tables(rk["hits"])
                    rec = {"query": query, "top_weak": rk["top_weak"],
                           "weak_reason": rk["weak_reason"] if "weak_reason" in rk else None, "hits": lk}
                    if i == 0:
                        ask_recs[k["ask_id"]] = rec
                    else:
                        ask_recs[k["ask_id"]]["own_words"] = rec
            ids = merge_ranked(lists, evidence_k, per_ask)
            tables += other_tables(list(dict.fromkeys(ids + tables)), chunks)
        tables = [c for c in dict.fromkeys(tables) if c not in ids] if retrieval_mode == "question+asks" else []
        ids = ids + tables
        notes = footnotes_for(ids, chunks) if retrieval_mode == "question+asks" else []
        figs = named_figures(q["quote"], chunks, ids + notes) if retrieval_mode == "question+asks" else []
        pages = named_pages(q["quote"], chunks, figs + ids + notes) if retrieval_mode == "question+asks" else []
        ids = pages + figs + ids + notes          # a page or figure the question names comes first
        # rows by their own name: the question's words, then the other names the first call gave for the item
        rows = [*F.named_rows([q["quote"]], names), *F.named_rows(q["names"] if "names" in q else [], names)] \
            if retrieval_mode == "question+asks" else []
        rows = [c for c in dict.fromkeys(rows) if c not in ids]
        ids = ids + rows
        beside = text_beside(ids, evidence_k, chunks) if asks else []
        ids = ids + beside                        # last: the first to go when the prompt is too long
        ranked[q["qid"]] = ids
        retrieval[q["qid"]] = {"mode": retrieval_mode, "evidence": ids, "asks": ask_recs, "tables_added": tables, "footnotes_added": notes, "named_figures_added": figs, "named_pages_added": pages,
                               "named_rows_added": rows, "text_beside_added": beside, "top_weak": r["top_weak"], "weak_reason": r["weak_reason"] if "weak_reason" in r else None,
                               "rounds": len(r["rounds"]),
                               "rerank": r["rerank"], "timings_ms": r["timings_ms"],
                               "round_log": [{k: v for k, v in rd.items() if k != "query"} for rd in r["rounds"]],
                               "hits": [{"rank": h["rank"], "chunk_id": h["chunk_id"], "kind": h["kind"],
                                         "page_physical": h["page_physical"], "scores": h["scores"]}
                                        for h in r["hits"]]}
    tick("retrieval", t0)
    if after_retrieval is not None:
        after_retrieval()

    # --- optional chart reading ---------------------------------------------
    chart_events = []
    if chart_reader is not None:
        t0 = time.perf_counter()
        chart_cache: dict[str, dict | None] = {}
        for q in rag_qs:
            ids = list(ranked[q["qid"]])
            if retrieval_mode == "question":
                cand_cids = [c for c in ids[:1] if c in chunks and chunks[c]["kind"] == "chart"]
                same_page_cids = []
            else:
                cand_cids = [c for c in ids if c in chunks and chunks[c]["kind"] == "chart"]
                top_pages = {
                    (chunks[c]["part_id"] if "part_id" in chunks[c] else None, chunks[c]["page_physical"])
                    for c in ids[:3] if c in chunks and chunks[c]["page_physical"] is not None
                }
                same_page_cids = [
                    cid for cid, c in chunks.items()
                    if c["kind"] == "chart" and cid not in ids
                    and (c["part_id"] if "part_id" in c else None, c["page_physical"]) in top_pages
                ]
            for cid in cand_cids + same_page_cids:
                if cid not in chart_cache:
                    p_ctx, qs_for_c = _chart_context(cid, chunks, ext.questions, ranked)
                    chart_cache[cid] = _read_chart(chart_reader, chunks[cid], p_ctx, qs_for_c)
                reading = chart_cache[cid]
                if reading is not None:
                    chunks[reading["chunk_id"]] = reading
                    cur_ids = ranked[q["qid"]]
                    if cid in cur_ids:
                        i = cur_ids.index(cid)
                        if reading["chunk_id"] not in cur_ids:
                            ranked[q["qid"]] = cur_ids[:i] + [reading["chunk_id"], cid] + cur_ids[i + 1:]
                    else:
                        if reading["chunk_id"] not in cur_ids:
                            ranked[q["qid"]] = cur_ids + [reading["chunk_id"], cid]
                        retrieval[q["qid"]].setdefault("same_page_charts_added", []).append(cid)
                    retrieval[q["qid"]].setdefault("chart_readings", [])
                    if reading["chunk_id"] not in retrieval[q["qid"]]["chart_readings"]:
                        retrieval[q["qid"]]["chart_readings"].append(reading["chunk_id"])
            retrieval[q["qid"]]["evidence"] = list(ranked[q["qid"]])
        chart_events = list(chart_reader.events)
        tick("chart_reading", t0)
        mode_desc = "evidence + top pages" if retrieval_mode != "question" else "top 1"
        log(f"charts: {len(chart_events)} chart event(s) ({mode_desc}): "
            + "; ".join(e["event"] for e in chart_events) if chart_events else
            f"charts: none ({mode_desc})")

    # --- call 2: small-batch / per-question answering -----------------------
    t0 = time.perf_counter()
    global_order: list[str] = list(db_order)       # database answers keep the labels they were verified with
    for q in rag_qs:
        for cid in ranked[q["qid"]]:
            if cid not in global_order:
                global_order.append(cid)
    # --- the database cell for each question; RAG below still answers it, and the
    # cell is delivered only if both give the same number (its label comes last, so
    # the RAG prompts are the same with and without this step)
    picked: dict[str, tuple[dict, dict]] = {}
    if database_step == "pick" and rag_qs:
        picked, why = _picked_answers(client, rag_qs, ranked, chunks, thread, ext.instructions, global_order, calls, log)
        for qid, reason in why.items():
            retrieval[qid]["not_from_database"] = reason
        tick("database_pick", t0)
        t0 = time.perf_counter()
    global_labels = {f"C{i + 1}": cid for i, cid in enumerate(global_order)}
    global_lab = {cid: k for k, cid in global_labels.items()}

    pack = A.Pack(thread=thread, questions=ext.questions, instructions=ext.instructions,
                  ranked=ranked, chunks=chunks, fixed_lab=global_lab)
    pack.kept = {q["qid"]: list(ranked[q["qid"]]) for q in ext.questions}

    prompts_used: list[str] = []
    schema_statuses: list[str] = []
    raw_by_qid: dict[str, dict] = {}
    verified_by_qid: dict[str, dict] = {}
    final_res: L.LLMResult | None = None
    any_fallback = False
    all_fallback_reasons: list[str] = []

    def _run_batch(qs: list[dict]) -> None:
        nonlocal final_res, any_fallback
        sub_pack = A.Pack(thread=thread, questions=qs, instructions=_instructions_for(ext.instructions, qs),
                          ranked={q["qid"]: list(ranked[q["qid"]]) for q in qs}, chunks=chunks, fixed_lab=global_lab)
        try:
            res = client.call("answer", A.SYSTEM_ANSWER, A.ANSWER_SCHEMA, _answer_prompt_fn(sub_pack, None))
        except L.AllModelsFailed:
            if len(qs) > 1:
                for q1 in qs:
                    _run_batch([q1])
                return
            raise
        calls.append(_call_info(res, "answer"))
        prompt = _restore(sub_pack, res.prompt_meta)
        batch_res = res
        obj, problems = _parse_answer(res.text)
        status, was_cut = "valid", False
        if problems:
            log(f"answer ({','.join(q['qid'] for q in qs)}): schema problems ({len(problems)}); one repair call")
            note = ("Your previous output did not match the schema; output a corrected JSON object. "
                    "Problems:\n- " + "\n- ".join(problems[:30]))
            if res.cut_off:
                note += "\nIt was cut off at the output limit: write shorter."
            res2 = client.call("answer_repair", A.SYSTEM_ANSWER, A.ANSWER_SCHEMA,
                               _answer_prompt_fn(sub_pack, note))
            calls.append(_call_info(res2, "answer_repair"))
            obj2, problems2 = _parse_answer(res2.text)
            if not problems2:
                obj, problems = obj2, []
                prompt = _restore(sub_pack, res2.prompt_meta)
                batch_res = res2
                status = "valid after one repair"
            else:
                if len(qs) > 1:
                    for q1 in qs:
                        _run_batch([q1])
                    return
                problems, was_cut = problems2, res2.cut_off
                status = "invalid after one repair"
        final_res = batch_res
        if batch_res.fallback:
            any_fallback = True
            for rsn in batch_res.fallback_reasons:
                if rsn not in all_fallback_reasons:
                    all_fallback_reasons.append(rsn)
        schema_statuses.append(status)
        prompts_used.append(prompt)
        for q in qs:
            pack.kept[q["qid"]] = list(sub_pack.kept[q["qid"]])
        pack.reduced |= sub_pack.reduced

        if problems:
            ver = V.all_abstain(sub_pack, CUT_OFF if was_cut else "model output did not match the schema after one repair: abstain",
                                reduced=sub_pack.reduced, fallback=False)
        else:
            for a_raw in obj["answers"]:
                raw_by_qid[a_raw["qid"]] = a_raw
            ver = V.verify_answers(obj, sub_pack, prompt, reduced=sub_pack.reduced, fallback=False)
        if batch_res.fallback:
            for a in ver:
                a["flags"].append(f"fallback model {batch_res.model} (primary failed or was refused)")
        for a in ver:
            verified_by_qid[a["qid"]] = a

    verified_by_qid.update(db_answers)
    for batch in (_batch_questions(rag_qs, ranked, chunks, thread, client) if rag_qs else []):
        _run_batch(batch)
    tick("call2_answer", t0)

    if any(s == "invalid after one repair" for s in schema_statuses):
        schema_status = "invalid after one repair"
    elif any(s == "valid after one repair" for s in schema_statuses):
        schema_status = "valid after one repair"
    else:
        schema_status = "valid"

    # --- verification-guided 1-shot repair & readback ------------------------
    t0 = time.perf_counter()
    failing_items = [(q, _actionable_verify_problems(verified_by_qid[q["qid"]]))
                     for q in ext.questions if q["qid"] in raw_by_qid]
    failing_items = [(q, ps) for q, ps in failing_items if ps]
    first = client.chain()[0]
    size = int(first.opt("questions_per_call", len(failing_items) or 1))
    for group in [failing_items[i:i + size] for i in range(0, len(failing_items), size)]:
        failing_qs = [q for q, _ in group]
        lines = ["Your previous answers had verification problems; output corrected JSON answers for ONLY "
                 "these questions (keep every quote verbatim and every table cell row_label/column_header/period accurate):"]
        for q, ps in group:
            lines.append(f"\nQuestion {q['qid']} previous answer: {json.dumps(raw_by_qid[q['qid']], ensure_ascii=False)}")
            lines.append(f"Question {q['qid']} verification problems:")
            for p in ps[:15]:
                lines.append(f"- {p}")
        repair_note = "\n".join(lines)
        repair_pack = A.Pack(
            thread=thread, questions=failing_qs,
            instructions=_instructions_for(ext.instructions, failing_qs),
            ranked={q["qid"]: list(pack.kept[q["qid"]]) for q in failing_qs},
            chunks=chunks, fixed_lab=global_lab,
        )
        log(f"verify_repair: {len(failing_qs)} question(s) failed verification; one targeted repair call")
        try:
            res_v = client.call("answer_repair_verify", A.SYSTEM_ANSWER, A.ANSWER_SCHEMA,
                                _answer_prompt_fn(repair_pack, repair_note, purpose="answer_repair_verify"))
            calls.append(_call_info(res_v, "answer_repair_verify"))
            rep_obj, rep_probs = _parse_answer(res_v.text)
            if not rep_probs:
                rep_prompt = _restore(repair_pack, res_v.prompt_meta)
                # dropped for the first answer, so the correction never saw it either
                repair_pack.reduced |= pack.reduced & {q["qid"] for q in failing_qs}
                prompts_used.append(rep_prompt)
                rep_ver = V.verify_answers(rep_obj, repair_pack, rep_prompt,
                                           reduced=repair_pack.reduced, fallback=False)
                if res_v.fallback:
                    for a in rep_ver:
                        a["flags"].append(f"fallback model {res_v.model} (primary failed or was refused)")
                for ra in rep_ver:
                    qid = ra["qid"]
                    old = verified_by_qid[qid]
                    if any(f.startswith(V.FLAG_LEAK) for f in ra["flags"]):
                        continue
                    if _takes_repair(old, ra):
                        verified_by_qid[qid] = ra
                        pack.kept[qid] = list(repair_pack.kept[qid])
                        pack.reduced |= repair_pack.reduced & {qid}
        except L.AllModelsFailed as exc:
            log(f"verify_repair: skipped ({client.scrub(str(exc))[:200]})")

    # --- no answer: look once more with more rows found by the other names, which
    # change from run to run, and without the text beside tables, which can make a small model give up. Only an answer that passes every check replaces "no answer".
    again = {}
    for q in rag_qs if retrieval_mode == "question+asks" else []:
        a = verified_by_qid[q["qid"]]
        if a["status"] != "abstain" or any(f.startswith(V.FLAG_LEAK) for f in a["flags"]):
            continue
        more = [c for c in F.named_rows(q["names"] if "names" in q else [], names, F.SECOND_LOOK_ROWS) if c not in ranked[q["qid"]]]
        if more or retrieval[q["qid"]]["text_beside_added"]:
            again[q["qid"]] = more
    if again:
        t1 = time.perf_counter()
        first = {qid: (verified_by_qid[qid], pack.kept[qid], ranked[qid]) for qid in again}
        for qid, more in again.items():
            beside = retrieval[qid]["text_beside_added"]
            ranked[qid] = [c for c in ranked[qid] if c not in beside] + more
            for cid in more:
                global_lab.setdefault(cid, f"C{len(global_lab) + 1}")
        try:
            for batch in _batch_questions([q for q in rag_qs if q["qid"] in again], ranked, chunks, thread, client):
                _run_batch(batch)
        except L.AllModelsFailed as exc:
            log(f"second look: stopped ({client.scrub(str(exc))[:200]})")
        for qid, old in first.items():
            a = verified_by_qid[qid]
            used = a is not old[0] and a["status"] == "answered" and not _actionable_verify_problems(a)
            if used:
                retrieval[qid]["evidence"] = list(ranked[qid])
            else:
                verified_by_qid[qid], pack.kept[qid], ranked[qid] = old
            retrieval[qid]["second_look"] = {"rows": again[qid], "used": used}
        log(f"second look: {sum(retrieval[qid]['second_look']['used'] for qid in again)} of {len(again)} "
            "question(s) without an answer got one")
        tick("second_look", t1)

    quotes = {q["qid"]: q["quote"] for q in ext.questions}
    for qid, (a, h) in picked.items():
        rag = verified_by_qid[qid]
        if not F.same_number(rag, h):
            cited = [chunks[cid] for cid, lab in global_lab.items() if lab in rag["citations"]]
            if not (F.same_main_number(quotes[qid], rag, h) and _same_document(rag, h, cited)):
                retrieval[qid]["not_from_database"] = "the stored cell and the RAG answer do not give the same number, " \
                                                      "or the question asks for more than this cell"
                continue
            a["more_detail"] = {"answer": rag["answer"], "pages": sorted({c["page_physical"] for c in cited})}
        db_answers[qid] = verified_by_qid[qid] = a
        pack.kept[qid] = ranked[qid] = [h["chunk_id"]]
        retrieval[qid].update(mode="database", evidence=[h["chunk_id"]], database_cell=_database_cell(h))
    if picked:
        log(f"database: {sum(1 for q in picked if q in db_answers)} of {len(picked)} named cell(s) agree with RAG "
            "and are delivered from the database")

    used_cids: list[str] = []
    for q in ext.questions:
        for cid in pack.kept[q["qid"]]:
            if cid not in used_cids:
                used_cids.append(cid)
    answers = [verified_by_qid[q["qid"]] for q in ext.questions]
    # questions share a prompt: an answer may cite evidence of another question, which a database answer cut to its cell
    cited = {c for a in answers for c in a["citations"]}
    used_cids += [cid for cid, lab in global_lab.items() if lab in cited and cid not in used_cids]
    pack.labels = {global_lab[cid]: cid for cid in used_cids}
    for a in answers:
        a["delivery"] = F.DELIVERY_DATABASE if a["qid"] in db_answers else F.DELIVERY_RAG
    read_derived = None
    if chart_reader is not None:
        def read_derived(ids):
            return chart_reader.read_back(ids, chunks)
    rb = V.readback(conn, user_id, ticket_id, retriever.build_id, pack, answers, read_derived=read_derived)
    QI.flag_answers(answers, quality_issues or [], chunks)
    for a in answers if unlisted else []:
        a["flags"].append(FLAG_UNLISTED + "; ".join(f'"{s[:160]}"' for s in unlisted))
    tick("verify_readback", t0)
    times["answering_total"] = round(time.perf_counter() - t_all, 3)
    combined_prompt_sha = L.sha256_text(prompts_used[0]) if len(prompts_used) == 1 else L.sha256_text("\n---\n".join(prompts_used))
    return {"thread": thread, "extraction": {"questions": ext.questions, "instructions": ext.instructions,
                                             "dropped": ext.dropped, "problems": ext.problems,
                                             "earlier_questions": ext.earlier, "unlisted_requests": unlisted},
            "retrieval": retrieval, "pack": pack, "prompt_sha256": combined_prompt_sha,
            "answers": answers, "schema_status": schema_status, "readback": rb, "calls": calls,
            "answer_model": ({"provider": final_res.provider, "model": final_res.model,
                              "fallback": any_fallback, "fallback_reasons": all_fallback_reasons,
                              "replayed": final_res.replayed} if final_res is not None else
                             # every question was answered from the database: no answering call
                             {"provider": F.DELIVERY_DATABASE, "model": "stored table cells", "fallback": False,
                              "fallback_reasons": [], "replayed": False}),
            "chart_reading": {"enabled": chart_reader is not None, "events": chart_events},
            "document_issues": list(quality_issues or []),
            "times": times}


def _database_answers(ext, thread: list[dict], chunks: dict) -> tuple[list[str], dict, dict]:
    """Questions answered from one stored table cell (facts.lookup), each
    checked by verify.verify_answers against that cell; only a clean
    "answered" result is kept. Labels C1, C2, ... go to these cells first so
    the answers keep them in the final pack."""
    order: list[str] = []
    answers, hits = {}, {}
    for q in ext.questions:
        h = F.lookup(q, chunks)
        if h is None:
            continue
        cid = h["chunk_id"]
        lab = f"C{(order.index(cid) if cid in order else len(order)) + 1}"
        pk = A.Pack(thread=thread, questions=[q], instructions=_instructions_for(ext.instructions, [q]),
                    ranked={q["qid"]: [cid]}, chunks=chunks, fixed_lab={cid: lab})
        pk.kept = {q["qid"]: [cid]}
        prompt = pk.build_prompt()
        a = V.verify_answers({"answers": [F.answer_obj(q, h, lab)]}, pk, prompt, reduced=set(), fallback=False)[0]
        if a["status"] != "answered" or _actionable_verify_problems(a):
            continue                  # the cell did not pass the checks: RAG answers this question
        if cid not in order:
            order.append(cid)
        answers[q["qid"]], hits[q["qid"]] = a, h
    return order, answers, hits


def _same_document(rag: dict, hit: dict, cited: list[dict]) -> bool:
    """Does the RAG answer cite only the cell's own document? Another source may carry flags the reader must see."""
    return len(cited) == len(set(rag["citations"])) and bool(cited) and all(
        c["part_id"] == hit["row"]["part_id"] and c["page_physical"] is not None for c in cited)


def _database_cell(h: dict) -> dict:
    m = h["row"]["meta"]
    return {"table_key": m["table_key"], "row_label": m["row_label"], "column": h["cell"]["column"],
            "value": h["cell"]["raw"], "page_physical": h["row"]["page_physical"]}


PICK_BATCH = 5           # questions per pick call


def _picked_answers(client, questions: list[dict], ranked: dict, chunks: dict, thread: list[dict],
                    instructions: list[dict], order: list[str], calls: list[dict], log) -> tuple[dict, dict]:
    """({qid: (answer, hit)}, {qid: why it goes to RAG}). The model names one cell of the retrieved tables;
    facts.hit_from_pick checks it and its year, and verify checks the answer beside all of the question's
    evidence, so a contradicting source sends it to RAG. Accepted cells are appended to order (labels C1, ...)."""
    answers, why, todo = {}, {}, []
    for q in questions:
        if len([k for k in A.asks_of(q) if A.ask_kind(k) == "deliverable"]) != 1:
            why[q["qid"]] = "more than one thing is asked"
        elif not F.candidate_tables(ranked[q["qid"]], chunks):
            why[q["qid"]] = "no table in the evidence"
        else:
            todo.append(q)
    for i in range(0, len(todo), PICK_BATCH):
        batch = todo[i:i + PICK_BATCH]
        tables, tables_of = [], {}
        for q in batch:
            tables_of[q["qid"]] = []
            for t in F.candidate_tables(ranked[q["qid"]], chunks):
                if t["key"] not in [x["key"] for x in tables]:
                    tables.append(t)
                tables_of[q["qid"]].append(f"T{[x['key'] for x in tables].index(t['key']) + 1}")

        def make(budget, count, spec, qs=batch, ts=tables, of=tables_of):
            p = F.pick_prompt(qs, of, ts)
            n = count(p)
            if n > budget:
                return None, {"reason": f"table prompt {n} tokens > budget {budget}", "tokens_counted": n}
            return p, {"tokens_counted": n, "chunk_ids": [r["chunk_id"] for t in ts for r in t["rows"]]}
        try:
            res = client.call("pick_cell", A.SYSTEM_PICK, F.PICK_SCHEMA, make)
            calls.append(_call_info(res, "pick_cell"))
            obj = A.parse_json(res.text)
            errs = A.schema_errors(obj, F.PICK_SCHEMA)
        except (L.AllModelsFailed, json.JSONDecodeError, ValueError) as exc:
            obj, errs = None, [client.scrub(str(exc))[:200]]
        if errs:
            log(f"database: no usable cell choice, RAG answers ({errs[0]})")
            why.update({q["qid"]: "the model's cell choice could not be used" for q in batch})
            continue
        by_qid = {p["qid"]: p for p in obj["picks"]}
        for q in batch:
            qid = q["qid"]
            h, reason = F.hit_from_pick(q, by_qid[qid], tables) if qid in by_qid else (None, "no cell named")
            if h is not None and by_qid[qid]["table"].strip() not in tables_of[qid]:
                h, reason = None, "the named table was not offered for this question"
            if h is None:
                why[qid] = reason
                continue
            cid = h["chunk_id"]
            n = (order.index(cid) if cid in order else len(order)) + 1
            others = [c for c in ranked[qid] if c != cid]
            lab = dict({c: f"C{len(order) + 2 + j}" for j, c in enumerate(x for x in others if x not in order)},
                       **{c: f"C{j + 1}" for j, c in enumerate(order)}, **({} if cid in order else {cid: f"C{n}"}))
            pk = A.Pack(thread=thread, questions=[q], instructions=_instructions_for(instructions, [q]),
                        ranked={qid: [cid] + others}, chunks=chunks, fixed_lab=lab)
            pk.kept = {qid: [cid] + others}
            a = V.verify_answers({"answers": [F.answer_obj(q, h, f"C{n}")]}, pk, pk.build_prompt(),
                                 reduced=set(), fallback=False)[0]
            bad = _actionable_verify_problems(a)
            if a["status"] != "answered" or bad:
                why[qid] = "the checks did not pass: " + (bad[0] if bad else "; ".join(a["flags"][:1]))[:200]
                continue
            if cid not in order:
                order.append(cid)
            answers[qid] = (a, h)
    return answers, why


def _parse_extract(text: str, thread, unlisted: bool = False):
    try:
        obj = A.parse_json(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return A.Extraction(A.typed_questions([], thread), [], []), f"output is not JSON ({exc})"
    # the other row names and the full wording of an ask only help the search: missing or malformed ones are no reason to ask again
    errs = [e for e in A.schema_errors(obj, A.EXTRACT_SCHEMA) if ".names" not in e and ".search" not in e]
    ext = A.validate_extraction(obj, thread)
    if errs:
        ext.problems = errs[:20] + ext.problems
    if unlisted:
        ext.problems += [f"questions: the latest message asks this and no question holds it: {s[:200]!r}"
                         for s in A.unlisted_requests(ext.questions, thread)]
    return ext, None


def _parse_answer(text: str):
    try:
        obj = A.parse_json(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return None, [f"output is not JSON ({exc})"]
    errs = A.schema_errors(obj, A.ANSWER_SCHEMA)
    return (obj, errs) if errs else (obj, [])


def _call_info(res: L.LLMResult, purpose: str) -> dict:
    return {"purpose": purpose, "call_id": res.call_id, "provider": res.provider, "model": res.model,
            "replayed": res.replayed, "fallback": res.fallback, "fallback_reasons": res.fallback_reasons,
            "tokens_counted": res.tokens_counted, "tokens_in": res.tokens_in, "tokens_out": res.tokens_out,
            "tokens_thinking": res.tokens_thinking, "prompt_bytes": res.prompt_bytes}
