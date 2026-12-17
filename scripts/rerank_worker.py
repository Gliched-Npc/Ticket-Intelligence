"""Cross-encoder reranker worker. Runs in the worker venv (work/.venv-embed).

Protocol: one JSON object per line on stdin, one JSON reply per line on
stdout (same as scripts/embed_worker.py).

    {"op": "score", "in": "pairs.json"}   pairs.json = {"query": str, "passages": [str]}
                                          -> {"scores": [...], "truncated": n, "max_tokens": m}
    {"op": "stats"}                       -> peak GPU memory (allocated and reserved), timings
    {"op": "quit"}

Before loading, every model file is hashed and compared with --expect; any
difference stops the worker. A pair longer than --max-length tokens is
truncated (passage side only) and counted in the reply; it is never dropped.
GPU memory: fixed small batches, the cache is emptied after every batch, and
the process is capped at --memory-fraction of the card, so an over-size
batch fails (reported to the client, which fails closed) instead of spilling
into shared system memory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import time

_PROTO = sys.stdout
sys.stdout = sys.stderr


def reply(obj: dict) -> None:
    _PROTO.write(json.dumps(obj) + "\n")
    _PROTO.flush()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--expect", required=True, help="JSON {file: sha256}")
    ap.add_argument("--revision", required=True)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--memory-fraction", type=float, default=0.6)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--dtype", default="auto", choices=["auto", "float32", "float16", "bfloat16"])
    ap.add_argument("--attn-implementation", default="sdpa", choices=["sdpa", "eager"])
    args = ap.parse_args()

    expect = json.loads(args.expect)
    bad = []
    for rel, want in sorted(expect.items()):
        path = os.path.join(args.model_dir, *rel.split("/"))
        if not os.path.isfile(path):
            bad.append(f"{rel}: missing")
        elif sha256_file(path) != want:
            bad.append(f"{rel}: hash differs")
    if bad:
        reply({"error": "model files do not match the pins: " + "; ".join(bad)})
        return 2

    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
    import torch
    import transformers
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    torch.use_deterministic_algorithms(True, warn_only=True)
    if args.device == "cuda" and not torch.cuda.is_available():
        reply({"error": "CUDA requested but not available"})
        return 2
    device = torch.device(args.device)
    if device.type == "cuda":
        torch.cuda.set_per_process_memory_fraction(args.memory_fraction, 0)
    if args.dtype == "auto":
        if device.type == "cuda":
            model_dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        else:
            model_dtype = torch.float32
    elif args.dtype == "bfloat16":
        model_dtype = torch.bfloat16
    elif args.dtype == "float16":
        model_dtype = torch.float16
    else:
        model_dtype = torch.float32
    dtype_name = str(model_dtype).replace("torch.", "")
    t0 = time.perf_counter()
    tok = AutoTokenizer.from_pretrained(args.model_dir, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(
        args.model_dir, local_files_only=True, dtype=model_dtype,
        attn_implementation=args.attn_implementation)
    model.eval().to(device)
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()
    stats = {"load_seconds": round(time.perf_counter() - t0, 3), "score_seconds": 0.0,
             "pairs_scored": 0, "pairs_truncated": 0}
    reply({"ready": True, "revision": args.revision, "torch": torch.__version__,
           "transformers": transformers.__version__, "python": platform.python_version(),
           "device": torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu",
           "dtype": dtype_name, "attn_implementation": args.attn_implementation,
           "max_length": args.max_length, "batch_size": args.batch_size,
           "memory_fraction": args.memory_fraction, "load_seconds": stats["load_seconds"]})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            op = msg["op"]
            if op == "quit":
                reply({"bye": True})
                return 0
            if op == "stats":
                out = dict(stats)
                if device.type == "cuda":
                    out["peak_gpu_mb"] = round(torch.cuda.max_memory_allocated() / 2**20, 1)
                    out["peak_gpu_reserved_mb"] = round(torch.cuda.max_memory_reserved() / 2**20, 1)
                reply(out)
                continue
            if op != "score":
                reply({"error": f"unknown op {op!r}"})
                continue
            with open(msg["in"], "r", encoding="utf-8") as fh:
                req = json.load(fh)
            q, ps = req["query"], req["passages"]
            if not isinstance(q, str) or not isinstance(ps, list) or not all(isinstance(p, str) for p in ps):
                reply({"error": "input must be {query: str, passages: [str]}"})
                continue
            t1 = time.perf_counter()
            if not ps:
                reply({"scores": [], "truncated": 0, "max_tokens": 0, "seconds": 0.0})
                continue
            q_ids = tok.encode(q, add_special_tokens=False)
            p_encs = tok(ps, add_special_tokens=False, truncation=False)["input_ids"]
            num_special = tok.num_special_tokens_to_add(pair=True)
            full = [len(q_ids) + len(pids) + num_special for pids in p_encs]
            n_trunc = sum(1 for n in full if n > args.max_length)
            max_p = max(0, args.max_length - len(q_ids) - num_special)
            cls_id = tok.cls_token_id if tok.cls_token_id is not None else 0
            sep_id = tok.sep_token_id if tok.sep_token_id is not None else 2
            pad_id = tok.pad_token_id if tok.pad_token_id is not None else 1
            scores = [0.0] * len(ps)
            order = sorted(range(len(ps)), key=lambda i: (full[i], i))
            with torch.inference_mode():
                for b0 in range(0, len(order), args.batch_size):
                    b = order[b0:b0 + args.batch_size]
                    pair_ids = []
                    for i in b:
                        pids = p_encs[i][:max_p]
                        if num_special == 4:
                            pair_ids.append([cls_id] + q_ids + [sep_id, sep_id] + pids + [sep_id])
                        else:
                            pair_ids.append(tok.build_inputs_with_special_tokens(q_ids, pids))
                    max_len = max(len(ids) for ids in pair_ids)
                    input_ids = torch.full((len(b), max_len), pad_id, dtype=torch.long)
                    attention_mask = torch.zeros((len(b), max_len), dtype=torch.long)
                    for row_i, ids in enumerate(pair_ids):
                        L = len(ids)
                        input_ids[row_i, :L] = torch.tensor(ids, dtype=torch.long)
                        attention_mask[row_i, :L] = 1
                    enc = {"input_ids": input_ids.to(device, non_blocking=True),
                           "attention_mask": attention_mask.to(device, non_blocking=True)}
                    logits = model(**enc).logits.view(-1).float().cpu().tolist()
                    for i, v in zip(b, logits):
                        scores[i] = v
            secs = time.perf_counter() - t1
            stats["score_seconds"] += secs
            stats["pairs_scored"] += len(ps)
            stats["pairs_truncated"] += n_trunc
            reply({"scores": scores, "truncated": n_trunc, "max_tokens": max(full) if full else 0,
                   "seconds": round(secs, 3)})
        except Exception as exc:  # noqa: BLE001 - reported to the client, which fails closed
            reply({"error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
