"""What the small signs (icons) on the events of a time line or in the rows of a table mean, by the key the document prints: two or more signs on one page,
each with a heading beside it. The key may stand on another page, so this runs once all pages are read.
Geometry and pixels only: no model, nothing sent anywhere. A sign that does not clearly look like one of the key has no meaning.
  python signs.py RUN: adds "signs" to the time lines and "table_signs" to the pages with tables in visual.json, once per run."""
import pathlib, sys
import cv2
import numpy as np

SIDE = 32          # px, the size at which two signs are compared
STEP = 8           # a colour this far from the ground is part of a sign; pale tiles differ little from white
ALIKE = 0.7        # the least likeness (1 = the same picture)
CLEAR = 0.25       # and at least this much more like it than like any other sign of the key


def pieces(img, box):
    """The boxes of the drawings inside box: what stands out from its ground."""
    x0, y0, x1, y1 = box
    part = img[y0:y1, x0:x1]
    ground = np.median(np.concatenate([part[0], part[-1], part[:, 0], part[:, -1]]), axis=0)      # its edge: a sign may fill most of the box
    ink = (np.abs(part.astype(np.int16) - ground).max(axis=2) > STEP).astype(np.uint8)
    _, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    return [(x0 + int(x), y0 + int(y), x0 + int(x + w), y0 + int(y + h)) for x, y, w, h, _ in st[1:]]


def look(img, box):
    x0, y0, x1, y1 = box
    return cv2.resize(img[y0:y1, x0:x1], (SIDE, SIDE), interpolation=cv2.INTER_AREA).astype(np.float32)


def alike(a, b):
    """How alike two signs are: their colours, and the pattern of light and dark."""
    colour = 1 - float(np.abs(a - b).mean()) / 64
    p, q = (cv2.GaussianBlur(x.mean(axis=2), (3, 3), 0) for x in (a, b))
    p, q = p - p.mean(), q - q.mean()
    size = float(np.sqrt((p * p).sum() * (q * q).sum()))
    return min(colour, float((p * q).sum()) / size if size else 0.0)


def meaning(sign, key):
    """The name in the key, or None when no sign of it, or more than one, looks like this."""
    best = sorted(((alike(sign, k), name) for name, k in key), reverse=True)
    return best[0][1] if best and best[0][0] >= ALIKE and (len(best) < 2 or best[0][0] - best[1][0] >= CLEAR) else None


def page_key(img, layout, lines):
    """[(name, sign)] when the page prints a key: two or more small pictures without words, each with a heading of its own beside it."""
    H, W = img.shape[:2]

    def inside(l, b):
        return b[0] <= (l["box"][0] + l["box"][2]) / 2 <= b[2] and b[1] <= (l["box"][1] + l["box"][3]) / 2 <= b[3]
    heads = [r["coordinate"] for r in layout if r["label"] == "paragraph_title"]
    key = []
    for r in layout:
        x0, y0, x1, y1 = r["coordinate"]
        if r["label"] not in ("image", "chart") or max(x1 - x0, y1 - y0) > 0.15 * W or any(inside(l, r["coordinate"]) for l in lines):
            continue
        beside = [h for h in heads if y0 <= (h[1] + h[3]) / 2 <= y1 and 0 <= h[0] - x1 <= 0.08 * H]
        name = " ".join(l["text"] for l in lines if len(beside) == 1 and inside(l, beside[0]))
        around = [max(0, int(x0) - 8), max(0, int(y0) - 8), min(W, int(x1) + 8), min(H, int(y1) + 8)]
        drawn = max(pieces(img, around), key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=None)
        if name and drawn:
            key.append((name, look(img, drawn)))
    names = [n for n, _ in key]
    return key if len(key) >= 2 and len(set(names)) == len(names) else []


def event_signs(img, box, lines, key):
    """The meanings of the signs in the box of an event, from left to right; None for a drawing as large as a sign that is not in the key."""
    x0, y0, x1, y1 = box
    tall = [l["box"][3] - l["box"][1] for l in lines if x0 <= l["box"][0] <= x1 and y0 <= (l["box"][1] + l["box"][3]) / 2 <= y1]
    found = [b for b in pieces(img, (x0 + 4, y0 + 4, x1 - 4, y1 - 4))
             if min(b[2] - b[0], b[3] - b[1]) >= 1.3 * (float(np.median(tall)) if tall else SIDE / 2) and 0.5 <= (b[2] - b[0]) / (b[3] - b[1]) <= 2]
    return [meaning(look(img, b), key) for b in sorted(found)]


