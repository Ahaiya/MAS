"""可引用材料与评价对象的输入契约。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)


def _non_blank_body(value: str) -> str:
    if not value.strip():
        raise ValueError("markdown 不能为空")
    return value


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Body = Annotated[str, AfterValidator(_non_blank_body)]


class PackageContext(BaseModel):
    """说明评价对象、任务阶段与作品完整范围。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: Literal["artifact", "performance"] = "artifact"
    stage: Identifier | None = None
    artifact_scope: Literal["complete", "excerpt", "unknown"] = "unknown"

    @model_validator(mode="after")
    def _validate_scope(self) -> PackageContext:
        if self.target == "performance" and self.artifact_scope == "complete":
            raise ValueError("performance 不能声明完整作品范围")
        return self


class Unit(BaseModel):
    """保留原意、可独立定位的材料片段，支持作品和多方过程记录。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: StrictInt
    markdown: Body
    type: Identifier
    actor: Literal["student", "system", "ai", "teacher", "unknown"] = "unknown"
    event_id: Identifier | None = None
    occurred_at: AwareDatetime | None = None
    source_file: Identifier | None = None
    page: Annotated[StrictInt, Field(ge=0)] | None = None
    source_ref: Identifier | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DataPackage(BaseModel):
    """绑定不可变快照标识、阅读顺序和包内唯一编号的数据包。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    package_id: Identifier
    units: list[Unit]
    context: PackageContext = Field(default_factory=PackageContext)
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
        """返回指定编号的原始材料，未找到时返回空值。"""
        return next((unit for unit in self.units if unit.id == unit_id), None)
