from __future__ import annotations

import pytest

from ticketgate.config import load_dotenv, parse_deadline, resolve_setting


@pytest.mark.parametrize("raw", ["abc", "", "0", "-5", "nan", "inf", "-inf"])
def test_invalid_deadlines_rejected_with_setting_name(raw):
    with pytest.raises(ValueError, match="MY_DEADLINE"):
        parse_deadline(raw, "MY_DEADLINE")


def test_valid_deadline():
    assert parse_deadline("600", "X") == 600.0
    assert parse_deadline("0.5", "X") == 0.5


def test_dotenv_parsing(tmp_path):
    p = tmp_path / ".env"
    p.write_text('# comment\nA=1\nexport B = "two"\nC=\'3\'\nnot a line\n', encoding="utf-8")
    assert load_dotenv(str(p)) == {"A": "1", "B": "two", "C": "3"}
    assert load_dotenv(str(tmp_path / "missing")) == {}


def test_environment_beats_dotenv_beats_default(monkeypatch):
    monkeypatch.delenv("TG_TEST_SETTING", raising=False)
    assert resolve_setting("TG_TEST_SETTING", {}, "9") == ("9", "default")
    assert resolve_setting("TG_TEST_SETTING", {"TG_TEST_SETTING": "5"}, "9") == ("5", ".env")
    monkeypatch.setenv("TG_TEST_SETTING", "7")
    assert resolve_setting("TG_TEST_SETTING", {"TG_TEST_SETTING": "5"}, "9") == ("7", "environment")
