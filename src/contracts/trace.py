"""
trace schema：轻量 trace，只记成本与性能。

  LLM 调用 -> StageTrace （stage/rater/point_id/llm_calls/tokens/ms）
  StageTrace[] -> RunTrace （一次二级指标评价的汇总，run_trace.json 的内容）

每次评价新建一个 `CallTraceCollector`（`src/agents/tracing.py`）随调用的 callbacks 传下去，
按每次调用的 metadata 记一条 StageTrace；各阶段函数本身不感知 trace。

只记成本/性能，不含决策数据。设计不变式：所有模型均为冻结的 pydantic 模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ARTIFACT_SCHEMA_VERSION = 3


class StageTrace(BaseModel):
    """单个流水线阶段的成本/性能记录。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["completed", "skipped", "failed"] = "completed"
    stage: str
    rater: str | None
    point_id: str | None
    llm_calls: int = Field(ge=0)
    tokens: int = Field(ge=0)
    ms: float = Field(ge=0)


class FailedPoint(BaseModel):
    """评价失败被隔离的一个观测点。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    point_id: str
    code: str = "EVALUATION_ERROR"
    error: str


class RunTrace(BaseModel):
    """一次二级指标评价运行的成本/性能汇总（run_trace.json 的内容）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[3] = 3
    run_id: str
    configs_ref: str
    engine_version: str = ""
    models: dict[str, str] = Field(default_factory=dict)
    prompt_fingerprints: dict[str, str] = Field(default_factory=dict)
    dim_id: str
    total_tokens: int
    total_ms: float
    adjudicated_points: list[str]
    stage_traces: list[StageTrace]
    failed_points: list[FailedPoint] = Field(default_factory=list)
    guidance: str = ""
    guidance_fingerprint: str = ""
    rubric_fingerprint: str = ""
    score_fingerprint: str = ""
