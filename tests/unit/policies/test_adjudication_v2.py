"""v4 对状态和分数的全部分歧触发仲裁。"""

import pytest

from src.contracts.configuration import AdjudicationPolicy
from src.contracts.scoring import PointScore, RaterChainResult
from src.policies.adjudication import needs_adjudication


def _chain(rater: str, point: str, score: int | None) -> RaterChainResult:
    return RaterChainResult(
        rater_id=rater,
        point_id=point,
        selection_mode="all",
        excluded_unit_ids=[],
        selected_unit_ids=[0],
        evidence_unit_ids=[0],
        decision=PointScore(
            assessment_status="scored" if score is not None else "insufficient_evidence",
            proposed_score=score,
            supporting_unit_ids=[0],
            rationale="已核实的事实",
            evidence_gap=None if score is not None else "缺少直接证据",
        ),
    )


@pytest.mark.parametrize(
    ("a", "b", "trigger"),
    [
        (2, 2, False),
        (2, 3, True),
        (1, 4, True),
        (None, 2, True),
        (2, None, True),
        (None, None, False),
    ],
)
def test_every_disagreement_triggers(a: int | None, b: int | None, trigger: bool) -> None:
    assert needs_adjudication(
        [_chain("a", "p", a)], [_chain("b", "p", b)], AdjudicationPolicy()
    ) == ({"p"} if trigger else set())


def test_opposing_directions_trigger_independently() -> None:
    assert needs_adjudication(
        [_chain("a", "p1", 2), _chain("a", "p2", 4)],
        [_chain("b", "p1", 3), _chain("b", "p2", 3)],
        AdjudicationPolicy(),
    ) == {"p1", "p2"}
