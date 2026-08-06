"""量规的读写：校验用引擎的 `validate_rubric()`，写盘用 ruamel round-trip。

两条规矩：

1. **不合法就不落盘**。教师以为存好了，几天后发起批量评价才整批炸，炸的是别人的时间。
   规则的唯一来源是 `validate_rubric()`，这里一条也不重写。
2. **写回保住注释与块标量风格**（见 `workbench/yaml_io.py`）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from src.config.errors import ConfigCompileError
from src.config.rubric_validation import validate_rubric
from workbench.envelope import NotFoundError
from workbench.paths import Workspace
from workbench.yaml_io import load_document, plain, write_preserving


def read_rubric(workspace: Workspace, task: str, dim: str) -> Dict[str, Any]:
    """读一份量规的原始结构（给编辑器用，不是 RubricSnapshot）。"""
    path = workspace.rubric_file(task, dim)
    if not path.exists():
        raise NotFoundError(f"量规不存在：{path}")
    result: Dict[str, Any] = plain(load_document(path))
    return result


def write_rubric(workspace: Workspace, task: str, dim: str, data: Dict[str, Any]) -> Path:
    """校验通过才写盘。`dim_id` 必须与路径上的 `dim` 一致——不一致就是两个真相。"""
    path = workspace.rubric_file(task, dim)
    validate_rubric(data, source=str(path))
    if str(data.get("dim_id")) != dim:
        raise ConfigCompileError(
            f"{path}: 'dim_id' 是 {data.get('dim_id')!r}，与文件名里的 {dim!r} 对不上。"
        )
    return write_preserving(path, _int_rank_keys(data))


def delete_rubric(workspace: Workspace, task: str, dim: str) -> None:
    """删量规。**已有产物一律不动**——产物是花钱买来的历史，删配置不该毁历史。"""
    path = workspace.rubric_file(task, dim)
    if not path.exists():
        raise NotFoundError(f"量规不存在：{path}")
    path.unlink()


def rubric_impact(workspace: Workspace, task: str, dim: str) -> List[str]:
    """删除/改动前的影响面：这份量规下已有结果的提交有哪些。"""
    task_artifacts = workspace.artifacts_root / task
    if not task_artifacts.exists():
        return []
    return sorted(
        sub.name
        for sub in task_artifacts.iterdir()
        if sub.is_dir() and (sub / dim / "feedback.json").exists()
    )


def _int_rank_keys(data: Dict[str, Any]) -> Dict[str, Any]:
    """档位键写回 yaml 前转成整数。

    JSON 的对象键只能是字符串，所以前端送上来的是 `{"4": "…"}`。校验与加载都能吃
    字符串键（`_normalize_rank_keys` 会转），但写进 yaml 会变成 `"4":`，与手写的
    量规不是一个样子——同一份文件被界面存一次就换个模样。"""

    def ranks(mapping: Any) -> Any:
        if not isinstance(mapping, dict):
            return mapping
        return {_as_rank(key): value for key, value in mapping.items()}

    result = dict(data)
    scale = data.get("scale")
    if isinstance(scale, dict):
        result["scale"] = {**scale, "levels": ranks(scale.get("levels"))}
    points = data.get("dimensions")
    if isinstance(points, list):
        result["dimensions"] = [
            {**point, "anchors": ranks(point.get("anchors"))} if isinstance(point, dict) else point
            for point in points
        ]
    return result


def _as_rank(key: Any) -> Any:
    try:
        return int(key)
    except (TypeError, ValueError):
        return key  # 转不了就原样留着，让 validate_rubric 去说它哪里不对
