"""Freeze a finished run: SHA-256 of every pages/pNNN/result.json, tables_summary.json and
selected_readings.json (+ audit files) -> RUN/FROZEN.json. The controller refuses to touch a
run that has FROZEN.json. Re-run with --verify to check nothing changed.
  python -I freeze.py RUN_DIR [--verify]"""
import hashlib, json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C

run = pathlib.Path(sys.argv[1])
def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()
N_PAGES = C.n_pages(run)
files = [C.page_dir(run, p) / "result.json" for p in range(1, N_PAGES + 1)]
files += [run / "tables_summary.json", run / "selected_readings.json"]
audit = sorted((run / "audit").glob("*.json"))
if "--verify" in sys.argv:
    fz = json.loads((run / "FROZEN.json").read_text(encoding="utf-8"))
    bad = [k for k, v in {**fz["outputs"], **fz["audit"]}.items() if sha(run / k) != v]
    print("verified", len(fz["outputs"]) + len(fz["audit"]), "files; changed:", bad or "none")
    sys.exit(1 if bad else 0)
assert not (run / "FROZEN.json").exists(), "already frozen"
missing = [str(f) for f in files if not f.exists()]
assert not missing, missing
man = C.read_json(run / "manifest.json")
fz = {"frozen_at": C.now_iso(), "run": str(run), "pdf_sha256": man["pdf_sha256"], "config_hash": man["config_hash"],
      "stage1_hash": man["stage1_hash"], "analysis_hash": man["analysis_hash"], "stage2_hash": man["stage2_hash"],
      "pins": man["pins"], "n_result_files": N_PAGES,
      "outputs": {f.relative_to(run).as_posix(): sha(f) for f in files},
      "audit": {f.relative_to(run).as_posix(): sha(f) for f in audit},
      "note": "Frozen: these outputs are not to be changed. controller.py refuses to run on this directory."}
C.atomic_write(run / "FROZEN.json", fz)
print("frozen", len(fz["outputs"]), "outputs +", len(fz["audit"]), "audit files")
