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
