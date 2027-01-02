"""The unit a table title states, in any currency. Made-up titles."""

import pytest

from ticketgate import docmodel as D
from ticketgate import verify as V


@pytest.mark.parametrize("title, scale", [
    ("NOK million", ("NOK", 10**6)), ("Ferry projects, Nok thousand", ("NOK", 1000)), ("Ward costs (€m)", ("EUR", 10**6)),
    ("Grants in millions", ("count", 10**6)), ("Library budget, SEK'000", ("SEK", 1000)), ("Zoo income: £ million", ("GBP", 10**6))])
def test_a_title_states_its_unit(title, scale):
    raw = D.title_unit(title)[1]
    assert V.unit_scale(raw)[:2] == scale


@pytest.mark.parametrize("title", ["Grants over 3 million", "The million trees plan", "Staff by profession", None, "Loans above £1 million a year"])
def test_a_title_that_only_has_the_word_states_none(title):
    assert D.title_unit(title) == (None, None)
