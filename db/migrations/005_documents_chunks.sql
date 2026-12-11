-- 005: document models, chunks, embeddings, full-text and vector indexes.
--
-- Schema tg is frozen by event triggers (004). This migration switches the
-- freeze off on purpose, for this transaction only, as the migration
-- superuser (SET LOCAL ends with the transaction). Everything created here
-- is owned by tg_owner, append-only and ENABLE ALWAYS like the other
-- record tables.
--
-- Reading: neither tg_app nor tg_worker can SELECT these tables. They read
-- only through the SECURITY DEFINER functions below, which check
-- tg.ticket_access for the user and ticket, that the ticket lane is GREEN
-- and that each chunk's part lane is GREEN or APPROVED. tg_app may INSERT;
-- tg_worker may only call the read and search functions.

CREATE EXTENSION IF NOT EXISTS vector SCHEMA public;

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

-- One document model per released PDF part, bound to the part's bytes.
CREATE TABLE tg.documents (
    document_id      uuid PRIMARY KEY,
    ticket_id        uuid NOT NULL REFERENCES tg.tickets,
    part_id          uuid NOT NULL,
    part_sha256      text NOT NULL CHECK (part_sha256 ~ '^[0-9a-f]{64}$'),
    adapter          text NOT NULL CHECK (adapter IN ('native_text', 'frozen_run')),
    adapter_version  text NOT NULL,
    binding          jsonb NOT NULL,
    n_pages          integer NOT NULL CHECK (n_pages >= 0),
    model            jsonb NOT NULL,
    model_sha256     text NOT NULL CHECK (model_sha256 ~ '^[0-9a-f]{64}$'),
    created_by       text NOT NULL CHECK (length(created_by) > 0),
    created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (ticket_id, part_id) REFERENCES tg.attachments,
    UNIQUE (ticket_id, part_id, model_sha256),
    CHECK (adapter <> 'frozen_run' OR binding->>'pdf_sha256' = part_sha256)
);

-- One chunking + embedding run for a ticket. Readers use the latest sealed build.
CREATE TABLE tg.chunk_builds (
    build_id          uuid PRIMARY KEY,
    ticket_id         uuid NOT NULL REFERENCES tg.tickets,
    created_by        text NOT NULL CHECK (length(created_by) > 0),
    created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    embed_model       text NOT NULL,
    embed_revision    text NOT NULL,
    embed_dim         integer NOT NULL CHECK (embed_dim > 0),
    n_chunks          integer NOT NULL CHECK (n_chunks >= 0),
    chunk_set_sha256  text NOT NULL CHECK (chunk_set_sha256 ~ '^[0-9a-f]{64}$'),
    record            jsonb NOT NULL
);

CREATE TABLE tg.chunks (
    build_id       uuid NOT NULL REFERENCES tg.chunk_builds,
    chunk_id       uuid NOT NULL,
    ticket_id      uuid NOT NULL REFERENCES tg.tickets,
    document_id    uuid REFERENCES tg.documents,
    message_ref    uuid,
    part_id        uuid NOT NULL,
    part_sha256    text NOT NULL CHECK (part_sha256 ~ '^[0-9a-f]{64}$'),
    page_physical  integer CHECK (page_physical >= 1),
    page_printed   text,
    bbox           double precision[],
    kind           text NOT NULL CHECK (kind IN ('paragraph', 'heading', 'other', 'table',
                        'table_row', 'chart', 'email_message', 'attachment_record')),
    text           text NOT NULL,
    text_norm      text NOT NULL,
    text_sha256    text NOT NULL,
    token_count    integer NOT NULL CHECK (token_count >= 0),
    quality_class  text CHECK (quality_class IS NULL OR quality_class IN ('agreed', 'stage1_only',
                        'stage1_selected', 'stage2_selected', 'unresolved', 'failed')),
    quality_flags  text[] NOT NULL DEFAULT '{}',
    provenance     text NOT NULL,
    meta           jsonb NOT NULL,
    tsv            tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, text_norm)) STORED,
    PRIMARY KEY (build_id, chunk_id),
    FOREIGN KEY (ticket_id, part_id) REFERENCES tg.attachments,
    FOREIGN KEY (ticket_id, message_ref) REFERENCES tg.messages,
    CHECK (text_sha256 = encode(sha256(convert_to(text, 'UTF8')), 'hex')),
    CHECK (kind NOT IN ('paragraph', 'heading', 'table', 'table_row', 'chart')
           OR (document_id IS NOT NULL AND page_physical IS NOT NULL)),
    CHECK (kind <> 'email_message' OR message_ref IS NOT NULL)
);
CREATE INDEX chunks_ticket ON tg.chunks (ticket_id, build_id);
CREATE INDEX chunks_tsv ON tg.chunks USING gin (tsv);

