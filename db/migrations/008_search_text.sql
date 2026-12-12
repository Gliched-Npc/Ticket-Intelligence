-- 008: search-normalised chunk text (Task 5e, B2), append-only.
--
-- A chunk gains text_search: a copy of its text with the OCR confusables
-- normalised (docmodel.search_norm: l/I = 1 and o/O = 0 next to a digit, and
-- the quote/dash/whitespace forms). Only the full-text and exact-match legs
-- read it; text, text_norm, tsv and the embeddings are unchanged.
--
-- No stored row is changed. Rows of builds made before this migration have
-- text_search NULL; their tsv_search is computed from text_norm, which is
-- exactly their old tsv, so their search results do not change. Every row
-- inserted from now on must carry text_search (CHECK ... NOT VALID: checked
-- on insert, not on the existing rows).
--
-- Same freeze handling as 005-007: the event-trigger freeze is switched off
-- for this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

ALTER TABLE tg.chunks ADD COLUMN text_search text;
ALTER TABLE tg.chunks ADD COLUMN tsv_search tsvector
    GENERATED ALWAYS AS (to_tsvector('english'::regconfig, coalesce(text_search, text_norm))) STORED;
ALTER TABLE tg.chunks ADD CONSTRAINT chunks_text_search_present CHECK (text_search IS NOT NULL) NOT VALID;
CREATE INDEX chunks_tsv_search ON tg.chunks USING gin (tsv_search);

DROP FUNCTION tg.read_chunks(text, uuid, uuid, uuid[]);
CREATE FUNCTION tg.read_chunks(p_user text, p_ticket uuid, p_build uuid DEFAULT NULL,
                               p_ids uuid[] DEFAULT NULL)
RETURNS TABLE (build_id uuid, chunk_id uuid, document_id uuid, message_ref uuid, part_id uuid,
               part_sha256 text, page_physical integer, page_printed text,
               bbox double precision[], kind text, text text, text_norm text, text_sha256 text,
               token_count integer, quality_class text, quality_flags text[], provenance text,
               meta jsonb, has_tsv boolean, text_search text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    RETURN QUERY SELECT c.build_id, c.chunk_id, c.document_id, c.message_ref, c.part_id,
                        c.part_sha256, c.page_physical, c.page_printed, c.bbox, c.kind, c.text,
                        c.text_norm, c.text_sha256, c.token_count, c.quality_class,
                        c.quality_flags, c.provenance, c.meta,
                        (c.tsv IS NOT NULL AND length(c.tsv) > 0),
                        coalesce(c.text_search, c.text_norm)
                   FROM tg.chunks c
                  WHERE c.build_id = b AND c.ticket_id = p_ticket
                    AND (p_ids IS NULL OR c.chunk_id = ANY (p_ids))
                    AND tg.released_part(c.ticket_id, c.part_id)
                  ORDER BY c.chunk_id;
END
$$;

CREATE OR REPLACE FUNCTION tg.search_text(p_user text, p_ticket uuid, p_terms text[], p_k integer,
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
    RETURN QUERY SELECT c.chunk_id, ts_rank_cd(c.tsv_search, q) AS rank
                   FROM tg.chunks c
                  WHERE c.build_id = b AND c.ticket_id = p_ticket AND c.tsv_search @@ q
                    AND tg.released_part(c.ticket_id, c.part_id)
                  ORDER BY 2 DESC, 1 LIMIT p_k;
END
$$;

CREATE OR REPLACE FUNCTION tg.search_exact(p_user text, p_ticket uuid, p_terms text[], p_k integer,
                                           p_build uuid DEFAULT NULL)
RETURNS TABLE (chunk_id uuid, matched integer, matched_terms text[])
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = tg, pg_temp AS $$
DECLARE b uuid;
BEGIN
    PERFORM tg.rag_check_access(p_user, p_ticket);
    b := tg.rag_build(p_ticket, p_build);
    RETURN QUERY SELECT c.chunk_id, count(t)::integer, array_agg(t ORDER BY t)
                   FROM tg.chunks c
                   JOIN unnest(p_terms) t ON t <> ''
                        AND position(lower(t) IN lower(coalesce(c.text_search, c.text_norm))) > 0
                  WHERE c.build_id = b AND c.ticket_id = p_ticket
                    AND tg.released_part(c.ticket_id, c.part_id)
                  GROUP BY c.chunk_id
                  ORDER BY 2 DESC, 1 LIMIT p_k;
END
$$;

CREATE OR REPLACE FUNCTION tg.rag_index_status() RETURNS TABLE (index_name text, valid boolean, ready boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT c.relname::text, i.indisvalid, i.indisready
      FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'tg' AND c.relname IN ('chunk_embeddings_hnsw', 'chunks_tsv', 'chunks_tsv_search')
     ORDER BY 1
$$;

RESET ROLE;

REVOKE EXECUTE ON FUNCTION tg.read_chunks(text, uuid, uuid, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tg.read_chunks(text, uuid, uuid, uuid[]) TO tg_app, tg_worker;
