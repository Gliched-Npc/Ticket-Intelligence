import importlib.util
import math
import os

_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "eval_retrieval.py")
_spec = importlib.util.spec_from_file_location("eval_retrieval", _p)
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)


def _hit(page, text):
    return {"kind": "text", "page_physical": page, "text": text, "row_label": None, "chunk_id": "c"}


def test_ndcg_and_precision():
    exp = [{"type": "page", "page": 3, "text_any": ["alpha"]}, {"type": "page", "page": 7, "text_any": ["beta"]}]
    hits = [_hit(3, "alpha"), _hit(1, "x"), _hit(7, "beta")] + [_hit(9, "y")] * 7
    sc = E.score({"expected": exp}, {"hits": hits}, {})
    assert sc["found_at"] == [1, 3]
    assert sc["precision@5"] == 2 / 5 and sc["precision@10"] == 2 / 10
    ideal = 1 + 1 / math.log2(3)
    assert math.isclose(sc["ndcg@10"], (1 + 1 / math.log2(4)) / ideal)


def test_perfect_and_empty():
    exp = [{"type": "page", "page": 3}]
    assert E.score({"expected": exp}, {"hits": [_hit(3, "a")]}, {})["ndcg@10"] == 1.0
    sc = E.score({"expected": exp}, {"hits": []}, {})
    assert sc["ndcg@10"] == 0.0 and sc["precision@10"] == 0.0
