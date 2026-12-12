"""
单 Rater 完整链：select → extract → score，产出 RaterChainResult。

评委链只在这里定义一份，组装成 LCEL `Runnable`（同步与异步共用同一套代码）。
Engine 用 `build_rater_chain()` 执行评价，CLI `prompt` 命令用 `render_rater_prompts()`
回放同一套提示词组装逻辑。

一个 Rater 三趟共用同一个模型，不拆分；取证与评分是两次独立 LLM 调用，保证证据
先于分数生成。模型引用证据只能返回已存在的单元编号——select 阶段越界编号静默过滤
（只是候选范围，不是证据主张），extract/score 阶段越界编号直接拒绝。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import (
    CallMeta,
    acall_structured,
    call_structured,
    dedupe_ids,
    reject_out_of_bounds,
)
from src.agents.outputs import EvidenceUnits, RaterScore, SelectedUnits
from src.agents.prompt_builders import (
    PromptTarget,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.configuration import RubricSnapshot
from src.contracts.errors import EvaluationError
from src.contracts.package import DataPackage
from src.contracts.scoring import PointScore, RaterChainResult

DEFAULT_SELECT_PREVIEW_BYTES = 200


@dataclass(frozen=True)
class RaterTemplates:
    """单评委三个阶段的提示词模板。"""

    select: ChatPromptTemplate
    extraction: ChatPromptTemplate
    scoring: ChatPromptTemplate


@dataclass(frozen=True)
class RaterInput:
    """单评委评一个观测点的输入。

    `guidance` 不给默认值，避免调用方静默丢掉评阅指引；无指引时显式传空串。
    """

    package: DataPackage
    point_id: str
    rubric: RubricSnapshot
    guidance: str
    preview_bytes: int = DEFAULT_SELECT_PREVIEW_BYTES


@dataclass(frozen=True)
class _ChainState:
    request: RaterInput
    point: dict[str, Any]
    selected_unit_ids: list[int] = field(default_factory=list)
    evidence_unit_ids: list[int] = field(default_factory=list)


def _resolve_state(request: RaterInput) -> _ChainState:
    point = request.rubric.get_dimension(request.point_id)
    if point is None:
        raise EvaluationError(f"观测点 '{request.point_id}' 不在量规里")
    return _ChainState(request=request, point=point)


def _prompt_target(state: _ChainState) -> PromptTarget:
    return PromptTarget(
        package=state.request.package,
        point=state.point,
        scale_levels=state.request.rubric.scale_levels,
    )


def _select_prompt(state: _ChainState, templates: RaterTemplates) -> str:
    # 指标解释和评阅指引只进选段与取证：这两步判相关性；判档阶段不给，避免与档位描述争依据。
    return build_rater_select_prompt(
        _prompt_target(state),
        templates.select,
        dim_description=state.request.rubric.indicator_description,
        guidance=state.request.guidance,
        preview_bytes=state.request.preview_bytes,
    )


def _extract_prompt(state: _ChainState, templates: RaterTemplates) -> str:
    return build_rater_extraction_prompt(
        _prompt_target(state),
        state.selected_unit_ids,
        templates.extraction,
        dim_description=state.request.rubric.indicator_description,
        guidance=state.request.guidance,
    )


def _score_prompt(state: _ChainState, templates: RaterTemplates) -> str:
    return build_rater_scoring_prompt(
        _prompt_target(state),
        state.evidence_unit_ids,
        templates.scoring,
    )


def _filter_selected(state: _ChainState, output: SelectedUnits) -> _ChainState:
    valid_ids = {unit.id for unit in state.request.package.units}
    selected = [uid for uid in dedupe_ids(output.selected_unit_ids) if uid in valid_ids]
    return replace(state, selected_unit_ids=selected)


def _validate_evidence(state: _ChainState, output: EvidenceUnits, *, rater_id: str) -> _ChainState:
    evidence = dedupe_ids(output.evidence_unit_ids)
    reject_out_of_bounds(evidence, set(state.selected_unit_ids), rater_id=rater_id, stage="extract")
    return replace(state, evidence_unit_ids=evidence)


def _build_chain_result(
    state: _ChainState, output: RaterScore, *, rater_id: str
) -> RaterChainResult:
    rubric = state.request.rubric
    score_val = max(rubric.scale_min, min(rubric.scale_max, output.proposed_score))
    supporting = dedupe_ids(output.supporting_unit_ids)
    reject_out_of_bounds(supporting, set(state.evidence_unit_ids), rater_id=rater_id, stage="score")
    return RaterChainResult(
        rater_id=rater_id,
        code=state.request.point_id,
        selected_unit_ids=state.selected_unit_ids,
        evidence_unit_ids=state.evidence_unit_ids,
        score=PointScore(
            score=score_val,
            supporting_unit_ids=supporting,
            rationale=output.rationale,
            confidence=output.confidence,
        ),
    )


def build_rater_chain(
    model: BaseChatModel,
    templates: RaterTemplates,
    *,
    rater_id: str,
) -> Runnable[RaterInput, RaterChainResult]:
    """把 select → extract → score 组装成一条 LCEL Runnable，同时支持同步和异步调用。"""

    def select_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        output = call_structured(
            model,
            _select_prompt(state, templates),
            SelectedUnits,
            meta=CallMeta(stage="select", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _filter_selected(state, output)

    async def aselect_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        output = await acall_structured(
            model,
            _select_prompt(state, templates),
            SelectedUnits,
            meta=CallMeta(stage="select", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _filter_selected(state, output)

    def extract_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        output = call_structured(
            model,
            _extract_prompt(state, templates),
            EvidenceUnits,
            meta=CallMeta(stage="extract", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _validate_evidence(state, output, rater_id=rater_id)

    async def aextract_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        output = await acall_structured(
            model,
            _extract_prompt(state, templates),
            EvidenceUnits,
            meta=CallMeta(stage="extract", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _validate_evidence(state, output, rater_id=rater_id)

    def score_step(state: _ChainState, config: RunnableConfig) -> RaterChainResult:
        output = call_structured(
            model,
            _score_prompt(state, templates),
            RaterScore,
            meta=CallMeta(stage="score", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _build_chain_result(state, output, rater_id=rater_id)

    async def ascore_step(state: _ChainState, config: RunnableConfig) -> RaterChainResult:
        output = await acall_structured(
            model,
            _score_prompt(state, templates),
            RaterScore,
            meta=CallMeta(stage="score", point_id=state.request.point_id, rater_id=rater_id),
            config=config,
        )
        return _build_chain_result(state, output, rater_id=rater_id)

    return (
        RunnableLambda(_resolve_state)
        | RunnableLambda(select_step, afunc=aselect_step)
        | RunnableLambda(extract_step, afunc=aextract_step)
        | RunnableLambda(score_step, afunc=ascore_step)
    )


def render_rater_prompts(
    request: RaterInput,
    templates: RaterTemplates,
    chain: RaterChainResult,
) -> dict[str, str]:
    """用已产出的 `RaterChainResult` 回放该评委链 select / extract / score 三个阶段的 prompt。"""
    state = replace(
        _resolve_state(request),
        selected_unit_ids=list(chain.selected_unit_ids),
        evidence_unit_ids=list(chain.evidence_unit_ids),
    )
    return {
        "select": _select_prompt(state, templates),
        "extract": _extract_prompt(state, templates),
        "score": _score_prompt(state, templates),
    }
