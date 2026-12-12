"""
Prompt 构造器：把 typed contract 映射为各阶段模板可渲染的 Jinja2 上下文并渲染。

每个构造器接收 `PromptTarget` 与阶段特有输入，提取模板期望的上下文变量，调用
render_prompt() 返回渲染后的字符串。

此处不硬编码任何 rubric trait 名称、dimension code、分数值或 policy 阈值——所有
domain 值都来自 contract 对象与运行时从 configs/ 解析出的 RubricSnapshot。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from src.contracts.package import DataPackage
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.providers.prompt_loader import render_prompt


@dataclass(frozen=True)
class PromptTarget:
    """各阶段构造提示词共享的评价对象：数据包、观测点定义与量表档位标签。"""

    package: DataPackage
    dimension: dict[str, Any]
    scale_levels: dict[int, str]


def _dimension_anchor_entries(
    dim: dict[str, Any], scale_levels: dict[int, str]
) -> list[dict[str, Any]]:
    """把观测点的 anchors 与量表档位标签合成锚点行 [{rank, label, text}]，按档位从高到低。

    档位标签（优秀/良好/…）来自量表、锚点正文来自观测点，渲染成 `4（优秀）：…`；
    量规里没写标签时退化成裸的 `4：…`。锚点全档非空由量规校验保证，这里不兜底。"""
    return [
        {
            "rank": rank,
            "label": f"（{label}）" if (label := str(scale_levels.get(rank, "")).strip()) else "",
            "text": text,
        }
        for rank, anchor_text in sorted(dim.get("anchors", {}).items(), reverse=True)
        if (text := str(anchor_text).strip())
    ]


def _units_by_ids(package: DataPackage, unit_ids: Sequence[int]) -> list[dict[str, Any]]:
    """按给定编号顺序返回 [{id, type, markdown}]，跳过 package 中不存在的编号。"""
    lookup = {unit.id: unit for unit in package.units}
    return [
        {"id": unit.id, "type": unit.type, "markdown": unit.markdown}
        for unit_id in unit_ids
        if (unit := lookup.get(unit_id)) is not None
    ]


def _preview_by_bytes(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数截断预览，而非字符数——中文字符按字符切会让预览远超预期长度。
    忽略被截断处的半个多字节字符，不做完整性校验（纯展示用途）。"""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def build_rater_select_prompt(
    target: PromptTarget,
    template: ChatPromptTemplate,
    *,
    indicator_description: str,
    guidance: str,
    preview_bytes: int = 200,
) -> str:
    """为 select 阶段构建 prompt：给模型「unit_id + 每段前若干字节」做首轮相关性扫描。

    `guidance` 不给默认值——漏传会立刻暴露，避免教师写的指引静默没进 prompt；无指引传空串。
    """
    units = [
        {
            "id": unit.id,
            "type": unit.type,
            "preview": _preview_by_bytes(unit.markdown, preview_bytes),
        }
        for unit in target.package.units
    ]
    context = {
        "dimension_name": target.dimension.get("name", target.dimension.get("code", "")),
        "dimension_anchors": _dimension_anchor_entries(target.dimension, target.scale_levels),
        "indicator_description": indicator_description,
        "guidance": guidance,
        "units": units,
    }
    return render_prompt(template, context)


def build_rater_extraction_prompt(
    target: PromptTarget,
    selected_unit_ids: Sequence[int],
    template: ChatPromptTemplate,
    *,
    indicator_description: str,
    guidance: str,
) -> str:
    """为 extract 阶段构建 prompt：给模型 select 阶段选中 unit 的全文，要求返回证据编号。

    `guidance` 同 select，无指引传空串。
    """
    context = {
        "dimension_name": target.dimension.get("name", target.dimension.get("code", "")),
        "dimension_anchors": _dimension_anchor_entries(target.dimension, target.scale_levels),
        "indicator_description": indicator_description,
        "guidance": guidance,
        "units": _units_by_ids(target.package, selected_unit_ids),
    }
    return render_prompt(template, context)


def build_rater_scoring_prompt(
    target: PromptTarget,
    evidence_unit_ids: Sequence[int],
    template: ChatPromptTemplate,
) -> str:
    """为 score 阶段构建 prompt：给模型 extract 阶段确认的证据单元全文 + 量规锚点。"""
    context = {
        "dimension_name": target.dimension.get("name", target.dimension.get("code", "")),
        "dimension_anchors": _dimension_anchor_entries(target.dimension, target.scale_levels),
        "units": _units_by_ids(target.package, evidence_unit_ids),
    }
    return render_prompt(template, context)


def build_adjudication_prompt(
    target: PromptTarget,
    chain_a: RaterChainResult,
    chain_b: RaterChainResult,
    *,
    template: ChatPromptTemplate,
) -> str:
    """为 adjudicate 阶段构建 prompt：Rater3 看双链证据、判档理由与完整原文（不含分数和置信度）。"""
    context = {
        "dimension_name": target.dimension.get("name", target.dimension.get("code", "")),
        "dimension_anchors": _dimension_anchor_entries(target.dimension, target.scale_levels),
        "units": [
            {"id": unit.id, "type": unit.type, "markdown": unit.markdown}
            for unit in target.package.units
        ],
        "raters_evidence": [
            {
                "rater_id": chain.rater_id,
                "evidence_unit_ids": list(chain.evidence_unit_ids),
                "rationale": chain.score.rationale,
            }
            for chain in (chain_a, chain_b)
        ],
    }
    return render_prompt(template, context)


def build_feedback_prompt(
    target: PromptTarget,
    decision: FinalDecision,
    template: ChatPromptTemplate,
) -> str:
    """为 feedback 阶段构建 prompt：给模型最终分、定分理由、引用证据全文与量规锚点。"""
    context = {
        "dimension_name": target.dimension.get("name", target.dimension.get("code", "")),
        "dimension_anchors": _dimension_anchor_entries(target.dimension, target.scale_levels),
        "final_score": decision.final_score,
        "rationale": decision.rationale,
        "units": _units_by_ids(target.package, decision.unit_ids),
    }
    return render_prompt(template, context)
