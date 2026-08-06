"""材料与批次路由：上传、提交列表、发起批次、轮询、中止。"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from src.config.compiler import list_task_dimension_ids
from src.engine_config import load_runtime_config
from src.parse.config import load_parse_config
from workbench.batch_record import BatchItem
from workbench.batch_runner import BatchRunner
from workbench.deps import get_runner, get_workspace
from workbench.envelope import NotFoundError, ok
from workbench.jobs import make_eval_runner, make_parse_runner
from workbench.paths import SAFE_ID, Workspace, validate_id
from workbench.submissions import list_submissions
from workbench.uploads import save_upload

router = APIRouter(prefix="/api", tags=["batch"])


def _id() -> Any:
    """见 routes_config._id：每次返回新实例，共用一个会让路径参数互相串味。"""
    return PathParam(pattern=SAFE_ID.pattern, min_length=1)


class NewBatch(BaseModel):
    kind: Literal["parse", "eval"]
    submissions: List[str] = Field(min_length=1)
    # 缺省 = 该任务下全部二级指标（parse 忽略这个字段）
    dims: Optional[List[str]] = None
    # 重新解析要重新付费；重新评价会覆盖已有结果。两者都要教师明确勾。
    force: bool = False


@router.post("/tasks/{task}/uploads")
async def upload(
    submission: str = Form(...),
    files: List[UploadFile] = File(...),
    task: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    """一次传一份提交的全部文件。学号在这里独立复核一遍，不信前端的清单。"""
    validate_id(submission, field="submission")
    blobs = [(file.filename or "", await file.read()) for file in files]
    return ok(save_upload(workspace, task, submission, blobs))


@router.get("/tasks/{task}/submissions")
def get_submissions(
    task: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    """提交列表 + 状态。状态**全部从磁盘现推**，一个字节都不另存。"""
    return ok(list_submissions(workspace, task))


@router.post("/tasks/{task}/batches")
def create_batch(
    body: NewBatch,
    task: str = _id(),
    workspace: Workspace = Depends(get_workspace),
    runner: BatchRunner = Depends(get_runner),
) -> Dict[str, Any]:
    for submission in body.submissions:
        validate_id(submission, field="submission")

    if body.kind == "parse":
        # 解析吃阿里云配额，用它自己的上限；任务粒度是一份提交。
        max_workers = load_parse_config(workspace.parse_config_file()).max_workers
        items = [BatchItem(submission=s) for s in body.submissions]
        run_item = make_parse_runner(workspace, task, force=body.force)
    else:
        # 评价吃 LLM 配额，复用 runtime.max_workers；粒度是（提交, 二级指标），
        # 打平成一个全局池，Engine 内部串行。
        max_workers, _ = load_runtime_config(workspace.configs_root / "model_config.yaml")
        dims = body.dims or list_task_dimension_ids(workspace.configs_root, task)
        for dim in dims:
            validate_id(dim, field="dim")
        items = [BatchItem(submission=s, dim=d) for s in body.submissions for d in dims]
        run_item = make_eval_runner(workspace, task, force=body.force)

    batch = runner.start(
        kind=body.kind,
        task=task,
        items=items,
        max_workers=max_workers,
        run_item=run_item,
        options={"force": body.force},
    )
    return ok(batch.to_dict())


@router.get("/batches/{batch_id}")
def get_batch(
    batch_id: str = _id(), runner: BatchRunner = Depends(get_runner)
) -> Dict[str, Any]:
    batch = runner.get(batch_id)
    if batch is None:
        raise NotFoundError(f"没有这个批次：{batch_id}")
    return ok(batch.to_dict())


@router.post("/batches/{batch_id}/cancel")
def cancel_batch(
    batch_id: str = _id(), runner: BatchRunner = Depends(get_runner)
) -> Dict[str, Any]:
    """中止。已经在飞的那几条跑完——LLM 调用中途掐断没有意义，钱已经花了。"""
    if not runner.cancel(batch_id):
        raise NotFoundError(f"批次 {batch_id} 不在运行中，无法中止。")
    batch = runner.get(batch_id)
    assert batch is not None
    return ok(batch.to_dict())
