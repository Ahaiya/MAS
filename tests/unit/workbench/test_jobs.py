"""一条批次任务干什么：幂等跳过与源文件筛选。

真的解析/评价要花钱、要网络，这里只盖住不花钱的那几条分支——跳过的判定、
文件筛选、缺材料的报错。"""

from pathlib import Path

import pytest

from workbench.envelope import NotFoundError
from workbench.jobs import make_eval_runner, source_files
from workbench.paths import Workspace


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(
        configs_root=tmp_path / "configs",
        packages_root=tmp_path / "packages",
        artifacts_root=tmp_path / "artifacts",
        batches_root=tmp_path / "batches",
    )


def test_eval_skips_when_feedback_already_exists(workspace: Workspace) -> None:
    """默认跳过已有产物——「只重跑失败的那几个」就是重新发起一次的默认行为。"""
    dim_dir = workspace.dim_artifact_dir("t1", "s1", "a1")
    dim_dir.mkdir(parents=True)
    (dim_dir / "feedback.json").write_text("{}", encoding="utf-8")

    assert make_eval_runner(workspace, "t1", force=False)("s1", "a1") is False


def test_eval_without_a_package_says_it_is_not_parsed_yet(workspace: Workspace) -> None:
    """没解析就评价，报的是「这份提交还没解析过」，不是某个文件不存在。"""
    with pytest.raises(NotFoundError) as exc:
        make_eval_runner(workspace, "t1", force=False)("s1", "a1")

    assert "还没解析" in str(exc.value)


def test_source_files_skips_junk_and_hidden_files(workspace: Workspace) -> None:
    source = workspace.source_dir("t1", "s1")
    (source / "__MACOSX").mkdir(parents=True)
    (source / "__MACOSX" / "report.pdf").write_bytes(b"x")
    (source / ".DS_Store").write_bytes(b"x")
    (source / "report.pdf").write_bytes(b"x")

    assert [p.name for p in source_files(workspace, "t1", "s1")] == ["report.pdf"]


def test_source_files_of_an_unknown_submission_is_empty(workspace: Workspace) -> None:
    assert source_files(workspace, "t1", "nobody") == []
