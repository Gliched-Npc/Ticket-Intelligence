-- 006: record of every LLM call (Task 5c), append-only.
--
-- One row per attempt: sent to a provider (success or error), refused before
-- sending (daily cap, prompt too long), or replayed from an earlier row
-- (sent = false, replay_of set). The full prompt and response are kept so a
-- run can be audited and replayed. No API key is ever stored: the client
-- scrubs it from every string before insert, and a CHECK refuses rows that
-- carry the marker of an unscrubbed key header.
--
-- Same freeze handling as 005: the event-trigger freeze is switched off for
-- this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

CREATE TABLE tg.llm_calls (
    call_id           uuid PRIMARY KEY,
    ticket_id         uuid NOT NULL REFERENCES tg.tickets,
    created_by        text NOT NULL CHECK (length(created_by) > 0),
    created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    purpose           text NOT NULL CHECK (length(purpose) > 0),
    provider          text NOT NULL CHECK (provider IN ('gemini', 'ollama', 'fake')),
    model             text NOT NULL CHECK (length(model) > 0),
    params            jsonb NOT NULL,
    request_sha256    text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    prompt_sha256     text NOT NULL CHECK (prompt_sha256 ~ '^[0-9a-f]{64}$'),
    system_prompt     text NOT NULL,
    prompt            text NOT NULL,
    response_schema   jsonb,
    response          text,
    response_sha256   text CHECK (response_sha256 IS NULL OR response_sha256 ~ '^[0-9a-f]{64}$'),
    tokens_counted    integer,
    tokens_in         integer,
    tokens_out        integer,
    tokens_thinking   integer,
    latency_ms        integer,
    attempt           integer NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    sent              boolean NOT NULL,
    outcome           text NOT NULL CHECK (outcome IN ('ok', 'error', 'rate_limited', 'refused_cap',
                                                       'refused_too_long', 'replayed')),
    fallback          boolean NOT NULL DEFAULT false,
    fallback_reason   text,
    replay_of         uuid REFERENCES tg.llm_calls,
    error             text,
    CHECK (outcome <> 'replayed' OR (replay_of IS NOT NULL AND NOT sent)),
    CHECK (outcome <> 'ok' OR (response IS NOT NULL AND sent)),
    CHECK (position('x-goog-api-key' IN lower(coalesce(error, '') || coalesce(response, ''))) = 0)
);
CREATE INDEX llm_calls_request ON tg.llm_calls (request_sha256, created_at);
CREATE INDEX llm_calls_model_day ON tg.llm_calls (model, created_at) WHERE sent;

CREATE TRIGGER llm_calls_append_only BEFORE UPDATE OR DELETE ON tg.llm_calls
    FOR EACH ROW EXECUTE FUNCTION tg.forbid_change();
CREATE TRIGGER llm_calls_no_truncate BEFORE TRUNCATE ON tg.llm_calls
    FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change();

-- A call can only be recorded for a ticket whose lane is GREEN (nothing from
-- a ticket that is not released ever goes to a model).
CREATE FUNCTION tg.llm_call_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    IF tg.ticket_lane(NEW.ticket_id) IS DISTINCT FROM 'GREEN' THEN
        RAISE EXCEPTION 'LLM call for a ticket that is not released (lane %)',
            coalesce(tg.ticket_lane(NEW.ticket_id), 'undecided') USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER llm_calls_guard BEFORE INSERT ON tg.llm_calls
    FOR EACH ROW EXECUTE FUNCTION tg.llm_call_guard();

-- The earliest successful row for a request hash, for replay (access-checked).
CREATE FUNCTION tg.find_llm_replay(p_user text, p_ticket uuid, p_request text)
RETURNS TABLE (call_id uuid, provider text, model text, response text, response_sha256 text,
               tokens_in integer, tokens_out integer, tokens_thinking integer, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT l.call_id, l.provider, l.model, l.response, l.response_sha256, l.tokens_in,
                        l.tokens_out, l.tokens_thinking, l.created_at
                   FROM tg.llm_calls l
                  WHERE l.request_sha256 = p_request AND l.outcome = 'ok'
                  ORDER BY l.created_at, l.call_id LIMIT 1;
END
$$;

-- All rows of a ticket (access-checked), for the submission pack.
CREATE FUNCTION tg.read_llm_calls(p_user text, p_ticket uuid)
RETURNS TABLE (call_id uuid, created_at timestamptz, purpose text, provider text, model text,
               params jsonb, request_sha256 text, prompt_sha256 text, response_sha256 text,
               tokens_counted integer, tokens_in integer, tokens_out integer, tokens_thinking integer,
               latency_ms integer, attempt integer, sent boolean, outcome text, fallback boolean,
               fallback_reason text, replay_of uuid, error text, prompt_bytes integer)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT l.call_id, l.created_at, l.purpose, l.provider, l.model, l.params,
                        l.request_sha256, l.prompt_sha256, l.response_sha256, l.tokens_counted,
                        l.tokens_in, l.tokens_out, l.tokens_thinking, l.latency_ms, l.attempt, l.sent,
                        l.outcome, l.fallback, l.fallback_reason, l.replay_of, l.error,
                        octet_length(l.system_prompt || l.prompt)
                   FROM tg.llm_calls l WHERE l.ticket_id = p_ticket
                  ORDER BY l.created_at, l.call_id;
END
$$;

-- Calls actually sent to a model since a time, across all tickets: a count
-- only (no content), for the daily cap.
CREATE FUNCTION tg.llm_calls_sent_since(p_model text, p_since timestamptz) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
    SELECT count(*)::integer FROM tg.llm_calls WHERE model = p_model AND sent AND created_at >= p_since
$$;

RESET ROLE;

ALTER TABLE tg.llm_calls ENABLE ALWAYS TRIGGER llm_calls_append_only;
ALTER TABLE tg.llm_calls ENABLE ALWAYS TRIGGER llm_calls_no_truncate;
ALTER TABLE tg.llm_calls ENABLE ALWAYS TRIGGER llm_calls_guard;

REVOKE ALL ON tg.llm_calls FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION tg.llm_call_guard(), tg.find_llm_replay(text, uuid, text),
    tg.read_llm_calls(text, uuid), tg.llm_calls_sent_since(text, timestamptz) FROM PUBLIC;
GRANT INSERT ON tg.llm_calls TO tg_app;
GRANT EXECUTE ON FUNCTION tg.find_llm_replay(text, uuid, text), tg.read_llm_calls(text, uuid),
    tg.llm_calls_sent_since(text, timestamptz) TO tg_app, tg_worker;
