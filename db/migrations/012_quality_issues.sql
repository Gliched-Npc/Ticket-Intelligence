-- 012: document data-quality issues (Task 8, docs/8_data_quality_plan.md), append-only.
--
-- One row per validation run of a ticket's sealed build (tg.quality_runs) and
-- one row per issue it found (tg.quality_issues). An issue only points at
-- stored chunks (chunk_ids of that build); no stored value is changed. A
-- later re-check adds a new run with its own issues and never edits an old
-- row. Readers take the latest run.
--
-- Same freeze handling as 005-011: the event-trigger freeze is switched off
-- for this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

CREATE TABLE tg.quality_runs (
    validation_id   uuid PRIMARY KEY,
    ticket_id       uuid NOT NULL REFERENCES tg.tickets,
    build_id        uuid NOT NULL,
    created_by      text NOT NULL CHECK (length(created_by) > 0),
    created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    checks_version  text NOT NULL CHECK (length(checks_version) > 0),
    n_facts         integer NOT NULL CHECK (n_facts >= 0),
    n_issues        integer NOT NULL CHECK (n_issues >= 0),
    record          jsonb NOT NULL CHECK (jsonb_typeof(record) = 'object' AND record ? 'counts')
);
CREATE INDEX quality_runs_ticket ON tg.quality_runs (ticket_id, created_at);

CREATE TABLE tg.quality_issues (
    issue_id        uuid PRIMARY KEY,
    validation_id   uuid NOT NULL REFERENCES tg.quality_runs,
    ticket_id       uuid NOT NULL REFERENCES tg.tickets,
    build_id        uuid NOT NULL,
    issue_type      text NOT NULL CHECK (issue_type IN ('conflict', 'arithmetic', 'calculation', 'unit', 'date',
                                                        'broken_reference', 'missing', 'ambiguous')),
    issue_class     text NOT NULL CHECK (issue_class IN ('unchecked', 'source_inconsistency',
                                                         'extraction_error', 'uncertain')),
    issue_key       text NOT NULL CHECK (issue_key ~ '^[0-9a-f]{16}$'),
    chunk_ids       uuid[] NOT NULL CHECK (cardinality(chunk_ids) >= 1),
    pages           integer[] NOT NULL,
    summary         text NOT NULL CHECK (length(summary) BETWEEN 1 AND 2000),
    issue           jsonb NOT NULL CHECK (jsonb_typeof(issue) = 'object' AND issue ? 'evidence'),
    created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (validation_id, issue_key)
);
CREATE INDEX quality_issues_run ON tg.quality_issues (validation_id);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['quality_runs', 'quality_issues']
    LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON tg.%I
                        FOR EACH ROW EXECUTE FUNCTION tg.forbid_change()', t || '_append_only', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON tg.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change()', t || '_no_truncate', t);
    END LOOP;
END
$$;

-- A run is for a released ticket the writer can read, and a sealed build of it.
CREATE FUNCTION tg.quality_run_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(NEW.created_by, NEW.ticket_id);
    IF NOT EXISTS (SELECT 1 FROM tg.build_seals s WHERE s.build_id = NEW.build_id AND s.ticket_id = NEW.ticket_id) THEN
        RAISE EXCEPTION 'build is not a sealed build of this ticket' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER quality_runs_guard BEFORE INSERT ON tg.quality_runs
    FOR EACH ROW EXECUTE FUNCTION tg.quality_run_guard();

-- An issue belongs to its run's ticket and build, and points only at chunks of that build.
CREATE FUNCTION tg.quality_issue_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE r record;
BEGIN
    SELECT * INTO r FROM tg.quality_runs WHERE validation_id = NEW.validation_id;
    IF r.ticket_id <> NEW.ticket_id OR r.build_id <> NEW.build_id THEN
        RAISE EXCEPTION 'issue ticket or build differs from its run' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(NEW.chunk_ids) AS c(id)
                WHERE NOT EXISTS (SELECT 1 FROM tg.chunks k WHERE k.build_id = NEW.build_id AND k.chunk_id = c.id)) THEN
        RAISE EXCEPTION 'issue points at a chunk outside its build' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER quality_issues_guard BEFORE INSERT ON tg.quality_issues
    FOR EACH ROW EXECUTE FUNCTION tg.quality_issue_guard();

-- Runs of a ticket (access-checked), oldest first.
CREATE FUNCTION tg.read_quality_runs(p_user text, p_ticket uuid)
RETURNS TABLE (validation_id uuid, build_id uuid, created_by text, created_at timestamptz, checks_version text,
               n_facts integer, n_issues integer, record jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT q.validation_id, q.build_id, q.created_by, q.created_at, q.checks_version,
                        q.n_facts, q.n_issues, q.record
                   FROM tg.quality_runs q
                  WHERE q.ticket_id = p_ticket
                  ORDER BY q.created_at, q.validation_id;
END
$$;

-- Issues of one run (NULL: the latest run of the ticket), access-checked.
CREATE FUNCTION tg.read_quality_issues(p_user text, p_ticket uuid, p_validation uuid DEFAULT NULL)
RETURNS TABLE (issue_id uuid, validation_id uuid, build_id uuid, issue_type text, issue_class text,
               issue_key text, chunk_ids uuid[], pages integer[], summary text, issue jsonb, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE v uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    IF p_validation IS NULL THEN
        SELECT q.validation_id INTO v FROM tg.quality_runs q WHERE q.ticket_id = p_ticket
         ORDER BY q.created_at DESC, q.validation_id DESC LIMIT 1;
    ELSE
        v := p_validation;
    END IF;
    RETURN QUERY SELECT i.issue_id, i.validation_id, i.build_id, i.issue_type, i.issue_class, i.issue_key,
                        i.chunk_ids, i.pages, i.summary, i.issue, i.created_at
                   FROM tg.quality_issues i
                  WHERE i.ticket_id = p_ticket AND i.validation_id = v
                  ORDER BY i.issue_type, i.pages, i.issue_key;
END
$$;

RESET ROLE;

ALTER TABLE tg.quality_runs ENABLE ALWAYS TRIGGER quality_runs_append_only;
ALTER TABLE tg.quality_runs ENABLE ALWAYS TRIGGER quality_runs_no_truncate;
ALTER TABLE tg.quality_runs ENABLE ALWAYS TRIGGER quality_runs_guard;
ALTER TABLE tg.quality_issues ENABLE ALWAYS TRIGGER quality_issues_append_only;
ALTER TABLE tg.quality_issues ENABLE ALWAYS TRIGGER quality_issues_no_truncate;
ALTER TABLE tg.quality_issues ENABLE ALWAYS TRIGGER quality_issues_guard;

REVOKE ALL ON tg.quality_runs, tg.quality_issues FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION tg.quality_run_guard(), tg.quality_issue_guard(), tg.read_quality_runs(text, uuid),
    tg.read_quality_issues(text, uuid, uuid) FROM PUBLIC;
GRANT INSERT ON tg.quality_runs, tg.quality_issues TO tg_app;
GRANT EXECUTE ON FUNCTION tg.read_quality_runs(text, uuid), tg.read_quality_issues(text, uuid, uuid)
    TO tg_app, tg_worker;
