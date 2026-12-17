"""聚合薄壳：吃 `{code: score}` 的入口。

加权是评分策略，属于引擎的知识——引擎外的调用方手里只有裸分（如人工改判后的），
需要这个入口，但**绝不允许它另写一份加权逻辑**。"""

import pytest

from src.contracts.scoring import FinalDecision, ScoreSource
from src.policies.aggregation import aggregate_final_decisions, aggregate_scores

_WEIGHTS = {"A1-1": 0.6, "A1-2": 0.4}


def _decision(point_id: str, score: int) -> FinalDecision:
    return FinalDecision(
        assessment_status="scored",
        evidence_gap=None,
        point_id=point_id,
        final_score=score,
        source=ScoreSource.CONSENSUS,
        unit_ids=[0],
        rationale="r",
    )


def test_shell_matches_aggregate_final_decisions_on_the_same_data() -> None:
    decisions = [_decision("A1-1", 4), _decision("A1-2", 2)]

    assert aggregate_scores({"A1-1": 4, "A1-2": 2}, _WEIGHTS) == aggregate_final_decisions(
        decisions, _WEIGHTS
    )


def test_missing_code_renormalizes_over_surviving_weights() -> None:
    """某观测点评价失败时不会有分数，剩余权重和不再是 1.0——不归一化
    会让 dim 分数凭空变低。这是既有行为，别破坏。"""
    assert aggregate_scores({"A1-1": 4}, _WEIGHTS) == 4.0


def test_teacher_override_flows_through_the_same_weights() -> None:
    # 教师把 A1-2 从 2 改成 4：0.6*4 + 0.4*4 = 4.0
    assert aggregate_scores({"A1-1": 4, "A1-2": 4}, _WEIGHTS) == 4.0


def test_empty_scores_raises() -> None:
    with pytest.raises(ValueError, match="scores 不能为空"):
        aggregate_scores({}, _WEIGHTS)


def test_unknown_code_raises_rather_than_scoring_it_as_zero() -> None:
    """量规与分数对不上是配置错，不该静默按 0 权重算过去。"""
    with pytest.raises(KeyError):
        aggregate_scores({"A9-9": 4}, _WEIGHTS)
