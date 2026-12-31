"""Storage of document models, chunks and embeddings (migration 005).

Writes go through tg_app (INSERT only). Reads go through the database
functions tg.read_chunks / tg.read_embeddings / tg.search_*, which check the
user's access to the ticket and the lanes; there is no direct SELECT on
these tables for the app or the workers.
"""

from __future__ import annotations

import hashlib
import uuid

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from ticketgate import chunking as C
from ticketgate import docmodel as D
from ticketgate.embedding import vector_sha256

_NS = uuid.UUID("9a3f0c56-2b1e-4d8a-8f63-0e5b7c1d2a94")


def _u(v):
    return None if v is None else uuid.UUID(str(v))


def document_id(ticket_id: str, part_id: str, model_sha: str) -> str:
    return str(uuid.uuid5(_NS, f"doc:{ticket_id}:{part_id}:{model_sha}"))


def vector_literal(vec: np.ndarray) -> str:
    # repr of each float32 (as a Python float) is the shortest decimal that
    # reads back to the same float32 in pgvector.
    return "[" + ",".join(repr(float(x)) for x in np.asarray(vec, dtype=np.float32)) + "]"


def parse_vector(text: str) -> np.ndarray:
    return np.array([float(x) for x in text.strip("[]").split(",")], dtype=np.float32)


def chunk_set_sha256(chunks: list[C.Chunk]) -> str:
    h = hashlib.sha256()
    for cid, tsha in sorted((c.chunk_id, c.text_sha256) for c in chunks):
        h.update(f"{cid}:{tsha}\n".encode())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Ticket records (metadata only; part bytes only through the gate)
# ---------------------------------------------------------------------------

