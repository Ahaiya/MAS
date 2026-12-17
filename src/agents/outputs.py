"""作为 function calling 工具发送的严格模型输出契约。"""

from pydantic import BaseModel, ConfigDict, StrictInt, model_validator

from src.contracts.scoring import NonBlank, PointScore


class ExcludedUnits(BaseModel):
    """明确无关且预览完整的单元编号。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    excluded_unit_ids: list[StrictInt]

    @model_validator(mode="after")
    def _unique(self) -> "ExcludedUnits":
        if len(self.excluded_unit_ids) != len(set(self.excluded_unit_ids)):
            raise ValueError("排除编号不能重复")
        return self


class EvidenceUnits(BaseModel):
    """候选范围内构成事实、反例或必要上下文的编号。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    evidence_unit_ids: list[StrictInt]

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
    feedback: NonBlank
