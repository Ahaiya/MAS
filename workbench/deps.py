"""依赖注入：路由拿 `Workspace` 只经这里。

测试用 `app.dependency_overrides[get_workspace]` 换成 tmp_path 下的一份，
不必设环境变量、也不会写到真的 `configs/` 上。"""

from __future__ import annotations

from workbench.paths import Workspace

# 进程级单例：四个根目录在服务启动时定死，运行期不变。
_workspace = Workspace()


def get_workspace() -> Workspace:
    return _workspace


def set_workspace(workspace: Workspace) -> None:
    """入口（`scripts/service.py`）在建 app 之前调一次。"""
    global _workspace  # noqa: PLW0603 —— 进程级配置，正是全局的用途
    _workspace = workspace
