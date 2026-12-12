import pytest

from src.agents import reconcile
from src.agents.reconcile import AdjudicatorRuntime, ReconcileInput
from src.contracts.configuration import AdjudicationPolicy
from src.contracts.errors import AdjudicationError, EvaluationError
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import Agreement, PointScore, RaterChainResult, ScoreSource
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import fake_model

_SCALE = Scale(min=1, max=5, levels={r: str(r) for r in range(1, 6)})

_POINTS = [
    Point(
        id=f"A4-{i}",
        name=f"dim{i}",
        weight=w,
        descriptors={r: f"level {r}" for r in range(1, 6)},
    )
    for i, w in ((1, 0.3), (2, 0.3), (3, 0.4))
]


def _dim() -> Dim:
    return Dim(id="A4", name="用户研究", description="desc", points=_POINTS)


def _policy() -> AdjudicationPolicy:
    return AdjudicationPolicy(score_gap_threshold=1, drift_min_points=2)


def _package() -> DataPackage:
    units = [
        Unit(id=i, markdown=f"text {i}", type="text", source_file="a.md", page=0) for i in range(5)
    ]
    return DataPackage(package_id="pkg-1", units=units, provenance={})


def _chain(rater_id: str, point_id: str, score_val: int) -> RaterChainResult:
    return RaterChainResult(
        rater_id=rater_id,
        point_id=point_id,
        selected_unit_ids=[0, 1],
        evidence_unit_ids=[0],
        score=PointScore(
            score=score_val,
            supporting_unit_ids=[0],
            rationale="r",
            confidence=0.8,
        ),
    )


def _request(
    chains_a: list[RaterChainResult],
    chains_b: list[RaterChainResult],
    *,
    package: DataPackage | None = None,
) -> ReconcileInput:
    return ReconcileInput(
        package=package or _package(),
        chains_a=chains_a,
        chains_b=chains_b,
        dim=_dim(),
        scale=_SCALE,
        policy=_policy(),
    )


def _adjudication_template():
    return load_prompt("configs/prompts/adjudication.yaml")


def test_all_consensus_does_not_call_rater_3() -> None:
    chains_a = [
        _chain("rater_1", "A4-1", 3),
        _chain("rater_1", "A4-2", 4),
        _chain("rater_1", "A4-3", 5),
    ]
    chains_b = [
        _chain("rater_2", "A4-1", 3),
        _chain("rater_2", "A4-2", 4),
        _chain("rater_2", "A4-3", 5),
    ]
    rater_3_provider = fake_model([])

    decisions = reconcile.reconcile(
        _request(chains_a, chains_b),
        adjudicator_runtime=AdjudicatorRuntime(
            model=rater_3_provider, template=_adjudication_template()
        ),
    )

    assert {d.source for d in decisions} == {ScoreSource.CONSENSUS}
    assert len(rater_3_provider.calls) == 0
    assert {d.point_id: d.final_score for d in decisions} == {"A4-1": 3, "A4-2": 4, "A4-3": 5}


def test_isolated_diff_of_one_is_consensus_and_picks_first_chain_deterministically() -> None:
    chains_a = [
        _chain("rater_1", "A4-1", 3),
        _chain("rater_1", "A4-2", 4),
        _chain("rater_1", "A4-3", 5),
    ]
    chains_b = [
        _chain("rater_2", "A4-1", 4),
        _chain("rater_2", "A4-2", 4),
        _chain("rater_2", "A4-3", 5),
    ]

    decisions = reconcile.reconcile(_request(chains_a, chains_b))
    by_point = {d.point_id: d for d in decisions}

    assert by_point["A4-1"].source == ScoreSource.CONSENSUS
    assert by_point["A4-1"].agreement == Agreement.WITHIN_THRESHOLD
    assert by_point["A4-1"].final_score == 3
    assert by_point["A4-2"].agreement == Agreement.IDENTICAL
    assert by_point["A4-3"].agreement == Agreement.IDENTICAL


