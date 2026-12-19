"""异步路径端到端验证：arun / ainvoke / abatch 覆盖整条评价流水线。"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from src.agents import reconcile
from src.agents.reconcile import AdjudicatorRuntime, ReconcileInput
from src.config.compiler import load_adjudication_policy, load_rubric, load_stage_prompt
from src.contracts.configuration import Guidance
from src.contracts.errors import DeadlineExceededError, ErrorCode, EvaluationCancelledError
from src.contracts.evaluation import EvaluationRequest
from src.contracts.hooks import CancelToken, EvaluationHooks, StageEvent
from src.contracts.package import DataPackage, Unit
from src.contracts.scoring import PointScore, RaterChainResult, ScoreSource
from src.engine import Engine
from tests.support.fake_llm import CallLog, LLMCall, scripted_models
from tests.support.responses import overall_response

_PROMPT_NAMES = [
    "select.yaml",
    "extraction.yaml",
    "scoring.yaml",
    "adjudication.yaml",
    "feedback.yaml",
    "overall_feedback.yaml",
]
_DESCRIPTORS = "{1: 一档, 2: 二档, 3: 三档, 4: 四档, 5: 五档}"


def _setup_configs(tmp_path: Path, dims: list[tuple[str, list[str]]]) -> Path:
    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)
    for name in _PROMPT_NAMES:
        shutil.copy(f"configs/prompts/{name}", root / "prompts" / name)
    shutil.copy("configs/adjudication.yaml", root / "adjudication.yaml")

    dim_blocks: list[str] = []
    for dim_id, point_ids in dims:
        w = 1 / len(point_ids)
        points_yaml = "\n".join(
            f'          - {{id: "{pid}", name: "sub {pid}", weight: {w}, '
            f"descriptors: {_DESCRIPTORS}}}"
            for pid in point_ids
        )
        dim_blocks.append(
            f'      - id: "{dim_id}"\n'
            f'        name: "test {dim_id}"\n'
            f'        description: "desc"\n'
            f"        points:\n{points_yaml}"
        )
    (task_dir / "rubric.yaml").write_text(
        'id: "async-rubric"\nname: "异步测试量规"\n'
        "scale:\n  min: 1\n  max: 5\n  levels: {1: 一, 2: 二, 3: 三, 4: 四, 5: 五}\n"
        'domains:\n  - id: "D"\n    name: "测试域"\n    dims:\n' + "\n".join(dim_blocks) + "\n",
        encoding="utf-8",
    )
    return root


def _package(sub: str = "s1") -> DataPackage:
    units = [
        Unit(id=i, markdown=f"text {i}", type="text", source_file="a.md", page=0) for i in range(5)
    ]
    return DataPackage(package_id=f"testtask/{sub}", units=units, provenance={})


def test_async_arun_matches_sync_run_across_all_scenarios(tmp_path: Path) -> None:
    """同一请求分别走 run() 与 arun()：一致、仲裁、单点失败、反馈失败、全失败结果一致。"""
    configs = _setup_configs(
        tmp_path,
        [
            ("D1", ["D1-1", "D1-2", "D1-3", "D1-4", "D1-5"]),
            ("D2", ["D2-1"]),
            ("D3", ["D3-1"]),
        ],
    )
    rubric = load_rubric(configs, "testtask")
    request = EvaluationRequest(
        request_id="req-async-parity",
        subject_id="student-async-001",
        package=_package(),
        rubric=rubric,
        guidance=Guidance(overall="异步一致性测试"),
    )

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            if call.point_id == "D1-4" and call.rater == "rater_1":
                return RuntimeError("rate failed on D1-4")
            if call.point_id == "D2-1":
                return RuntimeError("all rate failed on D2")
            return {"evidence_unit_ids": [0, 1]}
        if call.stage == "score":
            # D1-1 一致；D1-2 触发仲裁成功；D1-3 触发仲裁失败；D1-5 一致但反馈失败；D3-1 仲裁全失败
            if call.point_id in ("D1-2", "D1-3", "D3-1"):
                score = 1 if call.rater == "rater_1" else 5
            else:
                score = 4
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": score,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "adjudicate":
            if call.point_id in ("D1-3", "D3-1"):
                return RuntimeError(f"adj failed on {call.point_id}")
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [2],
                "rationale": "adj",
            }
        if call.stage == "feedback":
            if call.point_id == "D1-5":
                return RuntimeError("feedback failed on D1-5")
            return {"feedback": f"{call.point_id} 反馈"}
        raise AssertionError(call.stage)

    sync_engine = Engine.from_configs(configs, models=scripted_models(respond, CallLog()))
    async_engine = Engine.from_configs(configs, models=scripted_models(respond, CallLog()))

    sync_res = sync_engine.run(request)
    async_res = asyncio.run(async_engine.arun(request))

    assert sync_res.request_id == async_res.request_id == "req-async-parity"
    assert sync_res.subject_id == async_res.subject_id == "student-async-001"
    assert sync_res.package_id == async_res.package_id
    assert sync_res.rubric_id == async_res.rubric_id
    assert sync_res.status == async_res.status == "partial"
    assert sync_res.meta == async_res.meta
    assert list(sync_res.dims) == list(async_res.dims) == ["D1", "D2", "D3"]

    for dim_id in ("D1", "D2", "D3"):
        s_dim = sync_res.dims[dim_id]
        a_dim = async_res.dims[dim_id]
        assert a_dim.status == s_dim.status
        assert a_dim.score == s_dim.score
        assert a_dim.points == s_dim.points
        assert a_dim.failed_points == s_dim.failed_points
        assert a_dim.fingerprints == s_dim.fingerprints
        assert a_dim.audit == s_dim.audit

    # 抽检关键断言：D1-3 仲裁失败隔离、D1-4 单链由 rater_3 补位复核、
    # D1-5 反馈失败保留分、D2/D3 全失败返回 score=None
    d1 = async_res.dims["D1"]
    assert {f.point_id for f in d1.failed_points} == {"D1-3"}
    assert d1.points["D1-4"].score == 3
    assert d1.points["D1-4"].source == "adjudicated"
    assert [c.rater_id for c in d1.audit.rater_chains if c.point_id == "D1-4"] == ["rater_2"]
    assert d1.points["D1-5"].score == 4
    assert d1.points["D1-5"].feedback is None
    assert d1.points["D1-5"].feedback_error is not None
    assert async_res.dims["D2"].score is None
    assert async_res.dims["D3"].score is None


def test_async_full_parallelism_and_shared_global_gate(tmp_path: Path) -> None:
    """异步路径上全阶段并行（~5 轮），且多个并发 arun 请求共享全局并发闸门上限。"""
    configs = _setup_configs(tmp_path, [("D1", ["D1-1", "D1-2", "D1-3"])])
    rubric = load_rubric(configs, "testtask")

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 1 if call.rater == "rater_1" else 5,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "adjudicate":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "adj",
            }
        return {"feedback": "反馈"}

    # 1. 单请求全并行：3 点 × 2 评委 = 6 并发，约 5 轮完成
    log_fast = CallLog()
    fast_engine = Engine.from_configs(
        configs, models=scripted_models(respond, log_fast, delay_seconds=0.05), max_workers=8
    )

    started = time.perf_counter()
    res = asyncio.run(
        fast_engine.arun(EvaluationRequest(subject_id="s1", package=_package(), rubric=rubric))
    )
    elapsed = time.perf_counter() - started

    assert len(res.dims["D1"].audit.adjudicated_points) == 3
    assert log_fast.max_in_flight == 6
    assert elapsed < 0.6

    # 2. 多并发请求共享全局并发闸门（max_workers=2）
    log_gated = CallLog()
    gated_engine = Engine.from_configs(
        configs, models=scripted_models(respond, log_gated, delay_seconds=0.02), max_workers=2
    )

    async def _run_three() -> list[int]:
        results = await asyncio.gather(
            *(
                gated_engine.arun(
                    EvaluationRequest(subject_id=f"s{i}", package=_package(f"s{i}"), rubric=rubric)
                )
                for i in range(3)
            )
        )
        return [len(r.dims["D1"].points) for r in results]

    counts = asyncio.run(_run_three())
    assert counts == [3, 3, 3]
    assert log_gated.max_in_flight == 2


def test_async_hooks_cancel_token_and_deadline_interrupt_in_flight_call(tmp_path: Path) -> None:
    """异步路径支持 EvaluationHooks、CancelToken 以及能在调用中途准时打断的截止时间。"""
    configs = _setup_configs(tmp_path, [("D1", ["D1-1"])])
    rubric = load_rubric(configs, "testtask")
    req = EvaluationRequest(subject_id="s1", package=_package(), rubric=rubric, dims=["D1"])

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    # 1. Hooks
    dim_events: list[str] = []
    stage_ends: list[StageEvent] = []
    hooks = EvaluationHooks(
        on_dim_start=lambda d: dim_events.append(f"start:{d}"),
        on_dim_end=lambda ev: dim_events.append(f"end:{ev.dim_id}"),
        on_stage_end=stage_ends.append,
    )
    engine = Engine.from_configs(configs, models=scripted_models(respond, CallLog()))
    asyncio.run(engine.arun(req, hooks=hooks))
    assert dim_events == ["start:D1", "end:D1"]
    assert len(stage_ends) == 6

    # 2. CancelToken
    token = CancelToken()
    token.cancel("异步取消")
    with pytest.raises(EvaluationCancelledError, match="异步取消") as exc_cancel:
        asyncio.run(engine.arun(req, cancel_token=token))
    assert exc_cancel.value.code == ErrorCode.CANCELLED

    # 3. 整体截止时间在单次慢调用中途打断（delay=0.5s，timeout=0.06s）
    slow_engine = Engine.from_configs(
        configs, models=scripted_models(respond, CallLog(), delay_seconds=0.5), max_workers=2
    )
    started = time.perf_counter()
    with pytest.raises(DeadlineExceededError) as exc_deadline:
        asyncio.run(slow_engine.arun(req, timeout_seconds=0.06))
    elapsed = time.perf_counter() - started
    assert exc_deadline.value.code == ErrorCode.DEADLINE_EXCEEDED
    assert elapsed < 0.35


def test_areconcile_runs_adjudication_asynchronously(tmp_path: Path) -> None:
    """验证独立的 `areconcile` 异步并行复议接口。"""
    configs = _setup_configs(tmp_path, [("D1", ["D1-1", "D1-2"])])
    rubric = load_rubric(configs, "testtask")
    dim = rubric.get_dim("D1")
    assert dim is not None
    policy = load_adjudication_policy(configs)
    template = load_stage_prompt(configs, "adjudication")

    def _chain(rater: str, pid: str, score: int) -> RaterChainResult:
        return RaterChainResult(
            selection_mode="exclude",
            excluded_unit_ids=[],
            rater_id=rater,
            point_id=pid,
            selected_unit_ids=[0],
            evidence_unit_ids=[0],
            decision=PointScore(
                assessment_status="scored",
                evidence_gap=None,
                proposed_score=score,
                supporting_unit_ids=[0],
                rationale="r",
            ),
        )

    models = scripted_models(
        lambda _c: {
            "assessment_status": "scored",
            "evidence_gap": None,
            "proposed_score": 3,
            "supporting_unit_ids": [0],
            "rationale": "adj",
        },
        CallLog(),
    )
    decisions = asyncio.run(
        reconcile.areconcile(
            ReconcileInput(
                package=_package(),
                chains_a=[_chain("rater_1", "D1-1", 1), _chain("rater_1", "D1-2", 4)],
                chains_b=[_chain("rater_2", "D1-1", 5), _chain("rater_2", "D1-2", 4)],
                dim=dim,
                scale=rubric.scale,
                policy=policy,
            ),
            adjudicator_runtime=AdjudicatorRuntime(model=models["rater_3"], template=template),
        )
    )
    assert [(d.point_id, d.source, d.final_score) for d in decisions] == [
        ("D1-1", ScoreSource.ADJUDICATED, 3),
        ("D1-2", ScoreSource.CONSENSUS, 4),
    ]


def test_arun_executes_multiple_dims_concurrently_within_global_gate(tmp_path: Path) -> None:
    """多二级指标在异步 arun 中跨指标并发执行，共享全局并发闸门并保留量规顺序。"""
    configs = _setup_configs(tmp_path, [("D1", ["D1-1"]), ("D2", ["D2-1"])])
    rubric = load_rubric(configs, "testtask")

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    log = CallLog()
    engine = Engine.from_configs(
        configs,
        models=scripted_models(respond, log, delay_seconds=0.06),
        max_workers=4,
    )
    req = EvaluationRequest(subject_id="s1", package=_package(), rubric=rubric)
    result = asyncio.run(engine.arun(req))

    assert result.status == "completed"
    assert list(result.dims) == ["D1", "D2"]
    assert 3 <= log.max_in_flight <= 4


def test_arun_cancels_parallel_dims_cleanly(tmp_path: Path) -> None:
    """异步多二级指标并行时触发截止时间应取消其余指标任务并抛出 DeadlineExceededError。"""
    configs = _setup_configs(tmp_path, [("D1", ["D1-1"]), ("D2", ["D2-1"])])
    rubric = load_rubric(configs, "testtask")

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs,
        models=scripted_models(respond, CallLog(), delay_seconds=0.4),
        max_workers=4,
    )
    req = EvaluationRequest(subject_id="s1", package=_package(), rubric=rubric)
    started = time.perf_counter()
    with pytest.raises(DeadlineExceededError) as exc_info:
        asyncio.run(engine.arun(req, timeout_seconds=0.06))
    assert exc_info.value.code == ErrorCode.DEADLINE_EXCEEDED
    assert time.perf_counter() - started < 0.35
