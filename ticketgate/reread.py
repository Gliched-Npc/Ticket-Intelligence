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

import base64
import json
import os
import re
import struct
import subprocess
import time
import zlib

from ticketgate import docmodel as D

AGREE_FLAG = "OCR identifier, two readers agree (agreement is not proof)"
SINGLE_FLAG = "single OCR reading, not re-read"
SOURCE_DPI = 150          # frozen page images (page150_upright.png)
READ_DPI = 300            # crop DPI for the second read (PDF or resampled image)
PAD_PX = 10               # around the OCR line box, at SOURCE_DPI (>= 8 px)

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


def _confusable_key(kind: str, v: str) -> str:
    """Confusable-normalized key (handles OCR q/g, l/I/1, o/O/0) as a
    fallback for finding the OCR line an identifier came from."""
    if hasattr(D, "search_norm_ocr"):
        n = D.search_norm_ocr(v)
    else:
        n = re.sub(r"(?<=[^\W\d_])q(?=[^\W\d_])", "g", D.search_norm(v))
    return _key(kind, n)


def _find_line(lines: list[dict], kind: str, value: str) -> dict | None:
    want = _key(kind, value)
    for ln in lines:
        if want in _key(kind, ln["text"]):
            return ln
    want_conf = _confusable_key(kind, value)
    for ln in lines:
        if want_conf in _confusable_key(kind, ln["text"]):
            return ln
    return None


def _crop_box(box: list) -> list[int]:
    s = READ_DPI / SOURCE_DPI
    x0, y0, x1, y1 = (float(v) for v in box)
    return [int(max(0.0, x0 - PAD_PX) * s), int(max(0.0, y0 - PAD_PX) * s),
            int((x1 + PAD_PX) * s), int((y1 + PAD_PX) * s)]


