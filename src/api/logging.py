"""服务日志仅写标识、状态、耗时和异常栈帧。"""

import json
import logging
import time
import traceback
from dataclasses import asdict, dataclass
from typing import Any

from src.contracts.errors import ErrorCode
from src.contracts.evaluation import EvaluationResult

_LOG = logging.getLogger("src.api")
_SAFE_FAILURE_CODES = frozenset(
    {
        ErrorCode.STRUCTURED_OUTPUT_INVALID,
        ErrorCode.EVIDENCE_OUT_OF_BOUNDS,
        ErrorCode.ADJUDICATION_ERROR,
    }
)


def log_partial_failures(result: EvaluationResult) -> None:
    """在对外脱敏前记录失败节点摘要；仅对领域校验错误码输出本方校验原因，不记录第三方异常文本。"""
    if result.status == "completed":
        return
    failed_points: list[dict[str, Any]] = []
    feedback_failed: list[dict[str, str]] = []
    for dim_id, dim in result.dims.items():
        for point in dim.failed_points:
            entry: dict[str, Any] = {
                "dim": dim_id,
                "point_id": point.point_id,
                "code": point.code,
            }
            if point.code in _SAFE_FAILURE_CODES:
                entry["reason"] = point.error
            failed_points.append(entry)
        for point_id, p_res in dim.points.items():
            if p_res.feedback_error is not None:
                feedback_failed.append({"dim": dim_id, "point_id": point_id})
    fields: dict[str, Any] = {
        "request_id": result.request_id,
        "run_id": result.request_id,
        "subject_id": result.subject_id,
        "status": str(result.status),
        "failed_points": failed_points,
        "feedback_failed_points": feedback_failed,
        "overall_feedback_failed": bool(result.overall_feedback_error),
    }
    _LOG.warning(
        "evaluation_partial_failures %s",
        json.dumps(fields, ensure_ascii=False),
        extra={"run_id": result.request_id, "request_id": result.request_id},
    )


@dataclass(frozen=True)
class LogContext:
    request_id: str | None
    subject_id: str | None
    status: str | int
    code: str | None = None
    dim: str | None = None

    def write(self, event: str, started: float, *, exception: Exception | None = None) -> None:
        """避免第三方异常文本与局部变量把输入、凭证带入日志。"""
        fields = asdict(self)
        fields["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        fields["run_id"] = self.request_id
        if exception is not None:
            fields["exception"] = type(exception).__name__
            fields["stack"] = [
                f"{frame.filename}:{frame.lineno} {frame.name}"
                for frame in traceback.extract_tb(exception.__traceback__)
            ]
        level = logging.ERROR if exception or self.status in (500, "error") else logging.INFO
        _LOG.log(level, "%s %s", event, json.dumps(fields, ensure_ascii=False), extra=fields)
