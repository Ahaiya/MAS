"""
Rater3 复议：双链分歧时触发。

输入双链各自引用的证据 unit_ids + 各自的判档理由 + 完整原文（DataPackage 全部
单元）+ 档位描述；**不含双方分数与 confidence**。输出格式与 Rater1/2 的 score
阶段一致（PointScore），强制引用证据 unit_ids。Rater3 看得到完整原文，引用
范围是整个 DataPackage，不局限于前两条链各自圈定的证据子集。
"""

from __future__ import annotations

from dataclasses import dataclass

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
from src.agents.outputs import AdjudicatedScore
from src.agents.prompt_builders import PromptTarget, build_adjudication_prompt
from src.contracts.errors import AdjudicationError
from src.contracts.package import DataPackage
from src.contracts.rubric import Point, Scale
from src.contracts.scoring import PointScore, RaterChainResult

DEFAULT_ADJUDICATOR_RATER_ID = "rater_3"


@dataclass(frozen=True)
class AdjudicationInput:
    """Rater3 复议一个观测点所需的上下文。"""

    package: DataPackage
    point: Point
    scale: Scale
    chain_a: RaterChainResult
    chain_b: RaterChainResult


def _prompt_text(request: AdjudicationInput, template: ChatPromptTemplate) -> str:
    target = PromptTarget(
        package=request.package,
        point=request.point,
        scale=request.scale,
    )
    return build_adjudication_prompt(target, request.chain_a, request.chain_b, template=template)


def _validate_and_build(
    request: AdjudicationInput, output: AdjudicatedScore, *, rater_id: str
) -> PointScore:
    score_val = max(request.scale.min, min(request.scale.max, output.proposed_score))

    valid_ids = {unit.id for unit in request.package.units}
    supporting_unit_ids = dedupe_ids(output.supporting_unit_ids)
    reject_out_of_bounds(supporting_unit_ids, valid_ids, rater_id=rater_id, stage="adjudicate")
    if not supporting_unit_ids:
        # 强制引用证据 unit_ids：仲裁分必须可核验，不允许零引用的"裸分数"。
        raise AdjudicationError(
            f"rater '{rater_id}' adjudicate: 未引用任何证据 unit_ids，仲裁输出被拒绝。"
        )

    return PointScore(
        score=score_val,
        supporting_unit_ids=supporting_unit_ids,
        rationale=output.rationale,
        confidence=output.confidence,
    )


def build_adjudicator_chain(
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    rater_id: str = DEFAULT_ADJUDICATOR_RATER_ID,
) -> Runnable[AdjudicationInput, PointScore]:
    """构建 Rater3 复议 LCEL Runnable，同时支持同步 `.batch` 与异步 `.abatch`。"""

    def _run(request: AdjudicationInput, config: RunnableConfig) -> PointScore:
        output = call_structured(
            model,
            _prompt_text(request, template),
            AdjudicatedScore,
            meta=CallMeta(stage="adjudicate", point_id=request.point.id, rater_id=rater_id),
            config=config,
        )
        return _validate_and_build(request, output, rater_id=rater_id)

    async def _arun(request: AdjudicationInput, config: RunnableConfig) -> PointScore:
        output = await acall_structured(
            model,
            _prompt_text(request, template),
            AdjudicatedScore,
            meta=CallMeta(stage="adjudicate", point_id=request.point.id, rater_id=rater_id),
            config=config,
        )
        return _validate_and_build(request, output, rater_id=rater_id)

    return RunnableLambda(_run, afunc=_arun)


def adjudicate(
    request: AdjudicationInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    rater_id: str = DEFAULT_ADJUDICATOR_RATER_ID,
    config: RunnableConfig | None = None,
) -> PointScore:
    """Rater3 复议一个观测点：看双链各自的证据 unit_ids 与判档理由 + 完整原文 +
    档位描述（不看双方分数/confidence），产出自己的 PointScore。

    引用范围是整个 package（不是 chain_a/chain_b 各自的证据子集）；越界拒绝。"""
    return build_adjudicator_chain(model, template, rater_id=rater_id).invoke(
        request, config=config
    )
