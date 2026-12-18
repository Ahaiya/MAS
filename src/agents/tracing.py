"""调用追踪：用 LangChain 回调为每次模型调用记一条 `StageTrace`。

每次评价新建一个 `CallTraceCollector`，通过调用的 `config["callbacks"]` 传进去；
stage / rater / 观测点 code 取自调用的 `metadata`，token 取自 `usage_metadata`。
收集器只属于一次评价，所以同一个 Engine 可以被多个线程同时使用。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Literal
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from src.contracts.hooks import EvaluationHooks, StageEvent
from src.contracts.trace import StageTrace

# run_trace.json 里 stage_traces 的排序权重，按流水线先后而非字母序。
_STAGE_ORDER = {"select": 0, "extract": 1, "score": 2, "adjudicate": 3, "feedback": 4}


def call_metadata(
    *, stage: str, point_id: str | None, rater: str | None = None
) -> dict[str, str | None]:
    """组装一次调用的追踪 metadata。"""
    metadata = {"stage": stage, "point_id": point_id}
    if rater is not None:
        metadata["rater"] = rater
    return metadata


def _total_tokens(response: LLMResult) -> int:
    total = 0
    for generations in response.generations:
        for generation in generations:
            if isinstance(generation, ChatGeneration):
                usage = getattr(generation.message, "usage_metadata", None)
                if usage:
                    total += int(usage.get("total_tokens", 0))
    return total


def _optional_str(value: object) -> str | None:
    return str(value) if value else None


class CallTraceCollector(BaseCallbackHandler):
    """收集一次评价里所有模型调用的 `StageTrace`，线程安全。"""

    raise_error = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started: dict[UUID, tuple[dict[str, Any], float]] = {}
        self._traces: list[StageTrace] = []

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        with self._lock:
            self._started[run_id] = (dict(metadata or {}), time.perf_counter())

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        self._record(run_id, tokens=_total_tokens(response))

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        # 失败的调用同样占用了时间和配额，照记一条（token 记 0）；失败原因在 failed_codes 里。
        self._record(run_id, tokens=0, failed=True)

    def _record(self, run_id: UUID, *, tokens: int, failed: bool = False) -> None:
        with self._lock:
            metadata, started = self._started.pop(run_id)
        stage = str(metadata.get("stage") or "unknown")
        rater = _optional_str(metadata.get("rater"))
        point_id = _optional_str(metadata.get("point_id"))
        elapsed_ms = (time.perf_counter() - started) * 1000
        status: Literal["completed", "failed"] = "failed" if failed else "completed"
        with self._lock:
            for index in range(len(self._traces) - 1, -1, -1):
                prev = self._traces[index]
                if (prev.stage, prev.point_id, prev.rater) == (stage, point_id, rater):
                    self._traces[index] = prev.model_copy(
                        update={
                            "status": status,
                            "llm_calls": prev.llm_calls + 1,
                            "tokens": prev.tokens + tokens,
                            "ms": prev.ms + elapsed_ms,
                        }
                    )
                    return
            self._traces.append(
                StageTrace(
                    status=status,
                    stage=stage,
                    rater=rater,
                    point_id=point_id,
                    llm_calls=1,
                    tokens=tokens,
                    ms=elapsed_ms,
                )
            )

    def record_skip(self, *, stage: str, point_id: str, rater: str) -> None:
        """记录确定性的阶段短路，无模型调用。"""
        with self._lock:
            self._traces.append(
                StageTrace(
                    stage=stage,
                    point_id=point_id,
                    rater=rater,
                    status="skipped",
                    llm_calls=0,
                    tokens=0,
                    ms=0,
                )
            )

    def record_validation_failure(
        self, *, stage: str, point_id: str | None, rater: str | None
    ) -> None:
        """保留已计费调用的统计，将结构和领域校验失败记为阶段失败。"""
        with self._lock:
            for index in range(len(self._traces) - 1, -1, -1):
                trace = self._traces[index]
                if (trace.stage, trace.point_id, trace.rater) == (stage, point_id, rater):
                    self._traces[index] = trace.model_copy(update={"status": "failed"})
                    return

    def stage_traces(self) -> list[StageTrace]:
        """按 观测点 → 阶段 → rater 排序的记录，让 run_trace.json 在同样的输入下逐行可比。"""
        with self._lock:
            traces = list(self._traces)
        return sorted(
            traces,
            key=lambda t: (t.point_id or "", _STAGE_ORDER.get(t.stage, 99), t.rater or ""),
        )


class HooksCallbackHandler(BaseCallbackHandler):
    """把 LangChain 模型回调翻译为领域化的 `EvaluationHooks` 进度事件，线程安全。"""

    raise_error = True

    def __init__(self, *, dim_id: str | None, hooks: EvaluationHooks) -> None:
        self._dim_id = dim_id
        self._hooks = hooks
        self._lock = threading.Lock()
        self._started: dict[UUID, tuple[dict[str, Any], float]] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        meta = dict(metadata or {})
        with self._lock:
            self._started[run_id] = (meta, time.perf_counter())
        if self._hooks.on_stage_start is not None:
            self._hooks.on_stage_start(
                StageEvent(
                    dim_id=self._dim_id,
                    stage=str(meta.get("stage") or "unknown"),
                    point_id=_optional_str(meta.get("point_id")),
                    rater=_optional_str(meta.get("rater")),
                )
            )

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            meta, started = self._started.pop(run_id)
        if self._hooks.on_stage_end is not None:
            self._hooks.on_stage_end(
                StageEvent(
                    dim_id=self._dim_id,
                    stage=str(meta.get("stage") or "unknown"),
                    point_id=_optional_str(meta.get("point_id")),
                    rater=_optional_str(meta.get("rater")),
                    tokens=_total_tokens(response),
                    ms=(time.perf_counter() - started) * 1000,
                )
            )

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            meta, started = self._started.pop(run_id)
        if self._hooks.on_stage_error is not None:
            self._hooks.on_stage_error(
                StageEvent(
                    dim_id=self._dim_id,
                    stage=str(meta.get("stage") or "unknown"),
                    point_id=_optional_str(meta.get("point_id")),
                    rater=_optional_str(meta.get("rater")),
                    ms=(time.perf_counter() - started) * 1000,
                    error=str(error),
                )
            )
