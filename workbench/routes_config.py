"""配置面路由：任务、量规、评阅指引、解析开关。

`model_config.yaml` **不在这里，也永远不进界面**——模型端点、密钥与并发旋钮由
非技术人员改错了，会静默跑出一批垃圾结果。

task 只做新建：id 同时是 `configs/`、`packages/`、`artifacts/` 三处的目录名，
重命名是跨三处的数据迁移，删除会连带毁掉花过钱的解析产物。真要改名，命令行
`mv` 三个目录比一个半吊子的迁移界面安全。"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Body, Depends
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from src.config.compiler import list_task_dimension_ids, load_task_guidance
from src.config.errors import ConfigCompileError
from src.parse.config import load_parse_config
from workbench.deps import get_workspace
from workbench.envelope import ConflictError, NotFoundError, ok
from workbench.paths import SAFE_ID, Workspace, validate_id
from workbench.rubrics import delete_rubric, read_rubric, rubric_impact, write_rubric
from workbench.yaml_io import dump_document, load_document, merge_into, write_preserving

router = APIRouter(prefix="/api", tags=["config"])

def _id() -> Any:
    """路径参数的格式约束：正则在入口就拒，不靠下游函数碰巧报错
    （第二道是 Workspace 的归属断言）。不匹配的请求被 FastAPI 变成 422，走同一个封套。

    **每次调用返回新实例**：FastAPI 会往这个对象上写参数名（alias），
    共用一个实例会让两个路径参数互相串味——`{task}` 拿到 `{dim}` 的值。"""
    return PathParam(pattern=SAFE_ID.pattern, min_length=1)


class NewTask(BaseModel):
    task: str = Field(pattern=SAFE_ID.pattern, min_length=1)


class GuidanceBody(BaseModel):
    """`overall` 与 `by_dim` 都可空——整份指引可缺省，这是它与量规的根本区别。"""

    overall: str = ""
    by_dim: Dict[str, str] = Field(default_factory=dict)


# ── 任务 ─────────────────────────────────────────────────────────────────────


@router.get("/tasks")
def list_tasks(workspace: Workspace = Depends(get_workspace)) -> Dict[str, Any]:
    tasks_dir = workspace.configs_root / "tasks"
    if not tasks_dir.exists():
        return ok([])
    return ok(sorted(p.name for p in tasks_dir.iterdir() if p.is_dir()))


@router.post("/tasks")
def create_task(
    body: NewTask, workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    dimension_dir = workspace.dimension_dir(body.task)
    if dimension_dir.exists():
        raise ConflictError(f"任务 '{body.task}' 已存在。")
    dimension_dir.mkdir(parents=True)
    return ok({"task": body.task})


# ── 量规 ─────────────────────────────────────────────────────────────────────


@router.get("/tasks/{task}/rubrics")
def list_rubrics(
    task: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    # 复用引擎的发现逻辑，不在这里另扫一遍目录。
    return ok(list_task_dimension_ids(workspace.configs_root, validate_id(task, field="task")))


@router.get("/tasks/{task}/rubrics/{dim}")
def get_rubric(
    task: str = _id(), dim: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    return ok(read_rubric(workspace, task, dim))


@router.put("/tasks/{task}/rubrics/{dim}")
def put_rubric(
    body: Dict[str, Any] = Body(...),
    task: str = _id(),
    dim: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    """先 `validate_rubric()`，过了才写盘；不合法的中文错误原样回显。"""
    path = write_rubric(workspace, task, dim, body)
    return ok({"path": str(path)})


@router.delete("/tasks/{task}/rubrics/{dim}")
def remove_rubric(
    task: str = _id(), dim: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    affected = rubric_impact(workspace, task, dim)
    delete_rubric(workspace, task, dim)
    # 产物不动：删配置不该毁掉花钱买来的历史。谁受影响照实说。
    return ok({"deleted": dim, "submissions_with_results": affected})


@router.get("/tasks/{task}/rubrics/{dim}/impact")
def get_rubric_impact(
    task: str = _id(), dim: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    submissions = rubric_impact(workspace, task, dim)
    return ok({"submissions_with_results": submissions, "count": len(submissions)})


# ── 评阅指引 ─────────────────────────────────────────────────────────────────


@router.get("/tasks/{task}/guidance")
def get_guidance(
    task: str = _id(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    guidance = load_task_guidance(workspace.configs_root, validate_id(task, field="task"))
    return ok({"overall": guidance.overall, "by_dim": dict(guidance.by_dim)})


@router.put("/tasks/{task}/guidance")
def put_guidance(
    body: GuidanceBody,
    task: str = _id(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    """写盘前校验 `by_dim` 的键都是真实存在的 dim_id——否则教师以为写了、
    实际一个字都不会进 prompt。"""
    path = workspace.guidance_file(task)
    known = set(list_task_dimension_ids(workspace.configs_root, task))
    unknown = sorted(key for key in body.by_dim if key not in known)
    if unknown:
        raise ConfigCompileError(
            f"{path} 的 'by_dim' 里有任务 '{task}' 下不存在的二级指标："
            f"{unknown}；可用的是 {sorted(known)}"
        )

    write_preserving(path, {"overall": body.overall, "by_dim": dict(body.by_dim)})
    return ok({"path": str(path)})


# ── 解析开关 ─────────────────────────────────────────────────────────────────

# 界面只开这三个开关。endpoint、超时、轮询上限不给教师改——改错了是整批解析失败，
# 而解析是花真钱的。
_EDITABLE_PARSE_OPTIONS = ("llm_enhancement", "enhancement_mode", "formula_enhancement")


@router.get("/parse-config")
def get_parse_config(workspace: Workspace = Depends(get_workspace)) -> Dict[str, Any]:
    config = load_parse_config(workspace.parse_config_file())
    return ok({key: config.options[key] for key in _EDITABLE_PARSE_OPTIONS})


@router.put("/parse-config")
def put_parse_config(
    body: Dict[str, Any] = Body(...), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    path = workspace.parse_config_file()
    if not path.exists():
        raise NotFoundError(f"解析配置不存在：{path}")

    unknown: List[str] = sorted(k for k in body if k not in _EDITABLE_PARSE_OPTIONS)
    if unknown:
        raise ConfigCompileError(
            f"{path}: 不可在界面上修改的解析选项 {unknown}；可改的只有 "
            f"{list(_EDITABLE_PARSE_OPTIONS)}"
        )

    # 只并进 options 这一段，其余（endpoint、超时、轮询）原样不动。
    # parse.yaml 里那几段解释「关掉这个开关会怎样」的中文注释，正是教师改开关时
    # 唯一的依据——safe_dump 会把它们全抹掉，所以走 round-trip。
    document = load_document(path)
    merge_into(document["options"], {**document["options"], **body})
    dump_document(path, document)
    # 立刻回读一次：写出来的东西必须还能被 load_parse_config 吃下去，
    # 否则下一次解析才炸，而那时教师已经在等结果了。
    updated = load_parse_config(path)
    return ok({key: updated.options[key] for key in _EDITABLE_PARSE_OPTIONS})
