"""配置面路由：封套、边界校验、量规写回。"""

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from workbench.paths import Workspace

_HOSTILE_TASKS = ["../../etc", "a%2Fb", ".hidden", "a b"]


def _put_rubric(client: TestClient, rubric: Dict[str, Any], dim: str = "a1") -> dict:
    return client.put(f"/api/tasks/t1/rubrics/{dim}", json=rubric).json()


# ── 封套 ─────────────────────────────────────────────────────────────────────


def test_success_envelope_has_all_three_keys(client: TestClient) -> None:
    payload = client.get("/api/tasks").json()

    assert payload == {"ok": True, "data": ["t1"], "error": None}


def test_error_envelope_has_all_three_keys(client: TestClient) -> None:
    response = client.get("/api/tasks/t1/rubrics/nosuch")

    assert response.status_code == 404
    payload = response.json()
    assert payload["ok"] is False
    assert payload["data"] is None
    assert payload["error"]["code"] == "not_found"


# ── 边界校验 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("task", _HOSTILE_TASKS)
def test_hostile_task_in_path_is_rejected_at_the_door(
    client: TestClient, workspace: Workspace, task: str
) -> None:
    """4xx，且**没有任何文件系统访问发生**——configs/ 下不该多出任何东西。"""
    before = sorted(p.name for p in (workspace.configs_root / "tasks").iterdir())

    response = client.get(f"/api/tasks/{task}/rubrics")

    assert 400 <= response.status_code < 500
    assert response.json()["ok"] is False
    assert sorted(p.name for p in (workspace.configs_root / "tasks").iterdir()) == before


def test_hostile_task_in_body_is_rejected(client: TestClient) -> None:
    response = client.post("/api/tasks", json={"task": "../evil"})

    assert response.status_code == 422
    assert response.json()["ok"] is False


# ── 任务 ─────────────────────────────────────────────────────────────────────


def test_create_task_makes_the_dimension_dir(client: TestClient, workspace: Workspace) -> None:
    assert client.post("/api/tasks", json={"task": "t2"}).json()["ok"] is True
    assert (workspace.configs_root / "tasks" / "t2" / "dimension").is_dir()


def test_create_existing_task_conflicts(client: TestClient) -> None:
    response = client.post("/api/tasks", json={"task": "t1"})

    assert response.status_code == 409
    assert "已存在" in response.json()["error"]["message"]


# ── 量规 ─────────────────────────────────────────────────────────────────────


def test_save_then_read_back_round_trips(client: TestClient, rubric: Dict[str, Any]) -> None:
    assert _put_rubric(client, rubric)["ok"] is True

    data = client.get("/api/tasks/t1/rubrics/a1").json()["data"]

    assert data["dim_id"] == "a1"
    assert [d["code"] for d in data["dimensions"]] == ["A1-1", "A1-2"]
    # 档位键经 JSON 只能是字符串——前端拿到的必须是它送出去的那个形状
    assert set(data["scale"]["levels"]) == {"1", "2", "3", "4"}


def test_saved_yaml_uses_integer_rank_keys(
    client: TestClient, workspace: Workspace, rubric: Dict[str, Any]
) -> None:
    """写进 yaml 的档位键是整数，与手写的量规同一个样子。"""
    _put_rubric(client, rubric)

    text = workspace.rubric_file("t1", "a1").read_text(encoding="utf-8")

    assert '"4":' not in text and "'4':" not in text


def test_invalid_rubric_is_refused_with_the_same_chinese_message_as_the_cli(
    client: TestClient, workspace: Workspace, rubric: Dict[str, Any]
) -> None:
    """权重和不为 1 → 拒绝。教师以为存好了、几天后整批炸，炸的是别人的时间。"""
    broken = copy.deepcopy(rubric)
    broken["dimensions"][0]["weight"] = 0.9

    response = client.put("/api/tasks/t1/rubrics/a1", json=broken)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "config_invalid"
    assert "权重" in response.json()["error"]["message"]
    assert not workspace.rubric_file("t1", "a1").exists()


def test_dim_id_must_match_the_path(client: TestClient, rubric: Dict[str, Any]) -> None:
    response = client.put("/api/tasks/t1/rubrics/a3", json=rubric)

    assert response.status_code == 400
    assert "对不上" in response.json()["error"]["message"]


