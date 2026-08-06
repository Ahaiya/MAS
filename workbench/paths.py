"""路径构造：教师工作台的**信任边界**。

`task` / `submission` / `dim` 来自 HTTP 路径参数，会被直接拼进 `configs/`、
`packages/`、`artifacts/` 三处的目录名。两道防线，缺一不可：

1. **格式正则**（`SAFE_ID`）在入口拒绝，不靠下游函数碰巧报错。
2. **归属断言**：所有落盘路径只经这里的构造函数，它 `resolve()` 之后断言结果仍在
   预期根目录之下。穿越攻击不能只靠正则——正则会漏，符号链接更不在正则的射程里。

`submission` 不校验成「纯数字学号」：换所学校就用不了。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# 允许字母数字、下划线、连字符。不允许空、`.`、`/`、`..`——它们要么是路径穿越的
# 材料，要么会造出隐藏目录。
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class UnsafePathError(ValueError):
    """标识符非法，或构造出的路径逃出了它该在的根目录。"""


def validate_id(value: str, *, field: str) -> str:
    """校验一个会进路径的标识符。入口就该调它，别等到拼完路径再说。"""
    if not value or not SAFE_ID.match(value):
        raise UnsafePathError(
            f"{field} '{value}' 不合法：只允许字母、数字、下划线与连字符，且不能为空。"
        )
    return value


def safe_join(root: Path, *parts: str) -> Path:
    """在 root 下拼路径，并断言结果确实还在 root 之下。

    `resolve()` 会把 `..` 与符号链接都摊平，摊平之后再比——这是正则挡不住的那一层。"""
    root = root.resolve()
    candidate = root.joinpath(*parts).resolve()
    if candidate != root and root not in candidate.parents:
        raise UnsafePathError(f"路径 {candidate} 逃出了根目录 {root}。")
    return candidate


@dataclass(frozen=True)
class Workspace:
    """一次服务运行认的四个根目录。构造路径一律走它，不在别处手工拼字符串。

    四个根目录都可注入：测试用 tmp_path，教师用仓库里的默认值。"""

    configs_root: Path = Path("configs")
    packages_root: Path = Path("packages")
    artifacts_root: Path = Path("artifacts")
    batches_root: Path = Path("batches")

    # ── configs/ ────────────────────────────────────────────────────────────

    def task_dir(self, task: str) -> Path:
        return safe_join(self.configs_root, "tasks", validate_id(task, field="task"))

    def dimension_dir(self, task: str) -> Path:
        return safe_join(self.configs_root, "tasks", validate_id(task, field="task"), "dimension")

    def rubric_file(self, task: str, dim: str) -> Path:
        return safe_join(
            self.configs_root,
            "tasks",
            validate_id(task, field="task"),
            "dimension",
            f"{validate_id(dim, field='dim')}_rubric.yaml",
        )

    def guidance_file(self, task: str) -> Path:
        return safe_join(self.configs_root, "tasks", validate_id(task, field="task"), "guidance.yaml")

    def parse_config_file(self) -> Path:
        return safe_join(self.configs_root, "parse.yaml")

    # ── packages/ ───────────────────────────────────────────────────────────

    def package_dir(self, task: str, submission: str) -> Path:
        return safe_join(
            self.packages_root,
            validate_id(task, field="task"),
            validate_id(submission, field="submission"),
        )

    def source_dir(self, task: str, submission: str) -> Path:
        """上传的源文件留存处（`packages/{task}/{sub}/source/`）。"""
        return self.package_dir(task, submission) / "source"

    # ── artifacts/ ──────────────────────────────────────────────────────────

    def artifact_dir(self, task: str, submission: str) -> Path:
        return safe_join(
            self.artifacts_root,
            validate_id(task, field="task"),
            validate_id(submission, field="submission"),
        )

    def dim_artifact_dir(self, task: str, submission: str, dim: str) -> Path:
        return self.artifact_dir(task, submission) / validate_id(dim, field="dim")

    def review_file(self, task: str, submission: str) -> Path:
        return self.artifact_dir(task, submission) / "review.json"

    # ── batches/ ────────────────────────────────────────────────────────────

    def batch_file(self, batch_id: str) -> Path:
        return safe_join(self.batches_root, f"{validate_id(batch_id, field='batch_id')}.json")
