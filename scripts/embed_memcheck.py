#!/usr/bin/env python3
"""Measure the embedder's GPU memory on a full build's chunk texts, without
storing anything: peak allocated vs peak reserved, time, and the largest
difference from the vectors stored for that build (batching changes padding,
which can move float results slightly).

    python scripts/embed_memcheck.py --ticket <id> --user <user> [--batch-size 8]
        [--max-batch-tokens 4096] [--memory-fraction 0.75]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import numpy as np  # noqa: E402

from ticketgate import db  # noqa: E402
from ticketgate import ragstore as R  # noqa: E402
from ticketgate.embedding import WorkerEmbedder  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-batch-tokens", type=int, default=4096)
    ap.add_argument("--memory-fraction", type=float, default=0.75)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    s = db.settings()
    conn = db.connect(s, database=s["database"], role="worker")
    chunks = R.read_chunks(conn, args.user, args.ticket)
    stored = R.read_embeddings(conn, args.user, args.ticket, build_id=chunks[0]["build_id"])
    emb = WorkerEmbedder(batch_size=args.batch_size, max_batch_tokens=args.max_batch_tokens,
                         memory_fraction=args.memory_fraction)
    try:
        t0 = time.perf_counter()
        vecs = emb.embed([c["text_norm"] for c in chunks])
        secs = time.perf_counter() - t0
        st = emb.stats()
        ref = np.stack([stored[c["chunk_id"]][0] for c in chunks])
        diff = float(np.abs(vecs - ref).max())
        cos = float((vecs * ref).sum(axis=1).min())
        rep = {"build_id": chunks[0]["build_id"], "n_chunks": len(chunks), "batch_size": args.batch_size,
               "max_batch_tokens": args.max_batch_tokens, "memory_fraction": args.memory_fraction,
               "embed_seconds": round(secs, 1), "peak_gpu_allocated_mb": st["peak_gpu_mb"],
               "peak_gpu_reserved_mb": st["peak_gpu_reserved_mb"], "max_abs_diff_vs_stored": diff,
               "min_cosine_vs_stored": cos, "worker": emb.info()}
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(rep, fh, indent=1)
        print(json.dumps({k: v for k, v in rep.items() if k != "worker"}, indent=1))
        return 0
    finally:
        emb.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
