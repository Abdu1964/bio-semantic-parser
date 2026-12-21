"""A fact between two names of one entity is dropped; self-regulation under one name is kept."""
from src.postextraction.postextractor import drop_self_relations


def _r(s, s_id, o, o_id, rel="part_of"):
    return {"subject_name": s, "subject_id": s_id, "object_name": o, "object_id": o_id, "relation": rel}


def test_abbreviation_and_its_expansion_is_dropped():
    kept, n = drop_self_relations([_r("RTD-1", "TEXT:rtd-1", "rhesus theta-defensin-1", "TEXT:rhesus")])
    assert n == 1 and kept == []


def test_two_names_with_one_ontology_id_are_dropped():
    kept, n = drop_self_relations([_r("p53", "HGNC:11998", "TP53", "HGNC:11998", "is_a")])
    assert n == 1


def test_self_regulation_under_one_name_is_kept():
    kept, n = drop_self_relations([_r("TP53", "HGNC:11998", "TP53", "HGNC:11998", "regulates")])
    assert n == 0 and len(kept) == 1


def test_abbreviation_of_part_of_the_name_is_kept():
    kept, n = drop_self_relations([_r("IL6", "TEXT:il6", "interleukin 6 receptor", "TEXT:il6r", "binds_to"),
                                   _r("TNF", "TEXT:tnf", "tumor necrosis factor", "TEXT:t", "same_as")])
    assert n == 1 and kept[0]["subject_name"] == "IL6"


def test_different_entities_are_kept():
    kept, n = drop_self_relations([_r("RTD-1", "TEXT:rtd-1", "TNF", "HGNC:11892", "downregulates"),
                                   _r("TNF", "TEXT:x", "tumor suppressor", "TEXT:y", "is_a")])
    assert n == 0 and len(kept) == 2
