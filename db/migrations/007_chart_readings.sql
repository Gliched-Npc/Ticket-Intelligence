-- 007: chart readings (Task 5d, D4), append-only.
--
-- A chart reading is a NEW record derived from one chart chunk: a vision
-- model's reading of that chart's image crop, made by one recorded LLM call.
-- It never changes the chunk, the build or its seal; it is stored here, next
-- to them, and always marked "chart reading, approximate, model-read".
--
-- Same freeze handling as 005/006: the event-trigger freeze is switched off
-- for this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

CREATE TABLE tg.chart_readings (
    reading_id        uuid PRIMARY KEY,
    ticket_id         uuid NOT NULL REFERENCES tg.tickets,
    build_id          uuid NOT NULL,
    source_chunk_id   uuid NOT NULL,
    call_id           uuid NOT NULL REFERENCES tg.llm_calls,
    created_by        text NOT NULL CHECK (length(created_by) > 0),
    created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    image_sha256      text NOT NULL CHECK (image_sha256 ~ '^[0-9a-f]{64}$'),
    label             text NOT NULL CHECK (label = 'chart reading, approximate, model-read'),
    text              text NOT NULL CHECK (length(text) > 0),
    text_sha256       text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    reading           jsonb NOT NULL
);
CREATE INDEX chart_readings_source ON tg.chart_readings (ticket_id, build_id, source_chunk_id, created_at);

CREATE TRIGGER chart_readings_append_only BEFORE UPDATE OR DELETE ON tg.chart_readings
    FOR EACH ROW EXECUTE FUNCTION tg.forbid_change();
CREATE TRIGGER chart_readings_no_truncate BEFORE TRUNCATE ON tg.chart_readings
    FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change();

-- A reading must come from a chart chunk of a sealed build of this ticket,
-- made by a successful call recorded for this ticket.
CREATE FUNCTION tg.chart_reading_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    IF tg.ticket_lane(NEW.ticket_id) IS DISTINCT FROM 'GREEN' THEN
        RAISE EXCEPTION 'chart reading for a ticket that is not released' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tg.chunks c WHERE c.chunk_id = NEW.source_chunk_id
                     AND c.build_id = NEW.build_id AND c.ticket_id = NEW.ticket_id AND c.kind = 'chart') THEN
        RAISE EXCEPTION 'source is not a chart chunk of this ticket and build' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tg.build_seals s WHERE s.build_id = NEW.build_id) THEN
        RAISE EXCEPTION 'build is not sealed' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tg.llm_calls l WHERE l.call_id = NEW.call_id AND l.ticket_id = NEW.ticket_id
                     AND l.outcome IN ('ok', 'replayed') AND l.purpose = 'chart_read') THEN
        RAISE EXCEPTION 'no successful chart_read call % for this ticket', NEW.call_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER chart_readings_guard BEFORE INSERT ON tg.chart_readings
    FOR EACH ROW EXECUTE FUNCTION tg.chart_reading_guard();

-- Readings of a build (access-checked), newest per source chunk first.
CREATE FUNCTION tg.read_chart_readings(p_user text, p_ticket uuid, p_build uuid)
RETURNS TABLE (reading_id uuid, build_id uuid, source_chunk_id uuid, call_id uuid, created_at timestamptz,
               image_sha256 text, label text, text text, text_sha256 text, reading jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT r.reading_id, r.build_id, r.source_chunk_id, r.call_id, r.created_at,
                        r.image_sha256, r.label, r.text, r.text_sha256, r.reading
                   FROM tg.chart_readings r
                  WHERE r.ticket_id = p_ticket AND r.build_id = p_build
                  ORDER BY r.source_chunk_id, r.created_at DESC, r.reading_id;
END
$$;

-- Chart-reading calls actually sent for a ticket: a count only, for the cap.
CREATE FUNCTION tg.chart_calls_sent(p_user text, p_ticket uuid) RETURNS integer
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN (SELECT count(*)::integer FROM tg.llm_calls
             WHERE ticket_id = p_ticket AND purpose = 'chart_read' AND sent);
END
$$;

RESET ROLE;

ALTER TABLE tg.chart_readings ENABLE ALWAYS TRIGGER chart_readings_append_only;
ALTER TABLE tg.chart_readings ENABLE ALWAYS TRIGGER chart_readings_no_truncate;
ALTER TABLE tg.chart_readings ENABLE ALWAYS TRIGGER chart_readings_guard;

REVOKE ALL ON tg.chart_readings FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION tg.chart_reading_guard(), tg.read_chart_readings(text, uuid, uuid),
    tg.chart_calls_sent(text, uuid) FROM PUBLIC;
GRANT INSERT ON tg.chart_readings TO tg_app;
GRANT EXECUTE ON FUNCTION tg.read_chart_readings(text, uuid, uuid), tg.chart_calls_sent(text, uuid)
    TO tg_app, tg_worker;
