"""
datapackage schema，定义引擎输入：带编号的单元与数据包。

Unit 是最小可引用证据片段——既可以是文档解析服务产出的一个版面块（带 `source_file` /
`page`），也可以是平台多源学习过程记录中的一条独立摘要（如拟合任务、知识节点进度、
对话轮次，带 `source_ref` / `metadata`）。证据链以 `unit_ids` 引用它而非复述原文。

DataPackage 是引擎的最小输入单元：量规 + DataPackage → 评价。引擎不关心数据包
从哪来，只消费每个 Unit 的 `id`、`type` 与 `markdown`。

设计不变式：
- Unit / DataPackage 均为冻结的 pydantic 模型；读写 package.json 用
  `model_validate` / `model_dump`。
- Unit.id 全局唯一；跨多来源共享同一编号空间。
- Unit.type 是产出方的原值，本系统不维护取值表，契约只存值。
- `Unit.metadata` 与 `DataPackage.provenance` 供产出方存定位和溯源信息，引擎只透传不解读。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Unit(BaseModel):
    """一个最小可引用证据片段。

    Attributes:
        id: 包内唯一整数编号，跨多来源共享同一编号空间。
        markdown: 单元正文（Markdown 文本），引擎喂给评委的唯一内容字段。
        type: 片段类型，产出方原值，不做枚举限制。
        source_file: 可选，文档类来源的文件名（兼容文档解析器）。
        page: 可选，文档类来源的页码，0 起（兼容文档解析器）。
        source_ref: 可选，调用方原生记录定位键（如 `"analysis_job:job_dae65cdc94"`）。
        metadata: 可选，调用方附加定位/时间/角色等元数据，引擎透传不解读。
    """

    model_config = ConfigDict(frozen=True)

    id: int
    markdown: str
    type: str
    source_file: str | None = None
    page: int | None = None
    source_ref: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DataPackage(BaseModel):
    """引擎的最小输入单元：量规 + DataPackage → 评价。

    Attributes:
        package_id: 本次数据快照的唯一标识（与 `unit_ids` 绑定，避免重打包后编号漂移）。
        units: 全局唯一编号的 Unit 列表。
        provenance: 溯源信息（由产出方填写，引擎不解读）。
    """

    model_config = ConfigDict(frozen=True)

    package_id: str
    units: list[Unit]
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unit_ids_unique(self) -> DataPackage:
        seen_ids: set[int] = set()
        for unit in self.units:
            if unit.id in seen_ids:
                raise ValueError(f"DataPackage '{self.package_id}': duplicate unit id {unit.id}.")
            seen_ids.add(unit.id)
        return self

    def get_unit(self, unit_id: int) -> Unit | None:
        """返回给定编号的 Unit；不存在则返回 None。"""
        for unit in self.units:
            if unit.id == unit_id:
                return unit
        return None
