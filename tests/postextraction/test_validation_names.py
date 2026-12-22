from src.postextraction import semantic_validation as V


def test_validator_name_without_extra_words_is_used():
    rec = {"subject_name": "gene a is", "object_name": "IL-6"}
    out = V._apply_verdict(rec, {"verdict": "VALID", "subject_name": "gene", "object_name": "IL-6"})
    assert out["subject_name"] == "gene" and out["subject_span"] == "gene a is"
    assert out["object_name"] == "IL-6" and "object_span" not in out


def test_validator_cannot_add_or_replace_words():
    rec = {"subject_name": "TP53", "object_name": "aging"}
    out = V._apply_verdict(rec, {"verdict": "VALID", "subject_name": "tumor protein p53",
                                 "object_name": "accelerated aging"})
    assert out["subject_name"] == "TP53" and out["object_name"] == "aging"


def test_prompts_ask_for_names():
    single = V._build_validator_prompt({"relation": "inhibits"}, "text")[1]["content"]
    batch = V._build_batch_prompt([({"relation": "inhibits"}, "text")])[1]["content"]
    assert '"subject_name"' in single and '"subject_name"' in batch
