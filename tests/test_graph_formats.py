"""The paper's graph is drawn from whichever format the run was written in: Neo4j CSVs, or MeTTa files alone."""
from tools.visualize_graph import build_graph_data

FACT = "(binds_to (protein UniProtKB_P1) (protein UniProtKB_P2))"


def _metta(run):
    d = run / "metta" / "protein"
    d.mkdir(parents=True)
    (d / "nodes_protein.metta").write_text(
        '(protein UniProtKB_P1)\n(name (protein UniProtKB_P1) "TREM2")\n'
        '(evidence (protein UniProtKB_P1) "binds (an unbalanced bracket")\n'
        '(protein UniProtKB_P2)\n(name (protein UniProtKB_P2) APOE)\n')
    (d / "edges_protein_binds_to_protein.metta").write_text(
        f'{FACT}\n(negated {FACT} False)\n(strength {FACT} 0.8400)\n(source {FACT} PMC1)\n'
        f'(section {FACT} results)\n(reasoning {FACT} "TREM2 binds APOE (Fig. 2")\n')


def _neo4j(run):
    d = run / "neo4j" / "protein"
    d.mkdir(parents=True)
    (d / "nodes_protein.csv").write_text("id|name|entity_type\nUniProtKB:P1|TREM2|PROTEIN\nUniProtKB:P2|APOE|PROTEIN\n")
    (d / "edges_binds_to.csv").write_text(
        "source_id|source_name|target_id|target_name|relation|confidence|negated|source_paper|section\n"
        "UniProtKB:P1|TREM2|UniProtKB:P2|APOE|binds_to|0.84|false|PMC1|results\n")


def _edges(run):
    nodes, edges = build_graph_data([run / "neo4j"])
    return {(e["source_name"], e["relation"], e["target_name"], e["confidence"], e["_paper"], e["section"]) for e in edges}


def test_metta_only_and_neo4j_only_runs_draw_the_same_graph(tmp_path):
    metta_run, neo4j_run = tmp_path / "m", tmp_path / "n"
    _metta(metta_run)
    _neo4j(neo4j_run)
    expected = {("TREM2", "binds_to", "APOE", 0.84, "PMC1", "results")}
    assert _edges(metta_run) == expected                                 # brackets inside quotes don't break reading
    assert _edges(neo4j_run) == expected


def test_a_run_with_both_formats_draws_from_the_csvs(tmp_path):
    _metta(tmp_path)
    _neo4j(tmp_path)
    nodes, edges = build_graph_data([tmp_path / "neo4j"])
    assert len(edges) == 1 and edges[0]["source_id"] == "UniProtKB:P1"  # the CSV's ID form: one graph, not two
