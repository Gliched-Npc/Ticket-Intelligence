"""Task 8a: second read for identifier values that came from OCR text.

Synthetic answers, synthetic OCR lines, fake readers. No model, no GPU.
"""
import json
import os

import pytest

from ticketgate import reread as RR

PART = "part-0001"
AGREE_FLAG = "OCR identifier, two readers agree (agreement is not proof)"
SINGLE_FLAG = "single OCR reading, not re-read"


class FakePages:
    """lines_for(part_id, page) -> OCR lines, or None when the page is not OCR."""

    def __init__(self, lines, image=True):
        self.lines = lines
        self.image = image

    def lines_for(self, part_id, page):
        if part_id == PART and page == 7:
            return self.lines
        return None

    def image_for(self, part_id, page):
        return "page-image" if self.image else None


class FakeReader:
    def __init__(self, text=None, fail=None):
        self.text, self.fail, self.jobs = text, fail, []

    def __call__(self, jobs):
        self.jobs += jobs
        if self.fail:
            raise RuntimeError(self.fail)
        return {j["key"]: {"text": self.text, "seconds": 0.5, "gpu_peak_mb": 1234.0} for j in jobs}


def _answer(value, answer_text=None, kind="text", cite_kind="paragraph", part=PART, page=7):
    claim = {"text": f"The address is {value}.", "citation": "C1", "quote": f"Mail: {value}",
             "value": value, "value_type": kind}
    return {"qid": "Q1", "status": "answered",
            "answer": answer_text if answer_text is not None else f"The address is {value}.",
            "flags": [],
            "asks": [{"ask_id": "A1", "status": "supported", "problems": [], "notes": [],
                      "claims": [{"claim": claim, "verified": True, "problems": [], "notes": []}]}],
            "citation_details": [{"citation": "C1", "part_id": part, "page_physical": page,
                                  "kind": cite_kind, "message_ref": None}]}


LINES = [{"text": "Contact us", "box": [10, 10, 100, 30]},
         {"text": "Mail: info.desk@exarnple.test", "box": [10, 40, 300, 60]}]


def test_identifiers_found_in_text():
    ids = RR.identifiers("Write to info.desk@example.test or see https://example.test/a, ref AB12CD; year 2024-25.")
    kinds = {(k, v) for k, v in ids}
    assert ("email", "info.desk@example.test") in kinds
    assert ("url", "https://example.test/a") in kinds
    assert ("code", "AB12CD") in kinds
    assert not any(v == "2024-25" for _, v in ids)          # no letter: not a code
    assert not any(v == "example.test" for _, v in ids)     # inside the email: not counted again


