"""
scoring schema：独立双链路评价的数据结构。

  Unit[]             -> PointScore        （单 Rater / Rater3 对一个观测点的评分）
  PointScore         -> RaterChainResult  （单 Rater 完整链：选段 + 证据 + 分数）
  RaterChainResult[] -> FinalDecision     （两链比较：一致 or Rater3 仲裁后）

证据引用一律为 unit_ids（对 DataPackage.units 的编号引用），不复述原文。

设计不变式：所有模型均为冻结的 pydantic 模型。"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)


class ScoreSource(StrEnum):
    """FinalDecision.final_score 的来源。

    CONSENSUS   – 双链结果一致，直接取一致值。
    ADJUDICATED – 双链分歧，经 Rater3 仲裁产出。"""

    CONSENSUS = "consensus"
    ADJUDICATED = "adjudicated"


class Agreement(StrEnum):
    """双评委一致性细分类（见 ADR-0003）。

    IDENTICAL        – 两位评委给出完全相同的分数。
    WITHIN_THRESHOLD – 两位评委分数不同，但未触发仲裁阈值，按规则取评委一分数。
    DISAGREED        – 两位评委分歧触发仲裁，由 Rater3 复议定分。"""

    IDENTICAL = "identical"
    WITHIN_THRESHOLD = "within_threshold"
    DISAGREED = "disagreed"


class PointScore(BaseModel):
    """单次评分（Rater 的 score 阶段，或 Rater3 仲裁）对一个观测点的评分结果。

    分值就是量规尺度上的整数，尺度定义留在量规配置里，不随每个分数复制一份。"""

    model_config = ConfigDict(frozen=True)

    score: int
    supporting_unit_ids: list[int]
    rationale: str
    confidence: float = Field(ge=0.0, le=1.0)


class RaterChainResult(BaseModel):
    """单个 Rater 对一个观测点的完整链：选段 → 取证 → 评分。

    序列化时把 `PointScore` 摊平进这条链（产物里不多一层嵌套），读回时再收拢。"""

    model_config = ConfigDict(frozen=True)

    rater_id: str
    point_id: str
    selected_unit_ids: list[int]
    evidence_unit_ids: list[int]
    score: PointScore

    @model_validator(mode="before")
    @classmethod
    def _nest_flat_score(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("score"), int):
            flat = dict(data)
            flat["score"] = {name: flat.pop(name) for name in PointScore.model_fields}
            return flat
        return data

    @model_serializer(mode="wrap")
    def _flatten_score(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        score = data.pop("score")
        return {**data, **score}


class FinalDecision(BaseModel):
    """一个观测点的最终权威评分决定（双链一致，或经 Rater3 仲裁）。"""

    model_config = ConfigDict(frozen=True)

    point_id: str
    final_score: int
    source: ScoreSource
    agreement: Agreement = Agreement.IDENTICAL
    implicit: bool = False
    unit_ids: list[int]
    rationale: str

    @model_validator(mode="before")
    @classmethod
    def _default_agreement_from_source(cls, data: Any) -> Any:
        if isinstance(data, dict) and "agreement" not in data:
            source = data.get("source")
            is_adj = source in (ScoreSource.ADJUDICATED, ScoreSource.ADJUDICATED.value)
            return {
                **data,
                "agreement": Agreement.DISAGREED if is_adj else Agreement.IDENTICAL,
            }
        return data