CREATE TABLE tg.chunk_embeddings (
    build_id        uuid NOT NULL,
    chunk_id        uuid NOT NULL,
    ticket_id       uuid NOT NULL REFERENCES tg.tickets,
    model           text NOT NULL,
    model_revision  text NOT NULL,
    embedding       public.vector(1024) NOT NULL,
    vector_sha256   text NOT NULL CHECK (vector_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (build_id, chunk_id),
    FOREIGN KEY (build_id, chunk_id) REFERENCES tg.chunks
);
CREATE INDEX chunk_embeddings_hnsw ON tg.chunk_embeddings
    USING hnsw (embedding public.vector_cosine_ops) WITH (m = 16, ef_construction = 64);

-- A build becomes readable for normal retrieval only once sealed, after its
-- conservation checks passed.
CREATE TABLE tg.build_seals (
    build_id      uuid PRIMARY KEY REFERENCES tg.chunk_builds,
    ticket_id     uuid NOT NULL REFERENCES tg.tickets,
    sealed_by     text NOT NULL CHECK (length(sealed_by) > 0),
    sealed_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    conservation  jsonb NOT NULL
);

-- ---------------------------------------------------------------------------
-- Append-only, like the other record tables
-- ---------------------------------------------------------------------------

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['documents', 'chunk_builds', 'chunks', 'chunk_embeddings', 'build_seals']
    LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON tg.%I
                        FOR EACH ROW EXECUTE FUNCTION tg.forbid_change()', t || '_append_only', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON tg.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION tg.forbid_change()', t || '_no_truncate', t);
    END LOOP;
END
$$;

-- ---------------------------------------------------------------------------
-- Insert guards
-- ---------------------------------------------------------------------------

CREATE FUNCTION tg.released_part(p_ticket uuid, p_part uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
    SELECT tg.ticket_lane(p_ticket) = 'GREEN'
       AND coalesce(tg.part_lane(p_ticket, p_part) IN ('GREEN', 'APPROVED'), false)
$$;

CREATE FUNCTION tg.document_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE sha text;
BEGIN
    SELECT a.sha256 INTO sha FROM tg.attachments a
     WHERE a.ticket_id = NEW.ticket_id AND a.part_id = NEW.part_id AND a.kind = 'leaf';
    IF sha IS NULL OR sha <> NEW.part_sha256 THEN
        RAISE EXCEPTION 'document part hash does not match the part record' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT tg.released_part(NEW.ticket_id, NEW.part_id) THEN
        RAISE EXCEPTION 'document for a part that is not released' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER document_guard BEFORE INSERT ON tg.documents
    FOR EACH ROW EXECUTE FUNCTION tg.document_guard();

CREATE FUNCTION tg.chunk_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE sha text; d record; b record;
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
CREATE TRIGGER chunk_guard BEFORE INSERT ON tg.chunks
    FOR EACH ROW EXECUTE FUNCTION tg.chunk_guard();

CREATE FUNCTION tg.chunk_embedding_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, public, pg_temp AS $$
DECLARE b record; c record;
BEGIN
    SELECT * INTO b FROM tg.chunk_builds WHERE build_id = NEW.build_id;
    SELECT * INTO c FROM tg.chunks WHERE build_id = NEW.build_id AND chunk_id = NEW.chunk_id;
    IF c.ticket_id <> NEW.ticket_id THEN
        RAISE EXCEPTION 'embedding ticket differs from its chunk' USING ERRCODE = 'check_violation';
    END IF;
    IF b.embed_model <> NEW.model OR b.embed_revision <> NEW.model_revision
       OR public.vector_dims(NEW.embedding) <> b.embed_dim THEN
        RAISE EXCEPTION 'embedding model or dimension differs from its build' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM tg.build_seals WHERE build_id = NEW.build_id) THEN
        RAISE EXCEPTION 'build is sealed' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER chunk_embedding_guard BEFORE INSERT ON tg.chunk_embeddings
    FOR EACH ROW EXECUTE FUNCTION tg.chunk_embedding_guard();

