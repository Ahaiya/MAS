"""
聚合策略：二级指标分 = 各观测点 final_score 按量规 `weight` 的加权平均。

`FinalDecision.final_score` 无论 source 是 consensus 还是 adjudicated，
都已经是该观测点唯一的权威值，不需要再区分"是否发生了裁决"去选公式变体，"""

from __future__ import annotations

from typing import List, Mapping

from src.contracts.scoring import FinalDecision


def aggregate_final_decisions(
    decisions: List[FinalDecision], weights: Mapping[str, float]
) -> float:
    """二级指标分 = 各观测点 final_score 按 `weight` 的加权平均。

        权重来自量规（`dimensions[].weight`），由 `rubric_validation` 保证必填且
        全量和为 1.0。但这里仍按**实际参与聚合的观测点**的权重和归一化：某个观测点
        评价失败时不会有 FinalDecision（见 engine 的 failed_codes），剩余权重和不
        再是 1.0，不归一化就会让 dim 分数凭空变低。

        Args:
            decisions: 一个二级指标下各观测点的 FinalDecision（每个观测点一条）。
            weights:   {code: weight}，须覆盖 decisions 里的全部观测点。

        Returns:
            各 final_score 的加权平均值。

        Raises:
            ValueError: decisions 为空。
            KeyError:   某个观测点 code 不在 weights 中（量规与决策对不上）。"""
    if not decisions:
        raise ValueError("aggregate_final_decisions: decisions 不能为空")
    return aggregate_scores({d.code: d.final_score for d in decisions}, weights)


def aggregate_scores(scores: Mapping[str, float], weights: Mapping[str, float]) -> float:
    """加权平均的本体：吃 `{观测点 code: 分数}` 与 `{code: weight}`。

        与 `aggregate_final_decisions` 的分工是「有没有 FinalDecision 对象」：
        引擎手里有，web 侧（教师改判后的裸分）没有。**加权是评分策略，属于引擎的
        知识**，所以这个入口放在这里而不是 web 侧——两边算出来必须是同一个数。

        归一化按**实际参与聚合的观测点**的权重和来（见上）。

        Args:
            scores:  {code: 分数}，至少一条。
            weights: {code: weight}，须覆盖 scores 里的全部观测点。

        Raises:
            ValueError: scores 为空。
            KeyError:   某个观测点 code 不在 weights 中（量规与分数对不上）。"""
    if not scores:
        raise ValueError("aggregate_scores: scores 不能为空")
    total_weight = sum(weights[code] for code in scores)
    weighted = sum(weights[code] * score for code, score in scores.items())
    return weighted / total_weight
