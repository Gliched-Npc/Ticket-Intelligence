# Task 5d progress

Rules: `test_email/` and `work/extract_run` never modified (FROZEN.json
verified at each step); fail closed; pinned; `if key in dict` only; LF;
nothing committed; nothing specific to the test document or its questions;
no rule tuned on the nine real-email answers — every fix is justified by a
generic failure reproduced on a synthetic ticket. The Ollama/fallback
configuration is not touched.

## D0. Start state

- HEAD `3b564c6` (Task 5b); Task 5c uncommitted in the working tree.
- `test_email/Financial_Review_Incoming_Email.eml` sha256
  `a65dec29efd2665601dd9417ecf84f124a651a520e6eb1427367a1724086a805`.
- `work/extract_run/FROZEN.json` sha256 `46e3cbf3…ba5a`; `verify()`: 259 files.
- Read first: `docs/STATE.md`, `docs/5b_progress.md`, `docs/5c_progress.md`,
  `README.md`.

### The "£" read as "�" in Task 5c (D9 question, answered first)

Traced through the scanned run `work/extract_runs/b5fe0cbd1ba6be35`, page 2:
- `words.json` (OCR output): bytes `C2 A3` = UTF-8 "£". OCR read it correctly.
- The stored chunk in `tg.chunks`: the character is U+00A3 ("£"). Correct.
- The "�" came from how the 5c check printed it: `python -c` without
  `sys.stdout.reconfigure` writes cp1252 (`sys.stdout.encoding` = cp1252 on
  this machine); the byte `0xA3` alone is invalid UTF-8 in the Git Bash
  terminal and is shown as "�".

Verdict: a display encoding bug in an ad-hoc check command, not an OCR error
and not a data error. Nothing in the pipeline changes.
