"""Dense embeddings: a pinned local model run in a separate worker venv.

The main venv has no torch. The worker (scripts/embed_worker.py) runs under
work/.venv-embed (CUDA torch, transformers), checks every model file against
the hashes below before loading, and exchanges JSON requests on stdin/stdout
and vectors as .npy files in an exchange folder.

Model: BAAI/bge-m3, dense output (CLS token of the last hidden state,
L2-normalised), 1024 dimensions, float32. Licence: MIT (model card
metadata; the repository has no separate LICENSE file).

HashEmbedder is a deterministic stand-in for unit tests only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid

import numpy as np

from ticketgate.db import PROJECT_ROOT

MODEL_ID = "BAAI/bge-m3"
MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
MODEL_LICENCE = "MIT (Hugging Face model card metadata 'license: mit')"
MODEL_DIM = 1024
MODEL_MAX_TOKENS = 8192
MODEL_FILES = {   # sha256 of every file the worker loads or records
    "config.json": "26159e7ad065073448460117eb24b7a4572f6f4e78eadff65dc0a11c052449fa",
    "pytorch_model.bin": "b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38",
    "tokenizer.json": "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08",
    "tokenizer_config.json": "a62b2b6784f990259fddef5f16388693a8043be4f69179e6a5257eeb3f9abac4",
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    "1_Pooling/config.json": "e54c164a07274f2eb45bb724f54a79d1efcc90c41573887cd9a29aeee0597352",
    "README.md": "0b81ccf9134e5874d620a86e6905062ea999e779c34eb1a7e65eaeb7fe00e450",
}

DEFAULT_WORKER_PYTHON = os.path.join(PROJECT_ROOT, "work", ".venv-embed", "Scripts", "python.exe")
DEFAULT_MODEL_DIR = os.path.join(PROJECT_ROOT, "work", "models", "bge-m3")
WORKER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "embed_worker.py")


class EmbeddingError(Exception):
    pass


def vector_sha256(vec: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(vec, dtype="<f4").tobytes()).hexdigest()


def check_vectors(vecs: np.ndarray, n: int, dim: int, *, tol: float = 1e-3) -> dict:
    """Count, dimension, NaN/inf and unit norm. Raises on any failure."""
    problems = []
    if vecs.ndim != 2 or vecs.shape[0] != n:
        problems.append(f"shape {vecs.shape}, expected ({n}, {dim})")
    elif vecs.shape[1] != dim:
        problems.append(f"dimension {vecs.shape[1]}, expected {dim}")
    finite = bool(np.isfinite(vecs).all()) if vecs.size else True
    if not finite:
        problems.append("NaN or inf in vectors")
    norms = np.linalg.norm(vecs.astype(np.float64), axis=1) if vecs.size else np.zeros(0)
    bad_norm = int((np.abs(norms - 1.0) > tol).sum()) if norms.size else 0
    if bad_norm:
        problems.append(f"{bad_norm} vectors not unit norm")
    report = {"n": int(vecs.shape[0]) if vecs.ndim == 2 else None,
              "dim": int(vecs.shape[1]) if vecs.ndim == 2 else None,
              "finite": finite, "norm_min": float(norms.min()) if norms.size else None,
              "norm_max": float(norms.max()) if norms.size else None, "not_unit": bad_norm}
    if problems:
        raise EmbeddingError("; ".join(problems))
    return report


class WorkerEmbedder:
    """Client for scripts/embed_worker.py running in the worker venv."""

    def __init__(self, *, python: str = DEFAULT_WORKER_PYTHON, model_dir: str = DEFAULT_MODEL_DIR,
                 exchange_dir: str | None = None, batch_size: int = 8,
                 max_batch_tokens: int = 4096, device: str = "cuda",
                 memory_fraction: float = 0.75, dtype: str = "float32", attn: str = "sdpa",
                 hash_cache: str | None = None):
        """dtype float32 (default; what existing indexes were built with),
        bfloat16 or auto. hash_cache: stamps of model files whose full hash
        matched, so a restart does not re-hash unchanged files; default is a
        file next to the model folder (never inside it)."""
        if not os.path.isfile(python):
            raise EmbeddingError(f"worker python not found: {python}")
        self.exchange_dir = exchange_dir or tempfile.mkdtemp(prefix="embed-xchg-")
        os.makedirs(self.exchange_dir, exist_ok=True)
        cmd = [python, "-I", WORKER_SCRIPT, "--model-dir", model_dir,
               "--expect", json.dumps(MODEL_FILES, sort_keys=True), "--revision", MODEL_REVISION,
               "--batch-size", str(batch_size), "--max-batch-tokens", str(max_batch_tokens),
               "--max-length", str(MODEL_MAX_TOKENS), "--device", device,
               "--memory-fraction", str(memory_fraction), "--dtype", dtype, "--attn", attn,
               "--hash-cache", hash_cache or (os.path.normpath(model_dir) + ".pins-cache.json")]
        env = dict(os.environ)
        env["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
        env["PYTHONIOENCODING"] = "utf-8"
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=None, env=env, text=True, encoding="utf-8")
        hello = self._recv()
        if "ready" not in hello or not hello["ready"]:
            raise EmbeddingError(f"worker did not start: {hello}")
        self._info = hello
        self.model_id = MODEL_ID
        self.revision = MODEL_REVISION
        self.dim = MODEL_DIM

    def _send(self, msg: dict) -> dict:
        if self.proc.poll() is not None:
            raise EmbeddingError("worker exited")
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return self._recv()

    def _recv(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            raise EmbeddingError("worker closed its output")
        msg = json.loads(line)
        if "error" in msg:
            raise EmbeddingError(msg["error"])
        return msg

    def info(self) -> dict:
        return dict(self._info)

    def count_tokens(self, texts: list[str]) -> list[int]:
        if not texts:
            return []
        name = os.path.join(self.exchange_dir, f"count-{uuid.uuid4().hex}.json")
        with open(name, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(texts, fh, ensure_ascii=False)
        try:
            return list(self._send({"op": "count", "in": name})["counts"])
        finally:
            os.remove(name)

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        tag = uuid.uuid4().hex
        src = os.path.join(self.exchange_dir, f"in-{tag}.json")
        dst = os.path.join(self.exchange_dir, f"out-{tag}.npy")
        with open(src, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(texts, fh, ensure_ascii=False)
        try:
            rep = self._send({"op": "embed", "in": src, "out": dst})
            vecs = np.load(dst, allow_pickle=False)
            with open(dst, "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() != rep["sha256"]:
                    raise EmbeddingError("exchanged .npy does not match the worker's hash")
            self.last_report = rep
        finally:
            for p in (src, dst):
                if os.path.exists(p):
                    os.remove(p)
        check_vectors(vecs, len(texts), self.dim)
        return vecs

    def stats(self) -> dict:
        return self._send({"op": "stats"})

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self._send({"op": "quit"})
            except EmbeddingError:
                pass
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class HashEmbedder:
    """Deterministic bag-of-words hashing embedder. FOR TESTS ONLY: it has no
    semantics beyond shared words."""

    model_id = "test/hash-embedder"
    revision = "1"

    def __init__(self, dim: int = MODEL_DIM):
        self.dim = dim

    def info(self) -> dict:
        return {"model_id": self.model_id, "revision": self.revision, "licence": "n/a (test)",
                "dim": self.dim, "device": "cpu"}

    def count_tokens(self, texts: list[str]) -> list[int]:
        return [len(_TOKEN_RE.findall(t)) + 2 for t in texts]

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            toks = _TOKEN_RE.findall(t.lower()) or ["<empty>"]
            for tok in toks:
                h = int.from_bytes(hashlib.sha256(tok.encode("utf-8")).digest()[:8], "little")
                out[i, h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            n = np.linalg.norm(out[i])
            if n == 0:
                out[i, 0] = 1.0
            else:
                out[i] /= n
        return out

    def stats(self) -> dict:
        return {}

    def close(self) -> None:
        pass
