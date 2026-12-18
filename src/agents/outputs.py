"""作为 function calling 工具发送的严格模型输出契约。"""

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from src.contracts.scoring import NonBlank, PointScore


class ExcludedUnits(BaseModel):
    """明确无关且预览完整的单元编号。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    excluded_unit_ids: list[StrictInt] = Field(
        description=(
            "明确无关且预览完整的单元编号整数列表（去重）；只能从输入 "
            "excludable_unit_ids / excludable_previews 中选取，"
            "严禁包含 locked_previews 中的已截断编号。无可排除项时返回空数组。"
        )
    )

    @model_validator(mode="after")
    def _unique(self) -> "ExcludedUnits":
        if len(self.excluded_unit_ids) != len(set(self.excluded_unit_ids)):
            raise ValueError("排除编号不能重复")
        return self


class EvidenceUnits(BaseModel):
    """候选范围内构成事实、反例或必要上下文的编号。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    evidence_unit_ids: list[StrictInt] = Field(
        description=(
            "候选范围内与当前观测点相关（构成事实、反例或必要上下文）的单元编号整数列表"
            "（去重，只填整数）；确实无相关材料时返回空数组。"
        )
    )

    @model_validator(mode="after")
    def _unique(self) -> "EvidenceUnits":
        if len(self.evidence_unit_ids) != len(set(self.evidence_unit_ids)):
            raise ValueError("证据编号不能重复")
        return self


class RaterScore(PointScore):
    """单个观测点的可评分或缺证判断。"""


class AdjudicatedScore(PointScore):
    """依据完整材料形成的最终判断。"""


class PointFeedbackOutput(BaseModel):
    """基于已确定结论的一段学生反馈。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    feedback: NonBlank = Field(description="面向学习者的简体中文反馈文本。")


class OverallFeedbackItemOutput(BaseModel):
    """模型生成的单条整体反馈，仅用输入提供的 ref_id 关联观测点。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    text: NonBlank = Field(description="面向学习者的简体中文反馈正文，不写编号、分数和系统状态。")
    related_points: list[NonBlank] = Field(
        min_length=1,
        description=(
            "关联的观测点标识列表（去重），每项必须原样取自输入中 points[].ref_id（如 'D3-2'）。"
        ),
    )

    @model_validator(mode="after")
    def _unique(self) -> "OverallFeedbackItemOutput":
        if len(self.related_points) != len(set(self.related_points)):
            raise ValueError("反馈关联不能重复")
        return self


class OverallFeedbackOutput(BaseModel):
    """整次评价的事实、能力、缺口和学习活动（供模型提交）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    observed_activities: list[OverallFeedbackItemOutput]
    demonstrated_strengths: list[OverallFeedbackItemOutput]
    areas_for_improvement: list[OverallFeedbackItemOutput]
    evidence_gaps: list[OverallFeedbackItemOutput]
    next_steps: list[OverallFeedbackItemOutput] = Field(min_length=1, max_length=3)
