from pathlib import Path

import pytest

from src.config.compiler import load_adjudication_policy
from src.contracts.errors import ConfigCompileError


def test_loads_fixed_disagreement_policy(tmp_path: Path) -> None:
    (tmp_path / "adjudication.yaml").write_text("mode: any_disagreement\n")
    assert load_adjudication_policy(tmp_path).mode == "any_disagreement"


@pytest.mark.parametrize(
    "body",
    [
        "score_gap_threshold: 1",
        "drift_min_points: 2",
        "mode: threshold",
        "- 1\n- 2",
        "mode: [unclosed",
    ],
)
def test_invalid_policy_reports_file(tmp_path: Path, body: str) -> None:
    (tmp_path / "adjudication.yaml").write_text(body)
    with pytest.raises(ConfigCompileError, match=r"adjudication\.yaml"):
        load_adjudication_policy(tmp_path)


def test_missing_file_is_explicit(tmp_path: Path) -> None:
    with pytest.raises(ConfigCompileError, match=r"adjudication\.yaml"):
        load_adjudication_policy(tmp_path)
