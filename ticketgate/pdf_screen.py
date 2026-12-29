"""Two-step active-content screen for PDFs.

Step 1, pdfid: counts raw name tokens (/JS, /AA, ...) anywhere in the file,
including inside stream bytes, so it over-reports. It cannot see inside
compressed object streams, so it can also under-report.

Step 2, structural (pypdf): parses every object in the file and reports
where the names appear as real dictionary keys, or as name values in parsed
dictionaries and arrays (for example /S /Launch), never in stream data. The
objects come from:
  * every in-use cross-reference entry, read at its own offset (this also
    covers objects that a later revision overrides),
  * every object inside object streams,
  * every "N G obj" header in the raw file that no cross-reference entry
    points to and that is not inside stream data (orphans).
It also finds every raw token pdfid would count and records which stream
data range each one lies in, to show why pdfid counted it.

One exception is not a hit: an /OpenAction that only opens a page. Word,
LibreOffice and most other tools write "/OpenAction [page /XYZ null null 0]"
into the catalog of every PDF they export. It is harmless when it is a
top-level catalog key whose value is an explicit destination array (first
element a reference to a /Page, second a known destination type, then the
exact number of numbers or nulls) and, for an object stored as plain bytes,
its raw token is the only /OpenAction token in that object and is not
hex-escaped. It is recorded under "benign" and in the green evidence; its
raw token counts as explained. Any action dictionary (even /GoTo), a name
or string value, or anything else stays a hit.

Lane rules:
  GREEN : pdfid and the structural check both ran cleanly, no parsed hits,
          and every raw token pdfid counted is accounted for: its count
          agrees with pdfid's, and it lies inside stream data or is the key
          of a harmless /OpenAction.
  AMBER : anything else. That includes a parsed hit, a pdfid or parser
          error, a timeout, an encrypted file that does not open with an empty
          password (one that does is screened like a plain file), an
          unreadable object, any
          problem pypdf reports while parsing (even one it worked around), or
          a raw token that is not accounted for.

Both steps run in one separate process (the file's bytes are sent to it
once); each step has its own deadline. A timeout or crash gives AMBER (a
failed pdfid step gets the structural check in a fresh process). The same
process then routes each page (page_routes: TEXT / MIXED / SCANNED / BLANK) so
a reader OCRs only the pages that need it; routes never change the lane.
"""

from __future__ import annotations

import bisect
import io
import logging
import multiprocessing
import multiprocessing.connection
import re
import time
import warnings
from collections import deque

from ticketgate import page_text

LANE_GREEN = "GREEN"
LANE_AMBER = "AMBER"

# Names pdfid counts for the lane (pdfid's own spellings).
SCREEN_KEYWORDS = ("/JS", "/JavaScript", "/OpenAction", "/AA", "/Launch", "/EmbeddedFile",
                   "/RichMedia", "/XFA", "/SubmitForm", "/ImportData")
# pdfid reports these six even when zero; the rest only when present (allNames).
_PDFID_ALWAYS = ("/JS", "/JavaScript", "/OpenAction", "/AA", "/Launch", "/EmbeddedFile")
# Names the structural check looks for as keys or name values.
# /EmbeddedFiles is the name-tree key; /EmbeddedFile is the stream /Type.
PARSED_NAMES = ("/JS", "/JavaScript", "/OpenAction", "/AA", "/Launch",
                "/EmbeddedFiles", "/EmbeddedFile", "/RichMedia", "/XFA",
                "/SubmitForm", "/ImportData")
INFO_KEYWORDS = ("/Page", "/Encrypt", "/ObjStm", "/AcroForm",
                 "/JBIG2Decode", "obj", "stream")

DEFAULT_PDFID_DEADLINE_SECONDS = 300.0
DEFAULT_PARSE_DEADLINE_SECONDS = 120.0
MAX_NODES = 5_000_000          # direct objects visited, guards pathological files
MAX_REPORTED_MESSAGES = 50     # parser messages kept in the receipt
MAX_REPORTED_TOKENS = 200      # token evidence entries kept in the receipt

_WS = b"\x00\t\n\x0c\r "


# ---------------------------------------------------------------------------
# Step 1: pdfid
# ---------------------------------------------------------------------------

