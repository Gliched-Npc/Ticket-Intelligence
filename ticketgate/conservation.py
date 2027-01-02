"""Conservation checks: nothing is lost between stages. They fail loudly.

check_model       (after M2) every source word lands in exactly one block;
                  every page has blocks or an explicit reason.
check_chunks      (after M3) every page has a chunk or an explicit reason;
                  every word of a text or table block appears in some chunk
                  of its page (uncovered words are listed).
check_email       every message has a chunk; every leaf part has a chunk or
                  a recorded reason; chunk -> part -> .eml hashes agree.
check_identities  (after M5 / M6) chunk id SETS are compared, not counts:
                  built == stored == embedded == indexed.
"""

from __future__ import annotations

import re

from ticketgate import docmodel as D

TEXT_KINDS = (D.KIND_HEADING, D.KIND_PARAGRAPH, D.KIND_TABLE)


class ConservationError(Exception):
    def __init__(self, check: str, report: dict):
        self.check = check
        self.report = report
        super().__init__(f"conservation check {check!r} failed: {_summary(report)}")


def _summary(report: dict) -> str:
    keys = [k for k in report if k.startswith("n_") or k in ("problems",)]
    return ", ".join(f"{k}={report[k]}" for k in keys)[:2000]


def check_model(doc: D.Document) -> dict:
    problems = []
    per_page = []
    for p in doc.pages:
        n_block_words = sum(len(b.words) for b in p.blocks)
        if n_block_words != p.n_source_words:
            problems.append(f"page {p.physical}: {p.n_source_words} source words, "
                            f"{n_block_words} in blocks")
        if not p.blocks and not p.blank and p.route not in ("NEEDS_OCR",):
            problems.append(f"page {p.physical}: no blocks and no reason")
        if p.route == "NEEDS_OCR":
            problems.append(f"page {p.physical}: needs OCR, no OCR source given")
        per_page.append((p.physical, p.n_source_words, n_block_words))
    report = {"n_pages": len(doc.pages),
              "n_source_words": sum(x[1] for x in per_page),
              "n_block_words": sum(x[2] for x in per_page),
              "n_blank_pages": sum(1 for p in doc.pages if p.blank),
              "n_problems": len(problems), "problems": problems[:50]}
    if problems:
        raise ConservationError("model", report)
    return report


def word_is_stored(word: str, hay: str) -> bool:
    """hay: the stored text in lower case. A word broken at the end of a line counts when all its parts are stored: its
    hidden hyphen may be written out or gone. Not so with digits: "2024-25" is no "2024" and "25"."""
    w, plain = word.lower(), D.clean_text(word).lower()
    if any(x in hay for x in (w, plain, re.sub(f"[{D.HIDDEN_HYPHEN}]", "-", plain))):
        return True
    parts = [x for x in re.split(f"[{D.HIDDEN_HYPHEN}]|-$", plain) if x]
    return bool(parts) and parts != [plain] and not any(ch.isdigit() for ch in w) and all(x in hay for x in parts)


def check_chunks(doc: D.Document, chunks: list, skipped_blocks: list[dict]) -> dict:
    by_page: dict[int, list] = {}
    for c in chunks:
        if c.document_key == doc.document_key and c.page_physical is not None:
            by_page.setdefault(c.page_physical, []).append(c)
    problems = []
    reasons = {}
    uncovered: list[dict] = []
    n_words = 0
    n_furniture = 0
    for p in doc.pages:
        cs = by_page[p.physical] if p.physical in by_page else []
        if not cs:
            if p.blank:
                reasons[p.physical] = "blank: " + "; ".join(p.notes)
            elif p.blocks and all(D.FLAG_RUNNING in b.flags or b.label in D.FURNITURE_LABELS
                                  for b in p.blocks):
                reasons[p.physical] = "page furniture only (running headers/footers, header/footer/number regions)"
            else:
                problems.append(f"page {p.physical}: no chunk and no reason")
        hay = "\n".join(c.text for c in cs).lower() + "\n" + "\n".join(c.text_norm for c in cs).lower()
        for b in p.blocks:
            if b.label in D.FURNITURE_LABELS:        # metadata, not chunk text (B3)
                n_furniture += len(b.words)
                continue
            if b.kind not in TEXT_KINDS:
                continue
            for w in b.words:
                n_words += 1
                if not word_is_stored(w, hay):
                    uncovered.append({"page": p.physical, "block": b.block_id, "word": w})
    if uncovered:
        problems.append(f"{len(uncovered)} words of text/table blocks are in no chunk")
    charts_only = sorted(p.physical for p in doc.pages
                         if p.blocks and all(b.kind == D.KIND_CHART or D.FLAG_RUNNING in b.flags
                                             or b.label in D.FURNITURE_LABELS for b in p.blocks))
    report = {"n_pages": len(doc.pages),
              "n_pages_with_chunks": sum(1 for p in doc.pages if p.physical in by_page),
              "n_pages_with_reason": len(reasons), "page_reasons": reasons,
              "chart_only_pages": charts_only,
              "n_text_table_words": n_words, "n_uncovered_words": len(uncovered),
              "n_furniture_words": n_furniture,
              "uncovered_sample": uncovered[:30],
              "n_skipped_blocks": len(skipped_blocks),
              "n_problems": len(problems), "problems": problems[:50]}
    if problems:
        raise ConservationError("chunks", report)
    return report


