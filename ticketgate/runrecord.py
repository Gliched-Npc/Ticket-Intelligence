"""Hardware and software a ticket was processed with.

Records CPU, GPU, RAM, OS, Python, installed package versions, the git
commit and the Docker image digests of the compose services. Deliberately
leaves out the host name and user name. Each probe that fails is recorded
as an error instead of stopping the run.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import platform
import subprocess
import sys
from importlib import metadata

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPOSE_PROJECT = "ticket-intelligence"


def _run(cmd: list[str], timeout: float = 20.0) -> str:
    out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True, cwd=PROJECT_ROOT)
    return out.stdout.decode("utf-8", errors="replace").strip()


def _probe(fn):
    try:
        return fn()
    except Exception as exc:
        return {"error": repr(exc)}


def git_commit() -> dict:
    commit = _run(["git", "rev-parse", "HEAD"])
    dirty = bool(_run(["git", "status", "--porcelain", "--untracked-files=no"]))
    return {"commit": commit, "dirty": dirty}


def _cpu() -> dict:
    name = platform.processor() or None
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            name = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    elif os.path.exists("/proc/cpuinfo"):
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    break
    return {"name": name, "logical_cores": os.cpu_count(), "machine": platform.machine()}


def _ram() -> dict:
    if sys.platform == "win32":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return {"total_bytes": int(st.ullTotalPhys)}
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                return {"total_bytes": int(line.split()[1]) * 1024}
    return {"total_bytes": None}


def _gpu() -> list[dict]:
    try:
        out = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                    "--format=csv,noheader"])
        return [{"name": n.strip(), "memory": m.strip(), "driver": d.strip(), "source": "nvidia-smi"}
                for n, m, d in (line.split(",") for line in out.splitlines() if line.strip())]
    except Exception:
        pass
    if sys.platform == "win32":
        out = _run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_VideoController | "
                    "Select-Object Name, DriverVersion, AdapterRAM | ConvertTo-Json -Compress"])
        data = json.loads(out) if out else []
        data = data if isinstance(data, list) else [data]
        return [{"name": g["Name"] if "Name" in g else None,
                 "driver": g["DriverVersion"] if "DriverVersion" in g else None,
                 "adapter_ram_bytes": g["AdapterRAM"] if "AdapterRAM" in g else None,
                 "source": "Win32_VideoController"} for g in data]
    return []


def _packages() -> dict[str, str]:
    out: dict[str, str] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"] if "Name" in dist.metadata else None
        if name:
            out[name] = dist.version
    return dict(sorted(out.items(), key=lambda kv: kv[0].lower()))


def _docker_images() -> list[dict]:
    ids = _run(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}"])
    images = []
    for cid in ids.split():
        svc = _run(["docker", "inspect", "--format",
                    '{{index .Config.Labels "com.docker.compose.service"}}', cid])
        image_id = _run(["docker", "inspect", "--format", "{{.Image}}", cid])
        repo = json.loads(_run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image_id]))
        images.append({"service": svc, "image_id": image_id, "repo_digests": repo})
    return sorted(images, key=lambda x: x["service"])


def collect() -> dict:
    return {
        "recorded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "cpu": _probe(_cpu),
        "ram": _probe(_ram),
        "gpu": _probe(_gpu),
        "os": {"platform": platform.platform(), "system": platform.system(),
               "release": platform.release(), "version": platform.version()},
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation(),
                   "executable_in_venv": sys.prefix != sys.base_prefix},
        "packages": _probe(_packages),
        "git": _probe(git_commit),
        "docker_images": _probe(_docker_images),
    }
