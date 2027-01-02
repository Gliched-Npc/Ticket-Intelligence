"""Print on a page that no line of the reading covers. The word finder now and then leaves a line out, and nothing after it
can know. What looks like a line of letters and has no words is named, so that the page says it may be incomplete."""


def areas(gray, lines, skip=()):
    """[[x0, y0, x1, y1]] of the lines of print without words. gray: the page, lines: its reading, skip: boxes of pictures."""
    import cv2
    import numpy as np
    high = [l["box"][3] - l["box"][1] for l in lines if l["box"][2] - l["box"][0] > l["box"][3] - l["box"][1]]
    size = float(np.median(high)) if high else 24.0
    paper = cv2.medianBlur(gray, 2 * int(1.5 * size) + 1 if size < 80 else 255).astype(int)      # the colour behind the letters
    ink = (np.abs(gray.astype(int) - paper) > 60).astype(np.uint8)
    for x0, y0, x1, y1 in [*(l["box"] for l in lines), *skip]:
        side = 0.3 * size
        ink[max(0, int(y0 - 0.1 * size)):int(y1 + 0.1 * size) + 1, max(0, int(x0 - side)):int(x1 + side) + 1] = 0
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    letters = [s for s in st[1:n] if 0.25 * size <= s[3] <= 1.6 * size and s[2] <= 1.6 * size and 0.12 <= s[4] / (s[2] * s[3]) <= 0.9 and s[4] >= 8]
    if len(letters) < 4:
        return []
    mark = np.zeros_like(ink)                             # the middle of each letter, so that two lines stay two
    for x, y, w, h, _ in letters:
        mark[y + h // 4:y + h - h // 4, max(0, x - int(0.4 * size)):x + w + int(0.4 * size)] = 1
    n, at, st, _ = cv2.connectedComponentsWithStats(mark, connectivity=8)
    out = []
    for i in range(1, n):
        mine = [s for s in letters if at[s[1] + s[3] // 2, s[0] + s[2] // 2] == i]
        x, y, w, h = (int(v) for v in st[i][:4])
        shapes = {(round(int(s[2]) / 2), round(int(s[3]) / 2), round(int(s[4]) / 12)) for s in mine}      # dots of one kind are no letters
        feet = np.array([s[1] + s[3] for s in mine])
        level = len(feet) and (np.abs(feet - np.median(feet)) <= 0.15 * size).mean() >= 0.6             # they stand on one line, the parts of a drawing do not
        apart = sum(not any(o is not s and min(o[0] + o[2], s[0] + s[2]) - max(o[0], s[0]) > 0.5 * min(o[2], s[2]) for o in mine) for s in mine) >= 0.8 * len(mine)
        if sum(s[3] >= 0.33 * size for s in mine) >= 4 and level and apart and len(shapes) >= 3 and w > 2 * h and h <= 1.6 * size:
            out.append([x, y, x + w, y + h])
    return out
