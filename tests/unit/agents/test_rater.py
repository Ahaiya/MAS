import asyncio

import pytest

from src.agents import rater
from src.agents.rater import RaterInput, RaterTemplates
from src.contracts.errors import (
    EvaluationError,
    EvidenceOutOfBoundsError,
    StructuredOutputError,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Dim, Point, Scale
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import fake_model

_INDICATOR = "二级指标的完整解释（供选段/取证判断相关性）"

_SCALE = Scale(min=1, max=5, levels={r: str(r) for r in range(1, 6)})

_POINT = Point(
    id="A4-1",
    name="用户群体识别的全面性",
    weight=1.0,
    descriptors={r: f"level {r}" for r in range(1, 6)},
)


def _dim() -> Dim:
    return Dim(
        id="A4",
        name="用户研究",
        description=_INDICATOR,
        points=[_POINT],
    )


def _package() -> DataPackage:
    units = [
        Unit(
            id=0, markdown="老年用户经常无法看懂界面文字。", type="text", source_file="a.md", page=0
        ),
        Unit(id=1, markdown="年轻用户反馈良好。", type="text", source_file="a.md", page=0),
        Unit(id=2, markdown="与本维度无关的一句话。", type="text", source_file="a.md", page=0),
    ]
    return DataPackage(package_id="pkg-1", units=units, provenance={})


def _templates() -> RaterTemplates:
    return RaterTemplates(
        select=load_prompt("configs/prompts/select.yaml"),
        extraction=load_prompt("configs/prompts/extraction.yaml"),
        scoring=load_prompt("configs/prompts/scoring.yaml"),
    )


def _request(
    package: DataPackage | None = None,
    *,
    point_id: str = "A4-1",
    guidance: str = "",
) -> RaterInput:
    return RaterInput(
        package=package or _package(),
        point_id=point_id,
        dim=_dim(),
        scale=_SCALE,
        guidance=guidance,
        select_skip_tokens=0,
    )


# ── select / extract / score 规则 ─────────────────────────────────────────────


def test_select_rejects_hallucinated_exclusions() -> None:
    model = fake_model([{"excluded_unit_ids": [999]}])
    with pytest.raises(EvidenceOutOfBoundsError):
        rater.build_rater_chain(model, _templates(), rater_id="r1").invoke(_request())


def test_extract_rejects_out_of_bounds_unit_id() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": [2]},
            {"evidence_unit_ids": [2]},
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    with pytest.raises(EvidenceOutOfBoundsError, match="越界"):
        chain.invoke(_request())


def test_score_rejects_out_of_range_score() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 99,
                "supporting_unit_ids": [0],
            },
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    with pytest.raises(StructuredOutputError, match="量表"):
        chain.invoke(_request())


def test_score_rejects_a_response_without_a_score() -> None:
    """模型漏给分数时直接报错，不再按最低分兜底——由 Engine 把该观测点记为失败（ADR-0001）。"""
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "supporting_unit_ids": [0],
                "rationale": "忘了给分",
            },
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    with pytest.raises(StructuredOutputError, match="proposed_score: Field required"):
        chain.invoke(_request())


def test_score_rejects_out_of_bounds_supporting_unit_id() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 3,
                "supporting_unit_ids": [1],
            },
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    with pytest.raises(EvidenceOutOfBoundsError, match="越界"):
        chain.invoke(_request())


def test_score_requires_all_fields() -> None:
    model = fake_model(
        [{"excluded_unit_ids": []}, {"evidence_unit_ids": [0]}, {"proposed_score": 2}]
    )
    with pytest.raises(StructuredOutputError):
        rater.build_rater_chain(model, _templates(), rater_id="r1").invoke(_request())


def test_build_rater_chain_produces_result_end_to_end() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 4,
                "supporting_unit_ids": [0],
                "rationale": "有清晰证据",
            },
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    result = chain.invoke(_request())

    assert result.rater_id == "rater_1"
    assert result.point_id == "A4-1"
    assert result.selected_unit_ids == [0, 1, 2]
    assert result.evidence_unit_ids == [0]
    assert result.decision.proposed_score == 4
    assert result.decision.supporting_unit_ids == [0]
    assert result.decision.rationale == "有清晰证据"
    assert [c.stage for c in model.calls] == ["select", "extract", "score"]


def test_build_rater_chain_supports_ainvoke() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 4,
                "supporting_unit_ids": [0],
            },
        ]
    )
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_2")

    result = asyncio.run(chain.ainvoke(_request()))

    assert result.rater_id == "rater_2"
    assert result.decision.proposed_score == 4
    assert [c.stage for c in model.calls] == ["select", "extract", "score"]


def test_rater_chain_evidence_unit_ids_resolve_back_to_source_text() -> None:
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0, 2]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 3,
                "supporting_unit_ids": [0],
            },
        ]
    )
    package = _package()
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_2")

    result = chain.invoke(_request(package))

    cited_texts = [package.get_unit(uid).markdown for uid in result.evidence_unit_ids]
    assert cited_texts == ["老年用户经常无法看懂界面文字。", "与本维度无关的一句话。"]


def test_rater_chain_raises_on_unknown_point() -> None:
    model = fake_model([])
    chain = rater.build_rater_chain(model, _templates(), rater_id="rater_1")

    with pytest.raises(EvaluationError, match="不在量规里"):
        chain.invoke(_request(point_id="does_not_exist"))


def test_render_rater_prompts_matches_actual_prompts_sent_by_chain() -> None:
    """回放出的三段 prompt 必须与跑链时真正发给模型的文本逐字一致。"""
    model = fake_model(
        [
            {"excluded_unit_ids": []},
            {"evidence_unit_ids": [0]},
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 4,
                "supporting_unit_ids": [0],
            },
        ]
    )
    templates = _templates()
    request = _request(guidance="留意老年用户的反馈。")
    result = rater.build_rater_chain(model, templates, rater_id="rater_1").invoke(request)

    replayed = rater.render_rater_prompts(request, templates, result)

    sent = {call.stage: call.prompt for call in model.calls}
    assert {key: value.messages[-1].content for key, value in replayed.items()} == sent
