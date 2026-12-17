"""加权聚合策略与裸分薄壳测试。"""

import pytest

from src.contracts.scoring import FinalDecision, ScoreSource
from src.policies.aggregation import aggregate_final_decisions, aggregate_scores


def _decision(
    point_id: str, score_val: int, source: ScoreSource = ScoreSource.CONSENSUS
) -> FinalDecision:
    return FinalDecision(
        assessment_status="scored",
        evidence_gap=None,
        point_id=point_id,
        final_score=score_val,
        source=source,
        agreement="disagreed" if source == ScoreSource.ADJUDICATED else "identical",
        unit_ids=[0],
        rationale="定分理由",
    )


def test_aggregate_uses_observation_point_weights() -> None:
    decisions = [_decision("f2_1", 3), _decision("f2_2", 4)]
    assert aggregate_final_decisions(decisions, {"f2_1": 0.4, "f2_2": 0.6}) == pytest.approx(3.6)


def test_aggregate_equal_weights_is_arithmetic_mean() -> None:
    decisions = [_decision("A4-1", 3), _decision("A4-2", 4), _decision("A4-3", 5)]
    weights = {"A4-1": 1 / 3, "A4-2": 1 / 3, "A4-3": 1 / 3}
    assert aggregate_final_decisions(decisions, weights) == pytest.approx(4.0)


def test_aggregate_renormalizes_when_observation_points_are_missing() -> None:
    weights = {"d3_1": 0.25, "d3_2": 0.25, "d3_3": 0.3, "d3_4": 0.2}
    decisions = [_decision("d3_1", 2), _decision("d3_3", 4)]
    assert aggregate_final_decisions(decisions, weights) == pytest.approx(1.7 / 0.55)


def test_aggregate_single_surviving_observation_point_equals_its_score() -> None:
    assert aggregate_final_decisions(
        [_decision("f2_2", 5)], {"f2_1": 0.4, "f2_2": 0.6}
    ) == pytest.approx(5.0)


def test_aggregate_treats_consensus_and_adjudicated_the_same() -> None:
    decisions = [
        _decision("A4-1", 2, ScoreSource.CONSENSUS),
        _decision("A4-2", 4, ScoreSource.ADJUDICATED),
    ]
    assert aggregate_final_decisions(decisions, {"A4-1": 0.5, "A4-2": 0.5}) == pytest.approx(3.0)


def test_aggregate_empty_and_unknown_code() -> None:
    assert aggregate_final_decisions([], {"A4-1": 1.0}) is None
    with pytest.raises(KeyError):
        aggregate_final_decisions([_decision("A4-9", 3)], {"A4-1": 1.0})


def test_aggregate_scores_shell_matches_and_validates() -> None:
    weights = {"A1-1": 0.6, "A1-2": 0.4}
    decisions = [_decision("A1-1", 4), _decision("A1-2", 2)]
    assert aggregate_scores({"A1-1": 4, "A1-2": 2}, weights) == aggregate_final_decisions(
        decisions, weights
    )
    assert aggregate_scores({"A1-1": 4}, weights) == 4.0
    with pytest.raises(ValueError, match="scores 不能为空"):
        aggregate_scores({}, weights)
    with pytest.raises(KeyError):
        aggregate_scores({"A9-9": 4}, weights)
