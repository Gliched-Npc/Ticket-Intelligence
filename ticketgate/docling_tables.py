"""Tables on pages with real text, read by standard Docling in its own venv.

The worker (scripts/docling_worker.py) parses the PDF in a separate process with a deadline, offline.
Licence: MIT (docling); models: CDLA-Permissive-2.0 / Apache-2.0 per their model cards.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

from ticketgate import docmodel as D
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


# ---------------------------------------------------------------------------
# Docling's cells -> a reading of the document model
# ---------------------------------------------------------------------------

def _is_number(text: str) -> bool:
    return "number" in D.parse_number(text)[0] and not D.is_period_label(text)


def _core(token: str) -> str:
    return re.sub(r"^\D+|\D+$", "", token)


_CURRENCY_UNIT = re.compile(r"[£$€]\s?['’]?000s?")


def _glued(text: str) -> bool:
    """Two printed cells read as one ('8,892 6,836', '6,752 -', "£'000 2,724"). A range ('£0 - £25') is one cell."""
    if any(ch.isalpha() for ch in text) or "number" in D.parse_number(text)[0]:
        return False
    toks = re.sub(r"([£$€]) |(\S) (?=%)", r"\1\2", text).split()
    kinds = ["-" if D.parse_number(t)[0] == ["dash_empty"] else
             "n" if _CURRENCY_UNIT.fullmatch(t) or "number" in D.parse_number(t)[0] else "" for t in toks]
    return sum(k != "" for k in kinds) >= 2 and kinds != ["n", "-", "n"]


def _verified(text: str, page_cores: set[str]) -> bool:
    """Every number of a cell must be printed on the page as it stands. Cells with words in them are not
    values and are not checked."""
    if any(ch.isalpha() for ch in text):
        return True
    return all(c in page_cores for c in map(_core, text.split()) if c)


def _header_rows(grid: list[list[str]], marked: list[bool]) -> int:
    """Rows at the top that belong to the header: the ones Docling marked, then rows of units or periods only.
    Without a marked row: rows of column names over columns of numbers."""
    n = next((i for i, m in enumerate(marked) if not m), len(marked))

    def period_or_unit(t: str) -> bool:
        return D.is_period_label(t) or D.find_unit([t])[0] is not None and not _is_number(t)

    def is_header(row: list[str]) -> bool:
        filled = [t for t in row[1:] if t]
        if not filled or any(_is_number(t) for t in filled):
            return False
        if all(period_or_unit(t) for t in filled):
            return True
        return not any(marked) and len(row) > 2 and 2 * len(filled) >= len(row) - 1

    k = n
    while k < len(grid) and is_header(grid[k]):
        k += 1
    return k if any(_is_number(t) for row in grid[k:] for t in row) else n


def to_reading(table: dict, page_words: set[str], reader: str) -> D.Reading:
    n_rows, n_cols = table["n_rows"], table["n_cols"]
    grid = [[""] * n_cols for _ in range(n_rows)]
    names: list[list[tuple[int, str]]] = [[] for _ in range(n_cols)]
    marked = [False] * n_rows
    for c in table["cells"]:
        text = D.clean_text(c["text"])
        grid[c["r0"]][c["c0"]] = text
        for r in range(c["r0"], c["r1"]):
            marked[r] = marked[r] or c["header"]
        for k in range(c["c0"], c["c1"]):             # a merged header cell names every column under it
            names[k].append((c["r0"], text))
    n_head = _header_rows(grid, marked)
    header: list[str | None] = []
    for col in names:
        parts: list[str] = []
        for r, t in sorted(col):
            if r < n_head and t and t not in parts:
                parts.append(t)
        header.append(" ".join(parts) or None)
    body = [row for row in grid[n_head:] if any(row)]

    def mostly_text(k: int) -> bool:
        filled = [row[k] for row in body if row[k]]
        words = sum(any(ch.isalpha() for ch in t) or (k == 0 and D.is_period_label(t)) for t in filled)
        return 2 * words > len(filled)

    first = next((k for k in range(n_cols) if mostly_text(k)), None)
    label_cols = [] if first is None else [first]
    if first is not None and first + 1 < n_cols and header[first + 1] is None and mostly_text(first + 1):
        label_cols.append(first + 1)
    value_cols = [k for k in range(n_cols) if k not in label_cols]
    columns = [header[k] for k in value_cols]
    cores = {_core(w) for w in page_words}
    rows = []
    for row in body:
        cells, flags = [], []
        two_rows = sum(_glued(row[k]) and not _CURRENCY_UNIT.match(row[k]) for k in value_cols) >= 2   # no sure label
        for k in value_cols:
            t = row[k]
            if t and (two_rows or _glued(t) or not _verified(t, cores)):
                cells.append(D.Cell(raw=None, kinds=["unverified"]))
                flags.append(f"unverified_cell: {header[k] or 'header unknown'}: {t}")
            else:
                kinds, value = D.parse_number(t)
                cells.append(D.Cell(raw=t or None, kinds=kinds, value=value))
        rows.append(D.Row(label=" ".join(row[k] for k in label_cols if row[k]), cells=cells, flags=flags))
    reading = D.Reading(name="text_layer", reader=reader, provenance=D.PROV_TEXT_LAYER, columns=columns,
                        label_header=header[first] if first is not None else None,
                        headers_complete=all(columns), rows=rows, arithmetic="NOT_CHECKABLE")
    reading.arithmetic = D.check_total_rows(reading)
    reading.passes = reading.arithmetic != "FAIL"
    return reading
