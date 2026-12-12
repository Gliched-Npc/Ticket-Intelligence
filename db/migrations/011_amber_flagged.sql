-- 011: AMBER is read with flags; RED is never read; no human lane decisions
-- (task 7, docs/7_progress.md steps 2 and 3).
--
-- Lanes after this migration:
--   GREEN  : read.
--   AMBER  : "not sure": read, and every chunk from the part must carry
--            "amber:<CODE>" in quality_flags for every code of the decision.
--            An AMBER decision needs at least one code, and every code must
--            be in tg.amber_readable_codes() (the same list as
--            ticketgate.lanes.AMBER_CODES; a test checks they are equal).
--   RED    : "don't touch": never read, final.
--   NEEDS_ATTENTION: unchanged (never read; only RED may follow).
-- Humans no longer decide lanes: every human row (APPROVED / REJECTED) is
-- refused. Rows stored before this migration stay as they are; an old
-- APPROVED part stays released, an old AMBER with a code outside the list
-- stays closed.
--
-- Replaced functions (same signatures; grants are kept by CREATE OR REPLACE):
--   tg.fetch_released_source (002), tg.released_part (005),
--   tg.chunk_guard (005), tg.lane_decision_guard (004).

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

-- ---------------------------------------------------------------------------
-- What may be read
-- ---------------------------------------------------------------------------

CREATE FUNCTION tg.amber_readable_codes() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
    SELECT ARRAY['PDF_ACTIVE_CONTENT', 'PDF_TOKENS_OUTSIDE_STREAMS', 'PDF_TOKEN_COUNT_MISMATCH',
                 'PDF_PARSER_PROBLEMS', 'PDF_UNREADABLE_OBJECTS', 'TYPE_MISMATCH',
                 'DECODE_DEFECT']::text[]
$$;

-- The latest decision of a part (the same row tg.part_lane reads).
CREATE FUNCTION tg.part_decision(p_ticket uuid, p_part uuid)
RETURNS TABLE (decision text, reason_codes text[])
LANGUAGE sql STABLE AS $$
    SELECT decision, reason_codes FROM tg.lane_decisions
    WHERE ticket_id = p_ticket AND part_id = p_part
    ORDER BY decision_id DESC LIMIT 1
$$;

-- 'full' (GREEN, or APPROVED stored before 011), 'flagged' (AMBER with
-- readable codes only) or NULL (not released).
-- The rule itself, pure: same answer as Python lanes.release_mode for any
-- (decision, codes), including pairs the lane guard never lets be stored
-- (a second line of defence that the tests can reach directly).
CREATE FUNCTION tg.release_mode(p_decision text, p_codes text[]) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = tg, pg_temp AS $$
BEGIN
    IF p_decision IN ('GREEN', 'APPROVED') THEN
        RETURN 'full';
    END IF;
    IF p_decision = 'AMBER' AND coalesce(cardinality(p_codes), 0) > 0
            AND p_codes <@ tg.amber_readable_codes() THEN
        RETURN 'flagged';
    END IF;
    RETURN NULL;
END
$$;

CREATE FUNCTION tg.part_release(p_ticket uuid, p_part uuid) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE d record;
BEGIN
    SELECT * INTO d FROM tg.part_decision(p_ticket, p_part);
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    RETURN tg.release_mode(d.decision, d.reason_codes);
END
$$;

