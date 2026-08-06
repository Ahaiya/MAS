"""路径构造是新的信任边界：正则 + 归属断言两道，穿越攻击不能只靠正则。"""

from pathlib import Path

import pytest

from workbench.paths import UnsafePathError, Workspace, validate_id

_HOSTILE = [
    "../../etc/passwd",
    "..",
    "a/b",
    ".hidden",
    "",
    "a b",
    "task;rm -rf",
    "任务",  # 中文也不放行：它会进三处目录名，跨平台大小写/编码差异不值得赌
]


@pytest.mark.parametrize("value", _HOSTILE)
def test_hostile_identifiers_are_rejected(value: str) -> None:
    with pytest.raises(UnsafePathError):
        validate_id(value, field="task")


@pytest.mark.parametrize("value", ["experiment", "2025213289", "a1", "task_2-b"])
def test_ordinary_identifiers_pass(value: str) -> None:
    assert validate_id(value, field="task") == value


def test_error_message_names_the_field_and_the_value() -> None:
    with pytest.raises(UnsafePathError) as exc:
        validate_id("../x", field="submission")

    assert "submission" in str(exc.value)
    assert "../x" in str(exc.value)


@pytest.mark.parametrize("value", _HOSTILE)
def test_no_workspace_path_can_be_built_from_a_hostile_id(tmp_path: Path, value: str) -> None:
    """构造函数本身就该拒——不是「拼出来之后再检查」。"""
    workspace = Workspace(
        configs_root=tmp_path / "configs",
        packages_root=tmp_path / "packages",
        artifacts_root=tmp_path / "artifacts",
        batches_root=tmp_path / "batches",
    )

    for build in (
        lambda: workspace.task_dir(value),
        lambda: workspace.rubric_file(value, "a1"),
        lambda: workspace.rubric_file("t1", value),
        lambda: workspace.package_dir("t1", value),
        lambda: workspace.artifact_dir("t1", value),
        lambda: workspace.dim_artifact_dir("t1", "s1", value),
        lambda: workspace.batch_file(value),
    ):
        with pytest.raises(UnsafePathError):
            build()


def test_paths_land_where_expected(tmp_path: Path) -> None:
    workspace = Workspace(
        configs_root=tmp_path / "configs",
        packages_root=tmp_path / "packages",
        artifacts_root=tmp_path / "artifacts",
        batches_root=tmp_path / "batches",
    )

    assert workspace.rubric_file("t1", "a1") == (
        tmp_path / "configs" / "tasks" / "t1" / "dimension" / "a1_rubric.yaml"
    )
    assert workspace.guidance_file("t1") == tmp_path / "configs" / "tasks" / "t1" / "guidance.yaml"
    assert workspace.source_dir("t1", "s1") == tmp_path / "packages" / "t1" / "s1" / "source"
    assert workspace.review_file("t1", "s1") == tmp_path / "artifacts" / "t1" / "s1" / "review.json"


def test_a_symlinked_escape_is_caught_by_the_ownership_assertion(tmp_path: Path) -> None:
    """正则挡不住这一层：标识符本身完全合法，逃逸发生在文件系统上。"""
    configs = tmp_path / "configs"
    (configs / "tasks").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (configs / "tasks" / "evil").symlink_to(outside)

    with pytest.raises(UnsafePathError):
        Workspace(configs_root=configs).task_dir("evil")
