"""Task 5d, D4: optional chart reading on a synthetic chart image.

A synthetic ticket goes through the real intake and gate (fake clamd). Its
index build is made here, in-process, from the native text adapter's model
of the attached PDF plus one added chart block whose crop is a synthetic PNG
(tests/fixtures/make_fixtures.chart_png_bytes) pinned by sha256. The vision
model is the Fake provider: no network.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid

import pytest

import make_fixtures as F
from fakeclamd import FAKE_IMAGE, FAKE_SETTINGS, FakeClamd
from ticketgate import adapters as AD
from ticketgate import answer as A
from ticketgate import answering
from ticketgate import charts as CH
from ticketgate import chunking as C
from ticketgate import db
from ticketgate import docmodel as D
from ticketgate import llm as L
from ticketgate import pipeline as P
from ticketgate import quoted as Q
from ticketgate import ragstore as R
from ticketgate import retrieve as RT
from ticketgate import scan as S
from ticketgate import store
from ticketgate import verify as V
from ticketgate.embedding import HashEmbedder

from conftest import TEST_DATABASE

PNG = F.chart_png_bytes()
PNG_SHA = hashlib.sha256(PNG).hexdigest()
CAPTION = "Figure 3: Quarterly volume by depot"
USER = "carol"

BODY = """Hello,

What volume does each depot show in the quarterly chart?

