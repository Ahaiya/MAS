"""输入准入策略测试：空包、单元数上限、估算 token 预算。"""

from __future__ import annotations

import pytest

from src.contracts.errors import ErrorCode, InputRejectedError
from src.contracts.package import DataPackage, Unit
from src.policies.admission import (
    estimate_package_tokens,
    estimate_text_tokens,
    validate_package_admission,
)


def _pkg(texts: list[str]) -> DataPackage:
    return DataPackage(
        package_id="test/s1",
        units=[Unit(id=i, type="text", markdown=t) for i, t in enumerate(texts)],
    )


def test_estimate_text_tokens_counts_cjk_and_ascii() -> None:
    assert estimate_text_tokens("") == 0
    assert estimate_text_tokens("abcd") == 1
    assert estimate_text_tokens("abcde") == 2
    assert estimate_text_tokens("中文测试") == 4
    assert estimate_text_tokens("中文abcd") == 3


def test_validate_package_admission_accepts_within_limits() -> None:
    pkg = _pkg(["单摆实验数据记录", "hello world"])
    assert estimate_package_tokens(pkg) > 0
    validate_package_admission(pkg, max_units=10, context_budget_tokens=1000)


def test_validate_package_admission_rejects_empty_units() -> None:
    with pytest.raises(InputRejectedError, match="units 为空") as exc_info:
        validate_package_admission(_pkg([]), max_units=10, context_budget_tokens=1000)
    assert exc_info.value.code == ErrorCode.INPUT_REJECTED


def test_validate_package_admission_rejects_too_many_units() -> None:
    with pytest.raises(InputRejectedError, match="超过上限 2") as exc_info:
        validate_package_admission(_pkg(["a", "b", "c"]), max_units=2, context_budget_tokens=1000)
    assert exc_info.value.code == ErrorCode.INPUT_REJECTED


def test_validate_package_admission_rejects_token_budget_exceeded() -> None:
    with pytest.raises(InputRejectedError, match="超过上下文预算上限 50") as exc_info:
        validate_package_admission(_pkg(["字" * 60]), max_units=10, context_budget_tokens=50)
    assert exc_info.value.code == ErrorCode.INPUT_REJECTED


def test_budget_includes_model_visible_context_but_excludes_private_metadata() -> None:
    plain = _pkg(["正文"])
    contextual = DataPackage.model_validate(
        {**plain.model_dump(), "context": {"stage": "分析" * 100}}
    )
    private = DataPackage.model_validate(
        {**plain.model_dump(), "provenance": {"note": "定位" * 100}}
    )
    assert estimate_package_tokens(contextual) > estimate_package_tokens(plain)
    assert estimate_package_tokens(private) == estimate_package_tokens(plain)
