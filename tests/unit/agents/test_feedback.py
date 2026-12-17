from src.agents import feedback
from src.agents.feedback import FeedbackInput
from src.agents.prompt_builders import PromptTarget
from src.contracts.package import DataPackage, Unit
from src.contracts.reports import PointFeedback, RadarPoint
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import FinalDecision, PointScore, RaterChainResult, ScoreSource
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import ScriptedChatModel, fake_model

_SCALE = Scale(min=1, max=5, levels={r: str(r) for r in range(1, 6)})

_POINTS = [
    Point(
        id=f"A4-{i}",
        name=f"dim{i}",
        weight=0.5,
        descriptors={r: f"level {r}" for r in range(1, 6)},
    )
    for i in (1, 2)
]


def _dim() -> Dim:
    return Dim(id="A4", name="用户研究", description="desc", points=_POINTS)


def _package() -> DataPackage:
    units = [
        Unit(id=i, markdown=f"text {i}", type="text", source_file="a.md", page=0) for i in range(5)
    ]
    return DataPackage(package_id="pkg-1", units=units, provenance={})


def _decision(
    point_id: str, score_val: int, source: ScoreSource, unit_ids, rationale: str = "定分理由"
) -> FinalDecision:
    return FinalDecision(
        assessment_status="scored",
        evidence_gap=None,
        point_id=point_id,
        final_score=score_val,
        source=source,
        agreement="disagreed" if source == ScoreSource.ADJUDICATED else "identical",
        unit_ids=list(unit_ids),
        rationale=rationale,
    )


def _chain(rater_id: str, point_id: str, score_val: int) -> RaterChainResult:
    return RaterChainResult(
        selection_mode="exclude",
        excluded_unit_ids=[],
        rater_id=rater_id,
        point_id=point_id,
        selected_unit_ids=[0, 1],
        evidence_unit_ids=[0],
        decision=PointScore(
            assessment_status="scored",
            evidence_gap=None,
            proposed_score=score_val,
            supporting_unit_ids=[0],
            rationale="r",
        ),
    )


def _feedback_template():
    return load_prompt("configs/prompts/feedback.yaml")


def test_build_radar_data_returns_score_per_point_sorted() -> None:
    decisions = [
        _decision("A4-2", 4, ScoreSource.CONSENSUS, [0]),
        _decision("A4-1", 3, ScoreSource.CONSENSUS, [0]),
    ]

    radar = feedback.build_radar_data(decisions)

    assert radar == [RadarPoint(point_id="A4-1", score=3), RadarPoint(point_id="A4-2", score=4)]


def test_generate_feedback_text_returns_llm_content() -> None:
    decision = _decision("A4-1", 3, ScoreSource.CONSENSUS, [0])
    provider = fake_model([{"feedback": "做得不错，继续加油。"}])

    target = PromptTarget(package=_package(), point=_POINTS[0], scale=_SCALE)
    text = feedback.generate_feedback_text(
        target, decision, provider, template=_feedback_template()
    )

    assert text == "做得不错，继续加油。"


def test_build_feedback_report_has_dim_score_radar_and_per_point_fields() -> None:
    decisions = [
        _decision("A4-1", 3, ScoreSource.CONSENSUS, [0]),
        _decision("A4-2", 5, ScoreSource.ADJUDICATED, [2]),
    ]
    feedback_by_point = {"A4-1": "反馈1", "A4-2": "反馈2"}
    provider = ScriptedChatModel(
        responder=lambda call: {"feedback": feedback_by_point[str(call.point_id)]}
    )

    result = feedback.build_feedback_report(
        FeedbackInput(package=_package(), decisions=decisions, dim=_dim(), scale=_SCALE),
        provider,
        _feedback_template(),
    )

    assert result.dim_score == 4.0
    assert result.radar == [
        RadarPoint(point_id="A4-1", score=3),
        RadarPoint(point_id="A4-2", score=5),
    ]
    assert result.points["A4-1"] == PointFeedback(
        assessment_status="scored",
        evidence_gap=None,
        final_score=3,
        source=ScoreSource.CONSENSUS,
        implicit=False,
        unit_ids=[0],
        feedback="反馈1",
    )
    assert result.points["A4-2"] == PointFeedback(
        assessment_status="scored",
        evidence_gap=None,
        final_score=5,
        source=ScoreSource.ADJUDICATED,
        agreement="disagreed",
        implicit=False,
        unit_ids=[2],
        feedback="反馈2",
    )


def test_feedback_report_unit_ids_resolve_back_to_package_text() -> None:
    decisions = [_decision("A4-1", 3, ScoreSource.CONSENSUS, [3, 4])]
    provider = fake_model([{"feedback": "反馈"}])
    package = _package()

    result = feedback.build_feedback_report(
        FeedbackInput(package=package, decisions=decisions, dim=_dim(), scale=_SCALE),
        provider,
        _feedback_template(),
    )

    cited_texts = [package.get_unit(uid).markdown for uid in result.points["A4-1"].unit_ids]
    assert cited_texts == ["text 3", "text 4"]


def test_build_rater_chains_report_includes_both_full_chains_and_final_decisions() -> None:
    chains_a = [_chain("rater_1", "A4-1", 3), _chain("rater_1", "A4-2", 4)]
    chains_b = [_chain("rater_2", "A4-1", 3), _chain("rater_2", "A4-2", 5)]
    decisions = [
        _decision("A4-1", 3, ScoreSource.CONSENSUS, [0]),
        _decision("A4-2", 4, ScoreSource.ADJUDICATED, [2]),
    ]

    result = feedback.build_rater_chains_report(chains_a, chains_b, decisions)

    assert len(result.chains) == 4
    assert {c.rater_id for c in result.chains} == {"rater_1", "rater_2"}
    assert [d.point_id for d in result.final_decisions] == ["A4-1", "A4-2"]
    assert result.final_decisions[1].source == ScoreSource.ADJUDICATED


def test_build_rater_chains_report_does_not_collide_when_rater_ids_match() -> None:
    chains_a = [_chain("rater_x", "A4-1", 3)]
    chains_b = [_chain("rater_x", "A4-2", 4)]

    result = feedback.build_rater_chains_report(chains_a, chains_b, [])

    assert len(result.chains) == 2
