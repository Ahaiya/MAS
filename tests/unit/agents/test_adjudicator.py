import pytest

from src.agents import adjudicator
from src.agents.adjudicator import AdjudicationInput
from src.agents.prompt_builders import PromptTarget, build_adjudication_prompt
from src.contracts.errors import (
    EvidenceOutOfBoundsError,
    StructuredOutputError,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Point, Scale
from src.contracts.scoring import PointScore, RaterChainResult
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import fake_model

_SCALE = Scale(min=1, max=5, levels={r: str(r) for r in range(1, 6)})

_POINT = Point(
    id="A4-1",
    name="用户群体识别的全面性",
    weight=1.0,
    descriptors={r: f"level {r}" for r in range(1, 6)},
)


def _package() -> DataPackage:
    units = [
        Unit(
            id=0, markdown="老年用户经常无法看懂界面文字。", type="text", source_file="a.md", page=0
        ),
        Unit(id=1, markdown="年轻用户反馈良好。", type="text", source_file="a.md", page=0),
        Unit(
            id=2, markdown="第三方观察者未曾提及的一句话。", type="text", source_file="a.md", page=0
        ),
    ]
    return DataPackage(package_id="pkg-1", units=units, provenance={})


def _chain(
    rater_id: str, score_val: int, evidence_unit_ids, rationale: str = "r"
) -> RaterChainResult:
    return RaterChainResult(
        selection_mode="exclude",
        excluded_unit_ids=[],
        rater_id=rater_id,
        point_id="A4-1",
        selected_unit_ids=list(evidence_unit_ids),
        evidence_unit_ids=list(evidence_unit_ids),
        decision=PointScore(
            assessment_status="scored",
            evidence_gap=None,
            proposed_score=score_val,
            supporting_unit_ids=list(evidence_unit_ids),
            rationale=rationale,
        ),
    )


def _request(chain_a: RaterChainResult, chain_b: RaterChainResult) -> AdjudicationInput:
    return AdjudicationInput(
        package=_package(),
        point=_POINT,
        scale=_SCALE,
        chain_a=chain_a,
        chain_b=chain_b,
    )


def _template():
    return load_prompt("configs/prompts/adjudication.yaml")


def test_adjudicate_produces_point_score_from_scripted_response() -> None:
    provider = fake_model(
        [
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 4,
                "supporting_unit_ids": [2],
                "rationale": "仲裁理由",
            }
        ]
    )
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.proposed_score == 4
    assert result.supporting_unit_ids == [2]
    assert result.rationale == "仲裁理由"


def test_adjudicate_can_cite_unit_not_seen_by_either_rater() -> None:
    provider = fake_model(
        [
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 3,
                "supporting_unit_ids": [2],
            }
        ]
    )
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.supporting_unit_ids == [2]


def test_adjudicate_rejects_unit_id_outside_package() -> None:
    provider = fake_model(
        [
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 3,
                "supporting_unit_ids": [999],
            }
        ]
    )
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    with pytest.raises(EvidenceOutOfBoundsError, match="越界"):
        adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())


def test_adjudicate_allows_empty_evidence_only_for_insufficient_status() -> None:
    provider = fake_model(
        [
            {
                "assessment_status": "insufficient_evidence",
                "proposed_score": None,
                "supporting_unit_ids": [],
                "rationale": "材料不足",
                "evidence_gap": "缺少学生解释",
            }
        ]
    )
    result = adjudicator.adjudicate(
        _request(_chain("a", 2, [0]), _chain("b", 4, [1])), provider, _template()
    )
    assert result.proposed_score is None
    assert result.supporting_unit_ids == []


def test_adjudicate_rejects_missing_citations_field() -> None:
    provider = fake_model(
        [
            {
                "assessment_status": "insufficient_evidence",
                "proposed_score": None,
                "rationale": "材料不足",
                "evidence_gap": "缺少学生解释",
            }
        ]
    )
    with pytest.raises(StructuredOutputError):
        adjudicator.adjudicate(
            _request(_chain("a", 2, [0]), _chain("b", 4, [1])), provider, _template()
        )


def test_adjudicate_rejects_a_response_without_a_score() -> None:
    provider = fake_model([{"supporting_unit_ids": [0]}])
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    with pytest.raises(StructuredOutputError, match="proposed_score: Field required"):
        adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())


def test_adjudicate_prompt_hides_raters_and_uses_final_citations() -> None:
    import json

    a = _chain("private-a", 2, [0], "PRIVATE REASON A")
    b = _chain("private-b", 4, [1], "PRIVATE REASON B")
    a = a.model_copy(update={"evidence_unit_ids": [0, 2]})
    prompt = build_adjudication_prompt(
        PromptTarget(_package(), _POINT, _SCALE), a, b, template=_template()
    )
    data = json.loads(prompt.messages[-1].content)
    assert data["cited_unit_ids"] == [0, 1]
    assert [u["id"] for u in data["units"]] == [0, 1, 2]
    assert "PRIVATE" not in prompt.to_string()
    assert "private-a" not in prompt.to_string()
