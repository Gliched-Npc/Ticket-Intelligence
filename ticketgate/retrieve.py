"""Hybrid retrieval over one ticket's sealed build.

    dense (pgvector HNSW, cosine)  +  full text (tsvector, OR of terms)
    +  exact match of numbers and quoted terms
    -> reciprocal-rank fusion

Every result includes the ticket's email message chunks (context, always),
and for a table-row hit its whole-table chunk and the alternate reading.

If the first round finds nothing that passes (best dense similarity below
the threshold and no exact match), at most three more rounds run, each
logged: (1) the query reworded by rules, (2) neighbouring pages and table
rows of the best candidates, (3) the query with qualifiers dropped. If
still nothing passes, the result is "no evidence found" with the rounds
tried. Low similarity is not evidence of absence, and the result says so.

Retrieved text is data. Nothing here acts on what a chunk says.
All reads go through the access-checked database functions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from ticketgate import docmodel as D
from ticketgate import ragstore as R

STATUS_FOUND = "evidence_found"
STATUS_NONE = "no_evidence_found"
ABSENCE_NOTE = ("No chunk passed the threshold after the rounds listed. Low similarity is not "
                "evidence that the document lacks the information.")


@dataclass
class RetrievalConfig:
    k: int = 10                     # hits returned
    dense_k: int = 50
    text_k: int = 50
    exact_k: int = 50
    rrf_k: int = 60
    min_dense_similarity: float = 0.45   # cosine; chosen before evaluation, not tuned on it
    max_extra_rounds: int = 3
    min_number_chars: int = 3       # shorter bare numbers are too common to match exactly


# --- query rules (generic) ----------------------------------------------------

_QUOTED = re.compile(r"[\"“”]([^\"“”]{2,80})[\"“”]")
_NUMBER = re.compile(r"(?<![\w.])(?:[£$€]?\d[\d,]*(?:\.\d+)?%?(?:[-/]\d{2,4})?)(?![\w])")
_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]+|\d[\d,./%-]*")

_LEAD = re.compile(r"^\s*(?:q\d+\.?\s*)?(?:(?:what|which|who|when|where|how|why|is|are|does|do|can|"
                   r"could|should|please|identify|report|give|state|confirm|explain|list|show|find|"
                   r"provide|calculate|compare|describe|tell me)\b[\s,:]*)+", re.I)
_FILLER = {"the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "from", "with", "by",
           "at", "as", "is", "are", "was", "were", "be", "been", "it", "its", "this", "that",
           "these", "those", "what", "which", "who", "when", "where", "how", "why", "please",
           "identify", "report", "give", "state", "confirm", "explain", "list", "show", "find",
           "provide", "calculate", "compare", "describe", "does", "do", "did", "can", "could",
           "should", "would", "will", "there", "any", "our", "we", "us", "you", "your", "me",
           "my", "i", "their", "them", "they", "both", "each", "all", "also", "not", "no"}


def exact_terms(query: str, min_number_chars: int = 3) -> list[str]:
    terms = [m.group(1).strip() for m in _QUOTED.finditer(query)]
    for m in _NUMBER.finditer(query):
        t = m.group(0).strip(".,")
        digits = re.sub(r"\D", "", t)
        if len(digits) >= min_number_chars or any(ch in t for ch in ".,%£$€"):
            terms.append(t)
    seen, out = set(), []
    for t in terms:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def text_terms(query: str) -> list[str]:
    return [w for w in _WORD.findall(query) if w.lower() not in _FILLER]


def reword(query: str) -> str:
    """Rule 1: drop leading question/instruction words, filler words and
    punctuation; add number spelling variants (2024-25 <-> 2024/25,
    1,234 <-> 1234)."""
    q = _LEAD.sub("", query)
    words = [w for w in _WORD.findall(q) if w.lower() not in _FILLER]
    extra = []
    for w in words:
        if re.fullmatch(r"\d{4}-\d{2}", w):
            extra.append(w.replace("-", "/"))
        elif re.fullmatch(r"\d{4}/\d{2}", w):
            extra.append(w.replace("/", "-"))
        elif re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", w):
            extra.append(w.replace(",", ""))
    return " ".join(words + extra)


def drop_qualifiers(query: str) -> str:
    """Rule 3: drop parenthetical text, quoted phrases, numbers and dates,
    keeping the content words."""
    q = re.sub(r"\([^)]*\)", " ", query)
    q = _QUOTED.sub(" ", q)
    q = _LEAD.sub("", q)
    words = [w for w in _WORD.findall(q)
             if w.lower() not in _FILLER and not re.search(r"\d", w)]
    return " ".join(words)


# --- retriever ------------------------------------------------------------------

@dataclass
class Retriever:
    conn: object
    user_id: str
    ticket_id: str
    embedder: object
    config: RetrievalConfig = field(default_factory=RetrievalConfig)
    build_id: str | None = None
    _chunks: dict | None = None

    def chunks(self) -> dict[str, dict]:
        if self._chunks is None:
            rows = R.read_chunks(self.conn, self.user_id, self.ticket_id, build_id=self.build_id)
            self._chunks = {r["chunk_id"]: r for r in rows}
            if rows and self.build_id is None:
                self.build_id = rows[0]["build_id"]
        return self._chunks

    def email_chunks(self) -> list[dict]:
        es = [c for c in self.chunks().values() if c["kind"] == "email_message"]
        return sorted(es, key=lambda c: c["meta"]["thread_position"])

    # one round of the three searches
    def _search(self, query: str, qvec: np.ndarray) -> dict:
        cfg = self.config
        dense = R.search_dense(self.conn, self.user_id, self.ticket_id, qvec, cfg.dense_k,
                               build_id=self.build_id)
        tt = text_terms(query)
        text = []
        if tt:
            text = [(str(r[0]), float(r[1])) for r in self.conn.execute(
                "SELECT chunk_id, rank FROM tg.search_text(%s,%s,%s,%s,%s)",
                (self.user_id, R._u(self.ticket_id), tt, cfg.text_k, R._u(self.build_id))).fetchall()]
        et = exact_terms(query, cfg.min_number_chars)
        exact = []
        if et:
            exact = [(str(r[0]), int(r[1]), list(r[2])) for r in self.conn.execute(
                "SELECT chunk_id, matched, matched_terms FROM tg.search_exact(%s,%s,%s,%s,%s)",
                (self.user_id, R._u(self.ticket_id), et, cfg.exact_k, R._u(self.build_id))).fetchall()]
        return {"dense": dense, "text": text, "exact": exact, "text_terms": tt, "exact_terms": et}

    def _fuse(self, s: dict) -> dict[str, dict]:
        k = self.config.rrf_k
        comp: dict[str, dict] = {}

        def entry(cid):
            if cid not in comp:
                comp[cid] = {"dense_similarity": None, "dense_rank": None, "text_rank_score": None,
                             "text_rank": None, "exact_terms": [], "exact_rank": None, "rrf": 0.0}
            return comp[cid]

        for i, (cid, dist) in enumerate(s["dense"]):
            e = entry(cid)
            e["dense_similarity"], e["dense_rank"] = round(1.0 - dist, 6), i + 1
            e["rrf"] += 1.0 / (k + i + 1)
        for i, (cid, rank) in enumerate(s["text"]):
            e = entry(cid)
            e["text_rank_score"], e["text_rank"] = round(rank, 6), i + 1
            e["rrf"] += 1.0 / (k + i + 1)
        for i, (cid, n, terms) in enumerate(s["exact"]):
            e = entry(cid)
            e["exact_terms"], e["exact_rank"] = terms, i + 1
            e["rrf"] += 1.0 / (k + i + 1)
        return comp

    def _passes(self, comp: dict[str, dict]) -> tuple[bool, float | None]:
        sims = [c["dense_similarity"] for c in comp.values() if c["dense_similarity"] is not None]
        best = max(sims) if sims else None
        if best is not None and best >= self.config.min_dense_similarity:
            return True, best
        return any(c["exact_terms"] for c in comp.values()), best

    def _neighbours(self, comp: dict[str, dict], qvec: np.ndarray, top: int = 5) -> dict[str, dict]:
        """Rule 2: chunks on pages next to the best candidates and rows next to
        candidate table rows, scored by the same dense similarity."""
        allc = self.chunks()
        best = sorted(comp.items(), key=lambda kv: -kv[1]["rrf"])[:top]
        want = set()
        for cid, _ in best:
            c = allc[cid] if cid in allc else None
            if c is None:
                continue
            if c["page_physical"] is not None:
                for o in allc.values():
                    if o["page_physical"] is not None and abs(o["page_physical"] - c["page_physical"]) == 1 \
                            and o["document_id"] == c["document_id"]:
                        want.add(o["chunk_id"])
            if c["kind"] == "table_row":
                m = c["meta"]
                for o in allc.values():
                    om = o["meta"]
                    if o["kind"] == "table_row" and "table_key" in om and om["table_key"] == m["table_key"] \
                            and abs(om["row_index"] - m["row_index"]) == 1:
                        want.add(o["chunk_id"])
        want -= set(comp)
        if not want:
            return {}
        embs = R.read_embeddings(self.conn, self.user_id, self.ticket_id, build_id=self.build_id,
                                 ids=sorted(want))
        out = {}
        for cid, (vec, _) in embs.items():
            sim = float(np.dot(vec, qvec))
            out[cid] = {"dense_similarity": round(sim, 6), "dense_rank": None, "text_rank_score": None,
                        "text_rank": None, "exact_terms": [], "exact_rank": None,
                        "rrf": 0.0, "neighbour": True}
        ranked = sorted(out, key=lambda c: -out[c]["dense_similarity"])
        for i, cid in enumerate(ranked):
            out[cid]["rrf"] = 1.0 / (self.config.rrf_k + i + 1)
        return out

    def retrieve(self, query: str) -> dict:
        cfg = self.config
        self.chunks()
        rounds = []
        qvec = self.embedder.embed([query])[0]
        s = self._search(query, qvec)
        comp = self._fuse(s)
        ok, best = self._passes(comp)
        rounds.append(self._log(0, "original", query, s, comp, ok, best))
        tried = 0
        merged = dict(comp)
        while not ok and tried < cfg.max_extra_rounds:
            tried += 1
            if tried == 1:
                q2 = reword(query)
                if not q2.strip() or q2 == query:
                    rounds.append({"round": tried, "kind": "reworded", "query": q2,
                                   "skipped": "rewording left the query unchanged or empty"})
                    continue
                v2 = self.embedder.embed([q2])[0]
                s2 = self._search(q2, v2)
                c2 = self._fuse(s2)
                ok, best = self._passes(c2)
                rounds.append(self._log(tried, "reworded", q2, s2, c2, ok, best))
                _merge(merged, c2)
            elif tried == 2:
                c2 = self._neighbours(merged, qvec)
                ok, best = self._passes(c2) if c2 else (False, None)
                rounds.append({"round": tried, "kind": "neighbours", "query": query,
                               "n_candidates": len(c2), "best_dense_similarity": best, "passed": ok})
                _merge(merged, c2)
            else:
                q3 = drop_qualifiers(query)
                if not q3.strip() or q3 == query:
                    rounds.append({"round": tried, "kind": "qualifiers_dropped", "query": q3,
                                   "skipped": "nothing to drop"})
                    continue
                v3 = self.embedder.embed([q3])[0]
                s3 = self._search(q3, v3)
                c3 = self._fuse(s3)
                ok, best = self._passes(c3)
                rounds.append(self._log(tried, "qualifiers_dropped", q3, s3, c3, ok, best))
                _merge(merged, c3)
        if not ok:
            return {"query": query, "status": STATUS_NONE, "note": ABSENCE_NOTE, "rounds": rounds,
                    "hits": [], "candidates_below_threshold": self._hits(merged, cfg.k),
                    "email_context": self._email_context(), "build_id": self.build_id}
        return {"query": query, "status": STATUS_FOUND, "rounds": rounds,
                "hits": self._hits(merged, cfg.k), "email_context": self._email_context(),
                "build_id": self.build_id}

    def _log(self, n, kind, query, s, comp, ok, best) -> dict:
        return {"round": n, "kind": kind, "query": query, "text_terms": s["text_terms"],
                "exact_terms": s["exact_terms"], "n_dense": len(s["dense"]), "n_text": len(s["text"]),
                "n_exact": len(s["exact"]), "best_dense_similarity": best, "passed": ok,
                "threshold": self.config.min_dense_similarity}

    def _email_context(self) -> list[dict]:
        return [{"chunk_id": c["chunk_id"], "message_ref": c["message_ref"],
                 "thread_position": c["meta"]["thread_position"],
                 "header_date_raw": c["meta"]["header_date_raw"], "header_from": c["meta"]["header_from"],
                 "text": c["text"]} for c in self.email_chunks()]

    def _hits(self, comp: dict[str, dict], k: int) -> list[dict]:
        allc = self.chunks()
        ranked = sorted(comp.items(), key=lambda kv: (-kv[1]["rrf"], kv[0]))[:k]
        out = []
        for cid, sc in ranked:
            c = allc[cid]
            m = c["meta"]
            h = {"chunk_id": cid, "kind": c["kind"], "scores": sc,
                 "page_physical": c["page_physical"], "page_printed": c["page_printed"],
                 "table_key": m["table_key"] if "table_key" in m else None,
                 "row_index": m["row_index"] if "row_index" in m else None,
                 "row_label": m["row_label"] if "row_label" in m else None,
                 "quality_class": c["quality_class"], "quality_flags": c["quality_flags"],
                 "provenance": c["provenance"], "message_ref": c["message_ref"], "text": c["text"]}
            if c["kind"] == "table_row":
                whole = m["table_chunk_id"]
                h["table_chunk"] = {"chunk_id": whole, "text": allc[whole]["text"]} if whole in allc else None
                h["alternate_reading"] = m["alternate_row"]
                h["alternate_name"] = m["alternate"]
            out.append(h)
        return out


def _merge(into: dict, more: dict) -> None:
    for cid, sc in more.items():
        if cid not in into or sc["rrf"] > into[cid]["rrf"]:
            into[cid] = sc


def page_of(hit: dict) -> int | None:
    return hit["page_physical"]


def describe_hit(hit: dict) -> str:
    """One line for logs and reports."""
    loc = f"p{hit['page_physical']}" if hit["page_physical"] else "email"
    if hit["table_key"]:
        loc += f" {hit['table_key']}"
        if hit["row_label"] is not None:
            loc += f" row '{D.clean_text(hit['row_label'])[:40]}'"
    s = hit["scores"]
    return (f"{hit['kind']:<14} {loc:<40} rrf={s['rrf']:.4f} dense={s['dense_similarity']} "
            f"text={s['text_rank']} exact={s['exact_terms']} q={hit['quality_class']}")
