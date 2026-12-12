"""结构化模型调用的共用管道，以及模型返回的单元编号的校验。

rater.py（select/extract/score）与 adjudicator.py（Rater3 仲裁）的每次调用形状一致：
带上追踪 metadata 和回调，用 `with_structured_output` 取回一个 pydantic 对象。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

from langchain_core.callbacks import Callbacks
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ValidationError

from src.agents.tracing import call_metadata

_Output = TypeVar("_Output", bound=BaseModel)


class StructuredOutputError(Exception):
    """模型没有按要求返回结构化结果。"""


def call_structured(
    model: BaseChatModel,
    prompt_text: str,
    output_type: type[_Output],
    *,
    stage: str,
    code: str,
    rater_id: str,
    callbacks: Callbacks = None,
) -> _Output:
    """以 function calling 方式调用模型，返回 `output_type` 实例。

    Raises:
        StructuredOutputError: 模型没有调用工具，或返回的字段不合法（如漏了分数）。
    """
    config = RunnableConfig(
        callbacks=callbacks,
        metadata=call_metadata(stage=stage, code=code, rater=rater_id),
    )
    runnable = model.with_structured_output(output_type, method="function_calling")
    try:
        result = runnable.invoke(prompt_text, config=config)
    except ValidationError as exc:
        problems = "；".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        raise StructuredOutputError(
            f"rater '{rater_id}' {stage}: 模型返回的 {output_type.__name__} 不合法（{problems}）。"
        ) from exc
    except OutputParserException as exc:
        raise StructuredOutputError(
            f"rater '{rater_id}' {stage}: 无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    if not isinstance(result, output_type):
        raise StructuredOutputError(
            f"rater '{rater_id}' {stage}: 模型没有返回 {output_type.__name__} 结构化结果。"
        )
    return result


def dedupe_ids(ids: Iterable[int]) -> list[int]:
    """去重并保持首次出现的顺序。"""
    return list(dict.fromkeys(ids))


def reject_out_of_bounds(ids: list[int], valid_ids: set[int], *, rater_id: str, stage: str) -> None:
    """模型引用的 unit_ids 必须都在 valid_ids 内，否则直接拒绝（不静默降级）。"""
    invalid = [uid for uid in ids if uid not in valid_ids]
    if invalid:
        raise ValueError(
            f"rater '{rater_id}' {stage}: unit_ids {invalid} 引用了未展示给模型的单元编号"
            "（越界证据引用被拒绝）。"
        )
