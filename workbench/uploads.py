"""上传落盘：源文件留在 `packages/<task>/<submission>/source/`，与 `raw/` 并列。

前端的确认清单只是**引导**（浏览器拿得到目录名，所以清单在那边算，省掉服务端暂存区）；
真正的校验必须在这里再做一遍——边界校验的位置是入口，不是界面。

**同名文件的检查前移到这里**：`parse_submission` 会拒绝同一提交里的同名文件
（raw 按文件名落盘会互相覆盖，得到「同一个文件被读了两遍」的包而编号照样连续、
看不出问题）。等跑起来才炸，教师已经等了半天。"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from workbench.envelope import ConflictError
from workbench.jobs import IGNORED_DIRS, IGNORED_NAMES
from workbench.paths import Workspace, validate_id


def is_ignored(filename: str) -> bool:
    """`__MACOSX/`、`.DS_Store`、隐藏文件——忽略要可见（调用方负责报数），不静默。"""
    parts = Path(filename).parts
    name = Path(filename).name
    return (
        name in IGNORED_NAMES
        or name.startswith(".")
        or any(part in IGNORED_DIRS for part in parts)
        or any(part.startswith(".") for part in parts[:-1])
    )


def save_upload(
    workspace: Workspace,
    task: str,
    submission: str,
    files: Sequence[Tuple[str, bytes]],
) -> Dict[str, object]:
    """把一份提交的文件写进 source/。返回落盘清单与忽略计数。

    Raises:
        ConflictError: 同一份提交里有同名文件（改名再传）。"""
    validate_id(task, field="task")
    validate_id(submission, field="submission")

    accepted = [(Path(name).name, blob) for name, blob in files if not is_ignored(name)]
    ignored = len(files) - len(accepted)

    duplicates = sorted(
        {name for name, _ in accepted if [n for n, _ in accepted].count(name) > 1}
    )
    if duplicates:
        raise ConflictError(
            f"提交 {submission} 里有同名文件：{'、'.join(duplicates)}。"
            "解析原件按文件名落盘，同名会互相覆盖——请先改名再传。"
        )
    if not accepted:
        raise ConflictError(f"提交 {submission} 没有可用文件（忽略了 {ignored} 个）。")

    source = workspace.source_dir(task, submission)
    source.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    for name, blob in accepted:
        (source / name).write_bytes(blob)
        written.append(name)

    return {"submission": submission, "files": sorted(written), "ignored": ignored}
