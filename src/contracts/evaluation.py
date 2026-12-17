"""API 评价请求与结果契约：Engine 进程级接口的输入、输出边界模型与 JSON Schema 导出。

入参（`EvaluationRequest`）以三层标识对齐调用方业务：
- `request_id`：本次请求的唯一追踪/幂等主键（缺省自动生成），出参原样回传；
- `subject_id`：被评对象标识（例如学生 ID 或小组 ID），出参原样回传；
- `package.package_id`：本次数据快照的唯一标识，与 `unit_ids` 绑定。

出参（`EvaluationResult`）按消费视角分层组织：
- 顶层：`schema_version` / 标识 / `status` / `scale` / `dims` / `summary` / `meta`；
- 二级指标（`DimResult`）：`score`、`points`（一站拿齐分数、一致性、证据、理由与反馈）、
  `failed_points`、`fingerprints`、`audit`（教师审计）与 `trace`（成本与性能）。

同时保留 `DimEvaluation` 与 `DimResult.to_dim_evaluation()`，将新契约无损投影为离线
落盘三文件（`feedback.json` / `rater_chains.json` / `run_trace.json`）。
"""

from __future__ import annotations

import json
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from src.contracts.configuration import Guidance
from src.contracts.package import DataPackage
from src.contracts.reports import FeedbackReport, PointFeedback, RadarPoint, RaterChainsReport
from src.contracts.rubric import Rubric, Scale
from src.contracts.scoring import (
    Agreement,
    AssessmentStatus,
    FinalDecision,
    NonBlank,
    OverallFeedback,
    RaterChainResult,
    ScoreSource,
    validate_assessment,
)
from src.contracts.trace import FailedPoint, RunTrace, StageTrace

API_SCHEMA_VERSION = 4
_JSON_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"


def _default_request_id() -> str:
    return f"req-{uuid.uuid4().hex[:12]}"


def _require_non_blank(value: Any, *, field_name: str) -> Any:
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空")
    return cleaned


class EvaluationStatus(StrEnum):
    """请求级或二级指标级的评价完成状态。"""

    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class EvaluationRequest(BaseModel):
    """一次评价请求的完整 API 输入。

    `rubric` 可省略：省略时使用引擎启动时加载的默认自带量规；传入时以调用方量规为准。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[4] = 4
    request_id: str = Field(default_factory=_default_request_id)
    subject_id: str
    package: DataPackage
    rubric: Rubric | None = None
    guidance: Guidance = Field(default_factory=Guidance)
    dims: list[str] | None = None

    @field_validator("dims")
    @classmethod
    def _valid_dims(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and (not value or len(value) != len(set(value))):
            raise ValueError("dims 必须为非空、无重复的指标数组")
        return value

    @field_validator("schema_version", mode="before")
    @classmethod
    def _validate_schema_version(cls, value: Any) -> int:
        if type(value) is not int or value != API_SCHEMA_VERSION:
            raise ValueError(f"schema_version 必须为整数 {API_SCHEMA_VERSION}")
        return value

    @field_validator("request_id", mode="before")
    @classmethod
    def _validate_request_id(cls, value: Any) -> Any:
        return _require_non_blank(value, field_name="request_id")

    @field_validator("subject_id", mode="before")
    @classmethod
    def _validate_subject_id(cls, value: Any) -> Any:
        return _require_non_blank(value, field_name="subject_id")


class PointResult(BaseModel):
    """API 出参里单个观测点的完整评价结果。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    point_id: str
    point_name: str
    weight: float
    implicit: bool = False
    assessment_status: AssessmentStatus
    evidence_gap: NonBlank | None
    score: StrictInt | None
    source: ScoreSource
    agreement: Agreement
    unit_ids: list[StrictInt]
    rationale: NonBlank
    feedback: str | None
    feedback_error: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PointResult:
        validate_assessment(
            self.assessment_status, self.score, self.unit_ids, gap=self.evidence_gap
        )
        if (self.source == ScoreSource.CONSENSUS) != (self.agreement == Agreement.IDENTICAL):
            raise ValueError("决定来源与一致性不匹配")
        return self


