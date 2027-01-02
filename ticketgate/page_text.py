"""What a PDF page says about itself: the text a reader can see, and whether a chart is drawn on it. Used by the extraction
router and, as the same file under ticketgate/, by the screen that decides whether a PDF needs picture reading (a test keeps
the two equal: the two programs share no code)."""
import ctypes
import re

UNREADABLE = 0.1         # share of characters with no meaning (a font without its code table) from which the text is no text
VOWELS = 0.5             # and the share of longer words that must hold a vowel: a shifted code gives letters, but no words
ENOUGH = 50              # curved shapes that settle that letters are drawn (pdf_screen.ROUTE_DRAWN_LETTERS)
INVISIBLE = 3            # render mode of the text laid under a scan


def visible_chars(textpage):
    """[index] of the characters that are drawn, or [] when they are no readable text."""
    import pypdfium2.raw as r
    tp, shown, broken, text = textpage.raw, [], 0, []
    hidden = {}
    for i in range(textpage.count_chars()):
        code = r.FPDFText_GetUnicode(tp, i)
        if code in (0, 9, 10, 13, 32, 160):
            shown.append(i); text.append(" ")
            continue
        obj = r.FPDFText_GetTextObject(tp, i)
        key = ctypes.cast(obj, ctypes.c_void_p).value if obj else None
        if key is not None:
            if key not in hidden:
                hidden[key] = r.FPDFTextObj_GetTextRenderMode(obj) == INVISIBLE
            if hidden[key]:
                continue
        shown.append(i); text.append(chr(code))
        broken += code < 32 or code == 0xFFFD or 0xE000 <= code <= 0xF8FF or r.FPDFText_HasUnicodeMapError(tp, i) == 1
    n = sum(1 for ch in text if ch != " ")
    words = re.findall(r"\b[A-Za-z]{4,}\b", "".join(text))
    if n and broken > UNREADABLE * n or len(words) >= 20 and sum(bool(re.search("[aeiouy]", w, re.I)) for w in words) < VOWELS * len(words):
        return []
    return shown


def visible_count(page):
    """How many characters other than spaces a reader can see and read."""
    import pypdfium2.raw as r
    tp = page.get_textpage()
    try:
        return sum(1 for i in visible_chars(tp) if r.FPDFText_GetUnicode(tp.raw, i) not in (0, 9, 10, 13, 32, 160))
    finally:
        tp.close()


def drawings(page):
    """(a chart may be drawn here, shapes with curves): bars, slices and lines made of shapes, no picture. Rather once too often:
    a page taken for one by mistake is only looked at once more."""
    import pypdfium2.raw as r
    x, y = ctypes.c_float(), ctypes.c_float()
    fill, stroke, c = ctypes.c_int(), ctypes.c_int(), [ctypes.c_uint() for _ in range(4)]
    area, sizes, big, curved = page.get_size()[0] * page.get_size()[1], set(), 0, 0
    boxes, lines = [], []
    for o in page.get_objects(filter=[r.FPDF_PAGEOBJ_PATH], max_depth=6):
        if curved >= ENOUGH and (big or len(sizes) >= 4):
            break                                    # both answers are known: a page can hold thousands of shapes
        n = r.FPDFPath_CountSegments(o.raw)
        a, b, right, top = o.get_bounds()
        w, h = right - a, top - b
        r.FPDFPath_GetDrawMode(o.raw, fill, stroke)
        kinds, at = [], []
        for i in range(min(n, 400)):
            s = r.FPDFPath_GetPathSegment(o.raw, i)
            r.FPDFPathSegment_GetPoint(s, x, y)
            kinds.append(r.FPDFPathSegment_GetType(s)); at.append((x.value, y.value))
        bent = r.FPDF_SEGMENT_BEZIERTO in kinds
        curved += bent
        if min(w, h) <= 3 and max(w, h) > 8:
            lines.append((a, b, right, top))
        elif n <= 6 and w > 35 and 12 < h < 150:
            boxes.append((a, b, right, top))
        if w * h > 0.6 * area or max(w, h) < 8:
            continue
        slanted = any(k == r.FPDF_SEGMENT_LINETO and abs(p[0] - q[0]) > 3 and abs(p[1] - q[1]) > 1 for k, p, q in zip(kinds[1:], at, at[1:]))
        if (bent or slanted) and min(w, h) > 20:
            big += 1                                 # a slice, a ring, the line of a chart
        elif fill.value and min(w, h) > 3 and r.FPDFPageObj_GetFillColor(o.raw, *c) and max(v.value for v in c[:3]) - min(v.value for v in c[:3]) > 25:
            sizes.add((round(w / 4), round(h / 4)))  # coloured bars: many sizes (the rows of a table have one)
    return big > 0 or len(sizes) >= 4 or _joined_boxes(boxes, lines), curved


def _joined_boxes(boxes, lines):
    """Three boxes or more that stand apart, each met from outside by the end of a line: a diagram. The cells of a table touch."""
    boxes = list({tuple(round(v) for v in b) for b in boxes})[:200]
    def near(p, q, by):
        return p[0] - by <= q[2] and q[0] - by <= p[2] and p[1] - by <= q[3] and q[1] - by <= p[3]
    def met(box, line):
        x0, y0, x1, y1 = line
        ends = ((x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)) if x1 - x0 > y1 - y0 else (((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1))
        inside = [box[0] + 3 < x < box[2] - 3 and box[1] + 3 < y < box[3] - 3 for x, y in ends]
        return not any(inside) and any(near(box, (x, y, x, y), 3) for x, y in ends)
    apart = [b for b in boxes if not any(o != b and near(b, o, 2) for o in boxes)]
    return sum(any(met(b, l) for l in lines[:500]) for b in apart) >= 3
