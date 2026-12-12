"""把 `configs/model_config.yaml` 读成 `ModelConfig`，并据此建出各角色的 ChatModel。

文件形状：

    providers:            # 角色 → 模型端点绑定，键名即 Engine 消费的角色名
      rater_1: {client, model, api_base, api_key_env, params}
      rater_2: ...
      rater_3: ...        # 可选，只在真正触发仲裁时才需要
      feedback: ...
    runtime:              # 运行期参数，整段或逐字段都可省略
      max_workers, timeout_seconds, max_retries, context_budget_tokens
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.config.errors import format_validation_error
from src.contracts.errors import EngineConfigError as EngineConfigError
from src.providers.chat_models import (
    MissingApiKeyError,
    ProviderEntry,
    build_chat_model,
    read_api_keys,
)

REQUIRED_PROVIDERS = ("rater_1", "rater_2", "feedback")


class RuntimeConfig(BaseModel):
    """运行期参数。

    Attributes:
        max_workers: 全局同时进行的 LLM 调用数上限（同一 Engine 实例上所有请求共享）。
        timeout_seconds: 单次 LLM 调用的超时。
        max_retries: 首次失败后的额外重试次数（只对连接错误、429、5xx 生效）。
        context_budget_tokens: 数据包估算 token 数的准入上限，超限直接拒绝。
        max_units: 单份数据包允许的最大单元数，超限直接拒绝。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_workers: int = Field(default=8, ge=1)
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    context_budget_tokens: int = Field(default=48000, ge=1)
    max_units: int = Field(default=2000, ge=1)


DEFAULT_RUNTIME = RuntimeConfig()


class ModelConfig(BaseModel):
    """`model_config.yaml` 的完整内容。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    providers: dict[str, ProviderEntry]
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)

    @model_validator(mode="after")
    def _require_roles(self) -> ModelConfig:
        missing = [name for name in REQUIRED_PROVIDERS if name not in self.providers]
        if missing:
            raise ValueError(
                f"providers 缺少必需角色：{missing}。"
                "rater_1/rater_2 是独立双链路评价所必需，feedback 每次评价都要用"
            )
        return self


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise EngineConfigError(f"model_config 不存在：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise EngineConfigError(f"{path} 不是合法的 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise EngineConfigError(f"{path} 的顶层应是一组键值对，当前是 {type(data).__name__}。")
    return data


def _config_error(path: Path, exc: ValidationError, *, prefix: str = "") -> EngineConfigError:
    message = format_validation_error(str(path), exc, prefix=prefix)
    runtime_extra = [
        err
        for err in exc.errors()
        if err["type"] == "extra_forbidden" and (prefix == "runtime" or err["loc"][0] == "runtime")
    ]
    if runtime_extra:
        message += f"\n  runtime 可用字段：{sorted(RuntimeConfig.model_fields)}"
    return EngineConfigError(message)


def load_model_config(path: Path) -> ModelConfig:
    """读取并校验整份 model_config；不读密钥，因此没有 .env 也能校验。

    Raises:
        EngineConfigError: 文件缺失、结构不合法、必需角色缺失或字段写错。
    """
    data = _read_yaml(path)
    if "providers" not in data:
        raise EngineConfigError(
            f"model_config 缺少 providers 段：{path}。"
            "（旧格式用 raters: / stages: 两组，现已合并为单一 providers: 映射。）"
        )
    try:
        return ModelConfig.model_validate(data)
    except ValidationError as exc:
        raise _config_error(path, exc) from exc


def load_runtime_config(path: Path) -> RuntimeConfig:
    """只读 runtime 段。

    文件或整段缺失时用默认值：runtime 是可选的运行期参数，注入模型的测试路径也没有
    providers 段。但写了却写错（拼错的键、越界、类型不对）一律报错。
    """
    if not path.exists():
        return DEFAULT_RUNTIME
    raw = _read_yaml(path).get("runtime")
    if raw is None:
        return DEFAULT_RUNTIME
    if not isinstance(raw, dict):
        raise EngineConfigError(
            f"{path} 的 runtime 段应是一组键值对，当前是 {type(raw).__name__}。"
        )
    try:
        return RuntimeConfig.model_validate(raw)
    except ValidationError as exc:
        raise _config_error(path, exc, prefix="runtime") from exc


def build_chat_models(config: ModelConfig) -> dict[str, BaseChatModel]:
    """按 model_config 为每个角色建一个 ChatModel。

    rater_3 允许缺失——它只在真正触发仲裁时才需要，报错时机在 reconcile。

    Raises:
        EngineConfigError: 某个 api_key_env 在环境里没有值。
    """
    try:
        keys = read_api_keys(entry.api_key_env for entry in config.providers.values())
    except MissingApiKeyError as exc:
        raise EngineConfigError(str(exc)) from exc
    runtime = config.runtime
    return {
        role: build_chat_model(
            entry,
            api_key=keys[entry.api_key_env],
            timeout_seconds=runtime.timeout_seconds,
            max_retries=runtime.max_retries,
        )
        for role, entry in config.providers.items()
    }
