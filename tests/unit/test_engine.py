import shutil
import time
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel

from src.contracts.package import DataPackage, Unit
from src.engine import DimEvaluation, Engine, EngineConfigError
from tests.support.fake_llm import CallLog, LLMCall, ScriptedChatModel, fake_model
from tests.support.responses import overall_response

_PROMPT_NAMES = [
    "select.yaml",
    "extraction.yaml",
    "scoring.yaml",
    "adjudication.yaml",
    "feedback.yaml",
    "overall_feedback.yaml",
]

_DESCRIPTORS = "{1: 一档, 2: 二档, 3: 三档, 4: 四档, 5: 五档}"


def _write_rubric_yaml(
    task_dir: Path, dims: list[tuple[str, list[str], list[float] | None]]
) -> None:
    dim_blocks: list[str] = []
    for dim_id, point_ids, weights in dims:
        resolved_weights = weights or [1 / len(point_ids)] * len(point_ids)
        points_yaml = "\n".join(
            f'          - {{id: "{pid}", name: "sub {pid}", weight: {w}, '
            f"descriptors: {_DESCRIPTORS}}}"
            for pid, w in zip(point_ids, resolved_weights, strict=True)
        )
        dim_blocks.append(
            f'      - id: "{dim_id}"\n'
            f'        name: "test {dim_id}"\n'
            f'        description: "desc"\n'
            f"        points:\n{points_yaml}"
        )
    body = (
        'id: "test-rubric"\n'
        'name: "测试量规"\n'
        "scale:\n"
        "  min: 1\n"
        "  max: 5\n"
        "  levels: {1: 待改进, 2: 合格, 3: 良好, 4: 优秀, 5: 卓越}\n"
        "domains:\n"
        '  - id: "D"\n'
        '    name: "测试域"\n'
        "    dims:\n" + "\n".join(dim_blocks) + "\n"
    )
    (task_dir / "rubric.yaml").write_text(body, encoding="utf-8")


@pytest.fixture
def configs_root(tmp_path: Path) -> Path:
    """最小 configs_root：一个任务下两个二级指标（D1 有 1 个观测点，D2 有 1 个观测点）。"""
    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)

    for name in _PROMPT_NAMES:
        shutil.copy(f"configs/prompts/{name}", root / "prompts" / name)
    shutil.copy("configs/adjudication.yaml", root / "adjudication.yaml")
    (root / "model_config.yaml").write_text("runtime:\n  select_skip_tokens: 0\n")

    _write_rubric_yaml(task_dir, [("D1", ["D1-1"], None), ("D2", ["D2-1"], None)])
    return root


@pytest.fixture
def configs_root_multi(tmp_path: Path) -> Path:
    """最小 configs_root：二级指标 D1 含 3 个观测点（D1-1/D1-2/D1-3）。"""
    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)

    for name in _PROMPT_NAMES:
        shutil.copy(f"configs/prompts/{name}", root / "prompts" / name)
    shutil.copy("configs/adjudication.yaml", root / "adjudication.yaml")
    (root / "model_config.yaml").write_text("runtime:\n  select_skip_tokens: 0\n")

    _write_rubric_yaml(task_dir, [("D1", ["D1-1", "D1-2", "D1-3"], None)])
    return root


@pytest.fixture
def configs_root_weighted(tmp_path: Path) -> Path:
    """最小 configs_root：二级指标 D1 含 3 个观测点，权重 0.2/0.3/0.5。"""
    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)

    for name in _PROMPT_NAMES:
        shutil.copy(f"configs/prompts/{name}", root / "prompts" / name)
    shutil.copy("configs/adjudication.yaml", root / "adjudication.yaml")
    (root / "model_config.yaml").write_text("runtime:\n  select_skip_tokens: 0\n")

    _write_rubric_yaml(task_dir, [("D1", ["D1-1", "D1-2", "D1-3"], [0.2, 0.3, 0.5])])
    return root


def _model_config_with_max_workers(tmp_path: Path, max_workers: int) -> Path:
    path = tmp_path / f"model_config_workers_{max_workers}.yaml"
    path.write_text(
        f"runtime:\n  select_skip_tokens: 0\n  max_workers: {max_workers}\n", encoding="utf-8"
    )
    return path


_STAGE_RESPONSES: dict[str, dict[str, list[int]]] = {
    "select": {"excluded_unit_ids": []},
    "extract": {"evidence_unit_ids": [0]},
}


def _stage_aware_model(
    *,
    score: int = 3,
    scores: dict[str, int] | None = None,
    fail_on_code: str | None = None,
    name: str = "stage_aware",
) -> ScriptedChatModel:
    """按调用 metadata 里的 stage 返回固定响应，内容不依赖调用顺序——
    多个观测点并发调用同一个模型时，谁先谁后都产出同样的分数，
    用来验证"并发结果与串行一致"而不必依赖 FIFO 脚本的顺序。

    `fail_on_code` 指定时，命中该 code 的调用直接抛错，用来
    验证单个观测点失败被隔离、不拖垮其余观测点。"""

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if fail_on_code in ("*", call.point_id):
            return RuntimeError(f"boom on {call.point_id}")
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": (scores or {}).get(str(call.point_id), score),
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return _STAGE_RESPONSES[call.stage]

    return ScriptedChatModel(responder=respond, role=name)


def _package() -> DataPackage:
    units = [
        Unit(id=i, markdown=f"text {i}", type="text", source_file="a.md", page=0) for i in range(5)
    ]
    return DataPackage(package_id="student1", units=units, provenance={})


def _consensus_rater_providers(score: int = 3) -> dict[str, BaseChatModel]:
    """两个 rater 对每个观测点都打相同分——一致，不触发仲裁。"""
    script = [
        {"excluded_unit_ids": []},
        {"evidence_unit_ids": [0]},
        {
            "assessment_status": "scored",
            "evidence_gap": None,
            "proposed_score": score,
            "supporting_unit_ids": [0],
            "rationale": "ok",
        },
    ]
    return {"rater_1": fake_model(list(script)), "rater_2": fake_model(list(script))}


def _engine(
    configs_root: Path,
    *,
    extra_providers: dict[str, BaseChatModel] | None = None,
    rater_providers: dict[str, BaseChatModel] | None = None,
    output_dir: Path | None = None,
) -> Engine:
    providers: dict[str, BaseChatModel] = dict(rater_providers or _consensus_rater_providers())
    providers["rater_3"] = fake_model([])
    providers["overall_feedback"] = ScriptedChatModel(responder=overall_response)
    providers["feedback"] = fake_model([{"feedback": "反馈"}] * 4)
    providers.update(extra_providers or {})
    return Engine.from_configs(
        configs_root,
        "testtask",
        models=providers,
        output_dir=output_dir or (configs_root.parent / "artifacts"),
    )


# ── 单 dim ───────────────────────────────────────────────────────────────────


def test_evaluate_single_dim_returns_only_that_dim(configs_root: Path) -> None:
    engine = _engine(configs_root)

    results = engine.evaluate(_package(), dim="D1")

    assert set(results.keys()) == {"D1"}
    assert isinstance(results["D1"], DimEvaluation)
    assert results["D1"].feedback_report.points["D1-1"].source == "consensus"


# ── 全 dim（缺省） ───────────────────────────────────────────────────────────