def check_email(*, email_sha256: str, messages: list, parts: list, chunks: list,
                part_reasons: dict[str, str], released_sha: dict[str, str]) -> dict:
    """released_sha: part_id -> sha256 of the bytes the gate returned (recomputed)."""
    problems = []
    msg_with_chunk = {c.message_ref for c in chunks if c.kind == "email_message"}
    missing_msg = [m.message_ref for m in messages if m.message_ref not in msg_with_chunk]
    if missing_msg:
        problems.append(f"{len(missing_msg)} messages without a chunk")
    part_sha = {p.part_id: p.sha256 for p in parts}
    chunked_parts = {c.part_id for c in chunks}
    leaf = [p for p in parts if p.kind == "leaf"]
    no_chunk = [p.part_id for p in leaf if p.part_id not in chunked_parts
                and p.part_id not in part_reasons]
    if no_chunk:
        problems.append(f"{len(no_chunk)} leaf parts with neither a chunk nor a reason")
    bad_chain = []
    for c in chunks:
        if c.part_id not in part_sha:
            bad_chain.append(f"chunk {c.chunk_id}: part {c.part_id} not in the ticket")
        elif part_sha[c.part_id] != c.part_sha256:
            bad_chain.append(f"chunk {c.chunk_id}: part sha differs from the part record")
    for pid, sha in released_sha.items():
        if pid not in part_sha or part_sha[pid] != sha:
            bad_chain.append(f"part {pid}: released bytes hash differs from the part record")
    if bad_chain:
        problems.append(f"{len(bad_chain)} hash-chain breaks")
    report = {"email_sha256": email_sha256, "n_messages": len(messages),
              "n_messages_with_chunk": len(msg_with_chunk & {m.message_ref for m in messages}),
              "n_leaf_parts": len(leaf),
              "n_leaf_parts_with_chunk": sum(1 for p in leaf if p.part_id in chunked_parts),
              "part_reasons": part_reasons, "n_released_parts_rehashed": len(released_sha),
              "n_chain_breaks": len(bad_chain), "chain_breaks": bad_chain[:20],
              "n_problems": len(problems), "problems": problems}
    if problems:
        raise ConservationError("email", report)
    return report


def check_identities(stage_sets: dict[str, set], *, hashes: dict[str, dict] | None = None) -> dict:
    """stage_sets: stage name -> set of chunk ids. All sets must be equal.
    hashes: stage name -> {chunk_id: text_sha256}; all must agree per id."""
    names = list(stage_sets)
    ref = stage_sets[names[0]]
    problems = []
    diffs = {}
    for n in names[1:]:
        s = stage_sets[n]
        only_ref = ref - s
        only_n = s - ref
        if only_ref or only_n:
            diffs[f"{names[0]}-{n}"] = sorted(only_ref)[:10]
            diffs[f"{n}-{names[0]}"] = sorted(only_n)[:10]
            problems.append(f"{names[0]} vs {n}: {len(only_ref)} missing, {len(only_n)} extra")
    hash_bad = 0
    if hashes:
        hn = list(hashes)
        for cid in ref:
            vals = {hashes[h][cid] if cid in hashes[h] else None for h in hn}
            if len(vals) != 1 or None in vals:
                hash_bad += 1
        if hash_bad:
            problems.append(f"{hash_bad} chunks whose hashes differ between stages")
    report = {"stages": {n: len(stage_sets[n]) for n in names}, "n_hash_mismatch": hash_bad,
              "set_differences": diffs, "n_problems": len(problems), "problems": problems}
    if problems:
        raise ConservationError("identities", report)
    return report