def run_pdfid(pdf_bytes: bytes, name: str) -> dict:
    """Run pdfid in memory and return its keyword counts."""
    result: dict = {"tool": "pdfid", "tool_version": None, "package_version": None,
                    "ok": False, "error": None, "is_pdf": None, "header": None,
                    "counts": {}, "info": {}}
    try:
        from importlib.metadata import version as pkg_version
        import pdfid.pdfid as pdfid_mod
    except ImportError as exc:
        result["error"] = f"pdfid not installed: {exc!r}"
        return result
    result["tool_version"] = pdfid_mod.__version__
    result["package_version"] = pkg_version("pdfid")

    try:
        # allNames: count every name, so keywords outside pdfid's default list
        # (/SubmitForm, /ImportData) are counted too. Absent then means zero.
        xml_doc = pdfid_mod.PDFiD(name, allNames=True, filebuffer=pdf_bytes)
    except Exception as exc:  # third-party code: any crash fails closed
        result["error"] = f"pdfid crashed: {exc!r}"
        return result

    root = xml_doc.documentElement
    if root.getAttribute("ErrorOccured") != "False":
        result["error"] = root.getAttribute("ErrorMessage") or "pdfid reported an error"
        return result
    result["is_pdf"] = root.getAttribute("IsPDF") == "True"
    result["header"] = root.getAttribute("Header")

    counts: dict[str, dict[str, int]] = {}
    for node in xml_doc.getElementsByTagName("Keyword"):
        counts[node.getAttribute("Name")] = {
            "count": int(node.getAttribute("Count")),
            "hexcode_count": int(node.getAttribute("HexcodeCount")),
        }
    missing = [kw for kw in _PDFID_ALWAYS if kw not in counts]
    for kw in SCREEN_KEYWORDS:
        result["counts"][kw] = counts[kw] if kw in counts else {"count": 0, "hexcode_count": 0}
    for kw in INFO_KEYWORDS:
        if kw in counts:
            result["info"][kw] = counts[kw]
    if missing:
        result["error"] = f"pdfid did not report {missing}"
        return result
    result["ok"] = True
    return result


# ---------------------------------------------------------------------------
# Raw token locator (reproduces pdfid's name tokenizer)
# ---------------------------------------------------------------------------

def _is_alnum(b: int) -> bool:
    return 48 <= b <= 57 or 65 <= b <= 90 or 97 <= b <= 122


def _is_hex(b: int) -> bool:
    return 48 <= b <= 57 or 65 <= b <= 70 or 97 <= b <= 102


def locate_name_tokens(data: bytes, wanted: tuple[str, ...] = SCREEN_KEYWORDS) -> list[dict]:
    """Return every raw name token pdfid 0.2.7 would count, with its offset.

    pdfid's rules: after '/', a word is a run of ASCII letters and digits;
    '#xx' (two hex digits) adds the decoded character and marks the word as
    hex-obfuscated; any other '#' ends the word but leaves the name state
    on, so the following run is also a name. Matching is case-sensitive.
    """
    wanted_set = set(wanted)
    found: list[dict] = []
    n = len(data)
    for m in re.finditer(rb"/", data):
        i = m.start() + 1
        start = m.start()
        word: list[str] = []
        hexed = False
        while True:
            while i < n:
                b = data[i]
                if _is_alnum(b):
                    word.append(chr(b))
                    i += 1
                elif b == 0x23 and i + 2 < n and _is_hex(data[i + 1]) and _is_hex(data[i + 2]):
                    word.append(chr(int(data[i + 1:i + 3], 16)))
                    hexed = True
                    i += 3
                else:
                    break
            if word:
                name = "/" + "".join(word)
                if name in wanted_set:
                    found.append({"offset": start, "name": name, "hex": hexed})
            # pdfid quirk: an invalid '#' ends the word but keeps the slash state.
            if i < n and data[i] == 0x23:
                i += 1
                start = i - 1
                word, hexed = [], False
                continue
            break
    return found


# ---------------------------------------------------------------------------
# Step 2: structural check (pypdf)
# ---------------------------------------------------------------------------

class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.append(f"{record.levelname} {record.name}: {record.getMessage()}")
        except Exception:  # never let logging break the check
            self.messages.append(f"{record.levelname} {record.name}: <unformattable>")


def _skip_ws(data: bytes, off: int) -> int:
    n = len(data)
    while off < n:
        b = data[off]
        if b in _WS:
            off += 1
        elif b == 0x25:  # '%' comment to end of line
            while off < n and data[off] not in b"\r\n":
                off += 1
        else:
            break
    return off


_HEADER_RE = re.compile(rb"(?:^|(?<=[\x00\t\n\x0c\r ]))(\d{1,10})[\x00\t\n\x0c\r ]+(\d{1,5})[\x00\t\n\x0c\r ]+obj(?![A-Za-z0-9])")


