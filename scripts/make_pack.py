"""Build the submission pack (Task 9) from files that already exist.

    .venv/Scripts/python -I scripts/make_pack.py --run out/<ticket>/<run-id>
        [--src docs/submission] [--out submission] [--zip submission_<run-id>.zip]
        [--with-page-images] [--scrub WORD ...]

Copies, never changes, its inputs:

- from the run folder (read-only): answers.md, answers.json and review.md to
  answers/; extraction_summary.json, retrieval_receipts.json and
  identifier_rereads.json to receipts/; the cited page images to
  answers/pages/ only with --with-page-images;
- from --src: the hand-written pack pages (*.md); review_by_human.md goes to
  answers/, the rest to the pack root.

Every text file is written with LF endings, with absolute paths replaced by
"[path]" and the user name, machine name and any --scrub word replaced by
"[user]". The build then refuses (exit 2, and the pack is removed) if any file
is an email, a PDF, a .env file or comes from work/, is over 5 MB, or still
holds an absolute path, a scrubbed word or a key-shaped string. Last it writes
MANIFEST.sha256 (every other file) and a zip with fixed timestamps.

No network, no database, no GPU.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile

MAX_BYTES = 5 * 1024 * 1024
PATH_MARK = "[path]"
WORD_MARK = "[user]"
MANIFEST = "MANIFEST.sha256"
ZIP_TIME = (1980, 1, 1, 0, 0, 0)

RUN_FILES = [
    ("answers.md", "answers/answers.md"),
    ("answers.json", "answers/answers.json"),
    ("review.md", "answers/review.md"),
    ("extraction_summary.json", "receipts/extraction_summary.json"),
    ("retrieval_receipts.json", "receipts/retrieval_receipts.json"),
    ("identifier_rereads.json", "receipts/identifier_rereads.json"),
]
REQUIRED_RUN_FILES = {"answers.md", "answers.json", "review.md"}
REQUIRED_DOCS = ["README.md", "review_by_human.md", "stage_reports.md", "conservation.md", "timings.md",
                 "hardware_software.md", "ai_disclosure.md", "security_evidence.md", "limitations.md",
                 "runbook.md"]
DOC_DEST = {"review_by_human.md": "answers/review_by_human.md"}

_ABS_PATHS = [
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|,;)\]`]*"),                 # C:\... C:/...
    re.compile(r"\\\\[A-Za-z0-9_.$\-]+\\[^\s\"'<>|,;)\]`]*"),                         # \\server\share
    re.compile(r"(?<![\w.:/~-])/(?:home|Users|root|mnt|c|d|private|var/folders)/[^\s\"'<>|,;)\]`]*"),
]
_KEYS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),                                         # Google API key
    re.compile(r"\bsk-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]+:[^\s/@]+@", re.IGNORECASE),        # URL with credentials
    re.compile(r"(?i)\b[\w\-]*(?:password|passwd|secret|token|api[_\-]?key)[\w\-]*\s*=\s*(?!<)[^\s<`|]+"),
    re.compile(r"(?i)\"[\w\-]*(?:password|passwd|secret|api[_\-]?key)[\w\-]*\"\s*:\s*\"[^\"]+\""),
]
_FORBIDDEN_EXT = (".eml", ".pdf", ".msg", ".npy", ".jsonl")


class PackError(Exception):
    pass


def default_scrub_words(extra: list[str]) -> list[str]:
    words = list(extra)
    for name in ("USERNAME", "USER", "COMPUTERNAME", "HOSTNAME"):
        if name in os.environ:
            words.append(os.environ[name])
    words.append(os.path.basename(os.path.expanduser("~")))
    out = []
    for w in words:
        w = w.strip()
        if len(w) >= 3 and w.lower() not in {x.lower() for x in out}:
            out.append(w)
    return out


def scrub_text(s: str, words: list[str]) -> str:
    for p in _ABS_PATHS:
        s = p.sub(PATH_MARK, s)
    for w in words:
        s = re.sub(re.escape(w), WORD_MARK, s, flags=re.IGNORECASE)
    return s


def _scrub_obj(obj, words: list[str]):
    if isinstance(obj, dict):
        return {scrub_text(k, words): _scrub_obj(v, words) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_obj(v, words) for v in obj]
    if isinstance(obj, str):
        return scrub_text(obj, words)
    return obj


def _strings(obj) -> list[str]:
    if isinstance(obj, dict):
        return [s for k, v in obj.items() for s in [k] + _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return [obj] if isinstance(obj, str) else []


def problems_in_text(rel: str, text: str, words: list[str]) -> list[str]:
    """Absolute paths and scrubbed words are looked for in the text as read: for
    JSON, in its decoded strings (raw JSON doubles every backslash). Key shapes
    are looked for in both."""
    found = []
    plain = text
    if rel.lower().endswith(".json"):
        try:
            plain = "\n".join(_strings(json.loads(text)))
        except ValueError:
            plain = text
    for p in _ABS_PATHS:
        for m in p.finditer(plain):
            found.append(f"{rel}: absolute path {m.group(0)[:40]!r}")
    for w in words:
        if re.search(re.escape(w), plain, flags=re.IGNORECASE):
            found.append(f"{rel}: scrubbed word still present")
    for p in _KEYS:
        if p.search(text) or p.search(plain):
            found.append(f"{rel}: key-shaped string ({p.pattern[:30]}...)")
    return found


def forbidden_name(rel: str) -> bool:
    parts = rel.replace("\\", "/").lower().split("/")
    name = parts[-1]
    return (name.endswith(_FORBIDDEN_EXT) or name == ".env" or name.startswith(".env.")
            or "work" in parts[:-1])


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _copy_text(src: str, dst: str, words: list[str]) -> None:
    with open(src, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if src.lower().endswith(".json"):
        obj = json.loads(text)
        clean = _scrub_obj(obj, words)
        if clean != obj:
            text = json.dumps(clean, ensure_ascii=False, indent=1) + "\n"
    else:
        text = scrub_text(text, words)
    _write_text(dst, text)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _files(root: str) -> list[str]:
    out = []
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            out.append(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return sorted(out)


def check_pack(out_dir: str, words: list[str]) -> list[str]:
    found = []
    for rel in _files(out_dir):
        path = os.path.join(out_dir, rel)
        if forbidden_name(rel):
            found.append(f"{rel}: forbidden file type or location")
        if os.path.getsize(path) > MAX_BYTES:
            found.append(f"{rel}: over 5 MB ({os.path.getsize(path)} bytes)")
        if rel.lower().endswith(".png"):
            continue
        with open(path, "rb") as fh:
            raw = fh.read()
        if b"\r" in raw:
            found.append(f"{rel}: CR line ending")
        found += problems_in_text(rel, raw.decode("utf-8"), words)
        if rel.lower().endswith(".json"):
            try:
                json.loads(raw.decode("utf-8"))
            except ValueError as e:
                found.append(f"{rel}: not valid JSON ({e})")
    return found


def write_manifest(out_dir: str) -> str:
    lines = [f"{sha256_file(os.path.join(out_dir, rel))}  {rel}\n" for rel in _files(out_dir) if rel != MANIFEST]
    path = os.path.join(out_dir, MANIFEST)
    _write_text(path, "".join(lines))
    return path


def write_zip(out_dir: str, zip_path: str) -> None:
    top = os.path.basename(os.path.normpath(out_dir))
    tmp = zip_path + ".partial"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in _files(out_dir):
            info = zipfile.ZipInfo(f"{top}/{rel}", date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(os.path.join(out_dir, rel), "rb") as fh:
                zf.writestr(info, fh.read())
    os.replace(tmp, zip_path)


def _prepare_out(out_dir: str) -> None:
    if os.path.exists(out_dir):
        if os.listdir(out_dir) and not os.path.exists(os.path.join(out_dir, MANIFEST)):
            raise PackError(f"refusing to replace {out_dir}: not empty and not a pack (no {MANIFEST})")
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)


def build(run_dir: str, src_dir: str, out_dir: str, zip_path: str, *, with_page_images: bool = False,
          words: list[str] | None = None) -> dict:
    words = list(words) if words is not None else default_scrub_words([])
    if not os.path.isdir(run_dir):
        raise PackError(f"run folder not found: {run_dir}")
    for name in REQUIRED_RUN_FILES:
        if not os.path.isfile(os.path.join(run_dir, name)):
            raise PackError(f"run folder has no {name}")
    for name in REQUIRED_DOCS:
        if not os.path.isfile(os.path.join(src_dir, name)):
            raise PackError(f"pack source has no {name}")

    _prepare_out(out_dir)
    try:
        copied = []
        for name, dest in RUN_FILES:
            src = os.path.join(run_dir, name)
            if os.path.isfile(src):
                _copy_text(src, os.path.join(out_dir, dest), words)
                copied.append(dest)
        for name in sorted(os.listdir(src_dir)):
            if name.endswith(".md"):
                dest = DOC_DEST[name] if name in DOC_DEST else name
                _copy_text(os.path.join(src_dir, name), os.path.join(out_dir, dest), words)
                copied.append(dest)
        pages = os.path.join(run_dir, "pages")
        n_pages = 0
        if with_page_images and os.path.isdir(pages):
            os.makedirs(os.path.join(out_dir, "answers", "pages"), exist_ok=True)
            for name in sorted(os.listdir(pages)):
                if name.lower().endswith(".png"):
                    shutil.copyfile(os.path.join(pages, name), os.path.join(out_dir, "answers", "pages", name))
                    n_pages += 1
        found = check_pack(out_dir, words)
        if found:
            raise PackError("pack refused:\n" + "\n".join(found))
        write_manifest(out_dir)
        write_zip(out_dir, zip_path)
    except Exception:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    files = _files(out_dir)
    return {"out": out_dir, "zip": zip_path, "files": len(files), "page_images": n_pages,
            "bytes": sum(os.path.getsize(os.path.join(out_dir, f)) for f in files),
            "zip_bytes": os.path.getsize(zip_path), "zip_sha256": sha256_file(zip_path),
            "scrubbed_words": len(words)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True, help="final run folder out/<ticket>/<run-id> (read only)")
    ap.add_argument("--src", default=os.path.join("docs", "submission"))
    ap.add_argument("--out", default="submission")
    ap.add_argument("--zip", default=None, help="default: submission_<run-id>.zip beside --out")
    ap.add_argument("--with-page-images", action="store_true")
    ap.add_argument("--scrub", action="append", default=[], help="another word to scrub (repeatable)")
    args = ap.parse_args(argv)
    zip_path = args.zip
    if zip_path is None:
        run_id = os.path.basename(os.path.normpath(args.run))
        zip_path = os.path.join(os.path.dirname(os.path.abspath(args.out)), f"submission_{run_id}.zip")
    try:
        summary = build(args.run, args.src, args.out, zip_path, with_page_images=args.with_page_images,
                        words=default_scrub_words(args.scrub))
    except PackError as e:
        print(str(e), file=sys.stderr)
        return 2
    summary["out"] = os.path.basename(os.path.normpath(summary["out"]))
    summary["zip"] = os.path.basename(summary["zip"])
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
