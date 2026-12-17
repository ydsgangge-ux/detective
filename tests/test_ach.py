from engine.qc.ach import compute_ach_stats, merge_evaluator_cells


def _cells():
    return [
        {"evidence_id": "ev_1", "hypothesis_id": "hyp_1", "rating": "CC", "rated_by": ["a"]},
        {"evidence_id": "ev_1", "hypothesis_id": "hyp_2", "rating": "I", "rated_by": ["a"]},
        {"evidence_id": "ev_2", "hypothesis_id": "hyp_1", "rating": "N", "rated_by": ["a"]},
        {"evidence_id": "ev_2", "hypothesis_id": "hyp_2", "rating": "N", "rated_by": ["a"]},
        {"evidence_id": "ev_1", "hypothesis_id": "hyp_1", "rating": "I", "rated_by": ["b"]},
    ]


def test_leading_hypothesis_has_minimum_refutation_score():
    evidence = [
        {"id": "ev_1", "source_id": "src_1", "credibility": 1},
        {"id": "ev_2", "source_id": "src_2", "credibility": 3},
    ]
    hypotheses = [{"id": "hyp_1", "title": "H1"}, {"id": "hyp_2", "title": "H2"}]
    sources = [
        {"id": "src_1", "reliability_grade": "A"},
        {"id": "src_2", "reliability_grade": "A"},
    ]
    stats = compute_ach_stats(_cells(), evidence, hypotheses, sources)
    assert stats["leading_hypothesis_id"] == "hyp_1"
    assert stats["hypotheses"]["hyp_2"]["refutation_score"] > 0
    assert stats["diagnosticity"]["ev_1"]["grade"] == "high"
    assert stats["diagnosticity"]["ev_2"]["grade"] == "low"
    assert stats["method"] == "min_refutation_on_diagnostic_evidence"


def test_disagreement_is_preserved_not_averaged():
    merged = merge_evaluator_cells(_cells())
    assert merged[0]["disagreement"] is True
    assert set(merged[0]["alternative_ratings"]) == {"CC", "I"}
    assert merged[0]["rated_by"] == ["a", "b"]
