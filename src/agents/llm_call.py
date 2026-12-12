"""模型调用的共用管道（结构化输出与文本生成）、全局并发闸门，以及单元编号校验。

五个阶段（select/extract/score/adjudicate/feedback）全部经本模块调用模型：
- 统一透传追踪 metadata 与回调；
- 若 `config["configurable"]` 携带 `ExecutionControl`，在入闸门前与真正调用模型前
  检查取消令牌和整体截止时间；
- 若 `config["configurable"]` 携带 `ConcurrencyGate`，在真正发起模型调用前获取槽位，
  保证同一进程级 Engine 上所有请求共享同一个全局并发上限；
- 结构化阶段通过 `with_structured_output(method="function_calling")` 取回 pydantic 对象。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import TypeVar
from weakref import WeakKeyDictionary

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from pydantic import BaseModel, ValidationError

from src.agents.tracing import call_metadata
from src.contracts.errors import (
    DeadlineExceededError,
    EvidenceOutOfBoundsError,
)
from src.contracts.errors import (
    StructuredOutputError as StructuredOutputError,
)
from src.contracts.hooks import ExecutionControl

_Output = TypeVar("_Output", bound=BaseModel)
_T = TypeVar("_T")

CONCURRENCY_GATE_KEY = "mas_concurrency_gate"
EXECUTION_CONTROL_KEY = "mas_execution_control"


class ConcurrencyGate:
    """进程级全局并发闸门：限制同时在飞的 LLM 调用数不超过 `max_concurrency`。

    同步路径用 `threading.BoundedSemaphore`；异步路径按当前事件循环懒建并复用
    `asyncio.Semaphore`，避免跨事件循环复用导致的绑定冲突。
    """

    def __init__(self, max_concurrency: int) -> None:
        if max_concurrency < 1:
            raise ValueError(f"max_concurrency 必须 >= 1，当前是 {max_concurrency}")
        self._max_concurrency = max_concurrency
        self._sync_sem = threading.BoundedSemaphore(max_concurrency)
        self._async_lock = threading.Lock()
        self._async_sems: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )

    @property
    def max_concurrency(self) -> int:
        """全局同时 LLM 调用数上限。"""
        return self._max_concurrency

    @contextmanager
    def sync_slot(self, control: ExecutionControl | None = None) -> Iterator[None]:
        """同步获取一个并发槽位；若配置了截止时间，在超时时直接抛出 `DeadlineExceededError`。"""
        if control is None or control.deadline is None:
            acquired = self._sync_sem.acquire()
        else:
            remaining = control.remaining_seconds()
            if remaining is None or remaining <= 0:
                raise DeadlineExceededError("评价已超过整体截止时间。")
            acquired = self._sync_sem.acquire(timeout=remaining)
            if not acquired:
                raise DeadlineExceededError("等待并发槽位时已超过整体截止时间。")
        try:
            yield
        finally:
            if acquired:
                self._sync_sem.release()

    @asynccontextmanager
    async def async_slot(self, control: ExecutionControl | None = None) -> AsyncIterator[None]:
        """异步获取一个并发槽位；若配置了截止时间，在超时时直接抛出 `DeadlineExceededError`。"""
        loop = asyncio.get_running_loop()
        with self._async_lock:
            sem = self._async_sems.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(self._max_concurrency)
                self._async_sems[loop] = sem

        if control is None or control.deadline is None:
            await sem.acquire()
        else:
            remaining = control.remaining_seconds()
            if remaining is None or remaining <= 0:
                raise DeadlineExceededError("评价已超过整体截止时间。")
            try:
                await asyncio.wait_for(sem.acquire(), timeout=remaining)
            except TimeoutError as exc:
                raise DeadlineExceededError("等待并发槽位时已超过整体截止时间。") from exc
        try:
            yield
        finally:
            sem.release()


@dataclass(frozen=True)
class CallMeta:
    """一次模型调用的身份标签，用于追踪和错误定位。"""

    stage: str
    point_id: str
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
    control = _control_from_config(config)
    _check_control(control)
    runnable = model.with_structured_output(output_type, method="function_calling")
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
    control = _control_from_config(config)
    _check_control(control)
    runnable = model.with_structured_output(output_type, method="function_calling")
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
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    except OutputParserException as exc:
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"无法解析模型返回的 {output_type.__name__}（{exc}）。"
        ) from exc
    return _check_result(result, output_type, meta)


def call_text(
    model: BaseChatModel,
    prompt_text: str,
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> str:
    """同步调用模型生成纯文本（供反馈等自由文本阶段使用）。"""
    control = _control_from_config(config)
    _check_control(control)
    runnable = model | StrOutputParser()
    call_cfg = _call_config(meta, config)
    gate = _gate_from_config(config)
    if gate is not None:
        with gate.sync_slot(control):
            _check_control(control)
            return runnable.invoke(prompt_text, config=call_cfg).strip()
    return runnable.invoke(prompt_text, config=call_cfg).strip()


async def acall_text(
    model: BaseChatModel,
    prompt_text: str,
    *,
    meta: CallMeta,
    config: RunnableConfig | None = None,
) -> str:
    """异步调用模型生成纯文本（供反馈等自由文本阶段使用）。"""
    control = _control_from_config(config)
    _check_control(control)
    runnable = model | StrOutputParser()
    call_cfg = _call_config(meta, config)
    gate = _gate_from_config(config)
    if gate is not None:
        async with gate.async_slot(control):
            _check_control(control)
            text = await _await_with_control(
                runnable.ainvoke(prompt_text, config=call_cfg), control
            )
            return text.strip()
    text = await _await_with_control(runnable.ainvoke(prompt_text, config=call_cfg), control)
    return text.strip()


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
