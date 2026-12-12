"""量规指纹与分数层指纹。

两者答的是不同的问题，界面上要分开说：
- 量规指纹：**评分标准**变没变（变了 → 需要重跑）
- 分数层指纹：**结果**变没变（变了 → 教师的改判要重新确认）"""

from pathlib import Path

import pytest

from src.config.compiler import load_dimension_rubric
from src.contracts.scoring import ScoreSource
from src.fingerprints import rubric_fingerprint, score_fingerprint

_RUBRIC_YAML = """
# 一行注释，改它不该让全班结果标过期
dim_id: "a1"
dim_name: "A1 复杂问题的识别和界定"
indicator_description: "考察学生识别关键变量的能力。"
scale:
  min: 1
  max: 4
  levels:
    4: "优秀"
    3: "良好"
    2: "合格"
    1: "待改进"
dimensions:
  - code: "A1-1"
    name: "关键变量识别的全面性"
    weight: 0.6
    anchors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
  - code: "A1-2"
    name: "边界条件的界定"
    weight: 0.4
    anchors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}
"""


def _fingerprint_of(tmp_path: Path, yaml_text: str) -> str:
    dimension_dir = tmp_path / "tasks" / "t1" / "dimension"
    dimension_dir.mkdir(parents=True, exist_ok=True)
    (dimension_dir / "a1_rubric.yaml").write_text(yaml_text, encoding="utf-8")
    return rubric_fingerprint(load_dimension_rubric(tmp_path, "t1", "a1"))


# ── 钉死的指纹值 ─────────────────────────────────────────────────────────────
# 重构阶段 1、2 不得改变这些值，否则所有历史结果都会被判为过期（ADR-0005）。
# 只有量规内容本身被有意修改，或指纹版本升级时，才允许更新这里。


def test_fingerprint_value_is_pinned(tmp_path: Path) -> None:
    assert _fingerprint_of(tmp_path, _RUBRIC_YAML) == "a85a07d86f135627"


@pytest.mark.parametrize(
    ("dim_id", "expected"),
    [
        ("a1", "6888c4417db52577"),
        ("a3", "e07e70085f38666d"),
        ("b1", "449d603753188248"),
        ("c3", "1d873581048ddaea"),
        ("d1", "dbeb01f23964bbe0"),
        ("d3", "827f2e987f06d32c"),
        ("f2", "ad1811b88b5bb5e2"),
    ],
)
def test_experiment_rubric_fingerprints_are_pinned(dim_id: str, expected: str) -> None:
    """真实量规用了折叠块标量等写法，能覆盖到小样例覆盖不到的规范化细节。"""
    configs_root = Path(__file__).resolve().parents[2] / "configs"

    assert rubric_fingerprint(load_dimension_rubric(configs_root, "experiment", dim_id)) == expected


def test_indentation_and_comments_do_not_change_the_fingerprint(tmp_path: Path) -> None:
    """指纹算在规范化后的结构上，不算在文件字节上——改个缩进不该让全班结果标过期。"""
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    reformatted = _RUBRIC_YAML.replace("# 一行注释，改它不该让全班结果标过期\n", "\n\n").replace(
        'anchors: {4: "四档", 3: "三档", 2: "二档", 1: "一档"}',
        "anchors:\n      4: 四档\n      3: 三档\n      2: 二档\n      1: 一档",
    )

    assert _fingerprint_of(tmp_path, reformatted) == baseline


def test_dim_name_is_excluded(tmp_path: Path) -> None:
    """dim_name 从不进任何 prompt 或计算，改个显示名不该触发过期。"""
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    renamed = _RUBRIC_YAML.replace("A1 复杂问题的识别和界定", "A1 换个显示名")

    assert _fingerprint_of(tmp_path, renamed) == baseline


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("考察学生识别关键变量的能力。", "换一段指标解释。"),  # indicator_description
        ('"四档"', '"改过的四档"'),  # 锚点文字
        ('"关键变量识别的全面性"', '"换个观测点名"'),  # 观测点名进 prompt，算数
        ('4: "优秀"', '4: "卓越"'),  # 档位标签
    ],
)
def test_anything_that_reaches_the_model_changes_the_fingerprint(
    tmp_path: Path, old: str, new: str
) -> None:
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)

    assert _fingerprint_of(tmp_path, _RUBRIC_YAML.replace(old, new)) != baseline


def test_reweighting_changes_the_fingerprint(tmp_path: Path) -> None:
    """权重和必须为 1.0，所以配平是成对改的——两边一起动，指纹照样要变。"""
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    reweighted = _RUBRIC_YAML.replace("weight: 0.6", "weight: 0.7").replace(
        "weight: 0.4", "weight: 0.3"
    )

    assert _fingerprint_of(tmp_path, reweighted) != baseline


def test_changing_the_number_of_levels_changes_the_fingerprint(tmp_path: Path) -> None:
    """4 档改 5 档：档位标签与每个观测点的锚点都要多一档（量规校验强制），
    这是教师最该被提醒「结果已过期」的一种改动。"""
    baseline = _fingerprint_of(tmp_path, _RUBRIC_YAML)
    five_levels = (
        _RUBRIC_YAML.replace("max: 4", "max: 5")
        .replace('    4: "优秀"', '    5: "卓越"\n    4: "优秀"')
        .replace("anchors: {4:", 'anchors: {5: "五档", 4:')
    )

    assert _fingerprint_of(tmp_path, five_levels) != baseline


# ── 分数层指纹 ───────────────────────────────────────────────────────────────


def test_same_scores_and_sources_give_the_same_fingerprint() -> None:
    """重跑但分数与仲裁来源没变 → 教师的审核继续有效，哪怕 run_id 是新的。

    用 run_id 当判据等价于「重跑必失效」，会逼得教师不敢重跑。"""
    first = {"A1-1": (4, ScoreSource.CONSENSUS.value), "A1-2": (3, ScoreSource.ADJUDICATED.value)}
    # 顺序不同、来源相同的第二次运行
    second = {"A1-2": (3, ScoreSource.ADJUDICATED.value), "A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint(first) == score_fingerprint(second)


def test_changed_score_changes_the_fingerprint() -> None:
    base = {"A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint({"A1-1": (3, ScoreSource.CONSENSUS.value)}) != score_fingerprint(base)


def test_changed_source_changes_the_fingerprint() -> None:
    """分没变但这次是仲裁出来的——教师要知道，这条分的可信度不是一回事。"""
    base = {"A1-1": (4, ScoreSource.CONSENSUS.value)}

    assert score_fingerprint({"A1-1": (4, ScoreSource.ADJUDICATED.value)}) != score_fingerprint(
        base
    )


def test_missing_code_changes_the_fingerprint() -> None:
    base = {"A1-1": (4, "consensus"), "A1-2": (3, "consensus")}

    assert score_fingerprint({"A1-1": (4, "consensus")}) != score_fingerprint(base)


def test_empty_scores_fingerprint_is_empty() -> None:
    """一个观测点都没评出来时没有「结果」可言，别给出一个看着像结果的哈希。"""
    assert score_fingerprint({}) == ""