def test_evaluate_without_dim_covers_all_primary_dimensions(configs_root: Path) -> None:
    rater_providers = {
        "rater_1": fake_model(
            [
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 3,
                    "supporting_unit_ids": [0],
                },
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 4,
                    "supporting_unit_ids": [0],
                },
            ]
        ),
        "rater_2": fake_model(
            [
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 3,
                    "supporting_unit_ids": [0],
                },
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 4,
                    "supporting_unit_ids": [0],
                },
            ]
        ),
    }
    engine = _engine(configs_root, rater_providers=rater_providers)

    results = engine.evaluate(_package())

    assert set(results.keys()) == {"D1", "D2"}


# ── 一致场景 ─────────────────────────────────────────────────────────────────


def test_consensus_scenario_does_not_call_rater_3(configs_root: Path) -> None:
    rater_3 = fake_model([])  # 一次调用都不该发生
    engine = _engine(configs_root, extra_providers={"rater_3": rater_3})

    results = engine.evaluate(_package(), dim="D1")

    assert results["D1"].feedback_report.points["D1-1"].source == "consensus"
    assert results["D1"].run_trace.adjudicated_points == []
    assert len(rater_3.calls) == 0


# ── 分歧场景 ─────────────────────────────────────────────────────────────────


def test_disagreement_scenario_triggers_adjudication_end_to_end(configs_root: Path) -> None:
    rater_providers = {
        "rater_1": fake_model(
            [
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 2,
                    "supporting_unit_ids": [0],
                },
            ]
        ),
        "rater_2": fake_model(
            [
                {"excluded_unit_ids": []},
                {"evidence_unit_ids": [0]},
                {
                    "assessment_status": "scored",
                    "evidence_gap": None,
                    "rationale": "材料中的事实支持本档描述",
                    "proposed_score": 5,
                    "supporting_unit_ids": [0],
                },
            ]
        ),
    }
    rater_3 = fake_model(
        [
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [2],
                "rationale": "仲裁理由",
            }
        ]
    )
    engine = _engine(
        configs_root, rater_providers=rater_providers, extra_providers={"rater_3": rater_3}
    )

    results = engine.evaluate(_package(), dim="D1")

    dim_entry = results["D1"].feedback_report.points["D1-1"]
    assert dim_entry.source == "adjudicated"
    assert dim_entry.final_score == 3
    assert dim_entry.unit_ids == [2]
    assert results["D1"].run_trace.adjudicated_points == ["D1-1"]
    assert len(rater_3.calls) == 1


# ── 缺 provider：报错 ────────────────────────────────────────────────────────


def test_missing_required_provider_raises_at_construction(configs_root: Path) -> None:
    with pytest.raises(EngineConfigError, match="rater_2"):
        Engine.from_configs(
            configs_root,
            "testtask",
            models={"rater_1": fake_model([]), "feedback": fake_model([])},
        )


def test_missing_rater_3_rejected_before_execution(configs_root: Path) -> None:
    from src.contracts.errors import EngineConfigError

    models = {
        "rater_1": fake_model([]),
        "rater_2": fake_model([]),
        "feedback": fake_model([]),
        "overall_feedback": fake_model([]),
    }
    with pytest.raises(EngineConfigError, match="rater_3"):
        Engine.from_configs(configs_root, models=models)


def test_full_chain_writes_all_artifacts_with_resolvable_unit_ids(configs_root: Path) -> None:
    output_dir = configs_root.parent / "artifacts"
    engine = _engine(configs_root, output_dir=output_dir)

    engine.evaluate(_package(), dim="D1")

    import json

    written = sorted(p.relative_to(output_dir) for p in output_dir.rglob("*.json"))
    # package.json 不落在 artifacts/ 里——它是 parse 花钱买来的输入，住在 packages/。
    assert [str(p) for p in written] == [
        "testtask/student1/D1/feedback.json",
        "testtask/student1/D1/rater_chains.json",
        "testtask/student1/D1/run_trace.json",
        "testtask/student1/evaluation_result.json",
    ]

    feedback_data = json.loads(
        (output_dir / "testtask" / "student1" / "D1" / "feedback.json").read_text(encoding="utf-8")
    )
    unit_markdown_by_id = {u.id: u.markdown for u in _package().units}
    cited = feedback_data["points"]["D1-1"]["unit_ids"]
    assert [unit_markdown_by_id[uid] for uid in cited] == ["text 0"]


# ── run_trace.json 阶段级明细 ────────────────────────────────────────────────


def test_run_trace_json_includes_stage_level_detail(configs_root: Path) -> None:
    """run_trace.json 不能只有运行级汇总——阶段级（stage/rater/code/llm_calls/
    tokens/ms）明细也必须落盘，否则 total_tokens/total_ms 就成了无法核对来源的
    黑箱数字；每条还要带上观测点 code，否则多观测点下分不清成本花在哪。"""
    output_dir = configs_root.parent / "artifacts"
    engine = _engine(
        configs_root, extra_providers={"rater_3": fake_model([])}, output_dir=output_dir
    )

    engine.evaluate(_package(), dim="D1")

    import json

    run_trace = json.loads(
        (output_dir / "testtask" / "student1" / "D1" / "run_trace.json").read_text(encoding="utf-8")
    )
    stages = run_trace["stage_traces"]
    assert {(s["stage"], s["rater"], s["point_id"]) for s in stages} == {
        ("select", "rater_1", "D1-1"),
        ("extract", "rater_1", "D1-1"),
        ("score", "rater_1", "D1-1"),
        ("select", "rater_2", "D1-1"),
        ("extract", "rater_2", "D1-1"),
        ("score", "rater_2", "D1-1"),
        ("feedback", None, "D1-1"),
    }
    # 一致场景不触发仲裁：没有 rater_3 的调用，也就没有 adjudicate 条目
    assert [s for s in stages if s["stage"] == "adjudicate"] == []
    assert run_trace["total_tokens"] == sum(s["tokens"] for s in stages)


def test_run_trace_records_adjudicate_stage_per_observation_point(configs_root_multi: Path) -> None:
    """触发反思裁决时，Rater3 的调用必须逐观测点在案（stage=adjudicate、
    rater=rater_3、带 code），而不是折叠进一条汇总——否则无从核对哪个观测点
    真的走了仲裁、花了多少。这里 D1-1 分差 3 触发，D1-2/D1-3 一致不触发。"""
    rater_providers = {
        "rater_1": _stage_aware_model(scores={"D1-1": 2}, score=3, name="r1"),
        "rater_2": _stage_aware_model(scores={"D1-1": 5}, score=3, name="r2"),
    }
    rater_3 = fake_model(
        [
            {
                "assessment_status": "scored",
                "evidence_gap": None,
                "rationale": "材料中的事实支持本档描述",
                "proposed_score": 4,
                "supporting_unit_ids": [0],
            }
        ]
    )
    engine = _engine(
        configs_root_multi, rater_providers=rater_providers, extra_providers={"rater_3": rater_3}
    )

    results = engine.evaluate(_package(), dim="D1")

    traces = results["D1"].run_trace.stage_traces
    adjudicate_entries = [s for s in traces if s.stage == "adjudicate"]
    assert [(s.rater, s.point_id, s.llm_calls) for s in adjudicate_entries] == [
        ("rater_3", "D1-1", 1)
    ]
    assert results["D1"].run_trace.adjudicated_points == ["D1-1"]
    # 同一观测点的条目按流水线顺序排列，adjudicate 落在 score 之后
    d1_1_stages = [s.stage for s in traces if s.point_id == "D1-1"]
    assert d1_1_stages.index("adjudicate") > d1_1_stages.index("score")


