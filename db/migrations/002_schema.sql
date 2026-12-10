-- Schema for tickets, messages, MIME parts, scan receipts, PDF screens and
-- append-only lane decisions. Everything is owned by tg_owner.

CREATE SCHEMA tg AUTHORIZATION tg_owner;
SET ROLE tg_owner;

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

CREATE TABLE tg.tickets (
    ticket_id      uuid PRIMARY KEY,
    created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    submitted_by   text NOT NULL CHECK (length(submitted_by) > 0),
    email_sha256   text NOT NULL CHECK (email_sha256 ~ '^[0-9a-f]{64}$'),
    email_size     bigint NOT NULL CHECK (email_size >= 0)
);

-- The original bytes, untouched. The hash is checked by the database.
CREATE TABLE tg.raw_emails (
    ticket_id  uuid PRIMARY KEY REFERENCES tg.tickets,
    sha256     text NOT NULL,
    bytes      bytea NOT NULL,
    CHECK (encode(sha256(bytes), 'hex') = sha256)
);

CREATE TABLE tg.ticket_access (
    ticket_id   uuid NOT NULL REFERENCES tg.tickets,
    user_id     text NOT NULL CHECK (length(user_id) > 0),
    can_review  boolean NOT NULL DEFAULT false,
    granted_by  text NOT NULL,
    granted_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (ticket_id, user_id)
);

CREATE TABLE tg.messages (
    ticket_id          uuid NOT NULL REFERENCES tg.tickets,
    message_ref        uuid NOT NULL,
    parent_message_ref uuid,
    via_part_id        uuid,            -- message/rfc822 part holding it
    quoted_in_part_id  uuid,            -- text part quoting it
    source             text NOT NULL CHECK (source IN ('mime', 'quoted_text')),
    thread_position    integer NOT NULL CHECK (thread_position >= 0),  -- document order
    depth              integer NOT NULL CHECK (depth >= 0),
    header_message_id  text,            -- raw header values, exactly as written
    header_from        text,
    header_date        text,
    header_subject     text,
    header_to          text,
    from_decoded       text,
    subject_decoded    text,
    PRIMARY KEY (ticket_id, message_ref),
    UNIQUE (ticket_id, thread_position),
    CHECK (source = 'mime' OR quoted_in_part_id IS NOT NULL),
    CHECK (parent_message_ref IS NOT NULL OR thread_position = 0)
);

-- One row per MIME part (leaf or container).
CREATE TABLE tg.attachments (
    ticket_id          uuid NOT NULL REFERENCES tg.tickets,
    part_id            uuid NOT NULL,
    parent_part_id     uuid,
    message_ref        uuid NOT NULL,
    position           integer NOT NULL CHECK (position >= 0),
    part_path          text NOT NULL CHECK (part_path ~ '^0(\.[0-9]+)*$'),
    kind               text NOT NULL CHECK (kind IN ('leaf', 'container')),
    role               text NOT NULL CHECK (role IN ('body', 'attachment', 'inline', 'container')),
    declared_type      text NOT NULL,
    disposition        text,
    filename           text,
    charset            text,
    transfer_encoding  text,
    size               bigint CHECK (size >= 0),
    sha256             text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    detected_type      text,
    detected_family    text,
    supported          boolean,
    flags              text[] NOT NULL DEFAULT '{}',
    duplicate_of       uuid,
    defects            text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (ticket_id, part_id),
    UNIQUE (ticket_id, part_path),
    CHECK ((kind = 'leaf') = (sha256 IS NOT NULL)),
    CHECK ((kind = 'leaf') = (size IS NOT NULL)),
    CHECK ((kind = 'leaf') = (detected_type IS NOT NULL)),
    CHECK (duplicate_of IS NULL OR kind = 'leaf'),
    CHECK (parent_part_id IS NOT NULL OR part_path = '0')
);

