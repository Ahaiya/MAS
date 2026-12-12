"""
配置加载：按约定路径读 configs/ 下的量规、提示词与仲裁策略。

仲裁策略在 `{root}/adjudication.yaml`
提示词在 `{root}/prompts/{stage}.yaml`
量规在`{root}/tasks/{task_id}/dimension/{dim_id}_rubric.yaml`
评阅指引在 `{root}/tasks/{task_id}/guidance.yaml`（可缺省）
任务由调用现场传入。

"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain_core.prompts import ChatPromptTemplate
from pydantic import ValidationError

from src.config.errors import ConfigCompileError, format_validation_error
from src.config.rubric_validation import validate_rubric
from src.contracts.configuration import AdjudicationPolicy, Guidance, RubricSnapshot
from src.contracts.rubric import Rubric
from src.providers.prompt_loader import load_prompt

# 提示词阶段名 = 文件名（`{configs_root}/prompts/{stage}.yaml`）。
PROMPT_STAGES = ("select", "extraction", "scoring", "adjudication", "feedback")


def _build_rubric_snapshot(rubric_file_data: dict[str, Any]) -> RubricSnapshot:
    """把一份 `{dim_id}_rubric.yaml` 读成 RubricSnapshot。

    结构与 YAML 一一对应，只做类型规整（档位键 YAML 可能解析成 int 也可能是
    str，统一成 int）。观测点以 code 为唯一标识，不再派生第二套 id。"""

    scale_data: dict[str, Any] = rubric_file_data["scale"]
    scale_min: int = int(scale_data["min"])
    scale_max: int = int(scale_data["max"])

    dimensions = [
        {
            "code": str(dim_raw["code"]),
            "name": str(dim_raw["name"]),
            # 观测点权重，聚合 dim 分时用（rubric_validation 保证必填且和为 1.0）
            "weight": float(dim_raw["weight"]),
            "anchors": {int(rank): str(text) for rank, text in dim_raw["anchors"].items()},
        }
        for dim_raw in rubric_file_data["dimensions"]
    ]

    return RubricSnapshot(
        dim_id=str(rubric_file_data["dim_id"]),
        dim_name=str(rubric_file_data["dim_name"]),
        indicator_description=str(rubric_file_data["indicator_description"]),
        dimensions=dimensions,
        scale_min=scale_min,
        scale_max=scale_max,
        scale_levels={int(rank): str(label) for rank, label in scale_data["levels"].items()},
    )


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigCompileError(f"{path} 不是合法的 YAML：{exc}") from exc


def prompt_path(configs_root: Path | str, stage: str) -> Path:
    """提示词按约定固定在 `{configs_root}/prompts/{stage}.yaml`——文件名即阶段名。"""
    return Path(configs_root) / "prompts" / f"{stage}.yaml"


def load_stage_prompt(configs_root: Path | str, stage: str) -> ChatPromptTemplate:
    """读取约定路径下的阶段提示词，把底层 IO/格式错误统一包装成 `ConfigCompileError`。"""
    path = prompt_path(configs_root, stage)
    try:
        return load_prompt(path)
    except (FileNotFoundError, yaml.YAMLError, ValueError) as exc:
        raise ConfigCompileError(str(exc)) from exc


def load_adjudication_policy(configs_root: Path | str) -> AdjudicationPolicy:
    """读 `{configs_root}/adjudication.yaml` 建 `AdjudicationPolicy`。"""

    path = Path(configs_root) / "adjudication.yaml"
    if not path.exists():
        raise ConfigCompileError(f"仲裁策略文件不存在：{path}")
    raw = _read_yaml(path)
    data = {} if raw is None else raw
    try:
        return AdjudicationPolicy.model_validate(data)
    except ValidationError as exc:
        raise ConfigCompileError(format_validation_error(str(path), exc)) from exc


def list_task_dimension_ids(configs_root: Path | str, task_id: str) -> list[str]:
    """列出某任务下所有二级指标 dim_id（按文件名排序），用于"缺省评全部二级指标"。"""
    dimension_dir = Path(configs_root) / "tasks" / task_id / "dimension"
    if not dimension_dir.exists():
        raise ConfigCompileError(f"Task dimension directory not found: {dimension_dir}")
    suffix = "_rubric.yaml"
    return sorted(p.name[: -len(suffix)] for p in dimension_dir.glob(f"*{suffix}"))


def load_task_guidance(configs_root: Path | str, task_id: str) -> Guidance:
    """读 `{configs_root}/tasks/{task_id}/guidance.yaml` 建 `Guidance`。

    **文件不存在返回空指引**——指引可缺省，这是它与量规的根本区别（量规缺失必须报错）。
    `by_dim` 的键校验为该任务真实存在的 dim_id：写错了必须在加载时响，否则教师
    以为写了、实际一个字都没进 prompt。"""

    path = Path(configs_root) / "tasks" / task_id / "guidance.yaml"
    if not path.exists():
        return Guidance()

    raw = _read_yaml(path)
    data = {} if raw is None else raw
    try:
        guidance = Guidance.model_validate(data)
    except ValidationError as exc:
        raise ConfigCompileError(format_validation_error(str(path), exc)) from exc

    known_dim_ids = set(list_task_dimension_ids(configs_root, task_id))
    unknown = sorted(key for key in guidance.by_dim if key not in known_dim_ids)
    if unknown:
        raise ConfigCompileError(
            f"{path} 校验失败：\n"
            f"  by_dim：包含任务 '{task_id}' 下不存在的二级指标 {unknown}，"
            f"可用的是 {sorted(known_dim_ids)}"
        )

    return guidance


def load_rubric(configs_root: Path | str, task_id: str) -> Rubric:
    """读 `{configs_root}/tasks/{task_id}/rubric.yaml` 构建 `Rubric`。"""
    path = Path(configs_root) / "tasks" / task_id / "rubric.yaml"
    if not path.exists():
        raise ConfigCompileError(f"量规文件不存在：{path}")
    raw = _read_yaml(path)
    data = {} if raw is None else raw
    try:
        return Rubric.model_validate(data)
    except ValidationError as exc:
        raise ConfigCompileError(format_validation_error(str(path), exc)) from exc


def load_dimension_rubric(configs_root: Path | str, task_id: str, dim_id: str) -> RubricSnapshot:
    """读 configs/tasks/{task_id}/dimension/{dim_id}_rubric.yaml 构建 RubricSnapshot。"""

    path = Path(configs_root) / "tasks" / task_id / "dimension" / f"{dim_id}_rubric.yaml"
    if not path.exists():
        raise ConfigCompileError(f"Dimension rubric file not found: {path}")
    data = _read_yaml(path)
    # 先校验后构建：缺字段在这里响，而不是烂到 prompt 里变成"没有量规也照样打分"。
    validate_rubric(data, source=str(path))
    return _build_rubric_snapshot(data)