def test_readers_agree_keeps_verified_and_flags():
    a = _answer("info.desk@exarnple.test")
    reader = FakeReader(text="Mail: info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), reader)
    assert a["status"] == "answered"
    assert a["asks"][0]["claims"][0]["verified"] is True
    assert any(AGREE_FLAG in f for f in a["flags"])
    assert len(reader.jobs) == 1
    assert recs[0]["outcome"] == "agree"
    assert recs[0]["reading_a"] == "Mail: info.desk@exarnple.test"
    assert recs[0]["reading_b"] == "Mail: info.desk@exarnple.test"
    assert recs[0]["crop_box"] and recs[0]["seconds"] == 0.5


def test_readers_differ_shows_both_and_downgrades():
    a = _answer("info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), FakeReader(text="Mail: info.desk@example.test"))
    assert a["status"] == "partly"
    assert a["asks"][0]["status"] == "partly"
    r = a["asks"][0]["claims"][0]
    assert r["verified"] is False
    both = " ".join(r["problems"]) + " ".join(a["flags"]) + a["answer"]
    assert "info.desk@exarnple.test" in both and "info.desk@example.test" in both
    assert "info.desk@example.test" in a["answer"]          # both readings in the answer text: none chosen
    assert a["identifier_readings"][0]["reading_a_value"] == "info.desk@exarnple.test"
    assert a["identifier_readings"][0]["reading_b_values"] == ["info.desk@example.test"]
    assert recs[0]["outcome"] == "differ"


def test_crop_missing_flags_single_reading_and_never_fails():
    a = _answer("info.desk@exarnple.test")
    reader = FakeReader(text="unused")
    recs = RR.apply([a], FakePages(LINES, image=False), reader)
    assert reader.jobs == []
    assert a["status"] == "answered"
    assert any(SINGLE_FLAG in f for f in a["flags"])
    assert not any(AGREE_FLAG in f for f in a["flags"])
    assert recs[0]["outcome"] == "not re-read"


def test_reader_failure_flags_single_reading_and_never_fails():
    a = _answer("info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), FakeReader(fail="CUDA out of memory"))
    assert a["status"] == "answered"
    assert any(SINGLE_FLAG in f for f in a["flags"])
    assert recs[0]["outcome"] == "not re-read" and "CUDA" in recs[0]["reason"]


def test_reader_empty_reading_is_not_agreement():
    a = _answer("info.desk@exarnple.test")
    RR.apply([a], FakePages(LINES), FakeReader(text=""))
    assert not any(AGREE_FLAG in f for f in a["flags"])
    assert a["status"] == "partly"


def test_invented_email_is_not_re_read_or_stamped():
    a = _answer("info.desk@exarnple.test",
                answer_text="The address is info.desk@exarnple.test; also write to boss@invented.test.")
    reader = FakeReader(text="Mail: info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), reader)
    assert len(reader.jobs) == 1                              # only the one on an OCR line
    assert all("boss@invented.test" not in f or AGREE_FLAG not in f for f in a["flags"])
    assert [r["identifier"] for r in recs] == ["info.desk@exarnple.test"]


def test_identifier_from_email_body_is_not_re_read():
    a = _answer("info.desk@exarnple.test", cite_kind="email_message", part=None, page=None)
    reader = FakeReader(text="x")
    recs = RR.apply([a], FakePages(LINES), reader)
    assert reader.jobs == [] and recs == [] and a["flags"] == []


def test_identifier_only_in_answer_text_is_re_read():
    a = _answer("Contact us", answer_text="Write to info.desk@exarnple.test.")
    a["asks"][0]["claims"][0]["claim"]["value"] = "Contact us"
    RR.apply([a], FakePages(LINES), FakeReader(text="Mail: info.desk@exarnpie.test"))
    assert a["status"] == "partly"
    assert "info.desk@exarnpie.test" in a["answer"]


def test_receipts_have_no_paths(tmp_path):
    a = _answer("info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), FakeReader(text="Mail: info.desk@exarnple.test"))
    RR.write_receipts(str(tmp_path), recs)
    raw = (tmp_path / "identifier_rereads.json").read_text(encoding="utf-8")
    doc = json.loads(raw)
    assert doc["rereads"][0]["reading_a"] and "crop_box" in doc["rereads"][0]
    assert "page-image" not in raw and ":\\" not in raw and "/work/" not in raw


@pytest.mark.parametrize("amount", ["65bn", "£65bn", "12.5m", "300k", "25bp", "40bps", "7tn", "$3bn", "€12m",
                                    "4.2pp", "15mn", "3x"])
def test_amounts_with_a_unit_or_currency_are_not_codes(amount):
    assert RR.identifiers(f"Spending rose to {amount} in the year.") == []


def test_real_codes_are_still_found_beside_amounts():
    ids = RR.identifiers("Ref HC1234 and AB12CD covered £65bn and 12m.")
    assert ids == [("code", "HC1234"), ("code", "AB12CD")]


@pytest.mark.parametrize("token", ["£12A4", "$7Q9Z", "€AB12", "¥4K2B"])
def test_currency_symbol_before_a_letter_digit_token_is_not_a_code(token):
    # no unit suffix: only the currency rule can exclude these
    assert RR.identifiers(f"Paid {token} today.") == []


def test_dpi_and_padding_meet_wave_a_floor():
    assert 300 <= RR.READ_DPI <= 400
    assert RR.PAD_PX >= 8


def test_pdf_bytes_fn_renders_high_dpi_crop_and_falls_back():
    import pdfbuild
    pdf = pdfbuild.build_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: pdfbuild.PAGES,
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R >>",
        4: pdfbuild.CONTENT,
    })
    a = _answer("info.desk@exarnple.test")
    a["citation_details"][0]["page_physical"] = 1
    pages = FakePages(LINES)
    pages.lines_for = lambda pid, pg: LINES if pid == PART and pg == 1 else None
    reader = FakeReader(text="Mail: info.desk@exarnple.test")
    recs = RR.apply([a], pages, reader, pdf_bytes_fn=lambda pid: pdf if pid == PART else None)
    assert recs[0]["outcome"] == "agree"
    assert recs[0]["crop_source"] == "pdf"
    assert recs[0]["source_image_dpi"] == RR.READ_DPI
    assert "crop_png_b64" in reader.jobs[0] and reader.jobs[0]["crop_png_b64"]

    # When pdf_bytes_fn returns None, falls back safely to frozen page150_upright.png
    a2 = _answer("info.desk@exarnple.test")
    reader2 = FakeReader(text="Mail: info.desk@exarnple.test")
    recs2 = RR.apply([a2], FakePages(LINES), reader2, pdf_bytes_fn=lambda pid: None)
    assert recs2[0]["crop_source"] == "page150_upright"
    assert recs2[0]["source_image_dpi"] == RR.SOURCE_DPI


def test_page_image_fn_hook():
    a = _answer("info.desk@exarnple.test")
    reader = FakeReader(text="Mail: info.desk@exarnple.test")
    recs = RR.apply([a], FakePages(LINES), reader,
                    page_image_fn=lambda pid, pg: {"image": "custom_300.png", "dpi": 300})
    assert recs[0]["crop_source"] == "page_image_fn"
    assert recs[0]["source_image_dpi"] == 300
    assert reader.jobs[0]["image"] == "custom_300.png"
    assert reader.jobs[0]["scale"] == 1.0


def test_confusable_ocr_identifier_bypass_is_caught():
    """Closing the q/g bypass: OCR line has public.enguiries, answer has public.enquiries."""
    lines = [{"text": "Contact public.enguiries@example.test", "box": [10, 40, 300, 60]}]
    a = _answer("public.enquiries@example.test")
    a["unsupported_asks"] = []
    # Even if second reader returns enquiries (disagreeing with Stage-1 enguiries) without tiebreaker -> differ
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Contact public.enquiries@example.test"))
    assert recs[0]["outcome"] == "differ"
    assert a["status"] == "partly"
    assert a["asks"][0]["status"] == "partly"
    assert [u["ask_id"] for u in a["unsupported_asks"]] == ["A1"]
    assert "Not supported by the cited evidence: A1" in a["answer"]


def test_tiebreaker_fn_resolves_2_of_3_or_reports_3_way_differ():
    lines = [{"text": "Contact public.enguiries@example.test", "box": [10, 40, 300, 60]}]
    # Stage-2 + tiebreaker both read enquiries -> resolved
    a1 = _answer("public.enquiries@example.test")
    recs1 = RR.apply([a1], FakePages(lines), FakeReader(text="Contact public.enquiries@example.test"),
                     tiebreaker_fn=lambda job: {"text": "public.enquiries@example.test", "model": "vision-tb"})
    assert recs1[0]["outcome"] == "agree_tiebreak"
    assert a1["status"] == "answered"
    assert any("2-of-3 readers agree" in f for f in a1["flags"])

    # Tiebreaker disagrees too -> stays differ and downgrades
    a2 = _answer("public.enquiries@example.test")
    recs2 = RR.apply([a2], FakePages(lines), FakeReader(text="Contact public.enqviries@example.test"),
                     tiebreaker_fn=lambda job: {"text": "public.enguiries@example.test", "model": "vision-tb"})
    assert recs2[0]["outcome"] == "differ"
    assert a2["status"] == "partly"
    assert recs2[0]["reading_c"] == "public.enguiries@example.test"


def test_cited_texts_fn_catches_non_verbatim_identifier_drift():
    a = _answer("public.enquiries@example.test", cite_kind="paragraph", part=None, page=None)
    recs = RR.apply([a], FakePages(LINES), FakeReader(text="unused"),
                    cited_texts_fn=lambda ans: ["Contact public.enguiries@example.test for details."])
    assert recs == []
    assert a["status"] == "partly"
    assert any("does not appear verbatim in cited chunk text" in f for f in a["flags"])


def test_unsupported_asks_and_suffix_updated_when_reread_downgrades():
    a = _answer("info.desk@exarnple.test",
                answer_text="The address is info.desk@exarnple.test.\n\nNot supported by the cited evidence: A2 old.")
    a["asks"].append({"ask_id": "A2", "ask": "old", "status": "partly", "problems": [], "notes": [], "claims": []})
    a["asks"][0]["ask"] = "give address"
    a["unsupported_asks"] = [{"ask_id": "A2", "ask": "old", "status": "partly"}]
    RR.apply([a], FakePages(LINES), FakeReader(text="Mail: info.desk@example.test"))
    assert [u["ask_id"] for u in a["unsupported_asks"]] == ["A1", "A2"]
    assert a["answer"].endswith("Not supported by the cited evidence: A1 give address (only partly); A2 old (only partly).")


def test_2_of_3_overrides_stage1_quote_typo_when_answer_uses_consensus():
    lines = [{"text": "Email:help.deskk@example.test", "box": [10, 40, 300, 60]}]
    a = _answer("help.deskk@example.test", answer_text="Contact help.desk@example.test on page 7.", page=7)
    a["asks"][0]["claims"][0]["claim"]["quote"] = "Email:help.deskk@example.test"
    a["unsupported_asks"] = []
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Email: help.desk@example.test"),
                    tiebreaker_fn=lambda job: {"text": "help.desk@example.test", "model": "vision-tb"})
    assert recs and all(r["outcome"] == "agree_tiebreak" for r in recs)
    assert a["status"] == "answered"
    assert a["asks"][0]["claims"][0]["verified"] is True
    assert "neither is chosen" not in a["answer"]



def test_2_of_3_corrects_a_stage1_typo_the_answer_repeated():
    """The model copied the Stage-1 OCR typo (the only text it saw); Stage-2 and the
    tiebreaker agree on another value: the answer and claim take the majority value,
    the source quote and reading A stay as read, and a flag records the correction."""
    lines = [{"text": "Email:help.deskk@example.test", "box": [10, 40, 300, 60]}]
    a = _answer("help.deskk@example.test", answer_text="Contact help.deskk@example.test on page 7.", page=7)
    a["asks"][0]["claims"][0]["claim"]["quote"] = "Email:help.deskk@example.test"
    a["unsupported_asks"] = []
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Email: help.desk@example.test"),
                    tiebreaker_fn=lambda job: {"text": "help.desk@example.test", "model": "vision-tb"})
    assert recs[0]["outcome"] == "agree_tiebreak"
    assert recs[0]["corrected_to"] == "help.desk@example.test"
    assert recs[0]["reading_a"] == "Email:help.deskk@example.test"
    assert a["status"] == "answered"
    assert a["answer"] == "Contact help.desk@example.test on page 7."
    r = a["asks"][0]["claims"][0]
    assert r["verified"] is True and a["asks"][0]["status"] == "supported"
    assert r["claim"]["value"] == "help.desk@example.test"
    assert "help.desk@example.test" in r["claim"]["text"] and "deskk" not in r["claim"]["text"]
    assert r["claim"]["quote"] == "Email:help.deskk@example.test"
    assert any("corrected by 2-of-3 readers" in f and "help.deskk@example.test" in f for f in a["flags"])
    assert "neither is chosen" not in a["answer"]


def test_an_answer_that_already_names_both_readings_is_left_as_written():
    """The model gave the right value and itself noted the source's typo: no rewrite."""
    lines = [{"text": "Email:help.deskk@example.test", "box": [10, 40, 300, 60]}]
    text = "Contact help.desk@example.test (printed as help.deskk@example.test in the source) on page 7."
    a = _answer("help.deskk@example.test", answer_text=text, page=7)
    a["asks"][0]["claims"][0]["claim"]["quote"] = "Email:help.deskk@example.test"
    a["unsupported_asks"] = []
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Email: help.desk@example.test"),
                    tiebreaker_fn=lambda job: {"text": "help.desk@example.test", "model": "vision-tb"})
    assert recs[0]["outcome"] == "agree_tiebreak" and "corrected_to" not in recs[0]
    assert a["answer"] == text and a["status"] == "answered"
    assert any("also quotes the Stage-1 OCR reading" in f for f in a["flags"])


