from src import pipeline_checkpoint as P


def test_long_paper_names_are_not_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "_CHECKPOINT_ROOT", tmp_path)
    doc = "Conceptual Breakthroughs in The Evolutionary Biology of Aging-ed7cf52e"
    assert P.checkpoint_name(doc) == doc and P._ckpt_dir(doc).name == doc


def test_too_long_names_stay_unique():
    a, b = "x" * 300 + "-1", "x" * 300 + "-2"
    assert P.checkpoint_name(a) != P.checkpoint_name(b)
    assert len(P.checkpoint_name(a).encode()) <= 200
    assert P.checkpoint_name("PMC:1/2") == "PMC_1_2"
