import pytest
from pydantic import ValidationError

from src.contracts.scoring import FinalDecision, PointScore, RaterChainResult, ScoreSource


def _point_score(confidence: float = 0.9) -> PointScore:
    return PointScore(
        score=3,
        supporting_unit_ids=[1, 2],
        rationale="unit 1 与 2 显示清晰的因果链",
        confidence=confidence,
    )


def test_point_score_constructs_with_valid_fields() -> None:
    ps = _point_score()
    assert ps.score == 3
    assert ps.supporting_unit_ids == [1, 2]
    assert ps.confidence == 0.9


def test_point_score_is_immutable() -> None:
    ps = _point_score()
    with pytest.raises(ValidationError):
        ps.confidence = 0.5  # type: ignore[misc]


def test_point_score_rejects_out_of_range_confidence() -> None:
    with pytest.raises(ValidationError, match="confidence"):
        _point_score(confidence=1.5)


def test_rater_chain_result_constructs_with_valid_fields() -> None:
    chain = RaterChainResult(
        rater_id="rater_1",
        point_id="A4-1",
        selected_unit_ids=[1, 2, 3],
        evidence_unit_ids=[1, 2],
        score=_point_score(),
    )
    assert chain.rater_id == "rater_1"
    assert chain.selected_unit_ids == [1, 2, 3]
    assert chain.score.supporting_unit_ids == [1, 2]


def test_rater_chain_result_flattens_and_round_trips() -> None:
    chain = RaterChainResult(
        rater_id="rater_1",
        point_id="A4-1",
        selected_unit_ids=[1, 2, 3],
        evidence_unit_ids=[1, 2],
        score=_point_score(),
    )
    dumped = chain.model_dump(mode="json")
    assert dumped["point_id"] == "A4-1"
    assert dumped["score"] == 3
    assert dumped["supporting_unit_ids"] == [1, 2]
    assert RaterChainResult.model_validate(dumped) == chain


def test_rater_chain_result_is_immutable() -> None:
    chain = RaterChainResult(
        rater_id="rater_1",
        point_id="A4-1",
        selected_unit_ids=[1],
        evidence_unit_ids=[1],
        score=_point_score(),
    )
    with pytest.raises(ValidationError):
        chain.rater_id = "rater_2"  # type: ignore[misc]


def test_final_decision_constructs_with_valid_fields() -> None:
    decision = FinalDecision(
        point_id="A4-1",
        final_score=3,
        source=ScoreSource.CONSENSUS,
        unit_ids=[1, 2],
        rationale="定分理由",
    )
    assert decision.source is ScoreSource.CONSENSUS
    assert decision.implicit is False
    assert decision.unit_ids == [1, 2]
    assert decision.model_dump(mode="json")["source"] == "consensus"


def test_final_decision_is_immutable() -> None:
    decision = FinalDecision(
        point_id="A4-1",
        final_score=3,
        source=ScoreSource.ADJUDICATED,
        unit_ids=[1],
        rationale="定分理由",
    )
    with pytest.raises(ValidationError):
        decision.source = ScoreSource.CONSENSUS  # type: ignore[misc]
