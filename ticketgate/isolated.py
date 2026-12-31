"""Parse released attachment bytes in a separate process with a deadline.

Task 7: AMBER ("not sure") PDFs are now read, so a deliberately malformed
file could target the parser while its text is extracted. The PDF screen
already parses every PDF this way (`pdf_screen.run_isolated`). The steps
after release do the same, for every PDF, GREEN or AMBER:

- the text-layer document model (`scripts/build_index.py`);
- the scanned-page check (`scripts/answer_ticket.py`);
- the page images for the pack (`ticketgate/pack.py`).

A timeout, a crash or an exception raises `IsolatedFailure`. The callers
record the part as not read, with the reason. They never crash, and never
silently skip it.
"""

from __future__ import annotations

import os

from ticketgate.pdf_screen import run_isolated

ENV_DEADLINE = "PDF_EXTRACT_DEADLINE_SECONDS"
DEFAULT_DEADLINE_S = 600.0


class IsolatedFailure(RuntimeError):
    def __init__(self, what: str, status: str, detail: str):
        super().__init__(f"{what}: {status}: {detail}")
        self.what, self.status, self.detail = what, status, detail


def deadline_s() -> float:
    raw = os.environ[ENV_DEADLINE] if ENV_DEADLINE in os.environ else ""
    try:
        v = float(raw) if raw else DEFAULT_DEADLINE_S
    except ValueError:
        v = DEFAULT_DEADLINE_S
    return v if v > 0 else DEFAULT_DEADLINE_S


def call(fn, args: tuple, what: str, timeout_s: float | None = None):
    status, payload = run_isolated(fn, args, timeout_s if timeout_s is not None else deadline_s())
    if status != "ok":
        raise IsolatedFailure(what, status, str(payload)[:500])
    return payload


# --- the work done inside the worker (top-level so spawn can pickle it) -------------

def _native_document(data: bytes, tables=None):
    from ticketgate import adapters as A
    return A.NativeTextAdapter().build(data, tables)


def _pages_needing_ocr(data: bytes, min_chars: int) -> dict:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    pages = []
    try:
        for i in range(len(doc)):
            pg = doc[i]
            chars = sum(1 for ch in pg.get_textpage().get_text_range() if not ch.isspace())
            imgs = len(list(pg.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE], max_depth=4)))
            if chars < min_chars and imgs > 0:
                pages.append(i + 1)
        return {"n_pages": len(doc), "pages_needing_ocr": pages}
    finally:
        doc.close()


def _colour_name(rgb: tuple) -> str:
    import colorsys
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    h *= 360
    if s < (0.03 if v > 0.9 else 0.12):
        return "white" if v > 0.9 else "black" if v < 0.2 else "grey"
    pale = v > 0.9 and s < 0.25
    if pale and h < 25:
        return "pale pink"
    if not pale and 10 <= h < 42 and v < 0.7:
        return "brown"
    name = next(n for top, n in ((15, "red"), (42, "orange"), (68, "yellow"), (165, "green"), (195, "teal"),
                                 (255, "blue"), (335, "purple"), (347, "pink"), (361, "red")) if h < top)
    return ("pale " if pale else "dark " if v < 0.45 else "light " if s < 0.4 else "") + name


def _flat_colours(data: bytes, pages: list[int]) -> dict[int, list[str]]:
    """The colours of the pages that show only areas of one even colour each, the largest first; no entry for a photo."""
    import numpy as np
    import pypdfium2 as pdfium
    doc, out = pdfium.PdfDocument(data), {}
    try:
        for p in pages:
            a = doc[p - 1].render(scale=0.5, rev_byteorder=True).to_numpy()[..., :3].reshape(-1, 3)
            rgb, n = np.unique(a, axis=0, return_counts=True)
            big = [i for i in np.argsort(-n) if n[i] >= 0.03 * len(a)]
            names = [_colour_name(tuple(int(c) for c in rgb[i])) for i in big if rgb[i].min() < 250]      # without the paper
            if names and sum(n[i] for i in big) >= 0.9 * len(a):
                out[p] = list(dict.fromkeys(names))
        return out
    finally:
        doc.close()


# --- what the pipeline calls --------------------------------------------------------

def native_document(data: bytes, tables=None, timeout_s: float | None = None):
    return call(_native_document, (data, tables), "text-layer extraction", timeout_s)


def pages_needing_ocr(data: bytes, min_chars: int, timeout_s: float | None = None) -> dict:
    return call(_pages_needing_ocr, (data, min_chars), "scanned-page check", timeout_s)


def flat_colours(data: bytes, pages: list[int], timeout_s: float | None = None) -> dict[int, list[str]]:
    return call(_flat_colours, (data, pages), "colours of picture pages", timeout_s)


def render_pages(data: bytes, pages: list[int], out_dir: str, prefix: str, dpi: int,
                 timeout_s: float | None = None) -> dict[int, str]:
    from ticketgate import pack
    return call(pack.render_pdf_pages, (data, pages, out_dir, prefix, dpi), "page images", timeout_s)