# ── model_config 字段校验 ────────────────────────────────────────────────────


def test_missing_api_key_env_raises_clear_config_error(tmp_path: Path, configs_root: Path) -> None:
    from src.engine import Engine, EngineConfigError

    model_config_path = tmp_path / "model_config.yaml"
    model_config_path.write_text(
        """
providers:
  rater_1: {client: openai, model: "m", api_base: "https://x/v1"}
  rater_2: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "K2"}
  feedback: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "KF"}
""",
        encoding="utf-8",
    )

    with pytest.raises(EngineConfigError, match="api_key_env"):
        Engine.from_configs(
            configs_root,
            "testtask",
            model_config_path=model_config_path,
        )


def test_missing_api_key_value_raises_engine_config_error(
    tmp_path: Path, configs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """密钥没配是最常见的首次运行错误，要归到 EngineConfigError——调用方（CLI）
    才能印一行人话，而不是甩一屏 traceback。"""
    for var in ("LLM_API_KEY", "K1", "K2", "KF"):
        monkeypatch.delenv(var, raising=False)

    model_config_path = tmp_path / "model_config.yaml"
    model_config_path.write_text(
        """
providers:
  rater_1: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "K1"}
  rater_2: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "K2"}
  feedback: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "KF"}
""",
        encoding="utf-8",
    )

    with pytest.raises(EngineConfigError, match="K1"):
        Engine.from_configs(
            configs_root,
            "testtask",
            model_config_path=model_config_path,
        )


# ── 观测点级并发 ────────────────────────────────────────────────────────────


def test_concurrent_result_matches_sequential(configs_root_multi: Path, tmp_path: Path) -> None:
    """max_workers=1（串行）与 max_workers=3（并发）跑同一份数据，产出必须一致。"""

    def _run(max_workers: int):
        providers: dict[str, BaseChatModel] = {
            "rater_3": fake_model([]),
            "overall_feedback": ScriptedChatModel(responder=overall_response),
            "rater_1": _stage_aware_model(score=3, name="r1"),
            "rater_2": _stage_aware_model(score=3, name="r2"),
            "feedback": fake_model([{"feedback": "反馈"}] * 3),
        }
        engine = Engine.from_configs(
            configs_root_multi,
            "testtask",
            models=providers,
            model_config_path=_model_config_with_max_workers(tmp_path, max_workers),
            output_dir=tmp_path / f"artifacts_{max_workers}",
        )
        results = engine.evaluate(_package(), dim="D1")
        return results["D1"].feedback_report

    sequential = _run(max_workers=1)
    concurrent = _run(max_workers=3)

    assert set(sequential.points) == {"D1-1", "D1-2", "D1-3"}
    assert sequential.points == concurrent.points
    assert sequential.dim_score == concurrent.dim_score


def test_concurrency_runs_secondary_dims_in_parallel_not_serially(
    configs_root_multi: Path, tmp_path: Path
) -> None:
    """3 个观测点、单个 rater 调用耗时 ~50ms：串行至少 300ms（3 dim × 2 rater ×
    50ms），并发（max_workers=3）应明显快于串行耗时之和——证明确实并发而非只是
    接口上加了参数。"""

    log = CallLog()

    def slow(role: str) -> ScriptedChatModel:
        base = _stage_aware_model(name=role)
        return ScriptedChatModel(responder=base.responder, role=role, log=log, delay_seconds=0.05)

    providers: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": slow("rater_1"),
        "rater_2": slow("rater_2"),
        "feedback": fake_model([{"feedback": "反馈"}] * 3),
    }
    engine = Engine.from_configs(
        configs_root_multi,
        "testtask",
        models=providers,
        model_config_path=_model_config_with_max_workers(tmp_path, 3),
        output_dir=tmp_path / "artifacts",
    )

    started = time.perf_counter()
    engine.evaluate(_package(), dim="D1")
    elapsed = time.perf_counter() - started

    assert elapsed < 0.9 * 3  # 远低于 3 个观测点完全串行的下界
    assert log.max_in_flight > 1


# ── 观测点权重 ────────────────────────────────────────────────────────────────


def _weighted_providers(scores: dict[str, int], **kwargs: Any) -> dict[str, BaseChatModel]:
    return {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(scores=scores, name="r1", **kwargs),
        "rater_2": _stage_aware_model(scores=scores, name="r2", **kwargs),
        "feedback": fake_model([{"feedback": "反馈"}] * 3),
    }


def test_primary_score_uses_observation_point_weights(
    configs_root_weighted: Path, tmp_path: Path
) -> None:
    """权重 0.2/0.3/0.5、得分 1/3/5：加权 3.6，等权会算成 3.0。"""
    engine = Engine.from_configs(
        configs_root_weighted,
        "testtask",
        models=_weighted_providers({"D1-1": 1, "D1-2": 3, "D1-3": 5}),
        model_config_path=_model_config_with_max_workers(tmp_path, 3),
        output_dir=tmp_path / "artifacts",
    )

    results = engine.evaluate(_package(), dim="D1")

    assert results["D1"].feedback_report.dim_score == pytest.approx(3.6)


def test_primary_score_renormalizes_weights_when_a_point_fails(
    configs_root_weighted: Path, tmp_path: Path
) -> None:
    """D1-3（权重 0.5）评价失败：剩下 0.2/0.3 要重新归一化成 0.4/0.6，
    得分 1/3 → 2.2；不归一化会算成 1.1，一个观测点失败就让 dim 分凭空腰斩。"""
    engine = Engine.from_configs(
        configs_root_weighted,
        "testtask",
        models=_weighted_providers({"D1-1": 1, "D1-2": 3}, fail_on_code="D1-3"),
        model_config_path=_model_config_with_max_workers(tmp_path, 3),
        output_dir=tmp_path / "artifacts",
    )

    results = engine.evaluate(_package(), dim="D1")

    assert [f.point_id for f in results["D1"].run_trace.failed_points] == ["D1-3"]
    assert results["D1"].feedback_report.dim_score == pytest.approx(2.2)


# ── 失败隔离 ──────────────────────────────────────────────────────────────────


def test_single_dimension_failure_is_isolated(configs_root_multi: Path, tmp_path: Path) -> None:
    """D1-2 的 rater_1 调用抛错：只有 D1-2 被标记失败，D1-1/D1-3 照常产出并落盘。"""
    providers: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(score=3, fail_on_code="D1-2", name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
        "feedback": fake_model([{"feedback": "反馈"}] * 2),
    }
    output_dir = tmp_path / "artifacts"
    engine = Engine.from_configs(
        configs_root_multi,
        "testtask",
        models=providers,
        model_config_path=_model_config_with_max_workers(tmp_path, 3),
        output_dir=output_dir,
    )

    results = engine.evaluate(_package(), dim="D1")

    dimensions_out = results["D1"].feedback_report.points
    assert set(dimensions_out) == {"D1-1", "D1-3"}

    failed = results["D1"].run_trace.failed_points
    assert len(failed) == 1
    assert failed[0].point_id == "D1-2"
    assert "boom on D1-2" in failed[0].error

    import json

    dim_dir = output_dir / "testtask" / "student1" / "D1"
    feedback_data = json.loads((dim_dir / "feedback.json").read_text(encoding="utf-8"))
    assert set(feedback_data["points"]) == {"D1-1", "D1-3"}
    run_trace_data = json.loads((dim_dir / "run_trace.json").read_text(encoding="utf-8"))
    assert run_trace_data["failed_points"] == [
        {"point_id": "D1-2", "code": "EVALUATION_ERROR", "error": failed[0].error}
    ]


