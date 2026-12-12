# Security evidence

## Scanner

ClamAV 1.4.7 `clamd` in Docker (image
`clamav/clamav@sha256:918b668d…8a83`), reached by the `INSTREAM` command on
127.0.0.1:3310. The scanner is reported by its **signature database
version**: a version number of the daily database, **not a count of
signatures**.

The real email went through the gate twice, in two scanner sessions:

| | Final-answer ticket `592db799…` | Dashboard ticket `c6bbaac3…` |
|---|---|---|
| Session start (UTC) | 2026-12-11T16:08:53 | 2026-12-12T14:29:27 |
| Scanner reply | `ClamAV 1.4.7/28207/Thu Dec 10 06:26:00 2026` | `ClamAV 1.4.7/28208/Fri Dec 11 06:28:04 2026` |
| Signature database version | 28207 | 28208 |
| Session trusted | yes | yes |
| EICAR canary | `INFECTED`, `Eicar-Test-Signature` (`stream: Eicar-Test-Signature FOUND`) | same |
| Whole-email scan (50,091,840 bytes) | `CLEAN`, 58,077 ms, attempt 1 | `CLEAN`, 58,327 ms, attempt 1 |
| Part scans | text/plain 30 ms, text/html 15 ms, PDF 579 ms, all `CLEAN` | 14 ms, 16 ms, 625 ms, all `CLEAN` |
| Ticket lane | GREEN | GREEN |
| Part lanes | 3 × GREEN | 3 × GREEN |
| Byte-identical recovery | 3 of 3 | 3 of 3 |

The task brief gave database version 28208 for "the gate record for the real
email". That is the dashboard ticket's record. The ticket whose answers are
submitted was gated a day earlier, with database version 28207. Both are
shown above.

## What a trusted session needs

The gate scans nothing unless all of these hold (project README, "Run an email
through the gate"):

- the clamd host is loopback, the compose service `clamav`, or explicitly
  allowed; the scan deadline is at most 1800 s (600 s was used);
- the settings clamd actually loaded (from `clamconf` in the container and the
  startup log) include `AlertExceedsMax yes` and stream, file and scan limits
  of at least 100 MiB. Loaded here: StreamMaxLength 209,715,200,
  MaxFileSize 209,715,200, MaxScanSize 524,288,000, AlertExceedsMax yes
  (settings sha256 `d09195ec…08df`);
- the image digest is read from the running container;
- an EICAR test string, **built in memory and never written to disk**, is
  sent over the same host and port and must be detected.

## PDF screen (after ClamAV)

Lane GREEN with no reason codes. pdfid 0.2.7 (package 1.1.3) counts risky
names; pypdf 7.3.1 parses the structure to check where they occur. pdfid
counted `/JS` 1 and `/AA` 5. The structure pass parsed 2,182 objects and
located 1,670 streams; 0 of these tokens lie outside stream data, and no
parsed object uses those names as keys or name values. So they are bytes
inside compressed streams, not active PDF features. Each step runs in its own
process with a deadline (pdfid 300 s, parse 120 s); a timeout makes the PDF
RED (since task 7; it was AMBER when this pack's ticket was gated).

## Lanes

Since task 7 (`docs/7_progress.md`, migration 011) the reason codes decide
the lane, and no person can set or relax one: the database refuses every
human lane decision.

- **GREEN**: scanned clean, screened clean; read.
- **AMBER** ("not sure"): clean, but with a code from a fixed list (active
  PDF content, unexplained tokens, parser problems, unreadable objects, type
  label not matching the bytes, decode defect). Read, and every chunk and
  every answer that cites it carries the codes as flags. The database
  refuses an AMBER chunk without its flags.
- **RED** ("don't touch"): infected, executable, archive, unsupported type,
  encrypted, pdfid or parse failure or timeout, any unknown code; never
  read. RED is final.
- **PENDING → NEEDS_ATTENTION**: a failure that may be temporary is retried
  (3 attempts or 1,800 s, whichever comes first), then the item is never read.

## Tests that cover fail-closed behaviour

Run for this pack on 12 Dec 2026: `tests/test_clamd_failclosed.py` and
`tests/test_pdf_screen.py`, **66 passed, 1 skipped** (the live-clamd test
needs `CLAMD_TESTS=1`). The tests use a fake clamd, so they run without
Docker.

`tests/test_clamd_failclosed.py`: unreachable scanner, timeout waiting for
the verdict, timeout while sending, stream size limit, max file size alert,
garbage reply, odd replies never read as clean, canary not detected means an
untrusted session, host allow-list, non-loopback host refused unless allowed,
deadline maximum, weak loaded settings, clamconf disagreeing with the running
clamd, settings unavailable, a file over the loaded stream limit is not sent,
signature database change during a scan, receipts carry no paths.

`tests/test_pipeline.py` (not run for this pack): an infected part is RED and
quarantined while the others are released; the vault refuses quarantined
bytes; the lanes module has no release path for RED; an infected email that
no part explains makes the ticket RED; a temporary door failure is retried,
then NEEDS_ATTENTION, and the email is not split; a final door failure is RED
and not split; an untrusted session scans nothing; a part that is not
admitted is RED and never read; a pending deadline stops retries; a
transient failure never passes a lane; duplicates are re-scanned when the
signature database changes.

`tests/test_pdf_screen.py`: an open action that runs anything, truncation,
hex-obfuscated keys, keys hidden in compressed object streams, orphan
objects and annotation actions give AMBER. Encryption, parser and pdfid
timeouts, not-a-PDF and a crashed worker give a failure code, which is RED
(task 7). A catalog `/OpenAction` that only names a page to open at is
GREEN, with the reason recorded (task 7, step 1).

`tests/test_receipts.py` (not run for this pack): RED and NEEDS_ATTENTION
tickets get a run folder with the gate record and `stopped.json`, with the
EICAR canary built in memory.