def load_ticket(conn: psycopg.Connection, user_id: str, ticket_id: str) -> dict:
    t = _u(ticket_id)
    row = conn.execute("SELECT t.email_sha256, tg.ticket_lane(t.ticket_id) FROM tg.tickets t "
                       "JOIN tg.ticket_access x ON x.ticket_id = t.ticket_id AND x.user_id = %s "
                       "WHERE t.ticket_id = %s", (user_id, t)).fetchone()
    if row is None:
        raise PermissionError("no access to this ticket, or no such ticket")
    msgs = [C.EmailMessage(message_ref=str(r[0]), parent_message_ref=str(r[1]) if r[1] else None,
                           source=r[2], thread_position=r[3], header_message_id=r[4],
                           header_from=r[5], header_date=r[6], header_subject=r[7], header_to=r[8],
                           quoted_in_part_id=str(r[9]) if r[9] else None)
            for r in conn.execute(
                "SELECT m.message_ref, m.parent_message_ref, m.source, m.thread_position, "
                "m.header_message_id, m.header_from, m.header_date, m.header_subject, m.header_to, "
                "m.quoted_in_part_id FROM tg.messages m "
                "JOIN tg.ticket_access x ON x.ticket_id = m.ticket_id AND x.user_id = %s "
                "WHERE m.ticket_id = %s ORDER BY m.thread_position", (user_id, t)).fetchall()]
    parts = []
    lanes = {}
    release = {}    # part_id -> 'full' | 'flagged' | None (tg.part_release, migration 011)
    codes = {}      # part_id -> reason codes of its current lane decision
    for r in conn.execute(
            "SELECT a.part_id, a.part_path, a.message_ref, a.role, a.declared_type, "
            "a.detected_family, a.filename, a.size, a.sha256, a.kind, a.parent_part_id, "
            "a.duplicate_of, tg.part_lane(a.ticket_id, a.part_id), a.charset, "
            "tg.part_release(a.ticket_id, a.part_id), "
            "(SELECT d.reason_codes FROM tg.lane_decisions d WHERE d.ticket_id = a.ticket_id "
            " AND d.part_id = a.part_id ORDER BY d.decision_id DESC LIMIT 1) "
            "FROM tg.attachments a "
            "JOIN tg.ticket_access x ON x.ticket_id = a.ticket_id AND x.user_id = %s "
            "WHERE a.ticket_id = %s ORDER BY a.part_path", (user_id, t)).fetchall():
        parts.append(C.EmailPart(part_id=str(r[0]), part_path=r[1], message_ref=str(r[2]), role=r[3],
                                 declared_type=r[4], detected_family=r[5], filename=r[6], size=r[7],
                                 sha256=r[8], kind=r[9],
                                 parent_part_id=str(r[10]) if r[10] else None,
                                 duplicate_of=str(r[11]) if r[11] else None,
                                 charset=r[13]))
        lanes[str(r[0])] = r[12]
        release[str(r[0])] = r[14]
        codes[str(r[0])] = list(r[15]) if r[15] else []
    mentions = [{"message_ref": str(r[0]), "mentioned_name": r[1], "status": r[2]}
                for r in conn.execute(
                    "SELECT n.message_ref, n.mentioned_name, n.status FROM tg.attachment_mentions n "
                    "JOIN tg.ticket_access x ON x.ticket_id = n.ticket_id AND x.user_id = %s "
                    "WHERE n.ticket_id = %s ORDER BY n.mention_id", (user_id, t)).fetchall()]
    return {"ticket_id": ticket_id, "email_sha256": row[0], "ticket_lane": row[1],
            "messages": msgs, "parts": parts, "part_lanes": lanes, "part_release": release,
            "part_codes": codes, "mentions": mentions}


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def insert_build(conn: psycopg.Connection, *, user_id: str, ticket_id: str,
                 documents: list[tuple[str, str, D.Document]], chunks: list[C.Chunk],
                 vectors: np.ndarray, embed_model: str, embed_revision: str,
                 record: dict) -> dict:
    """One transaction: documents, the build header, chunks, embeddings.
    documents: (part_id, document_id, Document). Not sealed here."""
    if vectors.shape[0] != len(chunks):
        raise ValueError("one vector per chunk required")
    build_id = str(uuid.uuid4())
    doc_ids = {}
    reused = []
    with conn.transaction():
        existing = {str(r[0]): r for r in conn.execute(
            "SELECT document_id, part_id, part_sha256, model_sha256 "
            "FROM tg.read_documents(%s, %s)", (user_id, _u(ticket_id))).fetchall()}
        for part_id, doc_id, doc in documents:
            model = doc.to_dict()
            model_sha = doc.model_sha256()
            if doc_id != document_id(ticket_id, part_id, model_sha):
                raise ValueError("document id does not match the model hash")
            # document_id is derived from the model hash, so an identical model
            # stored by an earlier build is the same row: keep it (append-only)
            # after checking it matches.
            if doc_id in existing:
                r = existing[doc_id]
                if str(r[1]) != part_id or r[2] != doc.source_sha256 or r[3] != model_sha:
                    raise ValueError(f"stored document {doc_id} does not match the rebuilt model")
                reused.append(doc_id)
            else:
                conn.execute(
                    "INSERT INTO tg.documents (document_id, ticket_id, part_id, part_sha256, "
                    "adapter, adapter_version, binding, n_pages, model, model_sha256, created_by) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (_u(doc_id), _u(ticket_id), _u(part_id), doc.source_sha256, doc.adapter,
                     doc.adapter_version, Jsonb(doc.binding), doc.n_pages, Jsonb(model),
                     model_sha, user_id))
            doc_ids[doc.document_key] = doc_id
        conn.execute(
            "INSERT INTO tg.chunk_builds (build_id, ticket_id, created_by, embed_model, "
            "embed_revision, embed_dim, n_chunks, chunk_set_sha256, record) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (_u(build_id), _u(ticket_id), user_id, embed_model, embed_revision,
             int(vectors.shape[1]), len(chunks), chunk_set_sha256(chunks), Jsonb(record)))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tg.chunks (build_id, chunk_id, ticket_id, document_id, message_ref, "
                "part_id, part_sha256, page_physical, page_printed, bbox, kind, text, text_norm, "
                "text_sha256, token_count, quality_class, quality_flags, provenance, meta, text_search) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::text[],%s,%s,%s)",
                [(_u(build_id), _u(c.chunk_id), _u(ticket_id),
                  _u(doc_ids[c.document_key]) if c.document_key else None, _u(c.message_ref),
                  _u(c.part_id), c.part_sha256, c.page_physical, c.page_printed, c.bbox, c.kind,
                  c.text, c.text_norm, c.text_sha256, c.token_count, c.quality_class,
                  c.quality_flags, c.provenance, Jsonb(c.meta), c.text_search) for c in chunks])
            cur.executemany(
                "INSERT INTO tg.chunk_embeddings (build_id, chunk_id, ticket_id, model, "
                "model_revision, embedding, vector_sha256) VALUES (%s,%s,%s,%s,%s,%s::vector,%s)",
                [(_u(build_id), _u(c.chunk_id), _u(ticket_id), embed_model, embed_revision,
                  vector_literal(vectors[i]), vector_sha256(vectors[i]))
                 for i, c in enumerate(chunks)])
    return {"build_id": build_id, "document_ids": doc_ids, "documents_reused": reused}


