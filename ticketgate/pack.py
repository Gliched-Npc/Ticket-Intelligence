"""Submission pack for one ticket run: out/<ticket>/<run-id>/answers.json,
answers.md, review.md and page images of every cited page. A run never
overwrites an earlier one: each run gets a new directory, and
out/<ticket>/LATEST (plus latest.json) points at the newest.

Page images are rendered from the PDF bytes read through the release gate
(ticketgate.store.fetch_released_part), so the reviewer sees exactly the
bytes the pipeline read. PNG is written with zlib (no imaging library).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import struct
import time
import zlib

from ticketgate import answer as A
from ticketgate import quality as QI
from ticketgate import store

STATIC_LIMITATIONS = [
    "Charts and images are not read as charts by default: their values reach the model only as OCR words "
    "found inside the region, in no guaranteed order. With chart reading switched on, a model's reading of "
    "the chart image is added as a separate, approximate chunk; values from it are approximate.",
    "Tables whose two machine readings disagree or both fail their checks (quality 'unresolved' or "
    "'failed') are shown with both readings; numbers from them are marked low-confidence.",
    "Retrieval returns the top-ranked chunks per question; evidence outside them is not seen by the model.",
    "Python checks that every number in an answer appears in a cited chunk and recomputes declared "
    "arithmetic. For a value from a table it checks the named row label, column and period against the "
    "stored cell; it cannot tell whether the model chose the right row for the question asked.",
    "Each claim's quote is checked to be verbatim in its cited item (after whitespace and common OCR "
    "confusables are normalised) and the claim's numbers to be in that quote; Python does not check that "
    "the words of a claim mean what its quote says. The split of a question into asks is the model's; "
    "Python checks each ask is quoted from the question, not that no ask was left out.",
    "The model's own reasoning is not verified beyond the checks listed in each answer's flags.",
]


def _png(path: str, width: int, height: int, rgb: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _rotation_deg(val) -> int:
    if val in (90, "ROTATE_90", "90"):
        return 90
    if val in (180, "ROTATE_180", "180"):
        return 180
    if val in (270, "ROTATE_270", "270"):
        return 270
    return 0


def render_pages(conn, user_id: str, ticket_id: str, part_id: str, pages: list[int], out_dir: str,
                 dpi: int = 110, rotations: dict[int, int | str] | None = None) -> dict[int, str]:
    """Page images of a released PDF, rendered in an isolated worker with a
    deadline (`ticketgate.isolated`). Raises isolated.IsolatedFailure."""
    from ticketgate import isolated
    data = store.fetch_released_part(conn, user_id, ticket_id, part_id)
    if rotations:
        return isolated.call(render_pdf_pages, (data, pages, out_dir, part_id[:8], dpi, rotations), "page images")
    return isolated.render_pages(data, pages, out_dir, part_id[:8], dpi)


def render_pdf_pages(data: bytes, pages: list[int], out_dir: str, prefix: str, dpi: int,
                     rotations: dict[int, int | str] | None = None) -> dict[int, str]:
    """Runs inside the isolated worker."""
    import numpy as np
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    out = {}
    rots = rotations or {}
    try:
        for p in sorted(set(pages)):
            if not (1 <= p <= len(doc)):
                continue
            bm = doc[p - 1].render(scale=dpi / 72, rev_byteorder=True)
            w, h = bm.width, bm.height
            rot = _rotation_deg(rots[p] if p in rots else 0)
            name = os.path.join(out_dir, f"{prefix}_p{p:03d}.png")
            try:
                from PIL import Image
                im = bm.to_pil().convert("RGB")
                if rot == 90:
                    im = im.transpose(Image.Transpose.ROTATE_90)
                elif rot == 180:
                    im = im.transpose(Image.Transpose.ROTATE_180)
                elif rot == 270:
                    im = im.transpose(Image.Transpose.ROTATE_270)
                im.save(name)
            except ImportError:
                buf = bytes(bm.buffer)
                n = len(buf) // (w * h) if w and h else 3
                stride = bm.stride
                arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, stride)[:, :w * n].reshape(h, w, n)[:, :, :3]
                if rot == 90:
                    arr = np.rot90(arr, 1)
                elif rot == 180:
                    arr = np.rot90(arr, 2)
                elif rot == 270:
                    arr = np.rot90(arr, 3)
                rh, rw = arr.shape[:2]
                _png(name, rw, rh, np.ascontiguousarray(arr).tobytes())
            out[p] = name
    finally:
        doc.close()
    return out


def new_run_dir(ticket_root: str, now: dt.datetime | None = None) -> tuple[str, str]:
    """A new, empty run directory under out/<ticket>/; never an existing one."""
    now = now or dt.datetime.now(dt.timezone.utc)
    os.makedirs(ticket_root, exist_ok=True)
    for _ in range(5):
        run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
        path = os.path.join(ticket_root, run_id)
        try:
            os.makedirs(path)          # fails if it exists: an earlier pack is never overwritten
            return run_id, path
        except FileExistsError:
            continue
    raise RuntimeError("could not create a new run directory")


def frozen_image_key(part_id: str, page: int) -> str:
    """Frozen-run page images are keyed by part AND page: two PDFs in one
    ticket both have a page 2."""
    return f"{part_id}:{page}"


def frozen_image_for(frozen_pages: dict, part_id: str | None, page: int | None) -> str | None:
    if part_id is None or page is None:
        return None
    k = frozen_image_key(part_id, page)
    return frozen_pages[k] if k in frozen_pages else None


def set_latest(ticket_root: str, run_id: str, info: dict) -> None:
    """Point out/<ticket>/LATEST and latest.json at run_id (atomic replace)."""
    for name, body in (("LATEST", run_id + "\n"),
                       ("latest.json", json.dumps(dict(info, run_id=run_id), indent=1) + "\n")):
        tmp = os.path.join(ticket_root, f".{name}.{secrets.token_hex(4)}.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        os.replace(tmp, os.path.join(ticket_root, name))


def cited_message(c: dict, part: dict | None, msgs: dict) -> dict | None:
    """The message a citation comes from, for its sender and date. The chunk's
    own message_ref wins: a quoted earlier message has no MIME part of its
    own, so its chunk is anchored to the body part of the message that quotes
    it, and that part's message is the quoting one (limitation #12: the 1 Dec
    message was shown with the 3 Dec date). An attachment chunk carries its
    part's message_ref, so the result is the same for attachments."""
    if c["message_ref"] in msgs:
        return msgs[c["message_ref"]]
    if part is not None and part["message_ref"] in msgs:
        return msgs[part["message_ref"]]
    return None


