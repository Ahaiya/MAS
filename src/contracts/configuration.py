"""
configuration schema：量规 / 指引 / 裁决策略。

  RubricSnapshot      —— 一个二级指标的完整量规（留到阶段 3 按新结构重写）
  Guidance            —— 一个任务的评阅指引（教师写给评委的定向，可缺省）
  AdjudicationPolicy  —— 仲裁触发阈值等策略配置

设计不变式：
- `Guidance` 与 `AdjudicationPolicy` 为冻结的 pydantic 模型，禁止未声明字段。
- `RubricSnapshot` 为冻结 dataclass，加载后不再改动。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator


@dataclass(frozen=True)
class RubricSnapshot:
    """一个二级指标的量规快照，编译一次供整轮评价读取，不重复解析 YAML。

    Attributes:
        dim_id: 二级指标
        dim_name: 二级指标名称
        indicator_description: 二级指标的完整解释，选段/取证阶段给模型看
        dimensions: 观测点定义列表（code / name / weight / anchors）
        scale_min / scale_max: 量表分数范围，全部观测点共用
        scale_levels: 量表档位标签 {档位: 名称}，如 {4: "优秀"}

    观测点由 code（"D1-1"）唯一标识，全系统（产物 JSON、trace、决策）同一个键。
    anchors 与 scale_levels 都保持量规原样 {档位: 文本}，档位号 + 档位标签 +
    锚点正文的拼接在 prompt 渲染时现场做，快照不预合成中间结构。"""

    dim_id: str
    dim_name: str
    indicator_description: str
    dimensions: list[dict[str, Any]]
    scale_min: int
    scale_max: int
    scale_levels: dict[int, str] = field(default_factory=dict)

    def get_dimension(self, code: str) -> dict[str, Any] | None:
        """按观测点 code 取定义；没有就返回 None。一份量规不过十来个观测点，
        线性扫足够，不额外维护一张查找表。"""
        return next((d for d in self.dimensions if d["code"] == code), None)


class Guidance(BaseModel):
    """一个任务的评阅指引（`configs/tasks/<task>/guidance.yaml`）。

    **不塞进 RubricSnapshot**：量规是跨轮次复用的官方标准，指引是本轮次的临时
    定向，混在一起量规就不再可复用。整份可缺省——这是它与量规的根本区别。

    Attributes:
        overall: 全局段，进该任务下每一个二级指标的 select / extract prompt。
        by_dim:  {dim_id: 文本}，只进对应二级指标的 prompt。键在加载时校验。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overall: str = ""
    by_dim: dict[str, str] = Field(default_factory=dict)

    @field_validator("overall", mode="before")
    @classmethod
    def _normalize_overall(cls, value: Any) -> Any:
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("by_dim", mode="before")
    @classmethod
    def _normalize_by_dim(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            return value
        return {
            key: ("" if text is None else text.strip() if isinstance(text, str) else text)
            for key, text in value.items()
        }

    def for_dim(self, dim_id: str) -> str:
        """拼出注入该二级指标的指引全文：全局段 + 该 dim 的条目。

        拼接在引擎侧完成，模板不做拼接逻辑。两段都可空，全空时返回空串——
        模板里的 `{% if guidance %}` 据此不渲染标题。"""
        parts = [text for text in (self.overall, self.by_dim.get(dim_id, "")) if text]
        return "\n\n".join(parts)

    def fingerprint(self, dim_id: str) -> str:
        """注入该 dim 的指引文本的指纹；无指引时为空串（而非空串的哈希）。

        指纹只回答「是不是同一版」，「当时写的是什么」由 run_trace 里的全文回答。"""
        text = self.for_dim(dim_id)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text else ""


class AdjudicationPolicy(BaseModel):
    """从 `configs/adjudication.yaml` 读出的仲裁策略。

    两条触发规则各由一个整数决定，没有通用规则引擎——加规则一定要改代码。

    Attributes:
        score_gap_threshold : 任意观测点上两位评委分差 > 此值即触发仲裁。
        drift_min_dimensions: 分差恰为 1 且同向的观测点数 ≥ 此值时，
                              这些观测点全部触发仲裁（≤ 0 表示关闭该规则）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    score_gap_threshold: StrictInt
    drift_min_dimensions: StrictInt