def seal(conn: psycopg.Connection, *, user_id: str, ticket_id: str, build_id: str,
         conservation: dict) -> None:
    with conn.transaction():
        conn.execute("INSERT INTO tg.build_seals (build_id, ticket_id, sealed_by, conservation) "
                     "VALUES (%s,%s,%s,%s)", (_u(build_id), _u(ticket_id), user_id, Jsonb(conservation)))


# ---------------------------------------------------------------------------
# Reads (through the access-checked functions)
# ---------------------------------------------------------------------------

CHUNK_COLS = ["build_id", "chunk_id", "document_id", "message_ref", "part_id", "part_sha256",
              "page_physical", "page_printed", "bbox", "kind", "text", "text_norm", "text_sha256",
              "token_count", "quality_class", "quality_flags", "provenance", "meta", "has_tsv",
              "text_search", "document_pages", "page_number_guessed"]


# The pages whose number was only worked out: no number was found on the page and only the pages on one side of it have
# one (a cover, the back page). Between two numbered pages the number is taken as printed: there the reader missed it.
GUESSED_PAGES = ("ARRAY(SELECT (p->>'physical')::int FROM jsonb_array_elements(model->'pages') p "
                 "WHERE p->>'printed_source' LIKE 'inferred:%%(one-sided)%%')")


def read_chunks(conn, user_id: str, ticket_id: str, *, build_id: str | None = None,
                ids: list[str] | None = None) -> list[dict]:
    rows = conn.execute("SELECT c.*, d.n_pages, c.page_physical = ANY(d.guessed) FROM tg.read_chunks(%s, %s, %s, %s) c "
                        "LEFT JOIN (SELECT document_id, n_pages, " + GUESSED_PAGES + " AS guessed "
                        "FROM tg.read_documents(%s, %s, true) OFFSET 0) d "
                        "ON d.document_id = c.document_id ORDER BY c.chunk_id",
                        (user_id, _u(ticket_id), _u(build_id),
                         [_u(i) for i in ids] if ids is not None else None, user_id, _u(ticket_id))).fetchall()
    out = []
    for r in rows:
        d = dict(zip(CHUNK_COLS, r))
        for k in ("build_id", "chunk_id", "document_id", "message_ref", "part_id"):
            d[k] = str(d[k]) if d[k] is not None else None
        out.append(d)
    return out


def read_embeddings(conn, user_id: str, ticket_id: str, *, build_id: str | None = None,
                    ids: list[str] | None = None) -> dict[str, tuple[np.ndarray, str]]:
    rows = conn.execute("SELECT chunk_id, embedding, vector_sha256 FROM tg.read_embeddings(%s,%s,%s,%s)",
                        (user_id, _u(ticket_id), _u(build_id),
                         [_u(i) for i in ids] if ids is not None else None)).fetchall()
    return {str(r[0]): (parse_vector(r[1]), r[2]) for r in rows}


