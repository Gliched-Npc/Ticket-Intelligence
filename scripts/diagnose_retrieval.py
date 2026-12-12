#!/usr/bin/env python3
"""Diagnose retrieval misses: where the expected evidence is and why it ranked low.

For each question id given, every chunk of the build that matches an
expected item (scripts/eval_retrieval.matches) is listed with:
  kind, page, table/row, quality class, token count;
  its rank in each channel over ALL chunks: dense (exact cosine search, not
  HNSW), full text (OR of the query's terms) and exact terms;
  the first lines of its text.
Also: whether any chunk on the expected page contains the expected strings
at all (if none does, the evidence was not extracted into text).

Read-only: uses the worker role and the access-checked search functions.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import db  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate import retrieve as RT  # noqa: E402
from ticketgate.embedding import WorkerEmbedder  # noqa: E402

sys.path.insert(0, os.path.join(PROJECT_ROOT, "scripts"))
import eval_retrieval as EV  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gold", required=True)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--ids", required=True, help="comma list of question ids")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    gold = json.load(open(args.gold, encoding="utf-8"))
    want = [x.strip() for x in args.ids.split(",")]
    s = db.settings()
    conn = db.connect(s, database=s["database"], role="worker")
    emb = WorkerEmbedder()
    try:
        rt = RT.Retriever(conn, args.user, args.ticket, emb, RT.RetrievalConfig())
        chunks = rt.chunks()
        n = len(chunks)
        out = {"ticket": args.ticket, "build_id": rt.build_id, "n_chunks": n, "questions": []}
        for q in gold["questions"]:
            if q["id"] not in want:
                continue
            qv = emb.embed([q["question"]])[0]
            dense = R.search_dense(conn, args.user, args.ticket, qv, n, exact=True, build_id=rt.build_id)
            drank = {cid: (i + 1, round(1 - d, 4)) for i, (cid, d) in enumerate(dense)}
            tt = RT.text_terms(q["question"])
            text = [str(r[0]) for r in conn.execute(
                "SELECT chunk_id, rank FROM tg.search_text(%s,%s,%s,%s,%s)",
                (args.user, R._u(args.ticket), tt, n, R._u(rt.build_id))).fetchall()] if tt else []
            trank = {cid: i + 1 for i, cid in enumerate(text)}
            et = RT.exact_terms(q["question"])
            ex, idf, ignored = rt.exact_idf(et) if et else ([], {}, [])
            erank = {cid: (i + 1, terms) for i, (cid, _, terms) in enumerate(ex)}
            items = []
            for item in q["expected"]:
                matches = []
                for cid, c in chunks.items():
                    hit = {"chunk_id": cid, "kind": c["kind"], "page_physical": c["page_physical"],
                           "row_label": c["meta"]["row_label"] if "row_label" in c["meta"] else None,
                           "text": c["text"]}
                    if EV.matches(hit, item, chunks):
                        m = c["meta"]
                        matches.append({
                            "chunk_id": cid, "kind": c["kind"], "page": c["page_physical"],
                            "printed": c["page_printed"],
                            "table_key": m["table_key"] if "table_key" in m else None,
                            "row_label": hit["row_label"], "quality": c["quality_class"],
                            "tokens": c["token_count"],
                            "dense_rank": drank[cid][0] if cid in drank else None,
                            "dense_sim": drank[cid][1] if cid in drank else None,
                            "text_rank": trank[cid] if cid in trank else None,
                            "exact": erank[cid] if cid in erank else None,
                            "text_head": c["text"][:600]})
                matches.sort(key=lambda x: x["dense_rank"] or 10**9)
                page_chunks = [c for c in chunks.values() if c["page_physical"] == item["page"]] \
                    if item["type"] == "pdf" else []
                items.append({"item": item, "n_matching_chunks": len(matches), "matches": matches[:6],
                              "page_chunk_kinds": sorted({c["kind"] for c in page_chunks}),
                              "n_page_chunks": len(page_chunks)})
            top = [(cid, r[1]) for cid, r in list(drank.items())[:5]]
            out["questions"].append({
                "id": q["id"], "question": q["question"], "text_terms": tt, "exact_terms": et,
                "exact_idf": idf, "exact_ignored_common": ignored,
                "dense_top5": [{"chunk_id": cid, "sim": sim, "kind": chunks[cid]["kind"],
                                "page": chunks[cid]["page_physical"], "head": chunks[cid]["text"][:160]}
                               for cid, sim in top],
                "items": items})
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1)
        for qq in out["questions"]:
            print(f"== {qq['id']}: exact {qq['exact_terms']} ignored {qq['exact_ignored_common']}")
            for it in qq["items"]:
                print(f"   item {json.dumps(it['item'])[:120]} -> {it['n_matching_chunks']} matching chunks; "
                      f"page kinds {it['page_chunk_kinds']}")
                for m in it["matches"][:3]:
                    print(f"      {m['kind']:<10} p{m['page']} {m['table_key']} row={str(m['row_label'])[:30]!r} "
                          f"q={m['quality']} dense#{m['dense_rank']} ({m['dense_sim']}) text#{m['text_rank']} "
                          f"exact={m['exact']}")
        return 0
    finally:
        emb.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
