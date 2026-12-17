"""
配置加载：按约定路径读 configs/ 下的量规、提示词、评阅指引与仲裁策略。

仲裁策略在 `{root}/adjudication.yaml`
提示词在 `{root}/prompts/{stage}.yaml`
量规在 `{root}/tasks/{task_id}/rubric.yaml`
评阅指引在 `{root}/tasks/{task_id}/guidance.yaml`（可缺省）
任务由调用现场传入。见 ADR-0006 与 ADR-0008。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain_core.prompts import ChatPromptTemplate
from pydantic import ValidationError

from src.config.errors import ConfigCompileError, format_validation_error
from src.contracts.configuration import AdjudicationPolicy, Guidance
from src.contracts.rubric import Rubric
from src.providers.prompt_loader import load_prompt

# 提示词阶段名 = 文件名（`{configs_root}/prompts/{stage}.yaml`）。
PROMPT_STAGES = ("select", "extraction", "scoring", "adjudication", "feedback", "overall_feedback")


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


def load_task_guidance(
    configs_root: Path | str, task_id: str, *, rubric: Rubric | None = None
) -> Guidance:
    """读 `{configs_root}/tasks/{task_id}/guidance.yaml` 建 `Guidance`。

    **文件不存在返回空指引**——指引可缺省，这是它与量规的根本区别（量规缺失必须报错）。
    `by_dim` 的键按原文 `dim_id` 校验：写错了必须在加载时响，否则教师以为写了、
    实际一个字都没进 prompt。"""

    path = Path(configs_root) / "tasks" / task_id / "guidance.yaml"
    if not path.exists():
        return Guidance()

    raw = _read_yaml(path)
    data = {} if raw is None else raw
    try:
        guidance = Guidance.model_validate(data)
    except ValidationError as exc:
        raise ConfigCompileError(format_validation_error(str(path), exc)) from exc

    resolved_rubric = rubric if rubric is not None else load_rubric(configs_root, task_id)
    known_dim_ids = set(resolved_rubric.dim_ids())
    unknown = sorted(key for key in guidance.by_dim if key not in known_dim_ids)
    if unknown:
        raise ConfigCompileError(
            f"{path} 校验失败：\n"
            f"  by_dim：包含任务 '{task_id}' 下不存在的二级指标 {unknown}，"
            f"可用的是 {resolved_rubric.dim_ids()}"
        )

    return guidance