def table_signs(img, box, lines, key):
    """[{"box", "meaning"}] of the signs of the key drawn in a table, from top to bottom. The cells have grounds of their own, so the
    signs of the key are looked for at every size between a line of text and the largest sign of a page."""
    x0, y0, x1, y1 = (max(0, int(v)) for v in box)
    part = img[y0:y1, x0:x1]
    tall = [l["box"][3] - l["box"][1] for l in lines if x0 <= l["box"][0] <= x1 and y0 <= (l["box"][1] + l["box"][3]) / 2 <= y1]
    side, found = 1.3 * (float(np.median(tall)) if tall else SIDE / 2), []
    while side <= min(0.15 * img.shape[1], *part.shape[:2]):
        f = SIDE / side
        small = cv2.resize(part, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if min(part.shape[:2]) * f >= SIDE + 1 else None
        for _, k in key if small is not None else []:
            fit = cv2.matchTemplate(small, k.astype(np.uint8), cv2.TM_CCOEFF_NORMED)
            for y, x in zip(*np.where((fit >= ALIKE) & (fit == cv2.dilate(fit, np.ones((SIDE // 2 + 1, SIDE // 2 + 1)))))):
                b = [x0 + int(x / f), y0 + int(y / f), x0 + int((x + SIDE) / f), y0 + int((y + SIDE) / f)]
                sign = look(img, b)
                found.append((max(alike(sign, k2) for _, k2 in key), b, meaning(sign, key)))
        side *= 1.1
    out = []
    for score, b, name in sorted(found, key=lambda t: -t[0]):       # of the sizes and places that overlap, the best one
        if score >= ALIKE and all(min(b[2], o["box"][2]) <= max(b[0], o["box"][0]) or min(b[3], o["box"][3]) <= max(b[1], o["box"][1]) for o in out):
            out.append({"box": b, "meaning": name})
    return sorted((o for o in out if o["meaning"]), key=lambda o: o["box"][1])


def main():
    import common as C
    from PIL import Image
    run = pathlib.Path(sys.argv[1])
    pages = {p: d for p in range(1, C.n_pages(run) + 1) if (d := C.read_json(C.page_dir(run, p) / "visual.json"))}
    todo = [p for p, d in pages.items() if d["found"] and "timeline" in d["found"]]
    tables = {p: t for p in pages if (s := C.read_json(C.page_dir(run, p) / "stage1.json"))
              and (t := [r["coordinate"] for r in s["layout_regions"] if r["label"] == "table"])}
    keys = {}

    def image(p):
        return np.asarray(Image.open(C.page_dir(run, p) / "page150_upright.png").convert("RGB"))
    for p in pages if todo or tables else []:
        s1 = C.read_json(C.page_dir(run, p) / "stage1.json")
        if sum(r["label"] in ("image", "chart") for r in s1["layout_regions"]) >= 2:
            k = page_key(image(p), s1["layout_regions"], C.read_json(C.page_dir(run, p) / "words.json")["lines"])
            if k:
                keys[p] = k
    for p in todo:
        img, lines, tl = image(p), C.read_json(C.page_dir(run, p) / "words.json")["lines"], pages[p]["found"]["timeline"]
        best = None
        for q, key in keys.items():
            got = [[event_signs(img, b, lines, key) for b in t["boxes"]] for t in tl["labels"]]
            n = sum(s is not None for t in got for e in t for s in e)
            if n and (best is None or (n, -abs(p - q)) > best[0]):      # of two keys that name as many, the nearer one
                best = ((n, -abs(p - q)), q, got)
        if best:
            tl["sign_key"] = best[1]
            for t, s in zip(tl["labels"], best[2]):
                t["signs"] = s
            C.atomic_write(C.page_dir(run, p) / "visual.json", pages[p])
    signed = []
    for p, boxes in tables.items() if keys else []:
        img, lines, best = image(p), C.read_json(C.page_dir(run, p) / "words.json")["lines"], None
        for q, key in keys.items():
            got = [s for b in boxes for s in table_signs(img, b, lines, key)]
            if got and (best is None or (len(got), -abs(p - q)) > best[0]):
                best = ((len(got), -abs(p - q)), q, got)
        if best:
            pages[p]["found"] = {**(pages[p]["found"] or {}), "table_signs": {"key": best[1], "signs": best[2]}}
            C.atomic_write(C.page_dir(run, p) / "visual.json", pages[p])
            signed.append(p)
    C.atomic_write(run / "signs.json", {"stage1_hash": C.stage1_hash(), "keys": {str(q): [n for n, _ in k] for q, k in keys.items()}, "time_lines": todo, "tables": signed})
    C.log_event(run, f"signs: keys on pages {sorted(keys)}, time lines on pages {todo}, tables on pages {signed}")


if __name__ == "__main__":
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    main()
