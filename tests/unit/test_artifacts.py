import json
from pathlib import Path

import pytest

from src.agents import feedback
from src.agents.feedback import FeedbackInput
from src.artifacts import (
    dim_dir,
    write_feedback_artifact,
    write_rater_chains_artifact,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.reports import ARTIFACT_SCHEMA_VERSION, FeedbackReport, RaterChainsReport
from src.contracts.rubric import Dim, Point, Scale
from src.contracts.scoring import FinalDecision, ScoreSource
from src.providers.prompt_loader import load_prompt
from tests.support.fake_llm import fake_model


def test_write_feedback_artifact_lands_at_dim_layer(tmp_path: Path) -> None:
    report = FeedbackReport(dim_score=4.0, radar=[], points={})
    path = write_feedback_artifact(tmp_path, "maker_hackathon", "s1", "A4", report)

    assert path == dim_dir(tmp_path, "maker_hackathon", "s1", "A4") / "feedback.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "dim_score": 4.0,
        "evidence_coverage": 0.0,
        "scored_points": 0,
        "insufficient_evidence_points": 0,
        "radar": [],
        "points": {},
    }


def test_write_rater_chains_artifact_lands_at_dim_layer(tmp_path: Path) -> None:
    report = RaterChainsReport(chains=[], final_decisions=[])
    path = write_rater_chains_artifact(tmp_path, "maker_hackathon", "s1", "A4", report)

    assert path == dim_dir(tmp_path, "maker_hackathon", "s1", "A4") / "rater_chains.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "chains": [],
        "final_decisions": [],
    }


def test_package_json_is_not_copied_into_artifacts(tmp_path: Path) -> None:
    write_feedback_artifact(
        tmp_path,
        "maker_hackathon",
        "s1",
        "A4",
        FeedbackReport(dim_score=None, radar=[], points={}),
    )
    write_rater_chains_artifact(
        tmp_path,
        "maker_hackathon",
        "s1",
        "A4",
        RaterChainsReport(chains=[], final_decisions=[]),
    )

    assert list(tmp_path.rglob("package.json")) == []


def test_artifacts_use_three_level_layout(tmp_path: Path) -> None:
    write_feedback_artifact(
        tmp_path,
        "maker_hackathon",
        "s1",
        "A4",
        FeedbackReport(dim_score=None, radar=[], points={}),
    )
    write_rater_chains_artifact(
        tmp_path,
        "maker_hackathon",
        "s1",
        "A4",
        RaterChainsReport(chains=[], final_decisions=[]),
    )

    relative_paths = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*.json"))
    assert [str(p) for p in relative_paths] == [
        "maker_hackathon/s1/A4/feedback.json",
        "maker_hackathon/s1/A4/rater_chains.json",
    ]


