"""加载固定 System 和 JSON Human 消息模板。"""

from pathlib import Path
from typing import Any

import yaml
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate


def load_prompt(path: str | Path) -> ChatPromptTemplate:
    """读取两段 Jinja2 消息模板，缺字段时明确报错。"""
    file_path = Path(path)
    data = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or any(
        not isinstance(data.get(key), str) or not data[key].strip()
        for key in ("system_template", "human_template")
    ):
        raise ValueError(f"{path} 必须包含非空 system_template 和 human_template")
    template = ChatPromptTemplate.from_messages(
        [("system", data["system_template"]), ("human", data["human_template"])],
        template_format="jinja2",
    )
    if set(data) != {"system_template", "human_template"} or template.input_variables != [
        "payload_json"
    ]:
        raise ValueError(
            f"{path} 模板只允许 system_template / human_template，变量必须为 payload_json"
        )
    if (
        data["human_template"].strip() != "{{ payload_json }}"
        or "{{" in data["system_template"]
        or "{%" in data["system_template"]
    ):
        raise ValueError(f"{path} System 必须固定，Human 必须仅插入 payload_json")
    return template


def render_prompt(template: ChatPromptTemplate, context: dict[str, Any]) -> ChatPromptValue:
    """渲染完整消息列表，数据只被插值一次。"""
    return ChatPromptValue(messages=template.invoke(context).to_messages())