CREATE OR REPLACE FUNCTION tg.released_part(p_ticket uuid, p_part uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
    SELECT coalesce(tg.ticket_lane(p_ticket) = 'GREEN'
                    AND tg.part_release(p_ticket, p_part) IS NOT NULL, false)
$$;

-- ---------------------------------------------------------------------------
-- The release gate for later stages (replaces 002's version)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION tg.fetch_released_source(p_user text, p_ticket uuid, p_part uuid)
RETURNS TABLE (email_bytes bytea, part_path text, sha256 text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE
    a     record;
    plane text;
    tlane text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM tg.ticket_access WHERE ticket_id = p_ticket AND user_id = p_user) THEN
        RAISE EXCEPTION 'access denied' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO a FROM tg.attachments WHERE ticket_id = p_ticket AND part_id = p_part AND kind = 'leaf';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no such leaf part' USING ERRCODE = 'no_data_found';
    END IF;
    tlane := tg.ticket_lane(p_ticket);
    plane := tg.part_lane(p_ticket, p_part);
    IF tlane IS DISTINCT FROM 'GREEN' THEN
        RAISE EXCEPTION 'not released: ticket lane is %', coalesce(tlane, 'undecided')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF tg.part_release(p_ticket, p_part) IS NULL THEN
        RAISE EXCEPTION 'not released: part lane is %', coalesce(plane, 'undecided')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY SELECT r.bytes, a.part_path, a.sha256 FROM tg.raw_emails r WHERE r.ticket_id = p_ticket;
END
$$;

-- ---------------------------------------------------------------------------
-- Chunks: a flagged part's chunks must carry its flags (replaces 005's version)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION tg.chunk_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE sha text; d record; b record; pd record; need text[];
BEGIN
    SELECT * INTO b FROM tg.chunk_builds WHERE build_id = NEW.build_id;
    IF b.ticket_id <> NEW.ticket_id THEN
        RAISE EXCEPTION 'chunk ticket differs from its build' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM tg.build_seals WHERE build_id = NEW.build_id) THEN
        RAISE EXCEPTION 'build is sealed' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT a.sha256 INTO sha FROM tg.attachments a
     WHERE a.ticket_id = NEW.ticket_id AND a.part_id = NEW.part_id AND a.kind = 'leaf';
    IF sha IS NULL OR sha <> NEW.part_sha256 THEN
        RAISE EXCEPTION 'chunk part hash does not match the part record' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT tg.released_part(NEW.ticket_id, NEW.part_id) THEN
        RAISE EXCEPTION 'chunk from a part that is not released' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF tg.part_release(NEW.ticket_id, NEW.part_id) = 'flagged' THEN
        SELECT * INTO pd FROM tg.part_decision(NEW.ticket_id, NEW.part_id);
        SELECT array_agg('amber:' || c) INTO need FROM unnest(pd.reason_codes) AS c;
        IF NOT (need <@ NEW.quality_flags) THEN
            RAISE EXCEPTION 'chunk from an AMBER part must carry its flags %', need
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.document_id IS NOT NULL THEN
        SELECT * INTO d FROM tg.documents WHERE document_id = NEW.document_id;
        IF d.ticket_id <> NEW.ticket_id OR d.part_id <> NEW.part_id OR d.part_sha256 <> NEW.part_sha256 THEN
            RAISE EXCEPTION 'chunk does not belong to its document' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.page_physical > d.n_pages THEN
            RAISE EXCEPTION 'chunk page outside its document' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

