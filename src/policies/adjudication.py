"""
裁决触发判断

两条规则，阈值全部来自 configs/adjudication.yaml：

  1. 分差过大  —— 任意观测点上两位评委分差 > score_gap_threshold；
  2. 同向漂移  —— 分差恰为 1 且方向一致的观测点数 ≥ drift_min_dimensions。

"""

from __future__ import annotations

from src.contracts.configuration import AdjudicationPolicy
from src.contracts.scoring import RaterChainResult

# 规则 2 只看"相邻"分歧：分差恰为此值的观测点才计入同向漂移的统计。
_ADJACENT_GAP = 1


def _drift_triggered_points(
    scores_a: dict[str, int], scores_b: dict[str, int], min_points: int
) -> set[str]:
    """分差恰为 1 且同向的观测点数达标时，返回这些观测点；否则空集。

    两个方向分别统计——一边偏高 2 个、另一边偏低 2 个，不构成"整体错位"。"""
    if min_points <= 0:
        return set()

    by_direction: dict[int, set[str]] = {-1: set(), 1: set()}
    for point_id in sorted(set(scores_a) & set(scores_b)):
        signed_diff = scores_b[point_id] - scores_a[point_id]
        if abs(signed_diff) == _ADJACENT_GAP:
            by_direction[1 if signed_diff > 0 else -1].add(point_id)

    return {
        point_id
        for point_ids in by_direction.values()
        if len(point_ids) >= min_points
        for point_id in point_ids
    }


def needs_adjudication(
    chains_a: list[RaterChainResult],
    chains_b: list[RaterChainResult],
    policy: AdjudicationPolicy,
) -> set[str]:
    """比较两条 Rater 链的分数，返回需要 Rater3 仲裁的观测点集合。

    Args:
        chains_a: rater_1（或任一方）在各观测点上的 RaterChainResult。
        chains_b: rater_2（另一方）在各观测点上的 RaterChainResult。
        policy  : 带两个触发阈值的 AdjudicationPolicy。

    Returns:
        触发仲裁的观测点标识符集合；未触发的视为一致（consensus）。"""
    scores_a = {c.code: c.score.score for c in chains_a}
    scores_b = {c.code: c.score.score for c in chains_b}

    gap_triggered = {
        point_id
        for point_id in set(scores_a) & set(scores_b)
        if abs(scores_a[point_id] - scores_b[point_id]) > policy.score_gap_threshold
    }
    return gap_triggered | _drift_triggered_points(scores_a, scores_b, policy.drift_min_dimensions)