def test_score_distance_over_one_triggers_adjudication() -> None:
    chains_a = [
        _chain("rater_1", "A4-1", 2),
        _chain("rater_1", "A4-2", 4),
        _chain("rater_1", "A4-3", 5),
    ]
    chains_b = [
        _chain("rater_2", "A4-1", 4),
        _chain("rater_2", "A4-2", 4),
        _chain("rater_2", "A4-3", 5),
    ]
    rater_3_provider = fake_model(
        [
            {
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "confidence": 0.9,
                "rationale": "仲裁",
            }
        ]
    )

    decisions = reconcile.reconcile(
        _request(chains_a, chains_b),
        adjudicator_runtime=AdjudicatorRuntime(
            model=rater_3_provider, template=_adjudication_template()
        ),
    )
    by_point = {d.point_id: d for d in decisions}

    assert by_point["A4-1"].source == ScoreSource.ADJUDICATED
    assert by_point["A4-1"].agreement == Agreement.DISAGREED
    assert by_point["A4-1"].final_score == 3
    assert by_point["A4-2"].source == ScoreSource.CONSENSUS
    assert by_point["A4-2"].agreement == Agreement.IDENTICAL
    assert by_point["A4-3"].source == ScoreSource.CONSENSUS
    assert by_point["A4-3"].agreement == Agreement.IDENTICAL
    assert len(rater_3_provider.calls) == 1


def test_adjacent_drift_across_two_points_triggers_adjudication() -> None:
    chains_a = [
        _chain("rater_1", "A4-1", 3),
        _chain("rater_1", "A4-2", 3),
        _chain("rater_1", "A4-3", 5),
    ]
    chains_b = [
        _chain("rater_2", "A4-1", 4),
        _chain("rater_2", "A4-2", 4),
        _chain("rater_2", "A4-3", 5),
    ]
    rater_3_provider = fake_model(
        [
            {"proposed_score": 3, "supporting_unit_ids": [0]},
            {"proposed_score": 4, "supporting_unit_ids": [0]},
        ]
    )

    decisions = reconcile.reconcile(
        _request(chains_a, chains_b),
        adjudicator_runtime=AdjudicatorRuntime(
            model=rater_3_provider, template=_adjudication_template()
        ),
    )
    by_point = {d.point_id: d for d in decisions}

    assert by_point["A4-1"].source == ScoreSource.ADJUDICATED
    assert by_point["A4-2"].source == ScoreSource.ADJUDICATED
    assert by_point["A4-3"].source == ScoreSource.CONSENSUS
    assert len(rater_3_provider.calls) == 2


def test_missing_rater_3_provider_raises_instead_of_silent_fallback() -> None:
    chains_a = [_chain("rater_1", "A4-1", 2)]
    chains_b = [_chain("rater_2", "A4-1", 4)]

    with pytest.raises(AdjudicationError, match="rater_3"):
        reconcile.reconcile(_request(chains_a, chains_b))


def test_missing_rater_3_provider_is_fine_when_no_conflict() -> None:
    chains_a = [_chain("rater_1", "A4-1", 3)]
    chains_b = [_chain("rater_2", "A4-1", 3)]

    decisions = reconcile.reconcile(_request(chains_a, chains_b))

    assert decisions[0].source == ScoreSource.CONSENSUS


def test_adjudicated_decision_unit_ids_resolve_back_to_source_text() -> None:
    chains_a = [_chain("rater_1", "A4-1", 2)]
    chains_b = [_chain("rater_2", "A4-1", 4)]
    rater_3_provider = fake_model([{"proposed_score": 3, "supporting_unit_ids": [2, 3]}])
    package = _package()

    decisions = reconcile.reconcile(
        _request(chains_a, chains_b, package=package),
        adjudicator_runtime=AdjudicatorRuntime(
            model=rater_3_provider, template=_adjudication_template()
        ),
    )

    cited_texts = [package.get_unit(uid).markdown for uid in decisions[0].unit_ids]
    assert cited_texts == ["text 2", "text 3"]


def test_mismatched_point_sets_raise() -> None:
    chains_a = [_chain("rater_1", "A4-1", 3)]
    chains_b = [_chain("rater_2", "A4-2", 3)]

    with pytest.raises(EvaluationError, match="覆盖的观测点不一致"):
        reconcile.reconcile(_request(chains_a, chains_b))
