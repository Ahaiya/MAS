"""
二级指标反馈生成：聚合 + 雷达数据 + 每观测点文字反馈，产出 feedback.json 的
内容；并把双链完整证据 + 最终决策整理成 rater_chains.json 的内容（审计用）。

各观测点的文字反馈通过 LCEL `.batch` / `.abatch` 并行生成；单个观测点反馈生成失败时
保留其最终分与证据编号，并在 `PointFeedback.feedback_error` 标明原因，不丢失已有分数。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import CallMeta, StructuredCall, acall_structured, call_structured
from src.agents.outputs import PointFeedbackOutput
from src.agents.prompt_builders import PromptTarget, build_feedback_prompt
from src.contracts.errors import (
    DeadlineExceededError,
    EvaluationCancelledError,
    EvaluationError,
)
from src.contracts.package import DataPackage
from src.contracts.reports import (
    FeedbackReport,
    PointFeedback,
    RadarPoint,
    RaterChainsReport,
)
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.policies.aggregation import aggregate_final_decisions


@dataclass(frozen=True)
class FeedbackInput:
    """生成二级指标反馈报告所需的输入。"""

    package: DataPackage
    decisions: Sequence[FinalDecision]
    dim: Dim
    scale: Scale


@dataclass(frozen=True)
class PointFeedbackInput:
    """单个观测点生成文字反馈所需的输入。"""

    target: PromptTarget
    decision: FinalDecision


def build_radar_data(decisions: Sequence[FinalDecision]) -> list[RadarPoint]:
    """雷达图数据：各观测点分数数组，按 `point_id` 排序，供下游渲染。"""
    return [
        RadarPoint(point_id=d.point_id, score=d.final_score)
        for d in sorted(decisions, key=lambda d: d.point_id)
        if d.final_score is not None
    ]


def build_feedback_chain(
    model: BaseChatModel,
    template: ChatPromptTemplate,
) -> Runnable[PointFeedbackInput, str]:
    """构建单观测点反馈生成的 LCEL Runnable，同时支持 `.batch` 与 `.abatch`。"""

    def _run(item: PointFeedbackInput, config: RunnableConfig) -> str:
        prompt_text = build_feedback_prompt(item.target, item.decision, template)
        return call_structured(
            model,
            StructuredCall(
                prompt=prompt_text,
                output_type=PointFeedbackOutput,
                meta=CallMeta(stage="feedback", point_id=item.decision.point_id),
            ),
            config=config,
        ).feedback

    async def _arun(item: PointFeedbackInput, config: RunnableConfig) -> str:
        prompt_text = build_feedback_prompt(item.target, item.decision, template)
        return (
            await acall_structured(
                model,
                StructuredCall(
                    prompt=prompt_text,
                    output_type=PointFeedbackOutput,
                    meta=CallMeta(stage="feedback", point_id=item.decision.point_id),
                ),
                config=config,
            )
        ).feedback

    return RunnableLambda(_run, afunc=_arun)


def generate_feedback_text(
    target: PromptTarget,
    decision: FinalDecision,
    model: BaseChatModel,
    *,
    template: ChatPromptTemplate,
    config: RunnableConfig | None = None,
) -> str:
    """调用 LLM，基于最终分 + 引用证据全文，为一个观测点生成学生可读的文字反馈。"""
    return build_feedback_chain(model, template).invoke(
        PointFeedbackInput(target=target, decision=decision), config=config
    )


def _prepare_feedback_items(
    request: FeedbackInput,
) -> list[tuple[FinalDecision, Point, PointFeedbackInput]]:
    items: list[tuple[FinalDecision, Point, PointFeedbackInput]] = []
    for decision in sorted(request.decisions, key=lambda d: d.point_id):
        point = request.dim.get_point(decision.point_id)
        if point is None:
            raise EvaluationError(f"观测点 '{decision.point_id}' 不在量规里")
        target = PromptTarget(
            package=request.package,
            point=point,
            scale=request.scale,
        )
        items.append((decision, point, PointFeedbackInput(target=target, decision=decision)))
    return items


def _assemble_feedback_report(
    request: FeedbackInput,
    items: Sequence[tuple[FinalDecision, Point, PointFeedbackInput]],
    outcomes: Sequence[Any],
) -> FeedbackReport:
    points_out: dict[str, PointFeedback] = {}
    for (decision, point, _item), outcome in zip(items, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            # 取消和整体截止时间属于请求级中止信号，不进入单点失败隔离。
            if not isinstance(outcome, Exception) or isinstance(
                outcome, (EvaluationCancelledError, DeadlineExceededError)
            ):
                raise outcome
            # 失败隔离边界：单观测点反馈异常保留已产出的分数与证据，仅标记 feedback_error
            points_out[decision.point_id] = PointFeedback(
                final_score=decision.final_score,
                assessment_status=decision.assessment_status,
                evidence_gap=decision.evidence_gap,
                source=decision.source,
                agreement=decision.agreement,
                implicit=point.implicit,
                unit_ids=list(decision.unit_ids),
                feedback=None,
                feedback_error=str(outcome),
            )
            continue
        points_out[decision.point_id] = PointFeedback(
            final_score=decision.final_score,
            assessment_status=decision.assessment_status,
            evidence_gap=decision.evidence_gap,
            source=decision.source,
            agreement=decision.agreement,
            implicit=point.implicit,
            unit_ids=list(decision.unit_ids),
            feedback=str(outcome),
        )
    return FeedbackReport(
        dim_score=aggregate_final_decisions(
            list(request.decisions), {p.id: p.weight for p in request.dim.points}
        ),
        evidence_coverage=sum(
            p.weight
            for p in request.dim.points
            if any(d.point_id == p.id and d.final_score is not None for d in request.decisions)
        )
        / sum(p.weight for p in request.dim.points),
        scored_points=sum(d.final_score is not None for d in request.decisions),
        insufficient_evidence_points=sum(d.final_score is None for d in request.decisions),
        radar=build_radar_data(request.decisions),
        points=points_out,
    )


def build_feedback_report(
    request: FeedbackInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    config: RunnableConfig | None = None,
) -> FeedbackReport:
    """产出 feedback.json 的完整内容：二级指标分 + 雷达 + 各观测点并行生成的文字反馈。"""
    items = _prepare_feedback_items(request)
    chain = build_feedback_chain(model, template)
    outcomes = chain.batch([item for _, _, item in items], config=config, return_exceptions=True)
    return _assemble_feedback_report(request, items, outcomes)


async def abuild_feedback_report(
    request: FeedbackInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    config: RunnableConfig | None = None,
) -> FeedbackReport:
    """异步版 `build_feedback_report`：通过 `.abatch` 并行生成各观测点文字反馈。"""
    items = _prepare_feedback_items(request)
    chain = build_feedback_chain(model, template)
    outcomes = await chain.abatch(
        [item for _, _, item in items], config=config, return_exceptions=True
    )
    return _assemble_feedback_report(request, items, outcomes)


def build_rater_chains_report(
    chains_a: Sequence[RaterChainResult],
    chains_b: Sequence[RaterChainResult],
    decisions: Sequence[FinalDecision],
) -> RaterChainsReport:
    """产出 rater_chains.json 的完整内容：双链完整证据 + 最终决策，审计用。"""
    all_chains = sorted(list(chains_a) + list(chains_b), key=lambda c: (c.point_id, c.rater_id))
    return RaterChainsReport(
        chains=all_chains,
        final_decisions=sorted(decisions, key=lambda d: d.point_id),
    )
