"""各阶段要求模型返回的结构化输出。

这些模型会作为工具定义发给模型（`with_structured_output(method="function_calling")`），
类名是工具名，docstring 和字段说明是工具描述。越界编号等领域校验不在这里做，
留在各阶段的领域代码里。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class SelectedUnits(BaseModel):
    """与目标观测点可能相关的单元编号。"""

    selected_unit_ids: list[int] = Field(description="候选单元列表中出现过的编号")


class EvidenceUnits(BaseModel):
    """真正构成证据的单元编号。"""

    evidence_unit_ids: list[int] = Field(description="上文给出的单元中构成证据的编号")


class RaterScore(BaseModel):
    """对目标观测点的评分。"""

    proposed_score: int | None = Field(default=None, description="量表范围内的整数分")
    supporting_unit_ids: list[int] = Field(
        default_factory=list, description="支持该分数的证据单元编号"
    )
    confidence: float = Field(default=0.7, description="0 到 1 之间的置信度")
    rationale: str = Field(default="", description="简体中文评分理由")


class AdjudicatedScore(BaseModel):
    """仲裁者对目标观测点的评分。"""

    proposed_score: int | None = Field(default=None, description="量表范围内的整数分")
    # 缺省为空列表，交给领域代码按「未引用任何证据」拒绝，报错信息与其他越界校验一致。
    supporting_unit_ids: list[int] = Field(
        default_factory=list, description="支持该分数的单元编号，至少一个"
    )
    confidence: float = Field(default=0.7, description="0 到 1 之间的置信度")
    rationale: str = Field(default="", description="简体中文评分理由")
