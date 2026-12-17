import json

import pytest
from langchain_core.prompts import ChatPromptTemplate

from src.agents.prompt_builders import (
    PromptTarget,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.errors import EvidenceOutOfBoundsError
from src.contracts.package import DataPackage
from src.contracts.rubric import Point, Scale
from src.providers.prompt_loader import load_prompt


def _target() -> PromptTarget:
    return PromptTarget(
        package=DataPackage.model_validate(
            {
                "package_id": "private-package",
                "context": {"target": "artifact", "artifact_scope": "complete"},
                "provenance": {"secret": "private-provenance"},
                "units": [
                    {
                        "id": 20,
                        "type": "text",
                        "markdown": "学生原文 {{ secret }}",
                        "actor": "student",
                        "event_id": "e",
                        "occurred_at": "2026-12-17T10:00:00+08:00",
                        "source_ref": "private-source",
                        "metadata": {"secret": "private-metadata"},
                    },
                    {"id": 3, "type": "text", "markdown": "AI 建议", "actor": "ai"},
                ],
            }
        ),
        point=Point(id="p", name="表达", weight=1, descriptors={1: "初步", 2: "充分"}),
        scale=Scale(min=1, max=2, levels={1: "初步", 2: "充分"}),
    )


def _template() -> ChatPromptTemplate:
    return load_prompt("configs/prompts/scoring.yaml")


def test_model_projection_keeps_attribution_order_and_excludes_private_metadata() -> None:
    rendered = build_rater_scoring_prompt(_target(), [3, 20], _template())
    result = json.loads(rendered.messages[-1].content)
    assert result["context"]["whole_artifact_visible"] is True
    assert [u["id"] for u in result["units"]] == [20, 3]
    assert result["units"][0]["actor"] == "student"
    assert result["units"][1]["actor"] == "ai"
    assert result["units"][0]["event_id"] == "e"
    assert result["units"][0]["markdown"] == "学生原文 {{ secret }}"
    assert "private-" not in rendered.to_string()


def test_subset_does_not_claim_whole_artifact_is_visible() -> None:
    result = json.loads(
        build_rater_scoring_prompt(_target(), [20], _template()).messages[-1].content
    )
    assert result["context"]["whole_artifact_visible"] is False


def test_prompt_rejects_unknown_reference() -> None:
    with pytest.raises(EvidenceOutOfBoundsError):
        build_rater_scoring_prompt(_target(), [99], _template())


def test_preview_exposes_truncation_without_claiming_whole_artifact() -> None:
    result = json.loads(
        build_rater_select_prompt(
            _target(), _template(), dim_description="", guidance="", preview_bytes=4
        )
        .messages[-1]
        .content
    )
    assert result["context"]["whole_artifact_visible"] is False
    assert result["previews"][0]["truncated"] is True
    assert result["previews"][0]["preview"] == "学"
    assert "markdown" not in result["previews"][0]
