# Conservation: what went in, what came out

All values are copied from receipts: the ticket gate record, the build report
of build `13f7a84d-7ad3-4e36-829c-f04402e9e9ae`, and `answers/answers.json`
(`email`, `conservation`, `frozen_runs`, `readback`).

## Inputs

| Item | Size (bytes) | sha256 |
|---|---|---|
| Email (`.eml`) | 50,091,840 | `a65dec29efd2665601dd9417ecf84f124a651a520e6eb1427367a1724086a805` |
| Attachment `Financial.pdf` | 36,598,469 | `fe89016601a8cee2c78a991c6269a2227c7e395a7dfa87435008db8c4ef35369` |
| Body text/plain | 3,888 | `9ae252fea50e2174cea33b2f7285954d555fe5c58edd609ba722193236d4fba4` |
| Body text/html | 4,408 | `8acc3789638f8516df0799f6a422f7200cb917d6f05ce5f6560fbdc0054a968b` |

The email's sha256 after the final run equals its sha256 before
(`answers.json` `email.sha256_after_run`): the input was not changed.

## Gate: byte-identical recovery

Every part was cut out of the stored email bytes again and re-hashed:
**3 of 3 parts recovered byte-identical** (text/plain, text/html, PDF).

## Extraction (frozen OCR run)

| Item | Value |
|---|---|
| Pages | 254 (254 routed to OCR, 254 result files) |
| Tables | 153 (120 escalated to the second reader) |
| `FROZEN.json` sha256 | `46e3cbf33d76840cf5d3c822ffeefa6c7b1d32a0b8fcdb0a1912febb8ab1ba5a` |
| Files pinned by `FROZEN.json` and verified on use | 259 (256 outputs + 3 audit files) |
| Auxiliary files hashed in the build's binding, not listed in `FROZEN.json` | 866 (aux manifest sha256 `54d2713964aa12b649b85bfd3973934340d09b1fbca5e9bd0d4b10f339a9abbd`) |
| Errors | 0 |

## Document model and chunks

| Item | Value |
|---|---|
| Words in the source pages / words in blocks | 106,166 / 106,166 |
| Uncovered words (in no chunk and not furniture) | 0 |
| Blocks | 1,753 paragraph, 547 heading, 153 table, 104 chart, 582 other |
| Chunks in total | 3,249 |
| of which from the PDF | 3,246 (254 of 254 pages have chunks) |
| of which email messages | 3 (3 of 3 messages) |
| Chunk kinds | 1,703 paragraph, 1,117 table_row, 153 table, 151 heading, 104 chart, 18 figure_text, 3 email_message |
| Built = embedded = indexed = stored | 3,249 = 3,249 = 3,249 = 3,249 |
| Read back from the database | 3,249 texts, 3,249 vectors, 0 mismatches |
| `vectors.npy` sha256 | `a25dd387320f08ad034f353f08dd68d97bb1982f292197c2952c52f2b8f668f4` |

## Answers

| Item | Value |
|---|---|
| Questions | 10 |
| Status | 5 answered, 5 partly, 0 abstain |
| Cited chunks read back | 14 of 14 (0 missing, 0 hash mismatches) |
| Prompt sha256 (call 2) | `deab30076c0228a119bf44508d02a25000cb0a2bd2e4647e30d79830726a2180` |

The SHA-256 of every file in this pack is in `MANIFEST.sha256`.
