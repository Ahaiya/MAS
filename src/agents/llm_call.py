"""结构化模型调用的共用管道，以及模型返回的单元编号的校验。

rater.py（select/extract/score）与 adjudicator.py（Rater3 仲裁）的每次调用形状一致：
带上追踪 metadata 和回调，用 `with_structured_output` 取回一个 pydantic 对象。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from pydantic import BaseModel, ValidationError

from src.agents.tracing import call_metadata
from src.contracts.errors import (
    EvidenceOutOfBoundsError,
)
from src.contracts.errors import (
    StructuredOutputError as StructuredOutputError,
)

_Output = TypeVar("_Output", bound=BaseModel)


@dataclass(frozen=True)
class CallMeta:
    """一次结构化模型调用的身份标签，用于追踪和错误定位。"""

    stage: str
    point_id: str
    rater_id: str


def _call_config(meta: CallMeta, config: RunnableConfig | None) -> RunnableConfig:
    return merge_configs(
        config,
        RunnableConfig(
            metadata=call_metadata(stage=meta.stage, point_id=meta.point_id, rater=meta.rater_id)
        ),
    )


def _format_validation_error(
    meta: CallMeta, output_type: type[BaseModel], exc: ValidationError
) -> str:
    problems = "；".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
    )
    return (
        f"rater '{meta.rater_id}' {meta.stage}: "
        f"模型返回的 {output_type.__name__} 不合法（{problems}）。"
    )


def _check_result(result: object, output_type: type[_Output], meta: CallMeta) -> _Output:
    if not isinstance(result, output_type):
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"模型没有返回 {output_type.__name__} 结构化结果。"
        )
    return result


def call_structured(
    model: BaseChatModel,
    prompt_text: str,
    output_type: type[_Output],
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> _Output:
    """以 function calling 方式同步调用模型，返回 `output_type` 实例。

    Raises:
        StructuredOutputError: 模型没有调用工具，或返回的字段不合法（如漏了分数）。
    """
    runnable = model.with_structured_output(output_type, method="function_calling")
    try:
        result = runnable.invoke(prompt_text, config=_call_config(meta, config))
    except ValidationError as exc:
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    except OutputParserException as exc:
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    return _check_result(result, output_type, meta)


async def acall_structured(
    model: BaseChatModel,
    prompt_text: str,
    output_type: type[_Output],
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> _Output:
    """以 function calling 方式异步调用模型，返回 `output_type` 实例。

    Raises:
        StructuredOutputError: 模型没有调用工具，或返回的字段不合法（如漏了分数）。
    """
    runnable = model.with_structured_output(output_type, method="function_calling")
    try:
        result = await runnable.ainvoke(prompt_text, config=_call_config(meta, config))
    except ValidationError as exc:
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    except OutputParserException as exc:
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    return _check_result(result, output_type, meta)


def dedupe_ids(ids: Iterable[int]) -> list[int]:
    """去重并保持首次出现的顺序。"""
    return list(dict.fromkeys(ids))


def reject_out_of_bounds(ids: list[int], valid_ids: set[int], *, rater_id: str, stage: str) -> None:
    """模型引用的 unit_ids 必须都在 valid_ids 内，否则直接拒绝（不静默降级）。"""
    invalid = [uid for uid in ids if uid not in valid_ids]
    if invalid:
        raise EvidenceOutOfBoundsError(
            f"rater '{rater_id}' {stage}: unit_ids {invalid} 引用了未展示给模型的单元编号"
            "（越界证据引用被拒绝）。"
        )
