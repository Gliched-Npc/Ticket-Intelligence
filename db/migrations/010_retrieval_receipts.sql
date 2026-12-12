-- 010: retrieval receipts (Task 7, R4), append-only.
--
-- One row per question per answering run: the candidate ranks and scores the
-- retriever returned, its rounds and its timings. The question text is kept
-- as a hash only; chunk text is never copied here.
--
-- Same freeze handling as 005-009: the event-trigger freeze is switched off
-- for this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

CREATE TABLE tg.retrieval_receipts (
    receipt_id     uuid PRIMARY KEY,
    ticket_id      uuid NOT NULL REFERENCES tg.tickets,
    build_id       uuid NOT NULL,
    run_id         text NOT NULL CHECK (run_id ~ '^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$'),
    qid            text NOT NULL CHECK (length(qid) BETWEEN 1 AND 40),
    created_by     text NOT NULL CHECK (length(created_by) > 0),
    created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    query_sha256   text NOT NULL CHECK (query_sha256 ~ '^[0-9a-f]{64}$'),
    receipt        jsonb NOT NULL CHECK (jsonb_typeof(receipt) = 'object' AND receipt ? 'candidates'
                                         AND receipt ? 'timings_ms')
);
CREATE INDEX retrieval_receipts_run ON tg.retrieval_receipts (ticket_id, run_id, qid);

CREATE TRIGGER retrieval_receipts_append_only BEFORE UPDATE OR DELETE ON tg.retrieval_receipts
    FOR EACH ROW EXECUTE FUNCTION tg.forbid_change();
CREATE TRIGGER retrieval_receipts_no_truncate BEFORE TRUNCATE ON tg.retrieval_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change();

-- A receipt is for a released ticket the writer can read, and a sealed build of it.
CREATE FUNCTION tg.retrieval_receipt_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(NEW.created_by, NEW.ticket_id);
    IF tg.ticket_lane(NEW.ticket_id) IS DISTINCT FROM 'GREEN' THEN
        RAISE EXCEPTION 'retrieval receipt for a ticket that is not released' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tg.build_seals s WHERE s.build_id = NEW.build_id AND s.ticket_id = NEW.ticket_id) THEN
        RAISE EXCEPTION 'build is not a sealed build of this ticket' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER retrieval_receipts_guard BEFORE INSERT ON tg.retrieval_receipts
    FOR EACH ROW EXECUTE FUNCTION tg.retrieval_receipt_guard();

-- Receipts of a ticket (access-checked), in run and question order.
CREATE FUNCTION tg.read_retrieval_receipts(p_user text, p_ticket uuid)
RETURNS TABLE (receipt_id uuid, build_id uuid, run_id text, qid text, created_at timestamptz,
               query_sha256 text, receipt jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT r.receipt_id, r.build_id, r.run_id, r.qid, r.created_at, r.query_sha256, r.receipt
                   FROM tg.retrieval_receipts r
                  WHERE r.ticket_id = p_ticket
                  ORDER BY r.created_at, r.receipt_id;
END
$$;

RESET ROLE;

ALTER TABLE tg.retrieval_receipts ENABLE ALWAYS TRIGGER retrieval_receipts_append_only;
ALTER TABLE tg.retrieval_receipts ENABLE ALWAYS TRIGGER retrieval_receipts_no_truncate;
ALTER TABLE tg.retrieval_receipts ENABLE ALWAYS TRIGGER retrieval_receipts_guard;

REVOKE ALL ON tg.retrieval_receipts FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION tg.retrieval_receipt_guard(), tg.read_retrieval_receipts(text, uuid) FROM PUBLIC;
GRANT INSERT ON tg.retrieval_receipts TO tg_app;
GRANT EXECUTE ON FUNCTION tg.read_retrieval_receipts(text, uuid) TO tg_app, tg_worker;
