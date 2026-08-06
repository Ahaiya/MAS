"""材料与批次路由：上传落盘、提交状态现推、发起批次。"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from workbench.paths import Workspace


def _upload(client: TestClient, submission: str, *files: tuple[str, bytes]):
    return client.post(
        "/api/tasks/t1/uploads",
        data={"submission": submission},
        files=[("files", (name, blob, "application/octet-stream")) for name, blob in files],
    )


# ── 上传 ─────────────────────────────────────────────────────────────────────


def test_upload_lands_in_the_source_dir(client: TestClient, workspace: Workspace) -> None:
    response = _upload(client, "2025213289", ("report.pdf", b"%PDF-1.4"), ("slides.pptx", b"PK"))

    assert response.json()["data"]["files"] == ["report.pdf", "slides.pptx"]
    assert (workspace.source_dir("t1", "2025213289") / "report.pdf").read_bytes() == b"%PDF-1.4"


def test_upload_ignores_junk_and_says_how_many(client: TestClient, workspace: Workspace) -> None:
    """忽略要可见，不静默。"""
    response = _upload(
        client,
        "s1",
        ("report.pdf", b"x"),
        ("__MACOSX/report.pdf", b"x"),
        (".DS_Store", b"x"),
    )

    data = response.json()["data"]
    assert data["files"] == ["report.pdf"]
    assert data["ignored"] == 2


def test_upload_refuses_duplicate_filenames(client: TestClient) -> None:
    """raw 按文件名落盘，同名会互相覆盖，得到「同一个文件被读了两遍」的包
    而编号照样连续、看不出问题。这个检查必须在跑起来之前。"""
    response = _upload(client, "s1", ("a.pdf", b"1"), ("a.pdf", b"2"))

    assert response.status_code == 409
    assert "同名" in response.json()["error"]["message"]


def test_upload_revalidates_the_submission_id_server_side(client: TestClient) -> None:
    """前端的确认清单只是引导，边界校验的位置是入口。"""
    response = _upload(client, "../evil", ("a.pdf", b"1"))

    assert 400 <= response.status_code < 500
    assert response.json()["ok"] is False


# ── 提交列表：状态全部从磁盘现推 ──────────────────────────────────────────────


def _write_rubric(workspace: Workspace, dim: str, code: str) -> None:
    (workspace.configs_root / "tasks" / "t1" / "dimension" / f"{dim}_rubric.yaml").write_text(
        f"""
dim_id: "{dim}"
dim_name: "维度"
indicator_description: "desc"
scale: {{min: 1, max: 4, levels: {{4: 优秀, 3: 良好, 2: 合格, 1: 待改进}}}}
dimensions:
  - code: "{code}"
    name: "观测点"
    weight: 1.0
    anchors: {{4: 四档, 3: 三档, 2: 二档, 1: 一档}}