ALTER TABLE tg.messages
    ADD FOREIGN KEY (ticket_id, parent_message_ref) REFERENCES tg.messages DEFERRABLE INITIALLY DEFERRED,
    ADD FOREIGN KEY (ticket_id, via_part_id) REFERENCES tg.attachments DEFERRABLE INITIALLY DEFERRED,
    ADD FOREIGN KEY (ticket_id, quoted_in_part_id) REFERENCES tg.attachments DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE tg.attachments
    ADD FOREIGN KEY (ticket_id, message_ref) REFERENCES tg.messages DEFERRABLE INITIALLY DEFERRED,
    ADD FOREIGN KEY (ticket_id, parent_part_id) REFERENCES tg.attachments DEFERRABLE INITIALLY DEFERRED,
    ADD FOREIGN KEY (ticket_id, duplicate_of) REFERENCES tg.attachments DEFERRABLE INITIALLY DEFERRED;

-- Attachment names listed by a quoted message that has no bytes in the file.
CREATE TABLE tg.attachment_mentions (
    ticket_id           uuid NOT NULL,
    mention_id          uuid NOT NULL,
    message_ref         uuid NOT NULL,
    mentioned_name      text NOT NULL,
    status              text NOT NULL CHECK (status IN ('not_present')),
    same_name_part_ids  uuid[] NOT NULL DEFAULT '{}',   -- candidates only, not linked
    PRIMARY KEY (ticket_id, mention_id),
    FOREIGN KEY (ticket_id, message_ref) REFERENCES tg.messages DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE tg.scan_sessions (
    ticket_id               uuid NOT NULL REFERENCES tg.tickets,
    session_id              uuid NOT NULL,
    started_at              timestamptz NOT NULL,
    trusted                 boolean NOT NULL,
    problems                text[] NOT NULL DEFAULT '{}',
    clamd_host              text NOT NULL,
    clamd_port              integer NOT NULL,
    deadline_seconds        numeric NOT NULL CHECK (deadline_seconds > 0 AND deadline_seconds <= 1800),
    scanner                 jsonb,
    loaded_settings         jsonb,
    loaded_settings_sha256  text,
    clamd_image             jsonb,
    canary                  jsonb,
    git_commit              text,
    PRIMARY KEY (ticket_id, session_id),
    CHECK (NOT trusted OR (loaded_settings IS NOT NULL AND clamd_image IS NOT NULL
                           AND canary IS NOT NULL AND cardinality(problems) = 0))
);

CREATE TABLE tg.scan_receipts (
    receipt_id               uuid PRIMARY KEY,
    ticket_id                uuid NOT NULL REFERENCES tg.tickets,
    session_id               uuid NOT NULL,
    target_kind              text NOT NULL CHECK (target_kind IN ('email', 'part')),
    message_ref              uuid,
    part_id                  uuid,
    sha256                   text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size                     bigint NOT NULL CHECK (size >= 0),
    git_commit               text,
    clamd_image              jsonb,
    loaded_settings          jsonb,
    loaded_settings_sha256   text,
    scanner_version          text,
    signature_db_version     text,
    signature_date           text,
    started_at               timestamptz NOT NULL,
    finished_at              timestamptz NOT NULL,
    duration_ms              integer NOT NULL CHECK (duration_ms >= 0),
    bytes_sent               bigint NOT NULL CHECK (bytes_sent >= 0),
    clamd_reply              text,
    signature                text,
    verdict                  text NOT NULL CHECK (verdict IN ('CLEAN', 'INFECTED', 'NOT_ADMITTED')),
    transient                boolean NOT NULL,
    reason_codes             text[] NOT NULL,
    reason_count             integer NOT NULL,
    reason_detail            jsonb NOT NULL DEFAULT '{}',
    reason_detail_truncated  boolean NOT NULL,
    duplicate_of_receipt_id  uuid REFERENCES tg.scan_receipts,
    FOREIGN KEY (ticket_id, session_id) REFERENCES tg.scan_sessions,
    FOREIGN KEY (ticket_id, part_id) REFERENCES tg.attachments DEFERRABLE INITIALLY DEFERRED,
    CHECK ((target_kind = 'email') = (part_id IS NULL)),
    CHECK (reason_count = cardinality(reason_codes)),
    CHECK (verdict <> 'CLEAN' OR reason_codes <@ ARRAY['DUPLICATE_OF_SCANNED_PART']),
    CHECK (NOT transient OR verdict = 'NOT_ADMITTED'),
    CHECK ((duplicate_of_receipt_id IS NULL) = NOT ('DUPLICATE_OF_SCANNED_PART' = ANY (reason_codes)))
);

CREATE TABLE tg.pdf_screens (
    screen_id                   uuid PRIMARY KEY,
    ticket_id                   uuid NOT NULL REFERENCES tg.tickets,
    part_id                     uuid NOT NULL,
    receipt_id                  uuid NOT NULL REFERENCES tg.scan_receipts,
    lane                        text NOT NULL CHECK (lane IN ('GREEN', 'AMBER')),
    reason_codes                text[] NOT NULL,
    reasons                     text[] NOT NULL,
    pdfid_version               text,
    pypdf_version               text,
    hit_count                   integer NOT NULL,
    token_count_total           integer NOT NULL,
    tokens_stored               integer NOT NULL,
    tokens_truncated            boolean NOT NULL,
    parser_message_count        integer NOT NULL,
    parser_messages_stored      integer NOT NULL,
    parser_messages_truncated   boolean NOT NULL,
    result                      jsonb NOT NULL,
    created_at                  timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (ticket_id, part_id) REFERENCES tg.attachments,
    CHECK ((lane = 'GREEN') = (cardinality(reason_codes) = 0)),
    CHECK (tokens_truncated = (tokens_stored < token_count_total)),
    CHECK (parser_messages_truncated = (parser_messages_stored < parser_message_count))
);

-- Append-only. The current lane of a target is its latest row.
CREATE TABLE tg.lane_decisions (
    decision_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id        uuid NOT NULL REFERENCES tg.tickets,
    target_kind      text NOT NULL CHECK (target_kind IN ('ticket', 'part')),
    part_id          uuid,
    decision         text NOT NULL CHECK (decision IN ('GREEN', 'AMBER', 'RED', 'APPROVED', 'REJECTED')),
    actor_kind       text NOT NULL CHECK (actor_kind IN ('system', 'human')),
    decided_by       text NOT NULL CHECK (length(decided_by) > 0),
    reason_codes     text[] NOT NULL DEFAULT '{}',
    note             text,
    basis_receipt_id uuid REFERENCES tg.scan_receipts,
    basis_screen_id  uuid REFERENCES tg.pdf_screens,
    decided_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (ticket_id, part_id) REFERENCES tg.attachments,
    CHECK ((target_kind = 'ticket') = (part_id IS NULL)),
    CHECK ((decision IN ('APPROVED', 'REJECTED')) = (actor_kind = 'human'))
);
CREATE INDEX lane_decisions_target ON tg.lane_decisions (ticket_id, part_id, decision_id DESC);

-- Hardware and software the ticket was processed with.
CREATE TABLE tg.run_records (
    run_id      uuid PRIMARY KEY,
    ticket_id   uuid NOT NULL REFERENCES tg.tickets,
    created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    record      jsonb NOT NULL
);

-- ---------------------------------------------------------------------------
-- Immutability: no UPDATE, DELETE or TRUNCATE on records of what happened.
-- ---------------------------------------------------------------------------

CREATE FUNCTION tg.forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tg.%: rows are append-only (% refused)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END
$$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['tickets', 'raw_emails', 'messages', 'attachments',
                             'attachment_mentions', 'scan_sessions', 'scan_receipts',
                             'pdf_screens', 'lane_decisions', 'run_records']
    LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON tg.%I
                        FOR EACH ROW EXECUTE FUNCTION tg.forbid_change()', t || '_append_only', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON tg.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change()', t || '_no_truncate', t);
    END LOOP;
