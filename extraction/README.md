# extraction/ — copy of the scanned-PDF extraction code

This folder is a **copy for reproducibility and review** of the code in
`work/extract/` (the code that produced the frozen run `work/extract_run`
and the per-PDF runs under `work/extract_runs/`). Only code is copied: no
run directories, crops, page images, PDFs, models or virtual environments.
Nothing under `work/` was changed or deleted to make this copy.

`MANIFEST.json` lists every file with the sha256 of the `work/extract/`
original and of this copy. Eight files were byte-identical; six had CRLF
line endings and were converted to LF (the repository rule) — nothing else
changed in them. Note: the stage cache keys (`common.stage1_hash`,
`analysis_hash`, `stage2_hash`) hash the worker source bytes, so a run
launched from this copy gets different keys from a run launched from
`work/extract/` and will not reuse an existing run's cached pages.

## How it is launched

The pipeline launches it from `work/extract/` (not from this copy):
`scripts/answer_ticket.py` calls it for a released PDF part that has no
text layer and no frozen run yet:

```
work/.venv/Scripts/python.exe -I work/extract/controller.py --run work/extract_runs/<pdf sha256[:16]> --pdf <pdf> --budget-hours <h>
work/.venv/Scripts/python.exe -I work/extract/audit.py  <run> --select
work/.venv/Scripts/python.exe -I work/extract/freeze.py <run>            # writes FROZEN.json
```

`controller.py` routes every page (TEXT / SCANNED / MIXED / BLANK), reads
text pages from the text layer, runs stage 1 (`stage1_worker.py` in
`work/.venv-paddle`: orientation, layout, OCR, table regions) on scanned
and mixed pages, rebuilds and checks tables (`tables_rebuild.py`,
`analyse.py`), and sends escalated tables to stage 2 (`stage2_worker.py` in
`work/.venv`: PaddleOCR-VL). Every step is idempotent and resumable;
`audit.py --select` applies the reading-selection rule; `freeze.py` writes
`FROZEN.json` (pins, hashes of every result file), which
`ticketgate.adapters.FrozenRunAdapter` verifies before reading a run.

`common.WORK` is the parent of the script's folder, so the code expects
`models/` (pinned model snapshots, see `common.PINS`), `.venv/` and
`.venv-paddle/` beside it: it runs as-is from `work/extract/`. To run this
copy, place it in a folder that has those three siblings (or copy them),
and pass `--run` and `--pdf` explicitly; both are required.

Other files: `audit.py`, `rowcheck_sample.py` (reports), `rebuild_offline.py`
(re-run the table analysis without OCR), `pixfeat.py` (pixel features for
the router), `visual_read.py` (colour matrices, timelines and block charts,
diagrams and, with `figure_values.py` and `shape_text.py`, the named values of infographics,
with `colour_table.py` tables whose cells hold a text and a colour from the key,
`line_trace.py` follows
dashed lines and arrowheads, `read_again.py` reads every line a second time from a sharper image, `letter_shapes.py` spells the lines of a printed-to-PDF file (no text, but every letter drawn) from the outlines of their letters, `missed_tables.py` finds tables the layout model took for loose text (rows of numbers in the same columns), `strips.py` reads time lines whose labels stand on one strip, `signs.py` gives the small signs on the events of a time line the meaning they have in the key the document prints (it runs once all pages are read),
written to `visual.json` per page by stage 1; checked by `test_visual_read.py`), `vram.py` (GPU memory checks), `test_router.py` and
`test_report.py` (stand-alone checks of the router and report; not part of
the repository test suite, which runs `tests/` only).

## What changed from the original (Task 5c, generic path and page count)

The original was written for one 254-page PDF at a fixed path. The changes
(made in Task 5c; diffs against the saved originals):

- `common.py`: removed `PDF = WORK / "pdf" / "Financial.pdf"` and
  `EXPECTED_PAGES = 254`; added `n_pages(run)`, which reads the page count
  the controller recorded from the PDF itself (`manifest.json`
  `pages_pypdfium2`) and fails if it is missing. Docstrings no longer say
  254.
- `controller.py`: `--run` and `--pdf` are required (no default document);
  the page-count check is "pypdf and pypdfium2 agree and ≥ 1" instead of
  "both equal 254".
- `audit.py`, `freeze.py`, `rowcheck_sample.py`: loop over
  `C.n_pages(run)` pages instead of `C.EXPECTED_PAGES`.

Not changed (stated plainly): the rest of the code is as it was in Task 3/4.
It uses `dict.get(...)` in many places; the repository's `if key in dict`
rule and its source scans (`tests/test_no_dict_get.py`,
`tests/test_no_document_specifics.py`) cover `ticketgate/`, `scripts/`,
`tests/` and `db/`, not this copy. A docstring in `test_router.py` still
names the original test PDF.