class DimFingerprints(BaseModel):
    """单个二级指标的三类缓存/失效判据指纹（见 ADR-0005）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rubric: str
    score: str
    guidance: str


class DimAudit(BaseModel):
    """教师复核与审计视图：触发仲裁的观测点与双评委完整评价链。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    adjudicated_points: list[str] = Field(default_factory=list)
    rater_chains: list[RaterChainResult] = Field(default_factory=list)


class DimTrace(BaseModel):
    """单个二级指标的运行标识、成本与阶段耗时明细。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    total_tokens: int = Field(ge=0)
    total_ms: float = Field(ge=0)
    guidance: str = ""
    stage_traces: list[StageTrace] = Field(default_factory=list)


class EvaluationMeta(BaseModel):
    """全请求共享的可追溯元数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    engine_version: str
    configs_fingerprint: str
    models: dict[str, str] = Field(default_factory=dict)
    prompt_fingerprints: dict[str, str] = Field(default_factory=dict)


class DimEvaluation(BaseModel):
    """离线落盘的三文件视图（`feedback.json` / `rater_chains.json` / `run_trace.json`）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dim_id: str
    feedback_report: FeedbackReport
    rater_chains_report: RaterChainsReport
    run_trace: RunTrace


class DimResult(BaseModel):
    """API 出参里单个二级指标的完整结果。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dim_id: str
    dim_name: str
    domain_id: str
    domain_name: str
    status: EvaluationStatus
    score: float | None
    evidence_coverage: float = Field(default=0, ge=0, le=1)
    scored_points: int = Field(default=0, ge=0)
    insufficient_evidence_points: int = Field(default=0, ge=0)
    points: dict[str, PointResult]
    failed_points: list[FailedPoint] = Field(default_factory=list)
    fingerprints: DimFingerprints
    audit: DimAudit
    trace: DimTrace

    def to_feedback_report(self) -> FeedbackReport:
        """投影为离线产物 `feedback.json` 的结构。"""
        sorted_points = [self.points[pid] for pid in sorted(self.points)]
        return FeedbackReport(
            dim_score=self.score,
            evidence_coverage=self.evidence_coverage,
            scored_points=self.scored_points,
            insufficient_evidence_points=self.insufficient_evidence_points,
            radar=[
                RadarPoint(point_id=p.point_id, score=p.score)
                for p in sorted_points
                if p.score is not None
            ],
            points={
                p.point_id: PointFeedback(
                    final_score=p.score,
                    assessment_status=p.assessment_status,
                    evidence_gap=p.evidence_gap,
                    source=p.source,
                    agreement=p.agreement,
                    implicit=p.implicit,
                    unit_ids=list(p.unit_ids),
                    feedback=p.feedback,
                    feedback_error=p.feedback_error,
                )
                for p in sorted_points
            },
        )

    def to_rater_chains_report(self) -> RaterChainsReport:
        """投影为离线产物 `rater_chains.json` 的结构。"""
        sorted_points = [self.points[pid] for pid in sorted(self.points)]
        return RaterChainsReport(
            chains=list(self.audit.rater_chains),
            final_decisions=[
                FinalDecision(
                    point_id=p.point_id,
                    final_score=p.score,
                    assessment_status=p.assessment_status,
                    evidence_gap=p.evidence_gap,
                    source=p.source,
                    agreement=p.agreement,
                    implicit=p.implicit,
                    unit_ids=list(p.unit_ids),
                    rationale=p.rationale,
                )
                for p in sorted_points
            ],
        )

    def to_run_trace(self, meta: EvaluationMeta) -> RunTrace:
        """投影为离线产物 `run_trace.json` 的结构。"""
        return RunTrace(
            run_id=self.trace.run_id,
            configs_ref=meta.configs_fingerprint,
            engine_version=meta.engine_version,
            models=dict(meta.models),
            prompt_fingerprints=dict(meta.prompt_fingerprints),
            dim_id=self.dim_id,
            total_tokens=self.trace.total_tokens,
            total_ms=self.trace.total_ms,
            adjudicated_points=list(self.audit.adjudicated_points),
            stage_traces=list(self.trace.stage_traces),
            failed_points=list(self.failed_points),
            guidance=self.trace.guidance,
            guidance_fingerprint=self.fingerprints.guidance,
            rubric_fingerprint=self.fingerprints.rubric,
            score_fingerprint=self.fingerprints.score,
        )

    def to_dim_evaluation(self, meta: EvaluationMeta) -> DimEvaluation:
        """投影为离线落盘三文件视图 `DimEvaluation`。"""
        return DimEvaluation(
            dim_id=self.dim_id,
            feedback_report=self.to_feedback_report(),
            rater_chains_report=self.to_rater_chains_report(),
            run_trace=self.to_run_trace(meta),
        )


