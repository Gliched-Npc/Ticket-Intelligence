# Mutation run

Suite `5e` (`scripts/mutation_check.py --suite 5e`): 72 of 72 mutations killed, 0 survivors; 165 baseline tests green before and after.
Start 2026-12-12T16:29:19Z, end 2026-12-12T16:52:28Z.
Another process touched the shared test database in one window during this run; the log shows no database errors.

Full log, unchanged:

```text
start 2026-12-12T16:29:19Z
baseline (no mutation): PASS  [165 passed in 32.03s]
  (33 s)

V1 [cited id not in the prompt accepted] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_cited_id_not_in_prompt_is_removed_and_answer_abstains
V2 [number not in a cited chunk accepted] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_number_not_in_cited_chunk_is_flagged
V3 [Python arithmetic ignores the named roles (b - a)] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_python_result_is_rendered_beside_the_model_text
V4 [uncited answer allowed] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_cited_id_not_in_prompt_is_removed_and_answer_abstains
V5 [unresolved reading shown without warning (verification)] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_unresolved_reading_carries_warning_and_both_readings
V6 [unresolved reading shown without warning (prompt)] ticketgate/answer.py: KILLED
     failed: tests/test_answering.py::test_unresolved_reading_carries_warning_and_both_readings
D1 [answered kept although missing evidence is listed] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_missing_evidence_downgrades_answered_to_partly
D2a [scale units (£000 / £m) not converted] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_thousands_and_millions_are_converted_exactly
D2b [sign error in the answer text not flagged] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_sign_error_in_the_answer_text_is_flagged
D3a [page refs, citations, years, list numbers and dates not masked] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_pages_citations_years_list_numbers_and_dates_are_not_flagged
D3b [rounded numbers not recognised] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_number_that_differs_only_by_rounding_is_classified_rounded
D4a [chart reading not flagged approximate] ticketgate/verify.py: KILLED
     failed: tests/test_charts.py::test_answer_from_a_chart_reading_is_approximate_and_cites_chart_and_image
D4b [chart reading cited without its source chart chunk] ticketgate/verify.py: KILLED
     failed: tests/test_charts.py::test_answer_from_a_chart_reading_is_approximate_and_cites_chart_and_image
D4c [chart call cap ignored] ticketgate/charts.py: KILLED
     failed: tests/test_charts.py::test_cap_of_chart_calls_per_ticket
D6 [leak guard off] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_leak_guard_withholds_internal_details[The
D10 [an earlier pack directory can be reused] ticketgate/pack.py: KILLED
     failed: tests/test_answering.py::test_each_run_gets_a_new_directory_and_latest_points_at_it
E1a [claim quote not checked against its cited item] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_claim_citing_the_right_chunk_but_stating_what_it_does_not_say_is_downgraded
E1b [claim numbers not checked against its quote] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_claim_citing_the_right_chunk_but_stating_what_it_does_not_say_is_downgraded
E1c [answer kept although no claim verifies] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_claim_citing_the_right_chunk_but_stating_what_it_does_not_say_is_downgraded
E1d [OCR confusables not normalised] ticketgate/docmodel.py: KILLED
     failed: tests/test_answering.py::test_quote_normalisation_absorbs_ocr_noise_only
E1e [table cell provenance not checked] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_table_value_must_name_its_cell_and_match_the_stored_row_label
E1f [claimed row label not compared with the stored row] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_table_value_must_name_its_cell_and_match_the_stored_row_label
E2a [answered allowed with an unsupported ask] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_claim_citing_the_right_chunk_but_stating_what_it_does_not_say_is_downgraded
E2b [an ask missing from the answer counts as supported] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_answer_is_answered_only_when_every_ask_is_supported
E2c [unsupported asks not listed in the final text] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_answer_is_answered_only_when_every_ask_is_supported
E2d [call-1 ask quotes not checked against the question] ticketgate/answer.py: KILLED
     failed: tests/test_answering.py::test_call1_asks_must_quote_the_question_else_the_whole_question_is_one_ask
E3a [a dash cell named by a claim may be stated as zero] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_dash_or_empty_cell_is_never_stated_as_zero
E3b [answer text may state zero for a dash cell] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_dash_or_empty_cell_is_never_stated_as_zero
E4a [conflict quotes not checked] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_conflict_between_a_graphic_and_its_paragraph_is_reported_with_both_quotes
E4b [conflict values need not be in the answer] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_conflict_between_a_graphic_and_its_paragraph_is_reported_with_both_quotes
E5a [quoted message's sender and date not checked] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_claim_from_quoted_history_carries_the_quoted_messages_own_sender_and_date
E5b [quote from a quoted message accepted under the outer message] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_a_claim_from_quoted_history_carries_the_quoted_messages_own_sender_and_date
F1 [a zero beside the dash sentence is exempted again] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix1_zero_for_a_dash_cell_is_flagged_even_beside_the_dash_sentence
F2a [a quote need not hold the claimed value] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix2_no_length_floor_quote_must_hold_the_value_or_the_cell_must_check
F2b [a verified stored cell does not forgive the quote] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix2_no_length_floor_quote_must_hold_the_value_or_the_cell_must_check
F3a [unit strings (£000) read as amounts] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix3_unit_strings_and_names_with_numbers_are_not_amounts
F3b [names with numbers (IFRS 17) read as amounts] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix3_unit_strings_and_names_with_numbers_are_not_amounts
F4 [a date-typed value is checked as a number] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix4_a_date_value_is_valid_when_the_claim_is_typed_as_a_date
F5 [ellipsis fragments not required in order] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_fix5_an_ellipsis_joins_fragments_found_in_order
E6 [refusal sentence dropped when another field leaks] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_leak_in_one_field_redacts_that_field_only_and_keeps_the_refusal
B4a [page claim not compared with the chunk's page metadata] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b4_a_page_claim_is_checked_against_the_cited_chunks_page_metadata
B4b ['printed' qualifier ignored (physical page accepted as printed)] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b4_a_page_claim_is_checked_against_the_cited_chunks_page_metadata
B4c [page claim on an email message accepted] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b4_a_page_claim_is_checked_against_the_cited_chunks_page_metadata
B1a [a number need not be taller than its labels to be a value] ticketgate/figure_geometry.py: KILLED
     failed: tests/test_figure_geometry.py::test_a_low_score_or_short_number_is_not_a_value_and_nothing_pairs_without_values
B1b [timeline box paired with the first month, not the nearest] ticketgate/figure_geometry.py: KILLED
     failed: tests/test_figure_geometry.py::test_timeline_boxes_pair_with_the_nearest_month_on_the_spine
B1c [a large vertical gap does not end a label] ticketgate/figure_geometry.py: KILLED
     failed: tests/test_figure_geometry.py::test_infographic_values_pair_with_the_labels_under_them
B1d [figure text evidence not flagged as approximate] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b1_figure_text_evidence_is_flagged_as_approximate
B2a [exact leg reads text_norm, not the search copy] ticketgate/retrieve.py: KILLED
     failed: tests/test_rag_db.py::test_b2_query_finds_a_chunk_whose_date_has_an_ocr_confusable
B2b [query not search-normalised] ticketgate/retrieve.py: KILLED
     failed: tests/test_rag_db.py::test_b2_query_finds_a_chunk_whose_date_has_an_ocr_confusable
B3a [header/footer/number regions chunked as text] ticketgate/chunking.py: KILLED
     failed: tests/test_chunk_hygiene.py::test_header_footer_and_page_number_regions_are_metadata_not_text_or_headings
B3b [list intro not kept with its bullets] ticketgate/chunking.py: KILLED
     failed: tests/test_chunk_hygiene.py::test_a_list_intro_stays_with_its_bullets_in_one_chunk
B4d [a page claim needs a quote again] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b4_a_page_claim_needs_no_quote_only_the_page_metadata
B5a [a constraint ask is checked as a deliverable (needs claims)] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b5_constraint_asks_need_no_claim_and_python_checks_the_unit
B5b [the unit constraint is not checked] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b5_constraint_asks_need_no_claim_and_python_checks_the_unit
B5e [a unit wrapped around a number is not recognised] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_injected_503_is_retried_with_backoff_then_the_next_model_is_tried
B6b [a value's ellipsis fragments are not accepted] ticketgate/verify.py: KILLED
     failed: tests/test_answering.py::test_b6_a_text_value_may_join_fragments_of_its_quote_with_an_ellipsis
B5c [a question of constraints only is accepted] ticketgate/answer.py: KILLED
     failed: tests/test_answering.py::test_b5_call1_asks_carry_a_kind_and_fail_closed_to_deliverable
B5d [a missing kind becomes a constraint (fail open)] ticketgate/answer.py: KILLED
     failed: tests/test_answering.py::test_answer_is_answered_only_when_every_ask_is_supported
B6a [the prompt no longer says how to join quote fragments] ticketgate/answer.py: KILLED
     failed: tests/test_answering.py::test_b6_the_answer_prompt_says_how_to_join_quote_fragments
R1 [second reading not compared (every re-read counts as agreement)] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_readers_differ_shows_both_and_downgrades
R2 [readers differ but the answer stays answered] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_readers_differ_shows_both_and_downgrades
R3 [readers differ but the claim stays verified] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_readers_differ_shows_both_and_downgrades
R4 [the second reading is not shown in the answer text] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_readers_differ_shows_both_and_downgrades
R5 [a missing crop or failed reader is not flagged] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_crop_missing_flags_single_reading_and_never_fails
R6 [identifiers cited from the email body are re-read] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_identifier_from_email_body_is_not_re_read
R7 [an amount with a unit suffix is taken for a code] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_amounts_with_a_unit_or_currency_are_not_codes[65bn]
R8 [an amount after a currency symbol is taken for a code] ticketgate/reread.py: KILLED
     failed: tests/test_reread.py::test_currency_symbol_before_a_letter_digit_token_is_not_a_code[\xa312A4]
P1 [replay-only falls through to sending] ticketgate/llm.py: KILLED
     failed: tests/test_answering.py::test_replay_only_same_prompt_different_request_stops_and_sends_nothing
P2 [replay-only uses the real provider (network)] ticketgate/llm.py: KILLED
     failed: tests/test_answering.py::test_replay_only_changed_prompt_stops_with_no_recorded_call
P4 [--ticket accepts a ticket without a sealed build] scripts/answer_ticket.py: KILLED
     failed: tests/test_answering.py::test_ticket_flag_selects_explicitly_and_refuses_bad_ids
P5 [--ticket accepts another email's ticket] scripts/answer_ticket.py: KILLED
     failed: tests/test_answering.py::test_ticket_flag_selects_explicitly_and_refuses_bad_ids
P3 [replay-only still reads the key] ticketgate/llm.py: KILLED
     failed: tests/test_answering.py::test_replay_only_replays_recorded_call_and_never_sends_or_reads_the_key

after restore: PASS  [165 passed in 31.17s]
killed 72/72
exit 0
end 2026-12-12T16:52:28Z
```
