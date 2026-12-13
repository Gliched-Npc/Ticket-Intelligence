#!/usr/bin/env python3
"""Answer accuracy against an answer key, with denominators.

  .venv/Scripts/python -I scripts/accuracy_report.py --answers out/<ticket>/<run>/answers.json \
      --key path/to/key.json [--out report.md]

The key is written from the source documents BEFORE looking at the answers,
by someone other than the system; the report repeats the key's own
`written_by` / `independent` fields so nobody mistakes a self-made key for
an independent one.

Key format (JSON):
  {"email_sha256": "...",                 # must equal the pack's email hash
   "written_by": "...", "written_on": "YYYY-MM-DD", "independent": true|false, "note": "...",
   "questions": [
     {"qid": "Q2",
      "fields": [                           # every required field of the answer
        {"id": "Q2.current", "kind": "number", "value": "10,390"},
        {"id": "Q2.change", "kind": "number", "value": "-92", "sign": "negative"},
        {"id": "Q1.scope", "kind": "text", "any": ["four-route totals", "four route totals"]},
        {"id": "Q7.not_approved", "kind": "must_not", "any": ["review is approved"]}]}]}

Scoring, per required field, on the final answer text of that question:
  number    correct if a number in the text, rounded to the key's decimal
            places, has the key's absolute value ("-0.8777%" matches "-0.88%");
            with "sign": "negative" it must also be written negative
            ("-92", "(92)") or right after a decrease word ("a decrease of 92").
  text      correct if any of the phrases is in the text (case and spacing aside).
  must_not  correct if none of the phrases is in the text.
A field of a question the system abstained on counts as abstained (not
correct). A question in the key with no answer counts its fields as missing.
All of them stay in the denominator.

  exact-field accuracy = correct fields / all required fields

Precision / recall / F1 over the number fields and the numeric claims; an
abstained answer predicts nothing (its claims are withheld, not counted):
  true positive   a number field found in an answer that was given
  false negative  a number field not found, abstained on, or of a missing question
  false positive  a numeric claim of a given answer that matches no key value AND
                  was not verified by Python (an unsupported prediction)
  verified extras claims that match no key value but were verified (supporting
                  facts the key did not list) are reported, not counted
Questions the system answered that are not in the key are listed, not scored.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from decimal import ROUND_HALF_EVEN, Decimal

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from ticketgate import verify as V  # noqa: E402


def _norm(s: str) -> str:
    return " ".join(V.norm_quote(s or "").casefold().split())


def _numbers(text: str) -> list[dict]:
    masked = V.mask_non_quantities(V.norm_quote(text or ""))[0]
    return [dict(n, decrease=V.states_decrease_before(masked, n["start"]))
            for n in V.numbers_in(masked) if n["value"] is not None]


def _places(raw: str) -> int:
    m = re.search(r"\d[\d,]*(?:\.(\d+))?", raw)
    return len(m.group(1)) if m and m.group(1) else 0


def _value(raw: str) -> Decimal | None:
    ns = _numbers(raw)
    return ns[0]["value"] if len(ns) == 1 else None


def score_field(f: dict, text: str) -> tuple[bool, str]:
    if f["kind"] == "number":
        v = _value(f["value"])
        if v is None:
            raise ValueError(f"field {f['id']}: value {f['value']!r} is not one number")
        places = _places(f["value"])
        hits = [n for n in _numbers(text)
                if n["value"].quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN) == v]
        if "sign" in f and f["sign"] == "negative":
            hits = [n for n in hits if n["neg"] or n["decrease"]]
        return bool(hits), (f"found {hits[0]['raw']}" if hits else f"{f['value']} not in the answer")
    if f["kind"] == "text":
        t = _norm(text)
        hit = next((p for p in f["any"] if _norm(p) in t), None)
        return hit is not None, (f"found '{hit}'" if hit else "none of " + " / ".join(f["any"]))
    if f["kind"] == "must_not":
        t = _norm(text)
        hit = next((p for p in f["any"] if _norm(p) in t), None)
        return hit is None, (f"says '{hit}'" if hit else "not said")
    raise ValueError(f"field {f['id']}: unknown kind {f['kind']!r}")


def report(answers: dict, key: dict) -> dict:
    if key["email_sha256"] != answers["email"]["sha256"]:
        raise ValueError("the key is for another email (email_sha256 differs)")
    by_q = {a["qid"]: a for a in answers["answers"]}
    rows, counts = [], {"correct": 0, "not_found": 0, "abstained": 0, "missing": 0, "violated": 0}
    tp = fp = fn = extras = 0
    for kq in key["questions"]:
        a = by_q[kq["qid"]] if kq["qid"] in by_q else None
        key_values = {_value(f["value"]) for f in kq["fields"] if f["kind"] == "number"}
        given = a is not None and a["status"] != "abstain"
        for f in kq["fields"]:
            if a is None:
                res, why = "missing", "question not answered"
            elif a["status"] == "abstain":
                res, why = "abstained", "the system abstained"
            else:
                ok, why = score_field(f, a["answer"])
                res = "correct" if ok else ("violated" if f["kind"] == "must_not" else "not_found")
            counts[res] += 1
            if f["kind"] == "number":
                if res == "correct":
                    tp += 1
                else:
                    fn += 1
            rows.append({"qid": kq["qid"], "field": f["id"], "kind": f["kind"], "result": res, "why": why,
                         "status": a["status"] if a else None})
        for k in (a["asks"] if given and "asks" in a else []):
            for r in k["claims"]:
                v = _value(r["value"]) if "value" in r and r["value"] else None   # pack claims are flat
                if v is None or v in key_values:
                    continue
                if r["verified"]:
                    extras += 1
                else:
                    fp += 1
    n = sum(counts.values())
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    f1 = 2 * prec * rec / (prec + rec) if prec and rec else (0.0 if prec == 0 or rec == 0 else None)
    return {"answers_run": answers["run_id"] if "run_id" in answers else None,
            "answer_model": answers["answer_model"] if "answer_model" in answers else None,
            "key": {k: key[k] for k in ("written_by", "written_on", "independent", "note") if k in key},
            "required_fields": n, **counts,
            "exact_field_accuracy": counts["correct"] / n if n else None,
            "claims": {"true_positive": tp, "false_positive": fp, "false_negative": fn,
                       "verified_extras_not_counted": extras,
                       "precision": prec, "recall": rec, "f1": f1},
            "not_in_key": sorted(set(by_q) - {q["qid"] for q in key["questions"]}),
            "fields": rows}


def markdown(r: dict) -> str:
    def pct(x):
        return "n/a" if x is None else f"{100 * x:.1f}%"
    k = r["key"]
    m = r["answer_model"]
    c = r["claims"]
    L = ["# Answer accuracy", "",
         f"Run `{r['answers_run']}`, model {m['provider'] + ' ' + m['model'] if m else 'not recorded'}.",
         f"Key written by {k['written_by'] if 'written_by' in k else '?'} on "
         f"{k['written_on'] if 'written_on' in k else '?'}; independent: "
         f"**{k['independent'] if 'independent' in k else 'not stated'}**."
         + (f" {k['note']}" if "note" in k else ""), "",
         f"- Exact-field accuracy: **{r['correct']} / {r['required_fields']} = {pct(r['exact_field_accuracy'])}**",
         f"- Not found: {r['not_found']}, abstained: {r['abstained']}, question missing: {r['missing']}, "
         f"must-not violated: {r['violated']} (all in the denominator)",
         f"- Numbers (key number fields; unsupported claims as FP): TP {c['true_positive']}, FP {c['false_positive']}, FN {c['false_negative']}; "
         f"precision {pct(c['precision'])}, recall {pct(c['recall'])}, F1 {pct(c['f1'])}; "
         f"verified extra facts not counted: {c['verified_extras_not_counted']}",
         f"- Answered but not in the key (not scored): {', '.join(r['not_in_key']) or 'none'}", "",
         "| Q | field | kind | result | why |", "|---|---|---|---|---|"]
    L += [f"| {x['qid']} | {x['field']} | {x['kind']} | {x['result']} | {x['why']} |" for x in r["fields"]]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--out", default=None, help="write markdown here (and the JSON next to it)")
    args = ap.parse_args()
    answers = json.load(open(args.answers, encoding="utf-8"))
    key = json.load(open(args.key, encoding="utf-8"))
    r = report(answers, key)
    md = markdown(r)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(md)
        with open(os.path.splitext(args.out)[0] + ".json", "w", encoding="utf-8", newline="\n") as fh:
            json.dump(r, fh, indent=1, ensure_ascii=False, default=str)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
