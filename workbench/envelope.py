"""统一响应封套 `{ok, data, error}` 与全局异常处理。

一半路由一个样是最难查的那种前端 bug，所以封套全局统一，成功失败都带同样三个键。

**中文错误原样透出**：`ConfigCompileError` 的信息已经写明是哪份文件的哪个字段
（「观测点 A1-2 的 'anchors' 缺少档位 [4]」），这正是教师需要看到的话——
中间层不改写、不英文化、不包一层「保存失败」了事。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.config.errors import ConfigCompileError
from src.engine_config import EngineConfigError
from src.parse.config import ParseConfigError
from workbench.paths import UnsafePathError


def ok(data: Any) -> Dict[str, Any]:
    """成功封套。路由函数返回它，不自己拼 JSONResponse。"""
    return {"ok": True, "data": data, "error": None}


def fail(code: str, message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "data": None, "error": {"code": code, "message": message}},
    )


class NotFoundError(Exception):
    """要读的东西不在磁盘上。消息面向教师，说清是哪个文件/哪份提交。"""


class ConflictError(Exception):
    """要建的东西已经存在，或当前状态不允许这个动作。"""


# 异常 → (错误码, HTTP 状态码)。加一种错误就在这里加一行，不在每个路由里 try。
_ERROR_MAP: Dict[type, tuple[str, int]] = {
    UnsafePathError: ("invalid_path", 400),
    ConfigCompileError: ("config_invalid", 400),
    ParseConfigError: ("config_invalid", 400),
    EngineConfigError: ("config_invalid", 400),
    NotFoundError: ("not_found", 404),
    ConflictError: ("conflict", 409),
}


def install_error_handlers(app: FastAPI) -> None:
    """把上表里的异常都变成同一个封套。"""

    async def handle(_: Request, exc: Exception) -> JSONResponse:
        # 按 MRO 找最近的一条：注册一个异常类，Starlette 连它的子类一起交给这里，
        # 而子类不在表上。用 type(exc) 精确查表会在处理器里抛 KeyError，
        # 把一个本该 400 的错误变成裸的 500——排查时看不出源头。
        code, status = next(
            (_ERROR_MAP[base] for base in type(exc).__mro__ if base in _ERROR_MAP),
            ("internal_error", 500),
        )
        return fail(code, str(exc), status_code=status)

    for exc_type in _ERROR_MAP:
        app.add_exception_handler(exc_type, handle)

    async def handle_validation(_: Request, exc: Exception) -> JSONResponse:
        """pydantic 的校验失败也走同一个封套——路径参数的格式拒绝走这条路。"""
        return fail("invalid_request", str(exc), status_code=422)

    app.add_exception_handler(RequestValidationError, handle_validation)

    async def handle_http(_: Request, exc: Exception) -> JSONResponse:
        """404/405 之类也套同一个封套——前端只解一种形状，不为框架默认值开特例。"""
        assert isinstance(exc, StarletteHTTPException)
        return fail("http_error", str(exc.detail), status_code=exc.status_code)

    app.add_exception_handler(StarletteHTTPException, handle_http)