def _context_of(obj, logical_path: str | None) -> str:
    from pypdf.generic import DictionaryObject
    lp = logical_path or ""
    if lp == "trailer/Root":
        return "catalog"
    if isinstance(obj, DictionaryObject):
        typ = str(obj.raw_get("/Type")) if "/Type" in obj else ""
        if typ == "/Annot" or "/Annots[" in lp:
            return "annotation"
        if "/FT" in obj or "/AcroForm/Fields" in lp:
            return "form field"
        if typ == "/Page":
            return "page"
        if typ == "/Catalog":
            return "catalog"
        if lp.startswith("trailer/Root"):
            return "document"
    return "other" if logical_path else "unreferenced"


def structural_check(pdf_bytes: bytes) -> dict:
    """Parse every object with pypdf and report parsed hits and token evidence."""
    started = time.monotonic()
    res: dict = {
        "tool": "pypdf", "tool_version": None, "ok": False, "error": None,
        "encrypted": None, "parser_messages": [], "parser_message_count": 0,
        "objects": {"xref_entries": 0, "object_stream_entries": 0, "orphans": 0,
                    "parsed": 0, "unreadable": []},
        "hits": [], "benign": [], "tokens": [], "token_counts": {}, "tokens_outside_streams": 0,
        "token_count_total": 0, "tokens_truncated": False,
        "streams_located": 0, "streams_not_located": [], "duration_seconds": None,
    }
    try:
        import pypdf
        from pypdf import PdfReader
        from pypdf.generic import (ArrayObject, DictionaryObject, IndirectObject,
                                   NameObject, StreamObject, read_object)
    except ImportError as exc:
        res["error"] = f"pypdf not installed: {exc!r}"
        return res
    res["tool_version"] = pypdf.__version__

    handler = _ListHandler()
    logger = logging.getLogger("pypdf")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    nodes = 0
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
                res["encrypted"] = bool(reader.is_encrypted)
                res["empty_password"] = False
                if res["encrypted"]:
                    # Opens with an empty user password (no password prompt for
                    # anyone): screen it like a plain file. Any other password: stop.
                    from pypdf import PasswordType
                    try:
                        res["empty_password"] = reader.decrypt("") != PasswordType.NOT_DECRYPTED
                    except Exception as exc:  # unsupported handler / missing crypto lib
                        res["error"] = f"file is encrypted: {exc!r}"
                        return res
                    if not res["empty_password"]:
                        res["error"] = "file is encrypted"
                        return res

                parsed: list[tuple[str, str, object]] = []   # (object id, source, obj)
                stream_ranges: list[tuple[int, int, str, str]] = []  # (start, end, objid, filter)
                unreadable = res["objects"]["unreadable"]

                def parse_at(offset: int):
                    stream = reader.stream
                    stream.seek(offset)
                    num, gen = reader.read_object_header(stream)
                    return num, gen, read_object(stream, reader)

                def add_stream_range(obj, offset: int, objid: str) -> None:
                    if not isinstance(obj, StreamObject):
                        return
                    raw = obj._data  # encoded bytes as stored in the file
                    if not raw:
                        return
                    pos = pdf_bytes.find(raw, offset, offset + len(raw) + (1 << 20))
                    if pos < 0:
                        res["streams_not_located"].append(objid)
                        return
                    filt = str(obj.raw_get("/Filter")) if "/Filter" in obj else "none"
                    stream_ranges.append((pos, pos + len(raw), objid, filt))
                    res["streams_located"] += 1

                # (a) every in-use xref entry, at its own offset
                header_offsets: set[int] = set()
                for gen in list(reader.xref):
                    for num in list(reader.xref[gen]):
                        if gen in reader.xref_free_entry and num in reader.xref_free_entry[gen] \
                                and reader.xref_free_entry[gen][num]:
                            continue
                        res["objects"]["xref_entries"] += 1
                        offset = reader.xref[gen][num]
                        objid = f"{num} {gen}"
                        try:
                            rnum, rgen, obj = parse_at(offset)
                        except Exception as exc:
                            unreadable.append({"object": objid, "offset": offset, "error": repr(exc)})
                            continue
                        if (rnum, rgen) != (num, gen):
                            unreadable.append({"object": objid, "offset": offset,
                                               "error": f"header at offset says {rnum} {rgen}"})
                            continue
                        header_offsets.add(_skip_ws(pdf_bytes, offset))
                        parsed.append((objid, f"xref@{offset}", obj))
                        add_stream_range(obj, offset, objid)

                # (b) every object inside object streams
                for num in list(reader.xref_objStm):
                    res["objects"]["object_stream_entries"] += 1
                    objid = f"{num} 0"
                    try:
                        obj = reader.get_object(IndirectObject(num, 0, reader))
                    except Exception as exc:
                        unreadable.append({"object": objid, "offset": None, "error": repr(exc)})
                        continue
                    if obj is None:
                        unreadable.append({"object": objid, "offset": None, "error": "not found"})
                        continue
                    stm = reader.xref_objStm[num][0]
                    parsed.append((objid, f"objstm {stm}", obj))

                # (c) orphan headers: not pointed to by xref, not inside stream data
                stream_ranges.sort()
                starts = [r[0] for r in stream_ranges]

                def in_stream(off: int):
                    k = bisect.bisect_right(starts, off) - 1
                    if k >= 0 and stream_ranges[k][0] <= off < stream_ranges[k][1]:
                        return stream_ranges[k]
                    return None

                for m in _HEADER_RE.finditer(pdf_bytes):
                    off = m.start(1)
                    if off in header_offsets or in_stream(off) is not None:
                        continue
                    res["objects"]["orphans"] += 1
                    objid = f"{int(m.group(1))} {int(m.group(2))}"
                    try:
                        rnum, rgen, obj = parse_at(off)
                    except Exception as exc:
                        unreadable.append({"object": objid, "offset": off, "error": f"orphan: {exc!r}"})
                        continue
                    parsed.append((objid, f"orphan@{off}", obj))
                    before = len(stream_ranges)
                    add_stream_range(obj, off, objid)
                    if len(stream_ranges) != before:
                        stream_ranges.sort()
                        starts = [r[0] for r in stream_ranges]

                # Logical paths from the trailer (first path to each object)
                logical: dict[str, str] = {}
                queue: deque = deque([(reader.trailer, "trailer")])
                seen_direct = 0
                while queue:
                    node, path = queue.popleft()
                    seen_direct += 1
                    if seen_direct > MAX_NODES:
                        raise RuntimeError("too many nodes while resolving paths")
                    if isinstance(node, DictionaryObject):
                        items = [(str(k), node.raw_get(k)) for k in node.keys()]
                        children = [(v, f"{path}/{k[1:]}") for k, v in items]
                    elif isinstance(node, ArrayObject):
                        children = [(v, f"{path}[{i}]") for i, v in enumerate(node)]
                    else:
                        continue
                    for child, cpath in children:
                        if isinstance(child, IndirectObject):
                            key = f"{child.idnum} {child.generation}"
                            if key in logical:
                                continue
                            logical[key] = cpath
                            try:
                                target = reader.get_object(child)
                            except Exception as exc:
                                unreadable.append({"object": key, "offset": None,
                                                   "error": f"reference {cpath}: {exc!r}"})
                                continue
                            queue.append((target, cpath))
                        elif isinstance(child, (DictionaryObject, ArrayObject)):
                            queue.append((child, cpath))

                # Walk every parsed object (and the trailer) for real keys / name values
                wanted = set(PARSED_NAMES)
                benign_candidates: list[dict] = []
                targets = [("trailer", "trailer", reader.trailer)] + parsed
                for objid, source, obj in targets:
                    res["objects"]["parsed"] += 1
                    lpath = "trailer" if objid == "trailer" else (logical[objid] if objid in logical else None)
                    stack = [(obj, "")]
                    while stack:
                        node, kpath = stack.pop()
                        nodes += 1
                        if nodes > MAX_NODES:
                            raise RuntimeError("too many nodes while walking objects")
                        if isinstance(node, DictionaryObject):
                            for k in list(node.keys()):
                                ks = str(k)
                                v = node.raw_get(k)
                                here = f"{kpath}{ks}"
                                if ks in wanted:
                                    h = _hit(ks, "key", objid, source, here, lpath, obj)
                                    dest = (_benign_open_action(reader, obj, v)
                                            if ks == "/OpenAction" and kpath == "" else None)
                                    if dest is None:
                                        res["hits"].append(h)
                                    else:
                                        h["value"] = dest
                                        benign_candidates.append(h)
                                if isinstance(v, NameObject) and str(v) in wanted:
                                    res["hits"].append(_hit(str(v), "name value", objid, source, here, lpath, obj))
                                if isinstance(v, (DictionaryObject, ArrayObject)):
                                    stack.append((v, here))
                        elif isinstance(node, ArrayObject):
                            for i, v in enumerate(node):
                                here = f"{kpath}[{i}]"
                                if isinstance(v, NameObject) and str(v) in wanted:
                                    res["hits"].append(_hit(str(v), "name value", objid, source, here, lpath, obj))
                                if isinstance(v, (DictionaryObject, ArrayObject)):
                                    stack.append((v, here))

                # Raw tokens (what pdfid counts) and where each one lies
                tokens = locate_name_tokens(pdf_bytes, SCREEN_KEYWORDS)
                for kw in SCREEN_KEYWORDS:
                    res["token_counts"][kw] = sum(1 for t in tokens if t["name"] == kw)

                # A harmless /OpenAction stays out of the hits only if its raw
                # token (when the object is stored as plain bytes) is exactly
                # one plain, non-hex-escaped token inside that object's bytes.
                # That token is then explained by the harmless key.
                explained: dict[int, str] = {}
                for h in benign_candidates:
                    span = _object_span(pdf_bytes, h["source"])
                    if span is None:          # inside a compressed object stream
                        res["benign"].append(h)
                        continue
                    toks = [t for t in tokens if t["name"] == "/OpenAction"
                            and span[0] <= t["offset"] < span[1]]
                    if len(toks) == 1 and not toks[0]["hex"]:
                        explained[toks[0]["offset"]] = h["object"]
                        res["benign"].append(h)
                    else:
                        h["why_not_benign"] = (f"{len(toks)} raw /OpenAction token(s) in the object, "
                                               f"hex-escaped: {any(t['hex'] for t in toks)}")
                        res["hits"].append(h)

                for t in tokens:
                    r = in_stream(t["offset"])
                    t["inside_stream_of"] = r[2] if r else None
                    t["stream_filter"] = r[3] if r else None
                    t["stream_range"] = [r[0], r[1]] if r else None
                    t["explained_by"] = None
                    if r is None:
                        if t["offset"] in explained:
                            t["explained_by"] = f"harmless /OpenAction in object {explained[t['offset']]}"
                        else:
                            res["tokens_outside_streams"] += 1
                res["token_count_total"] = len(tokens)
                res["tokens"] = tokens[:MAX_REPORTED_TOKENS]
                res["tokens_truncated"] = len(tokens) > MAX_REPORTED_TOKENS
                res["ok"] = True
            except Exception as exc:
                res["error"] = f"parser error: {exc!r}"
            for w in caught:
                handler.messages.append(f"WARNING {w.category.__name__}: {w.message}")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        res["parser_message_count"] = len(handler.messages)
        res["parser_messages"] = handler.messages[:MAX_REPORTED_MESSAGES]
        res["duration_seconds"] = round(time.monotonic() - started, 3)
    return res