END
$$;

-- ---------------------------------------------------------------------------
-- Current lanes
-- ---------------------------------------------------------------------------

CREATE FUNCTION tg.part_lane(p_ticket uuid, p_part uuid) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT decision FROM tg.lane_decisions
    WHERE ticket_id = p_ticket AND part_id = p_part
    ORDER BY decision_id DESC LIMIT 1
$$;

CREATE FUNCTION tg.ticket_lane(p_ticket uuid) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT decision FROM tg.lane_decisions
    WHERE ticket_id = p_ticket AND part_id IS NULL
    ORDER BY decision_id DESC LIMIT 1
$$;

CREATE VIEW tg.part_state AS
SELECT DISTINCT ON (ticket_id, part_id)
       ticket_id, part_id, decision AS lane, actor_kind, decided_by, decided_at, reason_codes
FROM tg.lane_decisions
WHERE part_id IS NOT NULL
ORDER BY ticket_id, part_id, decision_id DESC;

-- ---------------------------------------------------------------------------
-- Guards
-- ---------------------------------------------------------------------------

-- A receipt must describe the exact bytes it claims to cover.
CREATE FUNCTION tg.scan_receipt_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE want text;
BEGIN
    IF NEW.target_kind = 'email' THEN
        SELECT email_sha256 INTO want FROM tg.tickets WHERE ticket_id = NEW.ticket_id;
    ELSE
        SELECT sha256 INTO want FROM tg.attachments
        WHERE ticket_id = NEW.ticket_id AND part_id = NEW.part_id;
    END IF;
    IF want IS DISTINCT FROM NEW.sha256 THEN
        RAISE EXCEPTION 'receipt % covers sha256 %, target has %', NEW.receipt_id, NEW.sha256, want;
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER scan_receipt_guard BEFORE INSERT ON tg.scan_receipts
    FOR EACH ROW EXECUTE FUNCTION tg.scan_receipt_guard();

