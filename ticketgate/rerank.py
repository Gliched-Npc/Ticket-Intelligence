"""Cross-encoder reranker: a pinned local model in the worker venv.

Model: BAAI/bge-reranker-v2-m3 (XLM-RoBERTa cross-encoder), licence
Apache-2.0 (model card metadata 'license: apache-2.0'). The worker
(scripts/rerank_worker.py) checks every model file against the hashes below
before loading. Scores are raw logits (higher = more relevant); only their
order is used.

HashReranker is a deterministic stand-in for unit tests only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid

from ticketgate.db import PROJECT_ROOT
from ticketgate.embedding import DEFAULT_WORKER_PYTHON

MODEL_ID = "BAAI/bge-reranker-v2-m3"
MODEL_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
MODEL_LICENCE = "Apache-2.0 (Hugging Face model card metadata 'license: apache-2.0')"
MODEL_FILES = {   # sha256 of every file the worker loads or records
    "config.json": "13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a",
    "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
    "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",
    "tokenizer_config.json": "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4",
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    "README.md": "c887aa6dd2598f908bf0582ca7068cc816585c7a1b6a07df305b631ede0cb174",
}
DEFAULT_MODEL_DIR = os.path.join(PROJECT_ROOT, "work", "models", "bge-reranker-v2-m3")
WORKER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "rerank_worker.py")


class RerankError(Exception):
    pass


class WorkerReranker:
    model_id = MODEL_ID
    revision = MODEL_REVISION

    def __init__(self, *, python: str = DEFAULT_WORKER_PYTHON, model_dir: str = DEFAULT_MODEL_DIR,
                 batch_size: int = 16, max_length: int = 1024, memory_fraction: float = 0.45,
                 device: str = "cuda", dtype: str = "auto", attn_implementation: str = "sdpa"):
        if not os.path.isfile(python):
            raise RerankError(f"worker python not found: {python}")
        if any(not v for v in MODEL_FILES.values()):
            raise RerankError("model file pins are incomplete")
        self.exchange_dir = tempfile.mkdtemp(prefix="rerank-xchg-")
        cmd = [python, "-I", WORKER_SCRIPT, "--model-dir", model_dir,
               "--expect", json.dumps(MODEL_FILES, sort_keys=True), "--revision", MODEL_REVISION,
               "--batch-size", str(batch_size), "--max-length", str(max_length),
               "--memory-fraction", str(memory_fraction), "--device", device,
               "--dtype", dtype, "--attn-implementation", attn_implementation]
        env = dict(os.environ)
        env.update({"CUBLAS_WORKSPACE_CONFIG": ":4096:8", "PYTHONIOENCODING": "utf-8",
                    "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=None, env=env, text=True, encoding="utf-8")
        hello = self._recv()
        if "ready" not in hello or not hello["ready"]:
            raise RerankError(f"worker did not start: {hello}")
        self._info = hello
        self.truncated = 0

    def _recv(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            raise RerankError("worker closed its output")
        msg = json.loads(line)
        if "error" in msg:
            raise RerankError(msg["error"])
        return msg

    def _send(self, msg: dict) -> dict:
        if self.proc.poll() is not None:
            raise RerankError("worker exited")
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return self._recv()

    def info(self) -> dict:
        return dict(self._info, model_id=MODEL_ID, licence=MODEL_LICENCE)

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        name = os.path.join(self.exchange_dir, f"pairs-{uuid.uuid4().hex}.json")
        with open(name, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"query": query, "passages": passages}, fh, ensure_ascii=False)
        try:
            rep = self._send({"op": "score", "in": name})
        finally:
            os.remove(name)
        if len(rep["scores"]) != len(passages):
            raise RerankError("score count does not match the passages")
        self.truncated += int(rep["truncated"])
        return [float(x) for x in rep["scores"]]

    def stats(self) -> dict:
        return self._send({"op": "stats"})

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self._send({"op": "quit"})
            except RerankError:
                pass
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


_TOK = re.compile(r"\w+")
_ROWS_HDR = re.compile(r"^(?:Rows\s*\([^)]*\):|Columns:)")


def slice_table_text(text: str, *, max_words: int = 550, overlap_rows: int = 3) -> list[str]:
    """Split an oversized table chunk into overlapping row windows, keeping the
    table header (title, section, location, unit, columns) on every slice so
    bottom summary/total rows are never truncated away by the 1024-token cap."""
    if not text or len(text.split()) <= max_words:
        return [text]
    lines = text.splitlines()
    hdr_end = None
    for idx, ln in enumerate(lines):
        if ln.startswith("Rows ("):
            hdr_end = idx + 1
            break
        if ln.startswith("Columns:") and hdr_end is None:
            hdr_end = idx + 1
    if hdr_end is None or hdr_end >= len(lines):
        # Generic word-window fallback for non-standard table text
        words = text.split()
        step = max(1, max_words - max(40, overlap_rows * 15))
        out = []
        i = 0
        while i < len(words):
            out.append(" ".join(words[i:i + max_words]))
            if i + max_words >= len(words):
                break
            i += step
        return out or [text]

    header = lines[:hdr_end]
    body = [ln for ln in lines[hdr_end:] if ln.strip()]
    if not body:
        return [text]
    hdr_words = sum(len(ln.split()) for ln in header)
    row_budget = max(80, max_words - hdr_words)
    row_wc = [max(1, len(ln.split())) for ln in body]

    slices: list[str] = []
    start = 0
    n = len(body)
    while start < n:
        used = 0
        end = start
        while end < n and (end == start or used + row_wc[end] <= row_budget):
            used += row_wc[end]
            end += 1
        slices.append("\n".join(header + body[start:end]))
        if end >= n:
            break
        step = max(1, (end - start) - overlap_rows)
        start += step
    return slices or [text]


class HashReranker:
    """FOR TESTS ONLY: score = number of query words found in the passage."""
    model_id = "test/hash-reranker"
    revision = "1"
    truncated = 0

    def info(self) -> dict:
        return {"model_id": self.model_id, "revision": self.revision}

    def score(self, query: str, passages: list[str]) -> list[float]:
        q = set(_TOK.findall(query.lower()))
        return [float(len(q & set(_TOK.findall(p.lower())))) for p in passages]

    def stats(self) -> dict:
        return {}

    def close(self) -> None:
        pass
