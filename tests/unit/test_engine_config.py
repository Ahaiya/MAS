"""`src/engine_config.py` 与 `src/providers/chat_models.py` 的配置契约测试。

核心不变式：**model_config.yaml 是模型/参数的唯一来源，.env 只装密钥值**。
任何「配置没写全就悄悄用别的值顶上」的路径都必须报错——静默降级正是这套配置
要杜绝的事（一次跑成了单评委却以为跑了双评，从产物上根本看不出来）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI

from src.engine_config import (
    DEFAULT_RUNTIME,
    EngineConfigError,
    build_chat_models,
    load_model_config,
    load_runtime_config,
)

_ENV_KEYS = ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "LLM_API_KEY", "LLM_MODEL", "LLM_API_BASE")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例都从干净环境出发——否则本机 .env 会把断言染成假绿。"""
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _write(tmp_path: Path, data: Any) -> Path:
    path = tmp_path / "model_config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _deepseek_entry() -> dict[str, Any]:
    return {
        "client": "deepseek",
        "model": "deepseek-chat",
        "api_base": "https://api.deepseek.com/v1",
        "api_key_env": "DEEPSEEK_API_KEY",
        "params": {"temperature": 0.0},
    }


def _qwen_entry() -> dict[str, Any]:
    return {
        "client": "openai",
        "model": "qwen-plus",
        "api_base": "https://dashscope.example.com/compatible-mode/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
        "params": {"temperature": 0.0, "extra_body": {"enable_thinking": False}},
    }


def _minimal_config(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "providers": {
            "rater_1": _deepseek_entry(),
            "rater_2": _qwen_entry(),
            "feedback": _deepseek_entry(),
            "rater_3": _deepseek_entry(),
            "overall_feedback": _deepseek_entry(),
        }
    }
    data.update(extra)
    return data


def _set_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-a")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-b")


# ── 建模型：没有任何兜底 ──────────────────────────────────────────────────────


def test_each_role_requires_its_own_key_without_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LLM_API_KEY 兜底已删——否则 A 厂商的 key 会被发给 B 厂商，换来一句莫名其妙的 401。"""
    monkeypatch.setenv("LLM_API_KEY", "sk-some-other-vendor")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-b")
    config = load_model_config(_write(tmp_path, _minimal_config()))

    with pytest.raises(EngineConfigError, match="DEEPSEEK_API_KEY"):
        build_chat_models(config)


def test_empty_key_is_treated_as_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_keys(monkeypatch)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    config = load_model_config(_write(tmp_path, _minimal_config()))

    with pytest.raises(EngineConfigError, match="DASHSCOPE_API_KEY"):
        build_chat_models(config)


def test_client_selects_the_langchain_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_keys(monkeypatch)

    models = build_chat_models(load_model_config(_write(tmp_path, _minimal_config())))

    assert isinstance(models["rater_1"], ChatDeepSeek)
    assert type(models["rater_2"]) is ChatOpenAI


def test_params_runtime_and_endpoint_reach_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超时/重试来自 yaml 的 runtime 段，厂商参数（如 extra_body）原样透传。"""
    _set_keys(monkeypatch)
    path = _write(tmp_path, _minimal_config(runtime={"timeout_seconds": 12, "max_retries": 7}))

    qwen = build_chat_models(load_model_config(path))["rater_2"]

    assert isinstance(qwen, ChatOpenAI)
    assert qwen.model_name == "qwen-plus"
    assert qwen.openai_api_base == "https://dashscope.example.com/compatible-mode/v1"
    assert qwen.request_timeout == 12.0
    assert qwen.max_retries == 7
    assert qwen.temperature == 0.0
    assert qwen.extra_body == {"enable_thinking": False}


# ── providers 段 ────────────────────────────────────────────────────────────


