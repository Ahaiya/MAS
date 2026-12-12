"""提示词加载：把 `configs/prompts/<stage>.yaml` 读成 `ChatPromptTemplate`。

YAML 只有一个键 `prompt_template`，内容是 Jinja2 模板，整段作为一条 human 消息发给模型。
本模块只做 IO 和渲染，不了解量规、策略或编排。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain_core.prompts import ChatPromptTemplate


def load_prompt(path: str | Path) -> ChatPromptTemplate:
    """读取一份提示词 YAML，构建 jinja2 格式的 `ChatPromptTemplate`。

    Raises:
        FileNotFoundError: 文件不存在。
        yaml.YAMLError: YAML 语法错误。
        ValueError: 缺少字符串类型的 `prompt_template`。
    """
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"提示词文件不存在：{file_path}")

    try:
        data = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise yaml.YAMLError(f"{file_path} 不是合法的 YAML：{exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("prompt_template"), str):
        raise ValueError(f"{file_path} 缺少字符串类型的 'prompt_template'。")

    return ChatPromptTemplate.from_messages(
        [("human", data["prompt_template"])], template_format="jinja2"
    )


def render_prompt(template: ChatPromptTemplate, context: dict[str, Any]) -> str:
    """把模板渲染成发给模型的文本。

    走 `invoke` 而不是 `format_messages`：前者会检查模板用到的变量是否都在 context 里，
    漏传（例如漏了 `guidance`）直接报 `KeyError`，不会静默渲染成空串。
    """
    messages = template.invoke(context).to_messages()
    content = messages[0].content
    if not isinstance(content, str):
        raise TypeError(f"提示词渲染结果应为文本，实际是 {type(content).__name__}")
    return content
