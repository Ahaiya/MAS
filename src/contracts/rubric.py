"""量规契约：一个任务一份量规，固定三层结构 `rubric → domain → dim → point`。

结构与约束见 ADR-0008：
- 整份量规顶层只有一份 `scale`。
- `domain` 必填，只用于分组。
- 每个 `dim` 在 `points` 与 `descriptors` 之间二选一；写 `descriptors` 时，加载期
  自动生成一个隐含观测点（`id`/`name`/`descriptors` 取自该 dim，`weight=1.0`，
  `implicit=True`），让引擎和产物一律以 `Point` 为最小评价粒度。
- 观测点权重必须为正且同一 dim 下总和为 1；每个观测点都要覆盖量表的每一档。
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

_WEIGHT_SUM_TOLERANCE = 1e-6


def _strip_non_blank(value: Any, *, label: str) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{label}不能为空")
    return stripped


def _normalize_rank_mapping(value: Any, *, field_name: str) -> Any:
    """把 YAML 里可能为 int 或数字字符串的档位键统一成 int，文本去首尾空白。"""
    if not isinstance(value, dict):
        return value
    out: dict[int, Any] = {}
    for raw_key, raw_text in value.items():
        if isinstance(raw_key, bool):
            raise ValueError(f"{field_name} 的档位键必须是整数，实际为 {raw_key!r}")
        if isinstance(raw_key, int):
            rank = raw_key
        elif isinstance(raw_key, str) and raw_key.strip().lstrip("-").isdigit():
            rank = int(raw_key.strip())
        else:
            raise ValueError(f"{field_name} 的档位键必须是整数，实际为 {raw_key!r}")
        if rank in out:
            raise ValueError(f"{field_name} 存在重复档位键 {rank}")
        out[rank] = raw_text.strip() if isinstance(raw_text, str) else raw_text
    return out


def _check_covers_scale(
    mapping: dict[int, str], scale_min: int, scale_max: int, *, where: str
) -> None:
    expected = set(range(scale_min, scale_max + 1))
    missing = sorted(expected - mapping.keys())
    if missing:
        raise ValueError(f"{where} 缺少档位 {missing}（量表为 {scale_min}–{scale_max}）")
    extra = sorted(mapping.keys() - expected)
    if extra:
        raise ValueError(f"{where} 包含量表外档位 {extra}（量表为 {scale_min}–{scale_max}）")
    blank = [rank for rank in range(scale_min, scale_max + 1) if not mapping[rank].strip()]
    if blank:
        raise ValueError(f"{where} 在档位 {blank} 上是空文本")


class Scale(BaseModel):
    """整份量规共用的量表。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min: StrictInt
    max: StrictInt
    levels: dict[int, str]

    @field_validator("levels", mode="before")
    @classmethod
    def _parse_levels(cls, value: Any) -> Any:
        return _normalize_rank_mapping(value, field_name="levels")

    @model_validator(mode="after")
    def _validate_range_and_levels(self) -> Scale:
        if self.max <= self.min:
            raise ValueError(f"scale.max({self.max}) 必须大于 scale.min({self.min})")
        _check_covers_scale(self.levels, self.min, self.max, where="scale.levels")
        return self


