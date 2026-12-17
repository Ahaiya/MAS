import pytest
from pydantic import ValidationError

from src.contracts.scoring import PointScore, RaterChainResult


def decision(**patch: object) -> PointScore:
    return PointScore.model_validate(
        {
            "assessment_status": "scored",
            "proposed_score": 3,
            "supporting_unit_ids": [1],
            "rationale": "有原文支持",
            "evidence_gap": None,
            **patch,
        }
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"confidence": 0.7},
        {"proposed_score": True},
        {"proposed_score": "3"},
        {"proposed_score": 3.5},
        {"proposed_score": None},
        {"supporting_unit_ids": []},
        {"supporting_unit_ids": [1, 1]},
        {"rationale": " "},
        {"evidence_gap": "缺口"},
        {"assessment_status": "insufficient_evidence"},
    ],
)
def test_invalid_assessment_is_rejected(patch: dict) -> None:
    with pytest.raises(ValidationError):
        decision(**patch)


def test_insufficient_evidence_allows_partial_or_empty_citations() -> None:
    for ids in ([], [1]):
        value = decision(
            assessment_status="insufficient_evidence",
            proposed_score=None,
            supporting_unit_ids=ids,
            evidence_gap="缺少后续验证",
        )
        assert value.proposed_score is None


def test_nested_audit_round_trip_and_immutability() -> None:
    chain = RaterChainResult(
        rater_id="r1",
        point_id="p",
        selection_mode="all",
        excluded_unit_ids=[],
        selected_unit_ids=[1],
        evidence_unit_ids=[1],
        decision=decision(),
    )
    data = chain.model_dump(mode="json")
    assert data["decision"]["proposed_score"] == 3
    assert "confidence" not in data["decision"]
    assert RaterChainResult.model_validate(data) == chain
    with pytest.raises(ValidationError):
        chain.decision.proposed_score = 2
