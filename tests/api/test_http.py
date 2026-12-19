"""从业务平台可见的 HTTP 接口验收服务，模型调用全部留在本地。"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.api import ApiSettings, create_app
from src.config.compiler import load_rubric
from src.contracts.errors import EngineConfigError
from src.contracts.evaluation import EvaluationResult
from src.engine import Engine
from tests.support.fake_llm import CallLog, LLMCall, Responder, scripted_models
from tests.support.responses import overall_response

pytestmark = pytest.mark.anyio
AUTH = {"Authorization": "Bearer local-test"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@asynccontextmanager
async def client_for(engine: Engine, **options: object) -> AsyncIterator[httpx.AsyncClient]:
    settings = ApiSettings(**{"auth_token": "local-test", **options})
    app = create_app(engine=engine, settings=settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mas") as client,
    ):
        yield client


async def test_health_and_versioned_schemas() -> None:
    models = scripted_models(lambda _: "unused", CallLog())
    engine = Engine.from_configs("configs", "experiment", models=models)
    async with client_for(engine) as client:
        health = (await client.get("/healthz")).json()
        assert health["status"] == "ok"
        assert health["default_rubric_id"] == "experiment"
        assert health["models"]["feedback"] == "scripted"
        assert health["configs_fingerprint"]
        assert health["engine_version"]
        assert health["active_jobs"] == 0
        for name, schema in [("request", "request"), ("response", "result")]:
            response = await client.get(f"/api/v1/schemas/{name}", headers=AUTH)
            path = Path(f"docs/schemas/evaluation_{schema}.schema.json")
            assert response.json() == json.loads(path.read_text())


async def test_authentication_and_explicit_anonymous_mode() -> None:
    engine = Engine.from_configs("configs", models=scripted_models(lambda _: "unused", CallLog()))
    with pytest.raises(EngineConfigError, match="MAS_API_AUTH_TOKEN"):
        async with client_for(engine, auth_token="", allow_anonymous=False):
            pytest.fail("未配置令牌时不应启动")
    path = "/api/v1/schemas/request"
    async with client_for(engine, allow_anonymous=True) as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = await client.get(path, headers=headers)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.json()["error"]["code"] == "UNAUTHORIZED"
        assert (await client.get(path, headers=AUTH)).status_code == 200
    async with client_for(engine, auth_token=None, allow_anonymous=True) as client:
        assert (await client.get(path)).status_code == 200


BASE = "/api/v1/evaluations"
BODY = {
    "request_id": "req-001",
    "subject_id": "student",
    "dims": ["D1"],
    "package": {
        "package_id": "phylab/001",
        "units": [{"id": 0, "type": "text", "markdown": "测量"}],
    },
}


def respond(call: LLMCall) -> dict[str, object] | str:
    if call.stage == "overall_feedback":
        return overall_response(call)
    if call.stage == "select":
        return {"excluded_unit_ids": []}
    if call.stage == "extract":
        return {"evidence_unit_ids": [0]}
    if call.stage == "score":
        return {
            "assessment_status": "scored",
            "evidence_gap": None,
            "proposed_score": 3,
            "supporting_unit_ids": [0],
            "rationale": "ok",
        }
    return {"feedback": "反馈"}


def build_engine(
    log: CallLog,
    *,
    responder: Responder = respond,
    delay: float = 0,
    task: str | None = "experiment",
) -> Engine:
    models = scripted_models(responder, log, delay_seconds=delay)
    return Engine.from_configs("configs", task, models=models, max_workers=2)


async def poll(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    async with asyncio.timeout(5):
        while True:
            response = await client.get(url, headers=AUTH)
            assert response.status_code == 200, response.text
            state = response.json()
            if state["status"] not in {"queued", "running"}:
                return state
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("custom", [False, True])
async def test_submit_poll_and_validate_result(custom: bool) -> None:
    body = BODY.copy()
    if custom:
        body["rubric"] = {
            **load_rubric("configs", "experiment").model_dump(mode="json"),
            "id": "my-rubric",
        }
        body.pop("request_id")
    async with client_for(build_engine(CallLog())) as client:
        response = await client.post(BASE, json=body, headers=AUTH)
        assert response.status_code == 202, response.text
        handle = response.json()
        url = f"{BASE}/{handle['request_id']}"
        assert handle["status"] == "queued"
        assert handle["poll_url"] == response.headers["location"] == url
        assert handle["events_url"] == url + "/events"
        assert handle["cancel_url"] == url + "/cancel"
        state = await poll(client, url)
        assert state["status"] == "completed"
        assert state["error"] is None
        _check_audit_score(state["result"])
        result = EvaluationResult.model_validate(state["result"])
        assert result.request_id == handle["request_id"]
        assert result.subject_id == "student"
        assert result.package_id == "phylab/001"
        assert result.rubric_id == ("my-rubric" if custom else "experiment")
        assert state["created_at"] <= state["started_at"] <= state["finished_at"]
        assert (await client.get("/healthz")).json()["active_jobs"] == 0


async def test_rejected_requests_never_start_jobs_or_call_models() -> None:
    log = CallLog()
    engine = build_engine(log)
    async with client_for(engine, max_request_bytes=300000) as client:
        for units in (
            [],
            [{"id": i, "type": "text", "markdown": "a"} for i in range(2001)],
            [{"id": 0, "type": "text", "markdown": "中" * 48001}],
        ):
            data = {**BODY, "package": {"package_id": "p", "units": units}}
            response = await client.post(BASE, json=data, headers=AUTH)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "INPUT_REJECTED"
            assert response.json()["error"]["request_id"] == "req-001"
        for path, body, status, code in [
            (BASE, {**BODY, "dims": ["unknown"]}, 400, "CONFIG_INVALID"),
            (BASE, {**BODY, "unknown": True}, 422, "VALIDATION_ERROR"),
            (BASE + "?timeout_seconds=601", BODY, 422, "VALIDATION_ERROR"),
            (BASE + "?timeout_seconds=0", BODY, 422, "VALIDATION_ERROR"),
        ]:
            response = await client.post(path, json=body, headers=AUTH)
            assert response.status_code == status
            assert response.json()["error"]["code"] == code
        for length, content in [("300001", b"{}"), ("1", b" " * 300001)]:
            response = await client.post(
                BASE,
                content=content,
                headers={**AUTH, "Content-Length": length, "Content-Type": "application/json"},
            )
            assert response.status_code == 413
            assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
        for method, suffix in [("GET", ""), ("GET", "/events"), ("POST", "/cancel")]:
            response = await client.request(method, BASE + "/req-001" + suffix, headers=AUTH)
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "JOB_NOT_FOUND"
        assert (await client.get("/healthz")).json()["active_jobs"] == 0
    assert not log.records


async def test_cancel_deadline_and_sync_debug() -> None:
    async with client_for(build_engine(CallLog(), delay=0.03)) as client:
        job = (await client.post(BASE, json=BODY, headers=AUTH)).json()
        await asyncio.sleep(0.015)
        assert (await client.get("/healthz")).json()["active_jobs"] == 1
        cancel = await client.post(job["cancel_url"], json={"reason": "停止"}, headers=AUTH)
        assert cancel.status_code == 202
        state = await poll(client, job["poll_url"])
        assert state["status"] == "cancelled"
        assert state["error"]["code"] == "CANCELLED"
        assert "停止" in state["error"]["message"]
        assert state["result"] is None
        assert (await client.post(job["cancel_url"], headers=AUTH)).status_code == 200
        params = {"timeout_seconds": "0.01"}
        response = await client.post(
            BASE, json={**BODY, "request_id": "deadline"}, headers=AUTH, params=params
        )
        state = await poll(client, response.headers["location"])
        assert state["status"] == "timeout"
        assert state["error"]["code"] == "DEADLINE_EXCEEDED"
        response = await client.post(BASE + ":sync", json=BODY, headers=AUTH, params=params)
        assert response.status_code == 504
        assert response.json()["error"]["code"] == "DEADLINE_EXCEEDED"
    async with client_for(build_engine(CallLog())) as client:
        result = await client.post(BASE + ":sync", json=BODY, headers=AUTH)
        _check_audit_score(result.json())
        assert EvaluationResult.model_validate(result.json()).status == "completed"


async def test_retries_capacity_and_retention() -> None:
    log = CallLog()
    async with client_for(
        build_engine(log, delay=0.005), max_active_jobs=1, max_retained_jobs=1, job_ttl_seconds=0.25
    ) as client:
        first = await client.post(BASE, json=BODY, headers=AUTH)
        url = first.headers["location"]
        repeat = await client.post(BASE, json={"schema_version": 4, **BODY}, headers=AUTH)
        assert repeat.status_code == 202
        assert repeat.json()["created_at"] == first.json()["created_at"]
        conflict = await client.post(BASE, json={**BODY, "subject_id": "other"}, headers=AUTH)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "REQUEST_ID_CONFLICT"
        another = {**BODY, "request_id": "second"}
        for path in (BASE, BASE + ":sync"):
            busy = await client.post(path, json=another, headers=AUTH)
            assert busy.status_code == 429
            assert busy.headers["retry-after"]
            assert busy.json()["error"]["code"] == "TOO_MANY_REQUESTS"
        await poll(client, url)
        again = await client.post(BASE, json=BODY, headers=AUTH)
        assert again.json()["status"] == "completed"
        assert len(log.records) == 16
        second = await client.post(BASE, json=another, headers=AUTH)
        assert (await client.get(url, headers=AUTH)).status_code == 200
        await poll(client, second.headers["location"])
        assert (await client.get(url, headers=AUTH)).status_code == 404
        await asyncio.sleep(0.27)
        assert (await client.get(second.headers["location"], headers=AUTH)).status_code == 404
        assert (await client.post(BASE, json=another, headers=AUTH)).json()["status"] == "queued"


@pytest.mark.parametrize(
    ("failed", "expected"), [({"D1-1"}, "partial"), ({"D1-1", "D1-2", "D1-3"}, "failed")]
)
async def test_live_events_progress_and_isolated_failures(failed: set[str], expected: str) -> None:
    def fail_select(call: LLMCall) -> dict[str, object] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "extract" and call.point_id in failed and call.rater == "rater_1":
            return RuntimeError("private-provider-detail")
        return respond(call)

    async with client_for(build_engine(CallLog(), responder=fail_select, delay=0.01)) as client:
        handle = (await client.post(BASE, json=BODY, headers=AUTH)).json()
        await asyncio.sleep(0.005)
        running = (await client.get(handle["poll_url"], headers=AUTH)).json()
        assert running["progress"]["current_dim"] == "D1"
        events = await client.get(handle["events_url"], headers=AUTH)
        assert events.headers["content-type"].startswith("text/event-stream")
        assert "private-provider-detail" not in events.text
        names = [line[7:] for line in events.text.splitlines() if line.startswith("event: ")]
        assert names[0] == "dim_start"
        assert names[-1] == "done"
        assert "dim_end" in names
        assert {"stage_start", "stage_error"} <= set(names)
        if expected == "partial":
            assert "stage_end" in names
        state = await poll(client, handle["poll_url"])
        assert state["status"] == expected
        assert state["error"] is None
        assert "private-provider-detail" not in json.dumps(state)
        progress = state["progress"]
        assert progress["completed_dims"] == progress["total_dims"] == 1
        assert progress["current_dim"] is None
        assert progress["completed_stages"] == names.count("stage_end") + names.count("stage_error")
        dim = state["result"]["dims"]["D1"]
        assert {p["point_id"] for p in dim["failed_points"]} == failed
        assert (dim["score"] is None) == (expected == "failed")
        late = await client.get(handle["events_url"], headers=AUTH)
        assert late.text.count("event:") == 1
        assert late.text.startswith("event: done\n")
        assert json.loads(late.text.split("data: ")[1])["summary"] == state["result"]["summary"]


async def test_concurrent_submissions_share_the_engine_gate() -> None:
    log = CallLog()
    async with client_for(build_engine(log, delay=0.005)) as client:
        responses = await asyncio.gather(
            *(
                client.post(BASE, json={**BODY, "request_id": f"job-{i}"}, headers=AUTH)
                for i in range(3)
            )
        )
        assert (await client.get("/healthz")).json()["active_jobs"] == 3
        states = await asyncio.gather(*(poll(client, r.headers["location"]) for r in responses))
        assert [s["status"] for s in states] == ["completed"] * 3
        assert log.max_in_flight == 2


async def test_config_failure_and_documented_http_responses() -> None:
    async with client_for(
        build_engine(CallLog(), task=None), cors_origins=["https://phylab.test"]
    ) as client:
        response = await client.post(
            BASE, json=BODY, headers={**AUTH, "Origin": "https://phylab.test"}
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "ENGINE_CONFIG_INVALID"
        assert response.headers["access-control-allow-origin"] == "https://phylab.test"
        schema = (await client.get("/openapi.json")).json()
        chain = schema["components"]["schemas"]["RaterChainResult"]
        assert chain["properties"]["decision"]["$ref"].endswith("/PointScore")
        post = schema["paths"][BASE]["post"]
        assert post["security"] == [{"HTTPBearer": []}]
        for code in ["400", "401", "409", "413", "422", "429", "500"]:
            assert post["responses"][code]["content"]["application/json"]["schema"][
                "$ref"
            ].endswith("/ErrorResponse")
        assert (
            "text/event-stream"
            in schema["paths"][BASE + "/{request_id}/events"]["get"]["responses"]["200"]["content"]
        )


async def test_unexpected_failures_are_logged_without_inputs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from src.api.store import InMemoryJobStore, Job

    class OfflineStore(InMemoryJobStore):
        def get(self, request_id: str) -> Job | None:
            raise RuntimeError("private-details /private/configs")

    settings = ApiSettings(auth_token="local-test")
    app = create_app(
        engine=build_engine(CallLog()), settings=settings, store=OfflineStore(settings)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mas") as client,
    ):
        response = await client.post(BASE, json=BODY, headers=AUTH)
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"
        assert "private-details" not in response.text + caplog.text
        assert "local-test" not in caplog.text
        assert "测量" not in caplog.text
        assert any(
            getattr(record, "request_id", "") == "req-001" and record.code == "INTERNAL_ERROR"
            for record in caplog.records
        )


async def test_links_survive_reserved_characters() -> None:
    async with client_for(build_engine(CallLog())) as client:
        key = "课堂/1?#"
        response = await client.post(BASE, json={**BODY, "request_id": key}, headers=AUTH)
        state = await poll(client, response.headers["location"])
        assert state["request_id"] == key


def _check_audit_score(result: dict[str, Any]) -> None:
    score = result["dims"]["D1"]["audit"]["rater_chains"][0]["decision"]
    assert score["proposed_score"] == 3
    assert score["supporting_unit_ids"] == [0]
    assert score["rationale"] == "ok"


async def test_partial_failures_log_validation_reason_without_provider_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def mixed_fail(call: LLMCall) -> dict[str, object] | str | Exception:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "score" and call.point_id == "D1-1" and call.rater == "rater_1":
            return {
                "assessment_status": "scored",
                "proposed_score": 2,
                "supporting_unit_ids": [0],
                "rationale": "有理有据。",
                "evidence_gap": "误填缺口",
            }
        if call.stage == "extract" and call.point_id == "D1-2" and call.rater == "rater_1":
            return RuntimeError("secret-provider-leak")
        return respond(call)

    caplog.set_level("WARNING", logger="src.api")
    async with client_for(build_engine(CallLog(), responder=mixed_fail)) as client:
        handle = (await client.post(BASE, json=BODY, headers=AUTH)).json()
        state = await poll(client, handle["poll_url"])
        assert state["status"] == "partial"
        assert "secret-provider-leak" not in json.dumps(state) + caplog.text
        partial_logs = [
            rec.getMessage()
            for rec in caplog.records
            if rec.getMessage().startswith("evaluation_partial_failures ")
        ]
        assert len(partial_logs) == 1
        assert "STRUCTURED_OUTPUT_INVALID" in partial_logs[0]
        assert "evidence_gap" in partial_logs[0]


async def test_authentication_precedes_json_parsing() -> None:
    async with client_for(build_engine(CallLog())) as client:
        response = await client.post(
            BASE, content=b"{", headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 401


async def test_adjudication_configuration_error_becomes_terminal() -> None:
    def disagree(call: LLMCall) -> dict[str, object] | str:
        if call.stage == "overall_feedback":
            return overall_response(call)
        if call.stage == "score" and call.rater == "rater_1":
            return {
                "assessment_status": "scored",
                "evidence_gap": None,
                "proposed_score": 1,
                "supporting_unit_ids": [0],
                "rationale": "低档",
            }
        return respond(call)

    models = scripted_models(disagree, CallLog())
    del models["rater_3"]
    with pytest.raises(EngineConfigError, match="rater_3"):
        Engine.from_configs("configs", "experiment", models=models)


async def test_guide_request_and_full_response_example() -> None:
    guide = Path("docs/api-integration.md").read_text()
    sample = json.loads(guide.split("<<'JSON'\n", 1)[1].split("\nJSON\n", 1)[0])
    fixture = json.loads(Path("docs/examples/evaluation_result.json").read_text())
    EvaluationResult.model_validate(fixture)
    _check_audit_score(fixture)
    async with client_for(build_engine(CallLog())) as client:
        handle = (await client.post(BASE, json=sample, headers=AUTH)).json()
        actual = (await poll(client, handle["poll_url"]))["result"]
        for field in (
            "schema_version",
            "request_id",
            "subject_id",
            "package_id",
            "rubric_id",
            "status",
            "scale",
        ):
            assert actual[field] == fixture[field]
        for field in ("points", "failed_points", "audit"):
            assert actual["dims"]["D1"][field] == fixture["dims"]["D1"][field]


async def test_startup_diagnoses_invalid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAS_API_PORT", "65536")
    monkeypatch.setenv("MAS_API_AUTH_TOKEN", "sensitive")
    with pytest.raises(EngineConfigError, match="MAS_API_PORT") as error:
        create_app(engine=build_engine(CallLog()))
    assert "sensitive" not in str(error.value)


@pytest.mark.parametrize("suffix", ["", ":sync"])
async def test_unimplemented_version_is_rejected_before_model_calls(suffix: str) -> None:
    log = CallLog()
    engine = Engine.from_configs(
        "configs", "experiment", models=scripted_models(lambda _: "unused", log)
    )
    async with client_for(engine) as client:
        response = await client.post(
            BASE + suffix, json={**BODY, "schema_version": 3}, headers=AUTH
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert not log.records


@pytest.mark.parametrize("sample", ["text", "process", "mixed"])
async def test_v4_packaging_examples_through_authenticated_service(sample: str) -> None:
    body = json.loads(Path(f"docs/examples/{sample}.request.json").read_text())

    def respond_sample(call: LLMCall):
        data = json.loads(call.prompt)
        if call.stage == "extract":
            return {"evidence_unit_ids": [u["id"] for u in data["units"]]}
        if call.stage == "score":
            return {
                "assessment_status": "insufficient_evidence",
                "proposed_score": None,
                "supporting_unit_ids": [data["units"][0]["id"]],
                "rationale": "合成联调用例，不代替真实效果评价。",
                "evidence_gap": "请补充可复核依据。",
            }
        if call.stage == "overall_feedback":
            return overall_response(call)
        return {"feedback": "请补充依据。"}

    async with client_for(build_engine(CallLog(), responder=respond_sample, delay=0.01)) as client:
        accepted = await client.post(BASE, headers=AUTH, json=body)
        assert accepted.status_code == 202
        handle = accepted.json()
        events = await client.get(handle["events_url"], headers=AUTH)
        finished = await poll(client, handle["poll_url"])
        assert finished["status"] == "completed"
        result = EvaluationResult.model_validate(finished["result"])
        assert result.schema_version == 4
        assert result.summary.insufficient_evidence_points == result.summary.total_points
        assert result.overall_feedback is not None
        assert "overall_feedback" in events.text
        assert "event: done" in events.text
        repeated = await client.post(BASE + ":sync", headers=AUTH, json=body)

        def semantic(value):
            if isinstance(value, dict):
                return {
                    k: semantic(v)
                    for k, v in value.items()
                    if k not in {"run_id", "total_ms", "ms"}
                }
            if isinstance(value, list):
                return [semantic(v) for v in value]
            return value

        assert semantic(repeated.json()) == semantic(finished["result"])


async def test_overall_error_is_sanitized_at_http_boundary() -> None:
    def fail_overall(call: LLMCall):
        if call.stage == "overall_feedback":
            return RuntimeError("provider credential sensitive-value")
        return respond(call)

    async with client_for(build_engine(CallLog(), responder=fail_overall)) as client:
        response = await client.post(BASE + ":sync", headers=AUTH, json=BODY)
        assert response.status_code == 200
        result = response.json()
        assert result["status"] == "partial"
        assert result["overall_feedback_error"] == "整体反馈生成失败。"
        assert "sensitive-value" not in response.text
        assert result["dims"]["D1"]["points"]


def test_job_tracks_active_dims_across_concurrent_dim_callbacks() -> None:
    """跨二级指标并发时，current_dim 维持剩余活跃指标直到全部结束或任务失败。"""
    from src.api.schemas import ErrorDetail
    from src.api.store import Job
    from src.contracts.evaluation import (
        DimAudit,
        DimFingerprints,
        DimResult,
        DimTrace,
        EvaluationRequest,
        EvaluationStatus,
    )

    req = EvaluationRequest.model_validate(BODY)
    job = Job(req, "fp-1", total_dims=2)

    def _dim_result(dim_id: str) -> DimResult:
        return DimResult(
            dim_id=dim_id,
            dim_name=dim_id,
            domain_id="D",
            domain_name="测试域",
            status=EvaluationStatus.COMPLETED,
            score=3.0,
            points={},
            failed_points=[],
            fingerprints=DimFingerprints(rubric="r", score="s", guidance="g"),
            audit=DimAudit(),
            trace=DimTrace(run_id="run-1", total_tokens=0, total_ms=1.0),
        )

    job._dim_start("D1")
    job._dim_start("D2")
    assert job.state.progress.current_dim == "D1"

    job._dim_end(_dim_result("D1"))
    assert job.state.progress.current_dim == "D2"
    assert job.state.progress.completed_dims == 1

    job._dim_end(_dim_result("D2"))
    assert job.state.progress.current_dim is None
    assert job.state.progress.completed_dims == 2

    job._dim_start("D3")
    assert job.state.progress.current_dim == "D3"
    job.fail(ErrorDetail(code="CANCELLED", message="cancelled"))
    assert job.state.progress.current_dim is None
    assert job.state.status == "cancelled"
