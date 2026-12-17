"""基准脚本的冒烟测试：保证它一直能跑，且调用计数和并发上限符合预期。"""

from __future__ import annotations

from tests.bench.bench_engine import Scenario, render_table, run_scenario


def test_benchmark_counts_calls_and_respects_concurrency_cap() -> None:
    result = run_scenario(Scenario(points=2, adjudications=1, max_workers=2), delay=0.0)

    # 每个观测点两位评委各 3 次调用，1 次仲裁，每个观测点 1 次反馈。
    assert result.calls_by_stage == {
        "extract": 4,
        "score": 4,
        "adjudicate": 1,
        "feedback": 2,
        "overall_feedback": 1,
    }
    assert 1 <= result.max_in_flight <= 2
    assert "| 2 | 1 | 2 | 12 |" in render_table([result])
