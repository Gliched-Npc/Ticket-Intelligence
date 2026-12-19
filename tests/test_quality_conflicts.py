"""Task 8 step 2: value conflicts (rounding-aware, exact measure key), with the
false-alarm traps of docs/8_data_quality_plan.md section 7.2. Synthetic
chunks only; every name and value is made up."""
from ticketgate import quality as Q
from tests.test_quality_facts import chunk, row


def issues(*chunks, **kw):
    return Q.conflicts(Q.facts(list(chunks)), **kw)


def tile(label_text, periods, values, *, page=5, y=500):
    lab = chunk("paragraph", label_text, page=page, bbox=[100, y, 250, y + 60])
    per = chunk("paragraph", "\n".join(periods), page=page, bbox=[300, y - 60, 520, y - 30])
    val = chunk("paragraph", "\n".join(values), page=page, bbox=[300, y + 10, 520, y + 60])
    return [lab, per, val]


# --- injected conflicts are found -------------------------------------------

def test_graphic_against_text_with_pronoun_subject():
    cs = tile("Widget output per head\ngrowth (%)", ["2031-32", "2030-31"], ["0.7%", "-1.1%"])
    text = chunk("paragraph", "Widget output per head fell by 1.1% in 2030-31, as demand weakened. "
                              "In 2031-32, it increased slightly by 0.3%.", page=5)
    out = issues(*cs, text)
    assert len(out) == 1
    i = out[0]
    assert i["type"] == "conflict" and i["class"] == "unchecked"
    assert {e["raw"] for e in i["evidence"]} == {"0.7%", "0.3%"}
    assert {e["source"] for e in i["evidence"]} == {"figure", "text"}
    assert "0.7% (graphic)" in i["summary"] and "0.3% (text)" in i["summary"]
    assert i["details"]["period"] == "FY2031-32"


def test_table_against_text_across_pages_and_attachments():
    t = row("Gizmo spending", [("2031-32", "41.2", 41.2)], page=9)
    p = chunk("paragraph", "Gizmo spending was £47.5m in 2031-32.", page=2, part="part-2")
    out = issues(t, p)
    assert len(out) == 1 and out[0]["pages"] == [2, 9]
    assert len({e["location"]["part_id"] for e in out[0]["evidence"]}) == 2


def test_table_against_table_with_same_title():
    a = row("Gizmo spending", [("2031-32", "41.2", 41.2)], key="t1", page=9)
    b = row("Gizmo spending", [("2031-32", "44.0", 44.0)], key="t7", page=30)
    assert len(issues(a, b)) == 1


def test_scale_written_wrongly_is_a_unit_issue():
    t = row("Gizmo spending", [("2031-32", "41.2", 41.2)], unit="£m")
    p = chunk("paragraph", "Gizmo spending was £41.2bn in 2031-32.")
    out = issues(t, p)
    assert [i["type"] for i in out] == ["unit"]


# --- false-alarm traps (section 7.2) ----------------------------------------

def test_trap_same_words_different_measure():
    cs = tile("Widget output growth (%)", ["2031-32"], ["1.3%"])
    text = chunk("paragraph", "Widget output per head increased by 0.3% in 2031-32.", page=5)
    assert issues(*cs, text) == []


def test_trap_same_measure_different_year_scope_or_basis():
    t = row("Gizmo spending", [("2031-32", "41.2", 41.2), ("Core 2031-32", "38.0", 38.0),
                               ("Forecast 2031-32", "45.0", 45.0)])
    cs = [chunk("paragraph", "Gizmo spending was £39.9m in 2030-31."),
          chunk("paragraph", "Restated gizmo spending was £40.0m in 2031-32."),
          chunk("paragraph", "Adjusted gizmo spending was £43.0m in 2031-32.")]
    assert issues(t, *cs) == []


def test_trap_rounding_agrees():
    t = row("Gizmo spending", [("2031-32", "28,873", 28873.0)], unit="£m")
    p = chunk("paragraph", "Gizmo spending was £28.9bn in 2031-32.")
    p2 = chunk("paragraph", "Gizmo spending was £29bn in 2031-32.")
    assert issues(t, p, p2) == []


def test_trap_change_vs_level():
    t = row("Gizmo spending", [("2031-32", "4.0%", 4.0)], unit="%")
    p = chunk("paragraph", "Gizmo spending rose by 6% in 2031-32.")
    assert issues(t, p) == []