def test_loads_every_declared_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_keys(monkeypatch)
    config = _minimal_config()
    config["providers"]["rater_3"] = _deepseek_entry()

    models = build_chat_models(load_model_config(_write(tmp_path, config)))

    assert set(models) == {"rater_1", "rater_2", "rater_3", "feedback", "overall_feedback"}


@pytest.mark.parametrize(
    "missing", ["rater_1", "rater_2", "feedback", "rater_3", "overall_feedback"]
)
def test_missing_required_provider_raises(tmp_path: Path, missing: str) -> None:
    config = _minimal_config()
    del config["providers"][missing]

    with pytest.raises(EngineConfigError, match=missing):
        load_model_config(_write(tmp_path, config))


@pytest.mark.parametrize("field", ["client", "model", "api_base", "api_key_env"])
def test_provider_entry_missing_required_field_raises(tmp_path: Path, field: str) -> None:
    config = _minimal_config()
    del config["providers"]["rater_1"][field]

    with pytest.raises(EngineConfigError) as excinfo:
        load_model_config(_write(tmp_path, config))

    assert f"providers.rater_1.{field}" in str(excinfo.value)
    assert "缺少必填字段" in str(excinfo.value)


@pytest.mark.parametrize("field", ["model", "api_base"])
def test_provider_entry_empty_field_raises(tmp_path: Path, field: str) -> None:
    """model / api_base 只能来自 yaml；空串不会回落到任何环境变量或硬编码默认值。"""
    config = _minimal_config()
    config["providers"]["rater_1"][field] = ""

    with pytest.raises(EngineConfigError, match=f"providers.rater_1.{field}：不能为空"):
        load_model_config(_write(tmp_path, config))


def test_unknown_client_is_rejected(tmp_path: Path) -> None:
    config = _minimal_config()
    config["providers"]["rater_1"]["client"] = "anthropic"

    with pytest.raises(EngineConfigError, match=r"providers.rater_1.client"):
        load_model_config(_write(tmp_path, config))


def test_typo_in_provider_entry_is_rejected(tmp_path: Path) -> None:
    config = _minimal_config()
    config["providers"]["rater_1"]["param"] = {"temperature": 0.5}

    with pytest.raises(EngineConfigError, match=r"providers.rater_1.param：无法识别的字段"):
        load_model_config(_write(tmp_path, config))


def test_old_format_gives_a_pointed_error(tmp_path: Path) -> None:
    """旧格式（raters:/stages: 分组）要报得明确——只能靠这条错误告诉人「你这是旧格式」。"""
    old = {"raters": {"rater_1": _deepseek_entry()}, "stages": _deepseek_entry()}

    with pytest.raises(EngineConfigError, match="providers"):
        load_model_config(_write(tmp_path, old))


def test_missing_model_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(EngineConfigError, match="不存在"):
        load_model_config(tmp_path / "nope.yaml")


def test_top_level_that_is_not_a_mapping_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(EngineConfigError, match="键值对"):
        load_model_config(_write(tmp_path, ["providers"]))


# ── runtime 段 ──────────────────────────────────────────────────────────────


def test_runtime_section_is_read(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        _minimal_config(
            runtime={
                "max_workers": 3,
                "timeout_seconds": 45,
                "max_retries": 5,
                "context_budget_tokens": 12000,
            }
        ),
    )

    runtime = load_runtime_config(path)

    assert runtime.max_workers == 3
    assert runtime.timeout_seconds == 45.0
    assert runtime.max_retries == 5
    assert runtime.context_budget_tokens == 12000
    assert load_model_config(path).runtime == runtime


def test_runtime_section_may_be_omitted_entirely(tmp_path: Path) -> None:
    """runtime 是可选的运行期参数——缺了用默认值，不像 providers 那样报错。"""
    runtime = load_runtime_config(_write(tmp_path, _minimal_config()))

    assert runtime == DEFAULT_RUNTIME
    assert (runtime.max_workers, runtime.timeout_seconds, runtime.max_retries) == (8, 60.0, 3)
    assert runtime.context_budget_tokens == 48000


