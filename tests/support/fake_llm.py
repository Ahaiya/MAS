"""测试用的脚本化模型：按调用的 stage / rater / 观测点决定返回什么，并记录每次调用。

`ScriptedChatModel` 是 LangChain 的 `BaseChatModel`，可以直接交给 Engine 和各 agent。
langchain_core 自带的 fake chat model 不支持 `bind_tools`，也拿不到调用的 metadata，
所以这里补一层很薄的实现：

- 结构化阶段（`with_structured_output(method="function_calling")`）：应答返回 dict，
  包装成对绑定工具的一次 tool call；
- 文本阶段（feedback）：应答返回 str；
- 应答返回异常实例时直接抛出，用来模拟调用失败。

快照测试和性能基准只依赖 `LLMCall`、`Responder`、`CallLog` 和 `scripted_models()`。
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict, Field


@dataclass(frozen=True)
class LLMCall:
    """一次模型调用的身份和输入。"""

    stage: str
    rater: str | None
    point_id: str | None
    prompt: str
    messages: tuple[tuple[str, str], ...] = ()


# 结构化阶段返回 dict，feedback 返回 str，返回异常实例表示这次调用失败。
Responder = Callable[[LLMCall], "dict[str, Any] | str | Exception"]


@dataclass(frozen=True)
class CallRecord:
    """一次调用的时间线记录，时间相对于 `CallLog` 创建时刻，单位秒。"""

    call: LLMCall
    role: str
    start: float
    end: float


@dataclass
class CallLog:
    """线程安全地记录所有调用，并统计最大同时调用数。"""

    origin: float = field(default_factory=time.perf_counter)
    records: list[CallRecord] = field(default_factory=list)
    tool_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)
    max_in_flight: int = 0
    _in_flight: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def enter(self) -> float:
        with self._lock:
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        return time.perf_counter() - self.origin

    def leave(self, call: LLMCall, role: str, start: float) -> None:
        end = time.perf_counter() - self.origin
        with self._lock:
            self._in_flight -= 1
            self.records.append(CallRecord(call=call, role=role, start=start, end=end))

    def prompts(self, *, stage: str, point_id: str, rater: str | None = None) -> list[str]:
        """按 stage / 观测点 / rater 过滤出已发送的 prompt。"""
        return [
            r.call.prompt
            for r in self.records
            if r.call.stage == stage
            and r.call.point_id == point_id
            and (rater is None or r.call.rater == rater)
        ]


class ScriptedChatModel(BaseChatModel):
    """按 `Responder` 应答的 chat model。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    responder: Responder
    role: str = "fake"
    log: CallLog = Field(default_factory=CallLog)
    tokens: Mapping[str, int] = Field(default_factory=dict)
    delay_seconds: float = 0.0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    @property
    def calls(self) -> list[LLMCall]:
        """本模型收到的调用，按完成顺序。"""
        return [r.call for r in self.log.records if r.role == self.role]

    def bind_tools(
        self,
        tools: Sequence[Any],
        *,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        schema = convert_to_openai_tool(tools[0])
        name = schema["function"]["name"]
        with self.log._lock:
            self.log.tool_schemas[name] = schema
        return self.bind(tool_name=name)

    def _build_call(
        self,
        messages: list[BaseMessage],
        run_manager: CallbackManagerForLLMRun | AsyncCallbackManagerForLLMRun | None,
    ) -> LLMCall:
        metadata = run_manager.metadata if run_manager else {}
        prompt = messages[-1].content
        return LLMCall(
            stage=str(metadata.get("stage")),
            rater=metadata.get("rater"),
            point_id=metadata.get("point_id"),
            prompt=prompt if isinstance(prompt, str) else str(prompt),
            messages=tuple((m.type, str(m.content)) for m in messages),
        )

    def _build_result(self, call: LLMCall, result: Any, **kwargs: Any) -> ChatResult:
        if isinstance(result, Exception):
            raise result

        total = self.tokens.get(call.stage, 0)
        usage = UsageMetadata(input_tokens=total, output_tokens=0, total_tokens=total)
        tool_name = kwargs.get("tool_name")
        if tool_name is not None:
            if not isinstance(result, dict):
                raise TypeError(f"结构化阶段 {call.stage} 的应答应为 dict，实际是 {result!r}")
            message = AIMessage(
                content="",
                tool_calls=[{"name": tool_name, "args": result, "id": "call_0"}],
                usage_metadata=usage,
            )
        else:
            if not isinstance(result, str):
                raise TypeError(f"文本阶段 {call.stage} 的应答应为 str，实际是 {result!r}")
            message = AIMessage(content=result, usage_metadata=usage)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        call = self._build_call(messages, run_manager)
        start = self.log.enter()
        try:
            if self.delay_seconds:
                time.sleep(self.delay_seconds)
            result = self.responder(call)
        finally:
            self.log.leave(call, self.role, start)
        return self._build_result(call, result, **kwargs)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        call = self._build_call(messages, run_manager)
        start = self.log.enter()
        try:
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            result = self.responder(call)
        finally:
            self.log.leave(call, self.role, start)
        return self._build_result(call, result, **kwargs)


def fake_model(
    responses: Sequence[dict[str, Any] | str | Exception], *, role: str = "fake"
) -> ScriptedChatModel:
    """按调用顺序依次返回 `responses` 的模型；脚本用完后再调用会报错。"""
    script = list(responses)
    lock = threading.Lock()

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        with lock:
            if not script:
                return RuntimeError(f"fake_model 的脚本已用完（stage={call.stage}）")
            return script.pop(0)

    return ScriptedChatModel(responder=respond, role=role)


ROLES = ("rater_1", "rater_2", "rater_3", "feedback", "overall_feedback")


def scripted_models(
    responder: Responder,
    log: CallLog,
    *,
    tokens: Mapping[str, int] | None = None,
    delay_seconds: float = 0.0,
) -> dict[str, BaseChatModel]:
    """为四个角色各建一个共享同一 `responder` 和 `log` 的脚本化模型。"""
    return {
        role: ScriptedChatModel(
            responder=responder,
            role=role,
            log=log,
            tokens=dict(tokens or {}),
            delay_seconds=delay_seconds,
        )
        for role in ROLES
    }