CREATE FUNCTION tg.build_seal_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b record; nc integer; ne integer; nn integer;
BEGIN
    SELECT * INTO b FROM tg.chunk_builds WHERE build_id = NEW.build_id;
    IF b.ticket_id <> NEW.ticket_id THEN
        RAISE EXCEPTION 'seal ticket differs from its build' USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*) INTO nc FROM tg.chunks WHERE build_id = NEW.build_id;
    SELECT count(*) INTO ne FROM tg.chunk_embeddings WHERE build_id = NEW.build_id;
    SELECT count(*) INTO nn FROM tg.chunks WHERE build_id = NEW.build_id AND tsv IS NULL;
    IF nc <> b.n_chunks OR ne <> b.n_chunks OR nn <> 0 THEN
        RAISE EXCEPTION 'cannot seal: % chunks, % embeddings, % without tsvector, build says %',
            nc, ne, nn, b.n_chunks USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER build_seal_guard BEFORE INSERT ON tg.build_seals
    FOR EACH ROW EXECUTE FUNCTION tg.build_seal_guard();

-- ---------------------------------------------------------------------------
-- Reading: only through these functions (access + lanes checked)
-- ---------------------------------------------------------------------------

CREATE FUNCTION tg.rag_check_access(p_user text, p_ticket uuid) RETURNS void
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM tg.ticket_access WHERE ticket_id = p_ticket AND user_id = p_user) THEN
        RAISE EXCEPTION 'access denied' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF tg.ticket_lane(p_ticket) IS DISTINCT FROM 'GREEN' THEN
        RAISE EXCEPTION 'not released: ticket lane is %', coalesce(tg.ticket_lane(p_ticket), 'undecided')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END
$$;

-- p_build NULL: the latest sealed build. A named build may be read before it
-- is sealed (the builder reads its rows back before sealing).
CREATE FUNCTION tg.rag_build(p_ticket uuid, p_build uuid) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid;
BEGIN
    IF p_build IS NOT NULL THEN
        SELECT build_id INTO b FROM tg.chunk_builds WHERE build_id = p_build AND ticket_id = p_ticket;
    ELSE
        SELECT s.build_id INTO b FROM tg.build_seals s WHERE s.ticket_id = p_ticket
         ORDER BY s.sealed_at DESC, s.build_id DESC LIMIT 1;
    END IF;
    IF b IS NULL THEN
        RAISE EXCEPTION 'no such build for this ticket' USING ERRCODE = 'no_data_found';
    END IF;
    RETURN b;
END
$$;

