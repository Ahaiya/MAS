"""提交状态：**全部从磁盘现推，一个字节都不另存**。

存了就有第二个真相，两边迟早不同步。真存的只有两样：`review.json` 的审核状态，
批次记录的进度——它们都推不出来。

主状态一个（带进度分数），异常是**叠加标记不替换主状态**：
「已定稿 · 结果已过期」必须能同时显示，用异常替换主状态的话，定稿会把过期这件事盖掉，
而这恰恰是教师最需要看见的组合。

注意 `artifacts/<task>/<sub>/package.json` 是解析层改造前的遗留物，**不许读它**——
数据包的新家是 `packages/<task>/<sub>/package.json`。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.config.compiler import list_task_dimension_ids, load_dimension_rubric
from src.config.errors import ConfigCompileError
from src.contracts.configuration import RubricSnapshot
from src.fingerprints import rubric_fingerprint
from src.policies.aggregation import aggregate_scores
from workbench.paths import Workspace

_log = logging.getLogger(__name__)

# 主状态。评价中/审核中带分数——不带分数的「评价中」在 7 个 dim 完成 3 个时是在撒谎。
PENDING_PARSE = "待解析"
PARSED = "已解析"
EVALUATING = "评价中"
PENDING_REVIEW = "待审核"
REVIEWING = "审核中"
FINALIZED = "已定稿"


def list_submissions(workspace: Workspace, task: str) -> List[Dict[str, Any]]:
    """一个任务下的全部提交及其现推状态，按学号排序。"""
    dim_ids = _dim_ids(workspace, task)
    rubrics, broken_rubrics = _load_rubrics(workspace, task, dim_ids)
    fingerprints = {dim_id: rubric_fingerprint(r) for dim_id, r in rubrics.items()}
    names = _submission_names(workspace, task)
    return [
        _describe(workspace, task, name, dim_ids, rubrics, fingerprints, broken_rubrics)
        for name in names
    ]


def _submission_names(workspace: Workspace, task: str) -> List[str]:
    """提交既可能只有材料（还没评），也可能只有产物（材料被清掉了）——两边都要看。"""
    names: set[str] = set()
    for root in (workspace.packages_root / task, workspace.artifacts_root / task):
        if root.exists():
            names.update(p.name for p in root.iterdir() if p.is_dir())
    return sorted(names)


def _dim_ids(workspace: Workspace, task: str) -> List[str]:
    """任务还没建量规目录时返回空：提交照列，只是没有可评的二级指标。"""
    if not workspace.dimension_dir(task).exists():
        return []
    return list_task_dimension_ids(workspace.configs_root, task)


def _load_rubrics(
    workspace: Workspace, task: str, dim_ids: List[str]
) -> "tuple[Dict[str, RubricSnapshot], List[str]]":
    """一次加载全部量规：指纹比对与汇总分都要它，别逐提交重读一遍 yaml。

    坏掉的量规不让整张列表打不开（教师正是要进来修它），但**也不静默**：
    记一条日志，并把 dim_id 一路带到响应里，界面据此在配置面标红。"""
    loaded: Dict[str, RubricSnapshot] = {}
    broken: List[str] = []
    for dim_id in dim_ids:
        try:
            loaded[dim_id] = load_dimension_rubric(workspace.configs_root, task, dim_id)
        except ConfigCompileError as exc:
            _log.warning("任务 %s 的量规 %s 加载失败，指纹比对与汇总分跳过它：%s", task, dim_id, exc)
            broken.append(dim_id)
    return loaded, broken


def _describe(
    workspace: Workspace,
    task: str,
    submission: str,
    dim_ids: List[str],
    rubrics: Dict[str, RubricSnapshot],
    fingerprints: Dict[str, str],
    broken_rubrics: List[str],
) -> Dict[str, Any]:
    package_dir = workspace.package_dir(task, submission)
    has_source = _has_files(package_dir / "source")
    parsed = (package_dir / "package.json").exists()

    evaluated: List[str] = []
    adjudicated = False
    failed_codes = 0
    stale_rubric: List[str] = []
    unreadable: List[str] = []
    dim_scores: List[float] = []
    for dim_id in dim_ids:
        dim_dir = workspace.dim_artifact_dir(task, submission, dim_id)
        feedback = _read_json(dim_dir / "feedback.json", unreadable, dim_id)
        if feedback is None:
            continue
        evaluated.append(dim_id)
        adjudicated = adjudicated or _has_adjudicated(feedback)
        trace = _read_json(dim_dir / "run_trace.json", unreadable, dim_id) or {}
        failed_codes += len(trace.get("failed_codes") or [])
        current = fingerprints.get(dim_id)
        if current and trace.get("rubric_fingerprint") and trace["rubric_fingerprint"] != current:
            stale_rubric.append(dim_id)

    review = _read_json(workspace.review_file(task, submission), unreadable, "review") or {}
    review_dims = review.get("dims") or {}
    for dim_id in evaluated:
        feedback = _read_json(
            workspace.dim_artifact_dir(task, submission, dim_id) / "feedback.json", [], dim_id
        )
        score = _effective_dim_score(feedback, rubrics.get(dim_id), review_dims.get(dim_id))
        if score is not None:
            dim_scores.append(score)
    reviewed_dims = [d for d in (review.get("dims") or {}) if d in evaluated]
    stale_review = _stale_review_dims(workspace, task, submission, review, evaluated)
    status = _main_status(parsed, evaluated, dim_ids, review, reviewed_dims)

    return {
        "submission": submission,
        "status": status,
        # 进度分数：评价中 3/7、审核中 4/7 都从这两个数出
        "evaluated": len(evaluated),
        "reviewed": len(reviewed_dims),
        "total_dims": len(dim_ids),
        "has_source": has_source,
        "parsed": parsed,
        # 列表要能「按分数排序找极端分」（模型出错最常出在两头）。
        # 已含教师改判——展示一个不含改判的分，教师会以为自己白改了。
        "score": round(sum(dim_scores) / len(dim_scores), 2) if dim_scores else None,
        # 异常是叠加标记，不替换主状态
        "flags": {
            "adjudicated": adjudicated,
            "failed_codes": failed_codes,
            "stale_rubric_dims": stale_rubric,
            # 教师的改判失效了（重跑过、分数变了），要重新确认——与量规变了是两回事
            "stale_review_dims": stale_review,
            # 坏掉的量规与读不出来的产物都要说出来，不静默地当成「没有」
            "broken_rubric_dims": broken_rubrics,
            "unreadable_artifacts": sorted(set(unreadable)),
        },
    }


def _effective_dim_score(
    feedback: Optional[Dict[str, Any]],
    rubric: Optional[RubricSnapshot],
    review_entry: Optional[Dict[str, Any]],
) -> Optional[float]:
    """一个二级指标的分：**用引擎的加权函数现算**，并叠上教师改判。

    不读 `feedback.json` 里的 `primary_score`——那是改判之前的数。也绝不在这里
    另写一份加权逻辑：加权是评分策略，属于引擎的知识。"""
    if feedback is None or rubric is None:
        return None
    weights = {str(d["code"]): float(d["weight"]) for d in rubric.dimensions}
    overrides = (review_entry or {}).get("overrides") or {}

    scores: Dict[str, float] = {}
    for code, entry in (feedback.get("dimensions") or {}).items():
        if code not in weights:
            continue  # 量规删掉的观测点：孤儿，不参与计算
        override = overrides.get(code) or {}
        raw = override["score"]["to"] if "score" in override else entry.get("final_score")
        if raw is not None:
            scores[code] = float(raw)
    return aggregate_scores(scores, weights) if scores else None


def _stale_review_dims(
    workspace: Workspace,
    task: str,
    submission: str,
    review: Dict[str, Any],
    evaluated: List[str],
) -> List[str]:
    """哪几个 dim 的教师改判已经失效：存下来的分数指纹与当前产物对不上。

    与 `stale_rubric_dims` 分开：「量规改了，需要重跑」和「重跑过了，分数变了，
    你的改判要重新确认」是教师完全不同的两个动作，列表上要能分别筛。"""
    stale: List[str] = []
    for dim_id, entry in (review.get("dims") or {}).items():
        if dim_id not in evaluated or not entry.get("score_fingerprint"):
            continue
        trace = _read_json(
            workspace.dim_artifact_dir(task, submission, dim_id) / "run_trace.json", [], dim_id
        )
        current = (trace or {}).get("score_fingerprint")
        if current and current != entry["score_fingerprint"]:
            stale.append(dim_id)
    return sorted(stale)


def _main_status(
    parsed: bool,
    evaluated: List[str],
    dim_ids: List[str],
    review: Dict[str, Any],
    reviewed_dims: List[str],
) -> str:
    if review.get("status") == "finalized":
        return FINALIZED
    if not parsed:
        return PENDING_PARSE
    if not evaluated:
        return PARSED
    if len(evaluated) < len(dim_ids):
        return EVALUATING
    if reviewed_dims:
        return REVIEWING
    return PENDING_REVIEW


def _has_files(directory: Path) -> bool:
    return directory.exists() and any(p.is_file() for p in directory.rglob("*"))


def _has_adjudicated(feedback: Dict[str, Any]) -> bool:
    """`source: adjudicated` 是「这条分需要重点复核」的标记（见 CONTEXT.md）。"""
    return any(
        entry.get("source") == "adjudicated"
        for entry in (feedback.get("dimensions") or {}).values()
        if isinstance(entry, dict)
    )


def _read_json(path: Path, unreadable: List[str], label: str) -> Optional[Dict[str, Any]]:
    """半截文件不该让整张列表打不开，但也不能装作它不存在——记一条日志、
    把 label 塞进 `unreadable`，界面照实说「这份产物读不出来」。"""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        _log.warning("产物 %s 不是合法 JSON，按缺失处理：%s", path, exc)
        unreadable.append(label)
        return None
    if not isinstance(data, dict):
        _log.warning("产物 %s 的顶层不是对象，按缺失处理。", path)
        unreadable.append(label)
        return None
    return data
