"""
单 Rater 完整链：select → extract → score，产出 RaterChainResult。

评委链只在这里定义一份，组装成 LCEL `Runnable`（同步与异步共用同一套代码）。
Engine 用 `build_rater_chain()` 执行评价，CLI `prompt` 命令用 `render_rater_prompts()`
回放同一套提示词组装逻辑。

一个 Rater 三趟共用同一个模型，不拆分；取证与评分是两次独立 LLM 调用，保证证据
先于分数生成。Select 仅排除明确无关的完整预览；各阶段的越界引用都明确拒绝。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace

from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import (
    CallMeta,
    StructuredCall,
    acall_structured,
    call_structured,
    mark_skipped,
    reject_out_of_bounds,
)
from src.agents.outputs import EvidenceUnits, ExcludedUnits, RaterScore
from src.agents.prompt_builders import (
    PromptTarget,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.errors import (
    DeadlineExceededError,
    EvaluationCancelledError,
    EvaluationError,
    InputRejectedError,
    StructuredOutputError,
)
from src.contracts.package import DataPackage
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import PointScore, RaterChainResult
from src.policies.admission import estimate_text_tokens

_LOG = logging.getLogger("src.agents.rater")
DEFAULT_SELECT_PREVIEW_BYTES = 400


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
    dim: Dim
    scale: Scale
    guidance: str
    preview_bytes: int = DEFAULT_SELECT_PREVIEW_BYTES
    select_skip_tokens: int = 24000


@dataclass(frozen=True)
class _ChainState:
    request: RaterInput
    point: Point
    selection_mode: str = "all"
    excluded_unit_ids: list[int] = field(default_factory=list)
    selected_unit_ids: list[int] = field(default_factory=list)
    evidence_unit_ids: list[int] = field(default_factory=list)


def _resolve_state(request: RaterInput) -> _ChainState:
    point = request.dim.get_point(request.point_id)
    if point is None:
        raise EvaluationError(f"观测点 '{request.point_id}' 不在量规里")
    return _ChainState(request=request, point=point)


def _prompt_target(state: _ChainState) -> PromptTarget:
    return PromptTarget(
        package=state.request.package,
        point=state.point,
        scale=state.request.scale,
    )


def _select_prompt(state: _ChainState, templates: RaterTemplates) -> ChatPromptValue:
    # 指标解释和评阅指引只进选段与取证：这两步判相关性；判档阶段不给，避免与档位描述争依据。
    return build_rater_select_prompt(
        _prompt_target(state),
        templates.select,
        dim_description=state.request.dim.description,
        guidance=state.request.guidance,
        preview_bytes=state.request.preview_bytes,
    )


def _extract_prompt(state: _ChainState, templates: RaterTemplates) -> ChatPromptValue:
    return build_rater_extraction_prompt(
        _prompt_target(state),
        state.selected_unit_ids,
        templates.extraction,
        dim_description=state.request.dim.description,
        guidance=state.request.guidance,
    )


def _score_prompt(state: _ChainState, templates: RaterTemplates) -> ChatPromptValue:
    return build_rater_scoring_prompt(
        _prompt_target(state),
        state.evidence_unit_ids,
        templates.scoring,
    )


def _filter_selected(state: _ChainState, output: ExcludedUnits) -> _ChainState:
    package = state.request.package
    excluded = set(output.excluded_unit_ids)
    reject_out_of_bounds(
        output.excluded_unit_ids, {u.id for u in package.units}, rater_id="select", stage="select"
    )
    truncated_excluded = [
        u.id
        for u in package.units
        if u.id in excluded and len(u.markdown.encode("utf-8")) > state.request.preview_bytes
    ]
    if truncated_excluded:
        raise StructuredOutputError(
            f"不能排除预览已截断的单元：{truncated_excluded}，只能从 excludable_unit_ids 中排除。"
        )
    return replace(
        state,
        selection_mode="exclude",
        excluded_unit_ids=[u.id for u in package.units if u.id in excluded],
        selected_unit_ids=[u.id for u in package.units if u.id not in excluded],
    )


def _all_candidate_state(state: _ChainState) -> _ChainState:
    return replace(state, selected_unit_ids=[u.id for u in state.request.package.units])


def _skip_select(state: _ChainState, templates: RaterTemplates) -> bool:
    budget = state.request.select_skip_tokens
    return (
        budget > 0
        and estimate_text_tokens(
            _extract_prompt(_all_candidate_state(state), templates).to_string()
        )
        <= budget
    )


def _validate_evidence(state: _ChainState, output: EvidenceUnits, *, rater_id: str) -> _ChainState:
    evidence = [u.id for u in state.request.package.units if u.id in output.evidence_unit_ids]
    reject_out_of_bounds(
        output.evidence_unit_ids, set(state.selected_unit_ids), rater_id=rater_id, stage="extract"
    )
    return replace(state, evidence_unit_ids=evidence)


def _build_chain_result(
    state: _ChainState, output: RaterScore, *, rater_id: str
) -> RaterChainResult:
    scale = state.request.scale
    score_val = output.proposed_score
    if score_val is not None and not scale.min <= score_val <= scale.max:
        raise StructuredOutputError("模型评分超出当前量表范围")
    supporting = [u.id for u in state.request.package.units if u.id in output.supporting_unit_ids]
    reject_out_of_bounds(
        output.supporting_unit_ids, set(state.evidence_unit_ids), rater_id=rater_id, stage="score"
    )
    return RaterChainResult(
        rater_id=rater_id,
        point_id=state.request.point_id,
        selected_unit_ids=state.selected_unit_ids,
        evidence_unit_ids=state.evidence_unit_ids,
        selection_mode="all" if state.selection_mode == "all" else "exclude",
        excluded_unit_ids=state.excluded_unit_ids,
        decision=PointScore(
            proposed_score=score_val,
            assessment_status=output.assessment_status,
            evidence_gap=output.evidence_gap,
            supporting_unit_ids=supporting,
            rationale=output.rationale,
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
        if _skip_select(state, templates):
            mark_skipped(config, stage="select", point_id=state.request.point_id, rater_id=rater_id)
            return _all_candidate_state(state)
        try:
            return call_structured(
                model,
                StructuredCall(
                    prompt=_select_prompt(state, templates),
                    output_type=ExcludedUnits,
                    meta=CallMeta(
                        stage="select", point_id=state.request.point_id, rater_id=rater_id
                    ),
                    validate=lambda output: _filter_selected(state, output),
                ),
                config=config,
            )
        except (EvaluationCancelledError, DeadlineExceededError, InputRejectedError):
            raise
        except Exception as exc:
            # 初筛仅用于降噪优化；重试后仍失败时显式回退全包直通，保留 select 失败追踪供审计。
            _LOG.warning(
                "select_fallback_all point_id=%s rater=%s code=%s",
                state.request.point_id,
                rater_id,
                getattr(exc, "code", type(exc).__name__),
                extra={"code": str(getattr(exc, "code", "EVALUATION_ERROR"))},
            )
            return _all_candidate_state(state)

    async def aselect_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        if _skip_select(state, templates):
            mark_skipped(config, stage="select", point_id=state.request.point_id, rater_id=rater_id)
            return _all_candidate_state(state)
        try:
            return await acall_structured(
                model,
                StructuredCall(
                    prompt=_select_prompt(state, templates),
                    output_type=ExcludedUnits,
                    meta=CallMeta(
                        stage="select", point_id=state.request.point_id, rater_id=rater_id
                    ),
                    validate=lambda output: _filter_selected(state, output),
                ),
                config=config,
            )
        except (EvaluationCancelledError, DeadlineExceededError, InputRejectedError):
            raise
        except Exception as exc:
            # 异步路径执行相同的初筛显式回退规则。
            _LOG.warning(
                "select_fallback_all point_id=%s rater=%s code=%s",
                state.request.point_id,
                rater_id,
                getattr(exc, "code", type(exc).__name__),
                extra={"code": str(getattr(exc, "code", "EVALUATION_ERROR"))},
            )
            return _all_candidate_state(state)

    def extract_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        if not state.selected_unit_ids:
            mark_skipped(
                config, stage="extract", point_id=state.request.point_id, rater_id=rater_id
            )
            return state
        return call_structured(
            model,
            StructuredCall(
                prompt=_extract_prompt(state, templates),
                output_type=EvidenceUnits,
                meta=CallMeta(stage="extract", point_id=state.request.point_id, rater_id=rater_id),
                validate=lambda output: _validate_evidence(state, output, rater_id=rater_id),
            ),
            config=config,
        )

    async def aextract_step(state: _ChainState, config: RunnableConfig) -> _ChainState:
        if not state.selected_unit_ids:
            mark_skipped(
                config, stage="extract", point_id=state.request.point_id, rater_id=rater_id
            )
            return state
        return await acall_structured(
            model,
            StructuredCall(
                prompt=_extract_prompt(state, templates),
                output_type=EvidenceUnits,
                meta=CallMeta(stage="extract", point_id=state.request.point_id, rater_id=rater_id),
                validate=lambda output: _validate_evidence(state, output, rater_id=rater_id),
            ),
            config=config,
        )

    def score_step(state: _ChainState, config: RunnableConfig) -> RaterChainResult:
        if not state.evidence_unit_ids:
            mark_skipped(config, stage="score", point_id=state.request.point_id, rater_id=rater_id)
            return _build_chain_result(
                state,
                RaterScore(
                    assessment_status="insufficient_evidence",
                    proposed_score=None,
                    supporting_unit_ids=[],
                    rationale="本次取证未找到可用于该观测点的材料",
                    evidence_gap=f"缺少能直接说明『{state.point.name}』的作品片段或操作记录",
                ),
                rater_id=rater_id,
            )
        return call_structured(
            model,
            StructuredCall(
                prompt=_score_prompt(state, templates),
                output_type=RaterScore,
                meta=CallMeta(stage="score", point_id=state.request.point_id, rater_id=rater_id),
                validate=lambda output: _build_chain_result(state, output, rater_id=rater_id),
            ),
            config=config,
        )

    async def ascore_step(state: _ChainState, config: RunnableConfig) -> RaterChainResult:
        if not state.evidence_unit_ids:
            mark_skipped(config, stage="score", point_id=state.request.point_id, rater_id=rater_id)
            return _build_chain_result(
                state,
                RaterScore(
                    assessment_status="insufficient_evidence",
                    proposed_score=None,
                    supporting_unit_ids=[],
                    rationale="本次取证未找到可用于该观测点的材料",
                    evidence_gap=f"缺少能直接说明『{state.point.name}』的作品片段或操作记录",
                ),
                rater_id=rater_id,
            )
        return await acall_structured(
            model,
            StructuredCall(
                prompt=_score_prompt(state, templates),
                output_type=RaterScore,
                meta=CallMeta(stage="score", point_id=state.request.point_id, rater_id=rater_id),
                validate=lambda output: _build_chain_result(state, output, rater_id=rater_id),
            ),
            config=config,
        )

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
) -> dict[str, ChatPromptValue]:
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
