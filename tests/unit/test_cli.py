"""`scripts/cli.py` 的行为测试。

CLI 的职责只有两件：把命令行参数正确翻译成 Engine 调用，把结果打印出来。测试
因此只断言这两件事——参数怎么传进去（monkeypatch `Engine.from_configs`，不碰真
provider/真 LLM），以及结果怎么印出来（`_render_summary` 纯函数直测）。

`config validate` 不需要任何 provider/密钥，直接对真实的最小 configs 树端到端跑。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scripts import cli
from src.contracts.errors import (
    AdjudicationError,
    ConfigCompileError,
    EngineConfigError,
    MasError,
)
from src.contracts.package import DataPackage, Unit
from src.contracts.reports import FeedbackReport, PointFeedback, RaterChainsReport
from src.contracts.scoring import ScoreSource
from src.contracts.trace import FailedPoint, RunTrace
from src.engine import DimEvaluation
from tests.support.responses import overall_response

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

runner = CliRunner()

_PROMPT_NAMES = [f"{stage}.yaml" for stage in cli.PROMPT_STAGES]

_RUBRIC_YAML = """
id: "test-rubric"
name: "测试量规"
scale:
  min: 1
  max: 5
  levels: {1: 待改进, 2: 合格, 3: 良好, 4: 优秀, 5: 卓越}
domains:
  - id: "D"
    name: "测试域"
    dims:
      - id: "D1"
        name: "测试 D1"
        description: "desc"
        points:
          - id: "D1-1"
            name: "sub D1-1"
            weight: 1.0
            descriptors: {1: 一档, 2: 二档, 3: 三档, 4: 四档, 5: 五档}
      - id: "D2"
        name: "测试 D2"
        description: "desc"
        descriptors: {1: 一档, 2: 二档, 3: 三档, 4: 四档, 5: 五档}
"""

_ADJUDICATION_YAML = """
mode: any_disagreement
"""


_MODEL_CONFIG_OK = """
providers:
  rater_1: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "DEEPSEEK_API_KEY"}
  rater_2: {client: openai, model: "m", api_base: "https://y/v1", api_key_env: "DASHSCOPE_API_KEY"}
  rater_3: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "DEEPSEEK_API_KEY"}
  overall_feedback:
    {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "DEEPSEEK_API_KEY"}
  feedback: {client: openai, model: "m", api_base: "https://x/v1", api_key_env: "DEEPSEEK_API_KEY"}
runtime:
  max_workers: 4
