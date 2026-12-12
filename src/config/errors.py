"""配置层异常，以及把 pydantic 校验错误翻成中文的工具。

单独成模块是为了打断 compiler ↔ rubric_validation 的循环导入：compiler 要调校验，
校验要抛这个异常。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from src.contracts.errors import ConfigCompileError

__all__ = ["ConfigCompileError", "format_validation_error"]


def _reason(error: Any) -> str:
    kind = error["type"]
    ctx = error.get("ctx") or {}
    reasons = {
        "missing": "缺少必填字段",
        "extra_forbidden": "无法识别的字段",
        "string_too_short": "不能为空",
        "int_parsing": "必须是整数",
        "int_type": "必须是整数",
        "int_from_float": "必须是整数",
        "float_parsing": "必须是数字",
        "float_type": "必须是数字",
        "dict_type": "应是一组键值对",
        "model_type": "应是一组键值对",
        "model_attributes_type": "应是一组键值对",
        "list_type": "必须是列表",
        "too_short": "不能为空",
        "string_type": "必须是字符串",
    }
    if kind in reasons:
        return reasons[kind]
    if kind == "value_error" and "error" in ctx:
        return str(ctx["error"])
    if kind == "greater_than_equal":
        return f"必须 >= {ctx.get('ge')}"
    if kind == "greater_than":
        return f"必须 > {ctx.get('gt')}"
    if kind == "literal_error":
        return f"取值必须是 {ctx.get('expected')}"
    return str(error["msg"])


def format_validation_error(source: str, exc: ValidationError, *, prefix: str = "") -> str:
    """把 pydantic 校验错误写成「文件 + 字段 + 原因」的中文说明，每个错误一行。

    Args:
        source: 出错的配置文件。
        exc: pydantic 抛出的校验错误。
        prefix: 字段路径的前缀，校验的只是文件中的一段时使用（如 `runtime`）。
    """
    lines = [f"{source} 校验失败："]
    for error in exc.errors():
        parts = [prefix] if prefix else []
        parts += [str(p) for p in error["loc"]]
        field = ".".join(parts) or "（顶层）"
        value = error.get("input")
        shown = "" if error["type"] == "missing" else f"（当前值：{value!r}）"
        lines.append(f"  {field}：{_reason(error)}{shown}")
    return "\n".join(lines)
