"""批次记录：`batches/<batch_id>.json`。

**批次（batch）与引擎的 `run_id` 是两回事**：`run_id` 是引擎给「一个二级指标的一次
评价」发的，一个批次会产出几百个。批次是执行记录层面的概念，不参与评分。

**进度按条目现算，不另存汇总计数**——两处计数迟早对不上。

记录既不是解析产物也不是评价产物，所以不混进 `packages/` 或 `artifacts/`。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# 条目状态。取消掉的排队条目记 skipped + 原因，不另造一个状态。
ITEM_STATES = ("queued", "running", "done", "failed", "skipped")
# 批次状态。interrupted = 进程重启时发现的半截批次（不自动续跑）；
# canceled = 教师主动中止。两者对教师是不同的事，不能合并。
BATCH_STATUSES = ("running", "done", "interrupted", "canceled")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class BatchItem:
    """一条任务：eval 是（提交, 二级指标），parse 是一份提交（`dim` 为 None）。"""

    submission: str
    dim: Optional[str] = None
    state: str = "queued"
    error: Optional[str] = None

    @property
    def key(self) -> Tuple[str, Optional[str]]:
        return (self.submission, self.dim)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "submission": self.submission,
            "dim": self.dim,
            "state": self.state,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BatchItem":
        return cls(
            submission=str(data["submission"]),
            dim=data.get("dim"),
            state=str(data.get("state", "queued")),
            error=data.get("error"),
        )


@dataclass(frozen=True)
class Batch:
    """一次批量操作的执行记录。冻结的：状态推进一律 `replace()` 出新的一份。"""

    batch_id: str
    kind: str  # parse | eval
    task: str
    status: str = "running"
    started_at: str = field(default_factory=now)
    finished_at: Optional[str] = None
    options: Dict[str, Any] = field(default_factory=dict)
    items: Tuple[BatchItem, ...] = ()

    def with_item(self, key: Tuple[str, Optional[str]], **changes: Any) -> "Batch":
        """换掉一条任务，返回新的批次记录（不改原来那份）。"""
        return replace(
            self,
            items=tuple(
                replace(item, **changes) if item.key == key else item for item in self.items
            ),
        )

    def progress(self) -> Dict[str, int]:
        """现算的进度。不落盘——它完全由 items 决定，存一份就是第二个真相。"""
        counts = {state: 0 for state in ITEM_STATES}
        for item in self.items:
            counts[item.state] = counts.get(item.state, 0) + 1
        return {**counts, "total": len(self.items)}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "kind": self.kind,
            "task": self.task,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "options": dict(self.options),
            "items": [item.to_dict() for item in self.items],
            "progress": self.progress(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Batch":
        return cls(
            batch_id=str(data["batch_id"]),
            kind=str(data["kind"]),
            task=str(data["task"]),
            status=str(data.get("status", "running")),
            started_at=str(data.get("started_at", "")),
            finished_at=data.get("finished_at"),
            options=dict(data.get("options") or {}),
            items=tuple(BatchItem.from_dict(item) for item in data.get("items") or []),
        )


def write_batch(path: Path, batch: Batch) -> None:
    """整份重写。同一进程内只有批次自己的线程写它，配一把锁就够，不上文件锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(batch.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def read_batch(path: Path) -> Batch:
    return Batch.from_dict(json.loads(path.read_text(encoding="utf-8")))


def mark_stale_batches_interrupted(batches_root: Path) -> List[str]:
    """服务启动时调一次：盘上还写着 running 的批次，其实是上次进程被杀留下的。

    **标为中断，不自动续跑**：解析是花钱的，不该在教师不在场时自己接着付费；
    自动接管一个未知状态的队列，出问题时也没人知道是谁发起的。
    教师一键重新发起即可，已完成的部分靠幂等跳过。"""
    if not batches_root.exists():
        return []

    interrupted: List[str] = []
    for path in sorted(batches_root.glob("*.json")):
        batch = read_batch(path)
        if batch.status != "running":
            continue
        # 跑到一半的那条也要标出来，否则界面会显示它还在跑。
        stalled = replace(
            batch,
            status="interrupted",
            finished_at=now(),
            items=tuple(
                replace(item, state="failed", error="进程重启，这条没跑完")
                if item.state == "running"
                else item
                for item in batch.items
            ),
        )
        write_batch(path, stalled)
        interrupted.append(batch.batch_id)
    return interrupted
