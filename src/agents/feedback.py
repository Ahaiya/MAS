"""
二级指标反馈生成：聚合 + 雷达数据 + 每观测点文字反馈，产出 feedback.json 的
内容；并把双链完整证据 + 最终决策整理成 rater_chains.json 的内容（审计用）。

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import Callbacks
from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableConfig

from src.agents.prompt_builders import build_feedback_prompt
from src.agents.tracing import call_metadata
from src.contracts.configuration import RubricSnapshot
from src.contracts.package import DataPackage
from src.contracts.reports import (
    DimensionFeedback,
    FeedbackReport,
    RadarPoint,
    RaterChainsReport,
)
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.policies.aggregation import aggregate_final_decisions


def build_radar_data(decisions: Sequence[FinalDecision]) -> list[RadarPoint]:
    """雷达图数据：各观测点分数数组，按 code 排序，供下游渲染。"""
    return [
        RadarPoint(code=d.code, score=d.final_score)
        for d in sorted(decisions, key=lambda d: d.code)
    ]


def generate_feedback_text(
    package: DataPackage,
    decision: FinalDecision,
    dimension: dict[str, Any],
    scale_levels: dict[int, str],
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    callbacks: Callbacks = None,
) -> str:
    """调用 LLM，基于最终分 + 引用证据全文，为一个观测点生成学生可读的文字反馈。"""
    prompt_text = build_feedback_prompt(package, decision, dimension, scale_levels, template)
    config = RunnableConfig(
        callbacks=callbacks, metadata=call_metadata(stage="feedback", code=decision.code)
    )
    text = (model | StrOutputParser()).invoke(prompt_text, config=config)
    return text.strip()


def build_feedback_report(
    package: DataPackage,
    decisions: Sequence[FinalDecision],
    rubric: RubricSnapshot,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    callbacks: Callbacks = None,
) -> FeedbackReport:
    """产出 feedback.json 的完整内容：二级指标分 + 雷达 + 各观测点
    final_score/source/证据 unit_ids/文字反馈（证据存 unit_ids，不存复述原文）。"""
    dimensions_out: dict[str, DimensionFeedback] = {}
    for decision in sorted(decisions, key=lambda d: d.code):
        dimension = rubric.get_dimension(decision.code)
        if dimension is None:
            raise ValueError(f"观测点 '{decision.code}' 不在量规里")
        dimensions_out[decision.code] = DimensionFeedback(
            final_score=decision.final_score,
            source=decision.source,
            unit_ids=list(decision.unit_ids),
            feedback=generate_feedback_text(
                package,
                decision,
                dimension,
                rubric.scale_levels,
                model,
                template,
                callbacks=callbacks,
            ),
        )

    return FeedbackReport(
        primary_score=aggregate_final_decisions(
            list(decisions), {d["code"]: d["weight"] for d in rubric.dimensions}
        ),
        radar=build_radar_data(decisions),
        dimensions=dimensions_out,
    )


def build_rater_chains_report(
    chains_a: Sequence[RaterChainResult],
    chains_b: Sequence[RaterChainResult],
    decisions: Sequence[FinalDecision],
) -> RaterChainsReport:
    """产出 rater_chains.json 的完整内容：双链完整证据（各自 rationale/confidence
    俱全）+ 最终决策（source 标记哪些经过仲裁），审计用。"""
    all_chains = sorted(list(chains_a) + list(chains_b), key=lambda c: (c.code, c.rater_id))
    return RaterChainsReport(
        chains=all_chains,
        final_decisions=sorted(decisions, key=lambda d: d.code),
    )
