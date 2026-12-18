"""作为 function calling 工具发送的严格模型输出契约。

在 LLM 工具边界上做无害格式规范化（去重保序、纯数字字符串转整数、空白 evidence_gap
归一为 None、next_steps 超 3 条截断），同时保留所有评分与证据真实性红线校验。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from src.contracts.scoring import NonBlank, PointScore


def _normalize_unit_ids(value: object) -> object:
    """将模型返回的编号列表去重保序，并把纯整数字符串（如 '73'）转为整数；拒绝布尔和小数。"""
    if not isinstance(value, list):
        return value
    seen: set[int] = set()
    normalized: list[object] = []
    for item in value:
        if isinstance(item, bool):
            normalized.append(item)
            continue
        if isinstance(item, int):
            if item not in seen:
                seen.add(item)
                normalized.append(item)
            continue
        if isinstance(item, str):
            stripped = item.strip()
            if stripped.isascii() and stripped.isdigit():
                parsed = int(stripped)
                if parsed not in seen:
                    seen.add(parsed)
                    normalized.append(parsed)
                continue
        normalized.append(item)
    return normalized


def _normalize_blank_gap(value: object) -> object:
    """将空白字符串形式的 evidence_gap 归一化为 None；非空文本原样保留以便严格校验。"""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _normalize_ref_ids(value: object) -> object:
    """对整体反馈关联的 ref_id 列表去空白并去重保序。"""
    if not isinstance(value, list):
        return value
    seen: set[str] = set()
    normalized: list[object] = []
    for item in value:
        if isinstance(item, str):
            stripped = item.strip()
            if not stripped:
                normalized.append(item)
                continue
            if stripped not in seen:
                seen.add(stripped)
                normalized.append(stripped)
            continue
        normalized.append(item)
    return normalized


def _truncate_next_steps(value: object) -> object:
    """模型返回超过 3 条下一步建议时保留前 3 条，避免整份整体反馈作废。"""
    if isinstance(value, list) and len(value) > 3:
        return value[:3]
    return value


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

    @field_validator("excluded_unit_ids", mode="before")
    @classmethod
    def _clean_ids(cls, value: object) -> object:
        return _normalize_unit_ids(value)

    @model_validator(mode="after")
    def _unique(self) -> ExcludedUnits:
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

    @field_validator("evidence_unit_ids", mode="before")
    @classmethod
    def _clean_ids(cls, value: object) -> object:
        return _normalize_unit_ids(value)

    @model_validator(mode="after")
    def _unique(self) -> EvidenceUnits:
        if len(self.evidence_unit_ids) != len(set(self.evidence_unit_ids)):
            raise ValueError("证据编号不能重复")
        return self


class _LLMPointScore(PointScore):
    """供评分与仲裁工具继承的基类，在工具边界做无害格式规范化。"""

    @field_validator("supporting_unit_ids", mode="before")
    @classmethod
    def _clean_supporting_ids(cls, value: object) -> object:
        return _normalize_unit_ids(value)

    @field_validator("evidence_gap", mode="before")
    @classmethod
    def _clean_evidence_gap(cls, value: object) -> object:
        return _normalize_blank_gap(value)


class RaterScore(_LLMPointScore):
    """单个观测点的可评分或缺证判断。"""


class AdjudicatedScore(_LLMPointScore):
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

    @field_validator("related_points", mode="before")
    @classmethod
    def _clean_refs(cls, value: object) -> object:
        return _normalize_ref_ids(value)

    @model_validator(mode="after")
    def _unique(self) -> OverallFeedbackItemOutput:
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

    @field_validator("next_steps", mode="before")
    @classmethod
    def _cap_next_steps(cls, value: object) -> object:
        return _truncate_next_steps(value)