-- ---------------------------------------------------------------------------
-- Lane transitions (replaces 004's version)
--   * no human decisions at all;
--   * an AMBER part decision needs codes, all of them readable.
-- Everything else is unchanged from 004.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION tg.lane_decision_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE
    cur     text;
    fam     text;
    rc      record;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.ticket_id::text || ':' || coalesce(NEW.part_id::text, ''), 0));

    IF NEW.target_kind = 'part' THEN
        SELECT detected_family INTO fam FROM tg.attachments
        WHERE ticket_id = NEW.ticket_id AND part_id = NEW.part_id AND kind = 'leaf';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'part % is not a leaf part of ticket %', NEW.part_id, NEW.ticket_id;
        END IF;
        cur := tg.part_lane(NEW.ticket_id, NEW.part_id);
    ELSE
        cur := tg.ticket_lane(NEW.ticket_id);
    END IF;

    IF cur IN ('RED', 'REJECTED') THEN
        RAISE EXCEPTION 'lane is % and final; % refused', cur, NEW.decision
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF cur = 'NEEDS_ATTENTION' AND NEW.decision <> 'RED' THEN
        RAISE EXCEPTION 'lane is NEEDS_ATTENTION; only RED may follow (% refused)', NEW.decision
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF NEW.actor_kind = 'human' THEN
        RAISE EXCEPTION 'lanes are decided by the system only; % by % refused', NEW.decision, NEW.decided_by
            USING ERRCODE = 'insufficient_privilege';
    END IF;

    IF NEW.decision IN ('GREEN', 'AMBER', 'NEEDS_ATTENTION') AND cur IS NOT NULL THEN
        RAISE EXCEPTION 'system may not change lane % to %; lanes only tighten', cur, NEW.decision
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.decision = 'AMBER' AND NEW.target_kind = 'part' AND NOT (
            cardinality(NEW.reason_codes) > 0 AND NEW.reason_codes <@ tg.amber_readable_codes()) THEN
        RAISE EXCEPTION 'AMBER needs reason codes that are all readable (got %); use RED', NEW.reason_codes
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.decision = 'NEEDS_ATTENTION' THEN
        SELECT * INTO rc FROM tg.scan_receipts WHERE receipt_id = NEW.basis_receipt_id;
        IF NOT FOUND OR rc.ticket_id <> NEW.ticket_id
                OR rc.part_id IS DISTINCT FROM NEW.part_id
                OR rc.verdict <> 'NOT_ADMITTED' OR NOT rc.transient THEN
            RAISE EXCEPTION 'NEEDS_ATTENTION needs a transient NOT_ADMITTED receipt for that target';
        END IF;
    END IF;
    IF NEW.decision IN ('GREEN', 'AMBER') THEN
        SELECT * INTO rc FROM tg.scan_receipts WHERE receipt_id = NEW.basis_receipt_id;
        IF NOT FOUND OR rc.ticket_id <> NEW.ticket_id THEN
            RAISE EXCEPTION '% needs a basis scan receipt of this ticket', NEW.decision;
        END IF;
        IF NEW.target_kind = 'part' THEN
            IF rc.part_id IS DISTINCT FROM NEW.part_id OR rc.verdict <> 'CLEAN' THEN
                RAISE EXCEPTION '% for part % needs a CLEAN receipt for that part', NEW.decision, NEW.part_id;
            END IF;
            IF NEW.decision = 'GREEN' AND fam = 'pdf' AND NOT EXISTS (
                    SELECT 1 FROM tg.pdf_screens s
                    WHERE s.screen_id = NEW.basis_screen_id AND s.part_id = NEW.part_id
                      AND s.ticket_id = NEW.ticket_id AND s.lane = 'GREEN') THEN
                RAISE EXCEPTION 'GREEN for PDF part % needs a GREEN pdf screen', NEW.part_id;
            END IF;
        ELSE
            IF rc.target_kind <> 'email' THEN
                RAISE EXCEPTION 'ticket lane needs the email (door) receipt';
            END IF;
            IF rc.verdict = 'NOT_ADMITTED' THEN
                RAISE EXCEPTION 'ticket cannot be % on a NOT_ADMITTED door scan', NEW.decision;
            END IF;
            IF rc.verdict = 'INFECTED' AND NOT EXISTS (
                    SELECT 1 FROM tg.scan_receipts p
                    WHERE p.ticket_id = NEW.ticket_id AND p.target_kind = 'part'
                      AND p.verdict = 'INFECTED') THEN
                RAISE EXCEPTION 'door scan INFECTED and no part explains it: ticket cannot be %', NEW.decision;
            END IF;
        END IF;
    END IF;

    NEW.decided_at := clock_timestamp();   -- server time, not the client's
    RETURN NEW;
END
$$;

REVOKE EXECUTE ON FUNCTION tg.amber_readable_codes(), tg.part_decision(uuid, uuid),
                           tg.release_mode(text, text[]), tg.part_release(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tg.amber_readable_codes(), tg.release_mode(text, text[]),
                          tg.part_release(uuid, uuid)
    TO tg_app, tg_worker;

RESET ROLE;
