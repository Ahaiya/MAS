"""
Engine Facade：进程级评价引擎，持有模型、提示词模板与仲裁策略，不绑定具体任务。

推荐入口：
  engine = Engine.from_configs(configs_root)
  result = engine.run(EvaluationRequest(package=pkg, rubric=rubric, guidance=guidance, dims=["A1"]))

兼容入口：
  Engine.from_configs(configs_root, task_id).evaluate(package, dim="A1")
  绑定默认任务并在评价后把产物落盘。

流水线：独立双链 → 比较与仲裁 → 逐点反馈 → 请求级整体反馈。
数据包由外部产生（发生在 Engine 之外），engine 只认「量规 + 数据包」，不关心数据包从哪来。
`run()` 过程纯内存计算，不写盘。

model_config.yaml 绑定双评委、仲裁、逐点反馈、整体反馈五个必需角色和运行预算。
密钥值只从环境读取，不进入追踪。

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

import asyncio
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda, RunnableParallel
from pydantic import BaseModel

from src.agents import feedback, rater, reconcile
from src.agents.feedback import FeedbackInput
from src.agents.llm_call import (
    CONCURRENCY_GATE_KEY,
    EXECUTION_CONTROL_KEY,
    VALIDATION_RETRIES_KEY,
    ConcurrencyGate,
    validate_call_budget,
)
from src.agents.outputs import (
    AdjudicatedScore,
    EvidenceUnits,
    ExcludedUnits,
    OverallFeedbackOutput,
    PointFeedbackOutput,
    RaterScore,
)
from src.agents.overall_feedback import OverallFeedbackInput, build_overall_feedback_chain
from src.agents.prompt_builders import (
    PromptTarget,
    build_adjudication_material_prompt,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.agents.rater import RaterInput, RaterTemplates
from src.agents.reconcile import AdjudicatorRuntime, ReconcileInput, SingleChainRecovery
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
from src.contracts.evaluation import DimAudit as DimAudit
from src.contracts.evaluation import DimEvaluation as DimEvaluation
from src.contracts.evaluation import DimFingerprints as DimFingerprints
from src.contracts.evaluation import DimResult as DimResult
from src.contracts.evaluation import DimTrace as DimTrace
from src.contracts.evaluation import EvaluationMeta as EvaluationMeta
from src.contracts.evaluation import EvaluationRequest as EvaluationRequest
from src.contracts.evaluation import EvaluationResult as EvaluationResult
from src.contracts.evaluation import EvaluationStatus as EvaluationStatus
from src.contracts.evaluation import EvaluationSummary as EvaluationSummary
from src.contracts.evaluation import PointResult as PointResult
from src.contracts.hooks import CancelToken as CancelToken
from src.contracts.hooks import EvaluationHooks as EvaluationHooks
from src.contracts.hooks import ExecutionControl
from src.contracts.hooks import StageEvent as StageEvent
from src.contracts.package import DataPackage
from src.contracts.reports import FeedbackReport
from src.contracts.rubric import Dim, Domain, Rubric
from src.contracts.scoring import FinalDecision, OverallFeedback, RaterChainResult
from src.contracts.trace import FailedPoint, StageTrace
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

_REQUIRED_MODELS = frozenset({"rater_1", "rater_2", "rater_3", "feedback", "overall_feedback"})
_REQUIRED_TEMPLATES = frozenset(
    {"select", "extraction", "scoring", "adjudication", "feedback", "overall_feedback"}
)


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
        default_rubric: Rubric | None = None,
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
        self._default_rubric = default_rubric
        self._default_task: _TaskBinding | None = None
        self._engine_version = engine_version()
        self._model_ids = {
            role: _model_identifier(model) for role, model in sorted(self._models.items())
        }
        output_types: dict[str, type[BaseModel]] = {
            "select": ExcludedUnits,
            "extraction": EvidenceUnits,
            "scoring": RaterScore,
            "adjudication": AdjudicatedScore,
            "feedback": PointFeedbackOutput,
            "overall_feedback": OverallFeedbackOutput,
        }
        self._prompt_fingerprints = {
            stage: prompt_fingerprint(template, tool_schema=output_types[stage].model_json_schema())
            for stage, template in sorted(self._templates.items())
        }
        self._configs_ref = configs_fingerprint(
            policy=self._policy,
            prompt_fingerprints=self._prompt_fingerprints,
            models=self._model_ids,
            runtime=runtime.model_dump(mode="json"),
            model_parameters={
                role: {
                    key: getattr(model, key, None)
                    for key in (
                        "temperature",
                        "top_p",
                        "max_tokens",
                        "model_kwargs",
                        "extra_body",
                        "seed",
                    )
                }
                for role, model in self._models.items()
            },
            tool_schemas={
                output.__name__: output.model_json_schema()
                for output in (
                    ExcludedUnits,
                    EvidenceUnits,
                    RaterScore,
                    AdjudicatedScore,
                    PointFeedbackOutput,
                    OverallFeedbackOutput,
                )
            },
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
        self._dual_rater: Runnable[RaterInput, dict[str, RaterChainResult | Exception]] = (
            RunnableParallel(
                rater_1=self._isolate_chain(self._rater_chains["rater_1"]),
                rater_2=self._isolate_chain(self._rater_chains["rater_2"]),
            )
        )

    @staticmethod
    def _isolate_chain(
        chain: Runnable[RaterInput, RaterChainResult],
    ) -> Runnable[RaterInput, RaterChainResult | Exception]:
        def run(request: RaterInput, config: RunnableConfig) -> RaterChainResult | Exception:
            try:
                return chain.invoke(request, config=config)
            except (EvaluationCancelledError, DeadlineExceededError):
                raise
            except Exception as exc:
                # 单链失败隔离边界：保留另一条成功链供审计，不以它单独定分。
                return exc

        async def arun(request: RaterInput, config: RunnableConfig) -> RaterChainResult | Exception:
            try:
                return await chain.ainvoke(request, config=config)
            except (EvaluationCancelledError, DeadlineExceededError):
                raise
            except Exception as exc:
                # 异步入口执行相同的单链失败隔离规则。
                return exc

        return RunnableLambda(run, afunc=arun)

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

        rubric = load_rubric(configs_root, task_id) if task_id is not None else None
        engine = cls(
            policy=policy,
            templates=templates,
            models=resolved_models,
            runtime=effective_runtime,
            default_rubric=rubric,
        )
        if task_id is not None and rubric is not None:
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
        dim_id: str | None,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> RunnableConfig:
        callbacks: list[BaseCallbackHandler] = [collector]
        if hooks is not None:
            callbacks.append(HooksCallbackHandler(dim_id=dim_id, hooks=hooks))
        configurable: dict[str, Any] = {
            CONCURRENCY_GATE_KEY: self._gate,
            "mas_trace_collector": collector,
            "mas_context_budget": self._runtime.context_budget_tokens,
            "mas_output_reserve": self._runtime.output_reserve_tokens,
            VALIDATION_RETRIES_KEY: self._runtime.validation_retries,
        }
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

    def _build_point_inputs(
        self, request: EvaluationRequest, rubric: Rubric, dim: Dim, guidance_text: str
    ) -> list[RaterInput]:
        return [
            RaterInput(
                package=request.package,
                point_id=point.id,
                dim=dim,
                scale=rubric.scale,
                guidance=guidance_text,
                select_skip_tokens=self._runtime.select_skip_tokens,
                preview_bytes=self._runtime.select_preview_bytes,
            )
            for point in dim.points
        ]

    def _collect_point_results(
        self, dim: Dim, batch_results: Sequence[Any]
    ) -> tuple[
        list[RaterChainResult],
        list[RaterChainResult],
        list[FailedPoint],
        list[SingleChainRecovery],
    ]:
        chains_a: list[RaterChainResult] = []
        chains_b: list[RaterChainResult] = []
        failed_points: list[FailedPoint] = []
        recoveries: list[SingleChainRecovery] = []
        for point, item in zip(dim.points, batch_results, strict=True):
            if isinstance(item, BaseException):
                # 取消和整体截止时间属于请求级中止信号，不进入单点失败隔离。
                if not isinstance(item, Exception) or isinstance(
                    item, (EvaluationCancelledError, DeadlineExceededError)
                ):
                    raise item
                # 失败隔离边界：单观测点异常不中断同 dim 内其他观测点
                failed_points.append(
                    FailedPoint(
                        point_id=point.id,
                        error=str(item),
                        code=str(getattr(item, "code", None) or "EVALUATION_ERROR"),
                    )
                )
                continue
            failures: list[Exception] = []
            succeeded: list[RaterChainResult] = []
            for role, target in (("rater_1", chains_a), ("rater_2", chains_b)):
                outcome = item[role]
                if isinstance(outcome, Exception):
                    failures.append(outcome)
                else:
                    target.append(outcome)
                    succeeded.append(outcome)
            if failures:
                prior = FailedPoint(
                    point_id=point.id,
                    code=str(getattr(failures[0], "code", None) or "EVALUATION_ERROR"),
                    error="；".join(str(f) for f in failures),
                )
                if len(succeeded) == 1 and self._runtime.single_rater_fallback:
                    recoveries.append(SingleChainRecovery(chain=succeeded[0], prior_failure=prior))
                else:
                    failed_points.append(prior)
        return chains_a, chains_b, failed_points, recoveries

    @property
    def meta(self) -> EvaluationMeta:
        """返回当前进程的引擎元信息副本。"""
        return self._evaluation_meta()

    @property
    def default_rubric_id(self) -> str | None:
        """返回默认量规标识，未绑定时为空。"""
        return self._default_rubric.id if self._default_rubric else None

    @property
    def default_dim_count(self) -> int:
        """返回默认量规的二级指标数量，供未指定 dims 的请求显示总进度。"""
        return len(self._default_rubric.dim_ids()) if self._default_rubric else 0

    def _evaluation_meta(self) -> EvaluationMeta:
        return EvaluationMeta(
            engine_version=self._engine_version,
            configs_fingerprint=self._configs_ref,
            models=dict(self._model_ids),
            prompt_fingerprints=dict(self._prompt_fingerprints),
        )

    @staticmethod
    def _dim_status(
        points: dict[str, PointResult], failed_points: list[FailedPoint]
    ) -> EvaluationStatus:
        if not points:
            return EvaluationStatus.FAILED
        if failed_points or any(p.feedback_error is not None for p in points.values()):
            return EvaluationStatus.PARTIAL
        return EvaluationStatus.COMPLETED

    @staticmethod
    def _overall_status(dims: dict[str, DimResult]) -> EvaluationStatus:
        if not dims:
            return EvaluationStatus.COMPLETED
        statuses = {d.status for d in dims.values()}
        if statuses == {EvaluationStatus.COMPLETED}:
            return EvaluationStatus.COMPLETED
        if statuses == {EvaluationStatus.FAILED}:
            return EvaluationStatus.FAILED
        return EvaluationStatus.PARTIAL

    def _empty_dim_result(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        domain: Domain,
        dim: Dim,
        *,
        stage_traces: list[StageTrace],
        failed_points: list[FailedPoint],
        guidance_text: str,
        chains_a: list[RaterChainResult] | None = None,
        chains_b: list[RaterChainResult] | None = None,
    ) -> DimResult:
        """一个二级指标下没有任何观测点产出最终决策时的产物：没有分数，但失败原因逐条在案。

        `score` 为 None 而不是 0——0 是"评了，得零分"，None 是"没评出来"，
        两者对下游和教师是完全不同的意思，不能混。"""
        sorted_chains = sorted(
            list(chains_a or []) + list(chains_b or []),
            key=lambda c: (c.point_id, c.rater_id),
        )
        return DimResult(
            dim_id=dim.id,
            dim_name=dim.name,
            domain_id=domain.id,
            domain_name=domain.name,
            status=EvaluationStatus.FAILED,
            score=None,
            points={},
            failed_points=failed_points,
            fingerprints=DimFingerprints(
                rubric=rubric_fingerprint(dim, rubric.scale),
                score=score_fingerprint({}, failed_points=[p.point_id for p in failed_points]),
                guidance=request.guidance.fingerprint(dim.id),
            ),
            audit=DimAudit(
                adjudicated_points=sorted(
                    {t.point_id for t in stage_traces if t.stage == "adjudicate" and t.point_id}
                ),
                rater_chains=sorted_chains,
            ),
            trace=DimTrace(
                run_id=f"run-{uuid.uuid4().hex[:12]}",
                total_tokens=sum(t.tokens for t in stage_traces),
                total_ms=sum(t.ms for t in stage_traces),
                guidance=guidance_text,
                stage_traces=stage_traces,
            ),
        )

    def _assemble_dim_result(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        domain: Domain,
        dim: Dim,
        *,
        chains_a: list[RaterChainResult],
        chains_b: list[RaterChainResult],
        decisions: list[FinalDecision],
        feedback_report: FeedbackReport,
        stage_traces: list[StageTrace],
        failed_points: list[FailedPoint],
        guidance_text: str,
    ) -> DimResult:
        decision_by_point = {d.point_id: d for d in decisions}
        points_out: dict[str, PointResult] = {}
        for point_id in sorted(feedback_report.points):
            pf = feedback_report.points[point_id]
            decision = decision_by_point[point_id]
            point_spec = dim.get_point(point_id)
            points_out[point_id] = PointResult(
                point_id=point_id,
                point_name=point_spec.name if point_spec is not None else point_id,
                weight=point_spec.weight if point_spec is not None else 1.0,
                implicit=pf.implicit,
                score=pf.final_score,
                assessment_status=decision.assessment_status,
                evidence_gap=decision.evidence_gap,
                source=pf.source,
                agreement=pf.agreement,
                unit_ids=list(pf.unit_ids),
                rationale=decision.rationale,
                feedback=pf.feedback,
                feedback_error=pf.feedback_error,
            )

        sorted_chains = sorted(
            list(chains_a) + list(chains_b), key=lambda c: (c.point_id, c.rater_id)
        )
        adjudicated_points = sorted(
            {t.point_id for t in stage_traces if t.stage == "adjudicate" and t.point_id}
        )
        return DimResult(
            dim_id=dim.id,
            dim_name=dim.name,
            domain_id=domain.id,
            domain_name=domain.name,
            status=self._dim_status(points_out, failed_points),
            score=feedback_report.dim_score,
            evidence_coverage=feedback_report.evidence_coverage,
            scored_points=feedback_report.scored_points,
            insufficient_evidence_points=feedback_report.insufficient_evidence_points,
            points=points_out,
            failed_points=failed_points,
            fingerprints=DimFingerprints(
                rubric=rubric_fingerprint(dim, rubric.scale),
                score=score_fingerprint(
                    {d.point_id: (d.final_score, d.source.value) for d in decisions},
                    failed_points=[p.point_id for p in failed_points],
                ),
                guidance=request.guidance.fingerprint(dim.id),
            ),
            audit=DimAudit(
                adjudicated_points=adjudicated_points,
                rater_chains=sorted_chains,
            ),
            trace=DimTrace(
                run_id=f"run-{uuid.uuid4().hex[:12]}",
                total_tokens=sum(t.tokens for t in stage_traces),
                total_ms=sum(t.ms for t in stage_traces),
                guidance=guidance_text,
                stage_traces=stage_traces,
            ),
        )

    def _assemble_evaluation_result(
        self, request: EvaluationRequest, rubric: Rubric, dims: dict[str, DimResult]
    ) -> EvaluationResult:
        completed = sum(1 for d in dims.values() if d.status == EvaluationStatus.COMPLETED)
        partial = sum(1 for d in dims.values() if d.status == EvaluationStatus.PARTIAL)
        failed = sum(1 for d in dims.values() if d.status == EvaluationStatus.FAILED)
        return EvaluationResult(
            request_id=request.request_id,
            subject_id=request.subject_id,
            package_id=request.package.package_id,
            rubric_id=rubric.id,
            status=self._overall_status(dims),
            scale=rubric.scale,
            dims=dims,
            summary=EvaluationSummary(
                total_points=sum(len(d.points) + len(d.failed_points) for d in dims.values()),
                scored_points=sum(d.scored_points for d in dims.values()),
                insufficient_evidence_points=sum(
                    d.insufficient_evidence_points for d in dims.values()
                ),
                failed_points=sum(len(d.failed_points) for d in dims.values()),
                total_dims=len(dims),
                completed_dims=completed,
                partial_dims=partial,
                failed_dims=failed,
                total_tokens=sum(d.trace.total_tokens for d in dims.values()),
                total_ms=sum(d.trace.total_ms for d in dims.values()),
            ),
            meta=self._evaluation_meta(),
        )

    def _finish_chain(self) -> Runnable[OverallFeedbackInput, OverallFeedback]:
        return build_overall_feedback_chain(
            self._models["overall_feedback"], self._templates["overall_feedback"]
        )

    @staticmethod
    def _with_overall(
        result: EvaluationResult, output: Any, collector: CallTraceCollector, started: float
    ) -> EvaluationResult:
        error = None
        if isinstance(output, BaseException):
            if not isinstance(output, Exception) or isinstance(
                output, (EvaluationCancelledError, DeadlineExceededError)
            ):
                raise output
            # 请求级反馈失败隔离，保留全部有效决定。
            error = str(output)
            output = None
        traces = collector.stage_traces()
        return result.model_copy(
            update={
                "overall_feedback": output,
                "overall_feedback_error": error,
                "stage_traces": traces,
                "status": EvaluationStatus.PARTIAL if error else result.status,
                "summary": result.summary.model_copy(
                    update={
                        "total_tokens": result.summary.total_tokens + sum(t.tokens for t in traces),
                        "total_ms": (time.perf_counter() - started) * 1000,
                    }
                ),
            }
        )

    def _resolve_rubric(self, request: EvaluationRequest) -> Rubric:
        if request.rubric is not None:
            return request.rubric
        if self._default_rubric is not None:
            return self._default_rubric
        raise EngineConfigError("请求未提供量规（rubric），且当前 Engine 未配置默认自带量规。")

    def _resolve_dims(self, request: EvaluationRequest, rubric: Rubric) -> list[tuple[Domain, Dim]]:
        target_ids = list(request.dims) if request.dims is not None else rubric.dim_ids()
        resolved: list[tuple[Domain, Dim]] = []
        for dim_id in target_ids:
            dim = rubric.get_dim(dim_id)
            domain = rubric.get_domain_for_dim(dim_id)
            if dim is None or domain is None:
                raise ConfigCompileError(
                    f"二级指标 '{dim_id}' 不在量规 '{rubric.id}' 里，可选：{rubric.dim_ids()}"
                )
            resolved.append((domain, dim))
        return resolved

    def _evaluate_dim(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        domain: Domain,
        dim: Dim,
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> DimResult:
        if control is not None:
            control.check()
        if hooks is not None and hooks.on_dim_start is not None:
            hooks.on_dim_start(dim.id)

        started = time.perf_counter()
        guidance_text = request.guidance.for_dim(dim.id)
        scale = rubric.scale

        collector = CallTraceCollector()
        run_config = self._run_config(collector, dim_id=dim.id, hooks=hooks, control=control)
        point_inputs = self._build_point_inputs(request, rubric, dim, guidance_text)

        batch_results = self._dual_rater.batch(
            point_inputs, config=run_config, return_exceptions=True
        )
        chains_a, chains_b, failed_points, recoveries = self._collect_point_results(
            dim, batch_results
        )
        paired_ids = {c.point_id for c in chains_a} & {c.point_id for c in chains_b}
        if not paired_ids and not recoveries:
            dim_result = self._empty_dim_result(
                request,
                rubric,
                domain,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=failed_points,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            dim_result = dim_result.model_copy(
                update={
                    "trace": dim_result.trace.model_copy(
                        update={"total_ms": (time.perf_counter() - started) * 1000}
                    )
                }
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(dim_result)
            return dim_result

        if control is not None:
            control.check()
        outcome = reconcile.reconcile_with_isolation(
            ReconcileInput(
                package=request.package,
                chains_a=[c for c in chains_a if c.point_id in paired_ids],
                chains_b=[c for c in chains_b if c.point_id in paired_ids],
                dim=dim,
                scale=scale,
                policy=self._policy,
                single_chains=recoveries,
            ),
            adjudicator_runtime=self._adjudicator_runtime(),
            config=run_config,
        )
        all_failed = sorted(failed_points + outcome.failed_points, key=lambda f: f.point_id)
        if not outcome.decisions:
            dim_result = self._empty_dim_result(
                request,
                rubric,
                domain,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=all_failed,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            dim_result = dim_result.model_copy(
                update={
                    "trace": dim_result.trace.model_copy(
                        update={"total_ms": (time.perf_counter() - started) * 1000}
                    )
                }
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(dim_result)
            return dim_result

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
        dim_result = self._assemble_dim_result(
            request,
            rubric,
            domain,
            dim,
            chains_a=chains_a,
            chains_b=chains_b,
            decisions=outcome.decisions,
            feedback_report=feedback_report,
            stage_traces=collector.stage_traces(),
            failed_points=all_failed,
            guidance_text=guidance_text,
        )
        dim_result = dim_result.model_copy(
            update={
                "trace": dim_result.trace.model_copy(
                    update={"total_ms": (time.perf_counter() - started) * 1000}
                )
            }
        )
        if hooks is not None and hooks.on_dim_end is not None:
            hooks.on_dim_end(dim_result)
        return dim_result

    async def _aevaluate_dim(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        domain: Domain,
        dim: Dim,
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> DimResult:
        if control is not None:
            control.check()
        if hooks is not None and hooks.on_dim_start is not None:
            hooks.on_dim_start(dim.id)

        started = time.perf_counter()
        guidance_text = request.guidance.for_dim(dim.id)
        scale = rubric.scale

        collector = CallTraceCollector()
        run_config = self._run_config(collector, dim_id=dim.id, hooks=hooks, control=control)
        point_inputs = self._build_point_inputs(request, rubric, dim, guidance_text)

        batch_results = await self._dual_rater.abatch(
            point_inputs, config=run_config, return_exceptions=True
        )
        chains_a, chains_b, failed_points, recoveries = self._collect_point_results(
            dim, batch_results
        )
        paired_ids = {c.point_id for c in chains_a} & {c.point_id for c in chains_b}
        if not paired_ids and not recoveries:
            dim_result = self._empty_dim_result(
                request,
                rubric,
                domain,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=failed_points,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            dim_result = dim_result.model_copy(
                update={
                    "trace": dim_result.trace.model_copy(
                        update={"total_ms": (time.perf_counter() - started) * 1000}
                    )
                }
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(dim_result)
            return dim_result

        if control is not None:
            control.check()
        outcome = await reconcile.areconcile_with_isolation(
            ReconcileInput(
                package=request.package,
                chains_a=[c for c in chains_a if c.point_id in paired_ids],
                chains_b=[c for c in chains_b if c.point_id in paired_ids],
                dim=dim,
                scale=scale,
                policy=self._policy,
                single_chains=recoveries,
            ),
            adjudicator_runtime=self._adjudicator_runtime(),
            config=run_config,
        )
        all_failed = sorted(failed_points + outcome.failed_points, key=lambda f: f.point_id)
        if not outcome.decisions:
            dim_result = self._empty_dim_result(
                request,
                rubric,
                domain,
                dim,
                stage_traces=collector.stage_traces(),
                failed_points=all_failed,
                guidance_text=guidance_text,
                chains_a=chains_a,
                chains_b=chains_b,
            )
            dim_result = dim_result.model_copy(
                update={
                    "trace": dim_result.trace.model_copy(
                        update={"total_ms": (time.perf_counter() - started) * 1000}
                    )
                }
            )
            if hooks is not None and hooks.on_dim_end is not None:
                hooks.on_dim_end(dim_result)
            return dim_result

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
        dim_result = self._assemble_dim_result(
            request,
            rubric,
            domain,
            dim,
            chains_a=chains_a,
            chains_b=chains_b,
            decisions=outcome.decisions,
            feedback_report=feedback_report,
            stage_traces=collector.stage_traces(),
            failed_points=all_failed,
            guidance_text=guidance_text,
        )
        dim_result = dim_result.model_copy(
            update={
                "trace": dim_result.trace.model_copy(
                    update={"total_ms": (time.perf_counter() - started) * 1000}
                )
            }
        )
        if hooks is not None and hooks.on_dim_end is not None:
            hooks.on_dim_end(dim_result)
        return dim_result

    def _admit_request(self, request: EvaluationRequest) -> tuple[Rubric, list[tuple[Domain, Dim]]]:
        validate_package_admission(
            request.package,
            max_units=self._runtime.max_units,
            context_budget_tokens=self._runtime.context_budget_tokens,
        )
        rubric = self._resolve_rubric(request)
        targets = self._resolve_dims(request, rubric)
        unknown = request.guidance.by_dim.keys() - set(rubric.dim_ids())
        if unknown:
            raise ConfigCompileError(f"guidance.by_dim 包含未知指标 {sorted(unknown)}")
        ids = [u.id for u in request.package.units]
        for _, dim in targets:
            for point in dim.points:
                target = PromptTarget(request.package, point, rubric.scale)
                guidance = request.guidance.for_dim(dim.id)
                candidates: list[tuple[ChatPromptValue, type[BaseModel]]] = [
                    (
                        build_rater_select_prompt(
                            target,
                            self._templates["select"],
                            dim_description=dim.description,
                            guidance=guidance,
                            preview_bytes=self._runtime.select_preview_bytes,
                        ),
                        ExcludedUnits,
                    ),
                    (
                        build_rater_extraction_prompt(
                            target,
                            ids,
                            self._templates["extraction"],
                            dim_description=dim.description,
                            guidance=guidance,
                        ),
                        EvidenceUnits,
                    ),
                    (
                        build_rater_scoring_prompt(target, ids, self._templates["scoring"]),
                        RaterScore,
                    ),
                    (
                        build_adjudication_material_prompt(
                            target, set(ids), self._templates["adjudication"]
                        ),
                        AdjudicatedScore,
                    ),
                ]
                for prompt, output in candidates:
                    validate_call_budget(
                        prompt,
                        output,
                        self._runtime.context_budget_tokens,
                        output_reserve=self._runtime.output_reserve_tokens,
                    )
        return rubric, targets

    def validate_request(self, request: EvaluationRequest) -> None:
        """按实际评价的准入条件校验请求，不触发模型调用。"""
        self._admit_request(request)

    def _run_dims(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        targets: Sequence[tuple[Domain, Dim]],
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> dict[str, DimResult]:
        if len(targets) <= 1 or self._max_workers == 1:
            return {
                dim.id: self._evaluate_dim(
                    request, rubric, domain, dim, hooks=hooks, control=control
                )
                for domain, dim in targets
            }
        pool_size = min(len(targets), self._max_workers)
        executor = ThreadPoolExecutor(max_workers=pool_size)
        futures = [
            executor.submit(
                self._evaluate_dim, request, rubric, domain, dim, hooks=hooks, control=control
            )
            for domain, dim in targets
        ]
        try:
            dim_results = [future.result() for future in futures]
        except BaseException:
            executor.shutdown(wait=True, cancel_futures=True)
            raise
        executor.shutdown(wait=True)
        return {
            dim.id: dim_result for (_, dim), dim_result in zip(targets, dim_results, strict=True)
        }

    async def _arun_dims(
        self,
        request: EvaluationRequest,
        rubric: Rubric,
        targets: Sequence[tuple[Domain, Dim]],
        *,
        hooks: EvaluationHooks | None = None,
        control: ExecutionControl | None = None,
    ) -> dict[str, DimResult]:
        if len(targets) <= 1 or self._max_workers == 1:
            return {
                dim.id: await self._aevaluate_dim(
                    request, rubric, domain, dim, hooks=hooks, control=control
                )
                for domain, dim in targets
            }
        tasks = [
            asyncio.create_task(
                self._aevaluate_dim(request, rubric, domain, dim, hooks=hooks, control=control)
            )
            for domain, dim in targets
        ]
        try:
            dim_results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return {
            dim.id: dim_result for (_, dim), dim_result in zip(targets, dim_results, strict=True)
        }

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
            request: 包含三层标识、数据包、可选量规/指引与目标二级指标的请求对象。
            hooks: 可选进度钩子，接收二级指标与各阶段模型调用事件。
            cancel_token: 可选取消令牌，触发后在下次模型调用前中止并抛 `EvaluationCancelledError`。
            timeout_seconds: 可选整体截止时间（秒），超时抛 `DeadlineExceededError`。

        Returns:
            `EvaluationResult`，内含顶层状态、量表、每个二级指标的 `DimResult`、汇总与元数据。
        """
        started = time.perf_counter()
        control = ExecutionControl.from_options(
            cancel_token=cancel_token, timeout_seconds=timeout_seconds
        )
        if control is not None:
            control.check()
        rubric, targets = self._admit_request(request)
        results = self._run_dims(request, rubric, targets, hooks=hooks, control=control)
        result = self._assemble_evaluation_result(request, rubric, results)
        collector = CallTraceCollector()
        output = None
        if any(dim.points for dim in results.values()):
            config = self._run_config(collector, dim_id=None, hooks=hooks, control=control)
            output = self._finish_chain().batch(
                [OverallFeedbackInput(request.package, results)],
                config=config,
                return_exceptions=True,
            )[0]
        if control is not None:
            control.check()
        return self._with_overall(result, output, collector, started)

    async def arun(
        self,
        request: EvaluationRequest,
        *,
        hooks: EvaluationHooks | None = None,
        cancel_token: CancelToken | None = None,
        timeout_seconds: float | None = None,
    ) -> EvaluationResult:
        """异步执行一次评价请求，返回全部二级指标的评价结果；过程中不写盘。"""
        started = time.perf_counter()
        control = ExecutionControl.from_options(
            cancel_token=cancel_token, timeout_seconds=timeout_seconds
        )
        if control is not None:
            control.check()
        rubric, targets = self._admit_request(request)
        results = await self._arun_dims(request, rubric, targets, hooks=hooks, control=control)
        result = self._assemble_evaluation_result(request, rubric, results)
        collector = CallTraceCollector()
        output = None
        if any(dim.points for dim in results.values()):
            config = self._run_config(collector, dim_id=None, hooks=hooks, control=control)
            output = (
                await self._finish_chain().abatch(
                    [OverallFeedbackInput(request.package, results)],
                    config=config,
                    return_exceptions=True,
                )
            )[0]
        if control is not None:
            control.check()
        return self._with_overall(result, output, collector, started)

    def evaluate(self, package: DataPackage, dim: str | None = None) -> dict[str, DimEvaluation]:
        """兼容入口：用构造时绑定的默认任务执行评价并落盘到 `output_dir`。

        Args:
            package: DataPackage（由外部产生）。
            dim: 指定单个二级指标（原文 id，区分大小写）；缺省评当前任务下全部二级指标。

        Returns:
            {dim_id: DimEvaluation}，离线三文件视图。
        """
        if self._default_task is None:
            raise EngineConfigError(
                "当前 Engine 未绑定默认任务，无法调用 evaluate()；"
                "请用 engine.run(EvaluationRequest(...)) 显式传入量规与数据包。"
            )
        binding = self._default_task
        # package_id 是 "{task}/{submission}"，默认用后半段作为 subject_id 与落盘目录名。
        submission = package.package_id.split("/")[-1]
        request = EvaluationRequest(
            subject_id=submission,
            package=package,
            rubric=binding.rubric,
            guidance=binding.guidance,
            dims=[dim] if dim is not None else None,
        )
        result = self.run(request)
        ArtifactSink(binding.output_dir).write_result(
            result, task=binding.task_id, submission=submission
        )
        return result.to_dim_evaluations()
