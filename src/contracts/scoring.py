"""证据充分性、独立评委链及最终决定。"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
AssessmentStatus = Literal["scored", "insufficient_evidence"]


class ScoreSource(StrEnum):
    """最终决定的来源。"""

    CONSENSUS = "consensus"
    ADJUDICATED = "adjudicated"


class Agreement(StrEnum):
    """双评委的状态与分数是否一致。"""

    IDENTICAL = "identical"
    DISAGREED = "disagreed"


def validate_assessment(
    status: AssessmentStatus,
    score: int | None,
    ids: list[int],
    *,
    gap: str | None,
) -> None:
    """校验判断状态、分数、证据和缺口之间的约束。"""
    if len(ids) != len(set(ids)):
        raise ValueError("证据编号不能重复")
    if status == "scored":
        if score is None or not ids or gap is not None:
            raise ValueError("scored 必须有分数与证据，evidence_gap 必须为空")
    elif score is not None or gap is None:
        raise ValueError("insufficient_evidence 必须为空分并说明证据缺口")


class PointScore(BaseModel):
    """单次模型判断，量表范围由调用方按本次量规验证。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assessment_status: AssessmentStatus = Field(
        description=(
            "判断状态：有相关正向或负向事实时填 'scored'；"
            "完全找不到任何相关事实时才填 'insufficient_evidence'。"
        )
    )
    proposed_score: StrictInt | None = Field(
        description=(
            "量表内的整数分；assessment_status 为 'scored' 时必填整数，"
            "为 'insufficient_evidence' 时必须为 null。"
        )
    )
    supporting_unit_ids: list[StrictInt] = Field(
        description=(
            "支持本次判断的单元编号整数列表（去重，只引用本次展示的编号）；"
            "'scored' 时必须非空，'insufficient_evidence' 时可为空数组。"
        )
    )
    rationale: NonBlank = Field(
        description=(
            "说明材料中的事实如何对应判据，不写分数或档位标签；"
            "若 scored 但存在不足，写在这里而不是 evidence_gap。"
        )
    )
    evidence_gap: NonBlank | None = Field(
        description=(
            "仅当 assessment_status 为 'insufficient_evidence' 时必填（说明缺少什么证据）；"
            "当 assessment_status 为 'scored' 时必须为 null，严禁填写文字。"
        )
    )

    @model_validator(mode="after")
    def _consistent(self) -> PointScore:
        validate_assessment(
            self.assessment_status,
            self.proposed_score,
            self.supporting_unit_ids,
            gap=self.evidence_gap,
        )
        return self


class RaterChainResult(BaseModel):
    """单评委完整取证与判断，统一采用嵌套序列化。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rater_id: str
    point_id: str
    selection_mode: Literal["all", "exclude"]
    excluded_unit_ids: list[StrictInt]
    selected_unit_ids: list[StrictInt]
    evidence_unit_ids: list[StrictInt]
    decision: PointScore


class FinalDecision(BaseModel):
    """双链一致或经仲裁形成的最终决定。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    point_id: str
    assessment_status: AssessmentStatus
    final_score: StrictInt | None
    source: ScoreSource
    agreement: Agreement = Agreement.IDENTICAL
    implicit: bool = False
    unit_ids: list[StrictInt]
    rationale: NonBlank
    evidence_gap: NonBlank | None

    @model_validator(mode="after")
    def _consistent(self) -> FinalDecision:
        validate_assessment(
            self.assessment_status, self.final_score, self.unit_ids, gap=self.evidence_gap
        )
        if (self.source == ScoreSource.CONSENSUS) != (self.agreement == Agreement.IDENTICAL):
            raise ValueError("决定来源与一致性不匹配")
        return self


class PointReference(BaseModel):
    """跨指标唯一的观测点引用。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    dim_id: NonBlank = Field(
        description="所属二级指标 ID，必须取自输入 dims[].dim_id（如 D3），不要填观测点 ID。"
    )
    point_id: NonBlank = Field(
        description="观测点 ID，必须取自对应指标的 points[].point_id（如 D3-2）。"
    )


class FeedbackItem(BaseModel):
    """可回查到观测点的学习反馈条目。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    text: NonBlank
    related_points: list[PointReference] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> FeedbackItem:
        keys = [(r.dim_id, r.point_id) for r in self.related_points]
        if len(keys) != len(set(keys)):
            raise ValueError("反馈关联不能重复")
        return self


class OverallFeedback(BaseModel):
    """整次评价的事实、能力、缺口和学习活动。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    observed_activities: list[FeedbackItem]
    demonstrated_strengths: list[FeedbackItem]
    areas_for_improvement: list[FeedbackItem]
    evidence_gaps: list[FeedbackItem]
    next_steps: list[FeedbackItem] = Field(min_length=1, max_length=3)
