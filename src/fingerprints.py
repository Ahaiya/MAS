"""指纹：回答「这两次是不是同一个东西」。

两种指纹，答的是两个不同的问题，界面上必须能分开说：

  rubric_fingerprint —— **评分标准**变没变。变了 → 这份结果是旧量规跑的，需要重跑。
  score_fingerprint  —— **结果**变没变。变了 → 教师挂在上面的改判要重新确认。

两者都算在**规范化后的结构**上，不算在文件字节上——改个缩进、动一行注释不该让
全班结果标过期。见 ADR-0005 与 ADR-0008。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.contracts.rubric import Dim, Scale

_DIGEST_CHARS = 16
RUBRIC_FINGERPRINT_VERSION = 2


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


def score_fingerprint(scores: Mapping[str, tuple[int, str]]) -> str:
    """分数层指纹：`{point_id: (final_score, source)}`；无分数时返回空串。"""
    if not scores:
        return ""
    return digest({point_id: [int(value[0]), str(value[1])] for point_id, value in scores.items()})
