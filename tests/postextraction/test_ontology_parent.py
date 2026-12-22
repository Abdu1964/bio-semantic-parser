from src.postextraction import ontology_parent as P
import pytest


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(P, "ENABLED", True)


def test_local_node_gets_one_subclass_edge(monkeypatch):
    monkeypatch.setattr(P, "_pick_parent", lambda name, t, ctx: {"id": "GO:0050821", "canonical_name": "protein stabilization",
                                                                 "ontology_prefix": "go", "source_url": ""})
    recs = [{"subject_id": "LOCAL:p/loss-of-proteostasi", "subject_name": "loss of proteostasis",
             "subject_type": "BIOLOGICAL_PROCESS", "relation": "causes", "object_id": "GO:0007568",
             "object_name": "aging", "object_type": "BIOLOGICAL_PROCESS", "document_id": "p"}] * 2
    recs = [dict(r) for r in recs]
    assert P.attach_parents(recs) == 2 and "object_parent" not in recs[0]       # a real ID needs no parent
    edges = P.parent_edges(recs)
    assert len(edges) == 1
    e = edges[0]
    assert (e["subject_id"], e["relation"], e["object_id"]) == ("LOCAL:p/loss-of-proteostasi", "subclass_of", "GO:0050821")
    assert e["validation_verdict"] == "VALID" and e["source"] == "ontology"


def test_off_switch(monkeypatch):
    monkeypatch.setattr(P, "ENABLED", False)
    assert P.attach_parents([{"subject_id": "TEXT:x", "subject_name": "x"}]) == 0
