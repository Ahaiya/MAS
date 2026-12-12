"""
Rater3 复议：双链分歧时触发。

输入双链各自引用的证据 unit_ids + 各自的判档理由 + 完整原文（DataPackage 全部
单元）+ 量规锚点；**不含双方分数与 confidence**。输出格式与 Rater1/2 的 score
阶段一致（DimensionScore），强制引用证据 unit_ids。Rater3 看得到完整原文，引用
范围是整个 DataPackage，不局限于前两条链各自圈定的证据子集。

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableConfig

from src.agents.llm_call import CallMeta, call_structured, dedupe_ids, reject_out_of_bounds
from src.agents.outputs import AdjudicatedScore
from src.agents.prompt_builders import PromptTarget, build_adjudication_prompt
from src.contracts.configuration import RubricSnapshot
from src.contracts.errors import AdjudicationError
from src.contracts.package import DataPackage
from src.contracts.scoring import DimensionScore, RaterChainResult

DEFAULT_ADJUDICATOR_RATER_ID = "rater_3"


@dataclass(frozen=True)
class AdjudicationInput:
    """Rater3 复议一个观测点所需的上下文。"""

    package: DataPackage
    dimension: dict[str, Any]
    rubric: RubricSnapshot
    chain_a: RaterChainResult
    chain_b: RaterChainResult


def adjudicate(
    request: AdjudicationInput,
    model: BaseChatModel,
    template: ChatPromptTemplate,
    *,
    rater_id: str = DEFAULT_ADJUDICATOR_RATER_ID,
    config: RunnableConfig | None = None,
) -> DimensionScore:
    """Rater3 复议一个观测点：看双链各自的证据 unit_ids 与判档理由 + 完整原文 +
    量规锚点（不看双方分数/confidence），产出自己的 DimensionScore。

    引用范围是整个 package（不是 chain_a/chain_b 各自的证据子集）；越界拒绝。"""
    code = str(request.dimension["code"])
    target = PromptTarget(
        package=request.package,
        dimension=request.dimension,
        scale_levels=request.rubric.scale_levels,
    )
    prompt_text = build_adjudication_prompt(
        target, request.chain_a, request.chain_b, template=template
    )
    output = call_structured(
        model,
        prompt_text,
        AdjudicatedScore,
        meta=CallMeta(stage="adjudicate", code=code, rater_id=rater_id),
        config=config,
    )

    scale_min, scale_max = request.rubric.scale_min, request.rubric.scale_max
    score_val = max(scale_min, min(scale_max, output.proposed_score))

    valid_ids = {unit.id for unit in request.package.units}
    supporting_unit_ids = dedupe_ids(output.supporting_unit_ids)
    reject_out_of_bounds(supporting_unit_ids, valid_ids, rater_id=rater_id, stage="adjudicate")
    if not supporting_unit_ids:
        # 强制引用证据 unit_ids：仲裁分必须可核验，不允许零引用的"裸分数"。
        raise AdjudicationError(
            f"rater '{rater_id}' adjudicate: 未引用任何证据 unit_ids，仲裁输出被拒绝。"
        )

    return DimensionScore(
        score=score_val,
        supporting_unit_ids=supporting_unit_ids,
        rationale=output.rationale,
        confidence=output.confidence,
    )
