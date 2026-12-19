"""双链状态或分数不同时，仲裁根据整包、档位和匿名最终引用独立判断。"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from src.agents.llm_call import (
    CallMeta,
    StructuredCall,
    acall_structured,
    call_structured,
    reject_out_of_bounds,
)
from src.agents.outputs import AdjudicatedScore
from src.agents.prompt_builders import PromptTarget, build_adjudication_prompt
from src.contracts.errors import StructuredOutputError
from src.contracts.package import DataPackage
from src.contracts.rubric import Point, Scale
from src.contracts.scoring import PointScore, RaterChainResult

DEFAULT_ADJUDICATOR_RATER_ID = "rater_3"


@dataclass(frozen=True)
class AdjudicationInput:
    """仲裁读取完整材料和匿名最终引用并集，独立给出判断。"""

    package: DataPackage
    point: Point
    scale: Scale
    chain_a: RaterChainResult
    chain_b: RaterChainResult | None = None


def _prompt_text(request: AdjudicationInput, template: ChatPromptTemplate) -> ChatPromptValue:
    target = PromptTarget(
        package=request.package,
        point=request.point,
        scale=request.scale,
    )
    return build_adjudication_prompt(target, request.chain_a, request.chain_b, template=template)


def _validate_and_build(
    request: AdjudicationInput, output: AdjudicatedScore, *, rater_id: str
) -> PointScore:
    score_val = output.proposed_score
    if score_val is not None and not request.scale.min <= score_val <= request.scale.max:
        raise StructuredOutputError("仲裁评分超出当前量表范围")

    valid_ids = {unit.id for unit in request.package.units}
    supporting_unit_ids = output.supporting_unit_ids
    reject_out_of_bounds(supporting_unit_ids, valid_ids, rater_id=rater_id, stage="adjudicate")

    return PointScore(
        proposed_score=score_val,
        assessment_status=output.assessment_status,
        evidence_gap=output.evidence_gap,
        supporting_unit_ids=[u.id for u in request.package.units if u.id in supporting_unit_ids],
        rationale=output.rationale,
    )


def build_adjudicator_chain(
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    rater_id: str = DEFAULT_ADJUDICATOR_RATER_ID,
) -> Runnable[AdjudicationInput, PointScore]:
    """构建 Rater3 复议 LCEL Runnable，同时支持同步 `.batch` 与异步 `.abatch`。"""

    def _run(request: AdjudicationInput, config: RunnableConfig) -> PointScore:
        return call_structured(
            model,
            StructuredCall(
                prompt=_prompt_text(request, template),
                output_type=AdjudicatedScore,
                meta=CallMeta(stage="adjudicate", point_id=request.point.id, rater_id=rater_id),
                validate=lambda output: _validate_and_build(request, output, rater_id=rater_id),
                validation_retries=2,
            ),
            config=config,
        )

    async def _arun(request: AdjudicationInput, config: RunnableConfig) -> PointScore:
        return await acall_structured(
            model,
            StructuredCall(
                prompt=_prompt_text(request, template),
                output_type=AdjudicatedScore,
                meta=CallMeta(stage="adjudicate", point_id=request.point.id, rater_id=rater_id),
                validate=lambda output: _validate_and_build(request, output, rater_id=rater_id),
                validation_retries=2,
            ),
            config=config,
        )

    return RunnableLambda(_run, afunc=_arun)


def adjudicate(
    request: AdjudicationInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    rater_id: str = DEFAULT_ADJUDICATOR_RATER_ID,
    config: RunnableConfig | None = None,
) -> PointScore:
    """仲裁读取完整材料和匿名最终引用并集，独立给出判断。"""
    return build_adjudicator_chain(model, template, rater_id=rater_id).invoke(
        request, config=config
    )