def _hit(name: str, role: str, objid: str, source: str, key_path: str,
         logical_path: str | None, obj) -> dict:
    return {"name": name, "role": role, "object": objid, "source": source,
            "key_path": key_path, "logical_path": logical_path,
            "context": _context_of(obj, logical_path)}


# Explicit destination types and how many numbers (or nulls) follow each one
# (PDF 32000-1:2008, 12.3.2.2, table 151).
_DEST_ARGS = {"/XYZ": 3, "/Fit": 0, "/FitB": 0, "/FitH": 1, "/FitV": 1,
              "/FitBH": 1, "/FitBV": 1, "/FitR": 4}


def _benign_open_action(reader, owner, value) -> str | None:
    """Return a short text of the destination if this /OpenAction only opens a page.

    Harmless means all of: the key is a top-level key of the document
    catalog; its value (directly or through one reference) is an explicit
    destination array [page /Type n...] whose first element refers to a
    /Page, whose second is a known destination type, and whose remaining
    elements are exactly the right number of numbers or nulls. Anything
    else (an action dictionary of any kind, even /GoTo; a name or string;
    a wrong length; a non-page target) is not harmless and stays a hit.
    """
    from pypdf.generic import (ArrayObject, DictionaryObject, FloatObject, IndirectObject,
                               NameObject, NullObject, NumberObject)
    try:
        if not isinstance(owner, DictionaryObject) or "/Type" not in owner:
            return None
        if owner.raw_get("/Type") != "/Catalog":
            return None
        arr = reader.get_object(value) if isinstance(value, IndirectObject) else value
        if not isinstance(arr, ArrayObject) or len(arr) < 2:
            return None
        page_ref, kind = arr[0], arr[1]
        if not isinstance(page_ref, IndirectObject):
            return None
        page = reader.get_object(page_ref)
        if not isinstance(page, DictionaryObject) or "/Type" not in page \
                or page.raw_get("/Type") != "/Page":
            return None
        if not isinstance(kind, NameObject) or str(kind) not in _DEST_ARGS:
            return None
        rest = list(arr[2:])
        if len(rest) != _DEST_ARGS[str(kind)]:
            return None
        if not all(isinstance(x, (NumberObject, FloatObject, NullObject)) for x in rest):
            return None
        parts = [f"{page_ref.idnum} {page_ref.generation} R", str(kind)]
        parts += ["null" if isinstance(x, NullObject) else str(x) for x in rest]
        return "[" + " ".join(parts) + "]"
    except Exception:  # anything odd while resolving: not proven harmless
        return None


