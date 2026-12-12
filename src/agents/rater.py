"""
单 Rater 完整链：select → extract → score，产出 RaterChainResult。

一个 Rater 三趟共用同一个 provider（raters.rater_N），不拆分；取证与评分是两次
独立 LLM 调用，保证证据先于分数生成。模型引用证据只能返回已存在的单元编号——
select 阶段越界编号静默过滤（只是候选范围，不是证据主张），extract/score 阶段
越界编号直接拒绝（消除自由复述 + 模糊匹配）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from src.agents.llm_json import call_llm, coerce_int_ids, reject_out_of_bounds
from src.agents.prompt_builders import (
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.configuration import RubricSnapshot
from src.contracts.package import DataPackage
from src.contracts.scoring import DimensionScore, RaterChainResult
from src.providers.base import BaseProvider
from src.providers.prompt_loader import PromptTemplate

_SELECT_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["selected_unit_ids"],
    "properties": {"selected_unit_ids": {"type": "array", "items": {"type": "integer"}}},
}
_EXTRACTION_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["evidence_unit_ids"],
    "properties": {"evidence_unit_ids": {"type": "array", "items": {"type": "integer"}}},
}
_SCORING_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["proposed_score"],
    "properties": {
        "proposed_score": {"type": "integer"},
        "supporting_unit_ids": {"type": "array", "items": {"type": "integer"}},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
}

DEFAULT_SELECT_PREVIEW_BYTES = 200


def select(
    package: DataPackage,
    dimension: dict[str, Any],
    rubric: RubricSnapshot,
    provider: BaseProvider,
    template: PromptTemplate,
    rater_id: str,
    indicator_description: str,
    guidance: str,
    preview_bytes: int = DEFAULT_SELECT_PREVIEW_BYTES,
) -> list[int]:
    """看「unit_id + 每段前若干字节」选出与该观测点相关的unit_id（粗筛）。

    模型幻觉出的编号会被静默过滤——这一步只是缩小候选范围，不是证据主张。

    `guidance` 是教师写的评阅指引（无则空串），与 `indicator_description` 并列：
    都是「判相关性」的背景，都不进判档阶段。"""
    code = str(dimension["code"])
    prompt_text = build_rater_select_prompt(
        package,
        dimension,
        rubric.scale_levels,
        template,
        preview_bytes=preview_bytes,
        indicator_description=indicator_description,
        guidance=guidance,
    )
    data = call_llm(
        provider,
        prompt_text,
        _SELECT_OUTPUT_SCHEMA,
        node_id="node_rater_select",
        stage_name="select",
        code=code,
        rater_id=rater_id,
        template=template,
    )
    candidate_ids = coerce_int_ids(data.get("selected_unit_ids"))
    valid_ids = {unit.id for unit in package.units}
    return [uid for uid in candidate_ids if uid in valid_ids]


def extract(
    package: DataPackage,
    selected_unit_ids: Sequence[int],
    dimension: dict[str, Any],
    rubric: RubricSnapshot,
    provider: BaseProvider,
    template: PromptTemplate,
    rater_id: str,
    indicator_description: str,
    guidance: str,
) -> list[int]:
    """选中unit 全文 → 证据，返回其中真正构成证据的unit_id。

    只有 select 阶段展示过的unit 才在有效范围内；越界编号直接拒绝。
    `guidance` 同 select：教师的评阅指引，无则空串。"""
    code = str(dimension["code"])
    prompt_text = build_rater_extraction_prompt(
        package,
        selected_unit_ids,
        dimension,
        rubric.scale_levels,
        template,
        indicator_description=indicator_description,
        guidance=guidance,
    )
    data = call_llm(
        provider,
        prompt_text,
        _EXTRACTION_OUTPUT_SCHEMA,
        node_id="node_rater_extract",
        stage_name="extract",
        code=code,
        rater_id=rater_id,
        template=template,
    )
    evidence_ids = coerce_int_ids(data.get("evidence_unit_ids"))
    reject_out_of_bounds(evidence_ids, set(selected_unit_ids), rater_id=rater_id, stage="extract")
    return evidence_ids


def score(
    package: DataPackage,
    evidence_unit_ids: Sequence[int],
    dimension: dict[str, Any],
    rubric: RubricSnapshot,
    provider: BaseProvider,
    template: PromptTemplate,
    rater_id: str,
) -> DimensionScore:
    """证据 + 锚点 → DimensionScore。

    supporting_unit_ids 只能引用 extract 阶段已确认的证据编号；越界直接拒绝。"""
    code = str(dimension["code"])
    prompt_text = build_rater_scoring_prompt(
        package, evidence_unit_ids, dimension, rubric.scale_levels, template
    )
    data = call_llm(
        provider,
        prompt_text,
        _SCORING_OUTPUT_SCHEMA,
        node_id="node_rater_score",
        stage_name="score",
        code=code,
        rater_id=rater_id,
        template=template,
    )

    scale_min, scale_max = rubric.scale_min, rubric.scale_max
    raw_score = int(data.get("proposed_score", scale_min))
    score_val = max(scale_min, min(scale_max, raw_score))

    supporting_unit_ids = coerce_int_ids(data.get("supporting_unit_ids"))
    reject_out_of_bounds(
        supporting_unit_ids, set(evidence_unit_ids), rater_id=rater_id, stage="score"
    )

    return DimensionScore(
        score=score_val,
        supporting_unit_ids=supporting_unit_ids,
        rationale=str(data.get("rationale", "")),
        confidence=float(data.get("confidence", 0.7)),
    )


def run_chain(
    package: DataPackage,
    code: str,
    rubric: RubricSnapshot,
    provider: BaseProvider,
    select_template: PromptTemplate,
    extraction_template: PromptTemplate,
    scoring_template: PromptTemplate,
    rater_id: str,
    guidance: str,
    preview_bytes: int = DEFAULT_SELECT_PREVIEW_BYTES,
) -> RaterChainResult:
    """跑完一个 Rater 对一个观测点的完整链：select → extract → score。

    `guidance` **不给默认值**：给了就多一条能静默丢掉教师指引的路径——
    宁可炸，不要教师写了却没进 prompt。没有指引时显式传空串。"""
    dimension = rubric.get_dimension(code)
    if dimension is None:
        raise ValueError(f"观测点 '{code}' 不在量规里")

    # 指标解释只进选段与取证：这两步判的是「相关不相关」，多给背景是净收益；
    # 判档阶段它会和锚点抢判档依据，放大两位评委的分歧，故不注入。
    selected_unit_ids = select(
        package,
        dimension,
        rubric,
        provider,
        select_template,
        rater_id,
        preview_bytes=preview_bytes,
        indicator_description=rubric.indicator_description,
        guidance=guidance,
    )
    evidence_unit_ids = extract(
        package,
        selected_unit_ids,
        dimension,
        rubric,
        provider,
        extraction_template,
        rater_id,
        indicator_description=rubric.indicator_description,
        guidance=guidance,
    )
    dimension_score = score(
        package, evidence_unit_ids, dimension, rubric, provider, scoring_template, rater_id
    )

    return RaterChainResult(
        rater_id=rater_id,
        code=code,
        selected_unit_ids=selected_unit_ids,
        evidence_unit_ids=evidence_unit_ids,
        score=dimension_score,
    )
