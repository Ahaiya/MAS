"""在共享引擎上执行评价并管理后台任务的生命周期。"""

import asyncio
import time
from datetime import UTC, datetime

from fastapi import HTTPException

from src.api.errors import evaluation_error, public_result
from src.api.logging import LogContext, log_partial_failures
from src.api.schemas import ErrorDetail
from src.api.store import Job, JobStore
from src.contracts.errors import EvaluationCancelledError, MasError
from src.contracts.evaluation import EvaluationRequest
from src.engine import CancelToken, Engine, EvaluationResult
from src.fingerprints import digest


class JobRunner:
    """持有后台任务，服务关闭时通知引擎取消并等待收尾。"""

    def __init__(self, engine: Engine, store: JobStore, *, limit: int) -> None:
        self.store = store
        self.limit = limit
        self._sync_tokens: set[CancelToken] = set()
        self.engine = engine
        self._tasks: dict[asyncio.Task[None], Job] = {}

    @property
    def active_jobs(self) -> int:
        return self.store.active_jobs + len(self._sync_tokens)

    def _check_capacity(self, request_id: str) -> None:
        if self.active_jobs >= self.limit:
            raise HTTPException(
                429,
                ErrorDetail(
                    code="TOO_MANY_REQUESTS", message="在途任务已满。", request_id=request_id
                ),
                headers={"Retry-After": "1"},
            )

    def submit(self, payload: EvaluationRequest, *, timeout: float) -> Job:
        """同一事件循环内无等待地完成查重、限流和任务注册。"""
        self.engine.validate_request(payload)
        fingerprint = digest(payload.model_dump(mode="json"))
        existing = self.store.get(payload.request_id)
        if existing is not None:
            if existing.fingerprint != fingerprint:
                raise HTTPException(
                    409,
                    ErrorDetail(
                        code="REQUEST_ID_CONFLICT",
                        message="相同 request_id 已绑定其他请求。",
                        request_id=payload.request_id,
                    ),
                )
            return existing

        self._check_capacity(payload.request_id)
        if payload.dims is not None:
            total = len(payload.dims)
        elif payload.rubric is not None:
            total = len(payload.rubric.dim_ids())
        else:
            total = self.engine.default_dim_count
        job = Job(payload, fingerprint, total_dims=total)
        self.store.add(job)
        task = asyncio.create_task(self._run(job, payload, timeout=timeout))
        self._tasks[task] = job
        task.add_done_callback(self._tasks.pop)
        return job

    async def evaluate(self, payload: EvaluationRequest, *, timeout: float) -> EvaluationResult:
        """同步调试调用共用在途限制，不注册幂等键。"""
        self._check_capacity(payload.request_id)
        token = CancelToken()
        self._sync_tokens.add(token)
        try:
            result = await self.engine.arun(payload, cancel_token=token, timeout_seconds=timeout)
            log_partial_failures(result)
            return public_result(result)
        finally:
            self._sync_tokens.remove(token)

    async def shutdown(self) -> None:
        """先协作取消，超过宽限期后中断仍在等待的调用。"""
        for token in self._sync_tokens:
            token.cancel("服务正在关闭")
        for job in self._tasks.values():
            job.token.cancel("服务正在关闭")
        if self._tasks:
            _, pending = await asyncio.wait(list(self._tasks), timeout=5)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def _run(self, job: Job, payload: EvaluationRequest, *, timeout: float) -> None:
        started = time.monotonic()
        failure = None
        job.state = job.state.model_copy(
            update={"status": "running", "started_at": datetime.now(UTC)}
        )
        try:
            result = await self.engine.arun(
                payload, hooks=job.hooks(), cancel_token=job.token, timeout_seconds=timeout
            )
            job.token.check()
            log_partial_failures(result)
            result = public_result(result)
        except asyncio.CancelledError:
            job.fail(evaluation_error(EvaluationCancelledError("服务正在关闭"), payload.request_id))
            raise
        except Exception as exc:
            # 后台任务的失败隔离边界，必须发布终态，避免调用方永久轮询。
            if not isinstance(exc, MasError):
                failure = exc
            job.fail(evaluation_error(exc, payload.request_id))
        else:
            job.state = job.state.model_copy(
                update={"status": result.status, "result": result, "finished_at": datetime.now(UTC)}
            )
        finally:
            self.store.finished(job)
            job.events.finish(job.state)
            LogContext(
                payload.request_id,
                payload.subject_id,
                job.state.status,
                code=job.state.error.code if job.state.error else None,
                dim=job.state.progress.current_dim,
            ).write("evaluation", started, exception=failure)
