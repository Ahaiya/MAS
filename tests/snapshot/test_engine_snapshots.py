"""产物与 prompt 的快照：所有【内部】重构提交都必须让这些快照逐字节不变。

用脚本化模型跑一遍固定的量规和数据包，覆盖一致、分差仲裁、同向漂移仲裁、单个观测点
失败和整个 dim 失败五种情形。产物里只有 `run_id` 和耗时（`ms`、`total_ms`）每次都会变，
比较前替换成占位符，其余内容按落盘的原始文本比较。

快照有意更新时运行 `uv run pytest tests/snapshot --snapshot-update`，并在提交说明里写明影响。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from syrupy.assertion import SnapshotAssertion
from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode

from src.contracts.package import DataPackage
from src.engine import Engine
from tests.support.fake_llm import CallLog, LLMCall, scripted_models
from tests.support.responses import overall_response

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = Path(__file__).parent / "fixtures"
_TASK = "snap"
_SUBMISSION = "20250001"

_TOKENS = {"select": 100, "extract": 80, "score": 60, "adjudicate": 120, "feedback": 50}

_EXCLUDED = {"rater_1": [4, 6], "rater_2": [1, 5, 6]}
_EVIDENCE = {"rater_1": [2, 3], "rater_2": [3, 4]}
_SUPPORTING = {"rater_1": [2], "rater_2": [3, 4]}
_SCORES = {
    "D1-1": (3, 3),  # 一致
    "D1-2": (1, 4),  # 分差 3，触发仲裁
    "D1-3": (2, 3),  # 分差 1，和 D1-4 同向，触发漂移仲裁
    "D1-4": (3, 4),
    "D1-5": (2, 2),  # rater_1 取证越界，失败
    "D2-1": (3, 3),  # rater_1 评分越界，d2 全部失败
}
_ADJUDICATED = {"D1-2": (3, [3]), "D1-3": (2, [2, 3]), "D1-4": (4, [4, 6])}


def _respond(call: LLMCall) -> dict[str, Any] | str:
    if call.stage == "overall_feedback":
        return overall_response(call)
    assert call.point_id is not None
    if call.stage == "feedback":
        return {"feedback": f"  {call.point_id} 的反馈：证据扎实，继续保持。\n"}
    if call.stage == "adjudicate":
        score, unit_ids = _ADJUDICATED[call.point_id]
        return {
            "assessment_status": "scored",
            "evidence_gap": None,
            "proposed_score": score,
            "supporting_unit_ids": unit_ids,
            "rationale": f"仲裁认为 {call.point_id} 应得 {score} 分",
        }
    assert call.rater in ("rater_1", "rater_2")
    rater = call.rater
    if call.stage == "select":
        return {"excluded_unit_ids": _EXCLUDED[rater]}
    if call.stage == "extract":
        evidence = [6] if (rater, call.point_id) == ("rater_1", "D1-5") else _EVIDENCE[rater]
        return {"evidence_unit_ids": evidence}
    if call.stage == "score":
        score = _SCORES[call.point_id][0 if rater == "rater_1" else 1]
        supporting = [5] if (rater, call.point_id) == ("rater_1", "D2-1") else _SUPPORTING[rater]
        return {
            "assessment_status": "scored",
            "evidence_gap": None,
            "proposed_score": score,
            "supporting_unit_ids": supporting,
            "rationale": f"{rater} 认为 {call.point_id} 得 {score} 分",
        }
    raise AssertionError(f"未预期的阶段：{call.stage}")


class _JSONText(SingleFileSnapshotExtension):
    _write_mode = WriteMode.TEXT
    file_extension = "json"


class _PlainText(SingleFileSnapshotExtension):
    _write_mode = WriteMode.TEXT
    file_extension = "txt"


_VOLATILE = [
    (re.compile(r'"request_id": "req-[0-9a-f]{12}"'), '"request_id": "<request_id>"'),
    (re.compile(r'"run_id": "run-[0-9a-f]{12}"'), '"run_id": "<run_id>"'),
    (re.compile(r'"(total_ms|ms)": [0-9.eE+-]+'), r'"\1": "<ms>"'),
]


def _normalize(text: str) -> str:
    for pattern, placeholder in _VOLATILE:
        text = pattern.sub(placeholder, text)
    return text


@pytest.fixture
def evaluated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, CallLog]:
    """在临时目录里搭好配置并评完全部 dim，返回产物目录和调用记录。

    切到临时目录再用相对路径 `configs` 构造引擎，`run_trace.configs_ref` 才是确定值。
    """
    configs = tmp_path / "configs"
    shutil.copytree(_FIXTURES / "configs", configs)
    shutil.copytree(_REPO_ROOT / "configs" / "prompts", configs / "prompts")
    package_json = (_FIXTURES / "packages" / "package.json").read_text(encoding="utf-8")
    package = DataPackage.model_validate_json(package_json)
    (configs / "model_config.yaml").write_text("runtime:\n  select_skip_tokens: 0\n")
    monkeypatch.chdir(tmp_path)

    log = CallLog()
    engine = Engine.from_configs(
        "configs",
        _TASK,
        models=scripted_models(_respond, log, tokens=_TOKENS),
        output_dir="artifacts",
    )
    engine.evaluate(package)
    return tmp_path / "artifacts" / _TASK / _SUBMISSION, log


@pytest.mark.parametrize("dim", ["D1", "D2"])
@pytest.mark.parametrize("artifact", ["feedback", "rater_chains", "run_trace"])
def test_artifact_matches_snapshot(
    evaluated: tuple[Path, CallLog], snapshot: SnapshotAssertion, dim: str, artifact: str
) -> None:
    submission_dir, _ = evaluated
    text = (submission_dir / dim / f"{artifact}.json").read_text(encoding="utf-8")

    assert _normalize(text) == snapshot.use_extension(_JSONText)


@pytest.mark.parametrize(
    ("stage", "rater"),
    [
        ("select", "rater_1"),
        ("extract", "rater_1"),
        ("score", "rater_1"),
        ("adjudicate", "rater_3"),
        ("feedback", None),
    ],
)
def test_prompt_matches_snapshot(
    evaluated: tuple[Path, CallLog], snapshot: SnapshotAssertion, stage: str, rater: str | None
) -> None:
    """D1-2 走完全部五个阶段，取它的 prompt 做快照。"""
    _, log = evaluated
    prompts = log.prompts(stage=stage, point_id="D1-2", rater=rater)

    assert len(prompts) == 1
    record = next(
        r
        for r in log.records
        if r.call.stage == stage and r.call.point_id == "D1-2" and r.call.rater == rater
    )
    assert "\n\n".join(
        f"{role}:\n{text}" for role, text in record.call.messages
    ) == snapshot.use_extension(_PlainText)


def test_request_artifact_snapshot(
    evaluated: tuple[Path, CallLog], snapshot: SnapshotAssertion
) -> None:
    directory, _ = evaluated
    assert _normalize((directory / "evaluation_result.json").read_text()) == snapshot.use_extension(
        _JSONText
    )


def test_overall_prompt_snapshot(
    evaluated: tuple[Path, CallLog], snapshot: SnapshotAssertion
) -> None:
    _, log = evaluated
    records = [r for r in log.records if r.call.stage == "overall_feedback"]
    assert len(records) == 1
    assert "\n\n".join(
        f"{role}:\n{text}" for role, text in records[0].call.messages
    ) == snapshot.use_extension(_PlainText)


def test_bound_tools_snapshot(evaluated: tuple[Path, CallLog], snapshot: SnapshotAssertion) -> None:
    _, log = evaluated
    assert set(log.tool_schemas) == {
        "ExcludedUnits",
        "EvidenceUnits",
        "RaterScore",
        "AdjudicatedScore",
        "PointFeedbackOutput",
        "OverallFeedbackOutput",
    }
    assert json.dumps(
        log.tool_schemas, ensure_ascii=False, sort_keys=True, indent=2
    ) == snapshot.use_extension(_JSONText)
