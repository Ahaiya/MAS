"""
Engine Facade：进程级评价引擎，持有模型、提示词模板与仲裁策略，不绑定具体任务。

推荐入口：
  engine = Engine.from_configs(configs_root)
  result = engine.run(EvaluationRequest(package=pkg, rubric=rubric, guidance=guidance, dims=["A1"]))

兼容入口：
  Engine.from_configs(configs_root, task_id).evaluate(package, dim="A1")
  绑定默认任务并在评价后把产物落盘。

流水线：rate(r1) → rate(r2) → reconcile → [adjudicate] → feedback.
数据包由外部产生（发生在 Engine 之外），engine 只认「量规 + 数据包」，不关心数据包从哪来。
`run()` 过程纯内存计算，不写盘。

model_config.yaml 是模型/参数的唯一来源：`providers` 缺 rater_1/rater_2/feedback
直接报错，条目缺 model/api_base/api_key_env 也直接报错。
密钥值只从 .env 读，配置里只存环境变量的名字。rater_3 允许缺失：只在真正触发
仲裁时才需要，报错逻辑在 reconcile.py 里。

调用追踪用 LangChain 回调：每个二级指标的评价新建一个 CallTraceCollector，随调用的
config 传下去，按每次调用的 metadata 记一条 StageTrace（stage/rater/观测点/token/耗时）。
收集器只属于这一次评价，Engine 本身不持有可变的追踪状态，可以被多个线程同时使用。
仲裁调用同样带着回调，「跑没跑 Rater3、在哪个观测点上跑的」逐条在案。

失败隔离：一个观测点的双链评价（select→extract→score ×2）失败（LLM 报错/
超时/越界证据）只把该观测点计入 run_trace 的 failed_points，不参与 reconcile/
feedback，也不中断其余观测点；二级指标内其余观测点照常产出。全部观测点都失败
时短路掉 reconcile/feedback，产出 dim_score=None 的空评价（失败原因仍逐条在
run_trace 里），同样不抛异常。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableParallel

from src.agents import feedback, rater, reconcile
from src.agents.feedback import FeedbackInput
from src.agents.llm_call import CONCURRENCY_GATE_KEY, EXECUTION_CONTROL_KEY, ConcurrencyGate
from src.agents.rater import RaterInput, RaterTemplates
from src.agents.reconcile import AdjudicatorRuntime, ReconcileInput
from src.agents.tracing import CallTraceCollector, HooksCallbackHandler
from src.artifacts import ArtifactSink
from src.config.compiler import (
    PROMPT_STAGES,
    load_adjudication_policy,
    load_rubric,
    load_stage_prompt,
    load_task_guidance,
)
from src.contracts.configuration import AdjudicationPolicy, Guidance
from src.contracts.errors import (
    ConfigCompileError,
    DeadlineExceededError,
    EngineConfigError,
    EvaluationCancelledError,
)
from src.contracts.evaluation import DimEvaluation as DimEvaluation
from src.contracts.evaluation import EvaluationRequest as EvaluationRequest
from src.contracts.evaluation import EvaluationResult as EvaluationResult
from src.contracts.hooks import CancelToken as CancelToken
from src.contracts.hooks import EvaluationHooks as EvaluationHooks
from src.contracts.hooks import ExecutionControl
from src.contracts.hooks import StageEvent as StageEvent
from src.contracts.package import DataPackage
from src.contracts.reports import FeedbackReport, RaterChainsReport
from src.contracts.rubric import Dim, Rubric
from src.contracts.scoring import FinalDecision, RaterChainResult, ScoreSource
from src.contracts.trace import FailedPoint, RunTrace, StageTrace
from src.engine_config import (
    DEFAULT_RUNTIME,
    RuntimeConfig,
    build_chat_models,
    load_model_config,
    load_runtime_config,
)
from src.fingerprints import (
    configs_fingerprint,
    engine_version,
    prompt_fingerprint,
    rubric_fingerprint,
    score_fingerprint,
)
from src.policies.admission import validate_package_admission

_REQUIRED_MODELS = frozenset({"rater_1", "rater_2", "feedback"})
_REQUIRED_TEMPLATES = frozenset({"select", "extraction", "scoring", "feedback"})


def _model_identifier(model: BaseChatModel) -> str:
    """提取模型实例对外可追溯的模型 id（ChatOpenAI/ChatDeepSeek 取 model_name）。"""
    for attr in ("model_name", "model"):
        value = getattr(model, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return model._llm_type


@dataclass(frozen=True)
class _TaskBinding:
    """兼容入口 `from_configs(root, task_id).evaluate(...)` 绑定的默认任务与落盘目录。"""

    task_id: str
    rubric: Rubric
    guidance: Guidance
    output_dir: Path


class Engine:
    """进程级评价引擎：持有模型、提示词模板、仲裁策略与全局并发闸门。"""

    def __init__(
        self,
        *,
        policy: AdjudicationPolicy,
        templates: dict[str, ChatPromptTemplate],
        models: dict[str, BaseChatModel],
        runtime: RuntimeConfig = DEFAULT_RUNTIME,
        configs_ref: str = "",
    ) -> None:
        missing_models = _REQUIRED_MODELS - models.keys()
        if missing_models:
            raise EngineConfigError(f"Engine 缺少必需角色的模型：{sorted(missing_models)}")
        missing_templates = _REQUIRED_TEMPLATES - templates.keys()
        if missing_templates:
            raise EngineConfigError(f"Engine 缺少必需 prompt 模板：{sorted(missing_templates)}")

        self._policy = policy
        self._templates = dict(templates)
        self._models = dict(models)
        self._runtime = runtime
        self._max_workers = runtime.max_workers
        self._gate = ConcurrencyGate(runtime.max_workers)
        self._default_task: _TaskBinding | None = None
        self._engine_version = engine_version()
        self._model_ids = {
            role: _model_identifier(model) for role, model in sorted(self._models.items())
        }
        self._prompt_fingerprints = {
            stage: prompt_fingerprint(template)
            for stage, template in sorted(self._templates.items())
        }
        self._configs_ref = (
            configs_ref
            if configs_ref
            else configs_fingerprint(
                policy=self._policy,
                prompt_fingerprints=self._prompt_fingerprints,
                models=self._model_ids,
            )
        )

        rater_templates = RaterTemplates(
            select=self._templates["select"],
            extraction=self._templates["extraction"],
            scoring=self._templates["scoring"],
        )
        self._rater_chains = {
            role: rater.build_rater_chain(self._models[role], rater_templates, rater_id=role)
            for role in ("rater_1", "rater_2")
        }
        self._dual_rater: Runnable[RaterInput, dict[str, RaterChainResult]] = RunnableParallel(
            rater_1=self._rater_chains["rater_1"],
            rater_2=self._rater_chains["rater_2"],
        )

    @classmethod
    def from_configs(
        cls,
        configs_root: Path | str,
        task_id: str | None = None,
        *,
        model_config_path: Path | str | None = None,
        models: dict[str, BaseChatModel] | None = None,
        output_dir: Path | str = "artifacts",
        max_workers: int | None = None,
    ) -> Engine:
        """按约定路径加载仲裁策略、prompts 和模型配置，建出进程级 Engine。

        传入 `task_id` 时额外加载该任务的量规与指引并绑定为默认任务，供兼容入口
        `evaluate(package, dim)` 使用；省略 `task_id` 时返回无任务绑定的进程级实例，
        通过 `run(EvaluationRequest(...))` 传入任意任务的量规和数据包。
        """
        configs_root = Path(configs_root)
        policy = load_adjudication_policy(configs_root)
        templates = {name: load_stage_prompt(configs_root, name) for name in PROMPT_STAGES}

        resolved_model_config_path = (
            Path(model_config_path)
            if model_config_path is not None
            else configs_root / "model_config.yaml"
        )
        # 注入模型（测试用）时也照读 runtime 段，好让并发上限与准入预算在两条路径上保持一致。
        runtime = load_runtime_config(resolved_model_config_path)
        effective_runtime = (
            runtime
            if max_workers is None
            else runtime.model_copy(update={"max_workers": max_workers})
        )
        resolved_models = (
            models
            if models is not None
            else build_chat_models(load_model_config(resolved_model_config_path))
        )

        engine = cls(
            policy=policy,
            templates=templates,
            models=resolved_models,
            runtime=effective_runtime,
        )
        if task_id is not None:
            rubric = load_rubric(configs_root, task_id)
            # 指引可缺省：没有 guidance.yaml 时是一份空指引，注入的就是空串。
            guidance = load_task_guidance(configs_root, task_id, rubric=rubric)
            engine._default_task = _TaskBinding(
                task_id=task_id,
                rubric=rubric,
                guidance=guidance,
                output_dir=Path(output_dir),
            )
        return engine

    def _run_config(
        self,
        collector: CallTraceCollector,
        *,
        dim_id: str,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> RunnableConfig:
        callbacks: list[BaseCallbackHandler] = [collector]
        if hooks is not None:
            callbacks.append(HooksCallbackHandler(dim_id=dim_id, hooks=hooks))
        configurable: dict[str, Any] = {CONCURRENCY_GATE_KEY: self._gate}
        if control is not None:
            configurable[EXECUTION_CONTROL_KEY] = control
        return RunnableConfig(
            callbacks=callbacks,
            max_concurrency=self._max_workers,
            configurable=configurable,
        )

    def _adjudicator_runtime(self) -> AdjudicatorRuntime | None:
        rater_3_model = self._models.get("rater_3")
        adjudication_template = self._templates.get("adjudication")
        if rater_3_model is None or adjudication_template is None:
            return None
        return AdjudicatorRuntime(model=rater_3_model, template=adjudication_template)

    @staticmethod
    def _build_point_inputs(
        request: EvaluationRequest, dim: Dim, guidance_text: str
    ) -> list[RaterInput]:
        return [
            RaterInput(
                package=request.package,
                point_id=point.id,
                dim=dim,
                scale=request.rubric.scale,
                guidance=guidance_text,
            )
            for point in dim.points
        ]

    @staticmethod
    def _collect_point_results(
        dim: Dim, batch_results: Sequence[Any]
    ) -> tuple[list[RaterChainResult], list[RaterChainResult], list[FailedPoint]]:
        chains_a: list[RaterChainResult] = []
        chains_b: list[RaterChainResult] = []
        failed_points: list[FailedPoint] = []
        for point, item in zip(dim.points, batch_results, strict=True):
            if isinstance(item, BaseException):
                # 取消和整体截止时间属于请求级中止信号，不进入单点失败隔离。
                if not isinstance(item, Exception) or isinstance(
                    item, (EvaluationCancelledError, DeadlineExceededError)
                ):
                    raise item
                # 失败隔离边界：单观测点异常不中断同 dim 内其他观测点
                failed_points.append(FailedPoint(point_id=point.id, error=str(item)))
                continue
            chains_a.append(item["rater_1"])
            chains_b.append(item["rater_2"])
        return chains_a, chains_b, failed_points

    def _empty_evaluation(
        self,
        request: EvaluationRequest,
        dim: Dim,
        *,
        stage_traces: list[StageTrace],
        failed_points: list[FailedPoint],
        guidance_text: str,
        chains_a: list[RaterChainResult] | None = None,
        chains_b: list[RaterChainResult] | None = None,
    ) -> DimEvaluation:
        """一个二级指标下没有任何观测点产出最终决策时的产物：没有分数，但失败原因逐条在案。

        `dim_score` 为 None 而不是 0——0 是"评了，得零分"，None 是"没评出来"，
        两者对下游和教师是完全不同的意思，不能混。"""
        rater_chains_report = (
            feedback.build_rater_chains_report(chains_a or [], chains_b or [], [])
            if chains_a or chains_b
            else RaterChainsReport(chains=[], final_decisions=[])
        )
        return DimEvaluation(
            dim_id=dim.id,
            feedback_report=FeedbackReport(dim_score=None, radar=[], points={}),
            rater_chains_report=rater_chains_report,
            run_trace=RunTrace(
                run_id=f"run-{uuid.uuid4().hex[:12]}",
                configs_ref=self._configs_ref,
                engine_version=self._engine_version,
                models=dict(self._model_ids),
                prompt_fingerprints=dict(self._prompt_fingerprints),
                dim_id=dim.id,
                total_tokens=sum(t.tokens for t in stage_traces),
                total_ms=sum(t.ms for t in stage_traces),
                adjudicated_points=[],
                stage_traces=stage_traces,
                failed_points=failed_points,
                guidance=guidance_text,
                guidance_fingerprint=request.guidance.fingerprint(dim.id),
                # 没跑出分，但「这次是拿哪一版量规跑的」照记。
                rubric_fingerprint=rubric_fingerprint(dim, request.rubric.scale),
                score_fingerprint="",
            ),
        )

    def _assemble_dim_evaluation(
        self,
        request: EvaluationRequest,
        dim: Dim,
        *,
        chains_a: list[RaterChainResult],
        chains_b: list[RaterChainResult],
        decisions: list[FinalDecision],
        feedback_report: FeedbackReport,
        stage_traces: list[StageTrace],
        failed_points: list[FailedPoint],
        guidance_text: str,
    ) -> DimEvaluation:
        rater_chains_report = feedback.build_rater_chains_report(chains_a, chains_b, decisions)
        adjudicated_points = [d.point_id for d in decisions if d.source == ScoreSource.ADJUDICATED]
        run_trace = RunTrace(
            run_id=f"run-{uuid.uuid4().hex[:12]}",
            configs_ref=self._configs_ref,
            engine_version=self._engine_version,
            models=dict(self._model_ids),
            prompt_fingerprints=dict(self._prompt_fingerprints),
            dim_id=dim.id,
            total_tokens=sum(t.tokens for t in stage_traces),
            total_ms=sum(t.ms for t in stage_traces),
            adjudicated_points=adjudicated_points,
            stage_traces=stage_traces,
            failed_points=failed_points,
            guidance=guidance_text,
            guidance_fingerprint=request.guidance.fingerprint(dim.id),
            rubric_fingerprint=rubric_fingerprint(dim, request.rubric.scale),
            score_fingerprint=score_fingerprint(
                {d.point_id: (d.final_score, d.source.value) for d in decisions}
            ),
        )
        return DimEvaluation(
            dim_id=dim.id,
            feedback_report=feedback_report,
            rater_chains_report=rater_chains_report,
            run_trace=run_trace,
        )

    def _resolve_dims(self, request: EvaluationRequest) -> list[Dim]:
        target_ids = list(request.dims) if request.dims is not None else request.rubric.dim_ids()
        dims: list[Dim] = []
        for dim_id in target_ids:
            dim = request.rubric.get_dim(dim_id)
            if dim is None:
                raise ConfigCompileError(
                    f"二级指标 '{dim_id}' 不在量规 '{request.rubric.id}' 里，"
                    f"可选：{request.rubric.dim_ids()}"
                )
            dims.append(dim)
        return dims

    def _evaluate_dim(
        self,
        request: EvaluationRequest,
        dim: Dim,
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> DimEvaluation:
        if control is not None:
            control.check()
        if hooks is not None and hooks.on_dim_start is not None:
            hooks.on_dim_start(dim.id)

        guidance_text = request.guidance.for_dim(dim.id)
        scale = request.rubric.scale

        collector = CallTraceCollector()
        run_config = self._run_config(collector, dim_id=dim.id, hooks=hooks, control=control)
        point_inputs = self._build_point_inputs(request, dim, guidance_text)

        batch_results = self._dual_rater.batch(
            point_inputs, config=run_config, return_exceptions=True
        )
        chains_a, chains_b, failed_points = self._collect_point_results(dim, batch_results)
        if not chains_a:
            evaluation = self._empty_evaluation(
                request,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=failed_points,
                guidance_text=guidance_text,
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(evaluation)
            return evaluation

        if control is not None:
            control.check()
        outcome = reconcile.reconcile_with_isolation(
            ReconcileInput(
                package=request.package,
                chains_a=chains_a,
                chains_b=chains_b,
                dim=dim,
                scale=scale,
                policy=self._policy,
            ),
            adjudicator_runtime=self._adjudicator_runtime(),
            config=run_config,
        )
        all_failed = sorted(failed_points + outcome.failed_points, key=lambda f: f.point_id)
        if not outcome.decisions:
            evaluation = self._empty_evaluation(
                request,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=all_failed,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(evaluation)
            return evaluation

        if control is not None:
            control.check()
        feedback_report = feedback.build_feedback_report(
            FeedbackInput(
                package=request.package, decisions=outcome.decisions, dim=dim, scale=scale
            ),
            self._models["feedback"],
            self._templates["feedback"],
            config=run_config,
        )
        evaluation = self._assemble_dim_evaluation(
            request,
            dim,
            chains_a=chains_a,
            chains_b=chains_b,
            decisions=outcome.decisions,
            feedback_report=feedback_report,
            stage_traces=collector.stage_traces(),
            failed_points=all_failed,
            guidance_text=guidance_text,
        )
        if hooks is not None and hooks.on_dim_end is not None:
            hooks.on_dim_end(evaluation)
        return evaluation

    async def _aevaluate_dim(
        self,
        request: EvaluationRequest,
        dim: Dim,
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> DimEvaluation:
        if control is not None:
            control.check()
        if hooks is not None and hooks.on_dim_start is not None:
            hooks.on_dim_start(dim.id)

        guidance_text = request.guidance.for_dim(dim.id)
        scale = request.rubric.scale

        collector = CallTraceCollector()
        run_config = self._run_config(collector, dim_id=dim.id, hooks=hooks, control=control)
        point_inputs = self._build_point_inputs(request, dim, guidance_text)

        batch_results = await self._dual_rater.abatch(
            point_inputs, config=run_config, return_exceptions=True
        )
        chains_a, chains_b, failed_points = self._collect_point_results(dim, batch_results)
        if not chains_a:
            evaluation = self._empty_evaluation(
                request,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=failed_points,
                guidance_text=guidance_text,
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(evaluation)
            return evaluation

        if control is not None:
            control.check()
        outcome = await reconcile.areconcile_with_isolation(
            ReconcileInput(
                package=request.package,
                chains_a=chains_a,
                chains_b=chains_b,
                dim=dim,
                scale=scale,
                policy=self._policy,
            ),
            adjudicator_runtime=self._adjudicator_runtime(),
            config=run_config,
        )
        all_failed = sorted(failed_points + outcome.failed_points, key=lambda f: f.point_id)
        if not outcome.decisions:
            evaluation = self._empty_evaluation(
                request,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=all_failed,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(evaluation)
            return evaluation

        if control is not None:
            control.check()
        feedback_report = await feedback.abuild_feedback_report(
            FeedbackInput(
                package=request.package, decisions=outcome.decisions, dim=dim, scale=scale
            ),
            self._models["feedback"],
            self._templates["feedback"],
            config=run_config,
        )
        evaluation = self._assemble_dim_evaluation(
            request,
            dim,
            chains_a=chains_a,
            chains_b=chains_b,
            decisions=outcome.decisions,
            feedback_report=feedback_report,
            stage_traces=collector.stage_traces(),
            failed_points=all_failed,
            guidance_text=guidance_text,
        )
        if hooks is not None and hooks.on_dim_end is not None:
            hooks.on_dim_end(evaluation)
        return evaluation

    def _admit_request(self, request: EvaluationRequest) -> list[Dim]:
        validate_package_admission(
            request.package,
            max_units=self._runtime.max_units,
            context_budget_tokens=self._runtime.context_budget_tokens,
        )
        return self._resolve_dims(request)

    def run(
        self,
        request: EvaluationRequest,
        *,
        hooks: EvaluationHooks | None = None,
        cancel_token: CancelToken | None = None,
        timeout_seconds: float | None = None,
    ) -> EvaluationResult:
        """同步执行一次评价请求，返回全部二级指标的评价结果；过程中不写盘。

        Args:
            request: 包含数据包、量规、可选指引与目标二级指标的请求对象。
            hooks: 可选进度钩子，接收二级指标与各阶段模型调用事件。
            cancel_token: 可选取消令牌，触发后在下次模型调用前中止并抛 `EvaluationCancelledError`。
            timeout_seconds: 可选整体截止时间（秒），超时抛 `DeadlineExceededError`。

        Returns:
            `EvaluationResult`，内含每个目标二级指标的 `DimEvaluation`。
        """
        control = ExecutionControl.from_options(
            cancel_token=cancel_token, timeout_seconds=timeout_seconds
        )
        if control is not None:
            control.check()
        dims = self._admit_request(request)
        results = {
            dim.id: self._evaluate_dim(request, dim, hooks=hooks, control=control) for dim in dims
        }
        return EvaluationResult(
            package_id=request.package.package_id,
            rubric_id=request.rubric.id,
            dims=results,
        )

    async def arun(
        self,
        request: EvaluationRequest,
        *,
        hooks: EvaluationHooks | None = None,
        cancel_token: CancelToken | None = None,
        timeout_seconds: float | None = None,
    ) -> EvaluationResult:
        """异步执行一次评价请求，返回全部二级指标的评价结果；过程中不写盘。"""
        control = ExecutionControl.from_options(
            cancel_token=cancel_token, timeout_seconds=timeout_seconds
        )
        if control is not None:
            control.check()
        dims = self._admit_request(request)
        results: dict[str, DimEvaluation] = {}
        for dim in dims:
            results[dim.id] = await self._aevaluate_dim(request, dim, hooks=hooks, control=control)
        return EvaluationResult(
            package_id=request.package.package_id,
            rubric_id=request.rubric.id,
            dims=results,
        )

    def evaluate(self, package: DataPackage, dim: str | None = None) -> dict[str, DimEvaluation]:
        """兼容入口：用构造时绑定的默认任务执行评价并落盘到 `output_dir`。

        Args:
            package: DataPackage（由外部产生）。
            dim: 指定单个二级指标（原文 id，区分大小写）；缺省评当前任务下全部二级指标。

        Returns:
            {dim_id: DimEvaluation}，每个被评价的二级指标一条。
        """
        if self._default_task is None:
            raise EngineConfigError(
                "当前 Engine 未绑定默认任务，无法调用 evaluate()；"
                "请用 engine.run(EvaluationRequest(...)) 显式传入量规与数据包。"
            )
        binding = self._default_task
        request = EvaluationRequest(
            package=package,
            rubric=binding.rubric,
            guidance=binding.guidance,
            dims=[dim] if dim is not None else None,
        )
        result = self.run(request)

        # package_id 是 "{task}/{submission}"，产物目录只用后半段。
        submission = package.package_id.split("/")[-1]
        ArtifactSink(binding.output_dir).write_result(
            result, task=binding.task_id, submission=submission
        )
        return result.dims
