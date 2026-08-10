"""教师的改判（review）：读写 `artifacts/<task>/<sub>/review.json`。

**`feedback.json` 永远不可变**——它是机器产物。教师的改判旁路落在 review.json 里，
按观测点 `code` 存**带改前值**的覆盖项（分数/评语/证据各自独立，只改评语不动分数是常态）。
`from` 必须留着：它是「模型原判 vs 教师改判」的偏差信号，也是失效提示里最该告诉教师的
那句话（「你当时把它从 3 改成了 4」）。

**只有后端写这个文件。**

失效判定用**逐 dim 的分数层指纹**而非 run_id：run_id 每次重跑必是新 uuid，等价于
「重跑必失效」，教师为调指引重跑一次就让全班审核作废，实际效果是逼得他不敢重跑。

**汇总分永远现算，不落盘**——存了就是第二个真相，迟早和覆盖项对不上。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.config.compiler import list_task_dimension_ids, load_dimension_rubric
from src.contracts.configuration import RubricSnapshot
from src.fingerprints import digest, rubric_fingerprint, score_fingerprint
from src.policies.aggregation import aggregate_scores
from workbench.batch_record import now
from workbench.envelope import ConflictError, NotFoundError
from workbench.paths import Workspace

SCHEMA_VERSION = 1
# 三类覆盖各自独立：只改评语不动分数是常态。
OVERRIDE_FIELDS = ("score", "feedback", "unit_ids")


# ── 读写 ─────────────────────────────────────────────────────────────────────


def read_review(workspace: Workspace, task: str, submission: str) -> Dict[str, Any]:
    path = workspace.review_file(task, submission)
    if not path.exists():
        return {
            "schema_version": SCHEMA_VERSION,
            "task": task,
            "submission": submission,
            "status": "draft",
            "finalized_at": None,
            "dims": {},
            "finalize": None,
        }
    data: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def write_review(workspace: Workspace, task: str, submission: str, review: Dict[str, Any]) -> Path:
    path = workspace.review_file(task, submission)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(review, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def package_fingerprint(workspace: Workspace, task: str, submission: str) -> str:
    """整份数据包的指纹。重新 parse 会让单元编号整体平移，证据覆盖的编号届时
    可能指着别的内容——所以证据覆盖的有效性绑在它身上。"""
    path = workspace.package_dir(task, submission) / "package.json"
    if not path.exists():
        return ""
    return digest(json.loads(path.read_text(encoding="utf-8")))


# ── 现算分数 ─────────────────────────────────────────────────────────────────


def effective_point_scores(
    feedback: Dict[str, Any],
    weights: Dict[str, float],
    overrides: Dict[str, Any],
) -> Dict[str, float]:
    """各观测点的**有效分**：机器判叠上教师改判。

    量规里已经没有的观测点（孤儿）不参与计算——它们的覆盖项保留、标记，但不算分。
    审核详情与提交列表共用这一份，两处对同一份提交必须给出同一个分。"""
    scores: Dict[str, float] = {}
    for code, entry in (feedback.get("dimensions") or {}).items():
        if code not in weights:
            continue
        override = overrides.get(code) or {}
        raw = override["score"]["to"] if "score" in override else entry.get("final_score")
        if raw is not None:
            scores[code] = float(raw)
    return scores


def effective_dim_score(
    feedback: Optional[Dict[str, Any]],
    rubric: Optional[RubricSnapshot],
    overrides: Optional[Dict[str, Any]],
) -> Optional[float]:
    """一个二级指标的分：**用引擎的加权函数现算**，并叠上教师改判。

    不读 `feedback.json` 里的 `primary_score`——那是改判之前的数。也绝不在这里
    另写一份加权逻辑：加权是评分策略，属于引擎的知识。"""
    if feedback is None or rubric is None:
        return None
    weights = point_weights(rubric)
    scores = effective_point_scores(feedback, weights, overrides or {})
    return aggregate_scores(scores, weights) if scores else None


def point_weights(rubric: RubricSnapshot) -> Dict[str, float]:
    return {str(point["code"]): float(point["weight"]) for point in rubric.dimensions}


# ── 保存草稿 ─────────────────────────────────────────────────────────────────


def save_overrides(
    workspace: Workspace,
    task: str,
    submission: str,
    dim: str,
    overrides: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """写一个 dim 的覆盖项。改前值由后端从 `feedback.json` 现取——不信前端送来的
    `from`，那是「模型原判」这条唯一真实反馈信号，不能让界面上的陈旧副本污染它。"""
    artifacts = _dim_artifacts(workspace, task, submission, dim)
    if artifacts["feedback"] is None:
        raise NotFoundError(f"提交 {submission} 的二级指标 {dim} 还没有评价结果，无从改判。")

    machine = artifacts["feedback"].get("dimensions") or {}
    trace = artifacts["trace"] or {}
    stamped: Dict[str, Dict[str, Any]] = {}
    for code, changes in overrides.items():
        original = machine.get(code) or {}
        entry: Dict[str, Any] = {}
        for field in OVERRIDE_FIELDS:
            if field not in changes:
                continue
            entry[field] = {
                "from": original.get(_machine_key(field)),
                "to": changes[field],
                "at": now(),
            }
        if entry:
            stamped[code] = entry

    review = read_review(workspace, task, submission)
    review["dims"] = {
        **review.get("dims", {}),
        dim: {
            "run_id": trace.get("run_id", ""),
            # 失效判定的依据：分数与来源没变就继续有效，哪怕重跑过。
            "score_fingerprint": _current_score_fingerprint(artifacts["feedback"]),
            # **逐 dim 记**，不是提交级的一份：存成一份的话，重新 parse 之后在 dim A
            # 上存一次草稿就会把整份记录重新盖上新指纹，dim B 那些指着旧编号的证据
            # 覆盖会静默地又变「有效」——正是这条契约要防的静默生效。
            "package_fingerprint": package_fingerprint(workspace, task, submission),
            "overrides": stamped,
        },
    }
    # 改过就不再是定稿状态：定稿是对**当时那份**结果的确认。
    review["status"] = "draft"
    review["finalized_at"] = None
    write_review(workspace, task, submission, review)
    return review


def finalize(
    workspace: Workspace, task: str, submission: str, missing_dims: List[str]
) -> Dict[str, Any]:
    """定稿：整份提交一次。残缺可以定稿（不该把教师卡死），但缺什么要显式确认并在案——
    不能让「缺了两项」静默变成一个看不出来的低分。"""
    review = read_review(workspace, task, submission)
    actual_missing = _missing_dims(workspace, task, submission)
    unconfirmed = sorted(set(actual_missing) - set(missing_dims))
    if unconfirmed:
        raise ConflictError(
            f"这份提交还缺 {unconfirmed} 的评价结果，定稿要先确认缺失项。"
        )
    review["status"] = "finalized"
    review["finalized_at"] = now()
    review["finalize"] = {"missing_dims": sorted(actual_missing), "confirmed_at": now()}
    write_review(workspace, task, submission, review)
    return review


def reapply(workspace: Workspace, task: str, submission: str, dim: str) -> Dict[str, Any]:
    """把失效的旧改判重施到当前结果上。

    - **分数与评语**：直接重施，它们不依赖单元编号。
    - **证据覆盖**：只在 `package_fingerprint` 未变时重施。变了（重新 parse 过）一律
      作废并明示——那些编号现在可能指着别的内容（`CONTEXT.md`「编号锚点不能漂移」的推论）。"""
    review = read_review(workspace, task, submission)
    entry = (review.get("dims") or {}).get(dim)
    if entry is None:
        raise NotFoundError(f"提交 {submission} 的 {dim} 上没有可重施的改判。")

    current_package = package_fingerprint(workspace, task, submission)
    package_changed = bool(entry.get("package_fingerprint")) and (
        entry["package_fingerprint"] != current_package
    )

    dropped: List[str] = []
    kept: Dict[str, Dict[str, Any]] = {}
    for code, changes in (entry.get("overrides") or {}).items():
        survivors = {k: v for k, v in changes.items() if not (package_changed and k == "unit_ids")}
        if package_changed and "unit_ids" in changes:
            dropped.append(code)
        if survivors:
            kept[code] = survivors

    artifacts = _dim_artifacts(workspace, task, submission, dim)
    if artifacts["feedback"] is None:
        raise NotFoundError(f"提交 {submission} 的 {dim} 现在没有评价结果，无从重施。")

    review["dims"] = {
        **review["dims"],
        dim: {
            "run_id": (artifacts["trace"] or {}).get("run_id", ""),
            "score_fingerprint": _current_score_fingerprint(artifacts["feedback"]),
            "package_fingerprint": current_package,
            "overrides": kept,
        },
    }
    write_review(workspace, task, submission, review)
    return {"review": review, "dropped_evidence_codes": sorted(dropped)}


# ── 审核视图 ─────────────────────────────────────────────────────────────────


def build_evaluation_view(workspace: Workspace, task: str, submission: str) -> Dict[str, Any]:
    """feedback + rater_chains + run_trace + review 合成一份，含**现算**的二级指标分
    与两种过期标记。

    两种过期的原因**必须分开说**：「量规改了，需要重跑」与「重跑过了，分数变了，
    你的改判要重新确认」是教师完全不同的两个动作。"""
    review = read_review(workspace, task, submission)
    current_package = package_fingerprint(workspace, task, submission)

    dims: Dict[str, Any] = {}
    for dim in list_task_dimension_ids(workspace.configs_root, task):
        artifacts = _dim_artifacts(workspace, task, submission, dim)
        if artifacts["feedback"] is None:
            continue
        dims[dim] = _dim_view(
            workspace, task, dim, artifacts, (review.get("dims") or {}).get(dim), current_package
        )

    return {
        "task": task,
        "submission": submission,
        "status": review.get("status", "draft"),
        "finalized_at": review.get("finalized_at"),
        "finalize": review.get("finalize"),
        "package_fingerprint": current_package,
        "dims": dims,
    }


def _dim_view(
    workspace: Workspace,
    task: str,
    dim: str,
    artifacts: Dict[str, Any],
    saved: Optional[Dict[str, Any]],
    current_package: str,
) -> Dict[str, Any]:
    feedback = artifacts["feedback"]
    trace = artifacts["trace"] or {}

    rubric = load_dimension_rubric(workspace.configs_root, task, dim)
    weights = point_weights(rubric)
    overrides = (saved or {}).get("overrides") or {}

    # 量规删掉的观测点上的覆盖项：保留、标记、**不参与任何计算**。
    # 不静默丢弃——教师当时那条判断是真实发生过的信息。
    orphans = sorted(code for code in overrides if code not in weights)

    effective = effective_point_scores(feedback, weights, overrides)

    saved_fingerprint = (saved or {}).get("score_fingerprint")
    current_fingerprint = _current_score_fingerprint(feedback)

    return {
        "feedback": feedback,
        "rater_chains": artifacts["chains"],
        "run_trace": trace,
        "overrides": overrides,
        "orphan_codes": orphans,
        # 汇总分现算，绝不落盘；有覆盖时界面要标「已含教师改判」
        "score": aggregate_scores(effective, weights) if effective else None,
        "has_overrides": bool(overrides),
        # 两种过期，原因分开说
        "stale_rubric": bool(trace.get("rubric_fingerprint"))
        and trace["rubric_fingerprint"] != rubric_fingerprint(rubric),
        "stale_scores": bool(saved_fingerprint) and saved_fingerprint != current_fingerprint,
        # 证据覆盖在重新 parse 之后一律作废，界面必须明说
        # （不静默生效，也不静默丢弃）。逐 dim 判，因为指纹是逐 dim 记的。
        "evidence_overrides_valid": (not (saved or {}).get("package_fingerprint"))
        or (saved or {})["package_fingerprint"] == current_package,
    }


# ── 内部 ─────────────────────────────────────────────────────────────────────


def _machine_key(field: str) -> str:
    """覆盖项的字段名 → `feedback.json` 里对应的键（分数那一个不同名）。"""
    return "final_score" if field == "score" else field


def _current_score_fingerprint(feedback: Dict[str, Any]) -> str:
    return score_fingerprint(
        {
            code: (int(entry["final_score"]), str(entry.get("source", "")))
            for code, entry in (feedback.get("dimensions") or {}).items()
        }
    )


def _dim_artifacts(
    workspace: Workspace, task: str, submission: str, dim: str
) -> Dict[str, Any]:
    dim_dir = workspace.dim_artifact_dir(task, submission, dim)
    return {
        "feedback": read_json(dim_dir / "feedback.json"),
        "chains": read_json(dim_dir / "rater_chains.json"),
        "trace": read_json(dim_dir / "run_trace.json"),
    }


def _missing_dims(workspace: Workspace, task: str, submission: str) -> List[str]:
    return [
        dim
        for dim in list_task_dimension_ids(workspace.configs_root, task)
        if not (workspace.dim_artifact_dir(task, submission, dim) / "feedback.json").exists()
    ]


def read_json(path: Path) -> Optional[Dict[str, Any]]:
    """读一份 JSON 产物。不存在返回 None；**读不出来就抛** `ValueError`
    （`JSONDecodeError` 也是 `ValueError`），由调用方决定是让它冒上去还是
    当成缺失并记账——提交列表走后者（`submissions._read_json`）。"""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"产物 {path} 的顶层不是对象。")
    return data
