"""FastAPI 应用装配：路由 + 异常处理 + 前端静态资源托管。

**不开 CORS**。开发态由 vite 的 proxy 把 `/api` 转到这里（同源），比放开跨域干净，
也不会让一个开发期的宽松配置留在教师的机器上。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from workbench import routes_batch, routes_config, routes_review
from workbench.batch_record import mark_stale_batches_interrupted
from workbench.deps import get_workspace
from workbench.envelope import install_error_handlers
from workbench.paths import UnsafePathError, safe_join

# 构建产物入库（教师不装 node），路径相对仓库根。
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def create_app(frontend_dist: Path = FRONTEND_DIST) -> FastAPI:
    app = FastAPI(title="MAS 教师工作台", docs_url="/api/docs", openapi_url="/api/openapi.json")
    install_error_handlers(app)
    app.include_router(routes_config.router)
    app.include_router(routes_batch.router)
    app.include_router(routes_review.router)
    # 盘上还写着 running 的批次是上次进程被杀留下的：标为中断，**不自动续跑**——
    # 解析花的是真钱，不该在教师不在场时自己接着付费。
    mark_stale_batches_interrupted(get_workspace().batches_root)
    _mount_frontend(app, frontend_dist)
    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """托管 `frontend/dist/`，未命中的路径回退到 index.html（SPA 路由）。

    dist 还没构建时不挂载也不报错：后端可以先跑起来（开发态前端在 vite 那边），
    但根路径要说清是怎么回事，而不是给一个 404 让人以为服务没起来。"""
    index = dist / "index.html"
    if not index.exists():
        @app.get("/", include_in_schema=False)
        def missing_dist() -> dict[str, str]:
            return {
                "message": f"前端构建产物不存在：{dist}。"
                "开发态请另跑 `npm run dev`（vite 会把 /api 代理到这里）。"
            }

        return

    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        """前端路由（`/review/2025213289`）没有对应文件，回退到 index.html。

        逃出 dist 的路径一律回退，不报错：这里是静态资源，路径穿越的答案是
        「没有这个页面」。归属断言复用 `paths` 那一份，不在这里手写第二套。"""
        try:
            candidate = safe_join(dist, full_path)
        except UnsafePathError:
            return FileResponse(index)
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(index)
