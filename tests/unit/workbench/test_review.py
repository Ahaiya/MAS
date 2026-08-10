"""review：改判落盘、两种过期的分开表达、重施规则、现算汇总分。"""

import json
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient

from src.policies.aggregation import aggregate_scores
from workbench.paths import Workspace

_RUBRIC_YAML = """
dim_id: "a1"
dim_name: "维度"
indicator_description: "{desc}"
scale: {{min: 1, max: 4, levels: {{4: 优秀, 3: 良好, 2: 合格, 1: 待改进}}}}
dimensions:
  - code: "A1-1"
    name: "观测点一"
    weight: 0.6
    anchors: {{4: 四档, 3: 三档, 2: 二档, 1: 一档}}
  - code: "A1-2"
    name: "观测点二"
    weight: 0.4
    anchors: {{4: 四档, 3: 三档, 2: 二档, 1: 一档}}
"""


def _write_rubric(workspace: Workspace, desc: str = "考察识别关键变量的能力。") -> None:
    (workspace.configs_root / "tasks" / "t1" / "dimension" / "a1_rubric.yaml").write_text(
        _RUBRIC_YAML.format(desc=desc), encoding="utf-8"
    )


def _write_artifacts(
    workspace: Workspace,
    scores: Dict[str, int],
    *,
    sources: Dict[str, str] | None = None,
    rubric_fp: str | None = None,
) -> None:
    """写一套 dim 层产物。指纹按引擎真实产出的字段名写。"""
    from src.config.compiler import load_dimension_rubric
    from src.fingerprints import rubric_fingerprint, score_fingerprint

    sources = sources or {code: "consensus" for code in scores}
    dim_dir = workspace.dim_artifact_dir("t1", "s1", "a1")
    dim_dir.mkdir(parents=True, exist_ok=True)
    (dim_dir / "feedback.json").write_text(
        json.dumps(
            {
                "primary_score": 0,
                "radar": [],
                "dimensions": {
                    code: {
                        "final_score": score,
                        "source": sources[code],
                        "unit_ids": [1, 2],
                        "feedback": f"机器写的评语 {code}",
                    }
                    for code, score in scores.items()
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (dim_dir / "rater_chains.json").write_text('{"chains": [], "final_decisions": []}', "utf-8")
    (dim_dir / "run_trace.json").write_text(
        json.dumps(
            {
                "run_id": "run-abc123",
                "dim": "a1",
                "failed_codes": [],
                "rubric_fingerprint": rubric_fp
                if rubric_fp is not None
                else rubric_fingerprint(load_dimension_rubric(workspace.configs_root, "t1", "a1")),
                "score_fingerprint": score_fingerprint(
                    {code: (score, sources[code]) for code, score in scores.items()}
                ),
            }
        ),
        encoding="utf-8",
    )


def _write_package(workspace: Workspace, marker: str = "原文") -> None:
    package_dir = workspace.package_dir("t1", "s1")
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(
        json.dumps(
            {
                "package_id": "t1/s1",
                "units": [{"id": 1, "markdown": marker, "type": "text", "source_file": "a.pdf", "page": 1}],
                "provenance": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _override(client: TestClient, **changes: Any) -> Dict[str, Any]:
    return client.put(
        "/api/tasks/t1/submissions/s1/review",
        json={"dim": "a1", "overrides": {"A1-1": changes}},
    ).json()


# ── 改判落盘 ─────────────────────────────────────────────────────────────────


def test_override_keeps_the_machine_value_as_from(
    client: TestClient, workspace: Workspace
) -> None:
    """`from` 是「模型原判 vs 教师改判」这条唯一真实的反馈信号，必须留着——
    而且由后端从 feedback.json 现取，不信前端送来的陈旧副本。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)

    _override(client, score=4)

    saved = json.loads(workspace.review_file("t1", "s1").read_text(encoding="utf-8"))
    entry = saved["dims"]["a1"]["overrides"]["A1-1"]["score"]
    assert (entry["from"], entry["to"]) == (3, 4)
    assert entry["at"]


def test_feedback_json_is_never_touched(client: TestClient, workspace: Workspace) -> None:
    """机器产物永远不可变，教师的改判旁路落盘。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    before = (workspace.dim_artifact_dir("t1", "s1", "a1") / "feedback.json").read_text("utf-8")

    _override(client, score=4, feedback="教师改写的评语")

    assert (workspace.dim_artifact_dir("t1", "s1", "a1") / "feedback.json").read_text(
        "utf-8"
    ) == before


def test_the_three_override_kinds_are_independent(
    client: TestClient, workspace: Workspace
) -> None:
    """只改评语不动分数是常态。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)

    _override(client, feedback="只改这句")

    entry = json.loads(workspace.review_file("t1", "s1").read_text("utf-8"))["dims"]["a1"][
        "overrides"
    ]["A1-1"]
    assert set(entry) == {"feedback"}


# ── 汇总分：现算，不落盘 ──────────────────────────────────────────────────────


def test_score_is_recomputed_with_the_engine_weights(
    client: TestClient, workspace: Workspace
) -> None:
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    view = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]

    # 与引擎的加权函数在同一份数据上一致：0.6*4 + 0.4*4
    assert view["dims"]["a1"]["score"] == aggregate_scores(
        {"A1-1": 4, "A1-2": 4}, {"A1-1": 0.6, "A1-2": 0.4}
    )
    assert view["dims"]["a1"]["has_overrides"] is True


def test_list_and_detail_report_the_same_score(
    client: TestClient, workspace: Workspace
) -> None:
    """列表与详情共用同一份现算逻辑——两处对同一份提交给出不同的分，教师无从判断信哪个。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    detail = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]
    rows = client.get("/api/tasks/t1/submissions").json()["data"]

    assert rows[0]["score"] == round(detail["dims"]["a1"]["score"], 2)


def test_review_json_does_not_store_the_aggregate(
    client: TestClient, workspace: Workspace
) -> None:
    """存了就是第二个真相，迟早和覆盖项对不上。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    text = workspace.review_file("t1", "s1").read_text(encoding="utf-8")

    assert "primary_score" not in text
    assert "score_fingerprint" in text  # 失效判定要用的那个还是要存


# ── 两种过期，原因分开说 ──────────────────────────────────────────────────────


def test_editing_the_rubric_flags_stale_rubric_not_stale_scores(
    client: TestClient, workspace: Workspace
) -> None:
    """「量规改了，需要重跑」与「分数变了，改判要重新确认」是两个不同的动作。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    _write_rubric(workspace, desc="换一段指标解释。")  # 只改量规，不动分数

    dim = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["dims"]["a1"]
    assert dim["stale_rubric"] is True
    assert dim["stale_scores"] is False


def test_rerun_with_identical_scores_keeps_the_review_valid(
    client: TestClient, workspace: Workspace
) -> None:
    """重跑但分数与来源没变 → 审核继续有效。用 run_id 当判据等价于「重跑必失效」，
    实际效果是逼得教师不敢重跑。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})  # 重跑：新 run_id，同样的分

    dim = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["dims"]["a1"]
    assert dim["stale_scores"] is False


def test_changed_scores_invalidate_the_review(client: TestClient, workspace: Workspace) -> None:
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    _write_artifacts(workspace, {"A1-1": 2, "A1-2": 4})

    dim = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["dims"]["a1"]
    assert dim["stale_scores"] is True


# ── 重施 ─────────────────────────────────────────────────────────────────────


def test_reapply_drops_evidence_overrides_after_a_reparse(
    client: TestClient, workspace: Workspace
) -> None:
    """重新 parse 会让单元编号整体平移，那些编号现在可能指着别的内容。
    分数与评语覆盖不依赖编号，照常重施。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4, feedback="教师写的", unit_ids=[1, 2, 3])

    _write_package(workspace, marker="重新解析后的原文")  # 包变了
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})

    data = client.post(
        "/api/tasks/t1/submissions/s1/review/reapply", json={"dim": "a1"}
    ).json()["data"]

    assert data["dropped_evidence_codes"] == ["A1-1"]
    kept = data["review"]["dims"]["a1"]["overrides"]["A1-1"]
    assert set(kept) == {"score", "feedback"}


def test_reparsing_only_invalidates_evidence_where_it_was_saved(
    client: TestClient, workspace: Workspace
) -> None:
    """package 指纹逐 dim 记：重新 parse 之后在另一个 dim 上存草稿，
    **不能**把这个 dim 的旧证据覆盖重新盖成「有效」。"""
    _write_rubric(workspace)
    (workspace.configs_root / "tasks" / "t1" / "dimension" / "a3_rubric.yaml").write_text(
        _RUBRIC_YAML.format(desc="d").replace('"a1"', '"a3"').replace("A1-", "A3-"),
        encoding="utf-8",
    )
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, unit_ids=[1, 2, 3])  # a1 上的证据覆盖，盖的是旧包的指纹

    _write_package(workspace, marker="重新解析后的原文")
    # 在 a3 上存一次草稿（它的产物另写一份，这里借用 a1 的形状即可）
    dim_dir = workspace.dim_artifact_dir("t1", "s1", "a3")
    dim_dir.mkdir(parents=True, exist_ok=True)
    (dim_dir / "feedback.json").write_text(
        json.dumps({"dimensions": {"A3-1": {"final_score": 3, "source": "consensus"}}}), "utf-8"
    )
    client.put(
        "/api/tasks/t1/submissions/s1/review",
        json={"dim": "a3", "overrides": {"A3-1": {"score": 4}}},
    )

    dims = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["dims"]
    assert dims["a1"]["evidence_overrides_valid"] is False
    assert dims["a3"]["evidence_overrides_valid"] is True


def test_reapply_keeps_evidence_when_the_package_is_unchanged(
    client: TestClient, workspace: Workspace
) -> None:
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4, unit_ids=[1, 2, 3])

    data = client.post(
        "/api/tasks/t1/submissions/s1/review/reapply", json={"dim": "a1"}
    ).json()["data"]

    assert data["dropped_evidence_codes"] == []
    assert "unit_ids" in data["review"]["dims"]["a1"]["overrides"]["A1-1"]


# ── 孤儿覆盖 ─────────────────────────────────────────────────────────────────


def test_overrides_on_a_deleted_observation_point_are_kept_and_flagged(
    client: TestClient, workspace: Workspace
) -> None:
    """量规删掉的观测点上的覆盖项保留、标记、不参与任何计算——
    教师当时那条判断是真实发生过的信息，不静默丢弃。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    _override(client, score=4)

    # 量规里删掉 A1-1，剩下的观测点权重补成 1.0
    (workspace.configs_root / "tasks" / "t1" / "dimension" / "a1_rubric.yaml").write_text(
        _RUBRIC_YAML.format(desc="d")
        .replace(
            """  - code: "A1-1"
    name: "观测点一"
    weight: 0.6
    anchors: {4: 四档, 3: 三档, 2: 二档, 1: 一档}\n""",
            "",
        )
        .replace("weight: 0.4", "weight: 1.0"),
        encoding="utf-8",
    )

    dim = client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["dims"]["a1"]
    assert dim["orphan_codes"] == ["A1-1"]
    assert dim["score"] == 4.0  # 只按活着的 A1-2 算，孤儿不参与


# ── 定稿 ─────────────────────────────────────────────────────────────────────


def test_finalize_requires_confirming_the_missing_dims(
    client: TestClient, workspace: Workspace
) -> None:
    """残缺可以定稿（不该把教师卡死），但缺什么要显式确认——不能让「缺了两项」
    静默变成一个看不出来的低分。"""
    _write_rubric(workspace)
    (workspace.configs_root / "tasks" / "t1" / "dimension" / "a3_rubric.yaml").write_text(
        _RUBRIC_YAML.format(desc="d").replace('"a1"', '"a3"').replace("A1-", "A3-"),
        encoding="utf-8",
    )
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)

    blind = client.post("/api/tasks/t1/submissions/s1/review/finalize", json={"missing_dims": []})
    assert blind.status_code == 409
    assert "a3" in blind.json()["error"]["message"]

    confirmed = client.post(
        "/api/tasks/t1/submissions/s1/review/finalize", json={"missing_dims": ["a3"]}
    ).json()["data"]
    assert confirmed["status"] == "finalized"
    assert confirmed["finalize"]["missing_dims"] == ["a3"]


def test_editing_after_finalize_returns_to_draft(client: TestClient, workspace: Workspace) -> None:
    """定稿是对**当时那份**结果的确认——又改了就不再是定稿。"""
    _write_rubric(workspace)
    _write_artifacts(workspace, {"A1-1": 3, "A1-2": 4})
    _write_package(workspace)
    client.post("/api/tasks/t1/submissions/s1/review/finalize", json={"missing_dims": []})

    _override(client, score=4)

    assert client.get("/api/tasks/t1/submissions/s1/evaluation").json()["data"]["status"] == "draft"


# ── 原文 ─────────────────────────────────────────────────────────────────────


def test_package_route_reads_packages_not_artifacts(
    client: TestClient, workspace: Workspace
) -> None:
    """`artifacts/<task>/<sub>/package.json` 是解析层改造前的遗留物，不许读它。"""
    artifact_dir = workspace.artifact_dir("t1", "s1")
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "package.json").write_text('{"units": [{"id": 999}]}', encoding="utf-8")

    assert client.get("/api/tasks/t1/submissions/s1/package").status_code == 404

    _write_package(workspace)
    units = client.get("/api/tasks/t1/submissions/s1/package").json()["data"]["units"]
    assert [u["id"] for u in units] == [1]


def test_override_without_results_says_so(client: TestClient, workspace: Workspace) -> None:
    _write_rubric(workspace)

    assert _override(client, score=4)["ok"] is False