def test_comments_and_folded_scalars_survive_a_save(
    client: TestClient, workspace: Workspace, rubric: Dict[str, Any]
) -> None:
    """量规 yaml 是人写的：中文注释与 `>` 折叠段必须原样还在，
    否则教师在界面上存一次，文件就换了个模样。"""
    path = workspace.rubric_file("t1", "a1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# 这份量规抄自 2024 版评价手册\n"
        'dim_id: "a1"\n'
        'dim_name: "A1 复杂问题的识别和界定"\n'
        "indicator_description: >\n"
        "  考察学生识别关键变量的能力。\n"
        "scale:\n"
        "  min: 1\n"
        "  max: 4\n"
        "  levels: {4: 优秀, 3: 良好, 2: 合格, 1: 待改进}\n"
        "dimensions:\n"
        "  # 第一个观测点\n"
        '  - code: "A1-1"\n'
        '    name: "关键变量识别的全面性"\n'
        "    weight: 0.6\n"
        "    anchors: {4: 四档, 3: 三档, 2: 二档, 1: 一档}\n"
        '  - code: "A1-2"\n'
        '    name: "边界条件的界定"\n'
        "    weight: 0.4\n"
        "    anchors: {4: 四档, 3: 三档, 2: 二档, 1: 一档}\n",
        encoding="utf-8",
    )

    changed = copy.deepcopy(rubric)
    changed["dimensions"][0]["anchors"]["4"] = "改过的四档"
    assert client.put("/api/tasks/t1/rubrics/a1", json=changed).json()["ok"] is True

    text = path.read_text(encoding="utf-8")
    assert "# 这份量规抄自 2024 版评价手册" in text
    assert "# 第一个观测点" in text
    assert "indicator_description: >" in text
    assert "改过的四档" in text


def test_delete_keeps_the_artifacts(
    client: TestClient, workspace: Workspace, rubric: Dict[str, Any]
) -> None:
    """产物是花钱买来的历史，删配置不该毁历史——但影响面要照实说。"""
    _put_rubric(client, rubric)
    feedback = workspace.artifacts_root / "t1" / "2025213289" / "a1" / "feedback.json"
    feedback.parent.mkdir(parents=True)
    feedback.write_text("{}", encoding="utf-8")

    data = client.delete("/api/tasks/t1/rubrics/a1").json()["data"]

    assert data["submissions_with_results"] == ["2025213289"]
    assert feedback.exists()
    assert not workspace.rubric_file("t1", "a1").exists()


def test_impact_counts_submissions_with_results(client: TestClient, workspace: Workspace) -> None:
    for submission in ("s1", "s2"):
        path = workspace.artifacts_root / "t1" / submission / "a1" / "feedback.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")

    data = client.get("/api/tasks/t1/rubrics/a1/impact").json()["data"]

    assert data == {"submissions_with_results": ["s1", "s2"], "count": 2}


# ── 评阅指引 ─────────────────────────────────────────────────────────────────


def test_guidance_defaults_to_empty_when_the_file_is_missing(client: TestClient) -> None:
    assert client.get("/api/tasks/t1/guidance").json()["data"] == {"overall": "", "by_dim": {}}


def test_guidance_round_trips(client: TestClient, rubric: Dict[str, Any]) -> None:
    _put_rubric(client, rubric)
    body = {"overall": "这批是大二学生。", "by_dim": {"a1": "注意误差分析。"}}

    assert client.put("/api/tasks/t1/guidance", json=body).json()["ok"] is True
    assert client.get("/api/tasks/t1/guidance").json()["data"] == body


def test_guidance_with_an_unknown_dim_is_refused(client: TestClient) -> None:
    """写了不存在的 dim_id 必须挡住——否则教师以为写了、实际一个字没进 prompt。"""
    response = client.put(
        "/api/tasks/t1/guidance", json={"overall": "", "by_dim": {"zz9": "永远不生效"}}
    )

    assert response.status_code == 400
    assert "zz9" in response.json()["error"]["message"]


# ── 解析开关 ─────────────────────────────────────────────────────────────────


def _write_parse_yaml(workspace: Workspace) -> Path:
    path = workspace.parse_config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        Path("configs/parse.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    return path


def test_parse_config_exposes_only_the_three_switches(
    client: TestClient, workspace: Workspace
) -> None:
    _write_parse_yaml(workspace)

    data = client.get("/api/parse-config").json()["data"]

    assert set(data) == {"llm_enhancement", "enhancement_mode", "formula_enhancement"}


def test_parse_config_update_keeps_the_rest_of_the_file_and_its_comments(
    client: TestClient, workspace: Workspace
) -> None:
    """endpoint、超时、轮询上限都不该被这次写入碰到，注释也一样。"""
    path = _write_parse_yaml(workspace)

    data = client.put("/api/parse-config", json={"llm_enhancement": False}).json()["data"]

    assert data["llm_enhancement"] is False
    text = path.read_text(encoding="utf-8")
    assert "endpoint: docmind-api.cn-hangzhou.aliyuncs.com" in text
    assert "poll_max_seconds: 7200" in text
    assert "三个增强开关" in text


def test_parse_config_refuses_keys_outside_the_three_switches(
    client: TestClient, workspace: Workspace
) -> None:
    """改错 endpoint 是整批解析失败，而解析是花真钱的。"""
    _write_parse_yaml(workspace)

    response = client.put("/api/parse-config", json={"endpoint": "evil.example.com"})

    assert response.status_code == 400
    assert "endpoint" in response.json()["error"]["message"]


def test_runtime_exposes_both_concurrency_limits(client: TestClient, workspace: Workspace) -> None:
    """界面靠它做时长粗估。解析与评价是两家的配额，两个数分开给。"""
    _write_parse_yaml(workspace)

    data = client.get("/api/runtime").json()["data"]

    assert data["parse_max_workers"] == 4
    # model_config.yaml 不存在时回落默认值——runtime 段本就是可省略的
    assert data["eval_max_workers"] >= 1
