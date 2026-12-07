"""PLN over papers: entities by ID, truth values from the pipeline, question forms, and inference both ways."""
import json
import importlib.util
import sqlite3

import pytest

from pln.bridge.metta_adapter import MeTTaAdapter
from pln.query.nl_to_pln import plan_query, question_forms, suggest_questions

needs_petta = pytest.mark.skipif(importlib.util.find_spec("pettachainer") is None, reason="PeTTaChainer not installed")


def _paper(root, name, doc, facts, nodes, meta=None):
    """A run folder like Layer 8 writes: MeTTa edges and nodes, and Neo4j edge CSVs with each fact's score.
    meta: information lines given for every fact (species, evidence_kind …)."""
    run = root / name
    (run / "metta" / "disease").mkdir(parents=True)
    (run / "neo4j" / "disease").mkdir(parents=True)
    edges, rows = [], ["source_id|target_id|relation|confidence|negated"]
    for rel, s, o, score, *neg in facts:                   # a fifth item True: a negative finding
        t = f"({rel} (disease {s}) (disease {o}))"
        edges += [t, f"(negated {t} {bool(neg and neg[0])})", f"(strength {t} {score})", f"(source {t} {doc})"]
        edges += [f'({k} {t} "{v}")' for k, v in (meta or {}).items()]
        rows.append(f"{s.replace('_', ':', 1)}|{o.replace('_', ':', 1)}|{rel}|{score}|{str(bool(neg and neg[0])).lower()}")
    (run / "metta" / "disease" / f"edges_disease_{facts[0][0]}_disease.metta").write_text("\n".join(edges) + "\n")
    (run / "neo4j" / "disease" / f"edges_{facts[0][0]}.csv").write_text("\n".join(rows) + "\n")
    (run / "metta" / "disease" / "nodes_disease.metta").write_text("\n".join(
        f'(name (disease {i}) "{label}")\n(synonyms (disease {i}) "{syn}")' for i, label, syn in nodes) + "\n")
    return run


@pytest.fixture
def papers(tmp_path):
    p1 = _paper(tmp_path, "2026-01-01_00-00-00_P1", "P1", [("part_of", "MESH_D1", "MESH_D2", 0.9)],
                [("MESH_D1", "Hypertension", "High blood pressure"), ("MESH_D2", "Heart disease", "Cardiac disease")])
    p2 = _paper(tmp_path, "2026-01-02_00-00-00_P2", "P2", [("part_of", "MESH_D2", "MESH_D3", 0.8)],
                [("MESH_D2", "Heart diseases", ""), ("MESH_D3", "Heart failure", "")])
    return p1, p2


def test_same_id_is_one_entity_across_papers(papers):
    ad = MeTTaAdapter()
    atoms = ad.load_run_dir(papers[0]) + ad.load_run_dir(papers[1])
    assert "mesh_d2" in atoms[0] and "mesh_d2" in atoms[1]          # 'Heart disease' and 'Heart diseases'
    assert set(ad.entities) == {"mesh_d1", "mesh_d2", "mesh_d3"}


def test_strength_comes_from_the_pipeline_score(papers):
    ad = MeTTaAdapter()
    atom = ad.load_run_dir(papers[0])[0]                                 # the (strength …) line Layer 8 writes
    assert atom.endswith("(STV 0.900 0.500))")


def test_store_evidence_confidence_is_read(tmp_path):
    db = tmp_path / "s.db"
    c = sqlite3.connect(db)
    c.execute("create table triples (relation, subject_id, object_id, confidence, source_papers, evidence_confidence, "
              "flagged_for_review default 0, negated default 0)")
    c.execute("insert into triples values ('causes', 'MESH:D1', 'MESH:D2', 0.9, '[\"P1\",\"P2\"]', 0.6667, 0, 0)")
    c.commit()
    assert MeTTaAdapter().db_truth(db) == {("causes", "mesh_d1", "mesh_d2", False): (0.9, 0.6667)}


