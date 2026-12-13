"""Answering run for one ticket: extraction call, retrieval, evidence pack,
one consolidated answering call, Python verification, readback.

Used by scripts/answer_ticket.py and by the tests (with the fake provider
and the hash embedder). Writes nothing but tg.llm_calls rows (through
ticketgate.llm); the submission pack is written by ticketgate.pack.
"""

from __future__ import annotations

import json
import re
import time

from ticketgate import answer as A
from ticketgate import llm as L
from ticketgate import verify as V

FALLBACK_RULE = ("\n8. You are a fallback model working with reduced evidence: when the evidence does not "
                 "clearly support an answer, abstain rather than guess.")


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


def _answer_prompt_fn(pack: A.Pack, repair_note: str | None):
    def make(budget, count, spec):
        p = pack.fit(budget, count)
        if p is None:
            return None, {"reason": f"even one evidence item per question exceeds the budget {budget}",
                          "tokens_counted": pack.tokens_counted}
        if spec.provider == "ollama":
            p = p.replace(A.RULES_ANSWER, A.RULES_ANSWER + FALLBACK_RULE, 1)
        if repair_note:
            p = p.replace("TASK: answer\n", "TASK: answer_repair\n" + repair_note + "\n", 1)
        return p, {"tokens_counted": count(p), "chunk_ids": pack.chunk_ids_in_prompt(),
                   "labels": dict(pack.labels), "kept": {k: list(v) for k, v in pack.kept.items()},
                   "reduced": sorted(pack.reduced), "prompt": p}
    return make


def _restore(pack: A.Pack, meta: dict) -> str:
    pack.labels = dict(meta["labels"])
    pack.kept = {k: list(v) for k, v in meta["kept"].items()}
    pack.reduced = set(meta["reduced"])
    return meta["prompt"]


ASK_EXTRA = 3        # best hits of each ask added after the whole question's evidence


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