def test_failed_call_is_still_recorded_in_stage_traces(configs_root: Path) -> None:
    """失败的调用同样花了时间（可能还有配额），run_trace 里要有它，token 记 0。"""
    raters = {
        "rater_1": _stage_aware_model(score=3, fail_on_code="D1-1", name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
    }

    trace = _engine(configs_root, rater_providers=raters).evaluate(_package(), dim="D1")["D1"]

    entries = [(s.stage, s.rater, s.point_id, s.tokens) for s in trace.run_trace.stage_traces]
    assert ("select", "rater_1", "D1-1", 0) in entries
    assert [f.point_id for f in trace.run_trace.failed_points] == ["D1-1"]


def test_all_dimensions_failing_records_errors_without_masking_them(
    configs_root_multi: Path, tmp_path: Path
) -> None:
    """全部观测点都失败时，各维度的真实错误必须原样记下来。

    此时没有任何 FinalDecision 可聚合——硬把空 decisions 往下送会在
    aggregate_final_decisions 炸出一条与根因无关的"decisions 不能为空"，把真正
    的原因（鉴权失败/超时/限流）全埋掉。跳过 reconcile/feedback，照常落盘。"""
    providers: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(score=3, fail_on_code="*", name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
        "feedback": fake_model([]),
    }
    output_dir = tmp_path / "artifacts"
    engine = Engine.from_configs(
        configs_root_multi,
        "testtask",
        models=providers,
        model_config_path=_model_config_with_max_workers(tmp_path, 3),
        output_dir=output_dir,
    )

    results = engine.evaluate(_package(), dim="D1")

    evaluation = results["D1"]
    assert evaluation.feedback_report.points == {}
    assert evaluation.feedback_report.dim_score is None
    failed_ids = {f.point_id for f in evaluation.run_trace.failed_points}
    assert failed_ids == {"D1-1", "D1-2", "D1-3"}
    assert all("boom" in f.error for f in evaluation.run_trace.failed_points)

    import json

    run_trace_data = json.loads(
        (output_dir / "testtask" / "student1" / "D1" / "run_trace.json").read_text(encoding="utf-8")
    )
    assert {f["point_id"] for f in run_trace_data["failed_points"]} == {"D1-1", "D1-2", "D1-3"}


def test_one_primary_dimension_failing_does_not_kill_the_others(
    configs_root: Path, tmp_path: Path
) -> None:
    """一个二级指标整体失败，不能拖垮同一 submission 下其余二级指标（US31：不崩整份
    提交）。configs_root 里 d1/d2 各有一个观测点，让 d1 的那个必失败。"""
    providers: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(score=3, fail_on_code="D1-1", name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
        "feedback": fake_model([{"feedback": "反馈"}] * 4),
    }
    engine = Engine.from_configs(
        configs_root,
        "testtask",
        models=providers,
        output_dir=tmp_path / "artifacts",
    )

    results = engine.evaluate(_package())

    assert set(results) == {"D1", "D2"}
    assert results["D1"].feedback_report.points == {}
    assert [f.point_id for f in results["D1"].run_trace.failed_points] == ["D1-1"]
    assert set(results["D2"].feedback_report.points) == {"D2-1"}


def test_indicator_description_reaches_select_and_extract_but_not_score(configs_root: Path) -> None:
    """端到端守住 indicator_description 的注入边界：选段/取证可见，判档不可见。"""
    rater_1 = _stage_aware_model(score=3)
    engine = _engine(
        configs_root, rater_providers={"rater_1": rater_1, "rater_2": _stage_aware_model(score=3)}
    )
    engine.evaluate(_package(), dim="D1")

    by_stage = {r.stage: r.prompt for r in rater_1.calls}
    assert "desc" in by_stage["select"]
    assert "desc" in by_stage["extract"]
    assert "dim_description" not in by_stage["score"]


# ── 指纹落进 run_trace ───────────────────────────────────────────────────────


def test_run_trace_records_rubric_and_score_fingerprints(configs_root: Path) -> None:
    """界面据这两个指纹分别说「量规改了，需要重跑」与「重跑过了，分数变了，
    你的改判要重新确认」——教师完全不同的两个动作，原因必须能分开说。"""
    from src.config.compiler import load_rubric
    from src.fingerprints import rubric_fingerprint, score_fingerprint

    engine = _engine(configs_root)

    trace = engine.evaluate(_package(), dim="D1")["D1"].run_trace

    rubric = load_rubric(configs_root, "testtask")
    dim = rubric.get_dim("D1")
    assert dim is not None
    assert trace.rubric_fingerprint == rubric_fingerprint(dim, rubric.scale)

    assert trace.score_fingerprint == score_fingerprint({"D1-1": (3, "consensus")})
    assert trace.model_dump(mode="json")["rubric_fingerprint"] == trace.rubric_fingerprint


def test_rerun_with_identical_scores_keeps_the_same_score_fingerprint(configs_root: Path) -> None:
    """重跑但分数与来源相同 → 分数指纹不变，教师的审核继续有效。"""
    first = _engine(configs_root).evaluate(_package(), dim="D1")["D1"].run_trace
    second = _engine(configs_root).evaluate(_package(), dim="D1")["D1"].run_trace

    assert first.run_id != second.run_id  # run_id 每次必新——正因如此它不能当失效判据
    assert first.score_fingerprint == second.score_fingerprint


def test_all_codes_failed_still_records_the_rubric_fingerprint(configs_root: Path) -> None:
    """全军覆没时没有分数（分数指纹为空），但量规指纹照记——
    「这次是拿哪一版量规跑的」与跑没跑出分是两回事。"""
    raters = {
        "rater_1": _stage_aware_model(score=3, fail_on_code="D1-1", name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
    }

    trace = (
        _engine(configs_root, rater_providers=raters).evaluate(_package(), dim="D1")["D1"].run_trace
    )

    from src.fingerprints import score_fingerprint

    assert trace.score_fingerprint == score_fingerprint(
        {}, failed_points=[p.point_id for p in trace.failed_points]
    )
    assert trace.rubric_fingerprint


# ── 评阅指引（guidance）的端到端注入 ──────────────────────────────────────────


def _write_guidance(configs_root: Path, body: str) -> None:
    (configs_root / "tasks" / "testtask" / "guidance.yaml").write_text(body, encoding="utf-8")


def test_guidance_reaches_both_chains_select_and_extract_but_not_score(configs_root: Path) -> None:
    """指引对两个评委一视同仁——只注入一条链会让分歧不再只反映模型差异，
    而仲裁触发规则（分差/同向漂移）是真花钱的。"""
    _write_guidance(configs_root, 'overall: "留意误差分析这一节。"\n')
    raters = {
        "rater_1": _stage_aware_model(score=3, name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
    }
    engine = _engine(configs_root, rater_providers=raters)

    engine.evaluate(_package(), dim="D1")

    for provider in raters.values():
        by_stage = {r.stage: r.prompt for r in provider.calls}
        assert "留意误差分析这一节。" in by_stage["select"]
        assert "留意误差分析这一节。" in by_stage["extract"]
        assert "留意误差分析这一节。" not in by_stage["score"]


def test_by_dim_guidance_only_reaches_its_own_dim(configs_root: Path) -> None:
    _write_guidance(configs_root, 'overall: "全局背景。"\nby_dim:\n  D2: "只给 D2 看的一句。"\n')
    rater_1 = _stage_aware_model(score=3, name="r1")
    engine = _engine(
        configs_root,
        rater_providers={"rater_1": rater_1, "rater_2": _stage_aware_model(score=3, name="r2")},
    )

    engine.evaluate(_package(), dim="D1")

    select_prompt = next(r.prompt for r in rater_1.calls if r.stage == "select")
    assert "全局背景。" in select_prompt
    assert "只给 D2 看的一句。" not in select_prompt


def test_run_trace_records_the_guidance_text_and_fingerprint(configs_root: Path) -> None:
    """教师不用 git，configs/ 的历史对他们不存在——产物里不记全文就是真的丢了。"""
    _write_guidance(configs_root, 'overall: "留意误差分析这一节。"\n')
    engine = _engine(configs_root)

    trace = engine.evaluate(_package(), dim="D1")["D1"].run_trace

    assert trace.guidance == "留意误差分析这一节。"
    assert trace.guidance_fingerprint
    assert trace.model_dump(mode="json")["guidance"] == "留意误差分析这一节。"


def test_no_guidance_file_leaves_prompts_and_trace_clean(configs_root: Path) -> None:
    rater_1 = _stage_aware_model(score=3, name="r1")
    engine = _engine(
        configs_root,
        rater_providers={"rater_1": rater_1, "rater_2": _stage_aware_model(score=3, name="r2")},
    )

    trace = engine.evaluate(_package(), dim="D1")["D1"].run_trace

    assert trace.guidance == ""
    assert trace.guidance_fingerprint == ""
    assert all("Teacher Guidance" not in r.prompt for r in rater_1.calls)


# ── 线程安全 ────────────────────────────────────────────────────────────────


def test_one_engine_can_serve_concurrent_evaluations(configs_root_multi: Path) -> None:
    """调用追踪属于每次评价，而不是 Engine：并发的两次评价各自只记自己的调用。"""
    from concurrent.futures import ThreadPoolExecutor

    models: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(name="r1"),
        "rater_2": _stage_aware_model(name="r2"),
        "feedback": ScriptedChatModel(responder=lambda call: "反馈"),
    }
    engine = Engine.from_configs(
        configs_root_multi,
        "testtask",
        models=models,
        output_dir=configs_root_multi.parent / "artifacts",
    )

    def run(submission: str) -> int:
        units = _package().units
        package = DataPackage(package_id=f"testtask/{submission}", units=units, provenance={})
        return len(engine.evaluate(package, dim="D1")["D1"].run_trace.stage_traces)

    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = list(pool.map(run, [f"s{i}" for i in range(4)]))

    # 3 个观测点 × (2 位评委 × 3 个阶段 + 1 次反馈)
    assert counts == [21, 21, 21, 21]


def test_implicit_dim_marks_implicit_true_in_artifacts(tmp_path: Path) -> None:
    """没有写 points、只写 descriptors 的 dim 会生成隐含观测点，产物里标记 implicit=True。"""
    import json

    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)
    for name in _PROMPT_NAMES:
        shutil.copy(f"configs/prompts/{name}", root / "prompts" / name)
    shutil.copy("configs/adjudication.yaml", root / "adjudication.yaml")
    (root / "model_config.yaml").write_text("runtime:\n  select_skip_tokens: 0\n")
    (task_dir / "rubric.yaml").write_text(
        'id: "r"\nname: "r"\n'
        "scale:\n  min: 1\n  max: 4\n  levels: {4: 优秀, 3: 良好, 2: 合格, 1: 待改进}\n"
        "domains:\n  - id: A\n    name: A\n    dims:\n"
        '      - id: "A2"\n        name: "整体指标"\n        description: "desc"\n'
        "        descriptors: {4: 四档, 3: 三档, 2: 二档, 1: 一档}\n",
        encoding="utf-8",
    )

    output_dir = tmp_path / "artifacts"
    engine = Engine.from_configs(
        root,
        "testtask",
        models={
            "rater_3": fake_model([]),
            "overall_feedback": ScriptedChatModel(responder=overall_response),
            "rater_1": _stage_aware_model(score=4, name="r1"),
            "rater_2": _stage_aware_model(score=4, name="r2"),
            "feedback": fake_model([{"feedback": "整体反馈"}]),
        },
        output_dir=output_dir,
    )

    result = engine.evaluate(_package(), dim="A2")["A2"]

    assert result.feedback_report.dim_score == 4.0
    assert result.feedback_report.points["A2"].implicit is True
    assert result.rater_chains_report.final_decisions[0].implicit is True

    feedback_json = json.loads(
        (output_dir / "testtask" / "student1" / "A2" / "feedback.json").read_text(encoding="utf-8")
    )
    assert feedback_json["schema_version"] == 3
    assert feedback_json["points"]["A2"]["implicit"] is True


# ── 两层结构：进程级 Engine + EvaluationRequest / EvaluationResult ──────────


def test_process_level_engine_runs_multiple_rubrics_without_writing_disk(
    configs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """进程级 Engine 不绑定任务：同一实例可评不同量规，且 run() 全程不写盘。"""
    from src.config.compiler import load_rubric
    from src.contracts.configuration import Guidance
    from src.contracts.evaluation import EvaluationRequest, EvaluationResult

    # 切到空目录，确保 run() 不会顺手往当前目录写 artifacts/。
    workdir = tmp_path / "clean_cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    task_b = configs_root / "tasks" / "other_task"
    task_b.mkdir(parents=True)
    _write_rubric_yaml(task_b, [("X1", ["X1-1"], None)])

    engine = Engine.from_configs(
        configs_root,
        models={
            "rater_3": fake_model([]),
            "overall_feedback": ScriptedChatModel(responder=overall_response),
            "rater_1": _stage_aware_model(score=3, name="r1"),
            "rater_2": _stage_aware_model(score=3, name="r2"),
            "feedback": ScriptedChatModel(responder=lambda _call: {"feedback": "反馈"}),
        },
    )

    rubric_a = load_rubric(configs_root, "testtask")
    rubric_b = load_rubric(configs_root, "other_task")

    res_a = engine.run(
        EvaluationRequest(
            request_id="req-custom-001",
            subject_id="student-001",
            package=_package(),
            rubric=rubric_a,
            guidance=Guidance(overall="通用提示"),
            dims=["D1"],
        )
    )
    res_b = engine.run(
        EvaluationRequest(subject_id="student-002", package=_package(), rubric=rubric_b)
    )

    assert isinstance(res_a, EvaluationResult)
    assert res_a.request_id == "req-custom-001"
    assert res_a.subject_id == "student-001"
    assert res_a.package_id == "student1"
    assert res_a.rubric_id == rubric_a.id
    assert res_a.status == "completed"
    assert res_a.scale == rubric_a.scale
    assert list(res_a.dims) == ["D1"]
    assert res_a.dims["D1"].domain_id == "D"
    assert res_a.dims["D1"].trace.guidance == "通用提示"

    assert list(res_b.dims) == ["X1"]
    assert res_b.dims["X1"].points["X1-1"].score == 3
    # run() 绝不写盘
    assert list(workdir.rglob("*")) == []


def test_unbound_engine_rejects_legacy_evaluate_and_unknown_dims(configs_root: Path) -> None:
    from src.config.compiler import load_rubric
    from src.contracts.errors import ConfigCompileError
    from src.contracts.evaluation import EvaluationRequest

    engine = Engine.from_configs(
        configs_root,
        models={
            "rater_3": fake_model([]),
            "overall_feedback": ScriptedChatModel(responder=overall_response),
            "rater_1": _stage_aware_model(score=3, name="r1"),
            "rater_2": _stage_aware_model(score=3, name="r2"),
            "feedback": ScriptedChatModel(responder=lambda _call: {"feedback": "反馈"}),
        },
    )

    with pytest.raises(EngineConfigError, match="未绑定默认任务"):
        engine.evaluate(_package())

    rubric = load_rubric(configs_root, "testtask")
    with pytest.raises(ConfigCompileError, match="NOPE"):
        engine.run(
            EvaluationRequest(
                subject_id="student1", package=_package(), rubric=rubric, dims=["NOPE"]
            )
        )


# ── 全局并发闸门与全阶段并行 ──────────────────────────────────────────────────


def test_dual_raters_adjudication_and_feedback_run_in_parallel(configs_root_multi: Path) -> None:
    """双评委、多观测点、多仲裁、多反馈全部并行，单个 dim 约 5 轮完成。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    log = CallLog()

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 1 if call.rater == "rater_1" else 5,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "adjudicate":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "adj",
            }
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs_root_multi,
        models=scripted_models(respond, log, delay_seconds=0.05),
        max_workers=8,
    )
    rubric = load_rubric(configs_root_multi, "testtask")

    started = time.perf_counter()
    result = engine.run(
        EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric, dims=["D1"])
    )
    elapsed = time.perf_counter() - started

    assert len(result.dims["D1"].audit.adjudicated_points) == 3
    # 3 个观测点 × 2 评委 = 6 并发（<=8）；全串行 24 次 × 0.05s = 1.2s，并行约 5 轮 = 0.25s。
    assert log.max_in_flight == 6
    assert elapsed < 0.7


def test_global_concurrency_gate_caps_in_flight_calls_across_concurrent_requests(
    configs_root_multi: Path,
) -> None:
    """同一进程级 Engine 上多个请求并发执行，共用同一个全局并发闸门，总在飞调用数不超上限。"""
    from concurrent.futures import ThreadPoolExecutor

    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    log = CallLog()

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs_root_multi,
        models=scripted_models(respond, log, delay_seconds=0.03),
        max_workers=2,
    )
    rubric = load_rubric(configs_root_multi, "testtask")

    def _run_one(sub_id: str) -> int:
        pkg = DataPackage(package_id=f"testtask/{sub_id}", units=_package().units, provenance={})
        res = engine.run(
            EvaluationRequest(subject_id=sub_id, package=pkg, rubric=rubric, dims=["D1"])
        )
        return len(res.dims["D1"].points)

    with ThreadPoolExecutor(max_workers=3) as pool:
        counts = list(pool.map(_run_one, ["s1", "s2", "s3"]))

    assert counts == [3, 3, 3]
    assert log.max_in_flight == 2


def test_concurrency_gate_rejects_non_positive_limit() -> None:
    from src.agents.llm_call import ConcurrencyGate

    with pytest.raises(ValueError, match="max_concurrency"):
        ConcurrencyGate(0)


# ── 进度钩子、取消令牌与整体截止时间 ──────────────────────────────────────────


def test_evaluation_hooks_receive_dim_and_stage_lifecycle_events(configs_root: Path) -> None:
    """EvaluationHooks 收到 dim 起止与每个阶段的 start/end/error 事件。"""
    import threading

    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from src.contracts.hooks import EvaluationHooks, StageEvent
    from tests.support.fake_llm import scripted_models

    lock = threading.Lock()
    dim_starts: list[str] = []
    dim_ends: list[str] = []
    stage_starts: list[StageEvent] = []
    stage_ends: list[StageEvent] = []
    stage_errors: list[StageEvent] = []

    def _append(target: list[Any], value: Any) -> None:
        with lock:
            target.append(value)

    hooks = EvaluationHooks(
        on_dim_start=lambda dim_id: _append(dim_starts, dim_id),
        on_dim_end=lambda ev: _append(dim_ends, ev.dim_id),
        on_stage_start=lambda ev: _append(stage_starts, ev),
        on_stage_end=lambda ev: _append(stage_ends, ev),
        on_stage_error=lambda ev: _append(stage_errors, ev),
    )

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "extract" and call.point_id == "D2-1":
            return RuntimeError("d2 boom")
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    log = CallLog()
    engine = Engine.from_configs(
        configs_root,
        models=scripted_models(respond, log, tokens={"select": 10, "feedback": 5}),
    )
    rubric = load_rubric(configs_root, "testtask")

    result = engine.run(
        EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric), hooks=hooks
    )

    assert result.status == "partial"
    assert result.summary.completed_dims == 1
    assert result.summary.failed_dims == 1
    assert set(dim_starts) == {"D1", "D2"}
    assert set(dim_ends) == {"D1", "D2"}
    d1_end_stages = {(e.stage, e.rater, e.point_id) for e in stage_ends if e.dim_id == "D1"}
    assert d1_end_stages == {
        ("select", "rater_1", "D1-1"),
        ("extract", "rater_1", "D1-1"),
        ("score", "rater_1", "D1-1"),
        ("select", "rater_2", "D1-1"),
        ("extract", "rater_2", "D1-1"),
        ("score", "rater_2", "D1-1"),
        ("feedback", None, "D1-1"),
    }
    assert any(e.stage == "select" and e.tokens == 10 for e in stage_ends)
    assert len(stage_starts) == len(stage_ends) + len(stage_errors)
    assert len(stage_errors) == 2
    assert {(e.dim_id, e.stage, e.point_id, e.rater) for e in stage_errors} == {
        ("D2", "extract", "D2-1", "rater_1"),
        ("D2", "extract", "D2-1", "rater_2"),
    }
    assert all(e.error is not None and "d2 boom" in e.error for e in stage_errors)


def test_cancel_token_aborts_before_start_and_mid_flight(configs_root: Path) -> None:
    """已取消的令牌在启动前或中途立即抛 EvaluationCancelledError，不被吞进 failed_points。"""
    from src.config.compiler import load_rubric
    from src.contracts.errors import ErrorCode, EvaluationCancelledError
    from src.contracts.evaluation import EvaluationRequest
    from src.contracts.hooks import CancelToken
    from tests.support.fake_llm import scripted_models

    rubric = load_rubric(configs_root, "testtask")

    # 1. 启动前已取消 → 零调用
    log_pre = CallLog()
    engine_pre = Engine.from_configs(
        configs_root,
        models=scripted_models(lambda _c: {"excluded_unit_ids": []}, log_pre),
    )
    token_pre = CancelToken()
    token_pre.cancel("提前取消")
    assert token_pre.is_cancelled is True
    assert token_pre.reason == "提前取消"
    with pytest.raises(EvaluationCancelledError, match="提前取消") as exc_pre:
        engine_pre.run(
            EvaluationRequest(
                subject_id="student1", package=_package(), rubric=rubric, dims=["D1"]
            ),
            cancel_token=token_pre,
        )
    assert exc_pre.value.code == ErrorCode.CANCELLED
    assert log_pre.records == []

    # 2. 中途取消 → 后续阶段不再继续
    token_mid = CancelToken()
    log_mid = CallLog()

    def respond_mid(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            token_mid.cancel("中途取消")
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    engine_mid = Engine.from_configs(
        configs_root,
        models=scripted_models(respond_mid, log_mid),
        max_workers=1,
    )
    with pytest.raises(EvaluationCancelledError, match="中途取消"):
        engine_mid.run(
            EvaluationRequest(
                subject_id="student1", package=_package(), rubric=rubric, dims=["D1"]
            ),
            cancel_token=token_mid,
        )
    assert all(r.call.stage == "select" for r in log_mid.records)


def test_overall_deadline_raises_deadline_exceeded_error(configs_root: Path) -> None:
    """超过整体截止时间立即抛 DeadlineExceededError，且不会被单点失败隔离吞掉。"""
    from src.config.compiler import load_rubric
    from src.contracts.errors import DeadlineExceededError, ErrorCode
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    rubric = load_rubric(configs_root, "testtask")
    log = CallLog()

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs_root,
        models=scripted_models(respond, log, delay_seconds=0.04),
        max_workers=1,
    )

    with pytest.raises(DeadlineExceededError) as exc_info:
        engine.run(
            EvaluationRequest(
                subject_id="student1", package=_package(), rubric=rubric, dims=["D1"]
            ),
            timeout_seconds=0.06,
        )
    assert exc_info.value.code == ErrorCode.DEADLINE_EXCEEDED
    # 7 次调用 × 0.04s = 0.28s；0.06s 截止时间最多跑 1–2 次就该中止。
    assert len(log.records) < 4


# ── 失败隔离扩展：仲裁与反馈 ──────────────────────────────────────────────────


def test_adjudication_failure_is_isolated_to_failed_points(configs_root_weighted: Path) -> None:
    """D1-2 仲裁失败只记入 failed_points，D1-1(0.2)/D1-3(0.5) 照常产出并重归一化权重。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            scores = {
                ("rater_1", "D1-1"): 2,
                ("rater_2", "D1-1"): 2,
                ("rater_1", "D1-2"): 1,  # 与 rater_2 分差 4，触发仲裁
                ("rater_2", "D1-2"): 5,
                ("rater_1", "D1-3"): 4,
                ("rater_2", "D1-3"): 4,
            }
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": scores[(str(call.rater), str(call.point_id))],
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "adjudicate":
            return RuntimeError("rater_3 503 unavailable")
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs_root_weighted,
        models=scripted_models(respond, CallLog()),
    )
    rubric = load_rubric(configs_root_weighted, "testtask")

    dim_res = engine.run(
        EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric, dims=["D1"])
    ).dims["D1"]

    assert dim_res.status == "partial"
    assert set(dim_res.points) == {"D1-1", "D1-3"}
    # D1-1(权重 0.2, 2 分) + D1-3(权重 0.5, 4 分) → (0.2*2 + 0.5*4) / 0.7 = 2.4 / 0.7
    assert dim_res.score == pytest.approx(2.4 / 0.7)
    assert len(dim_res.failed_points) == 1
    assert dim_res.failed_points[0].point_id == "D1-2"
    assert "503 unavailable" in dim_res.failed_points[0].error