def _collect_rotations(meta: dict, pack: A.Pack) -> dict[str, dict[int, int | str]]:
    """Collect per-part physical-page OCR rotations from meta or chunks."""
    rots: dict[str, dict[int, int | str]] = {}
    if "page_rotations" in meta and isinstance(meta["page_rotations"], dict):
        for pid, pmap in meta["page_rotations"].items():
            if isinstance(pmap, dict):
                rots[pid] = dict(pmap)
    if "extraction_routes" in meta and isinstance(meta["extraction_routes"], dict):
        for pid, rinfo in meta["extraction_routes"].items():
            if not isinstance(rinfo, dict) or "run" not in rinfo or not rinfo["run"]:
                continue
            run_dir = rinfo["run"]
            if not os.path.isdir(run_dir):
                continue
            pages_dir = os.path.join(run_dir, "pages")
            if not os.path.isdir(pages_dir):
                continue
            for entry in os.listdir(pages_dir):
                if not entry.startswith("p") or not entry[1:].isdigit():
                    continue
                pg = int(entry[1:])
                rp = os.path.join(pages_dir, entry, "result.json")
                if not os.path.isfile(rp):
                    continue
                try:
                    with open(rp, encoding="utf-8") as fh:
                        res = json.load(fh)
                    if "ocr" in res and isinstance(res["ocr"], dict) and "orientation" in res["ocr"]:
                        ori = res["ocr"]["orientation"]
                        if isinstance(ori, dict) and "applied_transpose" in ori and _rotation_deg(ori["applied_transpose"]):
                            rots.setdefault(pid, {})[pg] = ori["applied_transpose"]
                except (OSError, ValueError):
                    continue
    for ch in pack.chunks.values():
        pid, pg = ch["part_id"] if "part_id" in ch else None, ch["page_physical"] if "page_physical" in ch else None
        if pid and pg is not None and "meta" in ch and isinstance(ch["meta"], dict) and "orientation" in ch["meta"]:
            ori = ch["meta"]["orientation"]
            val = ori["applied_transpose"] if isinstance(ori, dict) and "applied_transpose" in ori else ori
            if _rotation_deg(val):
                rots.setdefault(pid, {})[int(pg)] = val
    return rots


