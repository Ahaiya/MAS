"""输入准入规则：在发起任何 LLM 调用前检查数据包的单元数与估算 token 数。

不截断输入、不改写模型看到的内容：超限直接拒绝并抛出 `InputRejectedError`（ADR-0001）。
"""

from __future__ import annotations

from src.contracts.errors import InputRejectedError
from src.contracts.package import DataPackage

# 每个单元渲染为 `[id](type) ...` 时的固定包装开销（保守估算 token 数）。
_UNIT_WRAPPER_OVERHEAD_TOKENS = 6


def estimate_text_tokens(text: str) -> int:
    """保守估算文本的 token 数：非 ASCII 字符按 1 token，ASCII 字符按每 4 字符 1 token。"""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_chars = len(text) - ascii_chars
    return non_ascii_chars + (ascii_chars + 3) // 4


def estimate_package_tokens(package: DataPackage) -> int:
    """估算整份数据包（全部单元正文与编号封装）的 token 总数。"""
    return estimate_text_tokens(package.context.model_dump_json()) + sum(
        estimate_text_tokens(
            unit.model_dump_json(
                include={"id", "type", "markdown", "actor", "event_id", "occurred_at"}
            )
        )
        + _UNIT_WRAPPER_OVERHEAD_TOKENS
        for unit in package.units
    )


def validate_package_admission(
    package: DataPackage,
    *,
    max_units: int,
    context_budget_tokens: int,
) -> None:
    """校验数据包是否满足单元数和上下文预算准入条件；超限直接拒绝。

    Raises:
        InputRejectedError: 单元为空、单元数超过 `max_units` 或估算 token 数超过预算。
    """
    unit_count = len(package.units)
    if unit_count == 0:
        raise InputRejectedError(f"数据包 '{package.package_id}' 没有任何证据单元（units 为空）。")
    if unit_count > max_units:
        raise InputRejectedError(
            f"数据包 '{package.package_id}' 包含 {unit_count} 个单元，超过上限 {max_units}。"
        )
    estimated = estimate_package_tokens(package)
    if estimated > context_budget_tokens:
        raise InputRejectedError(
            f"数据包 '{package.package_id}' 估算 token 数为 {estimated}，"
            f"超过上下文预算上限 {context_budget_tokens}。"
        )