def _object_span(pdf_bytes: bytes, source: str) -> tuple[int, int] | None:
    """Byte range of an object stored as plain bytes ('xref@N' or 'orphan@N').

    None for an object inside a compressed object stream (no raw bytes).
    """
    for prefix in ("xref@", "orphan@"):
        if source.startswith(prefix):
            start = int(source[len(prefix):])
            end = pdf_bytes.find(b"endobj", start)
            return start, (end if end >= 0 else len(pdf_bytes))
    return None


# ---------------------------------------------------------------------------
# Isolation: run a step in a separate process with a deadline
# ---------------------------------------------------------------------------

def _child(conn, fn, args, steps: bool = False) -> None:
    try:
        if steps:                       # fn is a generator: one message per step
            for item in fn(*args):
                conn.send(("ok", item))
        else:
            conn.send(("ok", fn(*args)))
    except BaseException as exc:  # report anything, including MemoryError
        try:
            conn.send(("error", repr(exc)))
        except Exception:
            pass
    finally:
        conn.close()


def _recv(parent, proc, timeout_s: float) -> tuple[str, object]:
    # Wait for a result OR for the worker to die, whichever comes first,
    # so a crashed worker is reported at once instead of at the deadline.
    ready = multiprocessing.connection.wait([parent, proc.sentinel], timeout_s)
    if not ready:
        return "timeout", f"no result within {timeout_s:g}s"
    if parent in ready or parent.poll(0.5):
        try:
            return parent.recv()
        except (EOFError, OSError):
            pass
    proc.join(5)
    return "crashed", f"worker exited without a result (exit code {proc.exitcode})"


