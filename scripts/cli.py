#!/usr/bin/env python3
"""MAS 命令行入口——单文件 CLI

用法：
  python scripts/cli.py eval --task experiment --submission 2025213223 --dim A1
                                                                 # 评单个二级指标
  python scripts/cli.py eval --task experiment --submission 2025213223
                                                                 # 评该任务下全部二级指标
  python scripts/cli.py config validate --task experiment
                                                                 # 校验配置能否加载
  python scripts/cli.py prompt --task experiment --submission 2025213223 --dim D1
                                                                 # 回看那次运行发给模型的 prompt

"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from pydantic import ValidationError

from src.agents.overall_feedback import OverallFeedbackInput, build_overall_feedback_prompt
from src.agents.prompt_builders import (
    PromptTarget,
    build_adjudication_prompt,
    build_feedback_prompt,
)
from src.agents.rater import RaterInput, RaterTemplates, render_rater_prompts
from src.artifacts import ArtifactSink, dim_dir, submission_dir
from src.config.compiler import (
    PROMPT_STAGES,
    load_adjudication_policy,
    load_rubric,
    load_stage_prompt,
    load_task_guidance,
)
from src.contracts.errors import MasError
from src.contracts.evaluation import EvaluationRequest, EvaluationResult
from src.contracts.package import DataPackage
from src.contracts.reports import RaterChainsReport
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.engine import DimEvaluation, Engine
from src.engine_config import load_model_config

_DEFAULT_CONFIGS_ROOT = _PROJECT_ROOT / "configs"
_DEFAULT_OUTPUT_DIR = _PROJECT_ROOT / "artifacts"
# 数据包是评价的**输入**，与 artifacts/（觉得不对就整个删掉重跑的产出）分开放。
_DEFAULT_PACKAGES_ROOT = _PROJECT_ROOT / "packages"

app = typer.Typer(name="mas", help="MAS 评价引擎命令行入口。", add_completion=False)
config_app = typer.Typer(name="config", help="配置校验工具。", add_completion=False)
app.add_typer(config_app, name="config")


def _exit_with_error(message: str) -> typer.Exit:
    """打印错误到 stderr，返回给调用方 raise 的 Exit(1)。"""
    typer.echo(f"ERROR: {message}", err=True)
    return typer.Exit(code=1)


def _available_tasks(configs_root: Path) -> list[str]:
    """列出 `{configs_root}/tasks/` 下的任务 id（含 rubric.yaml 的目录才算）。"""
    tasks_dir = configs_root / "tasks"
    if not tasks_dir.is_dir():
        return []
    return sorted(p.name for p in tasks_dir.iterdir() if (p / "rubric.yaml").is_file())


def _require_task(configs_root: Path, task: str | None) -> str:
    """任务必须显式指定——没有默认值，也不沿用任何配置文件里的值。"""
    if not configs_root.is_dir():
        raise _exit_with_error(f"配置目录不存在：{configs_root}")

    available = _available_tasks(configs_root)
    if task is None:
        hint = "、".join(available) if available else "（该目录下没有任何任务）"
        raise _exit_with_error(f"必须用 --task 指定任务。可选：{hint}")
    if task not in available:
        hint = "、".join(available) if available else "（该目录下没有任何任务）"
        raise _exit_with_error(f"任务 '{task}' 不存在于 {configs_root / 'tasks'}。可选：{hint}")
    return task


# ── eval ─────────────────────────────────────────────────────────────────────


def _render_summary(results: dict[str, DimEvaluation]) -> str:
    """把 evaluate() 的返回渲染成给人看的摘要。

    失败隔离下被跳过的观测点必须一并打印——否则用户会以为所有观测点都评过，
    而实际上 feedback.json 里少了几个观测点。"""
    lines: list[str] = []
    for dim_id in sorted(results):
        evaluation = results[dim_id]
        report = evaluation.feedback_report
        trace = evaluation.run_trace

        # dim_score 为 None = 该二级指标下全部观测点都失败，没评出分；
        # 与"评了、得低分"是两回事，不能印成 0.00。
        dim_score = report.dim_score
        headline = (
            ("全部观测点评价失败" if not report.points else "当前无可评分证据")
            if dim_score is None
            else f"{dim_score:.2f}"
        )
        lines.append(f"[{dim_id}] 二级指标分：{headline}")
        for point_id, entry in sorted(report.points.items()):
            suffix = f"  [反馈失败：{entry.feedback_error}]" if entry.feedback_error else ""
            lines.append(f"  {point_id}: {entry.final_score}  ({entry.source}){suffix}")
        for failed in trace.failed_points:
            lines.append(f"  {failed.point_id}: 评价失败 — {failed.error}")
        lines.append(f"  tokens={trace.total_tokens}  耗时={trace.total_ms / 1000:.1f}s")
    return "\n".join(lines)


def _package_path(packages_root: Path, task: str, submission: str) -> Path:
    """数据包的约定位置：`packages/{task}/{submission}/package.json`。"""
    return Path(packages_root) / task / submission / "package.json"


def _load_package(packages_root: Path, task: str, submission: str) -> DataPackage:
    """按约定去 `packages/{task}/{submission}/package.json` 找包——不做引用解析。"""
    path = _package_path(packages_root, task, submission)
    if not path.exists():
        raise _exit_with_error(f"找不到数据包：{path}。")
    return DataPackage.model_validate_json(path.read_text(encoding="utf-8"))


@app.command("run-request")
def run_request_command(
    request_file: Annotated[Path, typer.Option("--request", exists=True, dir_okay=False)],
    configs: Annotated[Path, typer.Option("--configs")] = _DEFAULT_CONFIGS_ROOT,
    task: Annotated[str | None, typer.Option("--task", help="请求未自带量规时使用的任务。")] = None,
    *,
    output_dir: Annotated[Path, typer.Option("--output-dir")] = _DEFAULT_OUTPUT_DIR,
) -> None:
    """读取完整 v4 请求并评价，保存请求级结果和逐指标产物。"""
    try:
        request = EvaluationRequest.model_validate_json(request_file.read_text(encoding="utf-8"))
        task_id = task or (request.rubric.id if request.rubric else "")
        target = submission_dir(output_dir, task_id, request.subject_id)
        if request.rubric is not None:
            for dim_id in request.rubric.dim_ids():
                dim_dir(output_dir, task_id, request.subject_id, dim_id)
        engine = Engine.from_configs(configs, task)
        result = engine.run(request)
        ArtifactSink(output_dir).write_result(result, task=task_id, submission=request.subject_id)
    except (MasError, ValidationError, OSError) as exc:
        raise _exit_with_error(str(exc)) from exc
    typer.echo(_render_summary(result.to_dim_evaluations()))
    typer.echo(f"请求状态：{result.status}；完整结果：{target / 'evaluation_result.json'}")
    if result.overall_feedback is not None:
        for item in result.overall_feedback.next_steps:
            typer.echo(f"下一步：{item.text}")
    if result.overall_feedback_error:
        typer.echo(f"整体反馈失败：{result.overall_feedback_error}", err=True)
    if result.status != "completed":
        raise typer.Exit(code=1)


@app.command("eval")
def eval_command(
    task: Annotated[
        str | None,
        typer.Option("--task", help="任务 id，对应 configs/tasks/<task>/。"),
    ] = None,
    submission: Annotated[
        str | None,
        typer.Option("--submission", help="提交标识（学号），对应 packages/<task>/<submission>/。"),
    ] = None,
    configs: Annotated[
        Path,
        typer.Option("--configs", help="配置根目录。"),
    ] = _DEFAULT_CONFIGS_ROOT,
    dim: Annotated[
        str | None,
        typer.Option("--dim", help="二级指标原文 id（如 A1）；缺省评该任务下全部二级指标。"),
    ] = None,
    packages: Annotated[
        Path,
        typer.Option("--packages", help="数据包根目录。"),
    ] = _DEFAULT_PACKAGES_ROOT,
    output_dir: Annotated[
        Path,
        typer.Option("--output-dir", help="产物落盘根目录。"),
    ] = _DEFAULT_OUTPUT_DIR,
) -> None:
    """评价一次提交：读数据包 → 双链评价 → 仲裁 → 反馈，产物按 {task}/{submission}/{dim}/ 落盘。"""
    task_id = _require_task(configs, task)
    if not submission:
        raise _exit_with_error("必须用 --submission 指定这次评价的是哪份提交。")
    package = _load_package(packages, task_id, submission)

    try:
        engine = Engine.from_configs(configs, task_id, output_dir=output_dir)
        results = engine.evaluate(package, dim=dim)
    except MasError as exc:
        raise _exit_with_error(f"[{exc.code}] {exc}") from exc

    typer.echo(_render_summary(results))
    typer.echo(f"产物已写入：{output_dir}")

    # 一个分都没评出来时退非零：脚本/CI 才能发现这次"跑完了"其实什么都没产出。
    if all(not r.feedback_report.points for r in results.values()):
        raise _exit_with_error("本次评价没有产出任何观测点分数——见上方各观测点失败原因。")


# ── config validate ──────────────────────────────────────────────────────────


def _validate_configs(configs_root: Path, task_id: str) -> list[str]:
    """按约定路径走一遍全部配置，返回给人看的 OK 行；任何一处解析不了就抛错。

    刻意不建 provider：配置是否自洽与密钥是否就位是两件事，`config validate` 只答
    前一件（含 model_config 的结构），因此没有 .env 也能在 CI 里跑。"""
    lines = [f"OK  task           : {task_id}"]

    policy = load_adjudication_policy(configs_root)
    lines.append(f"OK  adjudication   : {policy.mode}")
    for stage in PROMPT_STAGES:
        load_stage_prompt(configs_root, stage)  # 顺带校验 prompt yaml 的结构
        lines.append(f"OK  prompt         : {stage}")

    rubric = load_rubric(configs_root, task_id)
    load_task_guidance(configs_root, task_id, rubric=rubric)
    lines.append(
        f"OK  rubric         : {rubric.id}（{rubric.name}，"
        f"量表 {rubric.scale.min}–{rubric.scale.max}）"
    )
    for domain in rubric.domains:
        lines.append(f"    {domain.id}  {domain.name}")
        for dim in domain.dims:
            if len(dim.points) == 1 and dim.points[0].implicit:
                summary = "直接评分（隐含观测点）"
            else:
                ids = ", ".join(p.id for p in dim.points)
                summary = f"{len(dim.points)} 个观测点：{ids}"
            lines.append(f"      ├─ {dim.id}  {dim.name}（{summary}）")

    model_config = load_model_config(configs_root / "model_config.yaml")
    for name, entry in sorted(model_config.providers.items()):
        lines.append(
            f"OK  provider       : {name} → {entry.model} @ {entry.api_base}（{entry.client}）"
        )
    runtime = model_config.runtime
    lines.append(
        f"OK  runtime        : max_workers={runtime.max_workers} "
        f"timeout={runtime.timeout_seconds:g}s retries={runtime.max_retries} "
        f"context_budget={runtime.context_budget_tokens} max_units={runtime.max_units}"
    )

    return lines


@config_app.command("validate")
def config_validate(
    task: Annotated[
        str | None,
        typer.Option("--task", help="任务 id，对应 configs/tasks/<task>/。"),
    ] = None,
    configs: Annotated[
        Path,
        typer.Option("--configs", help="配置根目录。"),
    ] = _DEFAULT_CONFIGS_ROOT,
) -> None:
    """校验配置：仲裁策略 / 提示词 / 量规与指引 / model_config 都能加载。"""
    task_id = _require_task(configs, task)

    try:
        lines = _validate_configs(configs, task_id)
    except MasError as exc:
        raise _exit_with_error(f"[{exc.code}] {exc}") from exc

    for line in lines:
        typer.echo(line)
    typer.echo("PASS: 配置校验通过。")


# ── prompt show ──────────────────────────────────────────────────────────────


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise _exit_with_error(f"产物不存在：{path}——先跑一次 `cli.py eval` 再看 prompt。")
    return json.loads(path.read_text(encoding="utf-8"))


def _render_stage_prompts(
    package: DataPackage,
    dim: Dim,
    point: Point,
    *,
    scale: Scale,
    templates: dict[str, ChatPromptTemplate],
    chains: list[RaterChainResult],
    decision: FinalDecision,
    guidance: str,
) -> dict[str, ChatPromptValue]:
    """按流水线顺序渲染五个阶段的 prompt，复用评委链与各阶段同一套构造逻辑。"""
    rater_prompts = render_rater_prompts(
        RaterInput(
            package=package,
            point_id=point.id,
            dim=dim,
            scale=scale,
            guidance=guidance,
        ),
        RaterTemplates(
            select=templates["select"],
            extraction=templates["extraction"],
            scoring=templates["scoring"],
        ),
        chains[0],
    )
    target = PromptTarget(package=package, point=point, scale=scale)
    return {
        **rater_prompts,
        "adjudicate": build_adjudication_prompt(
            target, chains[0], chains[-1], template=templates["adjudication"]
        ),
        "feedback": build_feedback_prompt(target, decision, templates["feedback"]),
    }


@app.command("prompt")
def prompt_command(
    dim: Annotated[str | None, typer.Option("--dim", help="二级指标原文 id（如 D1）。")] = None,
    task: Annotated[
        str | None,
        typer.Option("--task", help="任务 id，对应 configs/tasks/<task>/。"),
    ] = None,
    submission: Annotated[
        str | None,
        typer.Option("--submission", help="提交标识（学号），如 2025213223。"),
    ] = None,
    point: Annotated[
        str | None,
        typer.Option("--point", help="观测点 id（如 D1-1）；缺省取该二级指标下第一个。"),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="只看某个阶段：select/extract/score/adjudicate/feedback/overall_feedback。",
        ),
    ] = None,
    rater: Annotated[
        str,
        typer.Option("--rater", help="extract/score 用哪条链的真实选段/证据编号。"),
    ] = "rater_1",
    configs: Annotated[
        Path,
        typer.Option("--configs", help="配置根目录。"),
    ] = _DEFAULT_CONFIGS_ROOT,
    packages: Annotated[
        Path,
        typer.Option("--packages", help="数据包根目录，单元全文从这里读。"),
    ] = _DEFAULT_PACKAGES_ROOT,
    output_dir: Annotated[
        Path,
        typer.Option("--output-dir", help="产物根目录，从这里读回这次运行的真实数据。"),
    ] = _DEFAULT_OUTPUT_DIR,
) -> None:
    """打印某次真实运行里各阶段进模型的 prompt 全文——不调 LLM，也不代填任何输入。"""
    task_id = _require_task(configs, task)
    if not submission:
        raise _exit_with_error("必须用 --submission 指定看的是哪份提交。")
    try:
        rubric = load_rubric(configs, task_id)
        templates = {s: load_stage_prompt(configs, s) for s in PROMPT_STAGES}
    except MasError as exc:
        raise _exit_with_error(f"[{exc.code}] {exc}") from exc

    if stage == "overall_feedback":
        package = _load_package(packages, task_id, submission)
        result = EvaluationResult.model_validate(
            _read_json(output_dir / task_id / submission / "evaluation_result.json")
        )
        if not any(d.points for d in result.dims.values()):
            raise _exit_with_error("本次无有效决定，整体反馈未执行。")
        typer.echo(
            build_overall_feedback_prompt(
                OverallFeedbackInput(package, result.dims), templates["overall_feedback"]
            ).to_string()
        )
        return
    if dim is None:
        raise _exit_with_error("逐点提示词回放必须提供 --dim。")
    dim_obj = rubric.get_dim(dim)
    if dim_obj is None:
        raise _exit_with_error(
            f"二级指标 '{dim}' 不在任务 '{task_id}' 的量规里。可选：{'、'.join(rubric.dim_ids())}"
        )

    package = _load_package(packages, task_id, submission)
    rater_chains = RaterChainsReport.model_validate(
        _read_json(dim_dir(output_dir, task_id, submission, dim_obj.id) / "rater_chains.json")
    )

    target_point_id = point or dim_obj.points[0].id
    point_obj = dim_obj.get_point(target_point_id)
    if point_obj is None:
        available = "、".join(p.id for p in dim_obj.points)
        raise _exit_with_error(
            f"观测点 '{target_point_id}' 不在 {dim_obj.id} 的量规里。可选：{available}"
        )

    chains = [c for c in rater_chains.chains if c.point_id == target_point_id]
    if not chains:
        raise _exit_with_error(
            f"rater_chains.json 里没有观测点 '{target_point_id}' 的链——它这次评价失败了？"
        )
    chains.sort(key=lambda c: c.rater_id != rater)
    decisions = [d for d in rater_chains.final_decisions if d.point_id == target_point_id]
    if not decisions:
        raise _exit_with_error(f"rater_chains.json 里没有观测点 '{target_point_id}' 的最终决策。")

    run_trace = _read_json(dim_dir(output_dir, task_id, submission, dim_obj.id) / "run_trace.json")
    prompts = _render_stage_prompts(
        package,
        dim_obj,
        point_obj,
        scale=rubric.scale,
        templates=templates,
        chains=chains,
        decision=decisions[0],
        guidance=str(run_trace.get("guidance", "")),
    )
    if stage is not None:
        if stage not in prompts:
            raise _exit_with_error(f"未知阶段 '{stage}'。可选：{'、'.join(prompts)}")
        prompts = {stage: prompts[stage]}

    for name, text in prompts.items():
        skipped = any(
            t["stage"] == name
            and t.get("point_id") == target_point_id
            and t.get("rater") == chains[0].rater_id
            and t.get("status") == "skipped"
            for t in run_trace.get("stage_traces", [])
        )
        if skipped:
            typer.echo(f"stage={name} 本次已跳过，以下仅展示构造结果。")
        typer.echo("=" * 78)
        typer.echo(
            f"  {task_id} / {submission} / {dim_obj.id} / {target_point_id} / stage={name}"
            f"  （{len(text.to_string())} 字符，{chains[0].rater_id} 链）"
        )
        typer.echo("=" * 78)
        typer.echo(text.to_string())
        typer.echo("")


def main() -> None:
    """CLI 入口函数：启动时加载 `.env` 密钥并运行命令行应用。"""
    load_dotenv()
    app()


if __name__ == "__main__":
    main()