def test_no_correction_without_a_majority():
    lines = [{"text": "Email:help.deskk@example.test", "box": [10, 40, 300, 60]}]
    # Stage-2 and tiebreaker each read something different: no majority, stays differ
    a = _answer("help.deskk@example.test", answer_text="Contact help.deskk@example.test on page 7.", page=7)
    a["unsupported_asks"] = []
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Email: help.desk@example.test"),
                    tiebreaker_fn=lambda job: {"text": "help.dest@example.test", "model": "vision-tb"})
    assert recs[0]["outcome"] == "differ"
    assert a["status"] == "partly"
    assert "help.deskk@example.test" in a["answer"]
    # No tiebreaker at all: two readers only, never corrected
    b = _answer("help.deskk@example.test", answer_text="Contact help.deskk@example.test on page 7.", page=7)
    recs_b = RR.apply([b], FakePages(lines), FakeReader(text="Email: help.desk@example.test"))
    assert recs_b[0]["outcome"] == "differ"
    assert "corrected_to" not in recs_b[0]
    assert b["status"] == "partly"


def test_correction_is_not_applied_to_a_different_kind_of_identifier():
    # The tiebreaker read a URL, not an email: no shared email value, no correction
    lines = [{"text": "Email:help.deskk@example.test", "box": [10, 40, 300, 60]}]
    a = _answer("help.deskk@example.test", answer_text="Contact help.deskk@example.test on page 7.", page=7)
    recs = RR.apply([a], FakePages(lines), FakeReader(text="Email: help.desk@example.test"),
                    tiebreaker_fn=lambda job: {"text": "www.example.test/help", "model": "vision-tb"})
    assert recs[0]["outcome"] == "differ"
    assert a["status"] == "partly"
