"""
双链比较：一致直接决策（source=consensus），分歧触发 Rater3 仲裁（source=adjudicated）。

"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableConfig

from src.agents import adjudicator
from src.agents.adjudicator import AdjudicationInput
from src.contracts.configuration import AdjudicationPolicy
from src.contracts.errors import AdjudicationError, EvaluationError
from src.contracts.package import DataPackage
from src.contracts.rubric import Dim, Scale
from src.contracts.scoring import FinalDecision, RaterChainResult, ScoreSource
from src.policies.adjudication import needs_adjudication


@dataclass(frozen=True)
class AdjudicatorRuntime:
    """触发仲裁时才用到的模型与提示词模板。"""

    model: BaseChatModel
    template: ChatPromptTemplate


@dataclass(frozen=True)
class ReconcileInput:
    """双链比较所需的全部输入。"""

    package: DataPackage
    chains_a: Sequence[RaterChainResult]
    chains_b: Sequence[RaterChainResult]
    dim: Dim
    scale: Scale
    policy: AdjudicationPolicy


def _by_point_id(chains: Sequence[RaterChainResult]) -> dict[str, RaterChainResult]:
    return {c.point_id: c for c in chains}


def reconcile(
    request: ReconcileInput,
    *,
    adjudicator_runtime: AdjudicatorRuntime | None = None,
    config: RunnableConfig | None = None,
) -> list[FinalDecision]:
    """比较两条 Rater 链，逐观测点产出唯一 FinalDecision。

    未触发仲裁规则的观测点 → source=consensus，取 chains_a 的分数为一致值。
    触发的观测点 → source=adjudicated，调用 Rater3。

    Returns:
        按 `point_id` 排序的 FinalDecision 列表，每个观测点恰好一条。"""
    by_a = _by_point_id(request.chains_a)
    by_b = _by_point_id(request.chains_b)
    points_a, points_b = set(by_a), set(by_b)
    if points_a != points_b:
        raise EvaluationError(
            "两条 Rater 链覆盖的观测点不一致："
            f"only_in_a={sorted(points_a - points_b)}, only_in_b={sorted(points_b - points_a)}"
        )

    triggered = needs_adjudication(list(request.chains_a), list(request.chains_b), request.policy)

    decisions: list[FinalDecision] = []
    for point_id in sorted(points_a):
        chain_a = by_a[point_id]
        chain_b = by_b[point_id]
        point = request.dim.get_point(point_id)
        if point is None:
            raise EvaluationError(f"观测点 '{point_id}' 不在量规里")

        if point_id not in triggered:
            # "一致" = 未触发仲裁规则，不要求两分完全相等（分差<=1 且非同向漂移组
            # 也算一致）。不相等时确定性地取 chains_a 的值——不平均、不取高分。
            decisions.append(
                FinalDecision(
                    point_id=point_id,
                    final_score=chain_a.score.score,
                    source=ScoreSource.CONSENSUS,
                    implicit=point.implicit,
                    unit_ids=list(chain_a.score.supporting_unit_ids),
                    rationale=chain_a.score.rationale,
                )
            )
            continue

        if adjudicator_runtime is None:
            raise AdjudicationError(
                f"观测点 '{point_id}' 触发仲裁但缺少 rater_3 provider/adjudication 模板"
                "——分歧一律走 Rater3，不静默降级。"
            )

        adjudicated_score = adjudicator.adjudicate(
            AdjudicationInput(
                package=request.package,
                point=point,
                scale=request.scale,
                chain_a=chain_a,
                chain_b=chain_b,
            ),
            adjudicator_runtime.model,
            adjudicator_runtime.template,
            config=config,
        )
        decisions.append(
            FinalDecision(
                point_id=point_id,
                final_score=adjudicated_score.score,
                source=ScoreSource.ADJUDICATED,
                implicit=point.implicit,
                unit_ids=list(adjudicated_score.supporting_unit_ids),
                rationale=adjudicated_score.rationale,
            )
        )

    return decisions