def test_malformed_predicates_are_skipped(tmp_path):
    f = tmp_path / "edges_x.metta"
    f.write_text("(: odd (Causes a b) (STV 1 1))\n(causes (disease A) (disease B))\n")
    atoms = MeTTaAdapter()._parse_file(f)
    assert len(atoms) == 1 and "(Causes a b)" in atoms[0]


def test_question_forms_come_from_relation_words():
    assert question_forms("Causes") == ("What does {s} cause?", "What causes {o}?")
    fwd, back = question_forms("BindsTo")
    assert fwd == "What does {s} bind to?" and back == "What binds to {o}?"


def test_misspelled_or_inflected_relation_words_still_match():
    names = {"chebi_26708": {"sodium"}, "mesh_d001794": {"blood pressure"}}
    for q in ("what does sodium regulates ?", "what does sodium regualtes", "What does sodium regulate?"):
        query, _, notes = plan_query(q, names, ["Regulates", "Inhibits"])
        assert query == "(: $prf (Regulates chebi_26708 $target) $tv)", (q, notes)
    assert plan_query("what does sodium xyz", names, ["Regulates"])[0] is None   # nothing close: no guess


def test_relation_words_and_no_relation_questions():
    names = {"mesh_d1": {"experimental arthritis"}}
    q, _, _ = plan_query("what does Experimental arthritis has decreased amount ?", names, ["HasDecreasedAmount"])
    assert q == "(: $prf (HasDecreasedAmount mesh_d1 $target) $tv)"           # the relation's own words
    q, f, notes = plan_query("what does Experimental arthritis ?", names, ["HasDecreasedAmount", "Regulates"])
    assert q == "(: $prf (ALL_RELATIONS mesh_d1 $target) $tv)" and f["all_relations"] == ["HasDecreasedAmount", "Regulates"]


def test_names_and_synonyms_resolve_to_the_entity():
    names = {"mesh_d1": {"Hypertension", "high blood pressure"}, "mesh_d2": {"Heart disease"}}
    q, _, _ = plan_query("What does high blood pressure cause?", names, ["Causes"])
    assert q == "(: $prf (Causes mesh_d1 $target) $tv)"
    q, filters, _ = plan_query("What causes heart?", {**names, "mesh_d3": {"Heart failure"}}, ["Causes"])
    assert q == "(: $prf (Causes $source $object) $tv)" and filters == {"object": {"mesh_d2", "mesh_d3"}}


def test_suggestions_are_real_questions_from_facts():
    out = suggest_questions([("Causes", "mesh_d1", "mesh_d2")], {"mesh_d1": {"Hypertension"}}, limit=3)
    assert out["questions"][0]["question"] == "What does Hypertension cause?"


@needs_petta
def test_inference_both_ways_across_papers(papers, monkeypatch):
    monkeypatch.setenv("ENABLE_PLN", "true")
    from pln import PLNModule
    pln = PLNModule.from_env()
    for p in papers:
        pln.load_paper(run_dir=p)

    forward = pln.inferred()                                        # forward: everything the rules imply
    chained = [a for a in forward if "(PartOf mesh_d1 mesh_d3)" in a]  # part_of is transitive (RO), a schema rule
    assert chained
    s, c = (float(x) for x in chained[0].rsplit("(STV", 1)[1].rstrip(")").split())
    assert (s, c) != (0.5, 0.5)                                     # computed by PeTTaChainer from the premises

    result = pln.ask("What is hypertension part of?")               # backward: proved for the question
    inferred = [a for a in result.answers if a["inferred"] and a["object"] == "mesh_d3"]
    assert inferred
    assert set(inferred[0]["papers"]) == {p.name for p in papers}
    assert any(v["question"] == "What is hypertension part of?" for v in pln.backward_found().values())
    assert sum("(PartOf mesh_d1 mesh_d3)" in a for a in pln.inferred()) == 1   # found both ways: listed once
    assert pln.rule_counts()["schema"] > 0
    json.dumps(result.trace)                                        # the answer is saved and sent as JSON
    only_by_rule = pln.ask("What does hypertension overlap?")      # Overlaps is in no fact, only a rule's conclusion
    assert any(a["inferred"] for a in only_by_rule.answers)


