"""任意分差或证据状态分歧均触发仲裁。"""

from src.contracts.configuration import AdjudicationPolicy
from src.contracts.scoring import RaterChainResult


def needs_adjudication(
    chains_a: list[RaterChainResult],
    chains_b: list[RaterChainResult],
    policy: AdjudicationPolicy,
) -> set[str]:
    """比较独立判断的状态和分数，返回分歧点。"""
    left = {c.point_id: c.decision for c in chains_a}
    right = {c.point_id: c.decision for c in chains_b}
    return {
        pid
        for pid in left.keys() & right.keys()
        if (left[pid].assessment_status, left[pid].proposed_score)
        != (right[pid].assessment_status, right[pid].proposed_score)
    }
