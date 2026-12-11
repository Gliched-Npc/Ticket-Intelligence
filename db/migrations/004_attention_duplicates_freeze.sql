-- 004: NEEDS_ATTENTION lane, duplicate verdicts that expire, scan attempt
-- numbers, and protection of the append-only triggers against bypass.

SET ROLE tg_owner;

-- ---------------------------------------------------------------------------
-- Scan attempts (a retried scan keeps every attempt's receipt)
-- ---------------------------------------------------------------------------
ALTER TABLE tg.scan_receipts ADD COLUMN attempt integer CHECK (attempt IS NULL OR attempt >= 1);

-- ---------------------------------------------------------------------------
-- NEEDS_ATTENTION: a scan kept failing for a reason that might have been
-- temporary until the retry limit ran out. Never released, never answered
-- by a human; only RED may follow it.
-- ---------------------------------------------------------------------------
ALTER TABLE tg.lane_decisions DROP CONSTRAINT lane_decisions_decision_check;
ALTER TABLE tg.lane_decisions ADD CONSTRAINT lane_decisions_decision_check
    CHECK (decision IN ('GREEN', 'AMBER', 'RED', 'APPROVED', 'REJECTED', 'NEEDS_ATTENTION'));

-- ---------------------------------------------------------------------------
-- Receipts: exact bytes, and a duplicate may only inherit a verdict from a
-- scan in the same scanner session with the same signature database.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION tg.scan_receipt_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE
    want text;
    o    record;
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

    IF NEW.duplicate_of_receipt_id IS NOT NULL THEN
        SELECT * INTO o FROM tg.scan_receipts WHERE receipt_id = NEW.duplicate_of_receipt_id;
        IF NOT FOUND OR o.ticket_id <> NEW.ticket_id OR o.target_kind <> 'part'
                OR o.duplicate_of_receipt_id IS NOT NULL THEN
            RAISE EXCEPTION 'duplicate receipt % must link to a scanned part of the same ticket',
                NEW.receipt_id;
        END IF;
        IF o.sha256 <> NEW.sha256 OR o.verdict <> NEW.verdict THEN
            RAISE EXCEPTION 'duplicate receipt % must cover the same bytes and verdict as %',
                NEW.receipt_id, o.receipt_id;
        END IF;
        IF o.session_id <> NEW.session_id OR o.signature_db_version IS NULL
                OR o.signature_db_version IS DISTINCT FROM NEW.signature_db_version THEN
            RAISE EXCEPTION 'duplicate receipt % may inherit a verdict only in the same scanner '
                            'session and signature database version; rescan', NEW.receipt_id
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

-- ---------------------------------------------------------------------------
-- Lane transitions (replaces 002's version; adds NEEDS_ATTENTION)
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
        IF NEW.decision IN ('GREEN', 'AMBER', 'NEEDS_ATTENTION') AND cur IS NOT NULL THEN
            RAISE EXCEPTION 'system may not change lane % to %; lanes only tighten', cur, NEW.decision
                USING ERRCODE = 'insufficient_privilege';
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
    END IF;

    NEW.decided_at := clock_timestamp();   -- server time, not the client's
    RETURN NEW;
END
$$;

RESET ROLE;

-- ---------------------------------------------------------------------------
-- Freeze: protect the triggers themselves.
--
-- What already holds (001-003): every table and function in schema tg is
-- owned by tg_owner, a role that cannot log in and that no role is a member
-- of. tg_app and tg_worker have no UPDATE, DELETE or TRUNCATE privilege, and
-- only an owner (or a superuser) may ALTER a table, DISABLE or DROP a
-- trigger, or replace a function. Setting session_replication_role needs a
-- superuser.
--
-- What this adds against a superuser (the migration account):
--   1. ENABLE ALWAYS: the triggers fire even with
--      session_replication_role = replica, which skips ordinary triggers.
--   2. Event triggers refuse any DDL on schema tg (ALTER TABLE ... DISABLE
--      TRIGGER, DROP TRIGGER, CREATE OR REPLACE FUNCTION, DROP TABLE,
--      ALTER/DROP SCHEMA, ...), for every role including superusers.
--
-- What still works for a superuser, and cannot be stopped inside Postgres:
-- SET event_triggers = off, ALTER/DROP EVENT TRIGGER, editing pg_trigger
-- directly, or writing the data files. The real control is that the
-- application never uses the superuser: it connects as tg_app.
-- A later migration that must change schema tg has to switch the freeze off
-- deliberately (SET event_triggers = off) as superuser.
-- ---------------------------------------------------------------------------

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT c.relname, t.tgname
             FROM pg_trigger t
             JOIN pg_class c ON c.oid = t.tgrelid
             JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'tg' AND NOT t.tgisinternal
    LOOP
        EXECUTE format('ALTER TABLE tg.%I ENABLE ALWAYS TRIGGER %I', r.relname, r.tgname);
    END LOOP;
END
$$;

CREATE SCHEMA tg_guard;
REVOKE ALL ON SCHEMA tg_guard FROM PUBLIC;

DO $do$
DECLARE
    tg_oid    oid := 'tg'::regnamespace::oid;
    guard_oid oid := 'tg_guard'::regnamespace::oid;
BEGIN
    EXECUTE format($f$
        CREATE FUNCTION tg_guard.refuse_ddl() RETURNS event_trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $b$
        DECLARE r record;
        BEGIN
            FOR r IN SELECT * FROM pg_event_trigger_ddl_commands() LOOP
                IF r.schema_name IN ('tg', 'tg_guard')
                   OR (r.classid = 'pg_namespace'::regclass AND r.objid IN (%s, %s)) THEN
                    RAISE EXCEPTION 'schema tg is frozen: %% on %% refused', r.command_tag, r.object_identity
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
            END LOOP;
        END
        $b$$f$, tg_oid, guard_oid);
    EXECUTE format($f$
        CREATE FUNCTION tg_guard.refuse_drop() RETURNS event_trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $b$
        DECLARE r record;
        BEGIN
            FOR r IN SELECT * FROM pg_event_trigger_dropped_objects() LOOP
                IF r.schema_name IN ('tg', 'tg_guard')
                   OR (r.classid = 'pg_namespace'::regclass AND r.objid IN (%s, %s)) THEN
                    RAISE EXCEPTION 'schema tg is frozen: DROP of %% %% refused', r.object_type, r.object_identity
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
            END LOOP;
        END
        $b$$f$, tg_oid, guard_oid);
END
$do$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA tg_guard FROM PUBLIC;

CREATE EVENT TRIGGER tg_freeze_ddl ON ddl_command_end EXECUTE FUNCTION tg_guard.refuse_ddl();
CREATE EVENT TRIGGER tg_freeze_drop ON sql_drop EXECUTE FUNCTION tg_guard.refuse_drop();
ALTER EVENT TRIGGER tg_freeze_ddl ENABLE ALWAYS;
ALTER EVENT TRIGGER tg_freeze_drop ENABLE ALWAYS;
