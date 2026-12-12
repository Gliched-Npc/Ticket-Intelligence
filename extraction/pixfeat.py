"""Cheap pixel-based page features, shared by page selection (s2) and the
per-output checks (s4). No OCR, no model: connected components + geometry.

Features are computed on a separate render at FEAT_DPI=300 with anti-aliasing
OFF (at 150 DPI anti-aliased, the thin letters of this font touch and whole
words become one component). Thresholds below are written for 150 DPI and
scaled by S = FEAT_DPI/150. Model inputs are unaffected (150 DPI, AA on).
"""
from __future__ import annotations
import numpy as np
import cv2

FEAT_DPI = 300
S = FEAT_DPI // 150

INK = 160          # gray < INK counts as ink (light table shading is excluded)
CH_MIN, CH_MAX = 5 * S, 40 * S    # glyph component height range (px @150dpi = ~2.4-19 pt)
CW_MAX_RATIO = 2.0         # glyph width <= 2.0 * height
LINE_MIN = 120 * S            # a straight rule must be >= 120 px long (0.8 in)


def binarize(gray: np.ndarray) -> np.ndarray:
    return (gray < INK).astype(np.uint8)


def components(bw: np.ndarray):
    n, lab, st, cen = cv2.connectedComponentsWithStats(bw, connectivity=8)
    return n, lab, st[1:], cen[1:]


def glyph_mask_and_boxes(bw: np.ndarray):
    _, lab, st, _ = components(bw)
    x, y, w, h, a = st.T
    is_glyph = (h >= CH_MIN) & (h <= CH_MAX) & (w <= CW_MAX_RATIO * h) & (w >= 1)
    # punctuation-sized bits (commas, periods, dots of i) kept separately
    is_small = (h < CH_MIN) & (w < CH_MIN) & (a >= 2)
    keep = np.zeros(len(st) + 1, bool)
    keep[1:] = is_glyph
    gmask = keep[lab].astype(np.uint8)
    return gmask, st[is_glyph], st[is_small]


def rule_lines(bw: np.ndarray):
    """Long thin horizontal / vertical strokes via morphological opening."""
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (LINE_MIN, 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, LINE_MIN))
    hl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
    vl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
    return hl, vl


def count_lines(mask: np.ndarray, axis: int) -> int:
    """Number of distinct rule lines (merging strokes within 4 px)."""
    prof = mask.any(axis=axis).astype(np.int8)
    if axis == 1:   # horizontal lines -> rows present
        pass
    runs = np.diff(np.concatenate([[0], prof, [0]]))
    starts = np.flatnonzero(runs == 1)
    ends = np.flatnonzero(runs == -1)
    # merge runs closer than 4 px
    n = 0
    last_end = -100
    for s, e in zip(starts, ends):
        if s - last_end > 4 * S:
            n += 1
        last_end = e
    return n


def orientation_score(gmask: np.ndarray) -> tuple[float, float, float]:
    """Smear glyphs horizontally and vertically; text lines become long blobs
    along their reading direction. Returns (horizontal_area, vertical_area,
    vertical share)."""
    k = 9 * S
    hs = cv2.morphologyEx(gmask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)))
    vs = cv2.morphologyEx(gmask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)))
    def elongated_area(m, vertical):
        _, _, st, _ = components(m)
        if len(st) == 0:
            return 0.0
        w, h, a = st[:, 2], st[:, 3], st[:, 4]
        sel = (h > 4 * w) if vertical else (w > 4 * h)
        sel &= np.maximum(w, h) >= 60 * S   # a run of several glyphs
        return float(a[sel].sum())
    ha = elongated_area(hs, False)
    va = elongated_area(vs, True)
    return ha, va, va / (ha + va) if (ha + va) else 0.0


def _tokens(gmask: np.ndarray, boxes: np.ndarray, vertical: bool):
    """Group glyphs into words: smear the glyph mask along the reading
    direction by a few pixels (bridges letter gaps, not word spaces), label the
    smeared blobs, and assign each glyph to the blob under its centre.
    Coordinates are returned with the reading direction along x."""
    if len(boxes) == 0:
        return [], np.zeros((0, 4))
    k = 4 * S + 1   # measured: letter gaps 2-8 px, word spaces >= 10 px @300dpi
    ker = cv2.getStructuringElement(cv2.MORPH_RECT, (1, k) if vertical else (k, 1))
    sm = cv2.morphologyEx(gmask, cv2.MORPH_CLOSE, ker)
    _, lab, _, _ = components(sm)
    b = boxes[:, :4].astype(int)
    # label of the smeared blob that covers the glyph's own ink (a glyph's
    # centre pixel can be background, e.g. the hole of 'o' or '0')
    word = np.empty(len(b), np.int64)
    for i, (x, y, w, h) in enumerate(b):
        win = lab[y:y + h, x:x + w][gmask[y:y + h, x:x + w] > 0]
        word[i] = np.bincount(win).argmax() if win.size else 0
    bb = b.astype(float)
    if vertical:  # reading direction along y -> swap so it is along x
        bb = bb[:, [1, 0, 3, 2]]
    groups = {}
    for i, wd in enumerate(word):
        groups.setdefault(int(wd) if wd else -1 - i, []).append(i)
    return [bb[g] for g in groups.values()], bb


