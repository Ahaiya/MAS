"""指纹：回答「这两次是不是同一个东西」。

四类指纹各自回答不同问题：
  rubric_fingerprint  —— **评分标准**变没变。变了 → 需要重跑。
  score_fingerprint   —— **结果**变没变。变了 → 教师挂在上面的改判要重新确认。
  prompt_fingerprint  —— **单阶段提示词**变没变。
  configs_fingerprint —— **引擎运行配置（仲裁策略 + 提示词 + 模型 id）**变没变。

全部算在**规范化后的结构**上，不算在文件字节或路径上——改缩进、挪配置目录不该让
结果被判为过期。见 ADR-0005 与 ADR-0008。"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.prompts import ChatPromptTemplate

    from src.contracts.configuration import AdjudicationPolicy
    from src.contracts.rubric import Dim, Scale

_DIGEST_CHARS = 16
RUBRIC_FINGERPRINT_VERSION = 2
CONFIGS_FINGERPRINT_VERSION = 2


def engine_version() -> str:
    """返回当前 MAS 引擎包版本号（来自项目元数据）。"""
    try:
        return importlib.metadata.version("mas")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0-dev"


def digest(payload: Any) -> str:
    """对任意可 JSON 序列化的结构求指纹，键序固定。"""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


def rubric_fingerprint(dim: Dim, scale: Scale) -> str:
    """量规指纹（v2）：按 dim 子树加上量表计算（ADR-0005、ADR-0008）。

    覆盖 `dim.description`、`scale` 与每个观测点的 `id` / `name` / `weight` /
    `implicit` / `descriptors`。排除 `dim.id` 与 `dim.name`（不进 prompt 或计算）。"""
    return digest(
        {
            "version": RUBRIC_FINGERPRINT_VERSION,
            "description": dim.description,
            "scale": {
                "min": scale.min,
                "max": scale.max,
                "levels": {str(rank): text for rank, text in scale.levels.items()},
            },
            "points": sorted(
                (
                    {
                        "id": point.id,
                        "name": point.name,
                        "weight": float(point.weight),
                        "implicit": point.implicit,
                        "descriptors": {
                            str(rank): text for rank, text in point.descriptors.items()
                        },
                    }
                    for point in dim.points
                ),
                key=lambda p: str(p["id"]),
            ),
        }
    )


def score_fingerprint(
    scores: Mapping[str, tuple[int | None, str]], *, failed_points: list[str] | None = None
) -> str:
    """v4 结果指纹包括可评分、缺证与技术失败的边界。"""
    return "v4:" + digest(
        {
            "points": {
                point_id: {
                    "status": "scored" if score is not None else "insufficient_evidence",
                    "score": score,
                    "source": source,
                }
                for point_id, (score, source) in scores.items()
            },
            "failed_points": sorted(failed_points or []),
        }
    )


def prompt_fingerprint(
    template: ChatPromptTemplate, *, tool_schema: Mapping[str, Any] | None = None
) -> str:
    """单阶段提示词模板指纹：按消息角色与模板原文规范化计算。"""
    entries: list[dict[str, str]] = []
    for message in template.messages:
        prompt_obj = getattr(message, "prompt", None)
        body = getattr(prompt_obj, "template", None)
        entries.append(
            {
                "kind": type(message).__name__,
                "template": str(body) if body is not None else repr(message),
            }
        )
    return digest({"messages": entries, "tool_schema": tool_schema})


def configs_fingerprint(
    *,
    policy: AdjudicationPolicy,
    prompt_fingerprints: Mapping[str, str],
    models: Mapping[str, str],
    runtime: Mapping[str, Any] | None = None,
    model_parameters: Mapping[str, Any] | None = None,
    tool_schemas: Mapping[str, Any] | None = None,
) -> str:
    """引擎配置综合指纹：覆盖仲裁策略、各阶段提示词指纹与各角色模型 id。"""
    return digest(
        {
            "version": CONFIGS_FINGERPRINT_VERSION,
            "runtime": dict(runtime or {}),
            "model_parameters": dict(model_parameters or {}),
            "tool_schemas": dict(tool_schemas or {}),
            "policy": policy.model_dump(mode="json"),
            "prompt_fingerprints": dict(sorted(prompt_fingerprints.items())),
            "models": dict(sorted(models.items())),
        }
    )
