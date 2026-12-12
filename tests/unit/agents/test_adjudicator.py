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
        rater_id=rater_id,
        point_id="A4-1",
        selected_unit_ids=list(evidence_unit_ids),
        evidence_unit_ids=list(evidence_unit_ids),
        score=PointScore(
            score=score_val,
            supporting_unit_ids=list(evidence_unit_ids),
            rationale=rationale,
            confidence=0.8,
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
                "proposed_score": 4,
                "supporting_unit_ids": [2],
                "confidence": 0.9,
                "rationale": "仲裁理由",
            }
        ]
    )
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.score == 4
    assert result.supporting_unit_ids == [2]
    assert result.rationale == "仲裁理由"


def test_adjudicate_can_cite_unit_not_seen_by_either_rater() -> None:
    provider = fake_model([{"proposed_score": 3, "supporting_unit_ids": [2]}])
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.supporting_unit_ids == [2]


def test_adjudicate_rejects_unit_id_outside_package() -> None:
    provider = fake_model([{"proposed_score": 3, "supporting_unit_ids": [999]}])
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    with pytest.raises(EvidenceOutOfBoundsError, match="越界"):
        adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())


def test_adjudicate_allows_empty_supporting_unit_ids_when_no_evidence() -> None:
    """ADR-0009：数据包确无相关证据时，允许仲裁返回空 supporting_unit_ids。"""
    provider = fake_model(
        [{"proposed_score": 1, "supporting_unit_ids": [], "rationale": "全包缺乏相关证据"}]
    )
    chain_a = _chain("rater_1", 1, [])
    chain_b = _chain("rater_2", 3, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.score == 1
    assert result.supporting_unit_ids == []


def test_adjudicate_allows_omitted_supporting_unit_ids_as_empty() -> None:
    provider = fake_model([{"proposed_score": 1}])
    chain_a = _chain("rater_1", 1, [])
    chain_b = _chain("rater_2", 3, [1])

    result = adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())

    assert result.score == 1
    assert result.supporting_unit_ids == []


def test_adjudicate_rejects_a_response_without_a_score() -> None:
    provider = fake_model([{"supporting_unit_ids": [0]}])
    chain_a = _chain("rater_1", 2, [0])
    chain_b = _chain("rater_2", 4, [1])

    with pytest.raises(StructuredOutputError, match="proposed_score: Field required"):
        adjudicator.adjudicate(_request(chain_a, chain_b), provider, _template())


def test_adjudicate_prompt_shows_both_rationales_but_not_scores() -> None:
    chain_a = _chain("rater_1", 2, [0], rationale="只覆盖了一类用户")
    chain_b = _chain("rater_2", 4, [1], rationale="识别了多类用户及其差异")
    target = PromptTarget(package=_package(), point=_POINT, scale=_SCALE)

    prompt = build_adjudication_prompt(target, chain_a, chain_b, template=_template())

    assert "只覆盖了一类用户" in prompt
    assert "识别了多类用户及其差异" in prompt
    cited_lines = [line.strip() for line in prompt.splitlines() if "cited units" in line]
    assert cited_lines == ["cited units: [0]", "cited units: [1]"]
    assert "0.8" not in prompt
