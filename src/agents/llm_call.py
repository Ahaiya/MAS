"""模型调用的共用管道（结构化输出与文本生成）、全局并发闸门，以及单元编号校验。

六个评价阶段全部经本模块调用模型：
- 统一透传追踪 metadata 与回调；
- 若 `config["configurable"]` 携带 `ExecutionControl`，在入闸门前与真正调用模型前
  检查取消令牌和整体截止时间；
- 若 `config["configurable"]` 携带 `ConcurrencyGate`，在真正发起模型调用前获取槽位，
  保证同一进程级 Engine 上所有请求共享同一个全局并发上限；
- 通过 function calling 取回 Pydantic 对象，并验证原始工具调用数量与名称。
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ValidationError

from src.agents.tracing import CallTraceCollector, call_metadata
from src.contracts.errors import (
    DeadlineExceededError,
    EvaluationError,
    EvidenceOutOfBoundsError,
    InputRejectedError,
)
from src.contracts.errors import (
    StructuredOutputError as StructuredOutputError,
)
from src.contracts.hooks import ExecutionControl
from src.policies.admission import estimate_text_tokens

_Output = TypeVar("_Output", bound=BaseModel)
_T = TypeVar("_T")

CONCURRENCY_GATE_KEY = "mas_concurrency_gate"
EXECUTION_CONTROL_KEY = "mas_execution_control"


class ConcurrencyGate:
    """进程级全局并发闸门：限制同时在飞的 LLM 调用数不超过 `max_concurrency`。

    同步和异步共享同一个线程安全信号量，避免两种入口同时运行时突破总上限。
    """

    def __init__(self, max_concurrency: int) -> None:
        if max_concurrency < 1:
            raise ValueError(f"max_concurrency 必须 >= 1，当前是 {max_concurrency}")
        self._max_concurrency = max_concurrency
        self._slots = threading.BoundedSemaphore(max_concurrency)

    @property
    def max_concurrency(self) -> int:
        """全局同时 LLM 调用数上限。"""
        return self._max_concurrency

    @contextmanager
    def sync_slot(self, control: ExecutionControl | None = None) -> Iterator[None]:
        """等待共享槽位，期间持续检查取消与截止时间。"""
        _check_control(control)
        while not self._slots.acquire(timeout=0.02):
            _check_control(control)
        try:
            _check_control(control)
            yield
        finally:
            self._slots.release()

    @asynccontextmanager
    async def async_slot(self, control: ExecutionControl | None = None) -> AsyncIterator[None]:
        """非阻塞地等待共享槽位，取消时不会留下后台获取槽位的任务。"""
        _check_control(control)
        while not self._slots.acquire(blocking=False):
            _check_control(control)
            await asyncio.sleep(0.01)
        try:
            _check_control(control)
            yield
        finally:
            self._slots.release()


@dataclass(frozen=True)
class CallMeta:
    """一次模型调用的身份标签，用于追踪和错误定位。"""

    stage: str
    point_id: str | None
    rater_id: str | None = None


def _configurable_value(config: RunnableConfig | None, key: str) -> object:
    if not config:
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    return configurable.get(key)


def _gate_from_config(config: RunnableConfig | None) -> ConcurrencyGate | None:
    gate = _configurable_value(config, CONCURRENCY_GATE_KEY)
    return gate if isinstance(gate, ConcurrencyGate) else None


def _control_from_config(config: RunnableConfig | None) -> ExecutionControl | None:
    control = _configurable_value(config, EXECUTION_CONTROL_KEY)
    return control if isinstance(control, ExecutionControl) else None


def _check_control(control: ExecutionControl | None) -> None:
    if control is not None:
        control.check()


async def _await_with_control(coro: Awaitable[_T], control: ExecutionControl | None) -> _T:
    if control is None or control.deadline is None:
        return await coro
    remaining = control.remaining_seconds()
    if remaining is None or remaining <= 0:
        raise DeadlineExceededError("评价已超过整体截止时间。")
    try:
        return await asyncio.wait_for(coro, timeout=remaining)
    except TimeoutError as exc:
        raise DeadlineExceededError("模型调用时已超过整体截止时间。") from exc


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
    if isinstance(result, dict):
        raw = result.get("raw")
        calls = getattr(raw, "tool_calls", [])
        invalid = getattr(raw, "invalid_tool_calls", [])
        if invalid or len(calls) != 1 or calls[0]["name"] != output_type.__name__:
            raise StructuredOutputError(
                f"{meta.stage}: 必须且只能调用一次 {output_type.__name__} 工具"
            )
        error = result.get("parsing_error")
        if isinstance(error, ValidationError):
            raise StructuredOutputError(
                _format_validation_error(meta, output_type, error)
            ) from error
        if error is not None:
            raise StructuredOutputError(f"{meta.stage}: 工具输出无法解析（{error}）") from error
        result = result.get("parsed")
    if not isinstance(result, output_type):
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"模型没有返回 {output_type.__name__} 结构化结果。"
        )
    return result


def validate_call_budget(
    prompt: str | ChatPromptValue,
    output_type: type[BaseModel],
    budget: int,
    *,
    output_reserve: int = 4096,
) -> None:
    """按实际消息、工具定义和输出预留检查上下文预算。"""
    body = prompt if isinstance(prompt, str) else prompt.to_string()
    tool = json.dumps(convert_to_openai_tool(output_type), ensure_ascii=False)
    if estimate_text_tokens(body + tool) + output_reserve > budget:
        raise InputRejectedError("消息与工具定义加输出预留超过上下文预算")


def call_structured(
    model: BaseChatModel,
    prompt_text: str | ChatPromptValue,
    output_type: type[_Output],
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> _Output:
    """以 function calling 方式同步调用模型，返回 `output_type` 实例。

    Raises:
        StructuredOutputError: 模型没有调用工具，或返回的字段不合法（如漏了分数）。
    """
    control = _control_from_config(config)
    _check_control(control)
    budget = _configurable_value(config, "mas_context_budget")
    if isinstance(budget, int):
        reserve = _configurable_value(config, "mas_output_reserve")
        validate_call_budget(
            prompt_text,
            output_type,
            budget,
            output_reserve=reserve if isinstance(reserve, int) else 4096,
        )
    runnable = model.with_structured_output(
        output_type, method="function_calling", include_raw=True
    )
    call_cfg = _call_config(meta, config)
    gate = _gate_from_config(config)
    try:
        if gate is not None:
            with gate.sync_slot(control):
                _check_control(control)
                result = runnable.invoke(prompt_text, config=call_cfg)
        else:
            result = runnable.invoke(prompt_text, config=call_cfg)
    except ValidationError as exc:
        mark_validation_failed(config, meta)
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    except OutputParserException as exc:
        mark_validation_failed(config, meta)
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    with validation_trace(config, meta):
        return _check_result(result, output_type, meta)


async def acall_structured(
    model: BaseChatModel,
    prompt_text: str | ChatPromptValue,
    output_type: type[_Output],
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> _Output:
    """以 function calling 方式异步调用模型，返回 `output_type` 实例。

    Raises:
        StructuredOutputError: 模型没有调用工具，或返回的字段不合法（如漏了分数）。
    """
    control = _control_from_config(config)
    _check_control(control)
    budget = _configurable_value(config, "mas_context_budget")
    if isinstance(budget, int):
        reserve = _configurable_value(config, "mas_output_reserve")
        validate_call_budget(
            prompt_text,
            output_type,
            budget,
            output_reserve=reserve if isinstance(reserve, int) else 4096,
        )
    runnable = model.with_structured_output(
        output_type, method="function_calling", include_raw=True
    )
    call_cfg = _call_config(meta, config)
    gate = _gate_from_config(config)
    try:
        if gate is not None:
            async with gate.async_slot(control):
                _check_control(control)
                result = await _await_with_control(
                    runnable.ainvoke(prompt_text, config=call_cfg), control
                )
        else:
            result = await _await_with_control(
                runnable.ainvoke(prompt_text, config=call_cfg), control
            )
    except ValidationError as exc:
        mark_validation_failed(config, meta)
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    except OutputParserException as exc:
        mark_validation_failed(config, meta)
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    with validation_trace(config, meta):
        return _check_result(result, output_type, meta)


def reject_out_of_bounds(ids: list[int], valid_ids: set[int], *, rater_id: str, stage: str) -> None:
    """模型引用的 unit_ids 必须都在 valid_ids 内，否则直接拒绝（不静默降级）。"""
    invalid = [uid for uid in ids if uid not in valid_ids]
    if invalid:
        raise EvidenceOutOfBoundsError(
            f"rater '{rater_id}' {stage}: unit_ids {invalid} 引用了未展示给模型的单元编号"
            "（越界证据引用被拒绝）。"
        )


def mark_skipped(config: RunnableConfig, *, stage: str, point_id: str, rater_id: str) -> None:
    """在执行控制检查后记录未发起调用的阶段。"""
    _check_control(_control_from_config(config))
    collector = _configurable_value(config, "mas_trace_collector")
    if isinstance(collector, CallTraceCollector):
        collector.record_skip(stage=stage, point_id=point_id, rater=rater_id)


def mark_validation_failed(config: RunnableConfig | None, meta: CallMeta) -> None:
    """将完成调用之后的无效输出反映到阶段追踪。"""
    collector = _configurable_value(config, "mas_trace_collector")
    if isinstance(collector, CallTraceCollector):
        collector.record_validation_failure(
            stage=meta.stage, point_id=meta.point_id, rater=meta.rater_id
        )


@contextmanager
def validation_trace(config: RunnableConfig | None, meta: CallMeta) -> Iterator[None]:
    """校验失败保留原异常，并更新调用记录。"""
    try:
        yield
    except (ValueError, EvaluationError):
        mark_validation_failed(config, meta)
        raise
