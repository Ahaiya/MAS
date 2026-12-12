import pytest
from jinja2 import UndefinedError

from src.agents.prompt_builders import (
    build_adjudication_prompt,
    build_feedback_prompt,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.scoring import DimensionScore, FinalDecision, RaterChainResult, ScoreSource
from src.providers.prompt_loader import PromptLoader, render_template

_DIMENSION = {
    "code": "A4-1",
    "name": "用户群体识别的全面性",
    "anchors": {5: "能识别多类用户", 1: "只提到笼统群体"},
}

_SCALE_LEVELS = {5: "优秀", 1: "待改进"}

_INDICATOR_DESCRIPTION = "本指标考察学生是否能识别产品所面向的不同用户群体及其差异化需求。"

_GUIDANCE = "这批同学多把用户画像写在附录里，注意别漏看。"

_UNITS = [
    Unit(
        id=0, markdown="老年用户经常无法看懂界面文字。" * 5, type="text", source_file="a.md", page=0
    ),
    Unit(id=1, markdown="年轻用户反馈良好。", type="text", source_file="a.md", page=0),
]


def _package() -> DataPackage:
    return DataPackage(package_id="pkg-1", units=list(_UNITS), provenance={})


def test_select_prompt_shows_unit_id_and_truncated_preview() -> None:
    template = PromptLoader().load("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _package(), _DIMENSION, _SCALE_LEVELS, template, "", "", preview_bytes=15
    )

    assert "用户群体识别的全面性" in prompt
    assert "[0](text)" in prompt
    assert "[1](text)" in prompt
    # 预览被截断到 15 个字节，完整正文不应整段出现
    assert _UNITS[0].markdown not in prompt


def test_select_prompt_preview_truncates_by_utf8_bytes_not_chars() -> None:
    template = PromptLoader().load("configs/prompts/select.yaml")
    # 每个中文字符在 UTF-8 下占 3 字节；6 字节应恰好截到前 2 个字符
    prompt = build_rater_select_prompt(
        _package(), _DIMENSION, _SCALE_LEVELS, template, "", "", preview_bytes=6
    )

    assert "老年" in prompt
    assert "老年用" not in prompt


def test_select_prompt_includes_dimension_anchors() -> None:
    template = PromptLoader().load("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(_package(), _DIMENSION, _SCALE_LEVELS, template, "", "")

    assert "能识别多类用户" in prompt


def test_extraction_prompt_shows_full_text_of_selected_units_only() -> None:
    template = PromptLoader().load("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _package(), [0], _DIMENSION, _SCALE_LEVELS, template, "", ""
    )

    assert _UNITS[0].markdown in prompt
    assert _UNITS[1].markdown not in prompt


def test_scoring_prompt_shows_full_text_of_evidence_units_and_anchors() -> None:
    template = PromptLoader().load("configs/prompts/scoring.yaml")
    prompt = build_rater_scoring_prompt(_package(), [1], _DIMENSION, _SCALE_LEVELS, template)

    assert _UNITS[1].markdown in prompt
    assert _UNITS[0].markdown not in prompt
    assert "能识别多类用户" in prompt


# ── indicator_description 的注入边界 ──────────────────────────────────────────
#
# 它是「评价标准」的泛论，和锚点抢同一个角色（判档依据）。选段/取证要它来判断
# 相关性；判档阶段（评分/仲裁/反馈）不给它看，比让它别看更可靠。


def test_select_prompt_includes_indicator_description() -> None:
    template = PromptLoader().load("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _package(),
        _DIMENSION,
        _SCALE_LEVELS,
        template,
        indicator_description=_INDICATOR_DESCRIPTION,
        guidance="",
    )

    assert _INDICATOR_DESCRIPTION in prompt


def test_extraction_prompt_includes_indicator_description() -> None:
    template = PromptLoader().load("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _package(),
        [0],
        _DIMENSION,
        _SCALE_LEVELS,
        template,
        indicator_description=_INDICATOR_DESCRIPTION,
        guidance="",
    )

    assert _INDICATOR_DESCRIPTION in prompt


def test_scoring_prompt_excludes_indicator_description() -> None:
    template = PromptLoader().load("configs/prompts/scoring.yaml")
    prompt = build_rater_scoring_prompt(_package(), [1], _DIMENSION, _SCALE_LEVELS, template)

    assert _INDICATOR_DESCRIPTION not in prompt


def test_adjudication_prompt_excludes_indicator_description() -> None:
    template = PromptLoader().load("configs/prompts/adjudication.yaml")
    prompt = build_adjudication_prompt(
        _package(), _DIMENSION, _SCALE_LEVELS, _chain("rater_1"), _chain("rater_2"), template
    )

    assert _INDICATOR_DESCRIPTION not in prompt


def test_feedback_prompt_excludes_indicator_description() -> None:
    template = PromptLoader().load("configs/prompts/feedback.yaml")
    prompt = build_feedback_prompt(_package(), _decision(), _DIMENSION, _SCALE_LEVELS, template)

    assert _INDICATOR_DESCRIPTION not in prompt


# ── guidance（评阅指引）的注入边界 ────────────────────────────────────────────
#
# 指引的正当作用是「别漏看这一块」，不是「这块该给几分」——给几分是量规的事。
# 所以它只进选段/取证，判档阶段结构上就拿不到它，与量规冲突的指引不必另做拦截。


def test_select_prompt_includes_guidance() -> None:
    template = PromptLoader().load("configs/prompts/select.yaml")
    prompt = build_rater_select_prompt(
        _package(), _DIMENSION, _SCALE_LEVELS, template, "", guidance=_GUIDANCE
    )

    assert _GUIDANCE in prompt


def test_extraction_prompt_includes_guidance() -> None:
    template = PromptLoader().load("configs/prompts/extraction.yaml")
    prompt = build_rater_extraction_prompt(
        _package(), [0], _DIMENSION, _SCALE_LEVELS, template, "", guidance=_GUIDANCE
    )

    assert _GUIDANCE in prompt


def test_scoring_prompt_has_no_guidance_variable_at_all() -> None:
    """判档模板里根本没有这个变量，不是「传了空串」——没有指引可绕过的通道。"""
    template = PromptLoader().load("configs/prompts/scoring.yaml")

    assert "guidance" not in template.template_text


@pytest.mark.parametrize("stage", ["select", "extraction"])
def test_empty_guidance_leaves_no_dangling_heading(stage: str) -> None:
    """没有指引时不能渲染出一个空标题——教师看不到，但模型会当成一段空指令。"""
    template = PromptLoader().load(f"configs/prompts/{stage}.yaml")
    prompt = (
        build_rater_select_prompt(_package(), _DIMENSION, _SCALE_LEVELS, template, "", guidance="")
        if stage == "select"
        else build_rater_extraction_prompt(
            _package(), [0], _DIMENSION, _SCALE_LEVELS, template, "", guidance=""
        )
    )

    assert "Teacher Guidance" not in prompt


@pytest.mark.parametrize("stage", ["select", "extraction"])
def test_missing_guidance_key_raises_rather_than_rendering_silently(stage: str) -> None:
    """StrictUndefined：context 漏了 guidance 键会炸。守住这条，免得真跑时才发现
    指引一个字都没进 prompt——那是这个仓库一直在防的静默降级。"""
    template = PromptLoader().load(f"configs/prompts/{stage}.yaml")

    with pytest.raises(UndefinedError):
        render_template(
            template,
            {
                "dimension_name": "x",
                "dimension_anchors": [],
                "indicator_description": "",
                "units": [],
            },
        )


def test_feedback_prompt_includes_the_rationale_behind_the_score() -> None:
    """反馈必须建立在定分理由上，而不是从证据二次臆测——否则反馈会和
    rater_chains.json 里记下的理由互相矛盾。"""
    template = PromptLoader().load("configs/prompts/feedback.yaml")

    prompt = build_feedback_prompt(_package(), _decision(), _DIMENSION, _SCALE_LEVELS, template)

    assert "定分理由" in prompt


# ── 档位标签进锚点文本 ───────────────────────────────────────────────────────
#
# 锚点全档必填之后，「descriptors 全空才回落到 summary」永远走不到，档位命名
# （优秀/良好/…）会彻底失效——拼进锚点行让它活过来。


def _chain(rater_id: str) -> RaterChainResult:
    return RaterChainResult(
        rater_id=rater_id,
        code="A4-1",
        selected_unit_ids=[0, 1],
        evidence_unit_ids=[0],
        score=DimensionScore(
            score=4,
            supporting_unit_ids=[0],
            rationale="r",
            confidence=0.8,
        ),
    )


def _decision() -> FinalDecision:
    return FinalDecision(
        code="A4-1",
        final_score=4,
        source=ScoreSource.CONSENSUS,
        unit_ids=[1],
        rationale="定分理由",
    )


def _render_all_stages() -> dict:
    loader = PromptLoader()
    package = _package()
    return {
        "select": build_rater_select_prompt(
            package, _DIMENSION, _SCALE_LEVELS, loader.load("configs/prompts/select.yaml"), "", ""
        ),
        "extraction": build_rater_extraction_prompt(
            package,
            [0],
            _DIMENSION,
            _SCALE_LEVELS,
            loader.load("configs/prompts/extraction.yaml"),
            "",
            "",
        ),
        "scoring": build_rater_scoring_prompt(
            package, [1], _DIMENSION, _SCALE_LEVELS, loader.load("configs/prompts/scoring.yaml")
        ),
        "adjudication": build_adjudication_prompt(
            package,
            _DIMENSION,
            _SCALE_LEVELS,
            _chain("rater_1"),
            _chain("rater_2"),
            loader.load("configs/prompts/adjudication.yaml"),
        ),
        "feedback": build_feedback_prompt(
            package,
            _decision(),
            _DIMENSION,
            _SCALE_LEVELS,
            loader.load("configs/prompts/feedback.yaml"),
        ),
    }


def test_every_stage_anchor_line_carries_the_level_label() -> None:
    for stage, prompt in _render_all_stages().items():
        assert "5（优秀）：能识别多类用户" in prompt, stage
        assert "1（待改进）：只提到笼统群体" in prompt, stage


def test_anchor_line_without_a_label_falls_back_to_bare_rank() -> None:
    dimension = {**_DIMENSION, "anchors": {5: "能识别多类用户"}}
    template = PromptLoader().load("configs/prompts/scoring.yaml")

    prompt = build_rater_scoring_prompt(_package(), [1], dimension, {}, template)

    assert "5：能识别多类用户" in prompt
