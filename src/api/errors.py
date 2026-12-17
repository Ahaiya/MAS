"""将框架与引擎异常转换为稳定的 HTTP 错误。"""

from collections.abc import Mapping

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from src.api.schemas import ErrorDetail, ErrorResponse
from src.contracts.errors import ErrorCode, MasError
from src.engine import EvaluationResult

_STATUS = {
    ErrorCode.INPUT_REJECTED: 400,
    ErrorCode.CONFIG_INVALID: 400,
    ErrorCode.CANCELLED: 409,
    ErrorCode.DEADLINE_EXCEEDED: 504,
}


def error_response(
    request: Request, status: int, error: ErrorDetail, *, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    """统一 HTTP 错误体与日志中的错误码。"""
    request.state.code = error.code
    request.state.request_id = error.request_id
    return JSONResponse(ErrorResponse(error=error).model_dump(), status, headers=headers)


async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
    """为框架异常补充机器可读错误码。"""
    code, message = {
        400: ("VALIDATION_ERROR", "无法解析请求体。"),
        401: ("UNAUTHORIZED", "请提供有效的 Bearer Token。"),
        404: ("NOT_FOUND", "接口不存在。"),
        405: ("METHOD_NOT_ALLOWED", "请求方法不支持。"),
        413: ("PAYLOAD_TOO_LARGE", "请求体超过服务端字节数上限。"),
    }.get(exc.status_code, ("HTTP_ERROR", "HTTP 请求失败。"))
    detail: object = exc.detail
    if isinstance(detail, ErrorDetail):
        error = detail
    else:
        error = ErrorDetail(
            code=code, message=message, request_id=request.path_params.get("request_id")
        )
    return error_response(request, exc.status_code, error, headers=exc.headers)


async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """只提供错误位置和类型，避免回显学生数据。"""
    first = exc.errors()[0]
    field = ".".join(map(str, first["loc"]))
    request_id = request.path_params.get("request_id")
    if (
        not request_id
        and isinstance(exc.body, dict)
        and isinstance(exc.body.get("request_id"), str)
    ):
        request_id = exc.body["request_id"]
    error = ErrorDetail(
        code="VALIDATION_ERROR",
        message=f"参数 {field} 校验失败（{first['type']}）。",
        request_id=request_id,
    )
    return error_response(request, 422, error)


def evaluation_error(exc: Exception, request_id: str | None) -> ErrorDetail:
    """只对外展示可由调用方处理的领域异常详情。"""
    if isinstance(exc, MasError):
        message = str(exc) if exc.code in _STATUS else "评价服务内部错误，请联系服务管理员。"
        return ErrorDetail(code=exc.code, message=message, request_id=request_id)
    return ErrorDetail(code="INTERNAL_ERROR", message="评价服务内部错误。", request_id=request_id)


async def domain_error(request: Request, exc: MasError) -> JSONResponse:
    """保留领域错误码，映射到 HTTP 状态。"""
    error = evaluation_error(exc, getattr(request.state, "request_id", None))
    return error_response(request, _STATUS.get(exc.code, 500), error)


def public_result(result: EvaluationResult) -> EvaluationResult:
    """隔离厂商原始异常文本，保留评分、证据、追踪与失败位置。"""
    if result.status == "completed":
        return result
    dims = {}
    for key, dim in result.dims.items():
        failed = [
            point.model_copy(update={"error": "观测点评价失败。"}) for point in dim.failed_points
        ]
        points = {
            name: point
            if point.feedback_error is None
            else point.model_copy(update={"feedback_error": "反馈生成失败。"})
            for name, point in dim.points.items()
        }
        dims[key] = dim.model_copy(update={"failed_points": failed, "points": points})
    return result.model_copy(
        update={
            "dims": dims,
            "overall_feedback_error": "整体反馈生成失败。"
            if result.overall_feedback_error
            else None,
        }
    )
