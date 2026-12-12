"""Stage 2 worker (.venv): PaddleOCR-VL 0.9B (transformers, pinned) reads table regions
at 200 DPI with the prompt "Table Recognition:". Same orientation decision as stage 1.
Greedy decoding, bf16, per-region token cap, loop stop that ends the region and flags it
(text produced so far is kept as is). If the first attempt is flagged (loop stop, token
cap, empty, or no table grid), one retry on a tighter crop (word-box extent + 2 pt).
Both stage-1 and stage-2 readings are kept, with the escalation reason.
Usage: python -I stage2_worker.py RUN_DIR JOBS_JSON
JOBS_JSON: [{"page": p, "table_id": k}, ...] in page order.
"""
import json, os, pathlib, re, sys, time, traceback

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import common as C
import tables_rebuild as T

PROMPT = "Table Recognition:"
LOOP_LINES, LOOP_REPEAT, MAX_CELLS_PER_ROW = 5, 8, 64


def looping(text):
    """Same rule as the benchmark variant: identical whole lines, a row-level unit
    repeated, or a row with more than MAX_CELLS_PER_ROW cells."""
    r = re.sub(r"<loc_\d+>", "", text)
    t = re.sub(r"<nl>|</[^>]+>", "\n", r)
    t = re.sub(r"<[^>]+>", " | ", t)
    lines = [re.sub(r"\s+", " ", l).strip(" |") for l in t.splitlines()]
    lines = [l for l in lines if l]
    if len(lines) >= LOOP_LINES and len(set(lines[-LOOP_LINES:])) == 1 and re.search(r"\w", lines[-1]):
        return "identical_lines"
    last_row = re.split(r"<nl>|</tr>|\n", r)[-1]
    if len(re.findall(r"<(?:fcel|ecel|lcel|ucel|xcel|ched|rhed|srow|td|th)\b", last_row)) > MAX_CELLS_PER_ROW:
        return "row_width_runaway"
    tail = r[-3200:]
    for p in range(2, 401):
        if len(tail) < p * LOOP_REPEAT:
            break
        unit = tail[-p:]
        if re.search(r"\n|<nl>|</(?!t[dh]>)[a-z_0-9]+>", re.sub(r"</t[dh]>", "", unit + unit)) and tail.endswith(unit * LOOP_REPEAT):
            return f"repeat_row_period_{p}"
    return None


