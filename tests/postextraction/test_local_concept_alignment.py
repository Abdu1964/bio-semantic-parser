from src.postextraction import concept_alignment as ca, atomspace_alignment as aa
import pytest


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(ca, "_ALIGN_LOCAL", True)


def _rec(sid, sname, oid="GO:1", oname="aging", doc="paper-a"):
    return {"document_id": doc, "subject_id": sid, "subject_name": sname, "subject_type": "BIOLOGICAL_PROCESS",
            "object_id": oid, "object_name": oname, "object_type": "BIOLOGICAL_PROCESS", "relation": "causes"}


def _same(monkeypatch, mod, pairs):
    monkeypatch.setattr(mod, "_semantic_candidates", lambda concepts, left=None, right=None:
                        [(0.95, a, b) for a, b in pairs(concepts) if (left is None or a in left)])
    monkeypatch.setattr(ca, "_verify", lambda a, b: {"relation": "SAME", "reason": "same"})


def test_unresolved_name_joins_the_real_concept_in_the_paper(monkeypatch):
    recs = [_rec("GO:0000723", "Telomere attrition"), _rec("TEXT:telomere_erosion", "telomere erosion")]
    local = ca.concept_id(recs[1], "subject")
    assert ca.is_local(local)
    _same(monkeypatch, ca, lambda c: [(local, "GO:0000723")])
    out = ca.align_concepts(recs)
    assert out[1]["subject_id"] == "GO:0000723"                       # real ID wins, never the local one


def test_unresolved_name_joins_another_papers_local_concept(monkeypatch):
    kg_local = "LOCAL:paper-a/growth-cessation"
    monkeypatch.setattr(aa, "_kg_concepts", lambda: {kg_local: {
        "id": kg_local, "key": kg_local, "prefix": "local", "rank": ca.rank(kg_local), "fam": "concept",
        "label": "growth cessation", "names": {"growth cessation"}, "evidence": [], "mentions": 1, "origin": "kg",
        "rec": {"id": kg_local, "type": "BIOLOGICAL_PROCESS"}}})
    rec = _rec("TEXT:growth_arrest", "growth arrest", doc="paper-b")
    mine = ca.concept_id(rec, "subject")
    _same(monkeypatch, ca, lambda c: [(mine, kg_local)] if mine in c and kg_local in c else [])
    monkeypatch.setattr(aa, "_synonym_says_same", lambda a, b: False)
    out = aa.align_with_kg([rec])
    assert out[0]["subject_local_id"] == kg_local and out[0]["subject_id"] == "TEXT:growth_arrest"


def test_local_concepts_may_merge_but_two_terms_of_one_ontology_may_not():
    a = {"id": "LOCAL:a/x", "fam": "concept", "prefix": "local", "names": {"x"}, "label": "x"}
    b = {"id": "LOCAL:b/y", "fam": "concept", "prefix": "local", "names": {"y"}, "label": "y"}
    assert ca._blocked(a, b) == ""
    g1 = {"id": "GO:1", "fam": "concept", "prefix": "go", "names": {"x"}, "label": "x"}
    assert ca._blocked(g1, {**g1, "id": "GO:2"})
    assert ca.rank("LOCAL:a/x") > ca.rank("GO:1") and ca._lookup("LOCAL:a/x") == (set(), "")


def test_doubtful_same_must_hold_swapped(monkeypatch):
    c = lambda i, label: {"id": i, "label": label, "names": {label}, "evidence": ["s"], "definition": "", "type": "GENE"}
    answers = iter([{"relation": "SAME", "reason": ""}, {"relation": "NARROWER", "reason": "member"}])
    monkeypatch.setattr(ca, "_ask", lambda a, b: next(answers))
    ca._verdict_cache.clear()
    assert ca._verify(c("LOCAL:p/nr1h", "Nr1h"), c("U:1", "Nr1h3"))["relation"] == "DIFFERENT"
    calls = []
    monkeypatch.setattr(ca, "_ask", lambda a, b: calls.append(1) or {"relation": "SAME", "reason": ""})
    assert ca._verify(c("LOCAL:p/t", "telomere attrition"), c("M:1", "telomere shortening"))["relation"] == "SAME"
    assert len(calls) == 1                     # shared word, not short: one check is enough


def test_local_without_shared_word_is_not_merged(monkeypatch):
    c = lambda i, label: {"id": i, "label": label, "names": {label}, "evidence": ["s"], "definition": ""}
    monkeypatch.setattr(ca, "_ask", lambda a, b: {"relation": "SAME", "reason": ""})
    ca._verdict_cache.clear()
    assert ca._verify(c("LOCAL:p/progerin", "progerin"), c("M:2", "prelamin A"))["relation"] == "DIFFERENT"
