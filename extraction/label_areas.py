"""Short labels of a picture that stand on differently coloured areas (a case with six fields, a ground below it with three
more): which labels stand on which area. Nothing is said when the picture holds sentences or values, or just one area."""
import numpy as np
import shape_text as S
import visual_read as V


def _labels(lines):
    """Lines right under each other, about as high and overlapping sideways, as one label: [[text, box]]."""
    out = []
    for l in sorted(lines, key=lambda l: l["box"][1]):
        x0, y0, x1, y1 = l["box"]
        h = y1 - y0
        over = [o for o in out if min(o[1][2], x1) - max(o[1][0], x0) > 0.4 * min(o[1][2] - o[1][0], x1 - x0) and abs(y0 - o[1][3]) <= 0.3 * h
                and 0.6 < (o[2] / h) < 1.6]
        if len(over) == 1:
            o = over[0]
            joined = o[0][:-1] if o[0].endswith("-") and l["text"][:1].islower() else o[0] + " "
            o[:] = [joined + l["text"].strip(), [min(o[1][0], x0), o[1][1], max(o[1][2], x1), y1], h]
        else:
            out.append([l["text"].strip(), [x0, y0, x1, y1], h])
    return [[t, b] for t, b, _ in out]


def areas(img, lines, regions):
    """[{"bbox", "areas": [{"colour", "labels"}]}] of the regions (boxes of pictures) where that is clear."""
    out = []
    for r in regions:
        mine = [l for l in lines if r[0] <= (l["box"][0] + l["box"][2]) / 2 <= r[2] and r[1] <= (l["box"][1] + l["box"][3]) / 2 <= r[3]]
        labels = _labels(mine)
        if len(labels) < 4 or any(len(t.split()) > 6 or any(ch.isdigit() for ch in t) or sum(ch.isalpha() for ch in t) < 3 for t, _ in labels):
            continue
        ground = np.median(img[int(r[1]) + 3:int(r[1]) + 9, int(r[0]) + 3:int(r[2]) - 3].reshape(-1, 3), axis=0)
        groups = []                                  # [colour, labels]; greys are one area: a shaded ground has many
        for t, b in labels:
            c = S.colour_at(img, b)
            same = [g for g in groups if (V._near(g[0], c) if V._coloured(c) else not V._coloured(g[0]))]
            same[0][1].append((t, b)) if same else groups.append([c, [(t, b)]])
        if len(groups) < 2 or any(len(ls) < 2 for _, ls in groups) or not any(V._coloured(c) for c, _ in groups) \
                or any(V._near(S.colour_at(img, b), ground) for _, ls in groups for _, b in ls):
            continue                                 # words beside the areas are names of something, not labels on them
        box = [[f(b[k] for _, b in ls) for k, f in enumerate((min, min, max, max))] for _, ls in groups]
        if any(min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]) for i, a in enumerate(box) for b in box[:i]):
            continue                                 # areas in each other: a pattern, not two groups
        out.append({"bbox": [int(v) for v in r], "areas": [
            {"colour": V.colour_name(c), "labels": [t for t, b in sorted(ls, key=lambda x: (round(x[1][1] / 40), x[1][0]))]}
            for c, ls in groups]})
    return out
