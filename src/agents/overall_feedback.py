"""所有指标结束后生成一次可追溯的整体反馈。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import CallMeta, StructuredCall, acall_structured, call_structured
from src.agents.outputs import OverallFeedbackOutput
from src.agents.prompt_builders import model_context, render_payload
from src.contracts.errors import EvidenceOutOfBoundsError, StructuredOutputError
from src.contracts.evaluation import DimResult
from src.contracts.package import DataPackage
from src.contracts.scoring import FeedbackItem, OverallFeedback, PointReference

_CATEGORIES = (
    "observed_activities",
    "demonstrated_strengths",
    "areas_for_improvement",
    "evidence_gaps",
    "next_steps",
)


@dataclass(frozen=True)
class OverallFeedbackInput:
    """请求级最终决定集合。"""

    package: DataPackage
    dims: dict[str, DimResult]


def _build_ref_map(
    request: OverallFeedbackInput,
) -> tuple[dict[tuple[str, str], str], dict[str, tuple[str, str]]]:
    """为每个有效观测点分配本次请求内唯一的 ref_id。

    跨指标唯一时直接使用 point_id（如 'D3-2'），存在跨指标重名时加指标前缀消歧。
    """
    counts = Counter(pid for dim in request.dims.values() for pid in dim.points)
    key_to_ref: dict[tuple[str, str], str] = {}
    ref_to_key: dict[str, tuple[str, str]] = {}
    for dim_id, dim in request.dims.items():
        for point_id in dim.points:
            candidate = point_id if counts[point_id] == 1 else f"{dim_id}/{point_id}"
            if candidate in ref_to_key:
                candidate = f"{dim_id}::{point_id}"
            key_to_ref[(dim_id, point_id)] = candidate
            ref_to_key[candidate] = (dim_id, point_id)
    return key_to_ref, ref_to_key


def _validate(output: OverallFeedbackOutput, request: OverallFeedbackInput) -> OverallFeedback:
    key_to_ref, ref_to_key = _build_ref_map(request)
    points = {(did, pid): p for did, dim in request.dims.items() for pid, p in dim.points.items()}
    covered: set[tuple[str, str]] = set()
    next_gaps: set[tuple[str, str]] = set()
    resolved_categories: dict[str, list[FeedbackItem]] = {}

    for category in _CATEGORIES:
        resolved_items: list[FeedbackItem] = []
        for item in getattr(output, category):
            resolved_refs: list[PointReference] = []
            for ref_id in item.related_points:
                key = ref_to_key.get(ref_id)
                if key is None:
                    raise EvidenceOutOfBoundsError(
                        f"整体反馈关联了无有效决定的观测点：{ref_id}，"
                        "请仅使用输入中的 points[].ref_id。"
                    )
                point = points[key]
                if category == "observed_activities" and not point.unit_ids:
                    raise StructuredOutputError("活动陈述必须关联实际引用材料")
                if (
                    category in ("demonstrated_strengths", "areas_for_improvement")
                    and point.assessment_status != "scored"
                ):
                    raise StructuredOutputError("缺证不能写成已证实能力或短板")
                if category == "evidence_gaps":
                    if point.assessment_status != "insufficient_evidence":
                        raise StructuredOutputError("证据缺口只能关联缺证点")
                    covered.add(key)
                if category == "next_steps" and point.assessment_status == "insufficient_evidence":
                    next_gaps.add(key)
                resolved_refs.append(PointReference(dim_id=key[0], point_id=key[1]))
            resolved_items.append(FeedbackItem(text=item.text, related_points=resolved_refs))
        resolved_categories[category] = resolved_items

    gaps = {key for key, p in points.items() if p.assessment_status == "insufficient_evidence"}
    if covered != gaps:
        missing = sorted(key_to_ref[k] for k in gaps - covered)
        raise StructuredOutputError(
            f"整体反馈的 evidence_gaps 必须覆盖所有证据缺口（遗漏：{missing}）"
        )
    if gaps and not next_gaps:
        raise StructuredOutputError("存在证据缺口时，next_steps 必须至少包含一项针对缺口的补证活动")
    return OverallFeedback(
        observed_activities=resolved_categories["observed_activities"],
        demonstrated_strengths=resolved_categories["demonstrated_strengths"],
        areas_for_improvement=resolved_categories["areas_for_improvement"],
        evidence_gaps=resolved_categories["evidence_gaps"],
        next_steps=resolved_categories["next_steps"],
    )


def build_overall_feedback_prompt(
    request: OverallFeedbackInput, template: ChatPromptTemplate
) -> ChatPromptValue:
    """渲染仅含最终判断的请求级反馈消息。"""
    key_to_ref, _ = _build_ref_map(request)
    return render_payload(
        template,
        {
            "context": model_context(request.package, []),
            "dims": [
                {
                    "dim_id": dim.dim_id,
                    "dim_name": dim.dim_name,
                    "evidence_coverage": dim.evidence_coverage,
                    "points": [
                        {
                            "ref_id": key_to_ref[(dim.dim_id, p.point_id)],
                            **p.model_dump(
                                mode="json",
                                include={
                                    "point_name",
                                    "assessment_status",
                                    "rationale",
                                    "evidence_gap",
                                    "unit_ids",
                                    "feedback",
                                },
                            ),
                        }
                        for p in dim.points.values()
                    ],
                }
                for dim in request.dims.values()
                if dim.points
            ],
        },
    )


def build_overall_feedback_chain(
    model: BaseChatModel,
    template: ChatPromptTemplate,
) -> Runnable[OverallFeedbackInput, OverallFeedback]:
    """构建请求级反馈 Runnable，共用同步和异步校验。"""

    def run(request: OverallFeedbackInput, config: RunnableConfig) -> OverallFeedback:
        return call_structured(
            model,
            StructuredCall(
                prompt=build_overall_feedback_prompt(request, template),
                output_type=OverallFeedbackOutput,
                meta=CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback"),
                validate=lambda output: _validate(output, request),
                validation_retries=2,
            ),
            config=config,
        )

    async def arun(request: OverallFeedbackInput, config: RunnableConfig) -> OverallFeedback:
        return await acall_structured(
            model,
            StructuredCall(
                prompt=build_overall_feedback_prompt(request, template),
                output_type=OverallFeedbackOutput,
                meta=CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback"),
                validate=lambda output: _validate(output, request),
                validation_retries=2,
            ),
            config=config,
        )

    return RunnableLambda(run, afunc=arun)
