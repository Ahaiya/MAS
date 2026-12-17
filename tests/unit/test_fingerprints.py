"""量规指纹（v2）与分数层指纹。

两者答的是不同的问题，界面上要分开说：
- 量规指纹：**评分标准**变没变（变了 → 需要重跑），按 dim 子树 + 量表计算（ADR-0005、ADR-0008）
- 分数层指纹：**结果**变没变（变了 → 教师的改判要重新确认）"""

from pathlib import Path

import pytest

from src.config.compiler import load_rubric
from src.contracts.rubric import Dim, Rubric, Scale
from src.contracts.scoring import ScoreSource
from src.fingerprints import rubric_fingerprint, score_fingerprint

_RUBRIC_YAML = """
# 一行注释，改它不该让全班结果标过期
id: "demo-rubric"
name: "示例量规"
scale:
  min: 1
  max: 4
  levels:
    4: "优秀"
    3: "良好"
    2: "合格"
    1: "待改进"
domains:
  - id: "A"
    name: "问题认知与分析能力"
    dims:
      - id: "A1"
        name: "复杂问题的识别和界定"
        description: "考察学生识别关键变量的能力。"
        points:
          - id: "A1-1"
            name: "关键变量识别的全面性"
            weight: 0.6
            descriptors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
          - id: "A1-2"
            name: "边界条件的界定"
            weight: 0.4
            descriptors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
"""


def _fingerprint_of(tmp_path: Path, yaml_text: str, *, dim_id: str = "A1") -> str:
    task_dir = tmp_path / "tasks" / "t1"
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "rubric.yaml").write_text(yaml_text, encoding="utf-8")
    rubric = load_rubric(tmp_path, "t1")
    dim = rubric.get_dim(dim_id)
    assert dim is not None
    return rubric_fingerprint(dim, rubric.scale)


# ── 钉死的 v2 指纹值 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("dim_id", "expected"),
    [
        ("A1", "a5074648a97133a0"),
        ("A3", "8ed83205a776b5b7"),
        ("B1", "56ef657691ea99ce"),
        ("C3", "e8bb1baa9fff1d35"),
        ("D1", "abc0fbb9b390a6cb"),
        ("D3", "e0d1a2f605c1508b"),
        ("F2", "1108c02037cb8a35"),
    ],
)
def test_experiment_rubric_fingerprints_are_pinned(dim_id: str, expected: str) -> None:
    """钉死 experiment 量规各 dim 的 v2 指纹，避免无意改动规范化结构。"""
    configs_root = Path(__file__).resolve().parents[2] / "configs"
    rubric = load_rubric(configs_root, "experiment")
    dim = rubric.get_dim(dim_id)
    assert dim is not None

    assert rubric_fingerprint(dim, rubric.scale) == expected


def test_indentation_and_comments_do_not_change_the_fingerprint(tmp_path: Path) -> None:
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    reformatted = _RUBRIC_YAML.replace("# 一行注释，改它不该让全班结果标过期\n", "\n\n").replace(
        'descriptors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}',
        "descriptors:\n"
        "              4: 四档\n"
        "              3: 三档\n"
        "              2: 二档\n"
        "              1: 一档",
    )

    assert _fingerprint_of(tmp_path, reformatted) == baseline


def test_dim_name_and_id_are_excluded(tmp_path: Path) -> None:
    """dim.name 与 dim.id 不进 prompt 或计算，改显示名或编号不触发过期（ADR-0005）。"""
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    renamed = _RUBRIC_YAML.replace("复杂问题的识别和界定", "换个显示名").replace(
        'id: "A1"', 'id: "Z9"'
    )

    assert _fingerprint_of(tmp_path, renamed, dim_id="Z9") == baseline


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("考察学生识别关键变量的能力。", "换一段指标解释。"),
        ('"四档"', '"改过的四档"'),
        ('"关键变量识别的全面性"', '"换个观测点名"'),
        ('4: "优秀"', '4: "卓越"'),
    ],
)
def test_anything_that_reaches_the_model_changes_the_fingerprint(
    tmp_path: Path, old: str, new: str
) -> None:
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)

    assert _fingerprint_of(tmp_path, _RUBRIC_YAML.replace(old, new)) != baseline


def test_reweighting_changes_the_fingerprint(tmp_path: Path) -> None:
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    reweighted = _RUBRIC_YAML.replace("weight: 0.6", "weight: 0.7").replace(
        "weight: 0.4", "weight: 0.3"
    )

    assert _fingerprint_of(tmp_path, reweighted) != baseline


def test_changing_the_number_of_levels_changes_the_fingerprint(tmp_path: Path) -> None:
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    five_levels = (
        _RUBRIC_YAML.replace("max: 4", "max: 5")
        .replace('    4: "优秀"', '    5: "卓越"\n    4: "优秀"')
        .replace("descriptors: {4:", 'descriptors: {5: "五档", 4:')
    )

    assert _fingerprint_of(tmp_path, five_levels) != baseline