def test_negative_findings_load_as_facts_and_metadata_is_read(tmp_path):
    f = tmp_path / "edges_x.metta"
    t1, t2 = "(causes (disease A) (disease B))", "(causes (disease A) (disease C))"
    f.write_text(f"{t1}\n(negated {t1} False)\n(paper_url {t1} https://example.org/p1)\n"
                 f"{t2}\n(negated {t2} True)\n")
    ad = MeTTaAdapter()
    atoms = ad._parse_file(f)
    assert len(atoms) == 2                                          # "A does not cause C" is evidence too
    assert "(Causes a c) (STV 0.000" in atoms[1] and ad.polarity["causes_a_c"] == {"-"}
    assert ad._parse_file_meta(f)["causes_a_b"]["paper_url"] == "https://example.org/p1"
    assert ad._parse_file_meta(f)["causes_a_c"]["negated"] is True


@needs_petta
def test_negative_findings_answer_and_revise_but_start_no_inference(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_PLN", "true")
    from pln import PLNModule
    nodes = [("MESH_D1", "Hypertension", ""), ("MESH_D2", "Heart disease", ""), ("MESH_D3", "Heart failure", ""),
             ("MESH_D4", "Stroke", "")]
    p1 = _paper(tmp_path, "2026-01-01_00-00-00_P1", "P1", [("part_of", "MESH_D1", "MESH_D2", 0.9),
                                                            ("causes", "MESH_D1", "MESH_D4", 0.9)], nodes)
    p2 = _paper(tmp_path, "2026-01-02_00-00-00_P2", "P2", [("part_of", "MESH_D2", "MESH_D3", 0.9, True)], nodes)
    p3 = _paper(tmp_path, "2026-01-03_00-00-00_P3", "P3", [("causes", "MESH_D1", "MESH_D4", 0.9, True)], nodes)
    pln = PLNModule.from_env()
    for p in (p1, p2, p3):
        pln.load_paper(run_dir=p, staging_db=None)

    neg = pln.ask("What is heart disease part of?").answers           # the negative finding answers
    assert neg and neg[0]["negated"] and neg[0]["strength"] < 0.2
    chained = [a for a in pln.ask("What is hypertension part of?").answers if a["object"] == "mesh_d3"]
    assert not chained                                               # no inference through "D2 is not part of D3"
    mixed = pln.ask("What does hypertension cause?").answers           # P1 says yes, P3 says no
    assert mixed and mixed[0]["contested"] and 0.3 < mixed[0]["strength"] < 0.7
    assert not any("mesh_d3" in a for a in pln.inferred() if "PartOf mesh_d1" in a)


def test_organisms_are_compatible_within_a_lineage(monkeypatch):
    import pln.scope as scope
    taxa = {"homo sapiens": ("9606", frozenset({"9606", "40674"})), "rattus norvegicus": ("10116", frozenset({"10116", "40674"})),
            "mammalia": ("40674", frozenset({"40674"}))}
    monkeypatch.setattr(scope, "_taxon", lambda s: taxa.get(s.lower(), ("", frozenset())))
    scope.species_compatible.cache_clear()
    assert not scope.species_compatible("Homo sapiens", "Rattus norvegicus")
    assert scope.species_compatible("Mammalia", "Homo sapiens")              # broader with narrower
    assert scope.species_compatible("Homo sapiens", "")                       # not stated
    assert scope.species_compatible("Homo sapiens", "some unknown name")      # not resolvable: no conflict
    scope.species_compatible.cache_clear()


def test_predicted_and_cited_facts_count_as_less_evidence(tmp_path):
    f = tmp_path / "edges_x.metta"
    t1, t2, t3 = "(causes (disease A) (disease B))", "(causes (disease A) (disease C))", "(causes (disease A) (disease D))"
    f.write_text(f"{t1}\n(evidence_kind {t1} measured)\n(evidence_source {t1} study)\n"
                 f"{t2}\n(evidence_kind {t2} predicted)\n{t3}\n(evidence_kind {t3} predicted)\n(evidence_source {t3} cited)\n")
    atoms = MeTTaAdapter(weights={"predicted": 0.5, "cited": 0.5})._parse_file(f)
    conf = [float(a.rsplit(" ", 1)[1].rstrip(")")) for a in atoms]
    assert conf[0] == 0.5 and conf[1] < conf[0] and conf[2] < conf[1]       # strength (the score) is unchanged
    assert all("(STV 0.500" in a for a in atoms)


@needs_petta
def test_rules_do_not_chain_facts_from_different_organisms(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_PLN", "true")
    from pln import PLNModule
    nodes = [("MESH_D1", "Hypertension", ""), ("MESH_D2", "Heart disease", ""), ("MESH_D3", "Heart failure", ""),
             ("MESH_D4", "Stroke", "")]
    rat = _paper(tmp_path, "2026-01-01_00-00-00_P1", "P1", [("part_of", "MESH_D1", "MESH_D2", 0.9)], nodes,
                 {"species": "Rattus norvegicus"})
    human = _paper(tmp_path, "2026-01-02_00-00-00_P2", "P2", [("part_of", "MESH_D2", "MESH_D3", 0.9)], nodes,
                   {"species": "Homo sapiens"})
    unstated = _paper(tmp_path, "2026-01-03_00-00-00_P3", "P3", [("part_of", "MESH_D2", "MESH_D4", 0.9)], nodes)
    pln = PLNModule.from_env()
    for p in (rat, human, unstated):
        pln.load_paper(run_dir=p, staging_db=None)
    pln._forward.compatible = lambda a, b: a == b                         # no taxonomy lookups in the test

    inferred = pln.inferred()
    assert not any("(PartOf mesh_d1 mesh_d3)" in a for a in inferred)    # rat fact + human fact: no chain
    assert any("(PartOf mesh_d1 mesh_d4)" in a for a in inferred)        # no organism stated: chains
    answers = pln.ask("What is hypertension part of?").answers
    assert not any(a["inferred"] and a["object"] == "mesh_d3" for a in answers)
    stated = next(a for a in answers if a["object"] == "mesh_d2")
    assert stated["species"] == ["Rattus norvegicus"]



def test_schema_rules_come_from_the_schema():
    from pln.rules.schema_rules import schema_rules
    rules = {r["name"]: r for r in schema_rules({"BindsTo", "PartOf", "InteractsWith"})}
    assert "schema_isa_binds_to_interacts_with" in rules                # Biolink: binds to is a kind of interacts with
    assert "schema_transitive_part_of" in rules                         # RO: part of is transitive
    assert "schema_symmetric_interacts_with" in rules                   # Biolink: interacts with is symmetric
    assert not any("causes" in n for n in rules)                        # no fact uses it: no rule
    assert all(r["stv"] == "(STV 1.0 1.0)" for r in rules.values())


def test_rules_are_learned_from_repeated_patterns():
    from pln.rules.mined_rules import mine_rules
    facts = [("ExpressedIn", f"g{i}", f"t{i}") for i in range(60)]     # unrelated background, as in a real graph
    for i in range(10):                                                 # inhibits a cause → treats, in 9 of 10 cases
        facts += [("Inhibits", f"d{i}", f"p{i}"), ("Causes", f"p{i}", f"x{i}")]
        if i < 9:
            facts.append(("Treats", f"d{i}", f"x{i}"))
    rules = {r["name"]: r for r in mine_rules(facts, min_support=2)}
    # PCA: d9 treats nothing known, so its case is unknown, not a miss → 9 of 9
    assert rules["mined_Inhibits_Causes_Treats"]["stv"] == "(STV 1.0000 0.9000)"
    assert not any(r.startswith("mined_Treats") for r in rules)         # nothing seen often enough
    facts.append(("Treats", "d9", "y9"))                                # d9 is known to treat something else
    rules = {r["name"]: r for r in mine_rules(facts, min_support=2)}
    assert rules["mined_Inhibits_Causes_Treats"]["stv"] == "(STV 0.9000 0.9091)"   # now a miss → 9 of 10


@needs_petta
def test_new_facts_rederive_only_what_they_affect(papers, tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_PLN", "true")
    from pln import PLNModule
    pln = PLNModule.from_env()
    for p in papers:
        pln.load_paper(run_dir=p)
    pln.inferred()
    assert "PartOf" in pln._forward.last_derived
    other = _paper(tmp_path, "2026-01-03_00-00-00_P3", "P3", [("expressed_in", "HGNC_1", "UBERON_2", 0.9)],
                   [("HGNC_1", "Gene one", ""), ("UBERON_2", "Liver", "")])
    pln.load_paper(run_dir=other)
    pln.inferred()
    assert "PartOf" not in pln._forward.last_derived                     # untouched by an unrelated relation
    assert any("(PartOf mesh_d1 mesh_d3)" in a for a in pln.inferred())  # earlier results kept


def test_ro_property_chains_become_schema_rules(monkeypatch):
    import src.schema.biolink_generated as schema
    from pln.rules.schema_rules import schema_rules
    monkeypatch.setattr(schema, "CHAINS", [("expressed_in", "part_of", "expressed_in")])
    rules = {r["name"]: r for r in schema_rules({"ExpressedIn", "PartOf"})}
    chain = rules["schema_chain_expressed_in_part_of_expressed_in"]
    assert chain["text"] == "(Implication (And (ExpressedIn $a $b) (PartOf $b $c)) (ExpressedIn $a $c))"
    assert chain["stv"] == "(STV 1.0 1.0)"                               # true by RO's definition
    assert not any(n.startswith("schema_chain") for n in {r["name"] for r in schema_rules({"PartOf"})})


def test_inferred_triples_must_fit_the_relations_domain_and_range():
    from pln.scope import types_fit
    from pln.chaining.forward_chainer import ForwardChainer
    from pln.config import PLNConfig
    assert types_fit("expressed_in", "gene", "tissue")
    assert not types_fit("expressed_in", "disease", "tissue")            # a disease is not a gene or gene product
    assert types_fit("expressed_in", "", "tissue")                       # unknown type: no conflict
    fc = ForwardChainer(PLNConfig())
    fc.type_fits, fc.entity_type = types_fit, {"d1": "disease", "g1": "gene", "t1": "tissue"}.get
    assert fc.wrong_types("ExpressedIn", "d1", "t1") and not fc.wrong_types("ExpressedIn", "g1", "t1")


def test_a_fact_restated_by_one_is_a_step_is_not_a_new_inferred_triple():
    from pln.chaining.forward_chainer import ForwardChainer
    from pln.config import PLNConfig
    fc = ForwardChainer(PLNConfig())
    fc._facts["binds_to_a_b"] = "(: binds_to_a_b (BindsTo a b) (STV 0.900 0.500))"
    fc._rule_info["schema_isa_binds_to_interacts_with"] = {"conclusion": "InteractsWith"}
    restated = "(by schema_isa_binds_to_interacts_with binds_to_a_b)"
    assert fc.relabel(restated)                                          # BindsTo(a,b) ⇒ InteractsWith(a,b): not listed
    assert fc.premise_label(restated) == "a —[InteractsWith]→ b (stv 0.90 0.50)"   # shown right inside a chain
    assert not fc.relabel("(by schema_symmetric_interacts_with (by schema_isa_binds_to_interacts_with binds_to_a_b))")
    assert not fc.relabel("(by schema_transitive_part_of (conjunction p1 p2))")
