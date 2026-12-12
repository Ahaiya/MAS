"""评价执行期的进度钩子、取消令牌与截止时间控制。

全部为请求级对象，不挂在进程级 `Engine` 上：
- `EvaluationHooks`：接收二级指标起止与每次阶段模型调用的起止/失败事件；
- `CancelToken`：线程安全的取消信号，任意线程调用 `cancel()` 后，后续模型调用前立即中止；
- `ExecutionControl`：把 `CancelToken` 与单调时钟截止时间打包，统一在每次调用前检查。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from src.contracts.errors import DeadlineExceededError, EvaluationCancelledError
from src.contracts.evaluation import DimEvaluation


@dataclass(frozen=True)
class StageEvent:
    """单次阶段模型调用的进度事件。"""

    dim_id: str
    stage: str
    point_id: str | None = None
    rater: str | None = None
    tokens: int = 0
    ms: float = 0.0
    error: str | None = None


@dataclass(frozen=True)
class EvaluationHooks:
    """评价进度回调集合，所有回调均可选。"""

    on_dim_start: Callable[[str], None] | None = None
    on_dim_end: Callable[[DimEvaluation], None] | None = None
    on_stage_start: Callable[[StageEvent], None] | None = None
    on_stage_end: Callable[[StageEvent], None] | None = None
    on_stage_error: Callable[[StageEvent], None] | None = None


class CancelToken:
    """线程安全的取消令牌：调用 `cancel()` 后，评价在下一个检查点中止并抛出异常。"""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str | None = None

    @property
    def is_cancelled(self) -> bool:
        """是否已收到取消信号。"""
        return self._event.is_set()

    @property
    def reason(self) -> str | None:
        """取消原因（未提供时为 None）。"""
        with self._lock:
            return self._reason

    def cancel(self, reason: str | None = None) -> None:
        """触发取消信号（幂等，首次写入的 reason 保留）。"""
        with self._lock:
            if not self._event.is_set():
                self._reason = reason
                self._event.set()

    def check(self) -> None:
        """若已取消，立即抛出 `EvaluationCancelledError`。"""
        if self._event.is_set():
            reason = self.reason
            msg = f"评价已取消：{reason}" if reason else "评价已取消。"
            raise EvaluationCancelledError(msg)


@dataclass(frozen=True)
class ExecutionControl:
    """请求级中止控制：封装可选 `CancelToken` 与整体截止时间（单调时钟秒数）。"""

    cancel_token: CancelToken | None = None
    deadline: float | None = None

    @classmethod
    def from_options(
        cls,
        *,
        cancel_token: CancelToken | None = None,
        timeout_seconds: float | None = None,
    ) -> ExecutionControl | None:
        """根据可选的取消令牌和整体超时秒数构造控制对象；两者皆空时返回 None。"""
        if cancel_token is None and timeout_seconds is None:
            return None
        deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
        return cls(cancel_token=cancel_token, deadline=deadline)

    def remaining_seconds(self) -> float | None:
        """距截止时间的剩余秒数；未设截止时间时返回 None。"""
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()

    def check(self) -> None:
        """依次检查取消令牌与截止时间，任一触发则立即抛出带错误码的领域异常。"""
        if self.cancel_token is not None:
            self.cancel_token.check()
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise DeadlineExceededError("评价已超过整体截止时间。")