-- A PDF screen may only exist for a part whose scan was CLEAN.
CREATE FUNCTION tg.pdf_screen_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM tg.scan_receipts r
                   WHERE r.receipt_id = NEW.receipt_id AND r.ticket_id = NEW.ticket_id
                     AND r.part_id = NEW.part_id AND r.verdict = 'CLEAN') THEN
        RAISE EXCEPTION 'pdf screen for part % needs a CLEAN scan receipt for that part', NEW.part_id;
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER pdf_screen_guard BEFORE INSERT ON tg.pdf_screens
    FOR EACH ROW EXECUTE FUNCTION tg.pdf_screen_guard();

-- Lane transitions. RED and REJECTED are final. Humans can only answer AMBER.
-- The system can set a first lane, or tighten to RED; it can never relax.
CREATE FUNCTION tg.lane_decision_guard() RETURNS trigger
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

    IF NEW.actor_kind = 'human' THEN
        IF cur IS DISTINCT FROM 'AMBER' THEN
            RAISE EXCEPTION 'only an AMBER lane can be approved or rejected (current: %)', cur
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM tg.ticket_access
                       WHERE ticket_id = NEW.ticket_id AND user_id = NEW.decided_by AND can_review) THEN
            RAISE EXCEPTION 'user % may not review ticket %', NEW.decided_by, NEW.ticket_id
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSE
        IF NEW.decision IN ('GREEN', 'AMBER') AND cur IS NOT NULL THEN
            RAISE EXCEPTION 'system may not change lane % to %; lanes only tighten', cur, NEW.decision
                USING ERRCODE = 'insufficient_privilege';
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
    END IF;

    NEW.decided_at := clock_timestamp();   -- server time, not the client's
    RETURN NEW;
END
$$;
CREATE TRIGGER lane_decision_guard BEFORE INSERT ON tg.lane_decisions
    FOR EACH ROW EXECUTE FUNCTION tg.lane_decision_guard();

-- ---------------------------------------------------------------------------
-- The release gate for later stages
-- ---------------------------------------------------------------------------
-- Returns the stored email bytes and the part's path and hash, only if:
--   * p_user has access to the ticket,
--   * the ticket lane is GREEN,
--   * the part lane is GREEN or APPROVED.
-- The caller extracts the part and must check the hash (ticketgate.store).
CREATE FUNCTION tg.fetch_released_source(p_user text, p_ticket uuid, p_part uuid)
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
    IF plane IS NULL OR plane NOT IN ('GREEN', 'APPROVED') THEN
        RAISE EXCEPTION 'not released: part lane is %', coalesce(plane, 'undecided')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY SELECT r.bytes, a.part_path, a.sha256 FROM tg.raw_emails r WHERE r.ticket_id = p_ticket;
END
$$;

RESET ROLE;
