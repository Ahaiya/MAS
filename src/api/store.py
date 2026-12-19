"""进程内任务注册表，所有状态变更都在服务事件循环中完成。"""

import asyncio
from collections import OrderedDict
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import quote

from src.api.events import EventStream
from src.api.schemas import (
    ErrorDetail,
    JobAcceptedResponse,
    JobProgress,
    JobStatusResponse,
    JobSummary,
)
from src.api.settings import ApiSettings
from src.contracts.evaluation import EvaluationRequest
from src.contracts.hooks import CancelToken
from src.engine import DimResult, EvaluationHooks, StageEvent


def job_path_id(request_id: str) -> str:
    """路径分隔符会被 ASGI 提前解码，特殊标识改用可逆的单段编码。"""
    if "/" in request_id or request_id.startswith("~") or request_id in {".", ".."}:
        return "~" + request_id.encode().hex()
    return quote(request_id, safe="")


def original_id(path_id: str) -> str:
    """还原任务链接中的请求标识。"""
    if path_id.startswith("~"):
        try:
            return bytes.fromhex(path_id[1:]).decode()
        except ValueError:
            return path_id
    return path_id


class Job:
    """保留任务的只读快照和控制句柄，不保留数据包正文。"""

    def __init__(self, request: EvaluationRequest, fingerprint: str, *, total_dims: int) -> None:
        self.fingerprint = fingerprint
        self.events = EventStream()
        self.token = CancelToken()
        self._active_dims: list[str] = []
        self.state = JobStatusResponse(
            request_id=request.request_id,
            subject_id=request.subject_id,
            package_id=request.package.package_id,
            status="queued",
            progress=JobProgress(total_dims=total_dims),
            created_at=datetime.now(UTC),
        )

    def hooks(self) -> EvaluationHooks:
        """LangChain 可能在线程池中回调，所有阶段事件回到事件循环处理。"""
        loop = asyncio.get_running_loop()

        def schedule(name: str, event: StageEvent) -> None:
            loop.call_soon_threadsafe(self._stage, name, event)

        return EvaluationHooks(
            on_dim_start=self._dim_start,
            on_dim_end=self._dim_end,
            on_stage_start=lambda e: schedule("stage_start", e),
            on_stage_end=lambda e: schedule("stage_end", e),
            on_stage_error=lambda e: schedule("stage_error", e),
        )

    def _progress(self, **changes: object) -> None:
        progress = self.state.progress.model_copy(update=changes)
        self.state = self.state.model_copy(update={"progress": progress})

    def _dim_start(self, dim_id: str) -> None:
        if dim_id not in self._active_dims:
            self._active_dims.append(dim_id)
        self._progress(current_dim=self._active_dims[0])
        self.events.publish("dim_start", {"dim_id": dim_id})

    def _dim_end(self, dim: DimResult) -> None:
        if dim.dim_id in self._active_dims:
            self._active_dims.remove(dim.dim_id)
        self._progress(
            current_dim=self._active_dims[0] if self._active_dims else None,
            completed_dims=self.state.progress.completed_dims + 1,
        )
        self.events.publish(
            "dim_end",
            {
                "dim_id": dim.dim_id,
                "status": dim.status,
                "score": dim.score,
                "failed_points_count": len(dim.failed_points),
            },
        )

    def _stage(self, name: str, event: StageEvent) -> None:
        if self.state.finished_at is not None:
            return
        if name != "stage_start":
            self._progress(completed_stages=self.state.progress.completed_stages + 1)
        data = asdict(event)
        if name == "stage_error":
            data["error"] = "模型调用失败。"
        self.events.publish(name, data)

    def fail(self, error: ErrorDetail) -> None:
        """标记未能返回评价结果的异常终态。"""
        self._active_dims.clear()
        self._progress(current_dim=None)
        status = {"CANCELLED": "cancelled", "DEADLINE_EXCEEDED": "timeout"}.get(error.code, "error")
        self.state = self.state.model_copy(
            update={"status": status, "finished_at": datetime.now(UTC), "error": error}
        )

    def accepted(self) -> JobAcceptedResponse:
        """返回客户端可直接访问的任务链接。"""
        url = "/api/v1/evaluations/" + job_path_id(self.state.request_id)
        return JobAcceptedResponse(
            **self.state.model_dump(include=set(JobSummary.model_fields)),
            poll_url=url,
            events_url=url + "/events",
            cancel_url=url + "/cancel",
        )


class JobStore(Protocol):
    """同一事件循环内同步注册和查找任务。"""

    @property
    def active_jobs(self) -> int: ...
    def add(self, job: Job) -> None: ...
    def get(self, request_id: str) -> Job | None: ...
    def finished(self, job: Job) -> None: ...


class InMemoryJobStore:
    """按完成顺序淘汰历史，定时释放结果和幂等键。"""

    def __init__(self, settings: ApiSettings) -> None:
        self._jobs: dict[str, Job] = {}
        self._expiry: OrderedDict[str, asyncio.TimerHandle] = OrderedDict()
        self._ttl = settings.job_ttl_seconds
        self._capacity = settings.max_retained_jobs

    @property
    def active_jobs(self) -> int:
        return len(self._jobs) - len(self._expiry)

    def add(self, job: Job) -> None:
        self._jobs[job.state.request_id] = job

    def get(self, request_id: str) -> Job | None:
        return self._jobs.get(request_id)

    def finished(self, job: Job) -> None:
        key = job.state.request_id
        self._expiry[key] = asyncio.get_running_loop().call_later(self._ttl, self._evict, key)
        if len(self._expiry) > self._capacity:
            self._evict(next(iter(self._expiry)))

    def _evict(self, key: str) -> None:
        self._expiry.pop(key).cancel()
        del self._jobs[key]
