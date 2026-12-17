"""所有指标结束后生成一次可追溯的整体反馈。"""

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import CallMeta, acall_structured, call_structured, validation_trace
from src.agents.prompt_builders import model_context, render_payload
from src.contracts.errors import EvidenceOutOfBoundsError, StructuredOutputError
from src.contracts.evaluation import DimResult
from src.contracts.package import DataPackage
from src.contracts.scoring import OverallFeedback


@dataclass(frozen=True)
class OverallFeedbackInput:
    """请求级最终决定集合。"""

    package: DataPackage
    dims: dict[str, DimResult]


def _validate(output: OverallFeedback, request: OverallFeedbackInput) -> OverallFeedback:
    points = {(did, pid): p for did, dim in request.dims.items() for pid, p in dim.points.items()}
    covered = set()
    next_gaps = set()
    for category in type(output).model_fields:
        for item in getattr(output, category):
            for ref in item.related_points:
                key = (ref.dim_id, ref.point_id)
                if key not in points:
                    raise EvidenceOutOfBoundsError("整体反馈关联了无有效决定的观测点")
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
    gaps = {key for key, p in points.items() if p.assessment_status == "insufficient_evidence"}
    if covered != gaps or (gaps and not next_gaps):
        raise StructuredOutputError("整体反馈必须覆盖所有证据缺口并提出补证活动")
    return output


def build_overall_feedback_prompt(
    request: OverallFeedbackInput, template: ChatPromptTemplate
) -> ChatPromptValue:
    """渲染仅含最终判断的请求级反馈消息。"""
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
                        p.model_dump(
                            mode="json",
                            include={
                                "point_id",
                                "point_name",
                                "assessment_status",
                                "rationale",
                                "evidence_gap",
                                "unit_ids",
                                "feedback",
                            },
                        )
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
        output = call_structured(
            model,
            build_overall_feedback_prompt(request, template),
            OverallFeedback,
            meta=CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback"),
            config=config,
        )
        with validation_trace(
            config, CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback")
        ):
            return _validate(output, request)

    async def arun(request: OverallFeedbackInput, config: RunnableConfig) -> OverallFeedback:
        output = await acall_structured(
            model,
            build_overall_feedback_prompt(request, template),
            OverallFeedback,
            meta=CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback"),
            config=config,
        )
        with validation_trace(
            config, CallMeta(stage="overall_feedback", point_id=None, rater_id="overall_feedback")
        ):
            return _validate(output, request)

    return RunnableLambda(run, afunc=arun)
