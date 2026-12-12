"""Sample GPU memory.used with nvidia-smi in a background process.

The GPU runs in WDDM mode, so nvidia-smi cannot report per-process memory.
We sample whole-GPU memory.used every 50 ms and report
    peak_over_baseline = max(memory.used in window) - baseline
where baseline is the median of samples taken before the model was loaded.
Other processes (browser, desktop) are included in the total, so this is
an upper-bound-ish estimate with noise of a few tens of MB.
On this machine nvidia-smi intermittently returns memory.used ~ 2**44 MiB
(an underflow); readings with used > total are dropped and counted.
"""
import atexit, statistics, subprocess, threading, time


class VramSampler:
    def __init__(self, interval_ms: int = 50, gpu: int = 0):
        self.samples: list[tuple[float, int]] = []
        self._lock = threading.Lock()
        self.proc = subprocess.Popen(
            ["nvidia-smi", "-i", str(gpu), "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits", f"-lms={interval_ms}"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.total_mb = None
        self.dropped = 0
        self._t = threading.Thread(target=self._read, daemon=True)
        self._t.start()
        atexit.register(self.close)

    def _read(self):
        for line in self.proc.stdout:
            try:
                used, total = (int(x.strip()) for x in line.split(","))
            except ValueError:
                continue
            self.total_mb = total
            if used > total:   # WDDM glitch seen on this machine: ~2**44 MiB readings
                self.dropped += 1
                continue
            with self._lock:
                self.samples.append((time.perf_counter(), used))

    def now(self) -> float:
        return time.perf_counter()

    def window(self, t0: float, t1: float) -> list[int]:
        with self._lock:
            return [m for t, m in self.samples if t0 <= t <= t1]

    def measure_baseline(self, seconds: float = 3.0) -> dict:
        t0 = self.now(); time.sleep(seconds); t1 = self.now()
        w = self.window(t0, t1)
        return {"baseline_mb": statistics.median(w), "baseline_min_mb": min(w),
                "baseline_max_mb": max(w), "n": len(w)}

    def peak(self, t0: float, t1: float) -> dict:
        time.sleep(0.15)  # let the last sample land
        w = self.window(t0, t1 + 0.1)
        return {"peak_mb": max(w) if w else None, "n_samples": len(w)}

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except Exception:
            self.proc.kill()
