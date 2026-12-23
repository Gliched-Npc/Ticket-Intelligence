"""Tables on pages with real text, read by standard Docling in its own venv.

The worker (scripts/docling_worker.py) parses the PDF in a separate process with a deadline, offline.
Licence: MIT (docling); models: CDLA-Permissive-2.0 / Apache-2.0 per their model cards.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile

from ticketgate.db import PROJECT_ROOT

DEFAULT_PYTHON = os.path.join(PROJECT_ROOT, "work", ".venv-docling", "Scripts", "python.exe")
DEFAULT_MODEL_DIR = os.path.join(PROJECT_ROOT, "work", "models", "docling")
WORKER_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "docling_worker.py")
_LAYOUT = "docling-project--docling-layout-heron/"
_TABLES = "docling-project--docling-models/model_artifacts/tableformer/accurate/"
MODEL_FILES = {   # sha256 of every file the worker loads
    _LAYOUT + "config.json": "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d",
    _LAYOUT + "model.safetensors": "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c",
    _LAYOUT + "preprocessor_config.json": "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1",
    _TABLES + "tableformer_accurate.safetensors": "2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9",
    _TABLES + "tm_config.json": "984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd",
}


class DoclingError(RuntimeError):
    pass


def read_tables(pdf: bytes, n_pages: int, *, python: str = DEFAULT_PYTHON, script: str = WORKER_SCRIPT,
                model_dir: str = DEFAULT_MODEL_DIR, timeout_s: float | None = None) -> tuple[str, dict[int, list[dict]]]:
    """(reader name, {page: tables}). Raises DoclingError on anything but a complete read."""
    if not os.path.isfile(python):
        raise DoclingError(f"worker python not found: {python}")
    limit = timeout_s if timeout_s is not None else 120 + 2 * n_pages
    env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with tempfile.TemporaryDirectory(prefix="docling-xchg-", ignore_cleanup_errors=True) as d:
        src, out = os.path.join(d, "in.pdf"), os.path.join(d, "tables.json")
        with open(src, "wb") as fh:
            fh.write(pdf)
        try:
            proc = subprocess.run([python, "-I", script, "--pdf", src, "--out", out, "--model-dir", model_dir,
                                   "--expect", json.dumps(MODEL_FILES, sort_keys=True)], env=env, timeout=limit,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise DoclingError(f"no result within {limit:g}s") from None
        if proc.returncode != 0 or not os.path.isfile(out):
            last = (proc.stderr or "").strip().splitlines()[-1:] or ["no message"]
            raise DoclingError(f"worker exit code {proc.returncode}: {last[0][:300]}")
        with open(out, encoding="utf-8") as fh:
            got = json.load(fh)
    return f"docling {got['version']}", {int(p): ts for p, ts in got["tables"].items()}