def _run(fn, args: tuple, timeouts: tuple, steps: bool) -> list[tuple[str, object]]:
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, fn, args, steps), daemon=True)
    proc.start()
    child.close()
    out: list[tuple[str, object]] = []
    try:
        for t in timeouts:          # each step has its own deadline, counted from the previous result
            out.append(_recv(parent, proc, t))
            if out[-1][0] != "ok":
                break
        else:
            proc.join(5)
        return out
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join(5)
        parent.close()


def run_isolated(fn, args: tuple, timeout_s: float) -> tuple[str, object]:
    """Run fn(*args) in a fresh process. Returns (status, payload).

    status: "ok", "error", "timeout" or "crashed".
    """
    return _run(fn, args, (timeout_s,), False)[0]


def run_isolated_steps(fn, args: tuple, timeouts: tuple) -> list[tuple[str, object]]:
    """Run the generator fn(*args) in ONE fresh process (the arguments are sent
    once); step k must yield within timeouts[k] of step k-1. Returns one
    (status, payload) per step up to and including the first that is not ok."""
    return _run(fn, args, timeouts, True)


# ---------------------------------------------------------------------------
# Lane decision
# ---------------------------------------------------------------------------

# Structured reason codes for the PDF lane.
C_PDFID_FAILED = "PDF_PDFID_FAILED"
C_PARSE_FAILED = "PDF_PARSE_FAILED"
C_ENCRYPTED = "PDF_ENCRYPTED"
C_PARSER_PROBLEMS = "PDF_PARSER_PROBLEMS"
C_UNREADABLE = "PDF_UNREADABLE_OBJECTS"
C_ACTIVE = "PDF_ACTIVE_CONTENT"
C_RECONCILE = "PDF_TOKEN_COUNT_MISMATCH"
C_UNEXPLAINED = "PDF_TOKENS_OUTSIDE_STREAMS"