def test_runtime_falls_back_when_file_missing(tmp_path: Path) -> None:
    """注入模型的测试路径根本没有配置文件，仍要拿到一套默认值。"""
    assert load_runtime_config(tmp_path / "nope.yaml") == DEFAULT_RUNTIME


def test_runtime_only_file_is_enough_for_runtime(tmp_path: Path) -> None:
    path = _write(tmp_path, {"runtime": {"max_workers": 2}})

    assert load_runtime_config(path).max_workers == 2


# 「整段缺失 → 用默认值」是有意为之。但「写了但写错」是人打错字，必须当场报错。


def test_unknown_runtime_key_is_rejected(tmp_path: Path) -> None:
    """拼错的键必须报错——静默忽略等于让人以为自己调了参数，其实没有。"""
    path = _write(tmp_path, _minimal_config(runtime={"max_worker": 3}))

    with pytest.raises(EngineConfigError) as excinfo:
        load_runtime_config(path)

    assert "runtime.max_worker：无法识别的字段" in str(excinfo.value)
    assert "max_workers" in str(excinfo.value)  # 提示正确拼法


def test_removed_retry_delay_is_rejected(tmp_path: Path) -> None:
    """重试间隔改由 SDK 指数退避，旧字段写着却不生效会误导人，所以直接报错。"""
    path = _write(tmp_path, _minimal_config(runtime={"retry_delay_seconds": 1}))

    with pytest.raises(EngineConfigError, match="retry_delay_seconds"):
        load_runtime_config(path)


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_max_workers_is_rejected(tmp_path: Path, bad: int) -> None:
    path = _write(tmp_path, _minimal_config(runtime={"max_workers": bad}))

    with pytest.raises(EngineConfigError, match=r"runtime.max_workers：必须 >= 1"):
        load_runtime_config(path)


@pytest.mark.parametrize("bad", [0, -5])
def test_non_positive_timeout_is_rejected(tmp_path: Path, bad: int) -> None:
    path = _write(tmp_path, _minimal_config(runtime={"timeout_seconds": bad}))

    with pytest.raises(EngineConfigError, match=r"runtime.timeout_seconds：必须 > 0"):
        load_runtime_config(path)


def test_negative_retry_values_are_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, _minimal_config(runtime={"max_retries": -1}))

    with pytest.raises(EngineConfigError, match="max_retries"):
        load_runtime_config(path)


@pytest.mark.parametrize(
    "bad_runtime",
    [
        {"max_workers": "eight"},
        {"max_workers": [1, 2]},
        {"timeout_seconds": None},
        {"context_budget_tokens": "many"},
        {"context_budget_tokens": 0},
    ],
    ids=["non-numeric", "list-value", "null-value", "budget-non-numeric", "budget-zero"],
)
def test_wrong_runtime_value_is_a_config_error(tmp_path: Path, bad_runtime: Any) -> None:
    """一个字符的 yaml 笔误不该让 CLI 甩一屏 traceback——EngineConfigError 才在
    CLI 的「用户能自己修」错误网里。"""
    field = next(iter(bad_runtime))

    with pytest.raises(EngineConfigError, match=f"runtime.{field}"):
        load_runtime_config(_write(tmp_path, _minimal_config(runtime=bad_runtime)))


def test_runtime_that_is_not_a_mapping_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(EngineConfigError, match="键值对"):
        load_runtime_config(_write(tmp_path, _minimal_config(runtime="nope")))


def test_model_output_limit_is_bounded_by_reserved_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_keys(monkeypatch)
    config = _minimal_config(runtime={"output_reserve_tokens": 512})
    models = build_chat_models(load_model_config(_write(tmp_path, config)))
    assert all(model.max_tokens == 512 for model in models.values())
    config["providers"]["rater_1"]["params"]["max_tokens"] = 513
    with pytest.raises(EngineConfigError, match="output_reserve_tokens"):
        load_model_config(_write(tmp_path, config))
