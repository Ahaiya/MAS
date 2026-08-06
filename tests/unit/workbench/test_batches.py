"""批次：并发上限、幂等跳过、失败隔离、中断与中止。"""

import json
import threading
import time
from pathlib import Path
from typing import Optional

from workbench.batch_record import (
    Batch,
    BatchItem,
    mark_stale_batches_interrupted,
    read_batch,
    write_batch,
)
from workbench.batch_runner import BatchRunner
from workbench.paths import Workspace


def _workspace(tmp_path: Path) -> Workspace:
    return Workspace(
        configs_root=tmp_path / "configs",
        packages_root=tmp_path / "packages",
        artifacts_root=tmp_path / "artifacts",
        batches_root=tmp_path / "batches",
    )


def _wait_until_done(runner: BatchRunner, batch_id: str, timeout: float = 5.0) -> Batch:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        batch = runner.get(batch_id)
        assert batch is not None
        if batch.status != "running":
            return batch
        time.sleep(0.01)
    raise AssertionError("批次没有在超时内结束")


def _items(*keys: tuple[str, Optional[str]]) -> list[BatchItem]:
    return [BatchItem(submission=s, dim=d) for s, d in keys]


# ── 并发：一个全局池，上限就是真实的同时调用数 ────────────────────────────────


def test_concurrency_never_exceeds_max_workers(tmp_path: Path) -> None:
    """30 份 × 7 个二级指标发起后，同时在飞的任务数 ≤ max_workers，
    **不是它的倍数**——乘积式并发是教师看不见的那种打爆限流的方式。"""
    runner = BatchRunner(_workspace(tmp_path))
    lock = threading.Lock()
    in_flight = 0
    peak = 0

    def run_item(submission: str, dim: Optional[str]) -> bool:
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        time.sleep(0.01)
        with lock:
            in_flight -= 1
        return True

    batch = runner.start(
        kind="eval",
        task="t1",
        items=_items(*[(f"s{i}", f"a{j}") for i in range(10) for j in range(7)]),
        max_workers=3,
        run_item=run_item,
    )
    _wait_until_done(runner, batch.batch_id)

    assert peak <= 3


# ── 失败隔离 ─────────────────────────────────────────────────────────────────


def test_one_failing_item_does_not_stop_the_rest(tmp_path: Path) -> None:
    runner = BatchRunner(_workspace(tmp_path))

    def run_item(submission: str, dim: Optional[str]) -> bool:
        if dim == "a3":
            raise RuntimeError("模型超时了")
        return True

    batch = runner.start(
        kind="eval",
        task="t1",
        items=_items(("s1", "a1"), ("s1", "a3"), ("s2", "a1")),
        max_workers=2,
        run_item=run_item,
    )
    done = _wait_until_done(runner, batch.batch_id)

    states = {item.key: item.state for item in done.items}
    assert states == {("s1", "a1"): "done", ("s1", "a3"): "failed", ("s2", "a1"): "done"}
    failed = next(i for i in done.items if i.state == "failed")
    assert "模型超时了" in (failed.error or "")
    assert done.status == "done"


def test_skipped_items_are_recorded_as_such(tmp_path: Path) -> None:
    """幂等：已有产物就跳过。「只重跑失败的」不需要特殊机制，这就是默认行为。"""
    runner = BatchRunner(_workspace(tmp_path))

    batch = runner.start(
        kind="eval",
        task="t1",
        items=_items(("s1", "a1"), ("s2", "a1")),
        max_workers=2,
        run_item=lambda submission, dim: submission != "s1",
    )
    done = _wait_until_done(runner, batch.batch_id)

    states = {item.key: item.state for item in done.items}
    assert states == {("s1", "a1"): "skipped", ("s2", "a1"): "done"}


# ── 进度与落盘 ───────────────────────────────────────────────────────────────


def test_progress_is_derived_not_stored_twice(tmp_path: Path) -> None:
    """进度按条目现算——另存一份汇总计数，两处迟早对不上。"""
    workspace = _workspace(tmp_path)
    runner = BatchRunner(workspace)

    batch = runner.start(
        kind="eval",
        task="t1",
        items=_items(("s1", "a1"), ("s2", "a1")),
        max_workers=2,
        run_item=lambda submission, dim: True,
    )
    _wait_until_done(runner, batch.batch_id)

    on_disk = json.loads(workspace.batch_file(batch.batch_id).read_text(encoding="utf-8"))
    assert on_disk["progress"]["done"] == 2
    assert on_disk["progress"]["total"] == 2
    # 记录里存的是条目，汇总是从条目现算出来的
    assert [i["state"] for i in on_disk["items"]] == ["done", "done"]


# ── 中止 ─────────────────────────────────────────────────────────────────────


def test_cancel_skips_the_queued_items(tmp_path: Path) -> None:
    """已经在飞的跑完（钱已经花了），排队的标为跳过。"""
    runner = BatchRunner(_workspace(tmp_path))
    started = threading.Event()

    def run_item(submission: str, dim: Optional[str]) -> bool:
        started.set()
        time.sleep(0.05)
        return True

    batch = runner.start(
        kind="eval",
        task="t1",
        items=_items(*[(f"s{i}", "a1") for i in range(20)]),
        max_workers=1,
        run_item=run_item,
    )
    started.wait(timeout=2)
    assert runner.cancel(batch.batch_id) is True
    done = _wait_until_done(runner, batch.batch_id)

    assert done.status == "canceled"
    assert any(item.state == "skipped" and item.error == "批次已中止" for item in done.items)


def test_cancel_of_an_unknown_batch_returns_false(tmp_path: Path) -> None:
    assert BatchRunner(_workspace(tmp_path)).cancel("batch-nope") is False


# ── 进程重启 ─────────────────────────────────────────────────────────────────


def test_stale_running_batches_are_marked_interrupted(tmp_path: Path) -> None:
    """杀掉进程再起来：批次显示为中断，且能看到跑到哪儿了。**不自动续跑**——
    解析花的是真钱，不该在教师不在场时自己接着付费。"""
    workspace = _workspace(tmp_path)
    path = workspace.batch_file("batch-abc")
    write_batch(
        path,
        Batch(
            batch_id="batch-abc",
            kind="eval",
            task="t1",
            status="running",
            items=(
                BatchItem("s1", "a1", state="done"),
                BatchItem("s2", "a1", state="running"),
                BatchItem("s3", "a1", state="queued"),
            ),
        ),
    )

    assert mark_stale_batches_interrupted(workspace.batches_root) == ["batch-abc"]

    batch = read_batch(path)
    assert batch.status == "interrupted"
    states = {item.key: item.state for item in batch.items}
    assert states == {("s1", "a1"): "done", ("s2", "a1"): "failed", ("s3", "a1"): "queued"}
    assert batch.progress()["done"] == 1


def test_finished_batches_are_left_alone_on_restart(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = workspace.batch_file("batch-old")
    write_batch(path, Batch(batch_id="batch-old", kind="eval", task="t1", status="done"))

    assert mark_stale_batches_interrupted(workspace.batches_root) == []
    assert read_batch(path).status == "done"