def _png_bytes(width: int, height: int, rgb: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def _transpose_code(transpose) -> int:
    if transpose in (90, "ROTATE_90", "90"):
        return 90
    if transpose in (180, "ROTATE_180", "180"):
        return 180
    if transpose in (270, "ROTATE_270", "270"):
        return 270
    return 0


def _render_pdf_crop_b64(pdf_bytes: bytes, page_physical: int, box: list,
                         pad_px: int, source_dpi: int, read_dpi: int,
                         transpose=None) -> str | None:
    """Render an identifier crop directly from PDF bytes at read_dpi."""
    try:
        import numpy as np
        import pypdfium2 as pdfium
    except ImportError:
        return None
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        if not (1 <= page_physical <= len(doc)):
            return None
        bm = doc[page_physical - 1].render(scale=read_dpi / 72, rev_byteorder=True)
        w_raw, h_raw = bm.width, bm.height
        buf = bytes(bm.buffer)
        n = len(buf) // (w_raw * h_raw) if w_raw and h_raw else 3
        stride = bm.stride
        arr = np.frombuffer(buf, dtype=np.uint8).reshape(h_raw, stride)[:, :w_raw * n].reshape(h_raw, w_raw, n)[:, :, :3]
        s = read_dpi / source_dpi
        x0, y0, x1, y1 = (float(v) * s for v in box)
        rot = _transpose_code(transpose)
        if rot == 90:
            rx0, rx1 = w_raw - y1, w_raw - y0
            ry0, ry1 = x0, x1
        elif rot == 180:
            rx0, rx1 = w_raw - x1, w_raw - x0
            ry0, ry1 = h_raw - y1, h_raw - y0
        elif rot == 270:
            rx0, rx1 = y0, y1
            ry0, ry1 = h_raw - x1, h_raw - x0
        else:
            rx0, rx1, ry0, ry1 = x0, x1, y0, y1
        pad = pad_px * s
        cx0 = max(0, int(rx0 - pad))
        cy0 = max(0, int(ry0 - pad))
        cx1 = min(w_raw, int(rx1 + pad))
        cy1 = min(h_raw, int(ry1 + pad))
        if cx1 <= cx0 or cy1 <= cy0:
            return None
        crop = arr[cy0:cy1, cx0:cx1]
        if rot == 90:
            crop = np.rot90(crop, 1)
        elif rot == 180:
            crop = np.rot90(crop, 2)
        elif rot == 270:
            crop = np.rot90(crop, 3)
        ch, cw = crop.shape[:2]
        png = _png_bytes(cw, ch, np.ascontiguousarray(crop).tobytes())
        return base64.b64encode(png).decode("ascii")
    except Exception:  # noqa: BLE001 - fall back to frozen page image on render error
        return None
    finally:
        doc.close()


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


def apply(answers: list[dict], pages, reader, *, pdf_bytes_fn=None, page_image_fn=None,
          tiebreaker_fn=None, cited_texts_fn=None) -> list[dict]:
    """Re-read OCR identifiers in place; returns the receipts. Never raises
    for a missing crop or a reader failure."""
    jobs, plan = [], []
    pdf_cache: dict[str, bytes | None] = {}
    for a in answers:
        if a["status"] == "abstain":
            continue
        targets = _targets(a, pages)
        seen_target_keys = {(_key(t["kind"], t["value"]), t["kind"]) for t in targets}
        for t in targets:
            c, ln = t["citation"], t["line"]
            pid, pg = c["part_id"], c["page_physical"]
            key = f"{a['qid']}:{len(plan)}"
            box = [float(v) for v in ln["box"]]
            rec = {"qid": a["qid"], "ask_id": t["ask"]["ask_id"] if t["ask"] else None,
                   "identifier_kind": t["kind"], "identifier": t["value"],
                   "page_physical": pg, "reading_a": ln["text"], "reading_b": None,
                   "crop_box": _crop_box(ln["box"]), "crop_dpi": READ_DPI, "source_image_dpi": SOURCE_DPI,
                   "crop_source": "page150_upright",
                   "seconds": None, "gpu_peak_mb": None, "outcome": None, "reason": None}
            job = None
            # 1. Optional custom page_image_fn
            if page_image_fn is not None:
                try:
                    custom = page_image_fn(pid, pg)
                except Exception:  # noqa: BLE001 - fall back to PDF / frozen image
                    custom = None
                if isinstance(custom, str):
                    job = {"key": key, "image": custom, "box": box, "pad_px": PAD_PX,
                           "scale": READ_DPI / SOURCE_DPI}
                    rec["crop_source"] = "page_image_fn"
                elif isinstance(custom, dict) and "image" in custom:
                    src_dpi = float(custom["dpi"]) if "dpi" in custom and custom["dpi"] else SOURCE_DPI
                    ratio = src_dpi / SOURCE_DPI
                    job = {"key": key, "image": custom["image"],
                           "box": [v * ratio for v in box], "pad_px": int(round(PAD_PX * ratio)),
                           "scale": READ_DPI / src_dpi}
                    rec["source_image_dpi"] = int(src_dpi)
                    rec["crop_source"] = "page_image_fn"
            # 2. Optional direct PDF render at READ_DPI (300 DPI)
            if job is None and pdf_bytes_fn is not None and pid is not None and pg is not None:
                if pid not in pdf_cache:
                    try:
                        pdf_cache[pid] = pdf_bytes_fn(pid)
                    except Exception:  # noqa: BLE001 - fall back to frozen image
                        pdf_cache[pid] = None
                pdf_data = pdf_cache[pid]
                if pdf_data is not None:
                    rot = pages.orientation_for(pid, pg) if hasattr(pages, "orientation_for") else None
                    b64 = _render_pdf_crop_b64(pdf_data, int(pg), box, PAD_PX, SOURCE_DPI, READ_DPI, rot)
                    if b64 is not None:
                        job = {"key": key, "crop_png_b64": b64, "box": box, "pad_px": PAD_PX,
                               "scale": READ_DPI / SOURCE_DPI}
                        rec["source_image_dpi"] = READ_DPI
                        rec["crop_source"] = "pdf"
            # 3. Default fallback: frozen page150_upright.png
            if job is None:
                img = pages.image_for(pid, pg)
                if img is None:
                    rec.update(outcome="not re-read", reason="no frozen page image for the crop")
                    plan.append((a, t, rec, key, None))
                    continue
                job = {"key": key, "image": img, "box": box, "pad_px": PAD_PX, "scale": READ_DPI / SOURCE_DPI}
            plan.append((a, t, rec, key, job))
            jobs.append(job)

        # Optional verbatim identifier check against cited chunk text (closes non-OCR or confusable drift)
        if cited_texts_fn is not None:
            try:
                ctexts = cited_texts_fn(a) or []
            except Exception:  # noqa: BLE001
                ctexts = []
            if ctexts:
                for kind, v in identifiers(a["answer"] or ""):
                    if (_key(kind, v), kind) in seen_target_keys:
                        continue
                    want = _key(kind, v)
                    if not any(want in _key(kind, txt) for txt in ctexts):
                        why = f"identifier {kind} {v!r} in answer does not appear verbatim in cited chunk text"
                        a["flags"].append(why)
                        for k_ask in a["asks"]:
                            for r in k_ask["claims"]:
                                cl_v = r["claim"]["value"] if "value" in r["claim"] and r["claim"]["value"] else ""
                                if want in _key(kind, cl_v) or want in _key(kind, r["claim"]["text"]):
                                    r["verified"] = False
                                    r["problems"].append(why)
                                    if k_ask["status"] == "supported":
                                        k_ask["status"] = "partly"
                                        k_ask["problems"].append(why)
                        if a["status"] == "answered":
                            a["status"] = "partly"
                        _sync_unsupported_asks(a)

    results, failure = {}, None
    if jobs:
        try:
            results = reader(jobs)
        except Exception as exc:  # noqa: BLE001 - a failed second read never fails the run
            failure = f"{type(exc).__name__}: {str(exc)[:200]}"
    by_ans: dict[int, tuple[dict, bool]] = {}
    for a, t, rec, key, job in plan:
        if rec["outcome"] is None:
            res = results[key] if key in results else None
            if res is None or "error" in res:
                rec.update(outcome="not re-read",
                           reason=failure or (res["error"] if res and "error" in res else "reader returned nothing"))
            else:
                rec.update(reading_b=res["text"], seconds=res["seconds"],
                           gpu_peak_mb=res["gpu_peak_mb"] if "gpu_peak_mb" in res else None)
        downgraded = _effect(a, t, rec, job=job, tiebreaker_fn=tiebreaker_fn)
        aid = id(a)
        prev = by_ans[aid][1] if aid in by_ans else False
        by_ans[aid] = (a, prev or downgraded)
    for a, downgraded in by_ans.values():
        if downgraded:
            _sync_unsupported_asks(a)
    return [r for _, _, r, _, _ in plan]


def _sync_unsupported_asks(a: dict) -> None:
    if "asks" not in a or not isinstance(a["asks"], list):
        return
    had_ua = "unsupported_asks" in a
    ua = [{"ask_id": k["ask_id"], "ask": k["ask"] if "ask" in k else k["ask_id"], "status": k["status"]}
          for k in a["asks"] if k["status"] != "supported"]
    if had_ua:
        a["unsupported_asks"] = ua
    if a["answer"] and ua and a["status"] != "abstain" and (
            had_ua or "\n\nNot supported by the cited evidence:" in a["answer"]):
        base = re.sub(r"\n\nNot supported by the cited evidence:.*$", "", a["answer"], flags=re.S)
        a["answer"] = base + "\n\nNot supported by the cited evidence: " + "; ".join(
            f"{k['ask_id']} {k['ask']}" + (" (only partly)" if k["status"] == "partly" else "")
            for k in ua) + "."


def _run_tiebreaker(tiebreaker_fn, t: dict, rec: dict, job: dict | None) -> tuple[str | None, str | None, str | None]:
    payload = {
        "qid": rec["qid"],
        "kind": t["kind"],
        "identifier": t["value"],
        "reading_a": rec["reading_a"],
        "reading_b": rec["reading_b"],
        "page_physical": rec["page_physical"],
        "crop_box": rec["crop_box"],
        "crop_dpi": rec["crop_dpi"],
    }
    if job is not None:
        for k in ("image", "crop_png_b64", "box", "pad_px", "scale"):
            if k in job:
                payload[k] = job[k]
        if "crop_png_b64" in job and job["crop_png_b64"]:
            payload["crop_bytes"] = base64.b64decode(job["crop_png_b64"])
        elif "image" in job and isinstance(job["image"], str) and os.path.isfile(job["image"]) and "box" in job:
            try:
                from PIL import Image
                with Image.open(job["image"]) as im:
                    rgb = im.convert("RGB")
                    x0, y0, x1, y1 = (float(v) for v in job["box"])
                    pad = float(job["pad_px"]) if "pad_px" in job else float(PAD_PX)
                    cx0 = max(0, int(x0 - pad))
                    cy0 = max(0, int(y0 - pad))
                    cx1 = min(rgb.width, int(x1 + pad))
                    cy1 = min(rgb.height, int(y1 + pad))
                    if cx1 > cx0 and cy1 > cy0:
                        crop = rgb.crop((cx0, cy0, cx1, cy1))
                        sc = float(job["scale"]) if "scale" in job else 1.0
                        if sc > 1.01:
                            crop = crop.resize((max(1, int(round(crop.width * sc))),
                                                max(1, int(round(crop.height * sc)))), Image.Resampling.LANCZOS)
                        payload["crop_bytes"] = _png_bytes(crop.width, crop.height, crop.tobytes())
            except Exception:  # noqa: BLE001 - fall back to image path
                pass
    try:
        out = tiebreaker_fn(payload)
    except Exception as exc:  # noqa: BLE001
        return None, None, f"{type(exc).__name__}: {str(exc)[:200]}"
    if isinstance(out, str):
        return out, None, None
    if isinstance(out, dict):
        if "error" in out and out["error"]:
            return None, None, str(out["error"])[:200]
        txt = out["text"] if "text" in out else None
        mdl = out["model"] if "model" in out else None
        return txt, mdl, None
    return None, None, "tiebreaker returned nothing"


def _effect(a: dict, t: dict, rec: dict, *, job: dict | None = None, tiebreaker_fn=None) -> bool:
    """Apply re-read outcome to answer/ask/claim. Returns True if an ask was downgraded."""
    v, kind = t["value"], t["kind"]
    if rec["outcome"] == "not re-read":
        a["flags"].append(f"{SINGLE_FLAG}: {v} ({rec['reason']})")
        return False
    a_vals = [x for k, x in identifiers(rec["reading_a"] or "") if k == kind]
    b_vals = [x for k, x in identifiers(rec["reading_b"] or "") if k == kind]
    a_matches_v = any(_key(kind, x) == _key(kind, v) for x in a_vals)
    b_matches_v = any(_key(kind, x) == _key(kind, v) for x in b_vals)
    if a_matches_v and b_matches_v:
        rec["outcome"] = "agree"
        a["flags"].append(f"{AGREE_FLAG}: {v}")
        return False

    # Stage-1 and Stage-2 (or answer identifier vs Stage-1) disagree: try optional tiebreaker
    tb_note = ""
    if tiebreaker_fn is not None:
        tb_text, tb_model, tb_err = _run_tiebreaker(tiebreaker_fn, t, rec, job)
        rec["reading_c"] = tb_text
        if tb_model:
            rec["tiebreaker_model"] = tb_model
        if tb_err:
            rec["tiebreaker_error"] = tb_err
            tb_note = f"; tiebreaker failed ({tb_err})"
        elif tb_text is not None:
            c_vals = [x for k, x in identifiers(tb_text) if k == kind]
            c_matches_v = any(_key(kind, x) == _key(kind, v) for x in c_vals)
            c_matches_b = any(_key(kind, x) == _key(kind, y) for x in c_vals for y in b_vals)
            if c_matches_v and a_matches_v:
                rec["outcome"] = "agree_tiebreak"
                a["flags"].append(f"OCR identifier, 2-of-3 readers agree (Stage-1 + tiebreaker): {v}")
                return False
            if c_matches_v and b_matches_v and not a_matches_v:
                rec["outcome"] = "agree_tiebreak"
                a["flags"].append(
                    f"OCR identifier, 2-of-3 readers agree (Stage-2 + tiebreaker): {v} "
                    f"(Stage-1 OCR read {', '.join(a_vals) or rec['reading_a']!r})"
                )
                return False
            if c_matches_b and b_vals:
                ans_norm = re.sub(r"\s+", "", (a["answer"] or "").lower())
                v_norm = _key(kind, v)
                b_in_ans = any(_key(kind, y) in ans_norm for y in b_vals)
                if t["claim"] is not None and b_in_ans and v_norm not in ans_norm:
                    rec["outcome"] = "agree_tiebreak"
                    chosen = next((y for y in b_vals if _key(kind, y) in ans_norm), b_vals[0])
                    a["flags"].append(
                        f"OCR identifier, 2-of-3 readers agree (Stage-2 + tiebreaker): {chosen} "
                        f"(overriding Stage-1 OCR typo {v!r})"
                    )
                    return False
                # The model copied the Stage-1 typo (the only text it saw) and the two other
                # readers agree on one value: the majority value replaces it in the answer and
                # claim; the source quote and reading A are kept as read.
                chosen = next(y for y in b_vals if any(_key(kind, x) == _key(kind, y) for x in c_vals))
                if not c_matches_v and v_norm in ans_norm and b_in_ans:
                    # The answer already gives the majority value and mentions the Stage-1 reading
                    # itself (e.g. "X (spelled Y in the source)"): its wording is left as written.
                    rec["outcome"] = "agree_tiebreak"
                    a["flags"].append(
                        f"OCR identifier, 2-of-3 readers agree (Stage-2 + tiebreaker): {chosen}; the answer "
                        f"also quotes the Stage-1 OCR reading {v!r}")
                    return False
                if not c_matches_v and v_norm in ans_norm:
                    typo = re.compile(re.escape(v), re.I)
                    a["answer"] = typo.sub(chosen, a["answer"])
                    if t["claim"] is not None:
                        cl = t["claim"]["claim"]
                        cl["text"] = typo.sub(chosen, cl["text"])
                        if "value" in cl and cl["value"]:
                            cl["value"] = typo.sub(chosen, cl["value"])
                    rec["outcome"] = "agree_tiebreak"
                    rec["corrected_to"] = chosen
                    a["flags"].append(
                        f"OCR identifier corrected by 2-of-3 readers (Stage-2 + tiebreaker): {v!r} -> "
                        f"{chosen!r}; the Stage-1 OCR line read {rec['reading_a']!r}")
                    return False
                tb_note = f"; tiebreaker agreed with reading B ({', '.join(c_vals)})"
            else:
                tb_note = f"; tiebreaker read {tb_text!r}"

    rec["outcome"] = "differ"
    shown_b = b_vals or [(rec["reading_b"] or "").strip() or "(empty reading)"]
    why = (f"two OCR readers differ on {kind} {v!r}: reading A (stage-1 OCR line) {rec['reading_a']!r}, "
           f"reading B (second reader, {READ_DPI} DPI crop) {rec['reading_b']!r}{tb_note}; neither is chosen")
    a["flags"].append(why)
    if "identifier_readings" not in a:
        a["identifier_readings"] = []
    a["identifier_readings"].append({"identifier_kind": kind, "reading_a_value": v, "reading_b_values": shown_b,
                                     "reading_a_line": rec["reading_a"], "reading_b_line": rec["reading_b"],
                                     "reading_c_line": rec["reading_c"] if "reading_c" in rec else None,
                                     "page_physical": rec["page_physical"], "reason": why})
    if t["claim"] is not None:
        t["claim"]["verified"] = False
        t["claim"]["problems"].append(why)
    ask_downgraded = False
    if t["ask"] is not None and t["ask"]["status"] == "supported":
        t["ask"]["status"] = "partly"
        t["ask"]["problems"].append(why)
        ask_downgraded = True
    if a["status"] == "answered":
        a["status"] = "partly"
    a["answer"] = (a["answer"] or "") + (
        f" Note: {v} was read differently by a second OCR reader as {', '.join(shown_b)}; "
        "both readings are shown and neither is chosen.")
    return ask_downgraded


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

    def orientation_for(self, part_id, page):
        d = self._page_dir(part_id, page)
        if d is None:
            return None
        rp = os.path.join(d, "result.json")
        if not os.path.isfile(rp):
            return None
        try:
            with open(rp, encoding="utf-8") as fh:
                res = json.load(fh)
            if "ocr" in res and isinstance(res["ocr"], dict) and "orientation" in res["ocr"]:
                ori = res["ocr"]["orientation"]
                if isinstance(ori, dict) and "applied_transpose" in ori:
                    return ori["applied_transpose"]
        except (OSError, ValueError):
            return None
        return None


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
