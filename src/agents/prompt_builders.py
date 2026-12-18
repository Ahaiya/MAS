"""构造各阶段的模型可见数据，并以 JSON 注入 Human 消息。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.prompt_values import ChatPromptValue
from langchain_core.prompts import ChatPromptTemplate

from src.contracts.errors import EvidenceOutOfBoundsError
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Point, Scale
from src.contracts.scoring import FinalDecision, RaterChainResult
from src.providers.prompt_loader import render_prompt


@dataclass(frozen=True)
class PromptTarget:
    """一个观测点及其量规和材料。"""

    package: DataPackage
    point: Point
    scale: Scale


def visible_unit(unit: Unit) -> dict[str, Any]:
    """只投影可供模型判断的字段。"""
    return unit.model_dump(
        mode="json", include={"id", "type", "markdown", "actor", "event_id", "occurred_at"}
    )


def _units(package: DataPackage, ids: Sequence[int]) -> list[dict[str, Any]]:
    if not set(ids) <= {u.id for u in package.units}:
        raise EvidenceOutOfBoundsError("提示词引用了数据包中不存在的材料编号")
    return [visible_unit(u) for u in package.units if u.id in ids]


def model_context(package: DataPackage, ids: Sequence[int]) -> dict[str, Any]:
    """提供明确的作品可见范围，过程材料不会推断完整性。"""
    return {
        **package.context.model_dump(mode="json"),
        "whole_artifact_visible": (
            package.context.target == "artifact"
            and package.context.artifact_scope == "complete"
            and bool(package.units)
            and set(ids) == {u.id for u in package.units}
        ),
    }


def render_payload(template: ChatPromptTemplate, payload: dict[str, Any]) -> ChatPromptValue:
    """将阶段白名单数据一次序列化后渲染消息。"""
    return render_prompt(template, {"payload_json": json.dumps(payload, ensure_ascii=False)})


def _payload(target: PromptTarget, ids: Sequence[int]) -> dict[str, Any]:
    return {
        "context": model_context(target.package, ids),
        "point": {
            "name": target.point.name,
            "levels": [
                {"rank": rank, "label": target.scale.levels[rank], "descriptor": descriptor}
                for rank, descriptor in sorted(target.point.descriptors.items(), reverse=True)
            ],
        },
        "units": _units(target.package, ids),
    }


def build_rater_select_prompt(
    target: PromptTarget,
    template: ChatPromptTemplate,
    *,
    dim_description: str,
    guidance: str,
    preview_bytes: int = 400,
) -> ChatPromptValue:
    """将完整预览与截断预览分栏提供，只允许从完整预览中排除明确无关项。"""
    payload = _payload(target, [])
    payload.pop("units")
    payload.update(dim_description=dim_description, guidance=guidance)
    excludable_previews = []
    locked_previews = []
    for unit in target.package.units:
        data = visible_unit(unit)
        body = data.pop("markdown").encode("utf-8")
        truncated = len(body) > preview_bytes
        data.update(
            preview=body[:preview_bytes].decode("utf-8", errors="ignore"),
            truncated=truncated,
        )
        if truncated:
            locked_previews.append(data)
        else:
            excludable_previews.append(data)
    payload["excludable_unit_ids"] = [item["id"] for item in excludable_previews]
    payload["excludable_previews"] = excludable_previews
    payload["locked_previews"] = locked_previews
    return render_payload(template, payload)


def build_rater_extraction_prompt(
    target: PromptTarget,
    selected_unit_ids: Sequence[int],
    template: ChatPromptTemplate,
    *,
    dim_description: str,
    guidance: str,
) -> ChatPromptValue:
    """提供候选全文和检索指引。"""
    payload = _payload(target, selected_unit_ids)
    payload.update(dim_description=dim_description, guidance=guidance)
    return render_payload(template, payload)


def build_rater_scoring_prompt(
    target: PromptTarget,
    evidence_unit_ids: Sequence[int],
    template: ChatPromptTemplate,
) -> ChatPromptValue:
    """仅提供当前观测点和本链提取全文。"""
    return render_payload(template, _payload(target, evidence_unit_ids))


def build_adjudication_prompt(
    target: PromptTarget,
    chain_a: RaterChainResult,
    chain_b: RaterChainResult | None,
    *,
    template: ChatPromptTemplate,
) -> ChatPromptValue:
    """提供全文和匿名引用并集，隐藏原评分、身份和理由。"""
    cited = set(chain_a.decision.supporting_unit_ids)
    if chain_b is not None:
        cited |= set(chain_b.decision.supporting_unit_ids)
    return build_adjudication_material_prompt(target, cited, template)


def build_adjudication_material_prompt(
    target: PromptTarget, cited: set[int], template: ChatPromptTemplate
) -> ChatPromptValue:
    """按整包和匿名引用集合构造仲裁消息，供执行与准入共用。"""
    payload = _payload(target, [u.id for u in target.package.units])
    payload["cited_unit_ids"] = [u.id for u in target.package.units if u.id in cited]
    return render_payload(template, payload)


def build_feedback_prompt(
    target: PromptTarget,
    decision: FinalDecision,
    template: ChatPromptTemplate,
) -> ChatPromptValue:
    """提供最终状态、缺口、理由及其引用材料。"""
    payload = _payload(target, decision.unit_ids)
    payload["decision"] = {
        "assessment_status": decision.assessment_status,
        "score": decision.final_score,
        "rationale": decision.rationale,
        "evidence_gap": decision.evidence_gap,
    }
    return render_payload(template, payload)
