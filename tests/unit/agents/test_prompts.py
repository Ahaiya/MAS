import json

import pytest

from src.agents.prompt_builders import (
    PromptTarget,
    build_adjudication_prompt,
    build_feedback_prompt,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.errors import EvidenceOutOfBoundsError
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Point, Scale
from src.contracts.scoring import FinalDecision, PointScore, RaterChainResult, ScoreSource
from src.providers.prompt_loader import load_prompt, render_prompt

_SCALE = Scale(
    min=1,
    max=5,
    levels={5: "优秀", 4: "良好", 3: "中等", 2: "合格", 1: "待改进"},
)

_POINT = Point(
    id="A4-1",
    name="用户群体识别的全面性",
    weight=1.0,
    descriptors={5: "能识别多类用户", 1: "只提到笼统群体"},
)

_DIM_DESCRIPTION = "本指标考察学生是否能识别产品所面向的不同用户群体及其差异化需求。"

_GUIDANCE = "这批同学多把用户画像写在附录里，注意别漏看。"

_UNITS = [
    Unit(
        id=0, markdown="老年用户经常无法看懂界面文字。" * 5, type="text", source_file="a.md", page=0
    ),
    Unit(id=1, markdown="年轻用户反馈良好。", type="text", source_file="a.md", page=0),
]


def _package() -> DataPackage:
    return DataPackage(package_id="pkg-1", units=list(_UNITS), provenance={})


def _target(point: Point | None = None, scale: Scale | None = None) -> PromptTarget:
    return PromptTarget(
        package=_package(),
        point=_POINT if point is None else point,
        scale=_SCALE if scale is None else scale,
    )


def test_select_prompt_shows_unit_id_and_truncated_preview() -> None:
    template = load_prompt("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _target(), template, dim_description="", guidance="", preview_bytes=15
    )

    assert "用户群体识别的全面性" in prompt.to_string()
    assert '"id": 0' in prompt.to_string()
    assert '"id": 1' in prompt.to_string()
    assert _UNITS[0].markdown not in prompt.to_string()


def test_select_prompt_preview_truncates_by_utf8_bytes_not_chars() -> None:
    template = load_prompt("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _target(), template, dim_description="", guidance="", preview_bytes=6
    )

    assert "老年" in prompt.to_string()
    assert "老年用" not in prompt.to_string()


def test_select_prompt_includes_point_descriptors() -> None:
    template = load_prompt("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(_target(), template, dim_description="", guidance="")

    assert "能识别多类用户" in prompt.to_string()


def test_extraction_prompt_shows_full_text_of_selected_units_only() -> None:
    template = load_prompt("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _target(), [0], template, dim_description="", guidance=""
    )

    assert _UNITS[0].markdown in prompt.to_string()
    assert _UNITS[1].markdown not in prompt.to_string()


def test_scoring_prompt_shows_full_text_of_evidence_units_and_descriptors() -> None:
    template = load_prompt("configs/prompts/scoring.yaml")
    prompt = build_rater_scoring_prompt(_target(), [1], template)

    assert _UNITS[1].markdown in prompt.to_string()
    assert _UNITS[0].markdown not in prompt.to_string()
    assert "能识别多类用户" in prompt.to_string()


# ── dim_description 的注入边界 ────────────────────────────────────────────────


def test_select_prompt_includes_dim_description() -> None:
    template = load_prompt("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _target(),
        template,
        dim_description=_DIM_DESCRIPTION,
        guidance="",
    )

    assert _DIM_DESCRIPTION in prompt.to_string()


def test_extraction_prompt_includes_dim_description() -> None:
    template = load_prompt("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _target(),
        [0],
        template,
        dim_description=_DIM_DESCRIPTION,
        guidance="",
    )

    assert _DIM_DESCRIPTION in prompt.to_string()


def test_scoring_prompt_excludes_dim_description() -> None:
    template = load_prompt("configs/prompts/scoring.yaml")
    prompt = build_rater_scoring_prompt(_target(), [1], template)

    assert _DIM_DESCRIPTION not in prompt.to_string()


def test_adjudication_prompt_excludes_dim_description() -> None:
    template = load_prompt("configs/prompts/adjudication.yaml")
    prompt = build_adjudication_prompt(
        _target(), _chain("rater_1"), _chain("rater_2"), template=template
    )

    assert _DIM_DESCRIPTION not in prompt.to_string()


def test_feedback_prompt_excludes_dim_description() -> None:
    template = load_prompt("configs/prompts/feedback.yaml")
    prompt = build_feedback_prompt(_target(), _decision(), template)

    assert _DIM_DESCRIPTION not in prompt.to_string()


# ── guidance（评阅指引）的注入边界 ────────────────────────────────────────────


def test_select_prompt_includes_guidance() -> None:
    template = load_prompt("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(_target(), template, dim_description="", guidance=_GUIDANCE)

    assert _GUIDANCE in prompt.to_string()


def test_extraction_prompt_includes_guidance() -> None:
    template = load_prompt("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _target(), [0], template, dim_description="", guidance=_GUIDANCE
    )

    assert _GUIDANCE in prompt.to_string()


def test_scoring_prompt_has_no_guidance_variable_at_all() -> None:
    """判档模板里根本没有这个变量，不是「传了空串」——没有指引可绕过的通道。"""
    template = load_prompt("configs/prompts/scoring.yaml")

    assert "guidance" not in template.input_variables


@pytest.mark.parametrize("stage", ["select", "extraction"])
def test_empty_guidance_leaves_no_dangling_heading(stage: str) -> None:
    """没有指引时不能渲染出一个空标题——教师看不到，但模型会当成一段空指令。"""
    template = load_prompt(f"configs/prompts/{stage}.yaml")
    prompt = (
        build_rater_select_prompt(_target(), template, dim_description="", guidance="")
        if stage == "select"
        else build_rater_extraction_prompt(
            _target(), [0], template, dim_description="", guidance=""
        )
    )

    assert "Teacher Guidance" not in prompt.to_string()


@pytest.mark.parametrize("stage", ["select", "extraction"])
def test_missing_guidance_key_raises_rather_than_rendering_silently(stage: str) -> None:
    template = load_prompt(f"configs/prompts/{stage}.yaml")

    with pytest.raises(KeyError, match="payload_json"):
        render_prompt(
            template,
            {
                "point_name": "x",
                "point_descriptors": [],
                "dim_description": "",
                "units": [],
            },
        )


def test_feedback_prompt_includes_the_rationale_behind_the_score() -> None:
    template = load_prompt("configs/prompts/feedback.yaml")

    prompt = build_feedback_prompt(_target(), _decision(), template)

    assert "定分理由" in prompt.to_string()


# ── 档位标签进档位描述文本 ────────────────────────────────────────────────────


def _chain(rater_id: str) -> RaterChainResult:
    return RaterChainResult(
        selection_mode="exclude",
        excluded_unit_ids=[],
        rater_id=rater_id,
        point_id="A4-1",
        selected_unit_ids=[0, 1],
        evidence_unit_ids=[0],
        decision=PointScore(
            assessment_status="scored",
            evidence_gap=None,
            proposed_score=4,
            supporting_unit_ids=[0],
            rationale="r",
        ),
    )


def _decision() -> FinalDecision:
    return FinalDecision(
        assessment_status="scored",
        evidence_gap=None,
        point_id="A4-1",
        final_score=4,
        source=ScoreSource.CONSENSUS,
        unit_ids=[1],
        rationale="定分理由",
    )


def _render_all_stages() -> dict:
    target = _target()
    return {
        "select": build_rater_select_prompt(
            target, load_prompt("configs/prompts/select.yaml"), dim_description="", guidance=""
        ),
        "extraction": build_rater_extraction_prompt(
            target,
            [0],
            load_prompt("configs/prompts/extraction.yaml"),
            dim_description="",
            guidance="",
        ),
        "scoring": build_rater_scoring_prompt(
            target, [1], load_prompt("configs/prompts/scoring.yaml")
        ),
        "adjudication": build_adjudication_prompt(
            target,
            _chain("rater_1"),
            _chain("rater_2"),
            template=load_prompt("configs/prompts/adjudication.yaml"),
        ),
        "feedback": build_feedback_prompt(
            target, _decision(), load_prompt("configs/prompts/feedback.yaml")
        ),
    }


def test_every_stage_descriptor_line_carries_the_level_label() -> None:
    for stage, prompt in _render_all_stages().items():
        assert '"rank": 5, "label": "优秀", "descriptor": "能识别多类用户"' in prompt.to_string(), (
            stage
        )
        assert (
            '"rank": 1, "label": "待改进", "descriptor": "只提到笼统群体"' in prompt.to_string()
        ), stage


def _attributed_target() -> PromptTarget:
    return PromptTarget(
        package=DataPackage.model_validate(
            {
                "package_id": "private-package",
                "context": {"target": "artifact", "artifact_scope": "complete"},
                "provenance": {"secret": "private-provenance"},
                "units": [
                    {
                        "id": 20,
                        "type": "text",
                        "markdown": "学生原文 {{ secret }}",
                        "actor": "student",
                        "event_id": "e",
                        "occurred_at": "2026-12-17T10:00:00+08:00",
                        "source_ref": "private-source",
                        "metadata": {"secret": "private-metadata"},
                    },
                    {"id": 3, "type": "text", "markdown": "AI 建议", "actor": "ai"},
                ],
            }
        ),
        point=Point(id="p", name="表达", weight=1, descriptors={1: "初步", 2: "充分"}),
        scale=Scale(min=1, max=2, levels={1: "初步", 2: "充分"}),
    )


def test_model_projection_keeps_attribution_order_and_excludes_private_metadata() -> None:
    template = load_prompt("configs/prompts/scoring.yaml")
    rendered = build_rater_scoring_prompt(_attributed_target(), [3, 20], template)
    result = json.loads(rendered.messages[-1].content)
    assert result["context"]["whole_artifact_visible"] is True
    assert [u["id"] for u in result["units"]] == [20, 3]
    assert result["units"][0]["actor"] == "student"
    assert result["units"][1]["actor"] == "ai"
    assert result["units"][0]["event_id"] == "e"
    assert result["units"][0]["markdown"] == "学生原文 {{ secret }}"
    assert "private-" not in rendered.to_string()


def test_subset_and_preview_boundaries() -> None:
    template = load_prompt("configs/prompts/scoring.yaml")
    subset = json.loads(
        build_rater_scoring_prompt(_attributed_target(), [20], template).messages[-1].content
    )
    assert subset["context"]["whole_artifact_visible"] is False

    with pytest.raises(EvidenceOutOfBoundsError):
        build_rater_scoring_prompt(_attributed_target(), [99], template)

    preview = json.loads(
        build_rater_select_prompt(
            _attributed_target(), template, dim_description="", guidance="", preview_bytes=4
        )
        .messages[-1]
        .content
    )
    assert preview["context"]["whole_artifact_visible"] is False
    assert preview["excludable_unit_ids"] == []
    assert preview["excludable_previews"] == []
    assert preview["locked_previews"][0]["truncated"] is True
    assert preview["locked_previews"][0]["preview"] == "学"
    assert "markdown" not in preview["locked_previews"][0]