def run(*, conn, user_id: str, ticket_id: str, retriever, client: L.LLMClient,
        evidence_k: int = 8, log=print, after_retrieval=None, chart_reader=None,
        earlier_questions: str = "skip", retrieval_mode: str = "question+asks") -> dict:
    """after_retrieval(): called once retrieval is done and before call 2,
    e.g. to release GPU workers so a local model has the memory.
    chart_reader: a ticketgate.charts.ChartReader to read the chart that is a
    question's top evidence (off when None).
    earlier_questions: "skip" (answer.select_questions) or "answer" (every
    question of the thread, as before task 7; for replaying older runs).
    retrieval_mode: "question+asks" (default) also searches with each
    deliverable ask of a question that has two or more, adds each ask's best
    hits (merge_ranked) and the footnotes of retrieved tables
    (footnotes_for); "question" searches with the whole question only
    (as before task 7, for replaying older runs)."""
    if earlier_questions not in ("skip", "answer"):
        raise ValueError("earlier_questions must be 'skip' or 'answer'")
    if retrieval_mode not in ("question", "question+asks"):
        raise ValueError("retrieval_mode must be 'question' or 'question+asks'")
    t_all = time.perf_counter()
    times: dict[str, float] = {}
    calls: list[dict] = []

    def tick(name, t0):
        times[name] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    chunks = dict(retriever.chunks())      # a copy: chart readings are added to it, never to the build
    emails = [c for c in chunks.values() if c["kind"] == "email_message"]
    if not emails:
        raise AnsweringError("the build has no email message chunks")
    thread = A.thread_from_chunks(emails)
    tick("load", t0)

    # --- call 1: questions and instructions --------------------------------
    t0 = time.perf_counter()
    res = client.call("extract", A.SYSTEM_EXTRACT, A.EXTRACT_SCHEMA, _extract_prompt_fn(thread, None))
    calls.append(_call_info(res, "extract"))
    ext, parse_problem = _parse_extract(res.text, thread)
    if parse_problem or ext.problems:
        note = ("Your previous output had these problems; output a corrected JSON object:\n- "
                + "\n- ".join(([parse_problem] if parse_problem else []) + ext.problems[:30]))
        log(f"extraction: {len(ext.problems) + bool(parse_problem)} problems; one repair call")
        res2 = client.call("extract_repair", A.SYSTEM_EXTRACT, A.EXTRACT_SCHEMA,
                           _extract_prompt_fn(thread, note))
        calls.append(_call_info(res2, "extract_repair"))
        ext2, parse_problem2 = _parse_extract(res2.text, thread)
        if parse_problem2 is None and len(ext2.questions) >= len(ext.questions):
            ext, parse_problem = ext2, None
    if earlier_questions == "skip":
        ext.questions, ext.earlier = A.select_questions(ext.questions, thread)
    if ext.earlier:
        log(f"extraction: {len(ext.earlier)} question(s) from earlier messages not answered separately: "
            + ", ".join(q["qid"] for q in ext.earlier))
    if not ext.questions:
        raise AnsweringError("no valid question could be extracted from the thread: "
                             + "; ".join(([parse_problem] if parse_problem else []) + ext.problems[:10]))
    tick("call1_extract", t0)
    log(f"extraction: {len(ext.questions)} questions, {len(ext.instructions)} instructions, "
        f"{len(ext.dropped)} items dropped")

    # --- retrieval per question ---------------------------------------------
    t0 = time.perf_counter()
    ranked, retrieval = {}, {}
    for q in ext.questions:
        r = retriever.retrieve(q["quote"])
        ids = [h["chunk_id"] for h in r["hits"] if h["kind"] != "email_message"][:evidence_k]
        ask_recs = {}
        asks = [k for k in q["asks"] if k["kind"] == "deliverable" and k["quote"].strip()
                and k["quote"].strip() != q["quote"].strip()] if "asks" in q else []
        if retrieval_mode == "question+asks" and len(asks) >= 2:
            lists = [ids]
            for k in asks:
                rk = retriever.retrieve(k["quote"])
                lk = [h["chunk_id"] for h in rk["hits"] if h["kind"] != "email_message"][:evidence_k]
                lists.append(lk)
                ask_recs[k["ask_id"]] = {"query": k["quote"], "top_weak": rk["top_weak"], "hits": lk}
            ids = merge_ranked(lists, evidence_k)
        notes = footnotes_for(ids, chunks) if retrieval_mode == "question+asks" else []
        figs = named_figures(q["quote"], chunks, ids + notes) if retrieval_mode == "question+asks" else []
        ids = figs + ids + notes          # a figure the question names comes first
        ranked[q["qid"]] = ids
        retrieval[q["qid"]] = {"mode": retrieval_mode, "evidence": ids, "asks": ask_recs, "footnotes_added": notes, "named_figures_added": figs,
                               "top_weak": r["top_weak"], "rounds": len(r["rounds"]),
                               "rerank": r["rerank"], "timings_ms": r["timings_ms"],
                               "round_log": [{k: v for k, v in rd.items() if k != "query"} for rd in r["rounds"]],
                               "hits": [{"rank": h["rank"], "chunk_id": h["chunk_id"], "kind": h["kind"],
                                         "page_physical": h["page_physical"], "scores": h["scores"]}
                                        for h in r["hits"]]}
    tick("retrieval", t0)
    if after_retrieval is not None:
        after_retrieval()

    # --- optional chart reading (a chart high in the evidence) ----------------
    chart_events = []
    if chart_reader is not None:
        t0 = time.perf_counter()
        top_n = CHART_TOP_N if retrieval_mode == "question+asks" else 1   # 1: as before, for replays
        for q in ext.questions:
            ids = ranked[q["qid"]]
            for cid in [c for c in ids[:top_n] if chunks[c]["kind"] == "chart"]:
                reading = chart_reader.read(chunks[cid])
                if reading is not None:
                    chunks[reading["chunk_id"]] = reading
                    i = ranked[q["qid"]].index(cid)
                    ranked[q["qid"]] = ranked[q["qid"]][:i + 1] + [reading["chunk_id"]] + ranked[q["qid"]][i + 1:]
                    retrieval[q["qid"]].setdefault("chart_readings", []).append(reading["chunk_id"])
        chart_events = list(chart_reader.events)
        tick("chart_reading", t0)
        log(f"charts: {len(chart_events)} chart event(s) in the top {top_n} of a question's evidence: "
            + "; ".join(e["event"] for e in chart_events) if chart_events else
            f"charts: none in the top {top_n} of any question's evidence")

    # --- call 2: one consolidated answering call -----------------------------
    t0 = time.perf_counter()
    pack = A.Pack(thread=thread, questions=ext.questions, instructions=ext.instructions,
                  ranked=ranked, chunks=chunks)
    res = client.call("answer", A.SYSTEM_ANSWER, A.ANSWER_SCHEMA, _answer_prompt_fn(pack, None))
    calls.append(_call_info(res, "answer"))
    prompt = _restore(pack, res.prompt_meta)
    final_res = res
    obj, problems = _parse_answer(res.text)
    schema_status = "valid"
    if problems:
        log(f"answer: schema problems ({len(problems)}); one repair call")
        note = ("Your previous output did not match the schema; output a corrected JSON object. "
                "Problems:\n- " + "\n- ".join(problems[:30]))
        res2 = client.call("answer_repair", A.SYSTEM_ANSWER, A.ANSWER_SCHEMA, _answer_prompt_fn(pack, note))
        calls.append(_call_info(res2, "answer_repair"))
        obj, problems = _parse_answer(res2.text)
        if not problems:
            prompt = _restore(pack, res2.prompt_meta)
            final_res = res2
            schema_status = "valid after one repair"
        else:
            schema_status = "invalid after one repair"
    tick("call2_answer", t0)

    # --- verification and readback ------------------------------------------
    t0 = time.perf_counter()
    fallback_ollama = final_res.fallback and final_res.provider == "ollama"
    if problems:
        answers = V.all_abstain(pack, "model output did not match the schema after one repair: abstain",
                                reduced=pack.reduced, fallback=fallback_ollama)
    else:
        answers = V.verify_answers(obj, pack, prompt, reduced=pack.reduced, fallback=fallback_ollama)
    if final_res.fallback and not fallback_ollama:
        for a in answers:
            a["flags"].append(f"fallback model {final_res.model} (primary failed or was refused)")
    read_derived = None
    if chart_reader is not None:
        def read_derived(ids):
            return chart_reader.read_back(ids, chunks)
    rb = V.readback(conn, user_id, ticket_id, retriever.build_id, pack, answers, read_derived=read_derived)
    tick("verify_readback", t0)
    times["answering_total"] = round(time.perf_counter() - t_all, 3)
    return {"thread": thread, "extraction": {"questions": ext.questions, "instructions": ext.instructions,
                                             "dropped": ext.dropped, "problems": ext.problems,
                                             "earlier_questions": ext.earlier},
            "retrieval": retrieval, "pack": pack, "prompt_sha256": L.sha256_text(prompt),
            "answers": answers, "schema_status": schema_status, "readback": rb, "calls": calls,
            "answer_model": {"provider": final_res.provider, "model": final_res.model,
                             "fallback": final_res.fallback, "fallback_reasons": final_res.fallback_reasons,
                             "replayed": final_res.replayed},
            "chart_reading": {"enabled": chart_reader is not None, "events": chart_events},
            "times": times}


def _parse_extract(text: str, thread):
    try:
        obj = A.parse_json(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return A.Extraction([], [], []), f"output is not JSON ({exc})"
    errs = A.schema_errors(obj, A.EXTRACT_SCHEMA)
    ext = A.validate_extraction(obj, thread)
    if errs:
        ext.problems = errs[:20] + ext.problems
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