Thanks
"""


def _eml() -> bytes:
    m = F._msg("Chart Sender <charts@example.test>", "desk@example.test", "Depot chart",
               "Tue, 8 Jul 2031 09:00:00 +0100", "<chart-1@example.test>", BODY)
    m.add_attachment(F.synthetic_report_pdf(), maintype="application", subtype="pdf",
                     filename="depot_report.pdf")
    return F._as_bytes(m)


def _add_chart(doc: D.Document) -> None:
    page = doc.pages[0]
    page.blocks.append(D.Block(
        block_id="p1-chart-test", kind=D.KIND_CHART, label="chart", bbox=[50.0, 300.0, 370.0, 500.0],
        order=len(page.blocks), text="", text_norm="", provenance=D.PROV_OCR,
        chart={"status": D.CHART_NOT_READ, "region": 1, "caption": CAPTION, "crop": "synthetic.png",
               "crop_sha256": PNG_SHA}))


def _build(conn, ticket: str, user: str) -> str:
    tk = R.load_ticket(conn, user, ticket)
    emb = HashEmbedder()
    documents, body_texts = [], {}
    for p in tk["parts"]:
        if p.kind != "leaf" or tk["part_lanes"][p.part_id] not in ("GREEN", "APPROVED"):
            continue
        if p.detected_family == "pdf":
            doc = AD.NativeTextAdapter().build(store.fetch_released_part(conn, user, ticket, p.part_id))
            _add_chart(doc)
            documents.append((p.part_id, R.document_id(ticket, p.part_id, doc.model_sha256()), doc))
        elif p.role == "body" and p.detected_family == "text":
            body_texts[p.part_id] = Q.decode_text(store.fetch_released_part(conn, user, ticket, p.part_id),
                                                  p.charset)
    chunks = []
    for part_id, _, doc in documents:
        p = next(x for x in tk["parts"] if x.part_id == part_id)
        dch, _ = C.document_chunks(ticket, part_id, p.sha256, doc, emb)
        chunks.extend(dch)
    ech, _ = C.email_chunks(ticket, tk["messages"], tk["parts"], body_texts, tk["mentions"])
    for c, n in zip(ech, emb.count_tokens([c.text_norm for c in ech])):
        c.token_count = int(n)
    chunks.extend(ech)
    vecs = emb.embed([c.text_norm for c in chunks])
    res = R.insert_build(conn, user_id=user, ticket_id=ticket, documents=documents, chunks=chunks,
                         vectors=vecs, embed_model=emb.model_id, embed_revision=emb.revision,
                         record={"test": "chart build"})
    R.seal(conn, user_id=user, ticket_id=ticket, build_id=res["build_id"], conservation={"test": True})
    return res["build_id"]


@pytest.fixture(scope="module")
def chart_ticket(pg):
    app = db.connect(pg, database=TEST_DATABASE, role="app")
    srv = FakeClamd("detect")
    try:
        sess = S.ScannerSession(host="127.0.0.1", port=srv.port, deadline_s=10,
                                settings_provider=lambda: FAKE_SETTINGS,
                                image_provider=lambda: FAKE_IMAGE, git_commit="test").start()
        raw = _eml()
        res = P.process_email(raw, session=sess, submitted_by=USER, pdfid_deadline_s=60, parse_deadline_s=60)
        store.persist(app, raw, res, run_record={"test": True})
        assert res.ticket_lane == "GREEN"
        build_id = _build(app, res.ticket_id, USER)
    finally:
        srv.close()
        app.close()
    return res.ticket_id, build_id


VALUES = [{"label": n, "value": str(v), "unit": "", "how": "estimated from axis"} for n, v in F.CHART_BARS]


def _vision_responder(purpose, system, prompt, schema):
    if purpose == "chart_read":
        return json.dumps({"legible": "yes", "title": "", "values": VALUES, "notes": ""})
    if purpose == "answer":
        data = A.parse_data_block(prompt)
        ev = {e["id"]: e for e in data["evidence"]}
        rd = next(k for k, e in ev.items() if e["kind"] == CH.KIND)
        line = next(x for x in ev[rd]["text"].split("\n") if "East" in x and "150" in x).strip()
        claim = {"text": "East shows about 150.", "citation": rd, "quote": line, "value": "150", "value_type": "number",
                 "row_label": "", "column_header": "", "period": "", "sender": "", "date_as_written": ""}
        return json.dumps({"answers": [{
            "qid": q["qid"], "status": "answered", "answer": "East shows about 150, the highest depot.",
            "citations": [rd], "calculations": [], "instructions_applied": [], "quality_notes": [],
            "missing_evidence": [], "conflicts": [],
            "asks": [{"ask_id": k["ask_id"], "status": "supported", "claims": [claim]} for k in q["asks"]]}
            for q in data["questions"]]})
    return A.fake_responder(purpose, system, prompt, schema)


def _cfg(vision=True, cap=5):
    cfg = copy.deepcopy(L.load_config())
    m = {"provider": "fake", "model_id": "fake-vision-" + uuid.uuid4().hex[:6], "daily_cap": 1000,
         "free_tier_daily_limit": 1000, "prompt_token_budget": 100000}
    if vision:
        m["vision"] = True
    cfg["models"]["fk_v"] = m
    cfg["profiles"]["t"] = {"chain": ["fk_v"]}
    return cfg


def _client(conn, ticket, fake, **kw):
    return L.LLMClient(conn, user_id=USER, ticket_id=ticket, profile="t", config=kw.pop("cfg", None) or _cfg(),
                       providers={"fake": fake}, **kw)


def _image_for(chunk):
    ch = chunk["meta"]["chart"]
    data = PNG
    return ("image/png", data) if hashlib.sha256(data).hexdigest() == ch["crop_sha256"] else None


def _reader(app_conn, worker_conn, ticket, build, client, **kw):
    return CH.ChartReader(app_conn=app_conn, read_conn=worker_conn, user_id=USER, ticket_id=ticket,
                          build_id=build, client=client, image_for_chunk=kw.pop("image_for_chunk", _image_for),
                          log=lambda *_: None, **kw)


def _chart_chunk(conn, ticket, build):
    rows = [r for r in R.read_chunks(conn, USER, ticket, build_id=build) if r["kind"] == "chart"]
    assert len(rows) == 1
    return rows[0]


def _readings(conn, ticket, build):
    return conn.execute("SELECT reading_id, source_chunk_id, label FROM tg.read_chart_readings(%s,%s,%s)",
                        (USER, uuid.UUID(ticket), uuid.UUID(build))).fetchall()


def test_chart_chunk_carries_caption_heading_and_page(worker_conn, chart_ticket):
    t, b = chart_ticket
    c = _chart_chunk(worker_conn, t, b)
    assert CAPTION in c["text"] and "page 1" in c["text"] and c["page_physical"] == 1
    assert "heading_chain" in c["meta"] and c["meta"]["chart"]["crop_sha256"] == PNG_SHA


def test_reading_is_stored_as_a_new_record_and_overwrites_nothing(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    before = {r["chunk_id"]: r["text_sha256"] for r in R.read_chunks(worker_conn, USER, t, build_id=b)}
    chart = _chart_chunk(worker_conn, t, b)
    fake = L.FakeProvider(responder=_vision_responder)
    r = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake)).read(chart)
    assert r is not None and r["kind"] == CH.KIND and r["quality_class"] == CH.QUALITY
    assert r["chunk_id"] not in before and r["meta"]["source_chunk_id"] == chart["chunk_id"]
    assert r["meta"]["label"] == CH.LABEL == "chart reading, approximate, model-read"
    assert "approximate" in r["text"] and "East: 150" in r["text"]
    # the image went to the model once, pinned by hash, and the call is recorded with it
    assert len(fake.sent) == 1 and fake.sent[0]["images"] == [("image/png", PNG_SHA)]
    assert r["meta"]["image_sha256"] == PNG_SHA
    row = worker_conn.execute("SELECT purpose, params FROM tg.read_llm_calls(%s,%s) WHERE call_id = %s",
                              (USER, uuid.UUID(t), uuid.UUID(r["meta"]["call_id"]))).fetchone()
    assert row[0] == "chart_read" and row[1]["images"][0]["sha256"] == PNG_SHA
    # nothing in the build changed
    after = {x["chunk_id"]: x["text_sha256"] for x in R.read_chunks(worker_conn, USER, t, build_id=b)}
    assert after == before


def test_existing_reading_is_reused_without_a_call(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    chart = _chart_chunk(worker_conn, t, b)
    first = _reader(app_conn, worker_conn, t, b,
                    _client(app_conn, t, L.FakeProvider(responder=_vision_responder))).read(chart)
    fake = L.FakeProvider(responder=_vision_responder)
    rd = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake))
    again = rd.read(chart)
    assert again["chunk_id"] == first["chunk_id"] and fake.sent == []
    assert rd.events[-1]["event"] == "existing reading reused"
    assert len([x for x in _readings(worker_conn, t, b) if str(x[1]) == chart["chunk_id"]]) == 1


def test_cap_of_chart_calls_per_ticket(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    chart = dict(_chart_chunk(worker_conn, t, b), chunk_id=str(uuid.uuid4()))   # not yet read
    fake = L.FakeProvider(responder=_vision_responder)
    rd = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake), max_calls=0)
    assert rd.read(chart) is None and fake.sent == []
    assert "cap of 0 chart calls" in rd.events[-1]["event"]
    assert L.load_config()["chart_reading"]["max_calls_per_ticket"] == 5


def test_crop_with_another_hash_is_not_sent(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    chart = dict(_chart_chunk(worker_conn, t, b), chunk_id=str(uuid.uuid4()))
    fake = L.FakeProvider(responder=_vision_responder)
    rd = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake),
                 image_for_chunk=lambda c: None)
    assert rd.read(chart) is None and fake.sent == []
    assert "pinned hash" in rd.events[-1]["event"]


def test_no_vision_model_means_no_call_and_nothing_stored(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    chart = dict(_chart_chunk(worker_conn, t, b), chunk_id=str(uuid.uuid4()))
    n = len(_readings(worker_conn, t, b))
    fake = L.FakeProvider(responder=_vision_responder)
    rd = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake, cfg=_cfg(vision=False)))
    assert rd.read(chart) is None and fake.sent == []
    assert rd.events[-1]["event"].startswith("call failed")
    assert len(_readings(worker_conn, t, b)) == n


def test_unreadable_model_output_is_not_stored(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    chart = dict(_chart_chunk(worker_conn, t, b), chunk_id=str(uuid.uuid4()))
    n = len(_readings(worker_conn, t, b))
    fake = L.FakeProvider(script=['{"legible": true, "reading": "lots"}'])
    rd = _reader(app_conn, worker_conn, t, b, _client(app_conn, t, fake, force=True))
    assert rd.read(chart) is None and rd.events[-1]["event"] == "reading not stored: schema problems"
    assert len(_readings(worker_conn, t, b)) == n


def test_chart_readings_are_append_only_and_guarded(app_conn, worker_conn, chart_ticket):
    t, b = chart_ticket
    for stmt in ("UPDATE tg.chart_readings SET text = 'x'", "DELETE FROM tg.chart_readings"):
        with pytest.raises(Exception):
            app_conn.execute(stmt)
        app_conn.rollback()
    # a reading of a chunk that is not a chart of this build is refused
    para = next(r for r in R.read_chunks(worker_conn, USER, t, build_id=b) if r["kind"] != "chart")
    call = worker_conn.execute("SELECT call_id FROM tg.read_llm_calls(%s,%s) WHERE purpose = 'chart_read' "
                               "LIMIT 1", (USER, uuid.UUID(t))).fetchone()
    assert call is not None
    with pytest.raises(Exception):
        app_conn.execute(
            "INSERT INTO tg.chart_readings (reading_id, ticket_id, build_id, source_chunk_id, call_id, "
            "created_by, image_sha256, label, text, text_sha256, reading) VALUES "
            "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'{}')",
            (uuid.uuid4(), uuid.UUID(t), uuid.UUID(b), uuid.UUID(para["chunk_id"]), call[0], USER, PNG_SHA,
             CH.LABEL, "x", D.sha256_text("x")))
    app_conn.rollback()


class _ChartFirst:
    """The real retriever, with the chart hit moved to rank 1 (the trigger
    under test is 'the top evidence is a chart', not retrieval quality)."""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def retrieve(self, query):
        r = self.inner.retrieve(query)
        hits = sorted(r["hits"], key=lambda h: h["kind"] != "chart")
        assert hits and hits[0]["kind"] == "chart"
        return dict(r, hits=hits)


def test_answer_from_a_chart_reading_is_approximate_and_cites_chart_and_image(app_conn, worker_conn,
                                                                              chart_ticket):
    t, b = chart_ticket
    fake = L.FakeProvider(responder=_vision_responder)
    client = _client(app_conn, t, fake, force=True)
    rd = _reader(app_conn, worker_conn, t, b, client)
    rt = _ChartFirst(RT.Retriever(worker_conn, USER, t, HashEmbedder(), RT.RetrievalConfig(k=50)))

    res = answering.run(conn=worker_conn, user_id=USER, ticket_id=t, retriever=rt, client=client,
                        evidence_k=50, log=lambda *_: None, chart_reader=rd)
    assert rt.build_id == b and res["chart_reading"]["enabled"] and res["readback"]["ok"], res["readback"]
    chart = _chart_chunk(worker_conn, t, b)
    (a,) = res["answers"]
    assert a["status"] == "answered" and a["approximate_sources"], a["flags"]
    assert any(f.startswith(V.FLAG_APPROX) for f in a["flags"])
    kinds = {d["kind"]: d for d in a["citation_details"]}
    assert set(kinds) == {"chart", CH.KIND}
    assert kinds["chart"]["chunk_id"] == chart["chunk_id"]
    assert kinds[CH.KIND]["source_chunk_id"] == chart["chunk_id"]
    assert kinds[CH.KIND]["chart_image"]["image_sha256"] == PNG_SHA
    assert kinds[CH.KIND]["chart_image"]["page_physical"] == 1
    assert all(d["readback"] == "ok" for d in a["citation_details"])


class _ChartAt(_ChartFirst):
    """The chart hit moved to rank 3 (task 7 review fixes: a chart is read when
    it is in the top 3 of a question's evidence, not only at rank 1)."""

    def retrieve(self, query):
        r = self.inner.retrieve(query)
        others = [h for h in r["hits"] if h["kind"] != "chart"]
        chart = [h for h in r["hits"] if h["kind"] == "chart"]
        assert chart and len(others) >= 2
        return dict(r, hits=others[:2] + chart[:1] + others[2:])


@pytest.mark.parametrize("mode,read", [("question+asks", True), ("question", False)])
def test_a_chart_at_rank_3_is_read_only_in_the_new_mode(app_conn, worker_conn, chart_ticket, mode, read):
    t, b = chart_ticket
    def responder(purpose, system, prompt, schema):
        data = A.parse_data_block(prompt) if purpose == "answer" else None
        if data is not None and not any(e["kind"] == CH.KIND for e in data["evidence"]):
            return json.dumps({"answers": [{"qid": q["qid"], "status": "abstain", "answer": "", "citations": [],
                                            "calculations": [], "instructions_applied": [], "quality_notes": [],
                                            "missing_evidence": ["no chart reading"], "asks": [], "conflicts": []}
                                           for q in data["questions"]]})
        return _vision_responder(purpose, system, prompt, schema)
    client = _client(app_conn, t, L.FakeProvider(responder=responder), force=True)
    rd = _reader(app_conn, worker_conn, t, b, client)
    rt = _ChartAt(RT.Retriever(worker_conn, USER, t, HashEmbedder(), RT.RetrievalConfig(k=50)))
    res = answering.run(conn=worker_conn, user_id=USER, ticket_id=t, retriever=rt, client=client,
                        evidence_k=50, log=lambda *_: None, chart_reader=rd, retrieval_mode=mode)
    readings = [r["chart_readings"] for r in res["retrieval"].values() if "chart_readings" in r]
    assert bool(readings) is read, res["retrieval"]