def write(out_dir: str, result: dict, meta: dict, *, conn, user_id: str, ticket_id: str) -> dict:
    """result: ticketgate.answering.run(); meta: everything else for the pack
    (ticket, email, parts, messages, disclosure, build report, run record,
    frozen-run hashes, commands, timings)."""
    t_pack = time.perf_counter()
    os.makedirs(out_dir, exist_ok=True)
    img_dir = os.path.join(out_dir, "pages")
    os.makedirs(img_dir, exist_ok=True)
    pack: A.Pack = result["pack"]
    parts = {p["part_id"]: p for p in meta["parts"]}
    msgs = {m["message_ref"]: m for m in meta["messages"]}
    rots_by_part = _collect_rotations(meta, pack)
    # cited pages per part, rendered once
    want: dict[str, list[int]] = {}
    for a in result["answers"]:
        for c in a["citation_details"]:
            if c["page_physical"] is not None and c["part_id"] in parts:
                want.setdefault(c["part_id"], []).append(c["page_physical"])
    from ticketgate import isolated
    images: dict[tuple[str, int], str] = {}
    image_failures: dict[str, str] = {}
    for pid, pages in want.items():
        try:
            part_rots = rots_by_part[pid] if pid in rots_by_part else None
            rendered = render_pages(conn, user_id, ticket_id, pid, pages, img_dir, rotations=part_rots)
        except isolated.IsolatedFailure as e:
            image_failures[pid] = str(e)        # citations keep their page numbers, without an image
            continue
        for p, path in rendered.items():
            images[(pid, p)] = os.path.relpath(path, out_dir).replace(os.sep, "/")
    frozen_pages = meta["frozen_page_images"] if "frozen_page_images" in meta else {}
    answers_out = []
    for a in result["answers"]:
        cites = []
        for c in a["citation_details"]:
            p = parts[c["part_id"]] if c["part_id"] in parts else None
            m = cited_message(c, p, msgs)
            key = (c["part_id"], c["page_physical"])
            cites.append(dict(c, attachment=p["filename"] if p and c["kind"] != "email_message" else None,
                              message_id=m["header_message_id"] if m else None,
                              sender=m["header_from"] if m else None,
                              date_as_written=m["header_date"] if m else None,
                              thread_position=(m["thread_position"] + 1) if m else None,
                              page_image=images[key] if key in images else None,
                              frozen_page_image=frozen_image_for(frozen_pages, c["part_id"], c["page_physical"])))
        answers_out.append({"qid": a["qid"], "question": a["question"]["quote"],
                            "question_message": a["question"]["message"], "status": a["status"],
                            "delivery": a["delivery"] if "delivery" in a else "rag",
                            "model_status": a["model_status"],
                            "answer": a["answer"], "answer_model_text": a["answer_model_text"],
                            "more_detail": a["more_detail"] if "more_detail" in a else None,
                            "calculated_by_python": a["calculated"],
                            "citations": cites, "calculations": a["calculations"],
                            "units": a["units"], "instructions_applied": a["instructions_applied"],
                            "low_confidence_sources": a["low_confidence_sources"],
                            "approximate_sources": a["approximate_sources"],
                            "quality_notes_from_model": a["quality_notes"],
                            "missing_evidence": a["missing_evidence"],
                            "numbers_unsupported": a["numbers_unsupported"],
                            "numbers_rounded": a["numbers_rounded"],
                            "numbers_not_checked": a["numbers_not_checked"],
                            "asks": [_ask_out(k) for k in a["asks"]],
                            "unsupported_asks": a["unsupported_asks"],
                            "asks_source": a["question"]["asks_source"] if "asks_source" in a["question"] else None,
                            "conflicts": a["conflicts"],
                            "flags": a["flags"],
                            "identifier_readings": a["identifier_readings"] if "identifier_readings" in a else [],
                            "model_answer_withheld": a["model_answer_withheld"] if "model_answer_withheld" in a else None})
    # regions not read that matter to the answers: charts in the evidence sent or on cited pages
    # (excluding charts that already have a chart_reading)
    read_chart_ids = {
        ch["meta"]["source_chunk_id"] for ch in pack.chunks.values()
        if ch["kind"] == "chart_reading" and "source_chunk_id" in ch["meta"]
    }
    cited_pages = {(c["part_id"], c["page_physical"]) for a in answers_out for c in a["citations"]}
    not_read = []
    for cid, ch in pack.chunks.items():
        if ch["kind"] != "chart" or cid in read_chart_ids:
            continue
        if cid in pack.labels.values() or (ch["part_id"], ch["page_physical"]) in cited_pages:
            not_read.append({"chunk_id": cid, "page_physical": ch["page_physical"],
                             "page_printed": ch["page_printed"],
                             "caption": ch["meta"]["chart"]["caption"] if "chart" in ch["meta"]
                             and "caption" in ch["meta"]["chart"] else None,
                             "sent_to_model": cid in pack.labels.values()})
    not_read.sort(key=lambda x: (x["page_physical"] or 0, x["chunk_id"]))
    limitations = list(STATIC_LIMITATIONS)
    if pack.reduced:
        limitations.append(f"Evidence was reduced to fit the model's token budget for: {sorted(pack.reduced)}.")
    for pid, why in sorted(image_failures.items()):
        limitations.append(f"Page images for part {pid} were not rendered ({why}); its citations keep "
                           "their page numbers.")
    if result["answer_model"]["fallback"]:
        limitations.append(f"The answer came from a fallback model ({result['answer_model']['model']}): "
                           + "; ".join(result["answer_model"]["fallback_reasons"]))
    for q, r in result["retrieval"].items():
        recs = [(q, r)]
        if "asks" in r and isinstance(r["asks"], dict):
            recs += [(f"{q}.{aid}", ar) for aid, ar in r["asks"].items() if isinstance(ar, dict)]
        for name, rec in recs:
            if "top_weak" in rec and rec["top_weak"]:
                why = rec["weak_reason"] if "weak_reason" in rec and rec["weak_reason"] else \
                    "low similarity, no exact match"
                limitations.append(f"Retrieval was weak for {name}: {why}.")
    earlier = result["extraction"]["earlier_questions"] if "earlier_questions" in result["extraction"] else []
    for q in earlier:
        limitations.append(f"Not answered separately: {q['qid']} from {q['message']} (\"{q['quote'][:160]}\"), "
                           f"{q['not_answered_because']}.")
    for s in result["extraction"]["unlisted_requests"] if "unlisted_requests" in result["extraction"] else []:
        limitations.append(f"Asked in the latest message but not answered: \"{s[:160]}\".")
    if result["extraction"]["dropped"]:
        limitations.append(f"{len(result['extraction']['dropped'])} extracted items failed validation and were "
                           "dropped (see extraction.dropped).")
    stage_seconds = dict(meta["stage_seconds"]) if "stage_seconds" in meta and isinstance(meta["stage_seconds"], dict) else {}
    if "pack" not in stage_seconds:
        stage_seconds["pack"] = round(time.perf_counter() - t_pack, 3)
    doc = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "ticket_id": ticket_id, "email": meta["email"], "build_id": meta["build_id"],
        "answers": answers_out,
        "status_counts": {s: sum(1 for a in answers_out if a["status"] == s)
                          for s in ("answered", "partly", "abstain")},
        "delivery_counts": {d: sum(1 for a in answers_out if a["delivery"] == d) for d in ("database", "rag")},
        "thread": [{k: m[k] for k in ("id", "from", "date_as_written", "position", "source",
                                       "message_id_header", "chunk_id")} for m in result["thread"]],
        "extraction": result["extraction"], "schema_status": result["schema_status"],
        "answer_model": result["answer_model"], "calls": result["calls"],
        "disclosure": meta["disclosure"], "readback": result["readback"],
        "retrieval": result["retrieval"], "evidence_sent": {k: v for k, v in pack.labels.items()},
        "evidence_reduced_for": sorted(pack.reduced), "prompt_sha256": result["prompt_sha256"],
        "conservation": meta["conservation"], "stage_seconds": stage_seconds,
        "models": meta["models"], "run_record": meta["run_record"], "frozen_runs": meta["frozen_runs"],
        "limitations": limitations, "not_read_regions": not_read, "reproduce": meta["reproduce"]}
    if "run_id" in meta:
        doc["run_id"] = meta["run_id"]
    if "chart_reading" in meta:
        doc["chart_reading"] = meta["chart_reading"]
    elif "chart_reading" in result:
        doc["chart_reading"] = result["chart_reading"]
    if "extraction_routes" in meta:
        doc["extraction_routes"] = meta["extraction_routes"]
    if "document_quality" in meta:
        doc["document_quality"] = meta["document_quality"]
    if "document_issues" in result:
        doc["document_issues"] = result["document_issues"]
    with open(os.path.join(out_dir, "answers.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, default=str)
    with open(os.path.join(out_dir, "answers.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_markdown(doc))
    with open(os.path.join(out_dir, "review.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_review(doc, pack))
    return doc


def _ask_out(k: dict) -> dict:
    return {"ask_id": k["ask_id"], "ask": k["ask"], "quote": k["quote"], "status": k["status"],
            "kind": k["kind"] if "kind" in k else "deliverable", "notes": k["notes"] if "notes" in k else [],
            "model_status": k["model_status"], "problems": k["problems"],
            "claims": [dict(r["claim"], verified=r["verified"], problems=r["problems"],
                            notes=r["notes"] if "notes" in r else [],
                            cell=r["cell"] if "cell" in r else None,
                            page=r["page"] if "page" in r else None) for r in k["claims"]]}


def _cite_line(c: dict) -> str:
    if c["kind"] == "email_message":
        return (f"{c['citation']}: email message {c['thread_position']} (Message-ID {c['message_id'] or 'none'}), "
                f"from {c['sender']}, dated {c['date_as_written']}; chunk {c['chunk_id']}")
    loc = f"page {c['page_physical']} (printed {c['page_printed'] or 'none'})"
    if c["table"]:
        loc += f", table {c['table']}"
        if c["row"]:
            loc += f", row '{A.clean(c['row'])[:60]}'"
    return (f"{c['citation']}: {c['attachment'] or 'attachment'}, attached to message {c['message_id'] or '?'} "
            f"from {c['sender']} dated {c['date_as_written']}; {loc}; {c['kind']}, quality "
            f"{c['quality_class'] or 'n/a'}; chunk {c['chunk_id']}; readback {c['readback']}")


def _markdown(doc: dict) -> str:
    L = [f"# Answers for ticket {doc['ticket_id']}", "",
         f"Email sha256 `{doc['email']['sha256']}`, build `{doc['build_id']}`, generated {doc['generated_at']}.",
         f"Answering model: {doc['answer_model']['provider']} `{doc['answer_model']['model']}`"
         + (" (fallback)" if doc["answer_model"]["fallback"] else "")
         + (" (replayed from the record)" if doc["answer_model"]["replayed"] else "") + ".",
         f"Status: {doc['status_counts']}. Exact table value: {doc['delivery_counts']['database']}, stored text (RAG): {doc['delivery_counts']['rag']}. Output schema: {doc['schema_status']}. Readback ok: {doc['readback']['ok']}.",
         ""]
    for a in doc["answers"]:
        st = a["status"] + (f", model said {a['model_status']}" if a["model_status"] and
                            a["model_status"] != a["status"] else "")
        L += [f"## {a['qid']} ({st})", "", f"> {a['question']}", "", f"Delivered from: {_delivery(a)}.", ""]
        if a["answer"]:
            L += [("Model's text" if a["calculated_by_python"] else "Answer")
                  + (" (contains approximate values read from a chart)" if a["approximate_sources"] else "")
                  + f": {a['answer']}", ""]
        else:
            L += ["_No answer (abstain)._", ""]
        if a["more_detail"]:
            L += [f"More detail (from RAG, {_pages(a['more_detail'])}): {a['more_detail']['answer']}", ""]
        if a["calculated_by_python"]:
            L.append("Calculated by Python (shown beside the model's text; Python's figures are the ones to use):")
            L += [f"- **{t}**" for t in a["calculated_by_python"]]
            L.append("")
        if a["asks"]:
            L.append("Asks (status after Python's checks):")
            for k in a["asks"]:
                ms = f", model said {k['model_status']}" if k["model_status"] and k["model_status"] != k["status"] else ""
                L.append(f"- {k['ask_id']} {k['ask']}: **{k['status']}**{ms}")
                for cl in k["claims"]:
                    src = cl["citation"] + (f", {cl['sender']}, {cl['date_as_written']}" if cl["sender"] else "") \
                        + (f", row '{cl['row_label']}' / {cl['column_header']} ({cl['period']})" if cl["row_label"] else "")
                    L.append(f"  - {'verified' if cl['verified'] else 'NOT VERIFIED'}: {cl['text']} [{src}] "
                             f"quote: \"{cl['quote']}\"")
            L.append("")
        if a["conflicts"]:
            L.append("Source conflicts:")
            L += [f"- {c['measure']}: {c['value_a']} ({c['citation_a']}, \"{c['quote_a']}\") vs {c['value_b']} "
                  f"({c['citation_b']}, \"{c['quote_b']}\"){'' if c['verified'] else ' (NOT VERIFIED)'}"
                  for c in a["conflicts"]]
            L.append("")
        if a["missing_evidence"]:
            L.append("Missing evidence:")
            L += [f"- {m}" for m in a["missing_evidence"]]
            L.append("")
        if a["calculations"]:
            L.append("Calculation detail:")
            for c in a["calculations"]:
                ops = ", ".join(f"{o['role']}={o['value']} {o['unit'] or ''} [{o['chunk']}]".replace("  ", " ")
                                for o in c["operands"])
                L.append(f"- {c['operation']}({ops}) = {c['python_result']} (model: {c['model_result']})")
            L.append("")
        if a["numbers_rounded"]:
            L.append("Rounded from the source: " + "; ".join(f"{r['number']} (from {r['source']})"
                                                             for r in a["numbers_rounded"]))
            L.append("")
        if a["units"]:
            L.append("Units: " + "; ".join(f"{u['citation']} {u['unit']}" for u in a["units"]))
            L.append("")
        if a["citations"]:
            L.append("Sources:")
            L += [f"- {_cite_line(c)}" for c in a["citations"]]
            L.append("")
        if a["instructions_applied"]:
            L.append("Instructions applied:")
            L += [f"- {i['message']}: \"{i['quote']}\" ({i['scope']})" for i in a["instructions_applied"]]
            L.append("")
        if "identifier_readings" in a and a["identifier_readings"]:
            L.append("Identifier read two ways (neither chosen):")
            L += [f"- page {r['page_physical']}: reading A {r['reading_a_value']!r}, reading B "
                  f"{', '.join(repr(x) for x in r['reading_b_values'])}" for r in a["identifier_readings"]]
            L.append("")
        if a["flags"]:
            L.append("Verification flags:")
            L += [f"- {f}" for f in a["flags"]]
            L.append("")
    ins = doc["extraction"]["instructions"]
    L += ["## Instructions and conditions found in the thread (call 1, quotes verified)", ""]
    L += [f"- {i['message']} {i['kind']} (applies to {', '.join(i['applies_to'])}): \"{i['quote']}\""
          + (" — amends " + "; ".join(f"{x['message']} \"{x['quote']}\" ({x['relation']})" for x in i["amends"])
             if i["amends"] else "") for i in ins] or ["- none"]
    L.append("")
    d = doc["disclosure"]
    L += ["## Models, calls and data sent", "",
          f"- Profile `{d['profile']}`, chain {d['chain']}",
          f"- Calls sent {d['calls_sent']}, replayed {d['calls_replayed']}, refused {d['calls_refused']}, "
          f"failed attempts {d['calls_failed_attempts']}; count-token requests {d['count_token_requests']}",
          f"- Tokens in {d['tokens_in']}, out {d['tokens_out']}, thinking {d['tokens_thinking']}",
          f"- Bytes sent {d['bytes_sent']}; chunks sent {d['n_chunk_ids_sent']}",
          f"- Cost {d['cost']} ({d['cost_note']})"]
    if d["free_tier_note"]:
        L.append(f"- Note: {d['free_tier_note']}")
    rej = d["models_considered_and_rejected"] if "models_considered_and_rejected" in d else []
    L += [f"- Considered and rejected: {r['provider']} `{r['model_id']}` ({r['licence']}): {r['decision']}"
          for r in rej]
    L += ["", "## Not-read regions relevant to these answers", ""]
    L += [f"- page {r['page_physical']} (printed {r['page_printed']}): {r['caption'] or 'no caption'}"
          f"{' (sent to the model as OCR words)' if r['sent_to_model'] else ''}" for r in doc["not_read_regions"]] \
        or ["- none"]
    L += ["", "## Limitations", ""] + [f"- {x}" for x in doc["limitations"]]
    L += ["", "## Stage timings (s)", ""] + [f"- {k}: {v}" for k, v in doc["stage_seconds"].items()]
    L += ["", "## Reproduce", ""] + ["```", *doc["reproduce"], "```", ""]
    return "\n".join(L) + "\n"


def _pages(detail: dict) -> str:
    return ("pages " if len(detail["pages"]) > 1 else "page ") + ", ".join(str(p) for p in detail["pages"])


def _delivery(a: dict) -> str:
    if a["delivery"] == "database":
        return "Database: exact table value (copied from the stored table cell, then checked against it)"
    return "Database: stored text (RAG) (the closest stored passages, answered by the model, then checked)"


def _review(doc: dict, pack: A.Pack) -> str:
    L = [f"# Review sheet: ticket {doc['ticket_id']}", "",
         "Check each answer by eye against the cited page images and cells. Paths are relative to this "
         "folder; `frozen image` is the upright page image of the frozen extraction run.", ""]
    for a in doc["answers"]:
        L += [f"## {a['qid']} ({a['status']})", "", f"Question: {a['question']}", "",
              f"Delivered from: {_delivery(a)}", "",
              ("Answer" if a["delivery"] == "database" else "Model's text") + f": {a['answer'] or '(abstain)'}", ""]
        if a["more_detail"]:
            L += [f"More detail (from RAG, {_pages(a['more_detail'])}): {a['more_detail']['answer']}", ""]
        L += [f"Calculated by Python: {t}" for t in a["calculated_by_python"]]
        if a["approximate_sources"]:
            L.append(f"APPROXIMATE (chart read by a model): {', '.join(a['approximate_sources'])}; "
                     "check the value against the chart on the page image")
        for c in a["citations"]:
            L.append(f"- {_cite_line(c)}")
            if c["page_image"]:
                L.append(f"  - page image: [{c['page_image']}]({c['page_image']})")
            if c["frozen_page_image"]:
                L.append(f"  - frozen image: {c['frozen_page_image']}")
            if "chart_image" in c and c["chart_image"]:
                L.append(f"  - chart crop read by the model (APPROXIMATE): page {c['chart_image']['page_physical']}, "
                         f"sha256 {c['chart_image']['image_sha256'][:16]}…")
        for s in a["low_confidence_sources"]:
            L.append(f"- LOW CONFIDENCE {s['citation']} ({s['quality_class']}), table {s['table']}"
                     + (f", row '{A.clean(s['row'])[:60]}'" if "row" in s and s["row"] else ""))
            for cell in s["cited_cells"] if "cited_cells" in s else []:
                L.append(f"  - cell {cell['column']}: primary {cell['primary']} / {cell['alternate_name']} "
                         f"{cell['alternate']} ({'agree' if cell['agree'] else 'DISAGREE'})")
        for c in a["calculations"]:
            L.append(f"- check: {c['description']} = {c['python_result']} (Python)")
        for k in a["asks"]:
            for cl in k["claims"]:
                L.append(f"- claim ({k['ask_id']}, {'verified' if cl['verified'] else 'NOT VERIFIED'}) "
                         f"{cl['citation']}: \"{cl['quote']}\"")
                if cl["cell"]:
                    L.append(f"  - stored cell: row '{A.clean(cl['cell']['row_label'] or '')[:60]}'"
                             + (f", column {cl['cell']['column']}, value {cl['cell']['stored']!r}"
                                if "column" in cl["cell"] else ""))
        if a["flags"]:
            L.append("- flags: " + " | ".join(a["flags"]))
        L += ["", "Reviewer verdict: [ ] correct  [ ] wrong  [ ] partly   Notes:", ""]
    if "document_issues" in doc:
        L += ["## Document issues (checks over the whole document, before answering)", "",
              "Each issue points at stored values; nothing was corrected. Check both spots on the page "
              "images.", ""] + QI.review_lines(doc["document_issues"]) + [""]
    return "\n".join(L) + "\n"
