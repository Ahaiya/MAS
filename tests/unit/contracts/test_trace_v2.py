import pytest
from pydantic import ValidationError

from src.contracts.trace import ARTIFACT_SCHEMA_VERSION, RunTrace, StageTrace


def _stage_trace(stage: str = "select", ms: float = 120.5) -> StageTrace:
    return StageTrace(stage=stage, rater="rater_1", point_id="A4-1", llm_calls=1, tokens=500, ms=ms)


def test_stage_trace_constructs_with_valid_fields() -> None:
    st = _stage_trace()
    assert st.stage == "select"
    assert st.rater == "rater_1"
    assert st.point_id == "A4-1"
    assert st.llm_calls == 1
    assert st.tokens == 500


def test_stage_trace_is_immutable() -> None:
    st = _stage_trace()
    with pytest.raises(ValidationError):
        st.tokens = 999  # type: ignore[misc]


def test_stage_trace_rejects_negative_values() -> None:
    with pytest.raises(ValidationError, match="llm_calls"):
        StageTrace(stage="select", rater=None, point_id=None, llm_calls=-1, tokens=0, ms=0.0)


def test_stage_trace_allows_none_rater_and_point_id_for_cross_point_stages() -> None:
    st = StageTrace(stage="feedback", rater=None, point_id=None, llm_calls=0, tokens=0, ms=5.0)
    assert st.rater is None
    assert st.point_id is None


def test_run_trace_constructs_with_valid_fields() -> None:
    trace = RunTrace(
        run_id="run-1",
        configs_ref="configs",
        dim_id="A4",
        total_tokens=4000,
        total_ms=8000.0,
        adjudicated_points=["A4-2"],
        stage_traces=[_stage_trace()],
    )
    assert trace.schema_version == ARTIFACT_SCHEMA_VERSION
    assert trace.run_id == "run-1"
    assert trace.adjudicated_points == ["A4-2"]
    assert trace.model_dump(mode="json")["dim_id"] == "A4"
    assert trace.model_dump(mode="json")["stage_traces"] == [_stage_trace().model_dump(mode="json")]


def test_run_trace_is_immutable() -> None:
    trace = RunTrace(
        run_id="run-1",
        configs_ref="configs",
        dim_id="A4",
        total_tokens=0,
        total_ms=0.0,
        adjudicated_points=[],
        stage_traces=[],
    )
    with pytest.raises(ValidationError):
        trace.total_tokens = 1  # type: ignore[misc]
