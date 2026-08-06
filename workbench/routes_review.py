"""审核路由：原文、审核视图、改判草稿、定稿、重施。"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from workbench.deps import get_workspace
from workbench.envelope import NotFoundError, ok
from workbench.paths import SAFE_ID, Workspace
from workbench.review import build_evaluation_view, finalize, reapply, save_overrides

router = APIRouter(prefix="/api", tags=["review"])


def _id() -> Any:
    return PathParam(pattern=SAFE_ID.pattern, min_length=1)


class OverridesBody(BaseModel):
    """一个 dim 的覆盖项：`{观测点 code: {score|feedback|unit_ids: 新值}}`。

    **不收 `from`**：改前值由后端从 `feedback.json` 现取。那是「模型原判 vs 教师改判」
    这条唯一真实的反馈信号，不能让界面上的陈旧副本污染它。"""

    dim: str = Field(pattern=SAFE_ID.pattern, min_length=1)
    overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class FinalizeBody(BaseModel):
    # 残缺可定稿，但缺什么要显式确认（见 01）
    missing_dims: List[str] = Field(default_factory=list)


class ReapplyBody(BaseModel):
    dim: str = Field(pattern=SAFE_ID.pattern, min_length=1)


@router.get("/tasks/{task}/submissions/{submission}/package")
def get_package(
    task: str = _id(), submission: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    """原文的单元流。读 `packages/`——`artifacts/` 下的同名文件是改造前的遗留物。"""
    path = workspace.package_dir(task, submission) / "package.json"
    if not path.exists():
        raise NotFoundError(f"找不到数据包：{path}。这份提交还没解析过。")
    return ok(json.loads(path.read_text(encoding="utf-8")))


@router.get("/tasks/{task}/submissions/{submission}/evaluation")
def get_evaluation(
    task: str = _id(), submission: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    return ok(build_evaluation_view(workspace, task, submission))


@router.put("/tasks/{task}/submissions/{submission}/review")
def put_review(
    body: OverridesBody,
    task: str = _id(),
    submission: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    return ok(save_overrides(workspace, task, submission, body.dim, body.overrides))


@router.post("/tasks/{task}/submissions/{submission}/review/finalize")
def post_finalize(
    body: FinalizeBody,
    task: str = _id(),
    submission: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    return ok(finalize(workspace, task, submission, body.missing_dims))


@router.post("/tasks/{task}/submissions/{submission}/review/reapply")
def post_reapply(
    body: ReapplyBody,
    task: str = _id(),
    submission: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    return ok(reapply(workspace, task, submission, body.dim))
