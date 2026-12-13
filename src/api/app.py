"""FastAPI 应用工厂。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.api.auth import RequireToken
from src.api.errors import domain_error, http_error, validation_error
from src.api.middleware import RequestMiddleware
from src.api.runner import JobRunner
from src.api.schemas import (
    CancelRequest,
    ErrorDetail,
    ErrorResponse,
    HealthResponse,
    HttpResult,
    JobAcceptedResponse,
    JobStatusResponse,
    JobSummary,
)
from src.api.settings import ApiSettings
from src.api.store import InMemoryJobStore, Job, JobStore, original_id
from src.contracts.errors import MasError
from src.contracts.evaluation import (
    EvaluationRequest,
    evaluation_request_schema,
    evaluation_result_schema,
)
from src.engine import Engine


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def create_app(
    *,
    engine: Engine | None = None,
    settings: ApiSettings | None = None,
    store: JobStore | None = None,
) -> FastAPI:
    """创建一个共享同一引擎的 HTTP 服务。"""
    config = settings or ApiSettings.from_env()
    jobs: JobStore
    runner: JobRunner
    evaluator: Engine

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal evaluator, runner, jobs
        jobs = store if store is not None else InMemoryJobStore(config)
        config.validate_startup()
        evaluator = engine or Engine.from_configs(config.configs_root, config.default_task or None)
        runner = JobRunner(evaluator, jobs, limit=config.max_active_jobs)
        try:
            yield
        finally:
            await runner.shutdown()

    app = FastAPI(title="MAS", version="1", lifespan=lifespan, separate_input_output_schemas=False)

    auth = RequireToken(config.auth_token) if config.auth_token else None
    app.add_middleware(RequestMiddleware, max_bytes=config.max_request_bytes, auth=auth)
    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Location", "Retry-After"],
        )
    app.exception_handler(RequestValidationError)(validation_error)
    app.exception_handler(MasError)(domain_error)
    app.exception_handler(StarletteHTTPException)(http_error)

    @app.get("/healthz")
    async def health() -> HealthResponse:
        meta = evaluator.meta
        return HealthResponse(
            engine_version=meta.engine_version,
            configs_fingerprint=meta.configs_fingerprint,
            models=meta.models,
            default_rubric_id=evaluator.default_rubric_id,
            active_jobs=runner.active_jobs,
        )

    router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(auth)] if auth else [],
        responses=_errors(401, 413, 422, 500),
    )
    router.get("/schemas/request")(evaluation_request_schema)
    router.get("/schemas/response")(evaluation_result_schema)

    timeout_query = Query(gt=0, le=config.max_timeout_seconds)

    @router.post("/evaluations", status_code=202, responses=_errors(400, 409, 429))
    async def submit(
        payload: EvaluationRequest,
        request: Request,
        response: Response,
        *,
        timeout_seconds: Annotated[float, timeout_query] = config.default_timeout_seconds,
    ) -> JobAcceptedResponse:
        request.state.request_id = payload.request_id
        request.state.subject_id = payload.subject_id
        handle = runner.submit(payload, timeout=timeout_seconds).accepted()
        response.headers["Location"] = handle.poll_url
        return handle

    async def lookup(request_id: str, request: Request) -> Job:
        request_id = original_id(request_id)
        request.state.request_id = request_id
        job = jobs.get(request_id)
        if job is None:
            raise HTTPException(
                404,
                ErrorDetail(
                    code="JOB_NOT_FOUND", message="任务不存在或已过期。", request_id=request_id
                ),
            )
        request.state.subject_id = job.state.subject_id
        request.state.dim = job.state.progress.current_dim
        return job

    current_job = Depends(lookup)

    @router.get("/evaluations/{request_id}", responses=_errors(404))
    async def poll(job: Annotated[Job, current_job]) -> JobStatusResponse:
        return job.state

    @router.get(
        "/evaluations/{request_id}/events",
        response_class=StreamingResponse,
        responses={**_errors(404), 200: {"content": {"text/event-stream": {}}}},
    )
    async def events(job: Annotated[Job, current_job]) -> StreamingResponse:
        return StreamingResponse(
            job.events.subscribe(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post(
        "/evaluations/{request_id}/cancel", responses={**_errors(404), 202: {"model": JobSummary}}
    )
    async def cancel(
        job: Annotated[Job, current_job], response: Response, body: CancelRequest | None = None
    ) -> JobSummary:
        if job.state.finished_at is None:
            job.token.cancel(body.reason if body else None)
            response.status_code = 202
        return job.state

    @router.post("/evaluations:sync", responses=_errors(400, 409, 429, 504))
    async def sync(
        payload: EvaluationRequest,
        request: Request,
        timeout_seconds: Annotated[float, timeout_query] = config.default_timeout_seconds,
    ) -> HttpResult:
        request.state.request_id = payload.request_id
        request.state.subject_id = payload.subject_id
        return await runner.evaluate(payload, timeout=timeout_seconds)

    app.include_router(router)
    return app