def test_feedback_and_package_round_trip_through_disk(tmp_path: Path) -> None:
    units = [
        Unit(id=i, markdown=f"text {i}", type="text", source_file="a.md", page=0) for i in range(5)
    ]
    package = DataPackage(package_id="pkg-1", units=units, provenance={})

    scale = Scale(min=1, max=5, levels={r: str(r) for r in range(1, 6)})
    dim = Dim(
        id="A4",
        name="A4",
        description="desc",
        points=[
            Point(
                id="A4-1",
                name="dim1",
                weight=0.5,
                descriptors={r: f"level {r}" for r in range(1, 6)},
            ),
            Point(
                id="A4-2",
                name="dim2",
                weight=0.5,
                descriptors={r: f"level {r}" for r in range(1, 6)},
            ),
        ],
    )
    decisions = [
        FinalDecision(
            assessment_status="scored",
            evidence_gap=None,
            point_id="A4-1",
            final_score=3,
            source=ScoreSource.CONSENSUS,
            unit_ids=[0, 1],
            rationale="定分理由",
        ),
        FinalDecision(
            assessment_status="scored",
            evidence_gap=None,
            point_id="A4-2",
            final_score=4,
            source=ScoreSource.ADJUDICATED,
            agreement="disagreed",
            unit_ids=[3],
            rationale="定分理由",
        ),
    ]
    provider = fake_model([{"feedback": "反馈1"}, {"feedback": "反馈2"}])
    template = load_prompt("configs/prompts/feedback.yaml")

    feedback_report = feedback.build_feedback_report(
        FeedbackInput(package=package, decisions=decisions, dim=dim, scale=scale),
        provider,
        template,
    )
    write_feedback_artifact(tmp_path, "maker_hackathon", "s1", "A4", feedback_report)
    package_json_path = tmp_path / "packages" / "maker_hackathon" / "s1" / "package.json"
    package_json_path.parent.mkdir(parents=True)
    package_json_path.write_text(
        json.dumps(package.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8"
    )

    feedback_json_path = dim_dir(tmp_path, "maker_hackathon", "s1", "A4") / "feedback.json"
    on_disk_package = json.loads(package_json_path.read_text(encoding="utf-8"))
    on_disk_feedback = json.loads(feedback_json_path.read_text(encoding="utf-8"))

    unit_text_by_id = {u["id"]: u["markdown"] for u in on_disk_package["units"]}

    consensus_entry = on_disk_feedback["points"]["A4-1"]
    adjudicated_entry = on_disk_feedback["points"]["A4-2"]
    assert consensus_entry["source"] == "consensus"
    assert adjudicated_entry["source"] == "adjudicated"
    assert [unit_text_by_id[uid] for uid in consensus_entry["unit_ids"]] == ["text 0", "text 1"]
    assert [unit_text_by_id[uid] for uid in adjudicated_entry["unit_ids"]] == ["text 3"]
    assert on_disk_feedback["dim_score"] == 3.5


def test_artifact_sink_writes_result_with_explicit_task_and_submission(tmp_path: Path) -> None:
    from src.artifacts import ArtifactSink
    from src.contracts.evaluation import (
        DimAudit,
        DimFingerprints,
        DimResult,
        DimTrace,
        EvaluationMeta,
        EvaluationResult,
        EvaluationStatus,
        EvaluationSummary,
    )

    dim_res = DimResult(
        dim_id="D1",
        dim_name="工具使用",
        domain_id="D",
        domain_name="技术能力",
        status=EvaluationStatus.COMPLETED,
        score=3.5,
        points={},
        fingerprints=DimFingerprints(rubric="r_fp", score="s_fp", guidance=""),
        audit=DimAudit(),
        trace=DimTrace(run_id="run-123456789abc", total_tokens=10, total_ms=12.0),
    )
    result = EvaluationResult(
        request_id="req-123456789abc",
        subject_id="20250001",
        package_id="other/pkg",
        rubric_id="r1",
        status=EvaluationStatus.COMPLETED,
        scale=Scale(min=1, max=4, levels={1: "一", 2: "二", 3: "三", 4: "四"}),
        dims={"D1": dim_res},
        summary=EvaluationSummary(
            total_dims=1,
            completed_dims=1,
            partial_dims=0,
            failed_dims=0,
            total_tokens=10,
            total_ms=12.0,
        ),
        meta=EvaluationMeta(engine_version="0.0.1", configs_fingerprint="cfg_fp"),
    )
    sink = ArtifactSink(tmp_path)

    written_dirs = sink.write_result(result, task="experiment", submission="20250001")

    assert sink.base_dir == tmp_path
    assert written_dirs == [tmp_path / "experiment" / "20250001" / "D1"]
    files = sorted(p.name for p in written_dirs[0].iterdir())
    assert files == ["feedback.json", "rater_chains.json", "run_trace.json"]


def test_atomic_write_preserves_existing_file_and_cleans_tmp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    target = write_feedback_artifact(
        tmp_path, "task1", "s1", "D1", FeedbackReport(dim_score=4.0, radar=[], points={})
    )
    original_text = target.read_text(encoding="utf-8")

    def _boom(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError, match="disk full"):
        write_feedback_artifact(
            tmp_path, "task1", "s1", "D1", FeedbackReport(dim_score=1.0, radar=[], points={})
        )

    assert target.read_text(encoding="utf-8") == original_text
    assert [p.name for p in target.parent.iterdir()] == ["feedback.json"]


@pytest.mark.parametrize("component", ["..", "../outside", "/absolute", "a/b", "a\\b"])
def test_artifact_directory_rejects_path_traversal(tmp_path: Path, component: str) -> None:
    from src.contracts.errors import EvaluationError

    with pytest.raises(EvaluationError, match="目录"):
        dim_dir(tmp_path, "task", "submission", component)
