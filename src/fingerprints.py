"""指纹：回答「这两次是不是同一个东西」。

两种指纹，答的是两个不同的问题，界面上必须能分开说：

  rubric_fingerprint —— **评分标准**变没变。变了 → 这份结果是旧量规跑的，需要重跑。
  score_fingerprint  —— **结果**变没变。变了 → 教师挂在上面的改判要重新确认。

两者都算在**规范化后的结构**上，不算在文件字节上——改个缩进、动一行注释不该让
全班结果标过期。

不用 run_id 当「结果变没变」的判据：它每次重跑必是新 uuid，等价于「重跑必失效」，
实际效果是逼得教师不敢重跑。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只为类型：避免 contracts ↔ fingerprints 的运行时循环导入
    from src.contracts.configuration import RubricSnapshot

# 截断长度：16 个十六进制字符 = 64 bit。指纹只用于相等比较（非抗对抗场景），
# 完整摘要在产物 JSON 与界面上都太长。
_DIGEST_CHARS = 16


def digest(payload: Any) -> str:
    """对任意可 JSON 序列化的结构求指纹，键序固定。

    `sort_keys` + 固定分隔符是「规范化」的全部内容：同样的结构无论以什么顺序
    构造出来，指纹一致。`ensure_ascii=False` 让中文按原样参与哈希（只要两侧
    一致就行，这里选可读的那个）。"""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


def rubric_fingerprint(rubric: RubricSnapshot) -> str:
    """量规指纹：覆盖 indicator_description、scale、每个观测点的 code/name/weight/anchors。

    **排除 `dim_name`**——它只被读进快照，从不进任何 prompt 或计算，改个显示名
    不该触发过期。将来加纯展示字段同理排除，判据是「这个字段进没进 prompt 或
    进没进算式」。`dim_id` 同样不进：它是这份量规的身份（也是文件名），
    不是它的内容。"""
    return digest(
        {
            "indicator_description": rubric.indicator_description,
            "scale": {
                "min": rubric.scale_min,
                "max": rubric.scale_max,
                "levels": {str(rank): text for rank, text in rubric.scale_levels.items()},
            },
            "dimensions": sorted(
                (
                    {
                        "code": str(dim["code"]),
                        "name": str(dim["name"]),
                        "weight": float(dim["weight"]),
                        "anchors": {str(rank): str(text) for rank, text in dim["anchors"].items()},
                    }
                    for dim in rubric.dimensions
                ),
                key=lambda d: str(d["code"]),
            ),
        }
    )


def score_fingerprint(scores: Mapping[str, tuple[int, str]]) -> str:
    """分数层指纹：`{观测点 code: (final_score, source)}`。

    吃裸数据而不是 `FinalDecision`：从 `feedback.json` 读回来的就是裸数据，
    让引擎内外算的是同一个指纹，而不是各自维护一套。

    只盖分数与来源。评语与证据**不进**指纹：feedback provider 温度 0.1，评语几乎
    每跑必变，纳进来就退化成「重跑必失效」。source 要进——分没变但这次是仲裁出来的，
    这条分的可信度不是一回事，教师该知道。

    没有任何分数时返回空串：一个观测点都没评出来时没有「结果」可言，
    不该给出一个看着像结果的哈希。"""
    if not scores:
        return ""
    return digest({code: [int(value[0]), str(value[1])] for code, value in scores.items()})
