# Hardware and software

## Commands run for this pack (read-only, 12 Dec 2026)

The output is copied as printed. Lines that name the machine's manufacturer
or BIOS are withheld because the manufacturer's name is also the Windows
account name.

`systeminfo` (selected lines):

```
OS Name:                       Microsoft Windows 11 Home Single Language
OS Version:                    10.0.26300 N/A Build 26300
System Manufacturer:           [withheld]
System Model:                  [withheld]
System Type:                   x64-based PC
Processor(s):                  1 Processor(s) Installed.
                               [01]: AMD64 Family 25 Model 68 Stepping 1 AuthenticAMD ~3100 Mhz
Total Physical Memory:         24,261 MB
```

`nvidia-smi --query-gpu=name,driver_version,memory.total,compute_cap --format=csv`:

```
name, driver_version, memory.total [MiB], compute_cap
NVIDIA GeForce RTX 4060 Laptop GPU, 617.14, 8188 MiB, 8.9
```

`docker --version` and `docker compose version`:

```
Docker version 29.3.0, build 5927d80
Docker Compose version v5.1.0
```

`python --version` (system) and `.venv/Scripts/python --version` (pipeline):

```
Python 3.11.9
Python 3.11.9
```

`wmic cpu get name`: **not available**. `wmic` is not installed on this
Windows build (`The term 'wmic' is not recognized`). The same value was read
with `(Get-CimInstance Win32_Processor).Name`:

```
AMD Ryzen 7 7435HS
```

## Run record of the final run

From `answers/answers.json` → `run_record` (recorded 2026-12-12T15:31:17Z):
CPU AMD Ryzen 7 7435HS, 16 logical cores; RAM 25,439,199,232 bytes; GPU
NVIDIA GeForce RTX 4060 Laptop GPU, 8188 MiB, driver 617.14; OS
Windows-10-10.0.26300 (Python's name for this Windows 11 build); CPython
3.11.9 in a virtual environment.

## Services (Docker, pinned by digest in `docker-compose.yml`)

| Service | Image | Version |
|---|---|---|
| postgres | `pgvector/pgvector@sha256:3e8b3adfd27b5707128f60956f62a793c3c9326ea8cfaf0eab7adccb5d700b21` | PostgreSQL 17.8 with pgvector 0.8.1 (per the project README) |
| clamav | `clamav/clamav@sha256:918b668d446b43590ab99ed418b987b38dd8785a938a8d6e15f6836961458a83` | ClamAV 1.4.7 (from the scanner's VERSION reply) |

## Python packages (from the lock files, pinned by version and SHA-256)

`requirements.txt` (gate and pipeline): pdfid 1.1.3, pypdf 7.3.1,
psycopg 3.3.10, psycopg-binary 3.3.10, typing-extensions 4.16.0,
tzdata 2026.6, pypdfium2 5.7.1, numpy 2.4.6.

`requirements-dev.txt`: pytest 9.2.0, colorama 0.4.6, iniconfig 2.3.1,
packaging 26.4, pluggy 1.7.0, pygments 2.21.0.

`requirements-llm.txt` (Gemini client): google-genai 3.9.0, google-auth
2.63.5, httpx2 2.18.1, httpcore2 2.18.1, pydantic 2.14.4, pydantic-core
2.50.5, requests 2.34.2, urllib3 2.8.0, certifi 2026.11.20, cryptography
51.0.1, tenacity 9.1.4, truststore 0.10.5, websockets 17.4, anyio 4.16.0,
annotated-types 0.8.0, cffi 2.1.1, charset-normalizer 3.5.3, distro 1.9.0,
h11 0.16.0, idna 3.22, pyasn1 0.6.5, pyasn1-modules 0.4.2, pycparser 3.12,
sniffio 1.3.1, typing-extensions 4.16.0, typing-inspection 0.4.5.

`requirements-embed.txt` (embedding and reranking workers): torch
2.9.0+cu128, transformers 4.57.1, tokenizers 0.22.2, huggingface_hub 0.36.2,
safetensors 0.8.0, sentencepiece 0.2.3, numpy 2.4.6, and their dependencies
(certifi, charset-normalizer, colorama, filelock 4.2.4, fsspec 2026.9.0,
idna 3.21, Jinja2 3.1.6, MarkupSafe 3.0.3, mpmath 1.3.0, networkx 3.6.1,
packaging 26.4, PyYAML 6.0.4, regex 2026.12.8, requests 2.34.2, sympy 1.14.0,
tqdm 4.70.1, typing_extensions 4.16.0, urllib3 2.8.0).

`ui/requirements.txt` (dashboard, its own environment): streamlit 1.68.0,
altair 6.4.0, pandas 3.1.2, pyarrow 26.0.1, pillow 13.0.0, protobuf 7.37.0,
pydeck 0.9.4, starlette 1.10.0, uvicorn 0.56.0, watchdog 7.1.1, and 29 more
pinned dependencies (39 pins in total).

The OCR extraction runs in its own environments under `work/` (PaddleOCR
stack). Those are not covered by the lock files above. The OCR models are
pinned by revision in `FROZEN.json` (see `stage_reports.md`, section 4).
