"""
产物 schema：dim 层两份决策产物的结构。

  FeedbackReport    —— feedback.json：二级指标分 + 雷达 + 各观测点反馈
  RaterChainsReport —— rater_chains.json：双链完整证据 + 最终决策（审计用）

run_trace.json 的结构是 `trace.RunTrace`。证据一律存 unit_ids，不存复述原文。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from src.contracts.scoring import FinalDecision, RaterChainResult, ScoreSource

ARTIFACT_SCHEMA_VERSION = 2


class RadarPoint(BaseModel):
    """雷达图上的一个观测点。"""

    model_config = ConfigDict(frozen=True)

    point_id: str
    score: int


class PointFeedback(BaseModel):
    """feedback.json 里一个观测点的条目。

    反馈生成失败时保留最终分与证据编号，`feedback` 置空串并在 `feedback_error` 记录原因。
    """

    model_config = ConfigDict(frozen=True)

    final_score: int
    source: ScoreSource
    implicit: bool = False
    unit_ids: list[int]
    feedback: str
    feedback_error: str | None = None


class FeedbackReport(BaseModel):
    """feedback.json 的内容。

    `dim_score` 为 None 表示该二级指标下全部观测点都失败、没评出分——
    与「评了、得零分」是两回事。"""

    model_config = ConfigDict(frozen=True)

    schema_version: int = ARTIFACT_SCHEMA_VERSION
    dim_score: float | None
    radar: list[RadarPoint]
    points: dict[str, PointFeedback]


class RaterChainsReport(BaseModel):
    """rater_chains.json 的内容。

    `chains` 是扁平列表而非按 rater_id 做键的 dict：两条链恰好同 rater_id 时，
    用它做键会静默互相覆盖。"""

    model_config = ConfigDict(frozen=True)

    schema_version: int = ARTIFACT_SCHEMA_VERSION
    chains: list[RaterChainResult]
    final_decisions: list[FinalDecision]