def decide_lane_coded(pdfid_res: dict, struct_res: dict) -> tuple[str, list[str], list[str]]:
    """Return (lane, distinct reason codes, human-readable reasons)."""
    found: list[tuple[str, str]] = []

    if not pdfid_res["ok"]:
        found.append((C_PDFID_FAILED, f"pdfid failed: {pdfid_res['error']}"))
    if not struct_res["ok"]:
        found.append((C_PARSE_FAILED, f"structural check failed: {struct_res['error']}"))
    if struct_res["encrypted"] and not ("empty_password" in struct_res and struct_res["empty_password"]):
        found.append((C_ENCRYPTED, "file is encrypted"))
    if struct_res["parser_message_count"]:
        first = struct_res["parser_messages"][0] if struct_res["parser_messages"] else ""
        found.append((C_PARSER_PROBLEMS, f"parser reported {struct_res['parser_message_count']} "
                                         f"problem(s), first: {first}"))
    unreadable = struct_res["objects"]["unreadable"]
    if unreadable:
        found.append((C_UNREADABLE, f"{len(unreadable)} unreadable object(s), first: {unreadable[0]}"))
    for h in struct_res["hits"]:
        found.append((C_ACTIVE, f"parsed {h['role']} {h['name']} in object {h['object']} at "
                                f"{h['key_path']} ({h['context']}, {h['logical_path'] or h['source']})"))

    if pdfid_res["ok"] and struct_res["ok"]:
        for kw in SCREEN_KEYWORDS:
            pc = pdfid_res["counts"][kw]["count"]
            lc = struct_res["token_counts"][kw] if kw in struct_res["token_counts"] else None
            if pc != lc:
                found.append((C_RECONCILE, f"cannot reconcile {kw}: pdfid counted {pc}, "
                                           f"locator found {lc}"))
        if struct_res["tokens_outside_streams"]:
            found.append((C_UNEXPLAINED, f"{struct_res['tokens_outside_streams']} raw token(s) "
                                         "outside any stream data are not explained"))

    codes: list[str] = []
    for c, _ in found:
        if c not in codes:
            codes.append(c)
    return (LANE_GREEN if not found else LANE_AMBER), codes, [t for _, t in found]


def decide_lane(pdfid_res: dict, struct_res: dict) -> tuple[str, list[str]]:
    lane, _, reasons = decide_lane_coded(pdfid_res, struct_res)
    return lane, reasons


def _failed_step(tool: str, status: str, payload) -> dict:
    return {"tool": tool, "ok": False, "error": f"{status}: {payload}",
            "encrypted": None, "parser_messages": [], "parser_message_count": 0,
            "objects": {"unreadable": []}, "hits": [], "benign": [], "tokens": [], "token_counts": {},
            "tokens_outside_streams": 0, "token_count_total": 0, "tokens_truncated": False,
            "counts": {}}


# ---------------------------------------------------------------------------
# Per-page routes (not part of the lane: tells a reader which pages need OCR)
# ---------------------------------------------------------------------------

ROUTE_TEXT = "TEXT"        # real text layer, no large images: read the text layer
ROUTE_MIXED = "MIXED"      # real text layer plus images: text layer + OCR of the images
ROUTE_SCANNED = "SCANNED"  # little or no text layer, has images: OCR the page
ROUTE_BLANK = "BLANK"      # no text, no images
# Same thresholds as the extraction router (extraction/common.py ROUTE_*); a test keeps them equal.
ROUTE_TEXT_MIN_CHARS = 100
ROUTE_MIXED_MIN_IMAGE_FRAC = 0.05
ROUTE_DRAWN_LETTERS = 50   # this many small curved shapes and next to no text: letters printed as shapes ("Print to PDF")
_ROUTE_GRID = 100          # image cover is measured on a 100 x 100 grid, as the extraction router does


def page_route(text_chars: int, image_objects: int, image_area_frac: float, drawn_figure: bool = False, curved_shapes: int = 0) -> str:
    """One page's route from its readable text, its embedded images and what is drawn on it."""
    if text_chars >= ROUTE_TEXT_MIN_CHARS:
        return ROUTE_MIXED if image_area_frac >= ROUTE_MIXED_MIN_IMAGE_FRAC or drawn_figure else ROUTE_TEXT
    if image_objects or drawn_figure or curved_shapes >= ROUTE_DRAWN_LETTERS:
        return ROUTE_SCANNED
    return ROUTE_TEXT if text_chars else ROUTE_BLANK


def image_area_frac(boxes, width: float, height: float) -> float:
    """Share of the page covered by image boxes (PDF points, any origin), union on a grid."""
    if not boxes or width <= 0 or height <= 0:
        return 0.0
    g, cells = _ROUTE_GRID, set()
    for x0, y0, x1, y1 in boxes:
        x0, x1 = max(0.0, min(x0, x1)), min(width, max(x0, x1))
        y0, y1 = max(0.0, min(y0, y1)), min(height, max(y0, y1))
        if x1 <= x0 or y1 <= y0:
            continue
        for i in range(int(x0 / width * g), min(g, int(x1 / width * g) + 1)):
            for j in range(int(y0 / height * g), min(g, int(y1 / height * g) + 1)):
                cells.add((i, j))
    return len(cells) / (g * g)


