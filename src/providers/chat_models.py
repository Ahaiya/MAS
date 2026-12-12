"""模型工厂：把一个 provider 条目建成 LangChain 的 ChatModel。

职责边界：model / api_base / params 只来自 yaml，密钥值只来自环境变量，没有任何兜底。
本模块不了解量规、策略或编排。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, create_model
from pydantic_settings import BaseSettings


class ProviderEntry(BaseModel):
    """一个角色到一个模型端点的绑定（`model_config.yaml` 里 `providers.<角色>` 的一项）。

    Attributes:
        client: 用哪个 LangChain 集成：`deepseek` 用 `ChatDeepSeek`，`openai` 用 `ChatOpenAI`
            （百炼等 OpenAI 兼容接口）。
        model: 模型名。
        api_base: 接口地址。
        api_key_env: 存放密钥的环境变量名，按厂商命名。
        params: 透传给 ChatModel 的参数，如 `temperature`、`extra_body`。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    client: Literal["deepseek", "openai"]
    model: str = Field(min_length=1)
    api_base: str = Field(min_length=1)
    api_key_env: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class MissingApiKeyError(Exception):
    """某个 `api_key_env` 在环境里没有值。"""

    def __init__(self, env_names: list[str]) -> None:
        self.env_names = env_names
        super().__init__(
            f"环境变量 {'、'.join(repr(n) for n in env_names)} 没有值。请在 .env 里设置——"
            "密钥不会回退到其他变量，以免把某个厂商的 key 发给另一个厂商。"
        )


def read_api_keys(env_names: Iterable[str]) -> dict[str, SecretStr]:
    """用 pydantic-settings 从环境变量读出一组密钥。

    Raises:
        MissingApiKeyError: 有变量没设置或为空串。
    """
    names = sorted(set(env_names))
    fields: dict[str, Any] = dict.fromkeys(names, (SecretStr, ...))
    settings_model = create_model("ApiKeys", __base__=BaseSettings, **fields)
    try:
        settings = settings_model()
    except ValidationError as exc:
        missing = sorted({str(err["loc"][0]) for err in exc.errors()})
        raise MissingApiKeyError(missing) from exc

    keys: dict[str, SecretStr] = {name: getattr(settings, name) for name in names}
    empty = [name for name, key in keys.items() if not key.get_secret_value()]
    if empty:
        raise MissingApiKeyError(empty)
    return keys


def build_chat_model(
    entry: ProviderEntry,
    *,
    api_key: SecretStr,
    timeout_seconds: float,
    max_retries: int,
) -> BaseChatModel:
    """按条目建一个 ChatModel；超时和重试交给集成包自带的参数。

    重试由底层 openai SDK 完成，只对连接错误、429 和 5xx 重试，鉴权失败等错误不重试。
    """
    kwargs: dict[str, Any] = {
        "model": entry.model,
        "base_url": entry.api_base,
        "api_key": api_key,
        "timeout": timeout_seconds,
        "max_retries": max_retries,
        **entry.params,
    }
    if entry.client == "deepseek":
        return ChatDeepSeek(**kwargs)
    return ChatOpenAI(**kwargs)
