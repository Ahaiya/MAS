import pytest

from src.agents import rater
from src.agents.llm_call import StructuredOutputError
from src.contracts.configuration import RubricSnapshot
from src.contracts.package import DataPackage, Unit
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import fake_model

_INDICATOR = "二级指标的完整解释（供选段/取证判断相关性）"

_DIMENSION = {
    "code": "A4-1",
    "name": "用户群体识别的全面性",
    "anchors": {r: f"level {r}" for r in range(1, 6)},
}


def _rubric() -> RubricSnapshot:
    return RubricSnapshot(
        dim_id="a4",
        dim_name="A4 用户研究",
        indicator_description=_INDICATOR,
        dimensions=[_DIMENSION],
        scale_min=1,
        scale_max=5,
        scale_levels={r: str(r) for r in range(1, 6)},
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


def _templates():
    return (
        load_prompt("configs/prompts/select.yaml"),
        load_prompt("configs/prompts/extraction.yaml"),
        load_prompt("configs/prompts/scoring.yaml"),
    )


# ── select ───────────────────────────────────────────────────────────────────


def test_select_returns_ids_from_scripted_response() -> None:
    select_t, _, _ = _templates()
    provider = fake_model([{"selected_unit_ids": [0, 1]}])

    selected = rater.select(
        _package(), _DIMENSION, _rubric(), provider, select_t, "rater_1", _INDICATOR, ""
    )

    assert selected == [0, 1]


def test_select_silently_filters_hallucinated_ids() -> None:
    select_t, _, _ = _templates()
    provider = fake_model([{"selected_unit_ids": [0, 999]}])

    selected = rater.select(
        _package(), _DIMENSION, _rubric(), provider, select_t, "rater_1", _INDICATOR, ""
    )

    assert selected == [0]


# ── extract ──────────────────────────────────────────────────────────────────


def test_extract_returns_evidence_ids_from_scripted_response() -> None:
    _, extract_t, _ = _templates()
    provider = fake_model([{"evidence_unit_ids": [0]}])

    evidence = rater.extract(
        _package(), [0, 1], _DIMENSION, _rubric(), provider, extract_t, "rater_1", _INDICATOR, ""
    )

    assert evidence == [0]


def test_extract_rejects_out_of_bounds_unit_id() -> None:
    _, extract_t, _ = _templates()
    provider = fake_model([{"evidence_unit_ids": [2]}])

    with pytest.raises(ValueError, match="越界"):
        rater.extract(
            _package(),
            [0, 1],
            _DIMENSION,
            _rubric(),
            provider,
            extract_t,
            "rater_1",
            _INDICATOR,
            "",
        )


# ── score ────────────────────────────────────────────────────────────────────


def test_score_produces_dimension_score_from_scripted_response() -> None:
    _, _, score_t = _templates()
    provider = fake_model(
        [
            {
                "proposed_score": 4,
                "supporting_unit_ids": [0],
                "confidence": 0.9,
                "rationale": "理由",
            }
        ]
    )

    dim_score = rater.score(_package(), [0], _DIMENSION, _rubric(), provider, score_t, "rater_1")

    assert dim_score.score == 4
    assert dim_score.supporting_unit_ids == [0]
    assert dim_score.confidence == 0.9
    assert dim_score.rationale == "理由"


def test_score_clamps_out_of_range_score_to_scale() -> None:
    _, _, score_t = _templates()
    provider = fake_model([{"proposed_score": 99, "supporting_unit_ids": [0]}])

    dim_score = rater.score(_package(), [0], _DIMENSION, _rubric(), provider, score_t, "rater_1")

    assert dim_score.score == 5


def test_score_rejects_a_response_without_a_score() -> None:
    """模型漏给分数时直接报错，不再按最低分兜底——由 Engine 把该观测点记为失败（ADR-0001）。"""
    _, _, score_t = _templates()
    provider = fake_model([{"supporting_unit_ids": [0], "rationale": "忘了给分"}])

    with pytest.raises(StructuredOutputError, match="proposed_score: Field required"):
        rater.score(_package(), [0], _DIMENSION, _rubric(), provider, score_t, "rater_1")


def test_score_rejects_out_of_bounds_supporting_unit_id() -> None:
    _, _, score_t = _templates()
    provider = fake_model([{"proposed_score": 3, "supporting_unit_ids": [1]}])

    with pytest.raises(ValueError, match="越界"):
        rater.score(_package(), [0], _DIMENSION, _rubric(), provider, score_t, "rater_1")


def test_score_passes_through_empty_supporting_ids_when_model_omits_them() -> None:
    """未额外合成默认值——模型没引用支持编号就原样留空，不代它决定。"""
    _, _, score_t = _templates()
    provider = fake_model([{"proposed_score": 3}])

    dim_score = rater.score(_package(), [0, 1], _DIMENSION, _rubric(), provider, score_t, "rater_1")

    assert dim_score.supporting_unit_ids == []


# ── run_chain（主接缝：整条链 + FakeProvider） ────────────────────────────────


def test_run_chain_produces_rater_chain_result_end_to_end() -> None:
    select_t, extract_t, score_t = _templates()
    provider = fake_model(
        [
            {"selected_unit_ids": [0, 1]},
            {"evidence_unit_ids": [0]},
            {
                "proposed_score": 4,
                "supporting_unit_ids": [0],
                "confidence": 0.85,
                "rationale": "有清晰证据",
            },
        ]
    )

    result = rater.run_chain(
        _package(),
        "A4-1",
        _rubric(),
        provider,
        select_t,
        extract_t,
        score_t,
        rater_id="rater_1",
        guidance="",
    )

    assert result.rater_id == "rater_1"
    assert result.code == "A4-1"
    assert result.selected_unit_ids == [0, 1]
    assert result.evidence_unit_ids == [0]
    assert result.score.score == 4
    assert result.score.supporting_unit_ids == [0]
    # 三趟共用同一个 provider 实例，且按 select→extract→score 顺序各调用一次
    assert len(provider.calls) == 3


def test_run_chain_evidence_unit_ids_resolve_back_to_source_text() -> None:
    select_t, extract_t, score_t = _templates()
    provider = fake_model(
        [
            {"selected_unit_ids": [0, 1, 2]},
            {"evidence_unit_ids": [0, 2]},
            {"proposed_score": 3, "supporting_unit_ids": [0]},
        ]
    )
    package = _package()

    result = rater.run_chain(
        package,
        "A4-1",
        _rubric(),
        provider,
        select_t,
        extract_t,
        score_t,
        rater_id="rater_2",
        guidance="",
    )

    cited_texts = [package.get_unit(uid).markdown for uid in result.evidence_unit_ids]
    assert cited_texts == ["老年用户经常无法看懂界面文字。", "与本维度无关的一句话。"]


def test_run_chain_raises_on_unknown_dimension() -> None:
    select_t, extract_t, score_t = _templates()
    provider = fake_model([])

    with pytest.raises(ValueError, match="不在量规里"):
        rater.run_chain(
            _package(),
            "does_not_exist",
            _rubric(),
            provider,
            select_t,
            extract_t,
            score_t,
            rater_id="rater_1",
            guidance="",
        )