def page_routes(pdf_bytes: bytes) -> dict:
    """Route every page (pypdfium2; no rendering).

    Returns {"n_pages", "pages": [{"page", "route", "text_chars", "image_objects",
    "image_area_frac"}], "ocr_pages": pages routed SCANNED or MIXED,
    "scanned_pages": pages routed SCANNED}. Page numbers start at 1.
    """
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf_bytes)
    pages = []
    try:
        for i in range(len(doc)):
            pg = doc[i]
            w, h = pg.get_size()
            chars = page_text.visible_count(pg)
            drawn, curved = page_text.drawings(pg)
            boxes = [obj.get_bounds() for obj in pg.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE],
                                                                max_depth=4)]
            frac = image_area_frac(boxes, w, h)
            pages.append({"page": i + 1, "route": page_route(chars, len(boxes), frac, drawn, curved),
                          "text_chars": chars, "image_objects": len(boxes),
                          "image_area_frac": round(frac, 4)})
            pg.close()
    finally:
        doc.close()
    return {"n_pages": len(pages), "pages": pages,
            "ocr_pages": [p["page"] for p in pages if p["route"] in (ROUTE_SCANNED, ROUTE_MIXED)],
            "scanned_pages": [p["page"] for p in pages if p["route"] == ROUTE_SCANNED]}


def _screen_steps(pdf_bytes: bytes, name: str):
    """Runs in the screening process: pdfid, then the structural check, then
    (only for a file that a reader may open) the page routes."""
    from ticketgate import lanes as L
    pdfid_res = run_pdfid(pdf_bytes, name)
    yield pdfid_res
    struct_res = structural_check(pdf_bytes)
    yield struct_res
    codes = decide_lane_coded(pdfid_res, struct_res)[1]
    yield page_routes(pdf_bytes) if L.lane_for_codes(codes) != L.RED else None


def screen_pdf(pdf_bytes: bytes, name: str = "attachment.pdf",
               pdfid_deadline_s: float = DEFAULT_PDFID_DEADLINE_SECONDS,
               parse_deadline_s: float = DEFAULT_PARSE_DEADLINE_SECONDS) -> dict:
    """Run both steps in one separate process (each with its own deadline) and decide the lane.

    The result also has "page_routes" (see page_routes(); None when the file
    is RED, pypdfium2 is missing or routing failed, with the reason in
    "page_routes_error"). Routes never change the lane.
    """
    steps = run_isolated_steps(_screen_steps, (pdf_bytes, name),
                               (pdfid_deadline_s, parse_deadline_s, parse_deadline_s))
    status, payload = steps[0]
    pdfid_res = payload if status == "ok" else _failed_step("pdfid", status, payload)

    if len(steps) > 1:
        status, payload = steps[1]
    else:  # the pdfid step failed and its process is gone: structure in a fresh process
        status, payload = run_isolated(structural_check, (pdf_bytes,), parse_deadline_s)
    struct_res = payload if status == "ok" else _failed_step("pypdf", status, payload)

    routes, routes_error = None, "not routed: an earlier step failed"
    if len(steps) > 2:
        status, payload = steps[2]
        routes = payload if status == "ok" else None
        routes_error = (None if routes is not None else
                        "not routed: the file is not readable" if status == "ok" else f"{status}: {payload}")

    lane, codes, reasons = decide_lane_coded(pdfid_res, struct_res)
    evidence = None
    benign = struct_res["benign"] if "benign" in struct_res else []
    if lane == LANE_GREEN and (benign or any(pdfid_res["counts"][kw]["count"]
                                             for kw in SCREEN_KEYWORDS)):
        evidence = {
            "summary": "every raw token pdfid counted lies inside stream data or is the key "
                       "of a harmless /OpenAction (open at a page); no parsed object has "
                       "these names as keys or name values otherwise",
            "objects_parsed": struct_res["objects"]["parsed"],
            "harmless_open_actions": [{k: h[k] for k in ("object", "source", "logical_path",
                                                         "value")} for h in benign],
            "tokens": [{k: t[k] for k in ("name", "offset", "hex", "inside_stream_of",
                                          "stream_filter", "explained_by")}
                       for t in struct_res["tokens"]],
        }
    return {
        "lane": lane,
        "reason_codes": codes,
        "reasons": reasons,
        "green_evidence": evidence,
        "deadlines_seconds": {"pdfid": pdfid_deadline_s, "parse": parse_deadline_s},
        "pdfid": pdfid_res,
        "structure": struct_res,
        "page_routes": routes,
        "page_routes_error": routes_error,
    }
