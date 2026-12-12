"""
trace schema：轻量 trace，只记成本与性能。

  LLM 调用 -> StageTrace （stage/rater/code/llm_calls/tokens/ms）
  StageTrace[] -> RunTrace （一次二级指标评价的汇总，run_trace.json 的内容）

每次评价新建一个 `CallTraceCollector`（`src/agents/tracing.py`）随调用的 callbacks 传下去，
按每次调用的 metadata 记一条 StageTrace；各阶段函数本身不感知 trace。

只记成本/性能，不含决策数据。设计不变式：所有模型均为冻结的 pydantic 模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# ── StageTrace ─────────────────────────────────────────────────────────────


class StageTrace(BaseModel):
    """单个流水线阶段的成本/性能记录。

    Attributes：
        stage: 阶段名称（例如 "select"、"extract"、"score"、
               "adjudicate"、"feedback"）。
        rater: 该阶段所属的评分代理（例如 "rater_1"、仲裁的 "rater_3"）；
               非 rater 相关阶段为 None。
        code: 该次调用针对的观测点 code（如 "A1-1"）；跨观测点的阶段为 None。
        llm_calls: 该阶段发起的 LLM 调用次数。
        tokens: 该阶段消耗的 token 总数。
        ms: 该阶段耗时（毫秒）。"""

    model_config = ConfigDict(frozen=True)

    stage: str
    rater: str | None
    code: str | None
    llm_calls: int = Field(ge=0)
    tokens: int = Field(ge=0)
    ms: float = Field(ge=0)


# ── FailedCode ─────────────────────────────────────────────────────────────


class FailedCode(BaseModel):
    """评价失败被隔离的一个观测点。"""

    model_config = ConfigDict(frozen=True)

    code: str
    error: str


# ── RunTrace ───────────────────────────────────────────────────────────────


class RunTrace(BaseModel):
    """一次二级指标评价运行的成本/性能汇总（run_trace.json 的内容）。

    Attributes：
        run_id: 此次评价运行的唯一标识符。
        configs_ref: 所用配置根目录的引用。
        dim: 被评价的二级指标标识符。
        total_tokens: 全部阶段的 token 总数。
        total_ms: 全部阶段的耗时总和（毫秒）。
        adjudicated_codes: 触发了 Rater3 仲裁的观测点 code 列表。
        stage_traces: 每次 LLM 调用一条（stage/rater/code/llm_calls/tokens/ms），
            total_tokens/total_ms 是其汇总。
        failed_codes: 评价失败被隔离的观测点，每条一个 FailedCode；
            该维度未产出 FinalDecision，其余维度不受影响照常产出。
        guidance: 注入该 dim 的评阅指引**全文**（全局段 + 该 dim 条目），无则空串。
            存全文而不只存指纹：指纹只能说"变了"，答不了"当时写的是什么"，
            而后者恰是教师调指引时唯一想对比的东西。教师不用 git，
            configs/ 的历史对他们不存在，产物里不记就是真的丢了。
        guidance_fingerprint: 上面那段全文的指纹，用于快速判两次跑是不是同一版；
            无指引时为空串。
        rubric_fingerprint: 这次用的量规的指纹（算在规范化结构上，见
            `src/fingerprints.py`）。答的是「**评分标准**变没变」。
        score_fingerprint: 该 dim 下各观测点 final_score + source 的指纹。
            答的是「**结果**变没变」，是教师改判失效判定的依据。
            两者都会让界面打上「结果已过期」，但原因必须能分开说。
            一个观测点都没评出来时为空串。"""

    model_config = ConfigDict(frozen=True)

    run_id: str
    configs_ref: str
    dim: str
    total_tokens: int
    total_ms: float
    adjudicated_codes: list[str]
    stage_traces: list[StageTrace]
    failed_codes: list[FailedCode] = Field(default_factory=list)
    guidance: str = ""
    guidance_fingerprint: str = ""
    rubric_fingerprint: str = ""
    score_fingerprint: str = ""