def test_all_points_failing_in_adjudication_returns_empty_dim_evaluation(
    configs_root: Path,
) -> None:
    """所有观测点都在仲裁阶段失败时短路 feedback，产出 score=None 并保留双链审计。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 1 if call.rater == "rater_1" else 5,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "adjudicate":
            return RuntimeError("adjudicate failed")
        raise AssertionError("全部仲裁失败时不应调用 feedback")

    engine = Engine.from_configs(configs_root, models=scripted_models(respond, CallLog()))
    rubric = load_rubric(configs_root, "testtask")

    result = engine.run(
        EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric, dims=["D1"])
    )
    dim_res = result.dims["D1"]

    assert result.status == "failed"
    assert dim_res.status == "failed"
    assert dim_res.score is None
    assert dim_res.points == {}
    assert dim_res.fingerprints.score.startswith("v4:")
    assert [f.point_id for f in dim_res.failed_points] == ["D1-1"]
    assert len(dim_res.audit.rater_chains) == 2


def test_feedback_failure_preserves_score_and_sets_feedback_error(
    configs_root_multi: Path,
) -> None:
    """反馈阶段单个观测点失败时，保留最终分与证据编号，并在 feedback_error 标出原因。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    def respond(call: LLMCall) -> dict[str, Any] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 4,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        if call.stage == "feedback":
            if call.point_id == "D1-2":
                return RuntimeError("feedback rate limit")
            return {"feedback": f"{call.point_id} 正常反馈"}
        raise AssertionError(call.stage)

    engine = Engine.from_configs(configs_root_multi, models=scripted_models(respond, CallLog()))
    rubric = load_rubric(configs_root_multi, "testtask")

    dim_res = engine.run(
        EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric, dims=["D1"])
    ).dims["D1"]

    assert dim_res.status == "partial"
    assert dim_res.score == pytest.approx(4.0)
    assert list(dim_res.points) == ["D1-1", "D1-2", "D1-3"]
    assert dim_res.points["D1-1"].feedback == "D1-1 正常反馈"
    assert dim_res.points["D1-1"].feedback_error is None
    assert dim_res.points["D1-2"].score == 4
    assert dim_res.points["D1-2"].unit_ids == [0]
    assert dim_res.points["D1-2"].feedback is None
    assert dim_res.points["D1-2"].feedback_error is not None
    assert "feedback rate limit" in dim_res.points["D1-2"].feedback_error
    assert dim_res.failed_points == []