""",
        encoding="utf-8",
    )


def _write_feedback(workspace: Workspace, submission: str, dim: str, code: str, source: str) -> None:
    dim_dir = workspace.dim_artifact_dir("t1", submission, dim)
    dim_dir.mkdir(parents=True, exist_ok=True)
    (dim_dir / "feedback.json").write_text(
        json.dumps(
            {
                "primary_score": 4.0,
                "radar": [],
                "dimensions": {code: {"final_score": 4, "source": source, "unit_ids": [], "feedback": ""}},
            }
        ),
        encoding="utf-8",
    )


def test_submission_pending_parse_until_the_package_exists(
    client: TestClient, workspace: Workspace
) -> None:
    _upload(client, "s1", ("a.pdf", b"1"))

    rows = client.get("/api/tasks/t1/submissions").json()["data"]

    assert rows[0]["submission"] == "s1"
    assert rows[0]["status"] == "待解析"
    assert rows[0]["has_source"] is True


def test_evaluating_carries_a_progress_fraction(client: TestClient, workspace: Workspace) -> None:
    """不带分数的「评价中」在 7 个 dim 完成 3 个时是在撒谎。"""
    _write_rubric(workspace, "a1", "A1-1")
    _write_rubric(workspace, "a3", "A3-1")
    workspace.package_dir("t1", "s1").mkdir(parents=True)
    (workspace.package_dir("t1", "s1") / "package.json").write_text("{}", encoding="utf-8")
    _write_feedback(workspace, "s1", "a1", "A1-1", "consensus")

    row = client.get("/api/tasks/t1/submissions").json()["data"][0]

    assert row["status"] == "评价中"
    assert (row["evaluated"], row["total_dims"]) == (1, 2)


def test_adjudicated_is_a_flag_not_a_status(client: TestClient, workspace: Workspace) -> None:
    """异常/提示是叠加标记，不替换主状态。"""
    _write_rubric(workspace, "a1", "A1-1")
    workspace.package_dir("t1", "s1").mkdir(parents=True)
    (workspace.package_dir("t1", "s1") / "package.json").write_text("{}", encoding="utf-8")
    _write_feedback(workspace, "s1", "a1", "A1-1", "adjudicated")

    row = client.get("/api/tasks/t1/submissions").json()["data"][0]

    assert row["status"] == "待审核"
    assert row["flags"]["adjudicated"] is True


def test_stale_rubric_is_flagged_per_dim(client: TestClient, workspace: Workspace) -> None:
    """手动改一份量规（不改分数）→ 标「量规已变」，主状态不动。"""
    _write_rubric(workspace, "a1", "A1-1")
    workspace.package_dir("t1", "s1").mkdir(parents=True)
    (workspace.package_dir("t1", "s1") / "package.json").write_text("{}", encoding="utf-8")
    _write_feedback(workspace, "s1", "a1", "A1-1", "consensus")
    (workspace.dim_artifact_dir("t1", "s1", "a1") / "run_trace.json").write_text(
        json.dumps({"rubric_fingerprint": "旧量规的指纹", "failed_codes": []}), encoding="utf-8"
    )

    row = client.get("/api/tasks/t1/submissions").json()["data"][0]

    assert row["flags"]["stale_rubric_dims"] == ["a1"]
    assert row["status"] == "待审核"


def test_legacy_package_json_under_artifacts_is_not_read(
    client: TestClient, workspace: Workspace
) -> None:
    """`artifacts/<task>/<sub>/package.json` 是解析层改造前的遗留物，不许读它。"""
    artifact_dir = workspace.artifact_dir("t1", "s1")
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "package.json").write_text("{}", encoding="utf-8")

    row = client.get("/api/tasks/t1/submissions").json()["data"][0]

    assert row["parsed"] is False
    assert row["status"] == "待解析"


# ── 发起批次 ─────────────────────────────────────────────────────────────────


def test_eval_batch_flattens_submissions_times_dims(
    client: TestClient, workspace: Workspace, monkeypatch
) -> None:
    """粒度是（提交, 二级指标），打平成一个池——不是「每份提交一条」。"""
    _write_rubric(workspace, "a1", "A1-1")
    _write_rubric(workspace, "a3", "A3-1")
    monkeypatch.setattr(
        "workbench.routes_batch.make_eval_runner", lambda *a, **k: (lambda s, d: True)
    )

    data = client.post(
        "/api/tasks/t1/batches", json={"kind": "eval", "submissions": ["s1", "s2"]}
    ).json()["data"]

    assert data["progress"]["total"] == 4
    assert {(i["submission"], i["dim"]) for i in data["items"]} == {
        ("s1", "a1"), ("s1", "a3"), ("s2", "a1"), ("s2", "a3")
    }


def test_parse_batch_is_one_item_per_submission(
    client: TestClient, workspace: Workspace, monkeypatch
) -> None:
    (workspace.configs_root / "parse.yaml").write_text(
        Path("configs/parse.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(
        "workbench.routes_batch.make_parse_runner", lambda *a, **k: (lambda s, d: True)
    )

    data = client.post(
        "/api/tasks/t1/batches", json={"kind": "parse", "submissions": ["s1", "s2"]}
    ).json()["data"]

    assert [i["dim"] for i in data["items"]] == [None, None]
    # 解析用自己的上限（parse.yaml），不是 LLM 那一个
    assert data["options"]["max_workers"] == 4


def test_batch_can_be_polled_and_a_missing_one_404s(
    client: TestClient, workspace: Workspace, monkeypatch
) -> None:
    _write_rubric(workspace, "a1", "A1-1")
    monkeypatch.setattr(
        "workbench.routes_batch.make_eval_runner", lambda *a, **k: (lambda s, d: True)
    )
    batch_id = client.post(
        "/api/tasks/t1/batches", json={"kind": "eval", "submissions": ["s1"]}
    ).json()["data"]["batch_id"]

    assert client.get(f"/api/batches/{batch_id}").json()["data"]["batch_id"] == batch_id
    assert client.get("/api/batches/batch-nope").status_code == 404


def test_cancel_route_reports_the_batch_state(
    client: TestClient, workspace: Workspace, monkeypatch
) -> None:
    _write_rubric(workspace, "a1", "A1-1")
    monkeypatch.setattr(
        "workbench.routes_batch.make_eval_runner", lambda *a, **k: (lambda s, d: True)
    )
    batch_id = client.post(
        "/api/tasks/t1/batches", json={"kind": "eval", "submissions": ["s1"]}
    ).json()["data"]["batch_id"]

    assert client.post(f"/api/batches/{batch_id}/cancel").json()["ok"] is True
    # 已经结束或不存在的批次中止不了，说清楚而不是假装成功
    assert client.post("/api/batches/batch-nope/cancel").status_code == 404


def test_reupload_of_an_existing_filename_needs_explicit_confirmation(
    client: TestClient, workspace: Workspace
) -> None:
    """第二次传同名文件不能静默覆盖——覆盖之后原来那份材料就找不回来了。"""
    _upload(client, "s1", ("report.pdf", b"first"))

    again = _upload(client, "s1", ("report.pdf", b"second"))
    assert again.status_code == 409
    assert (workspace.source_dir("t1", "s1") / "report.pdf").read_bytes() == b"first"

    forced = client.post(
        "/api/tasks/t1/uploads",
        data={"submission": "s1", "replace": "true"},
        files=[("files", ("report.pdf", b"second", "application/octet-stream"))],
    )
    assert forced.json()["ok"] is True
    assert (workspace.source_dir("t1", "s1") / "report.pdf").read_bytes() == b"second"


def test_list_score_is_recomputed_and_includes_teacher_overrides(
    client: TestClient, workspace: Workspace
) -> None:
    """列表要能「按分数排序找极端分」，而那个分必须是**含改判**的现算值——
    展示一个不含改判的分，教师会以为自己白改了。"""
    _write_rubric(workspace, "a1", "A1-1")
    workspace.package_dir("t1", "s1").mkdir(parents=True)
    (workspace.package_dir("t1", "s1") / "package.json").write_text("{}", encoding="utf-8")
    _write_feedback(workspace, "s1", "a1", "A1-1", "consensus")  # final_score = 4

    assert client.get("/api/tasks/t1/submissions").json()["data"][0]["score"] == 4.0

    client.put(
        "/api/tasks/t1/submissions/s1/review",
        json={"dim": "a1", "overrides": {"A1-1": {"score": 2}}},
    )

    assert client.get("/api/tasks/t1/submissions").json()["data"][0]["score"] == 2.0


def test_list_score_is_none_when_nothing_has_been_evaluated(
    client: TestClient, workspace: Workspace
) -> None:
    """没评过就是没有分。给个 0 会在排序里冒充「最低分」。"""
    _write_rubric(workspace, "a1", "A1-1")
    _upload(client, "s1", ("a.pdf", b"1"))

    assert client.get("/api/tasks/t1/submissions").json()["data"][0]["score"] is None
