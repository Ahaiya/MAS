"""仲裁策略（adjudication.yaml）的加载与中文校验报错。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from src.config.compiler import load_adjudication_policy
from src.contracts.configuration import AdjudicationPolicy
from src.contracts.errors import ConfigCompileError


def _write(tmp_path: Path, body: str) -> Path:
    (tmp_path / "adjudication.yaml").write_text(body, encoding="utf-8")
    return tmp_path


def test_loads_valid_adjudication_policy(tmp_path: Path) -> None:
    policy = load_adjudication_policy(
        _write(tmp_path, "score_gap_threshold: 1\ndrift_min_dimensions: 2\n")
    )

    assert policy == AdjudicationPolicy(score_gap_threshold=1, drift_min_dimensions=2)
    with pytest.raises(ValidationError):
        policy.score_gap_threshold = 9  # type: ignore[misc]


def test_missing_file_raises_config_compile_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError, match=r"adjudication\.yaml"):
        load_adjudication_policy(tmp_path)


def test_missing_required_field_reports_file_field_and_reason(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError) as exc:
        load_adjudication_policy(_write(tmp_path, "score_gap_threshold: 1\n"))

    msg = str(exc.value)
    assert "adjudication.yaml" in msg
    assert "drift_min_dimensions：缺少必填字段" in msg


@pytest.mark.parametrize("bad_value", ["true", '"2"', "1.5"])
def test_non_integer_threshold_is_rejected(tmp_path: Path, bad_value: str) -> None:
    with pytest.raises(ConfigCompileError) as exc:
        load_adjudication_policy(
            _write(tmp_path, f"score_gap_threshold: {bad_value}\ndrift_min_dimensions: 2\n")
        )

    msg = str(exc.value)
    assert "adjudication.yaml" in msg
    assert "score_gap_threshold：必须是整数" in msg


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError) as exc:
        load_adjudication_policy(
            _write(tmp_path, "score_gap_threshold: 1\ndrift_min_dimensions: 2\nscore_gap: 3\n")
        )

    msg = str(exc.value)
    assert "adjudication.yaml" in msg
    assert "score_gap：无法识别的字段" in msg


def test_non_mapping_top_level_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError) as exc:
        load_adjudication_policy(_write(tmp_path, "- 1\n- 2\n"))

    msg = str(exc.value)
    assert "adjudication.yaml" in msg
    assert "应是一组键值对" in msg


def test_invalid_yaml_raises_config_compile_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError, match="YAML"):
        load_adjudication_policy(_write(tmp_path, "score_gap_threshold: [unclosed\n"))
