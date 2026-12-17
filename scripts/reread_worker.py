"""Second reader for identifier lines (Task 8a). Runs in the extraction venv
(work/.venv: torch, transformers, PIL) with the pinned local PaddleOCR-VL.

stdin: JSON list of jobs {"key", "image", "box", "pad_px", "scale"}; the image
is a frozen page image (opened read-only), box is the OCR line box in its
pixels. The crop (box + pad) is resampled by `scale` (150 -> 200 DPI) and read
with the prompt "OCR:", greedy decoding. Nothing is written to disk.
stdout (last line): {"results": {key: {"text", "seconds", "gpu_peak_mb"} | {"error"}},
"load_seconds", "gpu_peak_mb", "model", "prompt"}.
Usage: work/.venv/Scripts/python.exe -I scripts/reread_worker.py < jobs.json
"""
import base64
import io
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL = ROOT / "work" / "models" / "PaddleOCR-VL"
PROMPT = "OCR:"
MAX_NEW_TOKENS = 256
GPU_BUDGET_MB = 6144


def main() -> int:
    jobs = json.loads(sys.stdin.read())
    import torch
    from PIL import Image
    from transformers import AutoModelForCausalLM, AutoProcessor
    t0 = time.perf_counter()
    proc = AutoProcessor.from_pretrained(str(MODEL), trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(str(MODEL), trust_remote_code=True,
                                                 torch_dtype=torch.bfloat16).to("cuda").eval()
    total = torch.cuda.get_device_properties(0).total_memory / 2**20
    torch.cuda.set_per_process_memory_fraction(min(1.0, GPU_BUDGET_MB / total))
    load_s = round(time.perf_counter() - t0, 2)
    results = {}
    for j in jobs:
        try:
            torch.cuda.reset_peak_memory_stats()
            ta = time.perf_counter()
            if "crop_png_b64" in j and j["crop_png_b64"]:
                raw = base64.b64decode(j["crop_png_b64"])
                with Image.open(io.BytesIO(raw)) as im:
                    crop = im.convert("RGB")
            else:
                with Image.open(j["image"]) as im:
                    img = im.convert("RGB")
                x0, y0, x1, y1 = j["box"]
                p = j["pad_px"]
                crop = img.crop((max(0, int(x0 - p)), max(0, int(y0 - p)),
                                 min(img.width, int(x1 + p)), min(img.height, int(y1 + p))))
                s = float(j["scale"])
                crop = crop.resize((max(1, round(crop.width * s)), max(1, round(crop.height * s))), Image.LANCZOS)
            msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": PROMPT}]}]
            text = proc.apply_chat_template(msgs, add_generation_prompt=True)
            inputs = proc(text=[text], images=[crop], return_tensors="pt").to("cuda")
            n_in = int(inputs["input_ids"].shape[1])
            with torch.inference_mode():
                out = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False,
                                     repetition_penalty=1.0, use_cache=True, temperature=None, top_p=None,
                                     top_k=None)
            torch.cuda.synchronize()
            read = proc.batch_decode([out[0, n_in:]], skip_special_tokens=True)[0].strip()
            results[j["key"]] = {"text": read, "seconds": round(time.perf_counter() - ta, 2),
                                 "gpu_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20, 1)}
        except Exception as exc:  # noqa: BLE001 - one failed crop is reported, the others are read
            results[j["key"]] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    print(json.dumps({"results": results, "load_seconds": load_s,
                      "gpu_peak_mb": round(torch.cuda.max_memory_reserved() / 2**20, 1),
                      "model": "PaddleOCR-VL (local, work/models)", "prompt": PROMPT}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
