"""评阅指引（guidance）的加载与拼接。

指引与量规的根本区别：**可缺省**。量规缺失必须报错，指引缺失是常态。"""

from pathlib import Path

import pytest

from src.config.compiler import load_task_guidance
from src.config.errors import ConfigCompileError

_RUBRIC = """
dim_id: "{dim_id}"
dim_name: "维度"
indicator_description: "desc"
scale:
  min: 1
  max: 5
  levels:
    5: "优秀"
    1: "待改进"
dimensions:
  - code: "{code}"
    name: "观测点"
    weight: 1.0
    anchors:
      5: "很好"
      4: "好"
      3: "中"
      2: "差"
      1: "很差"
"""


def _task(tmp_path: Path, dim_ids: tuple[str, ...] = ("a1", "a3")) -> Path:
    dimension_dir = tmp_path / "tasks" / "t1" / "dimension"
    dimension_dir.mkdir(parents=True)
    for i, dim_id in enumerate(dim_ids, start=1):
        (dimension_dir / f"{dim_id}_rubric.yaml").write_text(
            _RUBRIC.format(dim_id=dim_id, code=f"{dim_id.upper()}-{i}"), encoding="utf-8"
        )
    return tmp_path


def _write_guidance(configs_root: Path, body: str) -> None:
    (configs_root / "tasks" / "t1" / "guidance.yaml").write_text(body, encoding="utf-8")


def test_missing_file_yields_empty_guidance(tmp_path: Path) -> None:
    guidance = load_task_guidance(_task(tmp_path), "t1")

    assert guidance.for_dim("a1") == ""
    assert guidance.fingerprint("a1") == ""


def test_overall_reaches_every_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'overall: "这批是大二学生。"\n')

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("a1") == "这批是大二学生。"
    assert guidance.for_dim("a3") == "这批是大二学生。"


def test_by_dim_entry_appends_to_overall_only_for_that_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(
        configs_root,
        'overall: "全局背景。"\nby_dim:\n  a3: "注意误差分析。"\n',
    )

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("a3") == "全局背景。\n\n注意误差分析。"
    assert guidance.for_dim("a1") == "全局背景。"


def test_by_dim_alone_without_overall(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'by_dim:\n  a3: "注意误差分析。"\n')

    guidance = load_task_guidance(configs_root, "t1")

    assert guidance.for_dim("a3") == "注意误差分析。"
    assert guidance.for_dim("a1") == ""


def test_unknown_dim_id_in_by_dim_raises_naming_the_key(tmp_path: Path) -> None:
    """写了不存在的 dim_id 必须报错——否则教师以为写了、实际一个字没进 prompt。"""
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'by_dim:\n  zz9: "永远不会生效的一段话。"\n')

    with pytest.raises(ConfigCompileError) as exc:
        load_task_guidance(configs_root, "t1")

    assert "zz9" in str(exc.value)


def test_empty_file_yields_empty_guidance(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, "")

    assert load_task_guidance(configs_root, "t1").for_dim("a1") == ""


def test_fingerprint_tracks_the_text_injected_into_that_dim(tmp_path: Path) -> None:
    configs_root = _task(tmp_path)
    _write_guidance(configs_root, 'overall: "全局背景。"\nby_dim:\n  a3: "注意误差分析。"\n')
    guidance = load_task_guidance(configs_root, "t1")

    # 两个 dim 拿到的文本不同，指纹就不同；改写了指引，指纹随之变。
    assert guidance.fingerprint("a1") != guidance.fingerprint("a3")

    _write_guidance(configs_root, 'overall: "全局背景改了。"\n')
    assert load_task_guidance(configs_root, "t1").fingerprint("a1") != guidance.fingerprint("a1")
