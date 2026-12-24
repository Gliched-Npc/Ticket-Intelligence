"""Embedding worker. Runs in the worker venv (work/.venv-embed), not the app venv.

Protocol: one JSON object per line on stdin, one JSON reply per line on
stdout. Texts arrive in a JSON file, vectors leave as a .npy file.

    {"op": "count", "in": "texts.json"}            -> {"counts": [...]}
    {"op": "embed", "in": "texts.json", "out": "v.npy"}
                                                    -> {"n", "dim", "sha256", "max_tokens", ...}
    {"op": "stats"}                                 -> peak GPU memory, timings
    {"op": "quit"}

Before loading, every model file is hashed and compared with --expect; any
difference stops the worker. With --hash-cache, a file whose size and
modification time equal those recorded after an earlier full hash that
matched its pin is not hashed again (the reply says which files were
checked which way). A text longer than --max-length tokens is an error
(never silently truncated). Deterministic settings: no TF32, torch
deterministic algorithms, fixed batching (texts sorted by length).

--dtype float32 (default) | bfloat16 | auto (bfloat16 on a CUDA card that
supports it, else float32); --attn eager | sdpa (default; falls back to
eager when the model cannot load with it). Pooling and L2 normalisation
are always done in float32 and vectors leave as float32.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import os
import platform
import sys
import time

_PROTO = sys.stdout
sys.stdout = sys.stderr          # library output must never reach the protocol stream


def reply(obj: dict) -> None:
    _PROTO.write(json.dumps(obj) + "\n")
    _PROTO.flush()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_pins(model_dir: str, expect: dict, cache_path: str | None) -> tuple[list[str], dict]:
    """Problems (empty = every pin matches) and how each file was checked.
    Files not covered by the cache are hashed in parallel threads."""
    cache: dict = {}
    if cache_path and os.path.isfile(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as fh:
                cache = json.load(fh)
        except (OSError, ValueError):
            cache = {}
    bad, how, todo = [], {}, []
    for rel, want in sorted(expect.items()):
        path = os.path.join(model_dir, *rel.split("/"))
        if not os.path.isfile(path):
            bad.append(f"{rel}: missing")
            continue
        st = os.stat(path)
        stamp = [os.path.abspath(path), st.st_size, st.st_mtime_ns, want]
        if rel in cache and cache[rel] == stamp:
            how[rel] = "size+mtime unchanged since a full hash matched"
        else:
            todo.append((rel, path, want, stamp))
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(todo)))) as ex:
        got = list(ex.map(lambda t: sha256_file(t[1]), todo))
    for (rel, path, want, stamp), h in zip(todo, got):
        if h != want:
            bad.append(f"{rel}: hash differs")
            cache.pop(rel, None)
        else:
            how[rel] = "full sha256"
            cache[rel] = stamp
    if cache_path and not bad:
        tmp = f"{cache_path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cache, fh, sort_keys=True)
            os.replace(tmp, cache_path)
        except OSError:                  # another worker has the cache open: it only saves time, the pins are checked
            if os.path.exists(tmp):
                os.remove(tmp)
    return bad, how


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--expect", required=True, help="JSON {file: sha256}")
    ap.add_argument("--revision", required=True)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--max-batch-tokens", type=int, default=16384)
    ap.add_argument("--max-length", type=int, default=8192)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--dtype", choices=("float32", "bfloat16", "auto"), default="float32")
    ap.add_argument("--attn", choices=("eager", "sdpa"), default="sdpa")
    ap.add_argument("--hash-cache", default=None,
                    help="JSON file of size+mtime stamps of files whose full hash matched")
    ap.add_argument("--memory-fraction", type=float, default=0.0,
                    help="cap this process at this share of the card (0 = no cap); an over-size "
                         "batch then fails instead of spilling into shared system memory")
    args = ap.parse_args()

    expect = json.loads(args.expect)
    t_pins = time.perf_counter()
    bad, pin_check = check_pins(args.model_dir, expect, args.hash_cache)
    pin_seconds = round(time.perf_counter() - t_pins, 3)
    if bad:
        reply({"error": "model files do not match the pins: " + "; ".join(bad)})
        return 2

    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
    import numpy as np
    import torch
    import transformers
    from transformers import AutoModel, AutoTokenizer

    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    torch.use_deterministic_algorithms(True)

    if args.device == "cuda" and not torch.cuda.is_available():
        reply({"error": "CUDA requested but not available"})
        return 2
    device = torch.device(args.device)
    if device.type == "cuda" and args.memory_fraction > 0:
        torch.cuda.set_per_process_memory_fraction(args.memory_fraction, 0)
    if args.dtype == "auto":
        bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
        model_dtype = torch.bfloat16 if bf16 else torch.float32
    else:
        model_dtype = torch.bfloat16 if args.dtype == "bfloat16" else torch.float32
    t0 = time.perf_counter()
    tok = AutoTokenizer.from_pretrained(args.model_dir, local_files_only=True)
    attn = args.attn
    try:
        model = AutoModel.from_pretrained(args.model_dir, local_files_only=True,
                                          dtype=model_dtype, attn_implementation=attn)
    except (ValueError, ImportError):     # this model or build has no sdpa path
        attn = "eager"
        model = AutoModel.from_pretrained(args.model_dir, local_files_only=True,
                                          dtype=model_dtype, attn_implementation=attn)
    model.eval().to(device)
    load_s = time.perf_counter() - t0
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()
    stats = {"load_seconds": round(load_s, 3), "embed_seconds": 0.0, "texts_embedded": 0}

    reply({"ready": True, "model_dir_files": expect, "revision": args.revision,
           "torch": torch.__version__, "transformers": transformers.__version__,
           "numpy": np.__version__, "python": platform.python_version(),
           "device": torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu",
           "cuda": torch.version.cuda, "dtype": str(model_dtype).replace("torch.", ""),
           "output_dtype": "float32", "pooling": "cls",
           "normalise": "l2", "dim": int(model.config.hidden_size),
           "max_length": args.max_length, "batch_size": args.batch_size,
           "max_batch_tokens": args.max_batch_tokens, "attn_implementation": attn,
           "pin_check": pin_check, "pin_check_seconds": pin_seconds,
           "memory_fraction": args.memory_fraction,
           "deterministic": True, "load_seconds": stats["load_seconds"]})

    def lengths(texts):
        enc = tok(texts, add_special_tokens=True, truncation=False)
        return [len(ids) for ids in enc["input_ids"]]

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
            with open(msg["in"], "r", encoding="utf-8") as fh:
                texts = json.load(fh)
            if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
                reply({"error": "input must be a JSON list of strings"})
                continue
            lens = lengths(texts)
            if op == "count":
                reply({"counts": lens})
                continue
            if op != "embed":
                reply({"error": f"unknown op {op!r}"})
                continue
            too_long = [i for i, n in enumerate(lens) if n > args.max_length]
            if too_long:
                reply({"error": f"{len(too_long)} texts exceed {args.max_length} tokens "
                                f"(first index {too_long[0]}); refusing to truncate"})
                continue
            t1 = time.perf_counter()
            order = sorted(range(len(texts)), key=lambda i: (lens[i], i))
            out = np.zeros((len(texts), model.config.hidden_size), dtype=np.float32)
            batches = []
            cur = []
            for i in order:
                if cur and (len(cur) >= args.batch_size
                            or (len(cur) + 1) * lens[i] > args.max_batch_tokens):
                    batches.append(cur)
                    cur = []
                cur.append(i)
            if cur:
                batches.append(cur)
            with torch.inference_mode():
                for b in batches:
                    enc = tok([texts[i] for i in b], padding=True, truncation=False,
                              return_tensors="pt").to(device)
                    h = model(**enc).last_hidden_state[:, 0].float()
                    h = torch.nn.functional.normalize(h, p=2, dim=-1)
                    out[b] = h.float().cpu().numpy()
                    del enc, h
                    if device.type == "cuda":
                        # batches differ in shape; without this the caching allocator keeps
                        # every size it has seen and the reserved pool grows past the card
                        torch.cuda.empty_cache()
            np.save(msg["out"], out, allow_pickle=False)
            secs = time.perf_counter() - t1
            stats["embed_seconds"] += secs
            stats["texts_embedded"] += len(texts)
            reply({"n": len(texts), "dim": int(out.shape[1]), "sha256": sha256_file(msg["out"]),
                   "max_tokens": max(lens) if lens else 0, "batches": len(batches),
                   "seconds": round(secs, 3)})
        except Exception as exc:  # noqa: BLE001 - reported to the client, which fails closed
            reply({"error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
