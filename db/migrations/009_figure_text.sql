-- 009: chunk kind figure_text (Task 5e, B1), append-only.
--
-- A new chunk kind: "figure text, geometry-grouped", the OCR lines of a
-- figure region grouped by position (ticketgate/figure_geometry.py). It is an
-- additional chunk next to the chart chunk, which is unchanged. Like the
-- other document kinds it must name its document and page.
--
-- No stored row is changed: the kind list only grows (existing rows are
-- re-checked against the wider list by ADD CONSTRAINT, which reads them).

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

ALTER TABLE tg.chunks DROP CONSTRAINT chunks_kind_check;
ALTER TABLE tg.chunks ADD CONSTRAINT chunks_kind_check
    CHECK (kind IN ('paragraph', 'heading', 'other', 'table', 'table_row', 'chart', 'email_message',
                    'attachment_record', 'figure_text'));
ALTER TABLE tg.chunks ADD CONSTRAINT chunks_figure_text_page
    CHECK (kind <> 'figure_text' OR (document_id IS NOT NULL AND page_physical IS NOT NULL));

RESET ROLE;