def no_search_words(conn, texts: dict[str, str]) -> set[str]:
    """Ids whose text has no searchable word (a lone dash or bullet, '(a)',
    stop words only): the full-text vector is empty by design, the same
    expression as the chunks' generated tsv column."""
    if not texts:
        return set()
    return {str(r[0]) for r in conn.execute(
        "SELECT id FROM unnest(%s::text[], %s::text[]) AS t(id, txt) "
        "WHERE length(to_tsvector('english'::regconfig, txt)) = 0",
        (list(texts), list(texts.values()))).fetchall()}


def readback_check(conn, user_id: str, ticket_id: str, build_id: str,
                   chunks: list[C.Chunk], vectors: np.ndarray) -> dict:
    """Read every chunk and vector back by id; compare hashes."""
    ids = [c.chunk_id for c in chunks]
    with conn.transaction():
        # The rows are seconds old, so the planner still expects one and would compare every row with every other.
        conn.execute("SET LOCAL enable_nestloop = off")
        stored = {d["chunk_id"]: d for d in read_chunks(conn, user_id, ticket_id, build_id=build_id, ids=ids)}
        embs = read_embeddings(conn, user_id, ticket_id, build_id=build_id, ids=ids)
    text_bad, vec_bad, missing = [], [], []
    for i, c in enumerate(chunks):
        if c.chunk_id not in stored or c.chunk_id not in embs:
            missing.append(c.chunk_id)
            continue
        s = stored[c.chunk_id]
        if s["text_sha256"] != c.text_sha256 or D.sha256_text(s["text"]) != c.text_sha256 \
                or s["text_norm"] != c.text_norm or s["text_search"] != c.text_search:
            text_bad.append(c.chunk_id)
        v, vsha = embs[c.chunk_id]
        if vector_sha256(v) != vsha or vsha != vector_sha256(vectors[i]):
            vec_bad.append(c.chunk_id)
    # Nothing to index is not a failure; recomputed, so a chunk with words but no vector still fails.
    no_words = no_search_words(conn, {cid: s["text_search"] for cid, s in stored.items()})
    return {"n_read_back": len(stored), "n_vectors_read_back": len(embs),
            "n_missing": len(missing), "n_text_mismatch": len(text_bad),
            "n_vector_mismatch": len(vec_bad), "n_no_search_words": len(no_words),
            "stored_ids": set(stored), "embedded_ids": set(embs),
            "indexed_ids": {cid for cid, s in stored.items() if (s["has_tsv"] or cid in no_words) and cid in embs},
            "stored_hashes": {cid: s["text_sha256"] for cid, s in stored.items()}}


def index_status(conn) -> dict:
    return {r[0]: {"valid": r[1], "ready": r[2]}
            for r in conn.execute("SELECT * FROM tg.rag_index_status()").fetchall()}


def search_dense(conn, user_id, ticket_id, vec: np.ndarray, k: int, *, exact: bool = False,
                 build_id: str | None = None) -> list[tuple[str, float]]:
    rows = conn.execute("SELECT chunk_id, distance FROM tg.search_dense(%s,%s,%s,%s,%s,%s)",
                        (user_id, _u(ticket_id), vector_literal(vec), k, exact,
                         _u(build_id))).fetchall()
    return [(str(r[0]), float(r[1])) for r in rows]


def hnsw_recall(conn, user_id, ticket_id, build_id, queries: np.ndarray, k: int = 10) -> dict:
    """Overlap of HNSW top-k with exact top-k for each query vector."""
    per = []
    with conn.transaction():
        # shortcut: as in readback_check. Until the tables are analysed the planner sorts the build's rows and skips
        # the HNSW index, so on a fresh build this compares exact with exact; upgrade by analysing after the load.
        conn.execute("SET LOCAL enable_nestloop = off")
        for q in queries:
            approx = [c for c, _ in search_dense(conn, user_id, ticket_id, q, k, build_id=build_id)]
            exact = [c for c, _ in search_dense(conn, user_id, ticket_id, q, k, exact=True,
                                                build_id=build_id)]
            per.append(len(set(approx) & set(exact)) / max(1, len(exact)))
    return {"queries": len(per), "k": k, "recall_mean": float(np.mean(per)) if per else None,
            "recall_min": float(np.min(per)) if per else None,
            "queries_below_1": int(sum(1 for x in per if x < 1.0))}