"""


@pytest.fixture
def configs_root(tmp_path: Path) -> Path:
    """最小 configs 树：一个任务 testtask，两个二级指标 D1/D2（含显式与隐含观测点）。"""
    root = tmp_path / "configs"
    task_dir = root / "tasks" / "testtask"
    task_dir.mkdir(parents=True)
    (root / "prompts").mkdir(parents=True)

    for name in _PROMPT_NAMES:
        shutil.copy(_PROJECT_ROOT / "configs" / "prompts" / name, root / "prompts" / name)
    (root / "adjudication.yaml").write_text(_ADJUDICATION_YAML, encoding="utf-8")
    (task_dir / "rubric.yaml").write_text(_RUBRIC_YAML, encoding="utf-8")
    (root / "model_config.yaml").write_text(_MODEL_CONFIG_OK, encoding="utf-8")
    return root


@pytest.fixture
def packages_root(tmp_path: Path) -> Path:
    """一份已经 parse 过的提交：packages/testtask/student1/package.json。"""
    root = tmp_path / "packages"
    package = DataPackage(
        package_id="testtask/student1",
        units=[
            Unit(id=0, markdown="# 标题", type="title", source_file="a.pdf", page=0),
            Unit(id=1, markdown="这是第一句。", type="text", source_file="a.pdf", page=0),
        ],
        provenance={"source_files": ["a.pdf"]},
    )
    path = root / "testtask" / "student1" / "package.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(package.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8"
    )
    return root


def _run_eval(
    packages: Path, configs: Path, *extra: str, task: str = "testtask", submission: str = "student1"
) -> Any:
    return runner.invoke(
        cli.app,
        [
            "eval",
            "--packages",
            str(packages),
            "--configs",
            str(configs),
            "--task",
            task,
            "--submission",
            submission,
            *extra,
        ],
    )


def _run_validate(configs: Path, task: str = "testtask") -> Any:
    return runner.invoke(cli.app, ["config", "validate", "--configs", str(configs), "--task", task])


# ── eval：参数如何翻译成 Engine 调用 ──────────────────────────────────────────


class _RecordingEngine:
    """记录 evaluate() 收到什么的假 Engine。"""

    def __init__(self) -> None:
        self.evaluate_calls: list[Any] = []

    def evaluate(self, package: DataPackage, dim: str | None = None) -> dict[str, DimEvaluation]:
        self.evaluate_calls.append((package, dim))
        return {"D1": _evaluation("D1")}


def _evaluation(
    dim_id: str,
    *,
    failed_points: list[FailedPoint] | None = None,
) -> DimEvaluation:
    return DimEvaluation(
        dim_id=dim_id,
        feedback_report=FeedbackReport(
            dim_score=3.5,
            radar=[],
            points={
                f"{dim_id}_1": PointFeedback(
                    assessment_status="scored",
                    evidence_gap=None,
                    final_score=3,
                    source=ScoreSource.CONSENSUS,
                    unit_ids=[0],
                    feedback="还行",
                ),
                f"{dim_id}_2": PointFeedback(
                    assessment_status="scored",
                    evidence_gap=None,
                    final_score=4,
                    source=ScoreSource.ADJUDICATED,
                    agreement="disagreed",
                    unit_ids=[1],
                    feedback="不错",
                ),
            },
        ),
        rater_chains_report=RaterChainsReport(chains=[], final_decisions=[]),
        run_trace=RunTrace(
            run_id="run-1",
            configs_ref="configs",
            dim_id=dim_id,
            total_tokens=1234,
            total_ms=5678.0,
            adjudicated_points=[f"{dim_id}_2"],
            stage_traces=[],
            failed_points=failed_points or [],
        ),
    )


def _evaluation_all_failed(dim_id: str) -> DimEvaluation:
    """二级指标下全部观测点都失败时 engine 产出的空评价。"""
    return DimEvaluation(
        dim_id=dim_id,
        feedback_report=FeedbackReport(dim_score=None, radar=[], points={}),
        rater_chains_report=RaterChainsReport(chains=[], final_decisions=[]),
        run_trace=RunTrace(
            run_id="run-2",
            configs_ref="configs",
            dim_id=dim_id,
            total_tokens=0,
            total_ms=0.0,
            adjudicated_points=[],
            stage_traces=[],
            failed_points=[FailedPoint(point_id=f"{dim_id}_1", error="401 unauthorized")],
        ),
    )


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """把 Engine.from_configs 换成记录器，返回 {"args": ..., "kwargs": ..., "engine": ...}。"""
    box: dict[str, Any] = {"kwargs": None, "args": None, "engine": _RecordingEngine()}

    def _fake_from_configs(*args: Any, **kwargs: Any) -> _RecordingEngine:
        box["args"] = args
        box["kwargs"] = kwargs
        return box["engine"]

    monkeypatch.setattr(cli.Engine, "from_configs", _fake_from_configs)
    return box


def test_eval_reads_back_parsed_package(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    """eval 不再吃文件路径：按约定去 packages/{task}/{submission}/package.json 找包。"""
    result = _run_eval(packages_root, configs_root, "--dim", "D1")

    assert result.exit_code == 0, result.output
    package, dim = recorded["engine"].evaluate_calls[0]
    assert package.package_id == "testtask/student1"
    assert [u.markdown for u in package.units] == ["# 标题", "这是第一句。"]
    assert dim == "D1"


def test_eval_without_dim_evaluates_all_dims(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    result = _run_eval(packages_root, configs_root)

    assert result.exit_code == 0, result.output
    _package, dim = recorded["engine"].evaluate_calls[0]
    assert dim is None


def test_eval_passes_configs_task_and_output_dir(
    configs_root: Path, packages_root: Path, tmp_path: Path, recorded: dict[str, Any]
) -> None:
    out = tmp_path / "out"
    result = _run_eval(packages_root, configs_root, "--output-dir", str(out))

    assert result.exit_code == 0, result.output
    configs_arg, task_arg = recorded["args"]
    assert Path(configs_arg) == configs_root
    assert task_arg == "testtask"
    assert Path(recorded["kwargs"]["output_dir"]) == out
    assert "model_config_path" not in recorded["kwargs"]


# ── eval：--task / --submission 必须显式指定 ──────────────────────────────────


def test_eval_requires_task_and_lists_choices(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    """漏传 --task 时报错退出，并把可选任务列出来——不许有默认任务静默评错。"""
    result = runner.invoke(
        cli.app, ["eval", "--configs", str(configs_root), "--submission", "student1"]
    )

    assert result.exit_code == 1
    assert "--task" in result.output
    assert "testtask" in result.output
    assert recorded["engine"].evaluate_calls == []


def test_eval_requires_submission(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    result = runner.invoke(cli.app, ["eval", "--configs", str(configs_root), "--task", "testtask"])

    assert result.exit_code == 1
    assert "--submission" in result.output
    assert recorded["engine"].evaluate_calls == []


def test_eval_rejects_unknown_task(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    result = _run_eval(packages_root, configs_root, task="nosuchtask")

    assert result.exit_code == 1
    assert "nosuchtask" in result.output
    assert "testtask" in result.output
    assert recorded["engine"].evaluate_calls == []


# ── eval：找不到包 ───────────────────────────────────────────────────────────


def test_eval_missing_package_errors_without_engine(
    configs_root: Path, packages_root: Path, recorded: dict[str, Any]
) -> None:
    """包不存在：报人话，不调引擎。"""
    result = _run_eval(packages_root, configs_root, submission="没解析过的人")

    assert result.exit_code == 1
    assert "找不到数据包" in result.output
    assert "没解析过的人" in result.output
    assert recorded["engine"].evaluate_calls == []


@pytest.mark.parametrize(
    "exc",
    [
        EngineConfigError("model_config 缺少 providers.rater_2"),
        ConfigCompileError("Dimension rubric file not found: .../zz9_rubric.yaml"),
        AdjudicationError("观测点 'D1-1' 触发仲裁但缺少 rater_3"),
    ],
)
def test_eval_mas_error_prints_one_line_with_code(
    configs_root: Path, packages_root: Path, monkeypatch: pytest.MonkeyPatch, exc: MasError
) -> None:
    """所有 MasError 统一按错误码 + 说明打印，不甩 traceback。"""

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise exc

    monkeypatch.setattr(cli.Engine, "from_configs", _boom)

    result = _run_eval(packages_root, configs_root)

    assert result.exit_code == 1
    assert f"[{exc.code}]" in result.output
    assert str(exc) in result.output
    assert "Traceback" not in result.output


def test_eval_does_not_swallow_unexpected_bugs(
    configs_root: Path, packages_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非 MasError 异常代表代码 bug，CLI 不捕获。"""

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("unexpected internal bug")

    monkeypatch.setattr(cli.Engine, "from_configs", _boom)

    result = _run_eval(packages_root, configs_root)

    assert result.exit_code != 0
    assert isinstance(result.exception, RuntimeError)


