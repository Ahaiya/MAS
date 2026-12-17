"""性能基准：用带固定延迟的脚本化模型跑一个二级指标，统计墙钟时间和最大同时调用数。

运行：

    uv run python -m tests.bench.bench_engine            # 默认场景，每次调用延迟 0.1 秒
    uv run python -m tests.bench.bench_engine --delay 0.2 --timeline /tmp/timeline.json

「等效轮数」= 墙钟时间 / 单次调用延迟，即关键路径上串行了多少轮 LLM 调用，
同时验证最大同时调用数不超过 `runtime.max_workers` 全局上限。
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.contracts.package import DataPackage, Unit
from src.engine import Engine
from tests.support.fake_llm import CallLog, LLMCall, scripted_models
from tests.support.responses import overall_response

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TASK = "bench"
_DIM = "B1"


@dataclass(frozen=True)
class Scenario:
    """一个基准场景：k 个观测点，其中前 a 个触发仲裁。"""

    points: int
    adjudications: int
    max_workers: int


@dataclass(frozen=True)
class BenchResult:
    scenario: Scenario
    delay: float
    wall_seconds: float
    calls: int
    calls_by_stage: dict[str, int]
    max_in_flight: int
    log: CallLog

    @property
    def rounds(self) -> float:
        return self.wall_seconds / self.delay if self.delay else float("nan")


def _codes(points: int) -> list[str]:
    return [f"B1-{i + 1}" for i in range(points)]


def _write_configs(root: Path, scenario: Scenario) -> None:
    shutil.copytree(_REPO_ROOT / "configs" / "prompts", root / "prompts")
    (root / "adjudication.yaml").write_text("mode: any_disagreement\n", encoding="utf-8")
    (root / "model_config.yaml").write_text(
        f"runtime:\n  max_workers: {scenario.max_workers}\n", encoding="utf-8"
    )
    weight = 1 / scenario.points
    points = "\n".join(
        f'          - {{id: "{code}", name: "观测点 {code}", weight: {weight}, '
        "descriptors: {4: 四档, 3: 三档, 2: 二档, 1: 一档}}"
        for code in _codes(scenario.points)
    )
    task_dir = root / "tasks" / _TASK
    task_dir.mkdir(parents=True)
    (task_dir / "rubric.yaml").write_text(
        'id: "bench-rubric"\nname: "基准"\n'
        "scale:\n  min: 1\n  max: 4\n  levels: {4: 优秀, 3: 良好, 2: 合格, 1: 待改进}\n"
        "domains:\n  - id: B\n    name: 基准域\n    dims:\n"
        f'      - id: "{_DIM}"\n        name: "基准"\n        description: "基准用"\n'
        f"        points:\n{points}\n",
        encoding="utf-8",
    )


def _responder(adjudicated: set[str]) -> Any:
    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0, 1]}
        if call.stage == "score":
            # 触发仲裁的观测点两位评委分差 3，其余完全一致。
            disagree = call.point_id in adjudicated
            score = (1 if call.rater == "rater_1" else 4) if disagree else 3
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": score,
                "supporting_unit_ids": [0],
                "rationale": "基准",
            }
        if call.stage == "adjudicate":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "基准",
            }
        return "基准反馈"

    return respond


def _package() -> DataPackage:
    units = [
        Unit(id=i, markdown=f"第 {i} 段", type="text", source_file="bench.md", page=0)
        for i in range(5)
    ]
    return DataPackage(package_id=f"{_TASK}/s1", units=units, provenance={})


def run_scenario(scenario: Scenario, *, delay: float) -> BenchResult:
    """跑一个场景并返回统计结果。"""
    adjudicated = set(_codes(scenario.points)[: scenario.adjudications])
    with tempfile.TemporaryDirectory() as tmp:
        configs = Path(tmp) / "configs"
        _write_configs(configs, scenario)
        log = CallLog()
        engine = Engine.from_configs(
            configs,
            _TASK,
            models=scripted_models(_responder(adjudicated), log, delay_seconds=delay),
            output_dir=Path(tmp) / "artifacts",
        )
        started = time.perf_counter()
        engine.evaluate(_package(), dim=_DIM)
        wall = time.perf_counter() - started
    return BenchResult(
        scenario=scenario,
        delay=delay,
        wall_seconds=wall,
        calls=len(log.records),
        calls_by_stage=dict(Counter(r.call.stage for r in log.records)),
        max_in_flight=log.max_in_flight,
        log=log,
    )


DEFAULT_SCENARIOS = (
    Scenario(points=3, adjudications=0, max_workers=8),
    Scenario(points=3, adjudications=1, max_workers=8),
    Scenario(points=6, adjudications=2, max_workers=8),
    Scenario(points=3, adjudications=1, max_workers=1),
)


def render_table(results: list[BenchResult]) -> str:
    """把结果渲染成 Markdown 表格。"""
    lines = [
        "| 观测点 k | 仲裁 a | max_workers | 调用数 | 墙钟 (s) | 等效轮数 | 最大同时调用 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        s = r.scenario
        lines.append(
            f"| {s.points} | {s.adjudications} | {s.max_workers} | {r.calls} "
            f"| {r.wall_seconds:.2f} | {r.rounds:.1f} | {r.max_in_flight} |"
        )
    return "\n".join(lines)


def _timeline(results: list[BenchResult]) -> list[dict[str, Any]]:
    return [
        {
            "scenario": vars(r.scenario),
            "calls": [
                {
                    "role": rec.role,
                    "stage": rec.call.stage,
                    "rater": rec.call.rater,
                    "point_id": rec.call.point_id,
                    "start_ms": round(rec.start * 1000, 1),
                    "end_ms": round(rec.end * 1000, 1),
                }
                for rec in sorted(r.log.records, key=lambda rec: rec.start)
            ],
        }
        for r in results
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--delay", type=float, default=0.1, help="每次调用的延迟（秒）")
    parser.add_argument("--timeline", type=Path, help="把每次调用的时间线写成 JSON")
    args = parser.parse_args()

    results = [run_scenario(s, delay=args.delay) for s in DEFAULT_SCENARIOS]
    print(f"单次调用延迟 {args.delay}s\n")
    print(render_table(results))
    if args.timeline:
        args.timeline.write_text(
            json.dumps(_timeline(results), ensure_ascii=False, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