class Point(BaseModel):
    """观测点：最小评价粒度，每个观测点产出唯一的最终分。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    weight: float
    descriptors: dict[int, str]
    implicit: bool = False

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="id")

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="name")

    @field_validator("weight", mode="before")
    @classmethod
    def _validate_weight(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"weight 必须是数字，实际为 {value!r}")
        weight = float(value)
        if weight <= 0:
            raise ValueError(f"weight 必须大于 0，实际为 {value!r}")
        return weight

    @field_validator("descriptors", mode="before")
    @classmethod
    def _parse_descriptors(cls, value: Any) -> Any:
        return _normalize_rank_mapping(value, field_name="descriptors")


class Dim(BaseModel):
    """二级指标：评价与产物的组织单位。

    输入时在 `points` 和 `descriptors` 之间二选一；写 `descriptors` 时自动构造一个
    `implicit=True` 的隐含观测点。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    description: str = ""
    points: list[Point] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _expand_implicit_point(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        has_points = data.get("points") is not None
        has_descriptors = data.get("descriptors") is not None
        if has_points and has_descriptors:
            raise ValueError("points 与 descriptors 只能二选一，不能同时填写")
        if not has_points and not has_descriptors:
            raise ValueError("必须填写 points 或 descriptors 其中之一")
        if has_descriptors:
            expanded = dict(data)
            descriptors = expanded.pop("descriptors")
            expanded["points"] = [
                {
                    "id": expanded.get("id"),
                    "name": expanded.get("name"),
                    "weight": 1.0,
                    "descriptors": descriptors,
                    "implicit": True,
                }
            ]
            return expanded
        return data

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="id")

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="name")

    @field_validator("description", mode="before")
    @classmethod
    def _normalize_description(cls, value: Any) -> Any:
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_points(self) -> Dim:
        seen: set[str] = set()
        for point in self.points:
            if point.id in seen:
                raise ValueError(f"二级指标 '{self.id}' 下观测点 id '{point.id}' 重复")
            seen.add(point.id)
        total = math.fsum(point.weight for point in self.points)
        if not math.isclose(total, 1.0, abs_tol=_WEIGHT_SUM_TOLERANCE):
            raise ValueError(f"二级指标 '{self.id}' 下观测点 weight 之和为 {total:g}，必须为 1.0")
        return self

    def get_point(self, point_id: str) -> Point | None:
        """按观测点 id 查找，不存在返回 None。"""
        return next((p for p in self.points if p.id == point_id), None)


class Domain(BaseModel):
    """一级指标（能力域）：只用于分组，不直接评分。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    dims: list[Dim] = Field(min_length=1)

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="id")

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="name")


class Rubric(BaseModel):
    """一个任务的完整量规。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    scale: Scale
    domains: list[Domain] = Field(min_length=1)

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="id")

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> Any:
        return _strip_non_blank(value, label="name")

    @model_validator(mode="after")
    def _validate_tree(self) -> Rubric:
        seen_domains: set[str] = set()
        seen_dims: set[str] = set()
        for domain in self.domains:
            if domain.id in seen_domains:
                raise ValueError(f"一级指标 id '{domain.id}' 重复")
            seen_domains.add(domain.id)
            for dim in domain.dims:
                if dim.id in seen_dims:
                    raise ValueError(f"二级指标 id '{dim.id}' 重复")
                seen_dims.add(dim.id)
                for point in dim.points:
                    _check_covers_scale(
                        point.descriptors,
                        self.scale.min,
                        self.scale.max,
                        where=f"观测点 '{point.id}' 的 descriptors",
                    )
        return self

    def all_dims(self) -> list[Dim]:
        """按量规书写顺序返回全部二级指标。"""
        return [dim for domain in self.domains for dim in domain.dims]

    def dim_ids(self) -> list[str]:
        """按量规书写顺序返回全部二级指标 id。"""
        return [dim.id for dim in self.all_dims()]

    def get_dim(self, dim_id: str) -> Dim | None:
        """按原文 `dim_id`（区分大小写）查找二级指标，不存在返回 None。"""
        return next((dim for dim in self.all_dims() if dim.id == dim_id), None)

    def get_domain(self, domain_id: str) -> Domain | None:
        """按原文 `domain_id` 查找一级指标，不存在返回 None。"""
        return next((domain for domain in self.domains if domain.id == domain_id), None)

    def get_domain_for_dim(self, dim_id: str) -> Domain | None:
        """查找给定 `dim_id` 所属的一级指标，不存在返回 None。"""
        for domain in self.domains:
            if any(dim.id == dim_id for dim in domain.dims):
                return domain
        return None
