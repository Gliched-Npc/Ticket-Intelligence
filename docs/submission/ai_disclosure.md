# AI disclosure

## External AI provider: Google Gemini (free tier)

| Model | Used for | Live calls sent | of which failed | Prompt bytes sent (prompt + system prompt) | Tokens in (successful calls) |
|---|---|---|---|---|---|
| `gemini-3.5-flash-lite` | testing and development runs, the dashboard end-to-end run | 21 | 9 (HTTP 503 "model is currently experiencing high demand") | 2,473,783 | 330,285 |
| `gemini-3.8-flash` | the final answer run | 5 | 0 | 607,030 | 217,930 |
| **Total** | | **26** | **9** | **3,080,813** | **548,215** |

Source: the append-only call record `tg.llm_calls` in the main database,
rows with `sent = true` and provider `gemini`, read on 12 Dec 2026 (all live
calls are dated 2026-12-12). The three test databases hold no Gemini rows.
The 9 failed calls count as sent because the prompt was transmitted before the
provider answered with 503.

By ticket:

- Real assessment email: 22 of the 26 calls. Flash-Lite 15 (ticket
  `592db799…`: 2 extract, 4 answer, 9 failed answer) and 2 (dashboard ticket
  `c6bbaac3…`: 1 extract, 1 answer). Flash 5 (ticket `592db799…`: 2 extract,
  2 answer, 1 answer repair).
- Synthetic test emails (a jailbreak ticket and an unseen-input ticket): 4
  Flash-Lite calls.

**The final answers.** Run `20261212T161406Z-c346d9` sent nothing. Its 3
calls (extract, answer, answer repair) are replays of 3 recorded live
`gemini-3.8-flash` calls made on 2026-12-12 between 13:09 and 13:16 UTC
(`answers.json` → `disclosure`: `calls_sent` 0, `calls_replayed` 3, bytes
sent 0). Each replay row in `tg.llm_calls` names its original call
(`replay_of`), and each original has `sent = true`, outcome `ok`.

**What was sent.** For the real email: the text of the assessment email
thread (call 1, and as evidence in call 2) and text chunks of the attached HM
Treasury Annual Report and Accounts 2024-25, a public document (call 2). For
the synthetic tickets: synthetic email text and synthetic document text. For the
submitted answers no images were sent. Chart reading was off; it is still
off by default (`--read-charts`, or the dashboard switch under Advanced).
On 13 Dec 2026 it was tried once on the real ticket after the submission.
Two chart crops of the public report (the page-7 "at a glance" graphic and
Figure 2 on page 49) were sent to gemini-3.5-flash-lite: run
`20261213T055330Z-fe7cb2`. The
API key is never placed in a prompt; a prompt that contains it is refused.

**Cost.** 0. Free tier, no billing account.

**Use of submitted content.** On the unpaid free tier, Google may use
submitted content to improve its products (per Google's free-tier terms, not
re-checked here). Only the public report and the
assessment email were sent.

**Replay with no network.** The final answers can be reproduced with no
network and no API key; the command is in `runbook.md`. This needs the
original email file and the database that holds the call record. Neither is
in this pack.

## Local models (no data leaves the machine)

Licences are as pinned or recorded in the repository, not from memory, except
PaddleOCR-VL, whose licence was checked on its model card.

| Model | Role | Pin | Licence (as recorded in the repo) |
|---|---|---|---|
| `qwen2.5:7b-instruct-q4_K_M` (Ollama) | Fallback answer model, **small tickets only** (prompt budget 5,500 tokens; it cannot take the real ticket's prompt) | digest `845dbda0…697e`, weights `sha256:2bada8a7…3730` (`config/llm.json`) | Apache License 2.0, read from the model's licence layer; licence text sha256 `832dd9e0…e92e` |
| `BAAI/bge-m3` | Embeddings | revision `5617a9f6…b181`, model file hashes in the build report | MIT (Hugging Face model card metadata), `ticketgate/embedding.py` |
| `BAAI/bge-reranker-v2-m3` | Reranking | revision `953dc6f6…d41e` | Apache-2.0 (Hugging Face model card metadata), `ticketgate/rerank.py` |
| PaddlePaddle/PaddleOCR-VL | Table reading in OCR extraction; re-reads identifiers | revision pinned in `FROZEN.json` | Apache-2.0 (checked on its model card, 12 Dec 2026) |
| PaddleOCR models (PP-DocLayout-L, PP-OCRv5_server_det/rec, PP-LCNet ×2, SLANeXt ×2, RT-DETR-L ×2, UVDoc) | OCR extraction | revisions pinned in `FROZEN.json` | **not verified** (not recorded in the repo's pins) |

Ollama calls recorded in `tg.llm_calls`: 4 (2 extract, 2 answer), on
synthetic test tickets only.

**Considered and rejected:** `llama3.1:8b` (Ollama, digest `46e0c10c…666e`),
Llama 3.1 Community License (licence text sha256 `0ba8f0e3…a177`). Rejected
on 2026-12-12 on licence grounds: it is not an open-source licence
(Acceptable Use Policy, 700M monthly-user clause, attribution duties), which
conflicts with the project rule "open source only".

