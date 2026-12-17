"""六阶段文档中的实际输入与工具参数随实现共同验证。"""

import json
from pathlib import Path

from src.agents import outputs
from src.agents.overall_feedback import OverallFeedbackInput, build_overall_feedback_prompt
from src.agents.prompt_builders import (
    PromptTarget,
    build_adjudication_prompt,
    build_feedback_prompt,
    build_rater_extraction_prompt,
    build_rater_scoring_prompt,
    build_rater_select_prompt,
)
from src.contracts.evaluation import EvaluationRequest, EvaluationResult
from src.contracts.package import Unit
from src.contracts.scoring import OverallFeedback, PointScore, RaterChainResult
from src.providers.prompt_loader import load_prompt


def test_documented_six_stage_inputs_and_outputs_match_implementation() -> None:
    root = Path("docs/v4/examples")
    request = EvaluationRequest.model_validate_json((root / "text.request.json").read_text())
    result = EvaluationResult.model_validate_json((root / "text.result.json").read_text())
    cases = {c["stage"]: c for c in json.loads((root / "agent-io.json").read_text())["cases"]}
    dim = request.rubric.get_dim("W1")
    target = PromptTarget(request.package, dim.get_point("W1-2"), request.rubric.scale)
    decision = result.dims["W1"].to_rater_chains_report().final_decisions[1]
    chain = RaterChainResult(
        rater_id="rater_1",
        point_id="W1-2",
        selection_mode="all",
        excluded_unit_ids=[],
        selected_unit_ids=[0],
        evidence_unit_ids=[0],
        decision=PointScore.model_validate(cases["score"]["expected_args"]),
    )
    augmented = request.package.model_copy(
        update={
            "units": [*request.package.units, Unit(id=8, type="footer", markdown="— 第 1 页 —")]
        }
    )

    def template(stage):
        return load_prompt(f"configs/prompts/{stage}.yaml")

    prompts = {
        "select": build_rater_select_prompt(
            PromptTarget(augmented, target.point, target.scale),
            template("select"),
            dim_description=dim.description,
            guidance="",
        ),
        "extract": build_rater_extraction_prompt(
            target, [0], template("extraction"), dim_description=dim.description, guidance=""
        ),
        "score": build_rater_scoring_prompt(target, [0], template("scoring")),
        "adjudicate": build_adjudication_prompt(
            target, chain, chain, template=template("adjudication")
        ),
        "feedback": build_feedback_prompt(target, decision, template("feedback")),
        "overall_feedback": build_overall_feedback_prompt(
            OverallFeedbackInput(request.package, result.dims), template("overall_feedback")
        ),
    }
    for stage, prompt in prompts.items():
        assert json.loads(prompt.messages[-1].content) == cases[stage]["human"]
        model = (
            OverallFeedback
            if stage == "overall_feedback"
            else getattr(outputs, cases[stage]["tool"])
        )
        assert (
            model.model_validate(cases[stage]["expected_args"]).model_dump(mode="json")
            == cases[stage]["expected_args"]
        )
