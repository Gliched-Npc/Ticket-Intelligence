"""Settings from the process environment and a .env file."""

from __future__ import annotations

import os

def load_dotenv(path: str) -> dict[str, str]:
    """Minimal KEY=VALUE parser. Missing file -> empty dict."""
    values: dict[str, str] = {}
    if not os.path.isfile(path):
        return values
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            values[key] = val
    return values


def resolve_setting(name: str, dotenv: dict[str, str], default: str) -> tuple[str, str]:
    """Return (value, source). Process env wins over .env, .env over default."""
    if name in os.environ:
        return os.environ[name], "environment"
    if name in dotenv:
        return dotenv[name], ".env"
    return default, "default"


def parse_deadline(raw: str, name: str = "SCAN_DEADLINE_SECONDS") -> float:
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a positive finite number, got {raw!r}") from None
    if not (value > 0) or value != value or value == float("inf"):
        raise ValueError(f"{name} must be a positive finite number, got {raw!r}")
    return value

