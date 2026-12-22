"""Entity names without the extra words of their text span."""
import pytest

from src.postextraction import name_trim as N


def _model_or_skip():
    try:
        N._nlp()
    except Exception:
        pytest.skip("spaCy model en_core_sci_lg not installed")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    N._clean.cache_clear()
    monkeypatch.setattr(N, "_LLM", False)


def test_symbols_at_the_ends_go():
    assert N.clean_name("CLEC7A ≥") == "CLEC7A" and N.clean_name("≤ IL6") == "IL6"
    assert N.clean_name("CD4+") == "CD4+" and N.clean_name("(R)-ketamine") == "(R)-ketamine"


@pytest.mark.parametrize("span,name", [
    ("gene a is", "gene"),
    ("the IL-6", "IL-6"),
    ("TNF-α levels were", "TNF-α levels"),
    ("HDL cholesterol in", "HDL cholesterol"),
])
def test_extra_words_removed(span, name):
    _model_or_skip()
    assert N.clean_name(span) == name


@pytest.mark.parametrize("name", ["amyotrophic lateral sclerosis", "accelerated aging", "gut microbial diversity",
                                  "T Lymphocyte 2 (CD4+)", "glycoprotein NMB (GPNMB)", "activated T cells", "TNF signaling pathway", "DNA binding", "vitamin A",
                                  "IL6 receptor", "ERK1/2", "type 2 diabetes", "protein kinase C"])
def test_real_names_kept(name):
    _model_or_skip()
    assert N.clean_name(name) == name


def test_verb_shaped_names_go_to_the_llm(monkeypatch):
    _model_or_skip()
    monkeypatch.setattr(N, "_LLM", True)
    monkeypatch.setattr("src.llm_client.call_llm", lambda *a, **k: '{"name": "TACE/ ADAM17"}')
    assert N.clean_name("reversibly inhibiting TACE/ ADAM17") == "TACE/ ADAM17"
    N._clean.cache_clear()
    monkeypatch.setattr(N, "_LLM", False)                                    # no LLM: left as it is
    assert N.clean_name("reversibly inhibiting TACE/ ADAM17") == "reversibly inhibiting TACE/ ADAM17"


def test_llm_answer_must_come_from_the_span(monkeypatch):
    _model_or_skip()
    monkeypatch.setattr(N, "_LLM", True)
    monkeypatch.setattr("src.llm_client.call_llm", lambda *a, **k: '{"name": "astrocytes"}')
    assert N.clean_name("expressed in astrocytes", "SPI1 was expressed in astrocytes.") == "astrocytes"
    N._clean.cache_clear()
    monkeypatch.setattr("src.llm_client.call_llm", lambda *a, **k: '{"name": "glial cells"}')   # not in the span
    assert N.clean_name("expressed in astrocytes") == "expressed in astrocytes"


def test_noun_with_qualifier_clause_is_kept(monkeypatch):
    _model_or_skip()
    monkeypatch.setattr(N, "_LLM", True)
    monkeypatch.setattr("src.llm_client.call_llm", lambda *a, **k: '{"name": "GAD67"}')
    assert N.clean_name("neurons that express GAD67") == "neurons that express GAD67"


def test_off_switch(monkeypatch):
    monkeypatch.setattr(N, "ENABLED", False)
    assert N.clean_name("gene a is") == "gene a is"


def test_mistagged_noun_and_closing_quote_kept():
    _model_or_skip()
    assert N.clean_name("urolithin A") == "urolithin A"
    assert N.clean_name("transcripts of “longevity genes”") == "transcripts of “longevity genes”"
    assert N.clean_name("schizophrenia,") == "schizophrenia"
    assert N.clean_name("Clostridioides difﬁcile") == "Clostridioides difﬁcile"
    assert N.clean_name("KRAS Signaling Up") == "KRAS Signaling Up"


def test_shorter_name_guard():
    _model_or_skip()
    assert N.shorter_name("Lamin B1 intensity", "Lamin B1") and N.shorter_name("gene a is", "gene")
    assert not N.shorter_name("cellular senescence", "Cellular senescence")
    assert not N.shorter_name("circular RNAs", "circular RNA")
    assert not N.shorter_name("progressively fail over time", "fail")
    assert N.shorter_name("telomere syndromes115", "telomere syndromes")
    assert N.shorter_name("OPEN ACCESS 4428 rs77972827", "rs77972827")
