"""A gene written with a mutant or allele qualifier is looked up as the gene."""
from src.postextraction import entity_normalization as en


def _fake(monkeypatch, genes):
    calls = []

    def norm(text, entity_type, existing_id=None, species="", context=""):
        calls.append(text)
        cid = genes.get(text, "")
        return {"canonical_id": cid or f"TEXT:{text}", "canonical_name": text, "id_source": "test",
                "needs_review": not cid}
    monkeypatch.setattr(en, "normalize_entity", norm)
    monkeypatch.setattr(en, "_local_taxon", lambda s: "6239" if s and s != "-" else None)
    return calls


def test_mutant_and_allele_names_resolve_to_the_gene(monkeypatch):
    _fake(monkeypatch, {"age-1": "ENSEMBL:WBGene00000090", "daf-2": "ENSEMBL:WBGene00000898"})
    for name, sym in (("age-1 mutants", "age-1"), ("age-1(hx546)", "age-1"), ("daf-2-(e1370)", "daf-2")):
        assert en._gene_behind(name, "GENOTYPE", "Caenorhabditis elegans", "")[0] == sym


def test_no_gene_no_organism_or_other_type_is_left(monkeypatch):
    calls = _fake(monkeypatch, {"age-1": "ENSEMBL:WBGene00000090"})
    assert en._gene_behind("m333", "GENOMIC_VARIANT", "Caenorhabditis elegans", "") is None   # the whole name
    assert en._gene_behind("age-1 mutants", "GENOTYPE", "", "") is None                       # no organism
    assert en._gene_behind("age-1 mutants", "PHENOTYPE", "Caenorhabditis elegans", "") is None
    assert en._gene_behind("IL6 knockout mice", "GENOTYPE", "Mus musculus", "") is None       # IL6 not a gene here
    assert calls == ["IL6"]