class EvaluationSummary(BaseModel):
    """一次评价请求的汇总统计。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_points: int = Field(default=0, ge=0)
    scored_points: int = Field(default=0, ge=0)
    insufficient_evidence_points: int = Field(default=0, ge=0)
    failed_points: int = Field(default=0, ge=0)
    total_dims: int = Field(ge=0)
    completed_dims: int = Field(ge=0)
    partial_dims: int = Field(ge=0)
    failed_dims: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    total_ms: float = Field(ge=0)


class EvaluationResult(BaseModel):
    """一次评价请求的完整 API 输出。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[4] = 4
    request_id: str
    subject_id: str
    package_id: str
    rubric_id: str
    status: EvaluationStatus
    scale: Scale
    dims: dict[str, DimResult]
    overall_feedback: OverallFeedback | None = None
    overall_feedback_error: str | None = None
    stage_traces: list[StageTrace] = Field(default_factory=list)
    summary: EvaluationSummary
    meta: EvaluationMeta

    def to_dim_evaluations(self) -> dict[str, DimEvaluation]:
        """将全部二级指标结果投影为离线三文件视图字典。"""
        return {
            dim_id: dim_result.to_dim_evaluation(self.meta)
            for dim_id, dim_result in self.dims.items()
        }


def _with_schema_header(schema: dict[str, Any], *, schema_id: str) -> dict[str, Any]:
    return {
        "$schema": _JSON_SCHEMA_DRAFT,
        "$id": schema_id,
        "x-schema-version": API_SCHEMA_VERSION,
        **schema,
    }


def evaluation_request_schema() -> dict[str, Any]:
    """生成 `EvaluationRequest` 的 JSON Schema（Draft 2020-12）。"""
    return _with_schema_header(
        EvaluationRequest.model_json_schema(),
        schema_id=f"mas://schemas/v{API_SCHEMA_VERSION}/evaluation_request.schema.json",
    )


def evaluation_result_schema() -> dict[str, Any]:
    """生成 `EvaluationResult` 的 JSON Schema（Draft 2020-12）。"""
    return _with_schema_header(
        EvaluationResult.model_json_schema(),
        schema_id=f"mas://schemas/v{API_SCHEMA_VERSION}/evaluation_result.schema.json",
    )


def export_api_schemas(output_dir: Path | str) -> tuple[Path, Path]:
    """将 `EvaluationRequest` 与 `EvaluationResult` 的 JSON Schema 导出到指定目录。"""
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    req_path = target_dir / "evaluation_request.schema.json"
    res_path = target_dir / "evaluation_result.schema.json"
    req_path.write_text(
        json.dumps(evaluation_request_schema(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    res_path.write_text(
        json.dumps(evaluation_result_schema(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return req_path, res_path
