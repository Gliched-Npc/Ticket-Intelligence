#!/usr/bin/env python3
"""Build the retrieval index for one ticket: released parts -> document model
-> chunks -> embeddings -> Postgres/pgvector, with conservation checks.

Part bytes come only from the release gate (ticketgate.store.fetch_released_part).
A PDF goes to FrozenRunAdapter when a --frozen-run (repeatable) has a pinned
PDF hash equal to the part's hash; otherwise to NativeTextAdapter. If a
--frozen-run is given and no released part matches it, the build fails.

Every check fails loudly (non-zero exit, nothing sealed):
  M2 model conservation, M3 chunk conservation, email/part/hash chain,
  M5 vector checks + determinism rerun, M6 read-back by id, identity sets,
  index validity and HNSW recall against exact search.

Output: a run folder (document model JSON, chunks JSONL, vectors .npy,
report JSON) and, in the database, documents / chunks / embeddings / seal
and a run record.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
import uuid

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import numpy as np  # noqa: E402

from ticketgate import adapters as A  # noqa: E402
from ticketgate import chunking as C  # noqa: E402
from ticketgate import conservation as K  # noqa: E402
from ticketgate import db  # noqa: E402
from ticketgate import docmodel as D  # noqa: E402
from ticketgate import embedding as E  # noqa: E402
from ticketgate import docling_tables as DT  # noqa: E402
from ticketgate import isolated as Iso  # noqa: E402
from ticketgate import lanes as Lanes  # noqa: E402
from ticketgate import quoted as Q  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import runrecord  # noqa: E402
from ticketgate import store  # noqa: E402


def text_parts_to_read(parts: list[C.EmailPart]) -> list[C.EmailPart]:
    """Body text parts; in multipart/alternative prefer text/plain over text/html
    (the same rule the gate's quoted-message finder uses)."""
    by_id = {p.part_id: p for p in parts}
    out = []
    for p in parts:
        if p.kind != "leaf" or p.role != "body" or p.duplicate_of is not None:
            continue
        if p.detected_family not in ("text", "html"):
            continue
        parent = by_id[p.parent_part_id] if p.parent_part_id in by_id else None
        if p.declared_type == "text/html" and parent is not None \
                and parent.declared_type == "multipart/alternative":
            sib = [q for q in parts if q.parent_part_id == parent.part_id]
            if any(q.declared_type == "text/plain" for q in sib):
                continue
        out.append(p)
    return out


def alternative_of(p: C.EmailPart, parts: list[C.EmailPart]) -> C.EmailPart | None:
    if p.declared_type != "text/html" or p.parent_part_id is None:
        return None
    sib = [q for q in parts if q.parent_part_id == p.parent_part_id and q.declared_type == "text/plain"]
    return sib[0] if sib else None


def text_document(data: bytes) -> tuple[D.Document, str]:
    """The text-layer document of a PDF and the table reader used. Docling reads the tables; if it fails, the
    spacing rules do, and the reader says why. Pages with joined rows are read a second time.
    A PDF with no page of text has no tables to read here."""
    scan = Iso.pages_needing_ocr(data, A.NativeTextAdapter().min_chars)
    if len(scan["pages_needing_ocr"]) == scan["n_pages"]:
        return Iso.native_document(data), "none: no page has text"
    try:
        tables = DT.read_tables(data, scan["n_pages"])
    except DT.DoclingError as e:
        print(f"tables: Docling not used ({e}); the older spacing rules read them", file=sys.stderr)
        return Iso.native_document(data), f"spacing rules: {e}"
    doc = Iso.native_document(data, tables)
    joined = [p.physical for p in doc.pages if any(b.table is not None and DT.has_merged_rows(b.table.readings[b.table.primary])
                                                   for b in p.blocks)]
    if not joined:
        return doc, tables[0]
    try:
        _, again = DT.read_tables(data, scan["n_pages"], again_pages=joined)
        return Iso.native_document(data, (tables[0], DT.with_again(tables[1], again))), tables[0]
    except (DT.DoclingError, Iso.IsolatedFailure) as e:      # the first reading is complete: keep it
        print(f"tables: pages {joined} have joined rows and were not read again ({e})", file=sys.stderr)
        return doc, tables[0]


def write_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True, default=str)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", required=True, help="user id with access to the ticket")
    ap.add_argument("--database", default=None)
    ap.add_argument("--frozen-run", action="append", default=[],
                    help="frozen extraction run directory (repeatable, one per scanned PDF)")
    ap.add_argument("--embedder", choices=["worker", "hash"], default="worker",
                    help="'hash' is a test stand-in with no semantics")
    ap.add_argument("--token-limit", type=int, default=C.DEFAULT_PROSE_TOKEN_LIMIT)
    ap.add_argument("--determinism-sample", type=int, default=0,
                    help="re-embed this many chunks to check determinism (0 = all)")
    ap.add_argument("--recall-queries", type=int, default=50)
    ap.add_argument("--out-dir", default=os.path.join(PROJECT_ROOT, "work", "index_runs"))
    args = ap.parse_args()

    s = db.settings()
    database = args.database or s["database"]
    started = dt.datetime.now(dt.timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(args.out_dir, f"{args.ticket[:8]}-{stamp}")
    os.makedirs(run_dir, exist_ok=True)
    times: dict[str, float] = {}
    report: dict = {"ticket_id": args.ticket, "user": args.user, "database": database,
                    "started_at": started.isoformat(), "run_dir": os.path.relpath(run_dir, PROJECT_ROOT),
                    "external_ai_use": "none"}

    def tick(name, t0):
        times[name] = round(time.perf_counter() - t0, 3)

    conn = db.connect(s, database=database, role="app")
    embedder = None
    try:
        t0 = time.perf_counter()
        tk = R.load_ticket(conn, args.user, args.ticket)
        if tk["ticket_lane"] != "GREEN":
            raise SystemExit(f"ticket lane is {tk['ticket_lane']}: nothing is released")
        parts, messages = tk["parts"], tk["messages"]
        frozens = [A.FrozenRunAdapter(d) for d in args.frozen_run]
        report["frozen_verify"] = {}
        report["table_reader"] = {}
        for fr, d in zip(frozens, args.frozen_run):
            report["frozen_verify"][d] = fr.verify()
        bound_runs: set[str] = set()
        released_sha: dict[str, str] = {}
        reasons: dict[str, str] = {}
        unread: dict[str, str] = {}             # released, but extraction failed (isolated worker)
        documents: list[tuple[str, str, D.Document]] = []
        body_texts: dict[str, str] = {}
        read_parts = {p.part_id for p in text_parts_to_read(parts)}
        for p in parts:
            if p.kind != "leaf":
                reasons[p.part_id] = "container"
                continue
            lane = tk["part_lanes"][p.part_id]
            if tk["part_release"][p.part_id] is None:
                reasons[p.part_id] = f"not released: lane {lane}"
                continue
            if p.duplicate_of is not None:
                reasons[p.part_id] = f"duplicate_of:{p.duplicate_of}"
                continue
            if p.detected_family == "pdf":
                data = store.fetch_released_part(conn, args.user, args.ticket, p.part_id)
                released_sha[p.part_id] = hashlib.sha256(data).hexdigest()
                match = [(fr, d) for fr, d in zip(frozens, args.frozen_run)
                         if fr.frozen["pdf_sha256"] == released_sha[p.part_id]]
                if match:
                    doc = match[0][0].build(data)
                    bound_runs.add(match[0][1])
                    try:                              # text pages of an OCR-routed PDF get the text-layer reader
                        native, report["table_reader"][p.part_id] = text_document(data)
                        A.text_pages_from_layer(doc, native)
                    except Iso.IsolatedFailure as e:
                        report.setdefault("text_layer_pages", {})[p.part_id] = f"not used: {e}"
                else:
                    try:
                        doc, report["table_reader"][p.part_id] = text_document(data)
                    except Iso.IsolatedFailure as e:
                        unread[p.part_id] = f"not read: {e}"
                        del data
                        continue
                del data
                D.show_hidden_hyphens(doc)
                A.number_pages(doc)
                documents.append((p.part_id, R.document_id(args.ticket, p.part_id, doc.model_sha256()), doc))
            elif p.part_id in read_parts:
                data = store.fetch_released_part(conn, args.user, args.ticket, p.part_id)
                released_sha[p.part_id] = hashlib.sha256(data).hexdigest()
                text = Q.decode_text(data, p.charset)
                if p.declared_type == "text/html" or p.detected_family == "html":
                    text = Q.html_to_text(text)
                body_texts[p.part_id] = text
            else:
                alt = alternative_of(p, parts)
                if alt is not None and alt.part_id in read_parts:
                    reasons[p.part_id] = f"alternative_of:{alt.part_id}"
                # anything else gets an attachment record chunk below
        unbound = [d for d in args.frozen_run if d not in bound_runs]
        if unbound:
            raise SystemExit(f"--frozen-run given but no released PDF part has its pinned hash: {unbound}")
        tick("load_and_gate", t0)

        # M2: model conservation
        t0 = time.perf_counter()
        report["m2_model"] = {}
        for part_id, doc_id, doc in documents:
            rep = K.check_model(doc)
            q = {}
            for _, b in doc.blocks():
                if b.table is not None:
                    q[b.table.quality_class] = q[b.table.quality_class] + 1 if b.table.quality_class in q else 1
            kinds = {}
            for _, b in doc.blocks():
                kinds[b.kind] = kinds[b.kind] + 1 if b.kind in kinds else 1
            rep.update({"document_id": doc_id, "part_id": part_id, "adapter": doc.adapter,
                        "binding": doc.binding, "model_sha256": doc.model_sha256(),
                        "block_kinds": kinds, "table_quality": q,
                        "running_flagged": sum(1 for _, b in doc.blocks() if D.FLAG_RUNNING in b.flags)})
            report["m2_model"][part_id] = rep
            write_json(os.path.join(run_dir, f"document_{part_id[:8]}.json"), doc.to_dict())
        tick("m2_model", t0)

        # embedder (also counts tokens for chunking)
        t0 = time.perf_counter()
        embedder = E.WorkerEmbedder() if args.embedder == "worker" else E.HashEmbedder()
        report["embedder"] = embedder.info()
        report["embedder"].update({"model_id": embedder.model_id, "revision": embedder.revision,
                                   "licence": E.MODEL_LICENCE if args.embedder == "worker" else "test"})
        tick("embedder_start", t0)

        # M3: chunks
        t0 = time.perf_counter()
        chunks: list[C.Chunk] = []
        m3 = {"documents": {}}
        for part_id, doc_id, doc in documents:
            p = next(x for x in parts if x.part_id == part_id)
            dch, drep = C.document_chunks(args.ticket, part_id, p.sha256, doc, embedder,
                                          token_limit=args.token_limit)
            chunks.extend(dch)
            crep = K.check_chunks(doc, dch, drep["skipped_blocks"])
            crep.update({"paragraphs_split": drep["paragraphs_split"], "token_limit": args.token_limit,
                         "n_chunks": len(dch)})
            m3["documents"][part_id] = crep
        ech, erep = C.email_chunks(args.ticket, messages, parts, body_texts, tk["mentions"])
        for c, n in zip(ech, embedder.count_tokens([c.text_norm for c in ech])):
            c.token_count = int(n)
        chunks.extend(ech)
        reasons.update(erep["reasons"])
        chunked = {c.part_id for c in chunks}
        extra = []
        for p in parts:
            if p.kind == "leaf" and p.part_id not in chunked and p.part_id not in reasons:
                why = ("not released" if tk["part_release"][p.part_id] is None
                       else unread[p.part_id] if p.part_id in unread
                       else f"no extractor for {p.detected_family or p.declared_type}")
                extra.append(C.attachment_record_chunk(args.ticket, p, why))
        for c, n in zip(extra, embedder.count_tokens([c.text_norm for c in extra])):
            c.token_count = int(n)
        chunks.extend(extra)
        # AMBER ("not sure") parts are read; every chunk from one carries its
        # flags (the database refuses such a chunk without them, migration 011).
        flagged = {pid: Lanes.amber_flags(tk["part_codes"][pid])
                   for pid, mode in tk["part_release"].items() if mode == Lanes.RELEASE_FLAGGED}
        for c in chunks:
            if c.part_id in flagged:
                c.quality_flags = list(c.quality_flags) + [f for f in flagged[c.part_id]
                                                           if f not in c.quality_flags]
        report["amber_parts"] = {pid: tk["part_codes"][pid] for pid in flagged}
        ids = [c.chunk_id for c in chunks]
        if len(set(ids)) != len(ids):
            raise K.ConservationError("chunk_ids_unique", {"n_problems": len(ids) - len(set(ids))})
        # html alternatives: their words must be covered by the plain-text message chunks
        alt_cov = {}
        for pid, why in reasons.items():
            if why.startswith("alternative_of:"):
                data = store.fetch_released_part(conn, args.user, args.ticket, pid)
                released_sha[pid] = hashlib.sha256(data).hexdigest()
                words = Q.html_to_text(Q.decode_text(data, None)).split()
                hay = "\n".join(c.text for c in ech).lower()
                miss = [w for w in words if w.lower() not in hay]
                alt_cov[pid] = {"words": len(words), "not_in_plain_chunks": len(miss),
                                "sample": miss[:20]}
        m3["html_alternatives"] = alt_cov
        m3["email"] = K.check_email(email_sha256=tk["email_sha256"], messages=messages, parts=parts,
                                    chunks=chunks, part_reasons=reasons, released_sha=released_sha)
        m3["n_chunks"] = len(chunks)
        kinds, qual = {}, {}
        for c in chunks:
            kinds[c.kind] = kinds[c.kind] + 1 if c.kind in kinds else 1
            key = c.quality_class or "none"
            qual[key] = qual[key] + 1 if key in qual else 1
        m3["chunk_kinds"] = kinds
        m3["chunk_quality_classes"] = qual
        m3["max_tokens"] = max(c.token_count for c in chunks) if chunks else 0
        report["m3_chunks"] = m3
        with open(os.path.join(run_dir, "chunks.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
            for c in chunks:
                fh.write(json.dumps(c.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
        tick("m3_chunks", t0)

        # M5: embeddings
        t0 = time.perf_counter()
        texts = [c.text_norm for c in chunks]
        vecs = embedder.embed(texts)
        tick("m5_embed", t0)
        t0 = time.perf_counter()
        vcheck = E.check_vectors(vecs, len(chunks), embedder.dim)
        n_det = len(chunks) if args.determinism_sample <= 0 else min(args.determinism_sample, len(chunks))
        rng = np.random.default_rng(0)
        idx = np.arange(len(chunks)) if n_det == len(chunks) else np.sort(
            rng.choice(len(chunks), size=n_det, replace=False))
        again = embedder.embed([texts[i] for i in idx])
        diff = float(np.abs(again - vecs[idx]).max()) if n_det else 0.0
        vcheck.update({"determinism_rerun": int(n_det), "max_abs_diff": diff,
                       "bit_identical": bool(np.array_equal(again, vecs[idx]))})
        if diff > 1e-5:
            raise K.ConservationError("embedding_determinism", {"n_problems": 1, "max_abs_diff": diff})
        K.check_identities({"built": set(ids), "embedded": set(ids[: vecs.shape[0]])})
        vecs_path = os.path.join(run_dir, "vectors.npy")
        np.save(vecs_path, vecs, allow_pickle=False)
        with open(vecs_path, "rb") as fh:
            vcheck["vectors_npy_sha256"] = hashlib.sha256(fh.read()).hexdigest()
        report["m5_embed"] = vcheck
        report["embedder_stats"] = embedder.stats()
        tick("m5_checks", t0)

        # M6: store, read back, identities, index check, seal
        t0 = time.perf_counter()
        record = {"report_so_far": {k: report[k] for k in ("m2_model", "m3_chunks", "m5_embed")},
                  "token_limit": args.token_limit}
        res = R.insert_build(conn, user_id=args.user, ticket_id=args.ticket, documents=documents,
                             chunks=chunks, vectors=vecs, embed_model=embedder.model_id,
                             embed_revision=embedder.revision, record=json.loads(json.dumps(record, default=str)))
        build_id = res["build_id"]
        report["documents_reused"] = res["documents_reused"]
        tick("m6_store", t0)
        t0 = time.perf_counter()
        rb = R.readback_check(conn, args.user, args.ticket, build_id, chunks, vecs)
        if rb["n_missing"] or rb["n_text_mismatch"] or rb["n_vector_mismatch"]:
            raise K.ConservationError("readback", {k: v for k, v in rb.items() if k.startswith("n_")})
        ident = K.check_identities(
            {"built": set(ids), "stored": rb["stored_ids"], "embedded": rb["embedded_ids"],
             "indexed": rb["indexed_ids"]},
            hashes={"built": {c.chunk_id: c.text_sha256 for c in chunks},
                    "stored": rb["stored_hashes"]})
        idx_status = R.index_status(conn)
        if not all(v["valid"] and v["ready"] for v in idx_status.values()) or len(idx_status) != 3:
            raise K.ConservationError("index_status", {"n_problems": 1, "status": idx_status})
        nq = min(args.recall_queries, len(chunks))
        qidx = np.sort(np.random.default_rng(1).choice(len(chunks), size=nq, replace=False))
        recall10 = R.hnsw_recall(conn, args.user, args.ticket, build_id, vecs[qidx], k=10)
        recall50 = R.hnsw_recall(conn, args.user, args.ticket, build_id, vecs[qidx], k=50)
        recall10["query_chunks"] = [ids[i] for i in qidx]
        report["m6_store"] = {"build_id": build_id, "document_ids": res["document_ids"],
                              "readback": {k: v for k, v in rb.items() if k.startswith("n_")},
                              "identities": ident, "index_status": idx_status,
                              "hnsw_recall_at_10": recall10, "hnsw_recall_at_50": recall50}
        tick("m6_checks", t0)
        conservation = {"m2": report["m2_model"], "m3": {k: v for k, v in m3.items()},
                        "m5": vcheck, "m6": report["m6_store"]}
        R.seal(conn, user_id=args.user, ticket_id=args.ticket, build_id=build_id,
               conservation=json.loads(json.dumps(conservation, default=str)))
        report["sealed"] = True
        report["stage_seconds"] = times
        report["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        rec = runrecord.collect()
        rec["stage"] = "task5b_build_index"
        rec["stage_seconds"] = times
        rec["embedder"] = report["embedder"]
        rec["embedder_stats"] = report["embedder_stats"]
        rec["worker_requirements_sha256"] = hashlib.sha256(
            open(os.path.join(PROJECT_ROOT, "requirements-embed.txt"), "rb").read()).hexdigest()
        rec["build_id"] = build_id
        rec["external_ai_use"] = "none"
        report["run_record"] = rec
        with conn.transaction():
            conn.execute("INSERT INTO tg.run_records (run_id, ticket_id, record) VALUES (%s,%s,%s)",
                         (uuid.uuid4(), R._u(args.ticket),
                          R.Jsonb(json.loads(json.dumps(rec, default=str)))))
        write_json(os.path.join(run_dir, "report.json"), report)
        print(json.dumps({"build_id": build_id, "run_dir": report["run_dir"], "n_chunks": len(chunks),
                          "chunk_kinds": kinds, "quality": qual, "stage_seconds": times,
                          "hnsw_recall_at_10": recall10["recall_mean"],
                          "hnsw_recall_at_50": recall50["recall_mean"]}, indent=1))
        return 0
    except K.ConservationError as exc:
        report["failed"] = {"check": exc.check, "report": exc.report}
        write_json(os.path.join(run_dir, "report.json"), report)
        print(f"CONSERVATION FAILURE: {exc}", file=sys.stderr)
        return 3
    finally:
        if embedder is not None:
            embedder.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
