"""HTTP 协议对核心评价契约的封装。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from src.contracts.evaluation import EvaluationResult


class HealthResponse(BaseModel, frozen=True):
    status: Literal["ok"] = "ok"
    engine_version: str
    default_rubric_id: str | None
    configs_fingerprint: str
    models: dict[str, str]
    active_jobs: int


class ErrorDetail(BaseModel, frozen=True):
    code: str
    message: str
    request_id: str | None = None


class ErrorResponse(BaseModel, frozen=True):
    error: ErrorDetail


JobStatus = Literal[
    "queued", "running", "completed", "partial", "failed", "cancelled", "timeout", "error"
]


class JobSummary(BaseModel, frozen=True):
    request_id: str
    subject_id: str
    package_id: str
    status: JobStatus
    created_at: datetime


class JobAcceptedResponse(JobSummary, frozen=True):
    poll_url: str
    events_url: str
    cancel_url: str


class JobProgress(BaseModel, frozen=True):
    total_dims: int
    completed_dims: int = 0
    current_dim: str | None = None
    completed_stages: int = 0


HttpResult = EvaluationResult


class JobStatusResponse(JobSummary, frozen=True):
    progress: JobProgress
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: HttpResult | None = None
    error: ErrorDetail | None = None


class CancelRequest(BaseModel, frozen=True, extra="forbid"):
    reason: str | None = None
