"""
二级指标反馈生成：聚合 + 雷达数据 + 每观测点文字反馈，产出 feedback.json 的
内容；并把双链完整证据 + 最终决策整理成 rater_chains.json 的内容（审计用）。

"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs

from src.agents.prompt_builders import PromptTarget, build_feedback_prompt
from src.agents.tracing import call_metadata
from src.contracts.errors import EvaluationError
from src.contracts.package import DataPackage
from src.contracts.reports import (
    FeedbackReport,
    PointFeedback,
    RadarPoint,
    RaterChainsReport,
)
from src.contracts.rubric import Dim, Scale
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.policies.aggregation import aggregate_final_decisions


@dataclass(frozen=True)
class FeedbackInput:
    """生成二级指标反馈报告所需的输入。"""

    package: DataPackage
    decisions: Sequence[FinalDecision]
    dim: Dim
    scale: Scale


def build_radar_data(decisions: Sequence[FinalDecision]) -> list[RadarPoint]:
    """雷达图数据：各观测点分数数组，按 `point_id` 排序，供下游渲染。"""
    return [
        RadarPoint(point_id=d.point_id, score=d.final_score)
        for d in sorted(decisions, key=lambda d: d.point_id)
    ]


def generate_feedback_text(
    target: PromptTarget,
    decision: FinalDecision,
    model: BaseChatModel,
    *,
    template: ChatPromptTemplate,
    config: RunnableConfig | None = None,
) -> str:
    """调用 LLM，基于最终分 + 引用证据全文，为一个观测点生成学生可读的文字反馈。"""
    prompt_text = build_feedback_prompt(target, decision, template)
    call_config = merge_configs(
        config,
        RunnableConfig(metadata=call_metadata(stage="feedback", point_id=decision.point_id)),
    )
    text = (model | StrOutputParser()).invoke(prompt_text, config=call_config)
    return text.strip()


def build_feedback_report(
    request: FeedbackInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    config: RunnableConfig | None = None,
) -> FeedbackReport:
    """产出 feedback.json 的完整内容：二级指标分 + 雷达 + 各观测点反馈（证据存 unit_ids）。"""
    points_out: dict[str, PointFeedback] = {}
    for decision in sorted(request.decisions, key=lambda d: d.point_id):
        point = request.dim.get_point(decision.point_id)
        if point is None:
            raise EvaluationError(f"观测点 '{decision.point_id}' 不在量规里")
        target = PromptTarget(
            package=request.package,
            point=point,
            scale=request.scale,
        )
        points_out[decision.point_id] = PointFeedback(
            final_score=decision.final_score,
            source=decision.source,
            implicit=point.implicit,
            unit_ids=list(decision.unit_ids),
            feedback=generate_feedback_text(
                target,
                decision,
                model,
                template=template,
                config=config,
            ),
        )

    return FeedbackReport(
        dim_score=aggregate_final_decisions(
            list(request.decisions), {p.id: p.weight for p in request.dim.points}
        ),
        radar=build_radar_data(request.decisions),
        points=points_out,
    )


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
