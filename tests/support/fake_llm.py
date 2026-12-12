"""测试用的脚本化模型：按调用的 stage / rater / 观测点决定返回什么，并记录每次调用。

快照测试和性能基准都只依赖本模块的 `LLMCall`、`Responder`、`CallLog` 和
`scripted_providers()`。阶段 1 把模型接入换成 LangChain 时，只需要改写
`ScriptedProvider` 这层适配，快照和基准本身不动。
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from src.providers.base import (
    BaseProvider,
    LLMRequest,
    LLMResponse,
    ProviderCapability,
    TokenUsage,
)


@dataclass(frozen=True)
class LLMCall:
    """一次模型调用的身份和输入。"""

    stage: str
    rater: str | None
    code: str | None
    prompt: str


# 结构化阶段返回 dict，feedback 返回 str。
Responder = Callable[[LLMCall], "dict[str, Any] | str"]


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

    def prompts(self, *, stage: str, code: str, rater: str | None = None) -> list[str]:
        """按 stage / 观测点 / rater 过滤出已发送的 prompt。"""
        return [
            r.call.prompt
            for r in self.records
            if r.call.stage == stage
            and r.call.code == code
            and (rater is None or r.call.rater == rater)
        ]


class ScriptedProvider(BaseProvider):
    """把 `Responder` 适配成当前的 `BaseProvider` 接口。"""

    def __init__(
        self,
        role: str,
        responder: Responder,
        log: CallLog,
        *,
        tokens: Mapping[str, int],
        delay_seconds: float = 0.0,
    ) -> None:
        self._role = role
        self._responder = responder
        self._log = log
        self._tokens = tokens
        self._delay = delay_seconds

    @property
    def name(self) -> str:
        return f"scripted-{self._role}"

    @property
    def capabilities(self) -> frozenset[ProviderCapability]:
        return frozenset({ProviderCapability.TEXT_COMPLETION, ProviderCapability.STRUCTURED_OUTPUT})

    def complete(self, request: LLMRequest) -> LLMResponse:
        metadata = request.metadata
        call = LLMCall(
            stage=str(metadata.get("stage_name")),
            rater=metadata.get("rater_id"),
            code=metadata.get("code"),
            prompt=request.prompt,
        )
        start = self._log.enter()
        try:
            if self._delay:
                time.sleep(self._delay)
            result = self._responder(call)
        finally:
            self._log.leave(call, self._role, start)
        total = self._tokens.get(call.stage, 0)
        usage = TokenUsage(prompt_tokens=total, completion_tokens=0, total_tokens=total)
        if isinstance(result, str):
            return LLMResponse(
                content=result,
                structured_data=None,
                usage=usage,
                provider_name=self.name,
                model_id="scripted",
            )
        return LLMResponse(
            content=json.dumps(result, ensure_ascii=False),
            structured_data=result,
            usage=usage,
            provider_name=self.name,
            model_id="scripted",
        )


ROLES = ("rater_1", "rater_2", "rater_3", "feedback")


def scripted_providers(
    responder: Responder,
    log: CallLog,
    *,
    tokens: Mapping[str, int] | None = None,
    delay_seconds: float = 0.0,
) -> dict[str, BaseProvider]:
    """为四个角色各建一个共享同一 `responder` 和 `log` 的脚本化模型。"""
    return {
        role: ScriptedProvider(
            role, responder, log, tokens=tokens or {}, delay_seconds=delay_seconds
        )
        for role in ROLES
    }
