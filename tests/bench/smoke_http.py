"""本机 TCP 联调三类合成包、SSE 和取消；不调用真实模型。"""

import asyncio
import json
import socket
from pathlib import Path

import httpx
import uvicorn

from src.api import ApiSettings, create_app
from src.engine import Engine
from tests.support.fake_llm import CallLog, scripted_models
from tests.support.responses import overall_response


def respond(call):
    data = json.loads(call.prompt)
    if call.stage == "extract":
        return {"evidence_unit_ids": [u["id"] for u in data["units"]]}
    if call.stage == "score":
        return {
            "assessment_status": "insufficient_evidence",
            "proposed_score": None,
            "supporting_unit_ids": [data["units"][0]["id"]],
            "rationale": "本例仅用于 HTTP 协议联调。",
            "evidence_gap": "需要额外可复核材料。",
        }
    if call.stage == "overall_feedback":
        return overall_response(call)
    return {"feedback": "补充可复核材料后再次评价。"}


async def main():
    engine = Engine.from_configs(
        "configs", "experiment", models=scripted_models(respond, CallLog(), delay_seconds=0.02)
    )
    app = create_app(engine=engine, settings=ApiSettings(auth_token="local-smoke-test"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    report = {
        "transport": "127.0.0.1 TCP / Uvicorn",
        "models": "ScriptedChatModel; 不代表真实模型效果",
        "cases": [],
    }
    root = Path("tmp/v4-http")
    root.mkdir(parents=True, exist_ok=True)
    try:
        while not server.started:
            if task.done():
                await task
            await asyncio.sleep(0.01)
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            headers={"Authorization": "Bearer local-smoke-test"},
            timeout=30,
        ) as client:
            assert (await client.get("/healthz")).status_code == 200
            for name in ("text", "process", "mixed"):
                body = json.loads(Path(f"docs/v4/examples/{name}.request.json").read_text())
                accepted = await client.post("/api/v1/evaluations", json=body)
                assert accepted.status_code == 202, accepted.text
                handle = accepted.json()
                events = await client.get(handle["events_url"])
                assert "event: done" in events.text
                final = (await client.get(handle["poll_url"])).json()
                assert final["status"] == "completed", final
                result = final["result"]
                assert result["overall_feedback"]
                (root / f"{name}.result.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2) + "\n"
                )
                repeated = await client.post("/api/v1/evaluations", json=body)
                assert repeated.json()["status"] == "completed"
                report["cases"].append(
                    {
                        "sample": name,
                        "status": final["status"],
                        "version": result["schema_version"],
                        "points": result["summary"]["total_points"],
                        "scored": result["summary"]["scored_points"],
                        "missing": result["summary"]["insufficient_evidence_points"],
                        "overall_feedback_calls": sum(
                            t["llm_calls"] for t in result["stage_traces"]
                        ),
                        "sse_done": True,
                        "idempotent_retry": True,
                        "result_persisted": True,
                    }
                )
            body = json.loads(Path("docs/v4/examples/text.request.json").read_text())
            body["request_id"] = "cancel-smoke"
            accepted = (await client.post("/api/v1/evaluations", json=body)).json()
            await client.post(accepted["cancel_url"])
            while True:
                final = (await client.get(accepted["poll_url"])).json()
                if final["status"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.01)
            assert final["status"] == "cancelled", final
            report["cancellation"] = "cancelled"
    finally:
        server.should_exit = True
        await task
        listener.close()
    Path("docs/v4/local-smoke.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
