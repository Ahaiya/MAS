"""模型响应样例，用于显式构造整体反馈测试。"""

import json
from typing import Any

from tests.support.fake_llm import LLMCall


def overall_response(call: LLMCall) -> dict[str, Any]:
    payload = json.loads(call.prompt)
    refs = []
    gaps = []
    for dim in payload["dims"]:
        for point in dim["points"]:
            ref = {"dim_id": dim["dim_id"], "point_id": point["point_id"]}
            refs.append(ref)
            if point["assessment_status"] == "insufficient_evidence":
                gaps.append(ref)
    return {
        "observed_activities": [],
        "demonstrated_strengths": [],
        "areas_for_improvement": [],
        "evidence_gaps": [{"text": "当前材料还不能判断，请补充记录。", "related_points": gaps}]
        if gaps
        else [],
        "next_steps": [{"text": "补充操作记录并解释理由。", "related_points": gaps or refs[:1]}],
    }
