"""
产物落盘：三层目录 `artifacts/{task}/{submission}/{dim}/`。

`feedback.json`、`rater_chains.json` 与 `run_trace.json` 落在 dim 层，每个二级指标
一份。纯 IO，无 LLM、无业务逻辑——内容组装在 agents/feedback.py 与 engine.py，本模块
只管写盘。所有写盘均走「同目录临时文件 + `os.replace`」原子替换，避免进程中断或并发
读时看到半截 JSON。

`package.json` **不在这里**：它是评价的输入，住在 `packages/{task}/{submission}/`。
往 artifacts/ 里再存一份运行时副本，只会让同一份包评 N 次就多出 N 份一模一样的文件。
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

from pydantic import BaseModel

from src.contracts.errors import EvaluationError
from src.contracts.evaluation import DimEvaluation, EvaluationResult
from src.contracts.reports import FeedbackReport, RaterChainsReport
from src.contracts.trace import RunTrace


def _write_json(path: Path, payload: BaseModel) -> Path:
    """将模型序列化为 JSON 并以同目录临时文件 + `os.replace` 原子落盘。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload.model_dump(mode="json"), indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def _segment(value: str) -> str:
    if not value or value in {".", ".."} or any(c in value for c in ("/", "\\", "\x00")):
        raise EvaluationError("离线产物标识必须是非空的单个目录名，不能包含路径分隔符或父目录引用")
    return value


def submission_dir(base_dir: Path, task: str, submission: str) -> Path:
    """`artifacts/{task}/{submission}/`——该 submission 下各 dim 产物目录的父级。"""
    return Path(base_dir) / _segment(task) / _segment(submission)


def dim_dir(base_dir: Path, task: str, submission: str, dim: str) -> Path:
    """`artifacts/{task}/{submission}/{dim}/`——单次二级指标评价的产物目录。"""
    return submission_dir(base_dir, task, submission) / _segment(dim)


class ArtifactSink:
    """产物落盘器：显式接收 `task` 与 `submission`，把评价结果原子写入三层目录。"""

    def __init__(self, base_dir: Path | str) -> None:
        self._base_dir = Path(base_dir)

    @property
    def base_dir(self) -> Path:
        """产物根目录。"""
        return self._base_dir

    def dim_dir(self, *, task: str, submission: str, dim: str) -> Path:
        """返回 `{base_dir}/{task}/{submission}/{dim}` 路径。"""
        return dim_dir(self._base_dir, task, submission, dim)

    def write_dim(
        self,
        evaluation: DimEvaluation,
        *,
        task: str,
        submission: str,
    ) -> Path:
        """将一个二级指标的三份产物原子写入 dim 层目录，返回该目录路径。"""
        target = self.dim_dir(task=task, submission=submission, dim=evaluation.dim_id)
        _write_json(target / "feedback.json", evaluation.feedback_report)
        _write_json(target / "rater_chains.json", evaluation.rater_chains_report)
        _write_json(target / "run_trace.json", evaluation.run_trace)
        return target

    def write_result(
        self,
        result: EvaluationResult,
        *,
        task: str,
        submission: str,
    ) -> list[Path]:
        """将整次 `EvaluationResult` 下的全部二级指标投影为离线三文件并原子落盘。"""
        paths = [
            self.write_dim(evaluation, task=task, submission=submission)
            for evaluation in result.to_dim_evaluations().values()
        ]
        _write_json(
            submission_dir(self._base_dir, task, submission) / "evaluation_result.json", result
        )
        return paths


def write_feedback_artifact(
    base_dir: Path, task: str, submission: str, dim: str, feedback_report: FeedbackReport
) -> Path:
    """写 feedback.json 到 dim 层。"""
    return _write_json(dim_dir(base_dir, task, submission, dim) / "feedback.json", feedback_report)


def write_rater_chains_artifact(
    base_dir: Path, task: str, submission: str, dim: str, rater_chains_report: RaterChainsReport
) -> Path:
    """写 rater_chains.json 到 dim 层。"""
    return _write_json(
        dim_dir(base_dir, task, submission, dim) / "rater_chains.json", rater_chains_report
    )


def write_run_trace_artifact(
    base_dir: Path, task: str, submission: str, dim: str, run_trace: RunTrace
) -> Path:
    """写 run_trace.json 到 dim 层（仅成本/性能，不含决策）。"""
    return _write_json(dim_dir(base_dir, task, submission, dim) / "run_trace.json", run_trace)