def test_eval_rejects_missing_configs_dir(
    packages_root: Path, tmp_path: Path, recorded: dict[str, Any]
) -> None:
    result = _run_eval(packages_root, tmp_path / "nope")

    assert result.exit_code == 1
    assert "nope" in result.output
    assert recorded["engine"].evaluate_calls == []


def test_eval_exits_nonzero_when_nothing_scored(
    configs_root: Path, packages_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全维度失败时 engine 不再抛异常（否则会拖垮同 submission 其余二级指标），
    但 CLI 必须退非零——否则脚本会把"什么都没评出来"当成功。"""

    class _AllFailedEngine:
        def evaluate(self, _package: Any, dim: str | None = None) -> dict[str, Any]:
            return {"d1": _evaluation_all_failed("d1")}

    monkeypatch.setattr(cli.Engine, "from_configs", lambda *a, **k: _AllFailedEngine())

    result = _run_eval(packages_root, configs_root)

    assert result.exit_code == 1
    assert "全部观测点评价失败" in result.output
    assert "401 unauthorized" in result.output


# ── 打印 ──────────────────────────────────────────────────────────────────────


def test_render_summary_shows_scores_sources_and_totals() -> None:
    text = cli._render_summary({"d1": _evaluation("d1")})

    assert "d1" in text
    assert "3.5" in text
    assert "d1_1" in text
    assert "consensus" in text
    assert "d1_2" in text
    assert "adjudicated" in text
    assert "1234" in text


def test_render_summary_surfaces_failed_points() -> None:
    """失败隔离下被跳过的观测点必须打印出来，否则用户以为评了全部维度。"""
    evaluation = _evaluation("D1", failed_points=[FailedPoint(point_id="D1_3", error="boom")])

    text = cli._render_summary({"D1": evaluation})

    assert "D1_3" in text
    assert "boom" in text


# ── config validate ───────────────────────────────────────────────────────────


def test_config_validate_passes_on_valid_configs(configs_root: Path) -> None:
    result = _run_validate(configs_root)

    assert result.exit_code == 0, result.output
    assert "testtask" in result.output
    assert "D1" in result.output
    assert "D2" in result.output
    assert "隐含观测点" in result.output
    assert "PASS: 配置校验通过。" in result.output


def test_config_validate_fails_when_configs_root_missing(tmp_path: Path) -> None:
    result = _run_validate(tmp_path / "nope")

    assert result.exit_code == 1
    assert "nope" in result.output


def test_config_validate_fails_when_adjudication_policy_missing(configs_root: Path) -> None:
    """仲裁策略按约定固定在 {configs}/adjudication.yaml，缺了要报出来。"""
    (configs_root / "adjudication.yaml").unlink()

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "adjudication.yaml" in result.output


def test_config_validate_fails_when_prompt_reference_is_broken(configs_root: Path) -> None:
    (configs_root / "prompts" / "select.yaml").unlink()

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "select.yaml" in result.output


def test_config_validate_fails_when_task_has_no_rubric(configs_root: Path) -> None:
    (configs_root / "tasks" / "testtask" / "rubric.yaml").unlink()

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "testtask" in result.output


# ── config validate 覆盖 model_config ─────────────────────────────────────────


def test_config_validate_also_checks_model_config(configs_root: Path) -> None:
    """model_config 现在是模型/参数的唯一来源且必填项变多，config validate 必须
    一并校验它——否则漏填 model 要等到真跑评价才炸。"""
    (configs_root / "model_config.yaml").write_text(_MODEL_CONFIG_OK, encoding="utf-8")

    result = _run_validate(configs_root)

    assert result.exit_code == 0, result.output
    assert "rater_1" in result.output
    assert "feedback" in result.output


def test_config_validate_fails_when_model_config_missing_required_field(configs_root: Path) -> None:
    (configs_root / "model_config.yaml").write_text(
        _MODEL_CONFIG_OK.replace(
            'rater_2: {client: openai, model: "m", ', "rater_2: {client: openai, "
        ),
        encoding="utf-8",
    )

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "model" in result.output
    assert "rater_2" in result.output


def test_config_validate_fails_when_model_config_missing_required_provider(
    configs_root: Path,
) -> None:
    lines = [ln for ln in _MODEL_CONFIG_OK.splitlines() if "rater_2:" not in ln]
    (configs_root / "model_config.yaml").write_text("\n".join(lines), encoding="utf-8")

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "rater_2" in result.output


def test_config_validate_does_not_need_any_api_key(
    configs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """校验只看结构、不建 provider——CI 里没有 .env 也必须能跑通。"""
    for var in ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "LLM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    (configs_root / "model_config.yaml").write_text(_MODEL_CONFIG_OK, encoding="utf-8")

    result = _run_validate(configs_root)

    assert result.exit_code == 0, result.output


def test_config_validate_reports_missing_model_config(configs_root: Path) -> None:
    """configs 根目录下没有 model_config.yaml 时要报出来，而不是默默跳过。"""
    (configs_root / "model_config.yaml").unlink()

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "model_config" in result.output


# ── prompt ────────────────────────────────────────────────────────────────────


def test_prompt_command_replays_stage_prompts_from_artifacts(
    configs_root: Path, packages_root: Path, tmp_path: Path
) -> None:
    """CLI `prompt` 与 Engine 共用评委链：回放出的三段 prompt 与实际发给模型的逐字一致。"""
    from src.engine import Engine
    from tests.support.fake_llm import CallLog, LLMCall, scripted_models

    (configs_root / "tasks" / "testtask" / "guidance.yaml").write_text(
        'overall: "重点看实验误差。"\n', encoding="utf-8"
    )
    output_dir = tmp_path / "artifacts"
    package = DataPackage.model_validate_json(
        (packages_root / "testtask" / "student1" / "package.json").read_text(encoding="utf-8")
    )

    def _respond(call: LLMCall) -> dict[str, Any] | str:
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
                "rationale": "证据充分",
            }
        if call.stage == "feedback":
            return {"feedback": "反馈正文"}
        raise AssertionError(call.stage)

    log = CallLog()
    engine = Engine.from_configs(
        configs_root,
        "testtask",
        models=scripted_models(_respond, log),
        output_dir=output_dir,
    )
    engine.evaluate(package, dim="D1")

    for stage in ("extract", "score"):
        result = runner.invoke(
            cli.app,
            [
                "prompt",
                "--task",
                "testtask",
                "--submission",
                "student1",
                "--dim",
                "D1",
                "--stage",
                stage,
                "--configs",
                str(configs_root),
                "--packages",
                str(packages_root),
                "--output-dir",
                str(output_dir),
            ],
        )
        assert result.exit_code == 0, result.output
        sent = log.prompts(stage=stage, point_id="D1-1", rater="rater_1")[0]
        assert sent in result.output

    result = runner.invoke(
        cli.app,
        [
            "prompt",
            "--task",
            "testtask",
            "--submission",
            "student1",
            "--stage",
            "overall_feedback",
            "--configs",
            str(configs_root),
            "--packages",
            str(packages_root),
            "--output-dir",
            str(output_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    overall = next(r.call for r in log.records if r.call.stage == "overall_feedback")
    assert overall.prompt in result.output


def test_config_validate_rejects_wrong_case_dim_in_guidance(configs_root: Path) -> None:
    """guidance.yaml 的 by_dim 按原文 dim_id 区分大小写校验。"""
    (configs_root / "tasks" / "testtask" / "guidance.yaml").write_text(
        'by_dim:\n  d1: "小写的 d1 不该通过"\n', encoding="utf-8"
    )

    result = _run_validate(configs_root)

    assert result.exit_code == 1
    assert "CONFIG_INVALID" in result.output
    assert "d1" in result.output


def test_main_loads_dotenv_only_at_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """导入 scripts.cli 不应产生修改环境变量的副作用，只在 main() 启动时加载 .env。"""
    calls: list[str] = []
    monkeypatch.setattr(cli, "load_dotenv", lambda: calls.append("dotenv"))
    monkeypatch.setattr(cli, "app", lambda: calls.append("app"))

    cli.main()

    assert calls == ["dotenv", "app"]


def test_run_request_accepts_text_with_custom_rubric(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.contracts.evaluation import EvaluationResult
    from src.engine import Engine
    from tests.support.fake_llm import CallLog, scripted_models
    from tests.unit.test_v4_evaluation import responder

    engine = Engine.from_configs("configs", models=scripted_models(responder, CallLog()))
    monkeypatch.setattr(cli.Engine, "from_configs", lambda *args: engine)
    result = runner.invoke(
        cli.app,
        [
            "run-request",
            "--request",
            "docs/v4/examples/text.request.json",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    saved = EvaluationResult.model_validate_json(
        (tmp_path / "writing-demo/work-01/evaluation_result.json").read_text()
    )
    assert saved.summary.scored_points == 1
    assert saved.summary.insufficient_evidence_points == 1
    assert saved.overall_feedback is not None


def test_run_request_rejects_old_version_before_loading_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = json.loads(Path("docs/v4/examples/text.request.json").read_text())
    body["schema_version"] = 3
    path = tmp_path / "old.json"
    path.write_text(json.dumps(body))
    monkeypatch.setattr(
        cli.Engine,
        "from_configs",
        lambda *args: pytest.fail("invalid request must not load models"),
    )
    result = runner.invoke(cli.app, ["run-request", "--request", str(path)])
    assert result.exit_code == 1
    assert "schema_version" in result.output
