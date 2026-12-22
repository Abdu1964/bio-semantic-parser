from src.postextraction import entity_normalization as E


def test_place_or_state_with_a_molecule_or_chemical_id_goes_to_review(monkeypatch):
    monkeypatch.setattr(E, "_mesh_kind", lambda cid: "chemical" if cid == "mesh:C040118" else None)
    assert E._kind_doubt("ANATOMY", "mesh:C040118")                 # 'chr 8' -> a MeSH chemical record
    assert E._kind_doubt("TISSUE", "CHEBI:15377") and E._kind_doubt("DISEASE", "HGNC:11998")
    assert not E._kind_doubt("ANATOMY", "mesh:D002898")              # a MeSH descriptor
    assert not E._kind_doubt("CELLULAR_COMPONENT", "PR:000001")      # a complex is a component
    assert not E._kind_doubt("ANATOMY", "UBERON:0001969") and not E._kind_doubt("GENE", "HGNC:1")


def test_mesh_kind_only_for_supplementary_records(monkeypatch):
    monkeypatch.setattr(E, "_http_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call")))
    assert E._mesh_kind("mesh:D002898") is None and E._mesh_kind("CHEBI:1") is None


def test_lowercase_word_is_not_a_case_sensitive_symbol():
    assert E._case_folded_symbol("sera", "serA")
    assert not E._case_folded_symbol("serum", "serA")
    assert not E._case_folded_symbol("parkinson disease", "Parkinson disease")
    assert not E._case_folded_symbol("self-management", "Self-Management")
    assert not E._case_folded_symbol("SerA", "serA")
