"""评阅指引（guidance）的加载与拼接。

指引与量规的根本区别：**可缺省**。量规缺失必须报错，指引缺失是常态。"""

from pathlib import Path

import pytest

from src.config.compiler import load_task_guidance
from src.config.errors import ConfigCompileError

_RUBRIC = """
id: "demo"
name: "示例量规"
scale:
  min: 1
  max: 5
  levels:
    5: "优秀"
    4: "良好"
    3: "中等"
    2: "合格"
    1: "待改进"
domains:
  - id: "A"
    name: "能力域 A"
    dims:
      - id: "A1"
        name: "维度 A1"
        description: "desc"
        points:
          - id: "A1-1"
            name: "观测点"
            weight: 1.0
            descriptors: {5: "很好", 4: "好", 3: "中", 2: "差", 1: "很差"}
      - id: "A3"
        name: "维度 A3"
        description: "desc"
        descriptors: {5: "很好", 4: "好", 3: "中", 2: "差", 1: "很差"}
"""


def _task(tmp_path: Path) -> Path:
    task_dir = tmp_path / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (task_dir / "rubric.yaml").write_text(_RUBRIC, encoding="utf-8")
    return tmp_path


def _write_guidance(configs_root: Path, body: str) -> None:
    (configs_root / "tasks" / "t1" / "guidance.yaml").write_text(body, encoding="utf-8")


def test_missing_file_yields_empty_guidance(tmp_path: Path) -> None:
    guidance = load_task_guidance(_task(tmp_path), "t1")

    assert guidance.for_dim("A1") == ""
    assert guidance.fingerprint("A1") == ""


def test_overall_reaches_every_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'overall: "这批是大二学生。"\n')

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("A1") == "这批是大二学生。"
    assert guidance.for_dim("A3") == "这批是大二学生。"


def test_by_dim_entry_appends_to_overall_only_for_that_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(
        configs_root,
        'overall: "全局背景。"\nby_dim:\n  A3: "注意误差分析。"\n',
    )

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("A3") == "全局背景。\n\n注意误差分析。"
    assert guidance.for_dim("A1") == "全局背景。"


def test_by_dim_alone_without_overall(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'by_dim:\n  A3: "注意误差分析。"\n')

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("A3") == "注意误差分析。"
    assert guidance.for_dim("A1") == ""


def test_unknown_dim_id_in_by_dim_raises_naming_the_key(tmp_path: Path) -> None:
    """写了不存在的 dim_id（含大小写不一致）必须报错——否则教师以为写了、实际没进 prompt。"""
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'by_dim:\n  zz9: "永远不会生效的一段话。"\n')

    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")

    assert "zz9" in str(exc.value)


def test_empty_file_yields_empty_guidance(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "")

    assert load_task_guidance(configs_root, "t1").for_dim("A1") == ""


def test_fingerprint_tracks_the_text_injected_into_that_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'overall: "全局背景。"\nby_dim:\n  A3: "注意误差分析。"\n')
    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.fingerprint("A1") != guidance.fingerprint("A3")

    _write_guidance(configs_root, 'overall: "全局背景改了。"\n')
    assert load_task_guidance(configs_root, "t1").fingerprint("A1") != guidance.fingerprint("A1")


def test_unknown_field_raises_chinese_validation_error(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'by_dims:\n  A1: "拼错了键名"\n')

    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")

    msg = str(exc.value)
    assert "guidance.yaml" in msg
    assert "by_dims：无法识别的字段" in msg


def test_non_mapping_top_level_raises_chinese_validation_error(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "- not a mapping\n")

    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")

    msg = str(exc.value)
    assert "guidance.yaml" in msg
    assert "应是一组键值对" in msg


def test_non_string_overall_or_by_dim_value_raises_chinese_validation_error(
    tmp_path: Path,
) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "overall: 123\nby_dim:\n  A1: [1, 2]\n")

    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")

    msg = str(exc.value)
    assert "guidance.yaml" in msg
    assert "overall：必须是字符串" in msg
    assert "by_dim.A1：必须是字符串" in msg


def test_invalid_yaml_raises_config_compile_error(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "overall: [unclosed\n")

    with pytest.raises(ConfigCompileError, match="YAML"):
        load_task_guidance(configs_root, "t1")


def test_null_fields_normalize_to_empty_and_non_dict_by_dim_fails(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "overall:\nby_dim:\n")
    assert load_task_guidance(configs_root, "t1").for_dim("A1") == ""

    _write_guidance(configs_root, "by_dim:\n  - A1\n")
    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")
    assert "by_dim：应是一组键值对" in str(exc.value)
