"""模型调用的共用管道（结构化输出、JSON 语法修复与校验纠错重试）、全局并发闸门及编号校验。

六个评价阶段全部经本模块调用模型：
- 统一透传追踪 metadata 与回调；
- 若 `config["configurable"]` 携带 `ExecutionControl`，在入闸门前与真正调用模型前
  检查取消令牌和整体截止时间；
- 若 `config["configurable"]` 携带 `ConcurrencyGate`，在真正发起模型调用前获取槽位，
  保证同一进程级 Engine 上所有请求共享同一个全局并发上限；
- 通过 function calling 取回 Pydantic 对象，验证原始工具调用数量与名称；当模型调用了
  正确工具但参数 JSON 语法残缺时，先做纯语法级修复再跑全部严格校验；校验失败时按配置
  进行有限次带具体错误说明的纠错重试（JSON 语法持续异常时自动切 `json_mode` 兜底）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import json_repair
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.runnables import Runnable, RunnableConfig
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

_LOG = logging.getLogger("src.agents.llm_call")

_Output = TypeVar("_Output", bound=BaseModel)
_Validated = TypeVar("_Validated")
_T = TypeVar("_T")

CONCURRENCY_GATE_KEY = "mas_concurrency_gate"
EXECUTION_CONTROL_KEY = "mas_execution_control"
VALIDATION_RETRIES_KEY = "mas_validation_retries"

_DEFAULT_VALIDATION_RETRIES = 1
_RETRYABLE_VALIDATION_ERRORS = (StructuredOutputError, EvidenceOutOfBoundsError)

# 修复模型在 function_calling 中吞掉整型数组方括号的语法退化（如 "supporting_unit_ids": 1, 2]）
_UNBRACKETED_INT_ARRAY = re.compile(
    r'("[^"]+_unit_ids"\s*:\s*)'
    r"(\d+(?:\s*,\s*\d+)*)"
    r"(\s*\]?)(?=\s*[,}])"
)


class _InvalidToolJsonError(StructuredOutputError):
    """工具调用参数 JSON 语法残缺且无法修复，提示重试切换到严格 JSON 模式。"""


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


@dataclass(frozen=True)
class StructuredCall(Generic[_Output, _Validated]):
    """一次结构化模型调用及其可选领域后置校验。"""

    prompt: str | ChatPromptValue
    output_type: type[_Output]
    meta: CallMeta
    validate: Callable[[_Output], _Validated] | None = None
    validation_retries: int | None = None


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


def _validation_retries(config: RunnableConfig | None, *, override: int | None = None) -> int:
    value = _configurable_value(config, VALIDATION_RETRIES_KEY)
    base = (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else _DEFAULT_VALIDATION_RETRIES
    )
    if base == 0 or override is None:
        return base
    return max(base, override)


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


def _append_system_note(prompt: str | ChatPromptValue, note: str) -> str | ChatPromptValue:
    if isinstance(prompt, ChatPromptValue):
        messages = list(prompt.messages)
        if messages and isinstance(messages[0], SystemMessage):
            messages[0] = SystemMessage(content=f"{messages[0].content}{note}")
            return ChatPromptValue(messages=messages)
        return ChatPromptValue(messages=[SystemMessage(content=note.strip()), *messages])
    return f"{prompt}{note}"


def _with_retry_feedback(
    prompt: str | ChatPromptValue,
    reason: str,
    *,
    output_type: type[BaseModel],
    json_mode: bool = False,
) -> str | ChatPromptValue:
    """将本方领域校验错误追加到系统提示中，保持人类消息 JSON 不变以便重试。"""
    if json_mode:
        schema = json.dumps(output_type.model_json_schema(), ensure_ascii=False)
        note = (
            f"\n\n【上次输出未通过校验，请修正后重新输出】{reason}\n"
            f"请直接输出一个严格合法的 JSON 对象（不要使用 Markdown 代码块），"
            f"字段必须严格符合以下 JSON Schema：\n{schema}"
        )
    else:
        note = f"\n\n【上次输出未通过校验，请修正后重新调用工具】{reason}"
    return _append_system_note(prompt, note)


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


def _repair_json_payload(raw_args: str, output_type: type[_Output], meta: CallMeta) -> _Output:
    """对语法残缺的工具参数 JSON 做纯语法级修复，再执行完整的 Pydantic 严格校验。"""
    pre_fixed = _UNBRACKETED_INT_ARRAY.sub(r"\1[\2]", raw_args)
    try:
        repaired = json_repair.repair_json(pre_fixed, return_objects=True)
    except Exception as exc:
        # 仅在 JSON 语法修复本身异常时转为结构化错误，交由重试逻辑处理。
        raise _InvalidToolJsonError(
            f"{meta.stage}: 工具参数 JSON 语法非法，请确保所有字段与数组均符合严格 JSON 语法"
        ) from exc
    if not isinstance(repaired, dict):
        raise _InvalidToolJsonError(
            f"{meta.stage}: 工具参数 JSON 语法非法，请确保返回合法 JSON 对象且数组使用方括号 []"
        )
    try:
        parsed = output_type.model_validate(repaired)
    except ValidationError as exc:
        raise StructuredOutputError(_format_validation_error(meta, output_type, exc)) from exc
    _LOG.info(
        "json_syntax_repaired stage=%s point_id=%s rater=%s",
        meta.stage,
        meta.point_id,
        meta.rater_id,
    )
    return parsed


def _check_result(
    result: object,
    output_type: type[_Output],
    meta: CallMeta,
    *,
    json_mode: bool = False,
) -> _Output:
    if isinstance(result, dict):
        raw = result.get("raw")
        if not json_mode:
            calls = getattr(raw, "tool_calls", [])
            invalid = getattr(raw, "invalid_tool_calls", [])
            if invalid:
                if (
                    len(calls) == 0
                    and len(invalid) == 1
                    and invalid[0].get("name") == output_type.__name__
                    and isinstance(invalid[0].get("args"), str)
                ):
                    return _repair_json_payload(invalid[0]["args"], output_type, meta)
                raise _InvalidToolJsonError(
                    f"{meta.stage}: 工具参数 JSON 语法非法，"
                    "请确保所有数组使用方括号 [] 且符合严格 JSON 语法"
                )
            if len(calls) != 1 or calls[0]["name"] != output_type.__name__:
                raise StructuredOutputError(
                    f"{meta.stage}: 必须且只能调用一次 {output_type.__name__} 工具"
                )
        error = result.get("parsing_error")
        if isinstance(error, ValidationError):
            raise StructuredOutputError(
                _format_validation_error(meta, output_type, error)
            ) from error
        if error is not None:
            raw_content = getattr(raw, "content", None)
            if json_mode and isinstance(raw_content, str) and raw_content.strip():
                return _repair_json_payload(raw_content, output_type, meta)
            raise StructuredOutputError(f"{meta.stage}: 工具输出无法解析（{error}）") from error
        result = result.get("parsed")
    if not isinstance(result, output_type):
        raise StructuredOutputError(
            f"rater '{meta.rater_id}' {meta.stage}: "
            f"模型没有返回 {output_type.__name__} 结构化结果。"
        )
    return result


def _build_runnable(
    model: BaseChatModel,
    output_type: type[_Output],
    *,
    json_mode: bool,
) -> tuple[Runnable[Any, Any], bool]:
    if json_mode:
        try:
            return (
                model.with_structured_output(output_type, method="json_mode", include_raw=True),
                True,
            )
        except NotImplementedError:
            pass
    return (
        model.with_structured_output(output_type, method="function_calling", include_raw=True),
        False,
    )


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


def _check_budget_if_configured(
    prompt: str | ChatPromptValue, output_type: type[BaseModel], config: RunnableConfig | None
) -> None:
    budget = _configurable_value(config, "mas_context_budget")
    if isinstance(budget, int):
        reserve = _configurable_value(config, "mas_output_reserve")
        validate_call_budget(
            prompt,
            output_type,
            budget,
            output_reserve=reserve if isinstance(reserve, int) else 4096,
        )


def _log_validation_retry(
    meta: CallMeta,
    exc: EvaluationError,
    *,
    attempt: int,
    max_attempts: int,
) -> None:
    _LOG.warning(
        "validation_failure stage=%s point_id=%s rater=%s code=%s attempt=%d/%d reason=%s",
        meta.stage,
        meta.point_id,
        meta.rater_id,
        exc.code,
        attempt,
        max_attempts,
        str(exc),
        extra={"code": str(exc.code)},
    )


def _apply_validate(
    parsed: _Output, validate: Callable[[_Output], _Validated] | None
) -> _Validated:
    if validate is not None:
        return validate(parsed)
    return parsed  # type: ignore[return-value]


def call_structured(
    model: BaseChatModel,
    request: StructuredCall[_Output, _Validated],
    *,
    config: RunnableConfig | None = None,
) -> _Validated:
    """以 function calling 方式同步调用模型并执行领域校验，支持语法修复与纠错重试。

    Raises:
        StructuredOutputError: 模型未按契约调用工具，或返回字段/规则不合法。
        EvidenceOutOfBoundsError: 模型引用了未展示给它的编号或无效观测点。
    """
    control = _control_from_config(config)
    call_cfg = _call_config(request.meta, config)
    gate = _gate_from_config(config)
    retries = _validation_retries(config, override=request.validation_retries)
    max_attempts = retries + 1
    current_prompt = request.prompt
    use_json_mode = False

    for attempt in range(1, max_attempts + 1):
        _check_control(control)
        runnable, active_json_mode = _build_runnable(
            model, request.output_type, json_mode=use_json_mode
        )
        _check_budget_if_configured(current_prompt, request.output_type, config)
        try:
            try:
                if gate is not None:
                    with gate.sync_slot(control):
                        _check_control(control)
                        result = runnable.invoke(current_prompt, config=call_cfg)
                else:
                    result = runnable.invoke(current_prompt, config=call_cfg)
            except ValidationError as exc:
                mark_validation_failed(config, request.meta)
                raise StructuredOutputError(
                    _format_validation_error(request.meta, request.output_type, exc)
                ) from exc
            except OutputParserException as exc:
                mark_validation_failed(config, request.meta)
                raise StructuredOutputError(
                    f"rater '{request.meta.rater_id}' {request.meta.stage}: "
                    f"无法解析模型返回的 {request.output_type.__name__}（{exc}）。"
                ) from exc
            with validation_trace(config, request.meta):
                parsed = _check_result(
                    result, request.output_type, request.meta, json_mode=active_json_mode
                )
                return _apply_validate(parsed, request.validate)
        except _RETRYABLE_VALIDATION_ERRORS as exc:
            _log_validation_retry(request.meta, exc, attempt=attempt, max_attempts=max_attempts)
            if attempt >= max_attempts:
                raise
            next_json_mode = use_json_mode or isinstance(exc, _InvalidToolJsonError)
            _, will_use_json_mode = _build_runnable(
                model, request.output_type, json_mode=next_json_mode
            )
            use_json_mode = will_use_json_mode
            current_prompt = _with_retry_feedback(
                request.prompt,
                str(exc),
                output_type=request.output_type,
                json_mode=use_json_mode,
            )

    raise AssertionError("unreachable")


async def acall_structured(
    model: BaseChatModel,
    request: StructuredCall[_Output, _Validated],
    *,
    config: RunnableConfig | None = None,
) -> _Validated:
    """以 function calling 方式异步调用模型并执行领域校验，支持语法修复与纠错重试。

    Raises:
        StructuredOutputError: 模型未按契约调用工具，或返回字段/规则不合法。
        EvidenceOutOfBoundsError: 模型引用了未展示给它的编号或无效观测点。
    """
    control = _control_from_config(config)
    call_cfg = _call_config(request.meta, config)
    gate = _gate_from_config(config)
    retries = _validation_retries(config, override=request.validation_retries)
    max_attempts = retries + 1
    current_prompt = request.prompt
    use_json_mode = False

    for attempt in range(1, max_attempts + 1):
        _check_control(control)
        runnable, active_json_mode = _build_runnable(
            model, request.output_type, json_mode=use_json_mode
        )
        _check_budget_if_configured(current_prompt, request.output_type, config)
        try:
            try:
                if gate is not None:
                    async with gate.async_slot(control):
                        _check_control(control)
                        result = await _await_with_control(
                            runnable.ainvoke(current_prompt, config=call_cfg), control
                        )
                else:
                    result = await _await_with_control(
                        runnable.ainvoke(current_prompt, config=call_cfg), control
                    )
            except ValidationError as exc:
                mark_validation_failed(config, request.meta)
                raise StructuredOutputError(
                    _format_validation_error(request.meta, request.output_type, exc)
                ) from exc
            except OutputParserException as exc:
                mark_validation_failed(config, request.meta)
                raise StructuredOutputError(
                    f"rater '{request.meta.rater_id}' {request.meta.stage}: "
                    f"无法解析模型返回的 {request.output_type.__name__}（{exc}）。"
                ) from exc
            with validation_trace(config, request.meta):
                parsed = _check_result(
                    result, request.output_type, request.meta, json_mode=active_json_mode
                )
                return _apply_validate(parsed, request.validate)
        except _RETRYABLE_VALIDATION_ERRORS as exc:
            _log_validation_retry(request.meta, exc, attempt=attempt, max_attempts=max_attempts)
            if attempt >= max_attempts:
                raise
            next_json_mode = use_json_mode or isinstance(exc, _InvalidToolJsonError)
            _, will_use_json_mode = _build_runnable(
                model, request.output_type, json_mode=next_json_mode
            )
            use_json_mode = will_use_json_mode
            current_prompt = _with_retry_feedback(
                request.prompt,
                str(exc),
                output_type=request.output_type,
                json_mode=use_json_mode,
            )

    raise AssertionError("unreachable")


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
