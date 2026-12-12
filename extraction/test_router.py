"""Router self-test on a synthetic 4-page PDF (built here with pdfium): one page per
route. Financial.pdf only exercises SCANNED, so the other three routes are checked here.
Usage: python -I test_router.py OUT_DIR"""
import ctypes, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import pypdfium2 as pdfium
from PIL import Image, ImageDraw
import controller as K


def add_text(pdf, page, text, x, y, size=11):
    font = pdfium.raw.FPDFText_LoadStandardFont(pdf.raw, b"Helvetica")
    obj = pdfium.raw.FPDFPageObj_CreateTextObj(pdf.raw, font, ctypes.c_float(size))
    buf = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
    pdfium.raw.FPDFText_SetText(obj, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)))
    pdfium.raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
    pdfium.raw.FPDFPage_InsertObject(page.raw, obj)


def add_image(pdf, page, x, y, w, h):
    im = Image.new("RGB", (400, 300), "white"); d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 380, 280], outline="black", width=6); d.text((60, 120), "SCANNED 1,234", fill="black")
    obj = pdfium.PdfImage.new(pdf)
    obj.set_bitmap(pdfium.PdfBitmap.from_pil(im))
    obj.set_matrix(pdfium.PdfMatrix().scale(w, h).translate(x, y))
    page.insert_obj(obj)


def main():
    out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument.new()
    para = "The quick brown fox jumps over the lazy dog. " * 6
    p = pdf.new_page(612, 792)                     # 1 TEXT
    for i in range(4): add_text(pdf, p, para, 40, 700 - 20 * i)
    p.gen_content()
    p = pdf.new_page(612, 792)                     # 2 MIXED
    for i in range(4): add_text(pdf, p, para, 40, 700 - 20 * i)
    add_image(pdf, p, 100, 200, 400, 300); p.gen_content()
    p = pdf.new_page(612, 792); p.gen_content()    # 3 BLANK
    p = pdf.new_page(612, 792)                     # 4 SCANNED (image only, no text layer)
    add_image(pdf, p, 0, 0, 612, 792); p.gen_content()
    f = out / "router_test.pdf"; pdf.save(str(f))
    doc = pdfium.PdfDocument(str(f))
    want = ["TEXT", "MIXED", "BLANK", "SCANNED"]
    ok = True
    for i, w in enumerate(want):
        r, reason, d = K.route_page(pdfium, doc[i])
        words = K.text_layer_words(doc[i]) if r in ("TEXT", "MIXED") else []
        print(f"page {i+1}: expected {w}, got {r} | {reason} | text-layer words {len(words)}")
        ok &= r == w
    print("ROUTER TEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
