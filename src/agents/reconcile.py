"""
双链比较：一致直接决策（source=consensus），分歧触发 Rater3 仲裁（source=adjudicated）。

所有触发仲裁的观测点通过 LCEL `.batch` / `.abatch` 并行复议，共享同一套并发配置。
`reconcile_with_isolation` / `areconcile_with_isolation` 将单个观测点的仲裁失败隔离进
`failed_points`，不中断同二级指标下其余观测点（缺少 `rater_3` 配置及取消/超时异常除外）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableConfig

from src.agents import adjudicator
from src.agents.adjudicator import AdjudicationInput
from src.contracts.configuration import AdjudicationPolicy
from src.contracts.errors import (
    AdjudicationError,
    DeadlineExceededError,
    EvaluationCancelledError,
    EvaluationError,
)
from src.contracts.package import DataPackage
from src.contracts.rubric import Dim, Scale
from src.contracts.scoring import (
    Agreement,
    FinalDecision,
    PointScore,
    RaterChainResult,
    ScoreSource,
)
from src.contracts.trace import FailedPoint
from src.policies.adjudication import needs_adjudication


@dataclass(frozen=True)
class AdjudicatorRuntime:
    """触发仲裁时才用到的模型与提示词模板。"""

    model: BaseChatModel
    template: ChatPromptTemplate


@dataclass(frozen=True)
class SingleChainRecovery:
    """一条评委链成功、另一条失败时的 rater_3 补位复核输入。"""

    chain: RaterChainResult
    prior_failure: FailedPoint


@dataclass(frozen=True)
class ReconcileInput:
    """双链比较所需的全部输入。"""

    package: DataPackage
    chains_a: Sequence[RaterChainResult]
    chains_b: Sequence[RaterChainResult]
    dim: Dim
    scale: Scale
    policy: AdjudicationPolicy
    single_chains: Sequence[SingleChainRecovery] = ()


@dataclass(frozen=True)
class ReconcileOutcome:
    """带失败隔离的双链比较输出：成功的最终决策与仲裁失败的观测点。"""

    decisions: list[FinalDecision]
    failed_points: list[FailedPoint]


def _by_point_id(chains: Sequence[RaterChainResult]) -> dict[str, RaterChainResult]:
    return {c.point_id: c for c in chains}


def _partition_points(
    request: ReconcileInput,
) -> tuple[list[FinalDecision], list[AdjudicationInput], dict[str, FailedPoint]]:
    by_a = _by_point_id(request.chains_a)
    by_b = _by_point_id(request.chains_b)
    points_a, points_b = set(by_a), set(by_b)
    if points_a != points_b:
        raise EvaluationError(
            "两条 Rater 链覆盖的观测点不一致："
            f"only_in_a={sorted(points_a - points_b)}, only_in_b={sorted(points_b - points_a)}"
        )

    triggered = needs_adjudication(list(request.chains_a), list(request.chains_b), request.policy)

    consensus: list[FinalDecision] = []
    pending_adjudications: list[AdjudicationInput] = []
    prior_failures: dict[str, FailedPoint] = {}
    for point_id in sorted(points_a):
        chain_a = by_a[point_id]
        chain_b = by_b[point_id]
        point = request.dim.get_point(point_id)
        if point is None:
            raise EvaluationError(f"观测点 '{point_id}' 不在量规里")

        if point_id not in triggered:
            agreement = Agreement.IDENTICAL
            consensus.append(
                FinalDecision(
                    point_id=point_id,
                    final_score=chain_a.decision.proposed_score,
                    assessment_status=chain_a.decision.assessment_status,
                    evidence_gap=chain_a.decision.evidence_gap,
                    source=ScoreSource.CONSENSUS,
                    agreement=agreement,
                    implicit=point.implicit,
                    unit_ids=list(chain_a.decision.supporting_unit_ids),
                    rationale=chain_a.decision.rationale,
                )
            )
        else:
            pending_adjudications.append(
                AdjudicationInput(
                    package=request.package,
                    point=point,
                    scale=request.scale,
                    chain_a=chain_a,
                    chain_b=chain_b,
                )
            )

    for recovery in sorted(request.single_chains, key=lambda item: item.chain.point_id):
        point_id = recovery.chain.point_id
        point = request.dim.get_point(point_id)
        if point is None:
            raise EvaluationError(f"观测点 '{point_id}' 不在量规里")
        pending_adjudications.append(
            AdjudicationInput(
                package=request.package,
                point=point,
                scale=request.scale,
                chain_a=recovery.chain,
                chain_b=None,
            )
        )
        prior_failures[point_id] = recovery.prior_failure

    return consensus, pending_adjudications, prior_failures


def _require_runtime(
    pending: Sequence[AdjudicationInput], runtime: AdjudicatorRuntime | None
) -> AdjudicatorRuntime:
    if runtime is None:
        point_id = pending[0].point.id
        raise AdjudicationError(
            f"观测点 '{point_id}' 触发仲裁但缺少 rater_3 provider/adjudication 模板"
            "——分歧一律走 Rater3，不静默降级。"
        )
    return runtime


def _merge_isolated(
    consensus: list[FinalDecision],
    pending: Sequence[AdjudicationInput],
    results: Sequence[Any],
    *,
    prior_failures: dict[str, FailedPoint] | None = None,
) -> ReconcileOutcome:
    decisions = list(consensus)
    failed_points: list[FailedPoint] = []
    priors = prior_failures or {}
    for item, result in zip(pending, results, strict=True):
        if isinstance(result, BaseException):
            # 取消和整体截止时间属于请求级中止信号，不进入单点失败隔离。
            if not isinstance(result, Exception) or isinstance(
                result, (EvaluationCancelledError, DeadlineExceededError)
            ):
                raise result
            # 失败隔离边界：单观测点仲裁异常不中断同 dim 内其他观测点
            prior = priors.get(item.point.id)
            if prior is not None:
                failed_points.append(
                    FailedPoint(
                        point_id=item.point.id,
                        code=prior.code,
                        error=f"{prior.error}；rater_3 补位复核失败：{result}",
                    )
                )
            else:
                failed_points.append(
                    FailedPoint(
                        point_id=item.point.id,
                        error=str(result),
                        code=str(getattr(result, "code", None) or "EVALUATION_ERROR"),
                    )
                )
            continue
        adjudicated_score: PointScore = result
        decisions.append(
            FinalDecision(
                point_id=item.point.id,
                final_score=adjudicated_score.proposed_score,
                assessment_status=adjudicated_score.assessment_status,
                evidence_gap=adjudicated_score.evidence_gap,
                source=ScoreSource.ADJUDICATED,
                agreement=Agreement.DISAGREED,
                implicit=item.point.implicit,
                unit_ids=list(adjudicated_score.supporting_unit_ids),
                rationale=adjudicated_score.rationale,
            )
        )
    return ReconcileOutcome(
        decisions=sorted(decisions, key=lambda d: d.point_id),
        failed_points=sorted(failed_points, key=lambda f: f.point_id),
    )


def _merge_decisions(
    consensus: list[FinalDecision],
    pending: Sequence[AdjudicationInput],
    scores: Sequence[PointScore],
) -> list[FinalDecision]:
    return _merge_isolated(consensus, pending, scores).decisions


def reconcile(
    request: ReconcileInput,
    *,
    adjudicator_runtime: AdjudicatorRuntime | None = None,
    config: RunnableConfig | None = None,
) -> list[FinalDecision]:
    """比较两条 Rater 链，逐观测点产出唯一 FinalDecision；触发仲裁的观测点并行复议。

    未触发仲裁规则的观测点 → source=consensus，取 chains_a 的分数为一致值。
    触发的观测点 → source=adjudicated，调用 Rater3。

    Returns:
        按 `point_id` 排序的 FinalDecision 列表，每个观测点恰好一条。"""
    consensus, pending, _ = _partition_points(request)
    if not pending:
        return consensus
    runtime = _require_runtime(pending, adjudicator_runtime)
    chain = adjudicator.build_adjudicator_chain(runtime.model, runtime.template)
    scores = chain.batch(pending, config=config)
    return _merge_decisions(consensus, pending, scores)


async def areconcile(
    request: ReconcileInput,
    *,
    adjudicator_runtime: AdjudicatorRuntime | None = None,
    config: RunnableConfig | None = None,
) -> list[FinalDecision]:
    """异步版 `reconcile`：触发仲裁的观测点通过 `.abatch` 并行复议。"""
    consensus, pending, _ = _partition_points(request)
    if not pending:
        return consensus
    runtime = _require_runtime(pending, adjudicator_runtime)
    chain = adjudicator.build_adjudicator_chain(runtime.model, runtime.template)
    scores = await chain.abatch(pending, config=config)
    return _merge_decisions(consensus, pending, scores)


def reconcile_with_isolation(
    request: ReconcileInput,
    *,
    adjudicator_runtime: AdjudicatorRuntime | None = None,
    config: RunnableConfig | None = None,
) -> ReconcileOutcome:
    """带单点失败隔离的同步双链比较：仲裁失败的观测点计入 `failed_points`。"""
    consensus, pending, prior_failures = _partition_points(request)
    if not pending:
        return ReconcileOutcome(decisions=consensus, failed_points=[])
    runtime = _require_runtime(pending, adjudicator_runtime)
    chain = adjudicator.build_adjudicator_chain(runtime.model, runtime.template)
    results = chain.batch(pending, config=config, return_exceptions=True)
    return _merge_isolated(consensus, pending, results, prior_failures=prior_failures)


async def areconcile_with_isolation(
    request: ReconcileInput,
    *,
    adjudicator_runtime: AdjudicatorRuntime | None = None,
    config: RunnableConfig | None = None,
) -> ReconcileOutcome:
    """带单点失败隔离的异步双链比较：仲裁失败的观测点计入 `failed_points`。"""
    consensus, pending, prior_failures = _partition_points(request)
    if not pending:
        return ReconcileOutcome(decisions=consensus, failed_points=[])
    runtime = _require_runtime(pending, adjudicator_runtime)
    chain = adjudicator.build_adjudicator_chain(runtime.model, runtime.template)
    results = await chain.abatch(pending, config=config, return_exceptions=True)
    return _merge_isolated(consensus, pending, results, prior_failures=prior_failures)
