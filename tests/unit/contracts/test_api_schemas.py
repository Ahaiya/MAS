"""API 契约与 JSON Schema 钉死测试：确保文档导出的 Schema 与代码模型严格同步。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.contracts.evaluation import (
    API_SCHEMA_VERSION,
    DimAudit,
    DimFingerprints,
    DimResult,
    DimTrace,
    EvaluationMeta,
    EvaluationRequest,
    EvaluationResult,
    EvaluationStatus,
    EvaluationSummary,
    PointResult,
    evaluation_request_schema,
    evaluation_result_schema,
    export_api_schemas,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.rubric import Rubric, Scale
from src.contracts.scoring import Agreement, ScoreSource

_SCHEMAS_DIR = Path(__file__).resolve().parents[3] / "docs" / "schemas"


def _minimal_rubric() -> Rubric:
    return Rubric.model_validate(
        {
            "id": "experiment",
            "name": "物理实验评价量规",
            "scale": {"min": 1, "max": 4, "levels": {4: "优秀", 3: "良好", 2: "合格", 1: "待改进"}},
            "domains": [
                {
                    "id": "A",
                    "name": "问题认知与分析能力",
                    "dims": [
                        {
                            "id": "A1",
                            "name": "复杂问题的识别和界定",
                            "descriptors": {4: "四", 3: "三", 2: "二", 1: "一"},
                        }
                    ],
                }
            ],
        }
    )


def test_checked_in_json_schemas_match_live_models() -> None:
    """仓库内导出的 JSON Schema 必须与当前 pydantic 模型生成结果完全一致。"""
    req_on_disk = json.loads(
        (_SCHEMAS_DIR / "evaluation_request.schema.json").read_text(encoding="utf-8")
    )
    res_on_disk = json.loads(
        (_SCHEMAS_DIR / "evaluation_result.schema.json").read_text(encoding="utf-8")
    )

    assert req_on_disk == evaluation_request_schema()
    assert res_on_disk == evaluation_result_schema()
    assert req_on_disk["x-schema-version"] == API_SCHEMA_VERSION
    assert res_on_disk["x-schema-version"] == API_SCHEMA_VERSION
    assert "schema_version" in req_on_disk["properties"]
    assert "schema_version" in res_on_disk["properties"]
    assert "subject_id" in req_on_disk["required"]
    assert "rubric" not in req_on_disk["required"]
    assert "rubric" in req_on_disk["properties"]
    assert "request_id" in res_on_disk["required"]
    assert "subject_id" in res_on_disk["required"]


def test_export_api_schemas_writes_valid_json_files(tmp_path: Path) -> None:
    req_path, res_path = export_api_schemas(tmp_path)

    assert req_path.name == "evaluation_request.schema.json"
    assert res_path.name == "evaluation_result.schema.json"
    assert json.loads(req_path.read_text(encoding="utf-8")) == evaluation_request_schema()
    assert json.loads(res_path.read_text(encoding="utf-8")) == evaluation_result_schema()


def test_evaluation_request_validates_identifiers_and_forbids_extra_fields() -> None:
    pkg = DataPackage(
        package_id="phylab/stu-1/snap-1", units=[Unit(id=0, type="text", markdown="x")]
    )
    rubric = _minimal_rubric()

    req = EvaluationRequest(subject_id="  student-001  ", package=pkg, rubric=rubric)
    assert req.schema_version == API_SCHEMA_VERSION
    assert req.subject_id == "student-001"
    assert req.request_id.startswith("req-")

    with pytest.raises(ValidationError, match="subject_id 不能为空"):
        EvaluationRequest(subject_id="   ", package=pkg, rubric=rubric)

    with pytest.raises(ValidationError, match="request_id 不能为空"):
        EvaluationRequest(request_id="", subject_id="student-001", package=pkg, rubric=rubric)

    with pytest.raises(ValidationError):
        EvaluationRequest.model_validate(
            {
                "subject_id": "student-001",
                "package": pkg.model_dump(),
                "rubric": rubric.model_dump(),
                "unknown_field": 1,
            }
        )


def test_evaluation_result_round_trips_and_projects_to_offline_artifacts() -> None:
    scale = Scale(min=1, max=4, levels={1: "待改进", 2: "合格", 3: "良好", 4: "优秀"})
    point = PointResult(
        assessment_status="scored",
        evidence_gap=None,
        point_id="A1-1",
        point_name="关键变量识别",
        weight=1.0,
        implicit=False,
        score=3,
        source=ScoreSource.CONSENSUS,
        agreement=Agreement.IDENTICAL,
        unit_ids=[0, 2],
        rationale="识别了主要变量",
        feedback="表现良好，可补充耦合关系分析。",
    )
    dim = DimResult(
        dim_id="A1",
        dim_name="复杂问题的识别和界定",
        domain_id="A",
        domain_name="问题认知与分析能力",
        status=EvaluationStatus.COMPLETED,
        score=3.0,
        points={"A1-1": point},
        fingerprints=DimFingerprints(rubric="r123", score="s456", guidance=""),
        audit=DimAudit(adjudicated_points=[], rater_chains=[]),
        trace=DimTrace(run_id="run-000000000001", total_tokens=100, total_ms=50.0),
    )
    meta = EvaluationMeta(
        engine_version="0.0.1",
        configs_fingerprint="cfg0123456789abc",
        models={"rater_1": "deepseek-chat", "rater_2": "qwen-plus"},
        prompt_fingerprints={"select": "sel123"},
    )
    result = EvaluationResult(
        request_id="req-001",
        subject_id="student-001",
        package_id="phylab/student-001/20261212",
        rubric_id="experiment",
        status=EvaluationStatus.COMPLETED,
        scale=scale,
        dims={"A1": dim},
        summary=EvaluationSummary(
            total_dims=1,
            completed_dims=1,
            partial_dims=0,
            failed_dims=0,
            total_tokens=100,
            total_ms=50.0,
        ),
        meta=meta,
    )

    reloaded = EvaluationResult.model_validate_json(result.model_dump_json())
    assert reloaded == result

    projected = reloaded.to_dim_evaluations()["A1"]
    assert projected.feedback_report.dim_score == 3.0
    assert projected.feedback_report.points["A1-1"].agreement == Agreement.IDENTICAL
    assert projected.rater_chains_report.final_decisions[0].rationale == "识别了主要变量"
    assert projected.run_trace.configs_ref == "cfg0123456789abc"
    assert projected.run_trace.models == meta.models


@pytest.mark.parametrize("version", [3, 2, 0, True, "4", 4.0])
def test_unimplemented_or_coerced_versions_are_rejected(version: object) -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        EvaluationRequest.model_validate(
            {
                "schema_version": version,
                "subject_id": "work",
                "package": {
                    "package_id": "p",
                    "units": [{"id": 0, "type": "text", "markdown": "x"}],
                },
            }
        )
