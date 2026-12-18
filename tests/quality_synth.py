"""Task 8 step 7: synthetic reports with known issues, run through the real
pipeline (gate with a fake clamd, native text layer, build_index with the hash
embedder) and checked by ticketgate.quality.

Each base report is invented from a seed: an organisation, a year, a costs
table with a total, prose that states some of the table's values (in £m, so
rounding applies), a passenger series stated in prose, a vector bar chart with
value labels and a key-figures panel. Every base also carries the false-alarm
traps of plan section 7.2 (per-resident figures, an adjusted and a forecast
figure, changes next to levels, prior-year figures on one line, rounding).

From each base we make a clean twin (no issue) and one variant per injected
issue type. A detected issue is a true positive when its type is the injected
type and its pages include the injected page; every other issue is a false
alarm. Seeds are fresh per run unless given, so the rules are not tuned to them.

    .venv/Scripts/python -I tests/quality_synth.py --bases 10 --out <dir>
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (ROOT, HERE, os.path.join(HERE, "fixtures")):
    if p not in sys.path:
        sys.path.insert(0, p)

import make_fixtures as F  # noqa: E402
import pdfbuild  # noqa: E402

INJECT = ("conflict", "arithmetic", "calculation", "unit", "broken_reference", "date")

_A = ["Harrow", "Kestrel", "Marlow", "Thistle", "Brindle", "Copper", "Fenwick", "Larch", "Oriel", "Quarry",
      "Rowan", "Saltmarsh", "Tamber", "Upland", "Wexcombe", "Yarrow"]
_B = ["Vale", "Bay", "Downs", "Ridge", "Moor", "Ford", "Haven", "Cross"]
_C = ["Transit Authority", "Ferry Company", "Tramways Board", "Bus Partnership", "Rail Trust"]
_ROWS = ["Staff costs", "Premises costs", "Fuel and energy", "Vehicle maintenance", "Supplies and services",
         "Insurance", "Information technology", "Depreciation"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_LAST = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}

BODY, SMALL = 10, 8
LEFT, WIDTH = 60, 92          # characters per prose line at 10 pt Helvetica


def _m(thousands: int) -> str:
    """£000 to the '£28.9m' a report writes."""
    return f"£{thousands / 1000:.1f}m"


def _k(x: int) -> str:
    return f"{x:,}"


def _wrap(text: str, width: int = WIDTH) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return lines + ([cur] if cur else [])


class Page:
    def __init__(self):
        self.items: list = []       # (font, size, x, y, text)
        self.draw: list[bytes] = []
        self.y = 740

    def text(self, x, y, s, font="F1", size=BODY):
        self.items.append((font, size, x, y, s))

    def heading(self, s):
        self.text(LEFT, self.y, s, "F2", 15)
        self.y -= 28

    def para(self, s):
        for line in _wrap(s):
            self.text(LEFT, self.y, line)
            self.y -= 14
        self.y -= 10


def _pdf(pages: list[Page]) -> bytes:
    objs = {1: pdfbuild.CATALOG,
            3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"}
    kids = []
    for i, pg in enumerate(pages):
        page_no, content_no = 5 + 2 * i, 6 + 2 * i
        kids.append(page_no)
        objs[page_no] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                         b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>" % content_no)
        objs[content_no] = pdfbuild.stream_obj(b"\n".join(pg.draw) + b"\n" + F._text_ops(pg.items))
    objs[2] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids)
    return pdfbuild.build_pdf(objs)


# --- the base report -------------------------------------------------------------

def base(seed: int) -> dict:
    """Every number of one invented report; the pages are drawn by `render`."""
    r = random.Random(seed)
    year = r.randint(2031, 2046)
    rows = r.sample(_ROWS, 5)
    cur = {n: r.randint(800, 9800) for n in rows}
    prior = {n: max(300, cur[n] + r.randint(-900, 900)) for n in rows}
    pax = [round(r.uniform(2.0, 9.0), 1)]
    for _ in range(4):
        pax.append(round(pax[-1] * r.uniform(0.9, 1.15), 1))
    residents = r.randint(150, 900) * 1000
    me = r.randint(3, 12)
    return {"seed": seed, "org": f"{r.choice(_A)} {r.choice(_B)} {r.choice(_C)}", "year": year, "rows": rows,
            "cur": cur, "prior": prior, "pax": pax, "years": list(range(year - 4, year + 1)),
            "residents": residents, "month_end": me, "staff": r.randint(120, 900),
            "adjusted_cut": r.randint(200, 900), "forecast_up": round(r.uniform(1.5, 6.0), 1),
            "phrasing": r.randint(0, 2), "inject_rng": r.random()}


def render(b: dict, inject: str | None = None) -> tuple[bytes, dict | None]:
    """The PDF of a base, with at most one injected issue. Returns the bytes
    and the truth ({type, page} or None)."""
    r = random.Random(b["seed"] * 7 + INJECT.index(inject) if inject else b["seed"])
    y, y0, org = b["year"], b["year"] - 1, b["org"]
    rows, cur, prior = b["rows"], dict(b["cur"]), dict(b["prior"])
    tot_c, tot_p = sum(cur.values()), sum(prior.values())
    me = b["month_end"]
    end = f"{_LAST[me]} {_MONTHS[me - 1]} {y}"
    pax = list(b["pax"])
    truth = None

    # --- injected values (the base values stay for everything else) ---
    text_total = _m(tot_c)
    stated_tot_c = tot_c
    chg = (pax[-1] - pax[-2]) / pax[-2] * 100
    stated_chg = f"{abs(chg):.1f}%"
    ref_table = "Table 1"
    date_txt = end
    if inject == "conflict":
        # the key-figures panel or the prose states a different total
        bad = tot_c + r.choice([-1, 1]) * r.randint(400, 1500)
        where = r.choice(["prose", "panel"])
        truth = {"type": "conflict", "page": 1 if where == "prose" else 3, "where": where}
        if where == "prose":
            text_total = _m(bad)
        b = dict(b, panel_total=_m(bad)) if where == "panel" else b
    elif inject == "arithmetic":
        delta = r.choice([-1, 1]) * r.choice([10, 100, 200, 1000])
        stated_tot_c = tot_c + delta
        truth = {"type": "arithmetic", "page": 2}
        if abs(stated_tot_c - round(tot_c / 1000, 1) * 1000) > 50:
            truth["also"] = ["conflict"]   # outside what the prose total (to £0.1m) allows: a real conflict too
    elif inject == "calculation":
        # outside every change the rounded levels allow (each stated to 0.1), else it is no error
        a0, a1 = pax[-2], pax[-1]
        ends = [abs((c - p) / p * 100) for p in (a0 - 0.05, a0 + 0.05) for c in (a1 - 0.05, a1 + 0.05)]
        lo, hi = (0.0 if (a1 - a0) * chg <= 0 or abs(a1 - a0) <= 0.1 else min(ends)), max(ends)
        low = lo - r.uniform(1.0, 4.0)
        stated_chg = f"{low:.1f}%" if low > 0.2 and r.random() < 0.5 else f"{hi + r.uniform(1.0, 4.0):.1f}%"
        truth = {"type": "calculation", "page": 1}
    elif inject == "unit":
        text_total = text_total.replace("m", "bn")
        truth = {"type": "unit", "page": 1}
    elif inject == "broken_reference":
        ref_table = f"Table {r.randint(3, 9)}"
        truth = {"type": "broken_reference", "page": 1}
    elif inject == "date":
        bad_m = r.choice([2, 4, 6, 9, 11])
        date_txt = f"{_LAST[bad_m] + (2 if bad_m == 2 else 1)} {_MONTHS[bad_m - 1]} {y}"
        truth = {"type": "date", "page": 1}

    up = "rose" if chg >= 0 else "fell"
    staff_n = rows[0]
    d_staff = cur[staff_n] - prior[staff_n]
    per_res = tot_c * 1000 / b["residents"]
    per_res_p = tot_p * 1000 / b["residents"]
    adj = tot_c - b["adjusted_cut"]

    p1, p2, p3 = Page(), Page(), Page()
    p1.text(LEFT, 760, f"{org}: Annual Report {y}", "F2", 17)
    p1.y = 720
    p1.heading("1. Overview")
    p1.para(f"This report covers the year ended {date_txt}. {org} runs public transport services across "
            f"its area and reports to the regional assembly each year.")
    opening = [f"Total operating costs were {text_total} in {y}, compared with {_m(tot_p)} in {y0}.",
               f"In {y} total operating costs were {text_total} ({y0}: {_m(tot_p)}).",
               f"Total operating costs reached {text_total} in {y}, against {_m(tot_p)} in {y0}."][b["phrasing"]]
    p1.para(f"{opening} {ref_table} gives the breakdown by type of cost, and Figure 1 shows passenger "
            f"numbers over five years.")
    p1.para(f"{staff_n} {'rose' if d_staff >= 0 else 'fell'} by {_m(abs(d_staff))} to {_m(cur[staff_n])}. "
            f"Adjusted operating costs, which exclude one-off restructuring items, were {_m(adj)}.")
    p1.para(f"Operating costs per resident were £{per_res:.2f} in {y}, compared with £{per_res_p:.2f} in {y0}. "
            f"The forecast for {y + 1} is for total operating costs to rise by {b['forecast_up']}%.")
    p1.heading("2. Passengers")
    p1.para(f"Passenger journeys {up} by {stated_chg} from {pax[-2]} million in {y0} to {pax[-1]} million "
            f"in {y}. The service employed {b['staff']} staff (full-time equivalent) at the year end.")
    p1.text(LEFT, 40, f"{org} | Annual Report {y} | 1", size=SMALL)

    # page 2: the table
    p2.heading("3. Operating costs")
    p2.text(LEFT, p2.y, "Table 1: Operating costs (£000)", "F2", BODY)
    p2.y -= 20
    cols = (LEFT, 330, 430)
    p2.text(cols[0], p2.y, "Cost")
    p2.text(cols[1], p2.y, str(y))
    p2.text(cols[2], p2.y, str(y0))
    p2.y -= 16
    for n in rows:
        p2.text(cols[0], p2.y, n)
        p2.text(cols[1], p2.y, _k(cur[n]))
        p2.text(cols[2], p2.y, _k(prior[n]))
        p2.y -= 16
    p2.text(cols[0], p2.y, "Total operating costs", "F2")
    p2.text(cols[1], p2.y, _k(stated_tot_c), "F2")
    p2.text(cols[2], p2.y, _k(tot_p), "F2")
    p2.y -= 36
    p2.para(f"Costs are shown in thousands of pounds. The {y0} figures are as reported last year.")
    p2.text(LEFT, 40, f"{org} | Annual Report {y} | 2", size=SMALL)

    # page 3: chart and key figures panel
    p3.heading("4. Passengers and key figures")
    p3.text(LEFT, p3.y, "Figure 1: Passenger journeys (millions)", "F2", BODY)
    base_y, top = p3.y - 190, max(pax)
    for i, (yr, v) in enumerate(zip(b["years"], pax)):
        x, h = LEFT + 20 + i * 70, 150 * v / top
        p3.draw.append(b"0.4 0.5 0.7 rg %g %g 40 %g re f" % (x, base_y, h))
        p3.text(x + 8, base_y + h + 4, f"{v}", size=SMALL)
        p3.text(x + 6, base_y - 12, str(yr), size=SMALL)
    p3.draw.append(b"0 0 0 RG 0.5 w %g %g m %g %g l S" % (LEFT + 10, base_y, LEFT + 370, base_y))
    p3.y = base_y - 50
    p3.text(LEFT, p3.y, f"Key figures {y}", "F2", 13)
    p3.y -= 40
    panel = [(b["panel_total"] if "panel_total" in b else _m(tot_c), "Total operating costs"),
             (f"{pax[-1]} million", "Passenger journeys"), (str(b["staff"]), "Staff (FTE)")]
    for i, (v, label) in enumerate(panel):
        x = LEFT + i * 170
        p3.text(x, p3.y, v, "F2", 22)
        p3.text(x, p3.y - 18, label, size=BODY)
    p3.text(LEFT, 40, f"{org} | Annual Report {y} | 3", size=SMALL)
    return _pdf([p1, p2, p3]), truth


def eml(pdf: bytes, name: str) -> bytes:
    m = F._msg("Reporting Desk <desk@example.test>", "analysis@example.test", "Annual report",
               "Mon, 07 Jul 2031 09:15:00 +0100", f"<{name}@example.test>",
               "Hello,\n\nThe annual report is attached for the review.\n\nRegards,\nReporting Desk\n")
    m.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"{name}.pdf")
    return F._as_bytes(m)


# --- scoring ------------------------------------------------------------------------

def score(cases: list[dict]) -> dict:
    """cases: [{truth: {type, page[, also]} | None, issues: [...], pages: n}].
    An issue of a type in truth['also'] on the injected page is a real
    consequence of the injection (a wrong total also contradicts the prose):
    neither a hit nor a false alarm."""
    types = sorted(set(INJECT) | {i["type"] for c in cases for i in c["issues"]})
    t = {k: {"injected": 0, "found": 0, "raised": 0, "true": 0} for k in types}
    clean_issues, false_alarms, consequences = [], [], []
    for c in cases:
        tr = c["truth"]
        hit = False
        for i in c["issues"]:
            t[i["type"]]["raised"] += 1
            if tr is not None and i["type"] == tr["type"] and tr["page"] in i["pages"]:
                t[i["type"]]["true"] += 1
                hit = True
            elif tr is not None and "also" in tr and i["type"] in tr["also"] and tr["page"] in i["pages"]:
                t[i["type"]]["raised"] -= 1           # a real consequence of the injection: not scored
                consequences.append({"case": c["name"], "type": i["type"], "summary": i["summary"]})
            else:
                false_alarms.append({"case": c["name"], "type": i["type"], "summary": i["summary"]})
                if tr is None:
                    clean_issues.append(false_alarms[-1])
        if tr is not None:
            t[tr["type"]]["injected"] += 1
            t[tr["type"]]["found"] += int(hit)
    for v in t.values():
        v["recall"] = round(v["found"] / v["injected"], 3) if v["injected"] else None
        v["precision"] = round(v["true"] / v["raised"], 3) if v["raised"] else None
    pages = sum(c["pages"] for c in cases)
    return {"per_type": t, "clean_twin_issues": clean_issues, "false_alarms": false_alarms,
            "consequences": consequences,
            "pages": pages, "false_alarms_per_100_pages": round(100 * len(false_alarms) / pages, 2) if pages else None}


# --- running through the pipeline ---------------------------------------------------

def run_case(settings: dict, database: str, raw: bytes, work: str, user: str = "alice") -> list[dict]:
    """Gate (fake clamd), build_index (hash embedder), then the checks on the stored chunks."""
    from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
    from ticketgate import db
    from ticketgate import pipeline as P
    from ticketgate import quality as Q
    from ticketgate import ragstore as R
    from ticketgate import scan as S
    from ticketgate import store
    app = db.connect(settings, database=database, role="app")
    srv = FakeClamd("detect")
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=5.0,
                                settings_provider=lambda: FAKE_SETTINGS, image_provider=lambda: FAKE_IMAGE,
                                git_commit="test").start()
        res = P.process_email(raw, session=sess, submitted_by=user, pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True, "synthetic": "task8"})
        assert res.ticket_lane == "GREEN", res.ticket_lane
    finally:
        srv.close()
        app.close()
    proc = subprocess.run(
        [sys.executable, "-I", os.path.join(ROOT, "scripts", "build_index.py"), "--ticket", res.ticket_id,
         "--user", user, "--database", database, "--embedder", "hash", "--recall-queries", "0",
         "--out-dir", work], capture_output=True, text=True, encoding="utf-8", timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-3000:])
    conn = db.connect(settings, database=database, role="worker")
    try:
        chunks = R.read_chunks(conn, user, res.ticket_id)
    finally:
        conn.close()
    return Q.validate(chunks)["issues"]


def evaluate(settings: dict, database: str, n_bases: int, seed: int, work: str, log=print) -> dict:
    rng = random.Random(seed)
    cases = []
    t0 = time.perf_counter()
    for k in range(n_bases):
        b = base(rng.randrange(1 << 30))
        for inj in (None,) + INJECT:
            pdf, truth = render(b, inj)
            name = f"synth-{b['seed']}-{inj or 'clean'}"
            issues = run_case(settings, database, eml(pdf, name), os.path.join(work, name))
            cases.append({"name": name, "truth": truth, "issues": issues, "pages": 3})
            log(f"{name}: {[(i['type'], i['pages']) for i in issues]}")
    out = score(cases)
    out.update(seed=seed, bases=n_bases, cases=len(cases), seconds=round(time.perf_counter() - t0, 1))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bases", type=int, default=10)
    ap.add_argument("--seed", type=int, default=None, help="default: fresh")
    ap.add_argument("--database", default="tickets_task8_test")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    from ticketgate import db
    s = db.settings()
    if not a.database.endswith("_test") or a.database == s["database"]:
        raise SystemExit("use a separate *_test database")
    db.ensure_database(s, a.database)
    subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "db_migrate.py"), "--database", a.database],
                   check=True)
    seed = a.seed if a.seed is not None else int.from_bytes(os.urandom(4), "big")
    os.makedirs(a.out, exist_ok=True)
    res = evaluate(s, a.database, a.bases, seed, a.out)
    with open(os.path.join(a.out, "synthetic_eval.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1, default=str)
    print(json.dumps({k: res[k] for k in ("seed", "bases", "cases", "pages", "false_alarms_per_100_pages",
                                          "seconds")}, indent=1))
    for k, v in res["per_type"].items():
        print(f"{k:18} injected {v['injected']:3} found {v['found']:3} raised {v['raised']:3} "
              f"recall {v['recall']} precision {v['precision']}")
    print("clean twin issues:", len(res["clean_twin_issues"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