def test_implicit_dim_has_distinct_fingerprint_from_explicit_point() -> None:
    scale = Scale(min=1, max=4, levels={4: "优秀", 3: "良好", 2: "合格", 1: "待改进"})
    descriptors = {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
    implicit_dim = Dim.model_validate({"id": "A2", "name": "整体指标", "descriptors": descriptors})
    explicit_dim = Dim.model_validate(
        {
            "id": "A2",
            "name": "整体指标",
            "points": [{"id": "A2", "name": "整体指标", "weight": 1.0, "descriptors": descriptors}],
        }
    )

    assert rubric_fingerprint(implicit_dim, scale) != rubric_fingerprint(explicit_dim, scale)


def test_unrelated_dim_change_does_not_affect_other_dim_fingerprint() -> None:
    """按 dim 子树计算：改 B1 不影响 A1 的指纹。"""
    scale = {"min": 1, "max": 4, "levels": {4: "优秀", 3: "良好", 2: "合格", 1: "待改进"}}
    descriptors = {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
    rubric_1 = Rubric.model_validate(
        {
            "id": "r",
            "name": "r",
            "scale": scale,
            "domains": [
                {
                    "id": "A",
                    "name": "A",
                    "dims": [
                        {"id": "A1", "name": "A1", "descriptors": descriptors},
                        {"id": "B1", "name": "B1", "descriptors": descriptors},
                    ],
                }
            ],
        }
    )
    rubric_2 = Rubric.model_validate(
        {
            "id": "r",
            "name": "r",
            "scale": scale,
            "domains": [
                {
                    "id": "A",
                    "name": "A",
                    "dims": [
                        {"id": "A1", "name": "A1", "descriptors": descriptors},
                        {
                            "id": "B1",
                            "name": "B1",
                            "descriptors": {**descriptors, 4: "改了四档"},
                        },
                    ],
                }
            ],
        }
    )

    assert rubric_fingerprint(rubric_1.get_dim("A1"), rubric_1.scale) == rubric_fingerprint(
        rubric_2.get_dim("A1"), rubric_2.scale
    )
    assert rubric_fingerprint(rubric_1.get_dim("B1"), rubric_1.scale) != rubric_fingerprint(
        rubric_2.get_dim("B1"), rubric_2.scale
    )


# ── 分数层指纹 ───────────────────────────────────────────────────────────────


def test_same_scores_and_sources_give_the_same_fingerprint() -> None:
    first = {"A1-1": (4, ScoreSource.CONSENSUS.value), "A1-2": (3, ScoreSource.ADJUDICATED.value)}
    second = {"A1-2": (3, ScoreSource.ADJUDICATED.value), "A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint(first) == score_fingerprint(second)


def test_changed_score_changes_the_fingerprint() -> None:
    base = {"A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint({"A1-1": (3, ScoreSource.CONSENSUS.value)}) != score_fingerprint(base)


def test_changed_source_changes_the_fingerprint() -> None:
    base = {"A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint({"A1-1": (4, ScoreSource.ADJUDICATED.value)}) != score_fingerprint(
        base
    )


def test_missing_point_changes_the_fingerprint() -> None:
    base = {"A1-1": (4, "consensus"), "A1-2": (3, "consensus")}

    assert score_fingerprint({"A1-1": (4, "consensus")}) != score_fingerprint(base)


def test_empty_scores_fingerprint_is_empty() -> None:
    assert score_fingerprint({}) == ""


# ── 提示词与配置指纹 ──────────────────────────────────────────────────────────


def test_prompt_and_configs_fingerprints_detect_real_changes() -> None:
    from langchain_core.prompts import ChatPromptTemplate

    from src.contracts.configuration import AdjudicationPolicy
    from src.fingerprints import configs_fingerprint, engine_version, prompt_fingerprint

    t1 = ChatPromptTemplate.from_messages([("human", "hello {{ x }}")], template_format="jinja2")
    t2 = ChatPromptTemplate.from_messages([("human", "hello {{ x }}")], template_format="jinja2")
    t3 = ChatPromptTemplate.from_messages([("human", "changed {{ x }}")], template_format="jinja2")

    assert prompt_fingerprint(t1) == prompt_fingerprint(t2)
    assert prompt_fingerprint(t1) != prompt_fingerprint(t3)

    policy = AdjudicationPolicy(score_gap_threshold=1, drift_min_points=2)
    base = configs_fingerprint(
        policy=policy,
        prompt_fingerprints={"select": prompt_fingerprint(t1)},
        models={"rater_1": "deepseek-chat", "rater_2": "qwen-plus"},
    )
    # 顺序无关
    reordered = configs_fingerprint(
        policy=policy,
        prompt_fingerprints={"select": prompt_fingerprint(t2)},
        models={"rater_2": "qwen-plus", "rater_1": "deepseek-chat"},
    )
    assert base == reordered
    # 任一维度变化都会改变指纹
    assert (
        configs_fingerprint(
            policy=AdjudicationPolicy(score_gap_threshold=2, drift_min_points=2),
            prompt_fingerprints={"select": prompt_fingerprint(t1)},
            models={"rater_1": "deepseek-chat", "rater_2": "qwen-plus"},
        )
        != base
    )
    assert (
        configs_fingerprint(
            policy=policy,
            prompt_fingerprints={"select": prompt_fingerprint(t3)},
            models={"rater_1": "deepseek-chat", "rater_2": "qwen-plus"},
        )
        != base
    )
    assert (
        configs_fingerprint(
            policy=policy,
            prompt_fingerprints={"select": prompt_fingerprint(t1)},
            models={"rater_1": "deepseek-reasoner", "rater_2": "qwen-plus"},
        )
        != base
    )
    assert engine_version() != ""