def test_trap_prior_year_comparison_on_one_line():
    t = row("Gizmo spending", [("2031-32", "41.2", 41.2), ("2030-31", "38.0", 38.0)])
    cs = [chunk("paragraph", "Gizmo spending was £41.2m in 2031-32, compared with £38.0m in 2030-31."),
          chunk("paragraph", "Gizmo spending was £41.2m (2030-31: £38.0m)."),
          chunk("paragraph", "Gizmo spending rose to £41.2m in 2031-32 from £38.0m.")]
    assert issues(t, *cs) == []


def test_trap_value_outside_a_bracket_does_not_take_its_period():
    p = chunk("paragraph", "Gizmo assets totalled £906m (2030-31: £877m), of this £438m (2030-31: £546m) "
                           "was held as cash.")
    assert issues(p) == []


def test_trap_ranges_and_measure_after_the_value():
    cs = [chunk("paragraph", "In 2031-32, gizmo pay ranged from £24,400 to £214,400."),
          chunk("paragraph", "Gizmo Fund holds widget assets of £98m (2030-31: £10m) and £22m of widget "
                             "liabilities (2030-31: £25m).")]
    assert issues(*cs) == []


def test_trap_same_words_in_two_paragraphs_are_not_compared():
    a = chunk("paragraph", "For 2031-32, employer contributions of £40.9 million were payable to scheme A.")
    b = chunk("paragraph", "During 2031-32, employer contributions of £0.3 million were payable to scheme B.")
    assert issues(a, b) == []


def test_trap_two_values_in_one_sentence_are_two_measures():
    # mean against median; own figure against a benchmark (unseen HSE p88, Ofgem p77)
    for s in ("On 31 March 2031, our mean gizmo gap was 18% and our median was 21.2%.",
              "In 2031-32, gizmo turnover was 16.3%. This compares to a sector average of 7.4% in 2031-32."
              .replace(". This", ", which compares to")):
        assert issues(chunk("paragraph", s)) == [], s


def test_trap_sentences_naming_different_schemes_are_not_compared():
    # one paragraph, parallel sentences about two named schemes or suppliers (unseen Ofgem p117, p123)
    a = chunk("paragraph", "During 2031-32, Gizmo Office paid £58,968 to the agency for Ann Lee’s services. "
                           "During 2031-32, Gizmo Office paid £7,500 to the Widget Policy Forum.")
    b = chunk("paragraph", "Errors in payments during 2031-32 under the Widget Upgrade Scheme were estimated at 1.18%. "
                           "Errors in payments during 2031-32 under the Gizmo Heat Schemes were estimated at 0.3%.")
    assert issues(a) == [] and issues(b) == []


def test_sentences_naming_the_same_body_still_conflict():
    # a planted restatement in one paragraph: only one side names anything new, so it is still found
    c = chunk("paragraph", "In 2031-32, Gizmo Office revenue was £52m. "
                           "As audited by Widget LLP, Gizmo Office revenue in 2031-32 was £57m.")
    assert [i["type"] for i in issues(c)] == ["conflict"]


def test_trap_untitled_tables_are_not_compared():
    a = row("Gizmo spending", [("2031-32", "41.2", 41.2)], key="t1", title=None)
    b = row("Gizmo spending", [("2031-32", "44.0", 44.0)], key="t7", title=None)
    assert issues(a, b) == []


def test_values_inside_one_table_are_left_to_the_arithmetic_check():
    a = row("Gizmo spending", [("2031-32", "41.2", 41.2), ("2031-32", "44.0", 44.0)])
    assert issues(a) == []


def test_similarity_pass_is_optional_and_labelled():
    t = row("Total gizmo spending", [("2031-32", "41.2", 41.2)])
    p = chunk("paragraph", "Total gizmo expenditure was £47.5m in 2031-32.")
    assert issues(t, p) == []
    out = issues(t, p, similar=lambda a, b: {"spending", "expenditure"} <= set(a) | set(b))
    assert len(out) == 1 and out[0]["match"] == "similarity"
    assert "matched by similarity" in out[0]["summary"]


def test_issue_keys_are_stable():
    t = row("Gizmo spending", [("2031-32", "41.2", 41.2)], page=9)
    p = chunk("paragraph", "Gizmo spending was £47.5m in 2031-32.", page=2)
    assert issues(t, p)[0]["key"] == issues(t, p)[0]["key"]
