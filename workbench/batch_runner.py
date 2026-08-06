"""批次执行：一个全局池，任务粒度（提交, 二级指标）。

**并发打平在批次层**：构造 Engine 时传 `max_workers=1`，让唯一的并发点在这里。
外层 M 份提交 × 内层 8 个观测点的乘积式并发被否决过——教师把 M 调到 4，实际是
32 路，而他看不出来。这个池的上限就是真实的同时 LLM 调用数，直接对应厂商限流档位。

**解析走另一个池、另一个上限**（`parse.yaml` 的 `max_workers`）：文档解析吃阿里云
配额，LLM 吃各模型厂商配额，两者毫不相干。

失败隔离两层：引擎内部一个观测点失败只标记该观测点；这里再包一层，一个
（提交, 二级指标）整体抛异常时只标记该条，不影响同批其它任务。"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol

from workbench.batch_record import Batch, BatchItem, now, read_batch, write_batch
from workbench.paths import Workspace


class ItemRunner(Protocol):
    """跑一条任务。抛异常 = 这条失败；返回 False = 这条被跳过（产物已存在）。"""

    def __call__(self, submission: str, dim: Optional[str]) -> bool: ...


def new_batch_id() -> str:
    return f"batch-{uuid.uuid4().hex[:12]}"


class BatchRunner:
    """进程内的批次登记处。**uvicorn 必须单 worker**，否则每个进程各有一份。"""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._lock = threading.Lock()
        self._batches: Dict[str, Batch] = {}
        self._cancels: Dict[str, threading.Event] = {}

    # ── 查询 ────────────────────────────────────────────────────────────────

    def get(self, batch_id: str) -> Optional[Batch]:
        """内存里没有就读盘——重启前的批次也要查得到（它们已被标为中断）。"""
        with self._lock:
            batch = self._batches.get(batch_id)
        if batch is not None:
            return batch
        path = self._workspace.batch_file(batch_id)
        if not path.exists():
            return None
        return read_batch(path)

    def cancel(self, batch_id: str) -> bool:
        """中止：正在跑的那几条跑完（LLM 调用中途掐断没有意义，钱已经花了），
        排队的直接标 skipped。"""
        with self._lock:
            event = self._cancels.get(batch_id)
        if event is None:
            return False
        event.set()
        return True

    # ── 执行 ────────────────────────────────────────────────────────────────

    def start(
        self,
        *,
        kind: str,
        task: str,
        items: List[BatchItem],
        max_workers: int,
        run_item: ItemRunner,
        options: Optional[Dict[str, object]] = None,
    ) -> Batch:
        """登记一个批次并在后台线程里跑它，立刻返回初始记录（前端轮询它）。"""
        batch = Batch(
            batch_id=new_batch_id(),
            kind=kind,
            task=task,
            options={"max_workers": max_workers, **(options or {})},
            items=tuple(items),
        )
        cancel = threading.Event()
        with self._lock:
            self._batches[batch.batch_id] = batch
            self._cancels[batch.batch_id] = cancel
        self._persist(batch)

        threading.Thread(
            target=self._run,
            args=(batch.batch_id, max_workers, run_item, cancel),
            name=f"batch-{batch.batch_id}",
            daemon=True,
        ).start()
        return batch

    def _run(
        self,
        batch_id: str,
        max_workers: int,
        run_item: ItemRunner,
        cancel: threading.Event,
    ) -> None:
        batch = self.get(batch_id)
        assert batch is not None
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(
                pool.map(
                    lambda item: self._run_one(batch_id, item, run_item, cancel), batch.items
                )
            )

        self._update(
            batch_id,
            lambda b: replace(
                b,
                status="canceled" if cancel.is_set() else "done",
                finished_at=now(),
            ),
        )

    def _run_one(
        self,
        batch_id: str,
        item: BatchItem,
        run_item: ItemRunner,
        cancel: threading.Event,
    ) -> None:
        if cancel.is_set():
            self._set_item(batch_id, item, state="skipped", error="批次已中止")
            return

        self._set_item(batch_id, item, state="running")
        try:
            did_work = run_item(item.submission, item.dim)
        except Exception as exc:  # noqa: BLE001 —— 失败隔离就在这一层：一条失败不拖垮同批其它条
            self._set_item(batch_id, item, state="failed", error=str(exc))
            return
        if did_work:
            self._set_item(batch_id, item, state="done")
        else:
            # 幂等：已有产物就跳过。「只重跑失败的」不需要特殊机制，它就是默认行为。
            self._set_item(batch_id, item, state="skipped", error="已有产物，跳过")

    # ── 状态推进 ────────────────────────────────────────────────────────────

    def _set_item(self, batch_id: str, item: BatchItem, **changes: object) -> None:
        self._update(batch_id, lambda b: b.with_item(item.key, **changes))

    def _update(self, batch_id: str, change: Callable[[Batch], Batch]) -> None:
        """锁内换出新记录再落盘。记录是冻结的，改状态一律产出新的一份。"""
        with self._lock:
            current = self._batches[batch_id]
            updated = change(current)
            self._batches[batch_id] = updated
        self._persist(updated)

    def _persist(self, batch: Batch) -> None:
        write_batch(self._batch_path(batch.batch_id), batch)

    def _batch_path(self, batch_id: str) -> Path:
        return self._workspace.batch_file(batch_id)