# ── 可追溯元数据与配置指纹 ────────────────────────────────────────────────────


def test_run_trace_records_models_prompt_fingerprints_version_and_path_independent_configs_ref(
    configs_root: Path, tmp_path: Path
) -> None:
    """meta 与投影出的 run_trace 记录模型 id、提示词指纹、引擎版本与路径无关的配置指纹。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest

    class _NamedScriptedModel(ScriptedChatModel):
        model_name: str = ""

    def _models(r1_name: str) -> dict[str, BaseChatModel]:
        base_r1 = _stage_aware_model(score=3, name="r1")
        base_r2 = _stage_aware_model(score=3, name="r2")
        return {
            "rater_3": fake_model([]),
            "overall_feedback": ScriptedChatModel(responder=overall_response),
            "rater_1": _NamedScriptedModel(responder=base_r1.responder, model_name=r1_name),
            "rater_2": _NamedScriptedModel(responder=base_r2.responder, model_name="qwen-plus"),
            "feedback": _NamedScriptedModel(
                responder=lambda _c: {"feedback": "反馈"}, model_name="deepseek-chat"
            ),
        }

    # 复制到另一个目录路径，configs_fingerprint 必须完全相同
    copied_root = tmp_path / "relocated_configs"
    shutil.copytree(configs_root, copied_root)
    rubric = load_rubric(configs_root, "testtask")
    req = EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric, dims=["D1"])

    res_a = Engine.from_configs(configs_root, models=_models("deepseek-chat")).run(req)
    res_b = Engine.from_configs(copied_root, models=_models("deepseek-chat")).run(req)
    res_c = Engine.from_configs(configs_root, models=_models("deepseek-reasoner")).run(req)

    assert res_a.meta.engine_version
    assert res_a.meta.models == {
        "rater_3": "scripted",
        "overall_feedback": "scripted",
        "feedback": "deepseek-chat",
        "rater_1": "deepseek-chat",
        "rater_2": "qwen-plus",
    }
    assert set(res_a.meta.prompt_fingerprints) == {
        "select",
        "extraction",
        "scoring",
        "adjudication",
        "feedback",
        "overall_feedback",
    }
    assert len(res_a.meta.configs_fingerprint) == 16
    assert res_a.meta.configs_fingerprint == res_b.meta.configs_fingerprint
    assert res_a.meta.configs_fingerprint != res_c.meta.configs_fingerprint
    # 投影到离线 run_trace 也完全一致
    trace_a = res_a.dims["D1"].to_run_trace(res_a.meta)
    assert trace_a.configs_ref == res_a.meta.configs_fingerprint
    assert trace_a.models == res_a.meta.models


# ── 输入准入检查 ──────────────────────────────────────────────────────────────


def test_engine_rejects_package_exceeding_budget_before_any_llm_call(
    configs_root: Path, tmp_path: Path
) -> None:
    """超过 context_budget_tokens 或 max_units 在发起任何模型调用前直接拒绝。"""
    from src.config.compiler import load_rubric
    from src.contracts.errors import ErrorCode, InputRejectedError
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    model_cfg = tmp_path / "tight_budget.yaml"
    model_cfg.write_text(
        "runtime:\n  context_budget_tokens: 40\n  max_units: 3\n", encoding="utf-8"
    )
    log = CallLog()
    engine = Engine.from_configs(
        configs_root,
        model_config_path=model_cfg,
        models=scripted_models(lambda _c: {"excluded_unit_ids": []}, log),
    )
    rubric = load_rubric(configs_root, "testtask")

    too_long = DataPackage(
        package_id="testtask/big",
        units=[Unit(id=0, type="text", markdown="字" * 60)],
    )
    with pytest.raises(InputRejectedError, match="上下文预算上限 40") as exc_budget:
        engine.run(
            EvaluationRequest(subject_id="big", package=too_long, rubric=rubric, dims=["D1"])
        )
    assert exc_budget.value.code == ErrorCode.INPUT_REJECTED
    assert log.records == []

    too_many = DataPackage(
        package_id="testtask/many",
        units=[Unit(id=i, type="text", markdown="x") for i in range(4)],
    )
    with pytest.raises(InputRejectedError, match="超过上限 3") as exc_units:
        engine.run(
            EvaluationRequest(subject_id="many", package=too_many, rubric=rubric, dims=["D1"])
        )
    assert exc_units.value.code == ErrorCode.INPUT_REJECTED
    assert log.records == []


# ── 默认量规与调用方覆盖 ──────────────────────────────────────────────────────


def test_default_rubric_used_when_omitted_and_overridden_when_provided(
    configs_root: Path,
) -> None:
    """请求省略 rubric 时使用引擎自带默认量规；传入 rubric 时以调用方量规为准；两者皆无报错。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest

    task_b = configs_root / "tasks" / "custom_task"
    task_b.mkdir(parents=True)
    _write_rubric_yaml(task_b, [("Z1", ["Z1-1"], None)])
    custom_rubric = load_rubric(configs_root, "custom_task")

    models: dict[str, BaseChatModel] = {
        "rater_3": fake_model([]),
        "overall_feedback": ScriptedChatModel(responder=overall_response),
        "rater_1": _stage_aware_model(score=3, name="r1"),
        "rater_2": _stage_aware_model(score=3, name="r2"),
        "feedback": ScriptedChatModel(responder=lambda _c: {"feedback": "反馈"}),
    }

    # 1. 带默认量规的引擎：省略 rubric 用默认量规，传入 rubric 则覆盖
    with_default = Engine.from_configs(configs_root, "testtask", models=models)
    res_default = with_default.run(
        EvaluationRequest(subject_id="stu-1", package=_package(), dims=["D1"])
    )
    assert res_default.rubric_id == "test-rubric"
    assert list(res_default.dims) == ["D1"]

    res_override = with_default.run(
        EvaluationRequest(subject_id="stu-1", package=_package(), rubric=custom_rubric)
    )
    assert list(res_override.dims) == ["Z1"]

    # 2. 无默认量规的引擎：省略 rubric 立即报错
    without_default = Engine.from_configs(configs_root, models=models)
    with pytest.raises(EngineConfigError, match="未提供量规"):
        without_default.run(EvaluationRequest(subject_id="stu-1", package=_package()))


