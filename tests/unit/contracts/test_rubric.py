"""三层量规模型 `Rubric → Domain → Dim → Point` 校验与加载测试（ADR-0008）。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from src.config.compiler import load_rubric
from src.contracts.errors import ConfigCompileError
from src.contracts.rubric import Dim, Point, Rubric

_DESCRIPTORS = {4: "四档描述", 3: "三档描述", 2: "二档描述", 1: "一档描述"}

_VALID: dict[str, Any] = {
    "id": "engineering-competency",
    "name": "复杂工程问题解决能力评价指标",
    "scale": {
        "min": 1,
        "max": 4,
        "levels": {4: "优秀", 3: "良好", 2: "合格", 1: "待改进"},
    },
    "domains": [
        {
            "id": "A",
            "name": "问题认知与分析能力",
            "dims": [
                {
                    "id": "A1",
                    "name": "复杂问题的识别和界定",
                    "description": "能够识别并分析复杂工程问题的关键要素。",
                    "points": [
                        {
                            "id": "A1-1",
                            "name": "关键变量识别",
                            "weight": 0.4,
                            "descriptors": dict(_DESCRIPTORS),
                        },
                        {
                            "id": "A1-2",
                            "name": "问题界定",
                            "weight": 0.6,
                            "descriptors": dict(_DESCRIPTORS),
                        },
                    ],
                },
                {
                    "id": "A2",
                    "name": "系统性思维与逻辑推理",
                    "description": "将问题视为整体系统。",
                    "descriptors": dict(_DESCRIPTORS),
                },
            ],
        },
        {
            "id": "F",
            "name": "职业发展与责任意识",
            "dims": [
                {
                    "id": "F2",
                    "name": "工程伦理与社会责任",
                    "points": [
                        {
                            "id": "F2-1",
                            "name": "数据真实性",
                            "weight": 1.0,
                            "descriptors": dict(_DESCRIPTORS),
                        }
                    ],
                }
            ],
        },
    ],
}


def _copy() -> dict[str, Any]:
    return copy.deepcopy(_VALID)


# ── 正常构建、隐含观测点与无损往返 ─────────────────────────────────────────────


def test_valid_rubric_supports_explicit_and_implicit_dims() -> None:
    rubric = Rubric.model_validate(_VALID)

    assert rubric.id == "engineering-competency"
    assert rubric.dim_ids() == ["A1", "A2", "F2"]
    assert rubric.get_domain("A") is not None
    assert rubric.get_domain("Z") is None
    assert rubric.get_dim("a1") is None  # 区分大小写

    a1 = rubric.get_dim("A1")
    assert a1 is not None
    assert [p.id for p in a1.points] == ["A1-1", "A1-2"]
    assert all(not p.implicit for p in a1.points)
    assert a1.get_point("A1-1") is not None
    assert a1.get_point("nope") is None

    a2 = rubric.get_dim("A2")
    assert a2 is not None
    assert a2.points == [
        Point(
            id="A2",
            name="系统性思维与逻辑推理",
            weight=1.0,
            descriptors=dict(_DESCRIPTORS),
            implicit=True,
        )
    ]

    f2 = rubric.get_dim("F2")
    assert f2 is not None
    assert f2.description == ""


def test_rubric_round_trips_through_dict_and_is_frozen() -> None:
    rubric = Rubric.model_validate(_VALID)

    rebuilt = Rubric.model_validate(rubric.model_dump())
    assert rebuilt == rubric

    with pytest.raises(ValidationError):
        rubric.name = "changed"  # type: ignore[misc]


def test_dim_with_both_points_and_descriptors_is_rejected() -> None:
    data = _copy()
    data["domains"][0]["dims"][0]["descriptors"] = dict(_DESCRIPTORS)

    with pytest.raises(ValidationError, match="二选一"):
        Rubric.model_validate(data)


def test_dim_with_neither_points_nor_descriptors_is_rejected() -> None:
    data = _copy()
    del data["domains"][0]["dims"][1]["descriptors"]

    with pytest.raises(ValidationError, match="points 或 descriptors"):
        Rubric.model_validate(data)


def test_dim_accepts_null_description() -> None:
    dim = Dim.model_validate(
        {"id": "X1", "name": "示例", "description": None, "descriptors": dict(_DESCRIPTORS)}
    )
    assert dim.description == ""


# ── scale 校验 ───────────────────────────────────────────────────────────────


def test_scale_rejects_max_not_greater_than_min() -> None:
    data = _copy()
    data["scale"] = {"min": 4, "max": 4, "levels": {4: "优秀"}}

    with pytest.raises(ValidationError, match="必须大于"):
        Rubric.model_validate(data)


def test_scale_rejects_missing_or_extra_or_blank_level() -> None:
    missing = _copy()
    del missing["scale"]["levels"][2]
    with pytest.raises(ValidationError, match="缺少档位"):
        Rubric.model_validate(missing)

    extra = _copy()
    extra["scale"]["levels"][5] = "超纲"
    with pytest.raises(ValidationError, match="量表外档位"):
        Rubric.model_validate(extra)

    blank = _copy()
    blank["scale"]["levels"][1] = "   "
    with pytest.raises(ValidationError, match="空文本"):
        Rubric.model_validate(blank)


def test_scale_accepts_string_rank_keys_and_rejects_non_int_keys() -> None:
    data = _copy()
    data["scale"]["levels"] = {"4": "优秀", "3": "良好", "2": "合格", "1": "待改进"}
    rubric = Rubric.model_validate(data)
    assert rubric.scale.levels[4] == "优秀"

    bad = _copy()
    bad["scale"]["levels"] = {"high": "优秀", 3: "良好", 2: "合格", 1: "待改进"}
    with pytest.raises(ValidationError, match="档位键必须是整数"):
        Rubric.model_validate(bad)

    bool_key = _copy()
    bool_key["scale"]["levels"] = {True: "待改进", 4: "优秀", 3: "良好", 2: "合格"}
    with pytest.raises(ValidationError, match="档位键必须是整数"):
        Rubric.model_validate(bool_key)


# ── 观测点权重与档位描述 ──────────────────────────────────────────────────────


def test_point_descriptors_must_cover_every_scale_rank() -> None:
    data = _copy()
    del data["domains"][0]["dims"][0]["points"][0]["descriptors"][3]

    with pytest.raises(ValidationError, match="A1-1"):
        Rubric.model_validate(data)


def test_implicit_dim_descriptors_must_cover_every_scale_rank() -> None:
    data = _copy()
    data["domains"][0]["dims"][1]["descriptors"][2] = "  "

    with pytest.raises(ValidationError, match="A2"):
        Rubric.model_validate(data)


@pytest.mark.parametrize("bad_weight", [0, 0.0, -0.2, True, "0.4"])
def test_invalid_weight_is_rejected(bad_weight: Any) -> None:
    data = _copy()
    data["domains"][0]["dims"][0]["points"][0]["weight"] = bad_weight

    with pytest.raises(ValidationError, match="weight"):
        Rubric.model_validate(data)


def test_weights_must_sum_to_one_with_float_tolerance() -> None:
    bad = _copy()
    bad["domains"][0]["dims"][0]["points"][0]["weight"] = 0.5  # 0.5 + 0.6 = 1.1
    with pytest.raises(ValidationError, match=r"1\.1"):
        Rubric.model_validate(bad)

    ok = _copy()
    ok["domains"][0]["dims"][0]["points"] = [
        {"id": f"A1-{i}", "name": f"点{i}", "weight": w, "descriptors": dict(_DESCRIPTORS)}
        for i, w in enumerate([0.25, 0.25, 0.3, 0.2], start=1)
    ]
    assert len(Rubric.model_validate(ok).get_dim("A1").points) == 4


# ── 唯一性与字段约束 ─────────────────────────────────────────────────────────


def test_duplicate_ids_are_rejected_at_every_level() -> None:
    dup_domain = _copy()
    dup_domain["domains"][1]["id"] = "A"
    with pytest.raises(ValidationError, match="一级指标 id 'A' 重复"):
        Rubric.model_validate(dup_domain)

    dup_dim = _copy()
    dup_dim["domains"][1]["dims"][0]["id"] = "A1"
    with pytest.raises(ValidationError, match="二级指标 id 'A1' 重复"):
        Rubric.model_validate(dup_dim)

    dup_point = _copy()
    dup_point["domains"][0]["dims"][0]["points"][1]["id"] = "A1-1"
    with pytest.raises(ValidationError, match="观测点 id 'A1-1' 重复"):
        Rubric.model_validate(dup_point)


def test_blank_names_and_extra_fields_are_rejected() -> None:
    blank = _copy()
    blank["name"] = "   "
    with pytest.raises(ValidationError, match="name不能为空"):
        Rubric.model_validate(blank)

    extra = _copy()
    extra["unknown_key"] = 1
    with pytest.raises(ValidationError, match="Extra inputs"):
        Rubric.model_validate(extra)


# ── load_rubric 文件加载与中文报错 ────────────────────────────────────────────


def test_load_rubric_reads_yaml_and_formats_chinese_errors(tmp_path: Path) -> None:
    task_dir = tmp_path / "tasks" / "demo"
    task_dir.mkdir(parents=True)
    path = task_dir / "rubric.yaml"

    with pytest.raises(ConfigCompileError, match="量规文件不存在"):
        load_rubric(tmp_path, "demo")

    path.write_text(yaml.safe_dump(_VALID, allow_unicode=True), encoding="utf-8")
    assert load_rubric(tmp_path, "demo") == Rubric.model_validate(_VALID)

    bad = _copy()
    bad["domains"][0]["dims"][0]["points"][0]["weight"] = 0.5
    path.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigCompileError) as exc:
        load_rubric(tmp_path, "demo")
    msg = str(exc.value)
    assert "rubric.yaml" in msg
    assert "1.1" in msg
    assert "Value error" not in msg


def test_shipped_experiment_rubric_loads_cleanly() -> None:
    rubric = load_rubric("configs", "experiment")

    assert rubric.id == "experiment"
    assert rubric.name == "AI 磁学实验评价量规"
    assert [d.id for d in rubric.domains] == ["A", "B", "C", "D", "F"]
    assert rubric.dim_ids() == ["A1", "A3", "B1", "C3", "D1", "D3", "F2"]
    assert sum(len(d.points) for d in rubric.all_dims()) == 22