def numeric_tokens(gmask, boxes, vertical=False):
    """A word is 'numeric-looking' when every glyph has the same top and
    bottom (+-15% of height), near-equal heights, is narrower than tall, and
    is at least 0.88x the row's 75th-percentile glyph height (digits are cap
    height; x-height-only words are not). Words with ascenders/descenders fail
    the top/bottom test.
    Known biases: ALL-CAPS words and lone capitals pass; digits that touch
    (bold) merge into one wide component and are dropped."""
    toks, allb = _tokens(gmask, boxes, vertical)
    out = []
    if not len(allb):
        return out
    acy = allb[:, 1] + allb[:, 3] / 2
    for t in toks:
        x, y, w, h = t.T
        H = h.max()
        if H < 7 * S:
            continue
        band = (acy >= y.min()) & (acy <= (y + h).max())
        row_h = np.percentile(allb[band, 3], 75) if band.any() else H
        if h.min() < 0.88 * row_h:
            continue
        top_ok = np.ptp(y) <= 0.15 * H
        bot_ok = np.ptp(y + h) <= 0.15 * H
        h_ok = h.min() >= 0.85 * H
        w_ok = (w <= 0.9 * H).all()
        if top_ok and bot_ok and h_ok and w_ok:
            out.append(t)
    return out


def page_features(gray: np.ndarray, vertical_hint: bool | None = None) -> dict:
    bw = binarize(gray)
    H, W = bw.shape
    gmask, gboxes, small = glyph_mask_and_boxes(bw)
    hl, vl = rule_lines(bw)
    ha, va, vshare = orientation_score(gmask)
    vertical = vshare > 0.5 if vertical_hint is None else vertical_hint
    ntoks = numeric_tokens(gmask, gboxes, vertical)
    digit_est = int(sum(len(t) for t in ntoks))
    # non-text graphic ink: ink that is neither glyph nor rule line nor punctuation
    other = bw.copy()
    other[gmask > 0] = 0
    other[(hl > 0) | (vl > 0)] = 0
    # drop tiny specks
    _, lab, st, _ = components(other)
    big = np.zeros(len(st) + 1, bool)
    big[1:] = st[:, 4] >= 400 * S * S if len(st) else np.zeros(0, bool)
    graphic_px = int(big[lab].sum()) if len(st) else 0
    # table geometry estimate: numeric-token right edges clustered into columns,
    # numeric-token line centres clustered into rows
    if ntoks:
        right = np.array([t[:, 0].max() + t[:, 2][t[:, 0].argmax()] for t in ntoks])
        cyl = np.array([np.mean(t[:, 1] + t[:, 3] / 2) for t in ntoks])
        cols = _cluster_count(right, 12 * S, min_members=3)
        rows = _cluster_count(cyl, 6 * S, min_members=2)
    else:
        cols = rows = 0
    return {
        "ink_frac": float(bw.mean()),
        "glyphs": int(len(gboxes)),
        "glyph_frac": float(gmask.mean()),
        "hrules": count_lines(hl, 1),
        "vrules": count_lines(vl, 0),
        "text_h_area": ha, "text_v_area": va, "vertical_share": round(vshare, 4),
        "numeric_tokens": len(ntoks),
        "digit_est": digit_est,
        "graphic_frac": graphic_px / (H * W),
        "est_numeric_cols": cols,
        "est_numeric_rows": rows,
    }


def _cluster_count(vals, tol, min_members=1):
    v = np.sort(np.asarray(vals, float))
    if len(v) == 0:
        return 0
    groups, cur = [], [v[0]]
    for a in v[1:]:
        if a - cur[-1] <= tol:
            cur.append(a)
        else:
            groups.append(cur); cur = [a]
    groups.append(cur)
    return sum(1 for g in groups if len(g) >= min_members)
