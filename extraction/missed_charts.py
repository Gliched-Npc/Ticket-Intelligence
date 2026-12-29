"""Bar charts the layout model did not mark. Without a region nothing reads them and nothing says so. Three or more solid blocks
as thick as each other, on one foot line and not all as long, are bars; the region takes in the words and numbers around them."""
import missed_tables

HELD = missed_tables.HELD


def find(img, lines, taken):
    """[[x0, y0, x1, y1]] of the bar charts outside the taken boxes."""
    import visual_read                       # needs OpenCV, which only the page reader's venv has
    def free(b):
        x, y = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
        return not any(t[0] <= x <= t[2] and t[1] <= y <= t[3] for t in taken)
    solid = [b for b in visual_read.find_boxes(img, lines) if not b["text"].strip() and min(b["rgb"]) < 225 and free(b)]
    out = []
    for foot, thick, long in ((lambda b: b["y1"], lambda b: b["x1"] - b["x0"], lambda b: b["y1"] - b["y0"]),
                              (lambda b: b["x0"], lambda b: b["y1"] - b["y0"], lambda b: b["x1"] - b["x0"])):
        left = list(solid)
        while left:
            one = left[0]
            bars = [b for b in left if abs(foot(b) - foot(one)) <= 3 and abs(thick(b) - thick(one)) <= max(3, 0.1 * thick(one))]
            left = [b for b in left if b not in bars]
            if len(bars) < 3 or max(map(long, bars)) < 1.5 * thick(one) or max(map(long, bars)) - min(map(long, bars)) < 0.1 * max(map(long, bars)):
                continue
            # with the key: blocks of the bars' own colours, no more than a chart's height away
            high = max(b["y1"] for b in bars) - min(b["y0"] for b in bars)
            bars += [b for b in solid if b not in bars and any(visual_read._near(b["rgb"], a["rgb"]) for a in bars)
                     and max(min(a["y0"] for a in bars) - b["y1"], b["y0"] - max(a["y1"] for a in bars)) < high]
            box = [min(b["x0"] for b in bars), min(b["y0"] for b in bars), max(b["x1"] for b in bars), max(b["y1"] for b in bars)]
            solid = [b for b in solid if b not in bars]
            grown = True
            while grown:                                   # words next to it, then words next to those: labels, values, a key
                grown = False
                for l in lines:
                    b = l["box"]
                    if len(l["text"].split()) > 6 or "sideways" in l or (box[0] <= b[0] and box[1] <= b[1] and b[2] <= box[2] and b[3] <= box[3]):
                        continue
                    if max(b[0] - box[2], box[0] - b[2], b[1] - box[3], box[1] - b[3]) <= 2 * (b[3] - b[1]):
                        box = [min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3])]
                        grown = True
            if not any(o[0] <= box[2] and box[0] <= o[2] and o[1] <= box[3] and box[1] <= o[3] for o in out):
                out.append([float(v) for v in box])
    return out


def regions(img, lines, layout):
    """The same as layout regions, for the page's own list."""
    return [{"label": "chart", "score": 0.0, "coordinate": b, "found_by": "bars on one line"}
            for b in find(img, lines, [r["coordinate"] for r in layout if r["label"] in HELD])]
