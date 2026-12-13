"""HTTP 协议对核心评价契约的封装。"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, SerializerFunctionWrapHandler, WrapSerializer

from src.contracts.evaluation import EvaluationResult
from src.contracts.scoring import PointScore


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


def _serialize_result(
    result: EvaluationResult, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    # 离线链路会把 PointScore 展平，HTTP 按正式 v3 Schema 保留嵌套对象。
    data: dict[str, Any] = handler(result)
    for dim in data["dims"].values():
        for chain in dim["audit"]["rater_chains"]:
            chain["score"] = {key: chain.pop(key) for key in PointScore.model_fields}
    return data


HttpResult = Annotated[EvaluationResult, WrapSerializer(_serialize_result)]


class JobStatusResponse(JobSummary, frozen=True):
    progress: JobProgress
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: HttpResult | None = None
    error: ErrorDetail | None = None


class CancelRequest(BaseModel, frozen=True, extra="forbid"):
    reason: str | None = None