# ── 跨二级指标并发 ───────────────────────────────────────────────────────────


def test_run_executes_multiple_dims_concurrently_within_global_gate(configs_root: Path) -> None:
    """多二级指标在同步 run 中跨指标并发执行，共享全局并发闸门并保留量规顺序。"""
    from src.config.compiler import load_rubric
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    log = CallLog()
    engine = Engine.from_configs(
        configs_root,
        models=scripted_models(respond, log, delay_seconds=0.06),
        max_workers=4,
    )
    rubric = load_rubric(configs_root, "testtask")

    result = engine.run(EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric))

    assert result.status == "completed"
    assert list(result.dims) == ["D1", "D2"]
    # 单指标仅 1 个观测点（最多 2 路并发），并发度达到 3~4 说明两个二级指标真正并行推进。
    assert 3 <= log.max_in_flight <= 4


def test_run_cancels_parallel_dims_cleanly(configs_root: Path) -> None:
    """多二级指标并行时触发截止时间应干净中止并抛出 DeadlineExceededError。"""
    from src.config.compiler import load_rubric
    from src.contracts.errors import DeadlineExceededError, ErrorCode
    from src.contracts.evaluation import EvaluationRequest
    from tests.support.fake_llm import scripted_models

    def respond(call: LLMCall) -> dict[str, Any] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "select":
            return {"excluded_unit_ids": []}
        if call.stage == "extract":
            return {"evidence_unit_ids": [0]}
        if call.stage == "score":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 3,
                "supporting_unit_ids": [0],
                "rationale": "ok",
            }
        return {"feedback": "反馈"}

    engine = Engine.from_configs(
        configs_root,
        models=scripted_models(respond, CallLog(), delay_seconds=0.12),
        max_workers=4,
    )
    rubric = load_rubric(configs_root, "testtask")

    with pytest.raises(DeadlineExceededError) as exc_info:
        engine.run(
            EvaluationRequest(subject_id="student1", package=_package(), rubric=rubric),
            timeout_seconds=0.04,
        )
    assert exc_info.value.code == ErrorCode.DEADLINE_EXCEEDED
