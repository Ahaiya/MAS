"""配置面路由：任务、量规、评阅指引、解析开关。

`model_config.yaml` **不在这里，也永远不进界面**——模型端点、密钥与并发旋钮由
非技术人员改错了，会静默跑出一批垃圾结果。

task 只做新建：id 同时是 `configs/`、`packages/`、`artifacts/` 三处的目录名，
重命名是跨三处的数据迁移，删除会连带毁掉花过钱的解析产物。真要改名，命令行
`mv` 三个目录比一个半吊子的迁移界面安全。"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from src.config.compiler import list_task_dimension_ids, load_task_guidance
from src.config.errors import ConfigCompileError
from src.engine_config import load_runtime_config
from src.parse.config import load_parse_config
from workbench.deps import get_workspace
from workbench.envelope import ConflictError, NotFoundError, ok
from workbench.params import id_param
from workbench.paths import SAFE_ID, Workspace, validate_id
from workbench.rubrics import delete_rubric, read_rubric, rubric_impact, write_rubric
from workbench.yaml_io import dump_document, load_document, write_preserving

router = APIRouter(prefix="/api", tags=["config"])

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
    task: str = id_param(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    # 复用引擎的发现逻辑，不在这里另扫一遍目录。
    return ok(list_task_dimension_ids(workspace.configs_root, validate_id(task, field="task")))


@router.get("/tasks/{task}/rubrics/{dim}")
def get_rubric(
    task: str = id_param(), dim: str = id_param(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    return ok(read_rubric(workspace, task, dim))


@router.put("/tasks/{task}/rubrics/{dim}")
def put_rubric(
    body: Dict[str, Any] = Body(...),
    task: str = id_param(),
    dim: str = id_param(),
    workspace: Workspace = Depends(get_workspace),
) -> Dict[str, Any]:
    """先 `validate_rubric()`，过了才写盘；不合法的中文错误原样回显。"""
    path = write_rubric(workspace, task, dim, body)
    return ok({"path": str(path)})


@router.delete("/tasks/{task}/rubrics/{dim}")
def remove_rubric(
    task: str = id_param(), dim: str = id_param(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    affected = rubric_impact(workspace, task, dim)
    delete_rubric(workspace, task, dim)
    # 产物不动：删配置不该毁掉花钱买来的历史。谁受影响照实说。
    return ok({"deleted": dim, "submissions_with_results": affected})


@router.get("/tasks/{task}/rubrics/{dim}/impact")
def get_rubric_impact(
    task: str = id_param(), dim: str = id_param(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    submissions = rubric_impact(workspace, task, dim)
    return ok({"submissions_with_results": submissions, "count": len(submissions)})


# ── 评阅指引 ─────────────────────────────────────────────────────────────────


@router.get("/tasks/{task}/guidance")
def get_guidance(
    task: str = id_param(), workspace: Workspace = Depends(get_workspace)
) -> Dict[str, Any]:
    guidance = load_task_guidance(workspace.configs_root, validate_id(task, field="task"))
    return ok({"overall": guidance.overall, "by_dim": dict(guidance.by_dim)})


@router.put("/tasks/{task}/guidance")
def put_guidance(
    body: GuidanceBody,
    task: str = id_param(),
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


@router.get("/runtime")
def get_runtime(workspace: Workspace = Depends(get_workspace)) -> Dict[str, Any]:
    """两个并发上限，界面用来做时长粗估。

    **只读**：模型端点、密钥与这两个旋钮都不进界面——非技术人员改错了会静默跑出
    一批垃圾结果。要调就去改 yaml。"""
    eval_workers, _ = load_runtime_config(workspace.configs_root / "model_config.yaml")
    return ok(
        {
            "eval_max_workers": eval_workers,
            "parse_max_workers": load_parse_config(workspace.parse_config_file()).max_workers,
        }
    )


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

    # **先校验再落盘**：写坏了再报错的话，教师的 parse.yaml 已经躺在盘上是坏的，
    # 而错误提示看起来只是「这次保存失败」。校验用 load_parse_config 本身，
    # 在临时文件上跑一遍——规则的唯一来源仍是解析层自己。
    document = load_document(path)
    for key, value in body.items():
        document["options"][key] = value  # 逐键就地改：别的开关连同它们的注释原样不动
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "parse.yaml"
        dump_document(probe, document)
        load_parse_config(probe)  # 不合法直接抛，下面那行就不会执行

    dump_document(path, document)
    return ok({key: document["options"][key] for key in _EDITABLE_PARSE_OPTIONS})
