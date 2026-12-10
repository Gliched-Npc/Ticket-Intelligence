-- Least privilege. No role but the owner can UPDATE, DELETE, TRUNCATE or
-- change the schema; the append-only triggers apply to everyone else too.

REVOKE ALL ON SCHEMA tg FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA tg FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA tg FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA tg FROM PUBLIC;

GRANT USAGE ON SCHEMA tg TO tg_app, tg_worker;

-- Intake / scan / review service.
GRANT SELECT, INSERT ON
    tg.tickets, tg.raw_emails, tg.ticket_access, tg.messages, tg.attachments,
    tg.attachment_mentions, tg.scan_sessions, tg.scan_receipts, tg.pdf_screens,
    tg.lane_decisions, tg.run_records
TO tg_app;
GRANT SELECT ON tg.part_state TO tg_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA tg TO tg_app;
GRANT EXECUTE ON FUNCTION tg.part_lane(uuid, uuid), tg.ticket_lane(uuid),
                          tg.fetch_released_source(text, uuid, uuid) TO tg_app;

-- Later stages: metadata and lanes, never tg.raw_emails directly.
GRANT SELECT ON
    tg.tickets, tg.ticket_access, tg.messages, tg.attachments, tg.attachment_mentions,
    tg.scan_receipts, tg.pdf_screens, tg.lane_decisions, tg.part_state
TO tg_worker;
GRANT EXECUTE ON FUNCTION tg.part_lane(uuid, uuid), tg.ticket_lane(uuid),
                          tg.fetch_released_source(text, uuid, uuid) TO tg_worker;