CREATE FUNCTION tg.read_documents(p_user text, p_ticket uuid, p_with_model boolean DEFAULT false)
RETURNS TABLE (document_id uuid, part_id uuid, part_sha256 text, adapter text, adapter_version text,
               binding jsonb, n_pages integer, model_sha256 text, model jsonb, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    RETURN QUERY SELECT d.document_id, d.part_id, d.part_sha256, d.adapter, d.adapter_version,
                        d.binding, d.n_pages, d.model_sha256,
                        CASE WHEN p_with_model THEN d.model ELSE NULL END, d.created_at
                   FROM tg.documents d
                  WHERE d.ticket_id = p_ticket AND tg.released_part(d.ticket_id, d.part_id)
                  ORDER BY d.created_at, d.document_id;
END
$$;

CREATE FUNCTION tg.read_chunks(p_user text, p_ticket uuid, p_build uuid DEFAULT NULL,
                               p_ids uuid[] DEFAULT NULL)
RETURNS TABLE (build_id uuid, chunk_id uuid, document_id uuid, message_ref uuid, part_id uuid,
               part_sha256 text, page_physical integer, page_printed text,
               bbox double precision[], kind text, text text, text_norm text, text_sha256 text,
               token_count integer, quality_class text, quality_flags text[], provenance text,
               meta jsonb, has_tsv boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    RETURN QUERY SELECT c.build_id, c.chunk_id, c.document_id, c.message_ref, c.part_id,
                        c.part_sha256, c.page_physical, c.page_printed, c.bbox, c.kind, c.text,
                        c.text_norm, c.text_sha256, c.token_count, c.quality_class,
                        c.quality_flags, c.provenance, c.meta,
                        (c.tsv IS NOT NULL AND length(c.tsv) > 0)
                   FROM tg.chunks c
                  WHERE c.build_id = b AND c.ticket_id = p_ticket
                    AND (p_ids IS NULL OR c.chunk_id = ANY (p_ids))
                    AND tg.released_part(c.ticket_id, c.part_id)
                  ORDER BY c.chunk_id;
END
$$;

CREATE FUNCTION tg.read_embeddings(p_user text, p_ticket uuid, p_build uuid DEFAULT NULL,
                                   p_ids uuid[] DEFAULT NULL)
RETURNS TABLE (chunk_id uuid, embedding text, vector_sha256 text, model text, model_revision text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, public, pg_temp AS $$
DECLARE b uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    RETURN QUERY SELECT e.chunk_id, e.embedding::text, e.vector_sha256, e.model, e.model_revision
                   FROM tg.chunk_embeddings e
                   JOIN tg.chunks c ON c.build_id = e.build_id AND c.chunk_id = e.chunk_id
                  WHERE e.build_id = b AND e.ticket_id = p_ticket
                    AND (p_ids IS NULL OR e.chunk_id = ANY (p_ids))
                    AND tg.released_part(c.ticket_id, c.part_id)
                  ORDER BY e.chunk_id;
END
$$;

-- Dense search. p_exact = true computes exact distances (no index), for the
-- index recall check. The HNSW scan is iterative so the ticket filter does
-- not starve the result.
CREATE FUNCTION tg.search_dense(p_user text, p_ticket uuid, p_query text, p_k integer,
                                p_exact boolean DEFAULT false, p_build uuid DEFAULT NULL)
RETURNS TABLE (chunk_id uuid, distance double precision)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = tg, public, pg_temp
SET hnsw.ef_search = 200
SET hnsw.iterative_scan = 'relaxed_order'
AS $$
DECLARE b uuid; q public.vector;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    q := p_query::public.vector;
    IF p_exact THEN
        RETURN QUERY SELECT x.chunk_id, x.distance FROM (
            SELECT e.chunk_id, ((e.embedding OPERATOR(public.<=>) q) + 0.0)::double precision AS distance,
                   c.ticket_id, c.part_id
              FROM tg.chunk_embeddings e
              JOIN tg.chunks c ON c.build_id = e.build_id AND c.chunk_id = e.chunk_id
             WHERE e.build_id = b AND e.ticket_id = p_ticket
             ORDER BY 2, 1 LIMIT p_k) x
         WHERE tg.released_part(x.ticket_id, x.part_id)
         ORDER BY x.distance, x.chunk_id;
    ELSE
        RETURN QUERY SELECT x.chunk_id, x.distance FROM (
            SELECT e.chunk_id, (e.embedding OPERATOR(public.<=>) q)::double precision AS distance,
                   e.ticket_id
              FROM tg.chunk_embeddings e
             WHERE e.build_id = b AND e.ticket_id = p_ticket
             ORDER BY e.embedding OPERATOR(public.<=>) q LIMIT p_k) x
          JOIN tg.chunks c ON c.build_id = b AND c.chunk_id = x.chunk_id
         WHERE tg.released_part(c.ticket_id, c.part_id)
         ORDER BY x.distance, x.chunk_id;
    END IF;
END
$$;

-- Full-text search: any of the terms (OR), ranked by cover density.
CREATE FUNCTION tg.search_text(p_user text, p_ticket uuid, p_terms text[], p_k integer,
                               p_build uuid DEFAULT NULL)
RETURNS TABLE (chunk_id uuid, rank real)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid; q tsquery;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    SELECT string_agg('(' || x::text || ')', ' | ')::tsquery INTO q
      FROM (SELECT plainto_tsquery('english'::regconfig, t) AS x FROM unnest(p_terms) t) s
     WHERE x::text <> '';
    IF q IS NULL THEN
        RETURN;
    END IF;
    RETURN QUERY SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS rank
                   FROM tg.chunks c
                  WHERE c.build_id = b AND c.ticket_id = p_ticket AND c.tsv @@ q
                    AND tg.released_part(c.ticket_id, c.part_id)
                  ORDER BY 2 DESC, 1 LIMIT p_k;
END
$$;

-- Exact match of numbers and quoted terms (case-insensitive substring of text_norm).
CREATE FUNCTION tg.search_exact(p_user text, p_ticket uuid, p_terms text[], p_k integer,
                                p_build uuid DEFAULT NULL)
RETURNS TABLE (chunk_id uuid, matched integer, matched_terms text[])
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    RETURN QUERY SELECT c.chunk_id, count(t)::integer, array_agg(t ORDER BY t)
                   FROM tg.chunks c
                   JOIN unnest(p_terms) t ON t <> '' AND position(lower(t) IN lower(c.text_norm)) > 0
                  WHERE c.build_id = b AND c.ticket_id = p_ticket
                    AND tg.released_part(c.ticket_id, c.part_id)
                  GROUP BY c.chunk_id
                  ORDER BY 2 DESC, 1 LIMIT p_k;
END
$$;

-- Catalog facts for the index check (no data).
CREATE FUNCTION tg.rag_index_status() RETURNS TABLE (index_name text, valid boolean, ready boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT c.relname::text, i.indisvalid, i.indisready
      FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'tg' AND c.relname IN ('chunk_embeddings_hnsw', 'chunks_tsv')
     ORDER BY 1
$$;

RESET ROLE;

-- ---------------------------------------------------------------------------
-- Privileges
-- ---------------------------------------------------------------------------

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT c.relname, t.tgname FROM pg_trigger t
               JOIN pg_class c ON c.oid = t.tgrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname = 'tg' AND NOT t.tgisinternal
                AND c.relname IN ('documents', 'chunk_builds', 'chunks', 'chunk_embeddings', 'build_seals')
    LOOP
        EXECUTE format('ALTER TABLE tg.%I ENABLE ALWAYS TRIGGER %I', r.relname, r.tgname);
    END LOOP;
END
$$;

REVOKE ALL ON tg.documents, tg.chunk_builds, tg.chunks, tg.chunk_embeddings, tg.build_seals FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA tg FROM PUBLIC;

GRANT INSERT ON tg.documents, tg.chunk_builds, tg.chunks, tg.chunk_embeddings, tg.build_seals TO tg_app;

GRANT EXECUTE ON FUNCTION
    tg.read_documents(text, uuid, boolean),
    tg.read_chunks(text, uuid, uuid, uuid[]),
    tg.read_embeddings(text, uuid, uuid, uuid[]),
    tg.search_dense(text, uuid, text, integer, boolean, uuid),
    tg.search_text(text, uuid, text[], integer, uuid),
    tg.search_exact(text, uuid, text[], integer, uuid),
    tg.rag_index_status()
TO tg_app, tg_worker;
GRANT EXECUTE ON FUNCTION tg.part_lane(uuid, uuid), tg.ticket_lane(uuid),
                          tg.fetch_released_source(text, uuid, uuid) TO tg_app, tg_worker;