def load_model():
    import torch
    from transformers import AutoProcessor, AutoModelForCausalLM, StoppingCriteria
    path = str(C.MODELS / "PaddleOCR-VL")
    proc = AutoProcessor.from_pretrained(path, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(path, trust_remote_code=True, torch_dtype=torch.bfloat16).to("cuda").eval()
    total = torch.cuda.get_device_properties(0).total_memory / 2**20
    torch.cuda.set_per_process_memory_fraction(min(1.0, C.GPU_BUDGET_MB / total))

    class LoopStop(StoppingCriteria):
        def __init__(self, n_in, every=16):
            self.n_in, self.every, self.reason, self.k = n_in, every, None, 0

        def __call__(self, input_ids, scores, **kw):
            self.k += 1
            if self.k % self.every:
                return False
            self.reason = looping(proc.batch_decode([input_ids[0, self.n_in:]], skip_special_tokens=False)[0])
            return self.reason is not None
    return proc, model, LoopStop


def read_region(proc, model, LoopStop, image):
    import torch
    from transformers import StoppingCriteriaList
    msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": PROMPT}]}]
    text = proc.apply_chat_template(msgs, add_generation_prompt=True)
    inputs = proc(text=[text], images=[image], return_tensors="pt").to("cuda")
    n_in = int(inputs["input_ids"].shape[1])
    stop = LoopStop(n_in)
    with torch.inference_mode():
        out = model.generate(**inputs, max_new_tokens=C.REGION_TOKEN_CAP, do_sample=False, repetition_penalty=1.0,
                             use_cache=True, temperature=None, top_p=None, top_k=None,
                             stopping_criteria=StoppingCriteriaList([stop]))
    gen = out[0, n_in:]
    torch.cuda.synchronize()
    return proc.batch_decode([gen], skip_special_tokens=True)[0], n_in, int(gen.shape[0]), stop.reason


def main():
    run = pathlib.Path(sys.argv[1]); jobs = json.loads(pathlib.Path(sys.argv[2]).read_text())
    import pypdfium2 as pdfium, torch
    from PIL import Image
    from vram import VramSampler
    man = C.read_json(run / "manifest.json")
    if man.get("stage2_hash") != C.stage2_hash():  # code edited on disk since the controller started: do not mix versions
        C.log_event(run, f"stage2_worker.py refused to start: stage2_hash {C.stage2_hash()} != manifest {man.get('stage2_hash')} (code changed mid-run)")
        sys.exit(5)
    pdf = pdfium.PdfDocument(man["pdf"])
    vs = VramSampler(); time.sleep(1.0); base = vs.measure_baseline(2.0)["baseline_mb"]
    proc, model, LoopStop = load_model()
    C.log_event(run, f"stage2 worker pid {os.getpid()} loaded PaddleOCR-VL; {len(jobs)} regions queued")
    cache = {}
    for job in jobs:
        p, k = job["page"], job["table_id"]
        out_f = C.page_dir(run, p) / f"stage2_t{k}.json"
        s1 = C.stage1_valid(run, p); an = C.analysis_valid(run, p)
        if not (s1 and an):
            C.log_event(run, f"p{p} t{k} stage2 skipped: stage-1 / analysis not current"); continue
        tb = next(t for t in an["tables"] if t["table_id"] == k)
        if C.stage2_valid(run, p, tb):
            continue
        t_all = time.perf_counter(); t0 = vs.now(); calls = 0; attempts = []
        try:
            if p not in cache:
                cache.clear()
                img = pdf[p - 1].render(scale=C.STAGE2_DPI / 72).to_pil().convert("RGB")
                tr = s1["orientation"]["applied_transpose"]
                cache[p] = img.transpose(getattr(Image.Transpose, tr)) if tr != "none" else img
            img = cache[p]
            s = C.STAGE2_DPI / C.STAGE1_DPI
            def crop(box, pad_pt):
                pad = pad_pt * C.STAGE2_DPI / 72
                return [max(0, int(box[0] * s - pad)), max(0, int(box[1] * s - pad)),
                        min(img.width, int(box[2] * s + pad)), min(img.height, int(box[3] * s + pad))]
            plan = [("layout_box+6pt", crop(tb["box_upright_150"], C.CROP_PAD_PT))]
            if tb.get("word_extent_150"):
                plan.append(("tighter: word_extent+2pt", crop(tb["word_extent_150"], C.TIGHT_PAD_PT)))
            for name, box in plan:
                ta = time.perf_counter()
                text, n_in, n_out, reason = read_region(proc, model, LoopStop, img.crop(box)); calls += 1
                grids = T.otsl_grid(text)
                flags = []
                if reason: flags.append(f"LOOP_STOP:{reason}")
                if n_out >= C.REGION_TOKEN_CAP: flags.append("REGION_TOKEN_CAP")
                if not text.strip(): flags.append("EMPTY")
                if not grids or not any(len(g) > 1 for g in grids): flags.append("NO_TABLE_GRID")
                raw_f = C.page_dir(run, p) / f"stage2_t{k}_attempt{len(attempts)}.txt"
                C.atomic_write(raw_f, text, text=True)
                attempts.append({"attempt": len(attempts), "crop": name, "box_200": box, "seconds": round(time.perf_counter() - ta, 2),
                                 "input_tokens": n_in, "output_tokens": n_out, "flags": flags, "raw_file": raw_f.name})
                if not flags:
                    break
            final = attempts[-1]
            t1 = vs.now(); pk = vs.peak(t0, t1)
            res = {"page": p, "table_id": k, "stage2_hash": C.stage2_hash(), "finished": C.now_iso(), "source": "ocr",
                   "box_upright_150": tb["box_upright_150"], "word_extent_150": tb.get("word_extent_150"),
                   "model": "PaddlePaddle/PaddleOCR-VL@" + C.PINS["PaddlePaddle/PaddleOCR-VL"], "prompt": PROMPT,
                   "dpi": C.STAGE2_DPI, "escalation_reason": tb["decision"]["decision"],
                   "escalation_forced_by_test_mode": job.get("forced", False),
                   "attempts": attempts, "final_attempt": final["attempt"],
                   "unresolved": bool(final["flags"]),
                   "note": "raw read only; grid, row check, arithmetic and the stage-1 comparison are derived in result.json",
                   "model_calls": calls, "seconds_total": round(time.perf_counter() - t_all, 2),
                   "vram_peak_over_baseline_mb": (pk["peak_mb"] - base) if pk["peak_mb"] else None,
                   "torch_max_allocated_mb": round(torch.cuda.max_memory_allocated() / 2**20)}
            C.atomic_write(out_f, res)
            C.log_event(run, f"p{p} t{k} stage2 done {res['seconds_total']} s, attempts {len(attempts)}, flags {final['flags']}")
        except Exception as e:
            rec = C.load_record(run, p)
            rec.setdefault("stage2_errors", []).append(f"t{k}: {type(e).__name__}: {e}"[:300])
            rec["stage2_traceback"] = traceback.format_exc()[-2000:]
            C.save_record(run, rec)
            C.log_event(run, f"p{p} t{k} stage2 ERROR {type(e).__name__}: {e}")
            torch.cuda.empty_cache()
        C.update_progress(run)
    vs.close()


if __name__ == "__main__":
    main()
