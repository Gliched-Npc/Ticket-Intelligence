"""Second read for identifier values that came from OCR text (Task 8a).

An email address, URL or letter-digit code read by a single OCR reader can
carry a confusable-letter slip and still pass the quote check, because the
quote is compared with that same OCR text. For every such identifier in an
answer (a claim's value, or the answer text), the OCR line it came from is
read again by a second reader on a crop of the frozen page image, and the two
readings are compared:

- same: the claim stays verified; flag "OCR identifier, two readers agree
  (agreement is not proof)";
- different: both readings are shown (claim problems, flags, the answer text
  and `identifier_readings`), none is chosen, the claim is no longer
  verified and its ask and the answer drop to "partly";
- no crop or a reader failure: flag "single OCR reading, not re-read"; the
  run goes on.

Identifiers from the email body or a native text layer are not re-read:
only pages whose words come from OCR are considered. An identifier found in
no cited OCR line (for example one the model invented) is not re-read and
gets no agreement flag; the quote check deals with it.

Each re-read is returned as a receipt (reading A, reading B, crop box,
seconds); `write_receipts` puts them in the run folder without paths.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

AGREE_FLAG = "OCR identifier, two readers agree (agreement is not proof)"
SINGLE_FLAG = "single OCR reading, not re-read"
SOURCE_DPI = 150          # frozen page images (page150_upright.png)
READ_DPI = 200            # the crop is resampled to this before the second read
PAD_PX = 4                # around the OCR line box, at SOURCE_DPI

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\"']+", re.I)
_CODE = re.compile(r"(?<![\w@.-])(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{3,}(?![\w@-])")
_TRAIL = ".,;:!?)]}'\""
# an amount is not a code: digits with a unit suffix, or digits after a currency symbol
_AMOUNT = re.compile(r"\d+(?:[.,]\d+)*\s?(?:bn|bns|mn|m|k|tn|t|bp|bps|pp|pc|x|%)", re.I)
_CURRENCY = "£$€¥"


def identifiers(text: str) -> list[tuple[str, str]]:
    """(kind, value) for emails, URLs and letter-digit codes in text, in order;
    a span inside an earlier match (a domain inside an email) is not counted again."""
    found: list[tuple[int, int, str, str]] = []
    for kind, rx in (("email", _EMAIL), ("url", _URL), ("code", _CODE)):
        for m in rx.finditer(text or ""):
            v = m.group(0).rstrip(_TRAIL)
            s, e = m.start(), m.start() + len(v)
            if len(v) < 4 or any(s < fe and e > fs for fs, fe, _, _ in found):
                continue
            if kind == "code" and (_AMOUNT.fullmatch(v) or (s > 0 and text[s - 1] in _CURRENCY)):
                continue
            found.append((s, e, kind, v))
    found.sort()
    out, seen = [], set()
    for _, _, kind, v in found:
        if (kind, v) not in seen:
            seen.add((kind, v))
            out.append((kind, v))
    return out


def _key(kind: str, v: str) -> str:
    v = re.sub(r"\s+", "", v)
    return v.casefold() if kind in ("email", "url") else v


def _find_line(lines: list[dict], kind: str, value: str) -> dict | None:
    want = _key(kind, value)
    for ln in lines:
        if want in _key(kind, ln["text"]):
            return ln
    return None


def _crop_box(box: list) -> list[int]:
    s = READ_DPI / SOURCE_DPI
    x0, y0, x1, y1 = (float(v) for v in box)
    return [int(max(0.0, x0 - PAD_PX) * s), int(max(0.0, y0 - PAD_PX) * s),
            int((x1 + PAD_PX) * s), int((y1 + PAD_PX) * s)]


def _targets(a: dict, pages) -> list[dict]:
    """Identifiers of one answer that sit on a cited OCR line."""
    cites = {c["citation"]: c for c in a["citation_details"]}
    ocr_cites = []
    for c in a["citation_details"]:
        if c["kind"] == "email_message" or c["part_id"] is None or c["page_physical"] is None:
            continue
        lines = pages.lines_for(c["part_id"], c["page_physical"])
        if lines:
            ocr_cites.append((c, lines))
    if not ocr_cites:
        return []
    out, seen = [], set()

    def add(kind, value, ask, claim_rec, cite_order):
        if (kind, value) in seen:
            return
        for c, lines in cite_order:
            ln = _find_line(lines, kind, value)
            if ln is not None:
                seen.add((kind, value))
                out.append({"kind": kind, "value": value, "ask": ask, "claim": claim_rec,
                            "citation": c, "line": ln})
                return

    for k in a["asks"]:
        for r in k["claims"]:
            cl = r["claim"]
            first = [(c, ln) for c, ln in ocr_cites if "citation" in cl and c["citation"] == cl["citation"]]
            rest = [(c, ln) for c, ln in ocr_cites if (c, ln) not in first]
            if "citation" in cl and cl["citation"] in cites and not first:
                continue                     # the claim's own source is not OCR text
            for kind, v in identifiers(cl["value"] if "value" in cl and cl["value"] else ""):
                add(kind, v, k, r, first + rest)
    for kind, v in identifiers(a["answer"] or ""):
        claim_rec, ask = None, None
        for k in a["asks"]:
            for r in k["claims"]:
                if any((kind, v) == x for x in identifiers(r["claim"]["value"] if "value" in r["claim"]
                                                           and r["claim"]["value"] else "")):
                    claim_rec, ask = r, k
        add(kind, v, ask, claim_rec, ocr_cites)
    return out


def apply(answers: list[dict], pages, reader) -> list[dict]:
    """Re-read OCR identifiers in place; returns the receipts. Never raises
    for a missing crop or a reader failure."""
    jobs, plan = [], []
    for a in answers:
        if a["status"] == "abstain":
            continue
        for t in _targets(a, pages):
            c, ln = t["citation"], t["line"]
            img = pages.image_for(c["part_id"], c["page_physical"])
            key = f"{a['qid']}:{len(plan)}"
            rec = {"qid": a["qid"], "ask_id": t["ask"]["ask_id"] if t["ask"] else None,
                   "identifier_kind": t["kind"], "identifier": t["value"],
                   "page_physical": c["page_physical"], "reading_a": ln["text"], "reading_b": None,
                   "crop_box": _crop_box(ln["box"]), "crop_dpi": READ_DPI, "source_image_dpi": SOURCE_DPI,
                   "seconds": None, "gpu_peak_mb": None, "outcome": None, "reason": None}
            plan.append((a, t, rec, key))
            if img is None:
                rec.update(outcome="not re-read", reason="no frozen page image for the crop")
                continue
            jobs.append({"key": key, "image": img, "box": [float(v) for v in ln["box"]], "pad_px": PAD_PX,
                         "scale": READ_DPI / SOURCE_DPI})
    results, failure = {}, None
    if jobs:
        try:
            results = reader(jobs)
        except Exception as exc:  # noqa: BLE001 - a failed second read never fails the run
            failure = f"{type(exc).__name__}: {str(exc)[:200]}"
    for a, t, rec, key in plan:
        if rec["outcome"] is None:
            res = results[key] if key in results else None
            if res is None or "error" in res:
                rec.update(outcome="not re-read",
                           reason=failure or (res["error"] if res and "error" in res else "reader returned nothing"))
            else:
                rec.update(reading_b=res["text"], seconds=res["seconds"],
                           gpu_peak_mb=res["gpu_peak_mb"] if "gpu_peak_mb" in res else None)
        _effect(a, t, rec)
    return [r for _, _, r, _ in plan]


def _effect(a: dict, t: dict, rec: dict) -> None:
    v, kind = t["value"], t["kind"]
    if rec["outcome"] == "not re-read":
        a["flags"].append(f"{SINGLE_FLAG}: {v} ({rec['reason']})")
        return
    b_vals = [x for k, x in identifiers(rec["reading_b"] or "") if k == kind]
    if any(_key(kind, x) == _key(kind, v) for x in b_vals):
        rec["outcome"] = "agree"
        a["flags"].append(f"{AGREE_FLAG}: {v}")
        return
    rec["outcome"] = "differ"
    shown_b = b_vals or [(rec["reading_b"] or "").strip() or "(empty reading)"]
    why = (f"two OCR readers differ on {kind} {v!r}: reading A (stage-1 OCR line) {rec['reading_a']!r}, "
           f"reading B (second reader, {READ_DPI} DPI crop) {rec['reading_b']!r}; neither is chosen")
    a["flags"].append(why)
    if "identifier_readings" not in a:
        a["identifier_readings"] = []
    a["identifier_readings"].append({"identifier_kind": kind, "reading_a_value": v, "reading_b_values": shown_b,
                                     "reading_a_line": rec["reading_a"], "reading_b_line": rec["reading_b"],
                                     "page_physical": rec["page_physical"], "reason": why})
    if t["claim"] is not None:
        t["claim"]["verified"] = False
        t["claim"]["problems"].append(why)
    if t["ask"] is not None and t["ask"]["status"] == "supported":
        t["ask"]["status"] = "partly"
        t["ask"]["problems"].append(why)
    if a["status"] == "answered":
        a["status"] = "partly"
    a["answer"] = (a["answer"] or "") + (
        f" Note: {v} was read differently by a second OCR reader as {', '.join(shown_b)}; "
        "both readings are shown and neither is chosen.")


def write_receipts(out_dir: str, recs: list[dict]) -> str:
    path = os.path.join(out_dir, "identifier_rereads.json")
    doc = {"rule": "Identifiers (email, URL, letter-digit code) on a cited OCR line are read again by a "
                   f"second reader on a crop of the frozen page image resampled from {SOURCE_DPI} to "
                   f"{READ_DPI} DPI. Same -> verified kept, flagged; different -> both shown, ask and "
                   "answer partly; no crop or reader failure -> flagged single reading.",
           "rereads": recs}
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    return path


# ---------------------------------------------------------------------------
# Real sources: frozen OCR runs and the local PaddleOCR-VL worker
# ---------------------------------------------------------------------------

class FrozenOcrPages:
    """OCR lines and page images of frozen extraction runs (read-only)."""

    def __init__(self, run_for_part: dict[str, str]):
        self.run_for_part = run_for_part

    def _page_dir(self, part_id, page):
        if part_id not in self.run_for_part:
            return None
        return os.path.join(self.run_for_part[part_id], "pages", f"p{int(page):03d}")

    def lines_for(self, part_id, page):
        d = self._page_dir(part_id, page)
        if d is None or not os.path.isfile(os.path.join(d, "words.json")):
            return None
        with open(os.path.join(d, "words.json"), encoding="utf-8") as fh:
            w = json.load(fh)
        if "source" not in w or w["source"] != "ocr" or "lines" not in w:
            return None
        return [{"text": ln["text"], "box": ln["box"]} for ln in w["lines"] if "box" in ln and ln["box"]]

    def image_for(self, part_id, page):
        d = self._page_dir(part_id, page)
        if d is None:
            return None
        p = os.path.join(d, "page150_upright.png")
        return p if os.path.isfile(p) else None


class WorkerReader:
    """Runs scripts/reread_worker.py in the extraction venv (PaddleOCR-VL, GPU),
    once for all jobs. Raises on any failure; apply() turns that into flags."""

    def __init__(self, project_root: str, timeout_s: float = 600.0, log=None):
        self.root = project_root
        self.timeout_s = timeout_s
        self.log = log or (lambda m: None)
        self.python = os.path.join(project_root, "work", ".venv", "Scripts", "python.exe")
        self.script = os.path.join(project_root, "scripts", "reread_worker.py")
        self.summary = None

    def __call__(self, jobs: list[dict]) -> dict:
        if not os.path.isfile(self.python):
            raise RuntimeError("extraction venv not found")
        t0 = time.perf_counter()
        p = subprocess.run([self.python, "-I", self.script], input=json.dumps(jobs), capture_output=True,
                           text=True, encoding="utf-8", timeout=self.timeout_s)
        if p.returncode != 0:
            raise RuntimeError(f"reread worker exit {p.returncode}: {p.stderr.strip()[-300:]}")
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.summary = {"wall_seconds": round(time.perf_counter() - t0, 2), "load_seconds": out["load_seconds"],
                        "gpu_peak_mb": out["gpu_peak_mb"], "model": out["model"], "prompt": out["prompt"]}
        self.log(f"identifier re-read: {len(jobs)} crop(s), {self.summary}")
        return out["results"]
