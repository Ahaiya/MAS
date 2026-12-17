# MAS HTTP API 服务实现规格

本文档记录已实现的服务边界与验收要求。业务平台请使用 [HTTP API 接入指南](api-integration.md)，部署与配置见 [README](../README.md)，进程生命周期和数据保留决策见 [ADR-0010](adr/0010-http-service.md)。

前置阅读：
- 仓库规范：[AGENTS.md](../AGENTS.md)
- 领域术语：[CONTEXT.md](../CONTEXT.md)
- 对接与数据打包规范：[api-integration.md](api-integration.md)
- 正式入参/出参 Schema（`schema_version: 4`）：[evaluation_request.schema.json](schemas/evaluation_request.schema.json)、[evaluation_result.schema.json](schemas/evaluation_result.schema.json)
- 轻量 LangChain 与框架选型决策：[ADR-0007](adr/0007-langchain-lightweight.md)

---

## 1. 目标与边界

### 目标
- 提供一层薄、无领域规则的 FastAPI HTTP 服务，对外暴露异步任务提交、状态轮询、SSE 进度流、主动取消、健康检查、Schema 查询与可选同步调试端点。
- 复用现有进程级 `Engine` 与 `await engine.arun(...)`，天然共享全局 `ConcurrencyGate`（`runtime.max_workers`）与单点失败隔离能力。
- 开箱即可被调用方通过 HTTP + JSON + Bearer Token 正式联调，并通过仓库全部五项提交前检查。

### 非目标
- **不在 HTTP 层写评价规则**：评分、仲裁、准入与提示词编排全部留在引擎层，HTTP 层只做协议适配。
- **不维护多版本契约兼容**：直接复用 `EvaluationRequest` 与 `EvaluationResult`（`schema_version: 4`），与 `docs/schemas/*.schema.json` 严格同步，见 [ADR-0012](adr/0012-v4-contract-boundary.md)。
- **不做业务方数据打包**：业务平台自行按 [api-integration.md](api-integration.md) 与 [data-packaging.md](data-packaging.md) 组装标准 `DataPackage`。
- **不引入重框架与外部存储**：不使用 LangServe 或 LangGraph；任务状态采用进程内可替换的 `JobStore` 协议，不强制引入 Redis/数据库。

---

## 2. 依赖、分层与目录布局

### 运行与测试依赖（`pyproject.toml`）
- `dependencies` 新增：`fastapi`、`uvicorn[standard]`。
- `[dependency-groups] dev` 新增：`httpx`（用于 `TestClient` / `AsyncClient` 路由测试）。

### 分层约束（`pyproject.toml` `tool.importlinter`）
- 层级契约将 `src.api` 与 `scripts.cli` 放在同一最外层（`src.engine` 之上）：`"scripts.cli | src.api"`。
- `providers 不知道任何领域概念` 的 `forbidden_modules` 补充 `"src.api"`。
- `src.api` 只做 HTTP 协议适配、鉴权、任务调度与错误码映射，不写任何评分、仲裁或准入业务规则。

### 目录布局

| 路径 | 职责 |
|---|---|
| `src/api/__init__.py` | 导出 `create_app` 与 `ApiSettings` |
| `src/api/settings.py` | `ApiSettings(BaseSettings)`（`pydantic-settings`，环境变量前缀 `MAS_API_`） |
| `src/api/schemas.py` | HTTP 协议封装模型（`HealthResponse`、`JobAcceptedResponse`、`JobStatusResponse`、`ErrorResponse` 等，`frozen=True`） |
| `src/api/errors.py` | `MasError`、校验错误与未预期异常到统一 `ErrorResponse` 与 HTTP 状态码的映射 |
| `src/api/auth.py` | Bearer Token 鉴权依赖（使用 `hmac.compare_digest` 比对） |
| `src/api/store.py` | `JobStore` 协议、任务状态机与默认内存实现 `InMemoryJobStore`（含幂等索引与 TTL/容量淘汰） |
| `src/api/runner.py`、`src/api/events.py` | 共享在途限额、后台任务执行、SSE 广播和终态事件 |
| `src/api/middleware.py`、`src/api/logging.py` | 请求大小、前置鉴权和脱敏日志 |
| `src/api/app.py` | `create_app(*, engine=None, settings=None, store=None) -> FastAPI` 工厂与 `lifespan` 管理 |
| `scripts/serve.py` | 服务启动入口；只在入口处调用 `load_dotenv()`，`src/api/*` 模块顶层不调用 `load_dotenv()` |

### 引擎只读接口
为避免 `src/api/` 访问 `Engine` 的 `_` 私有成员，`src/engine.py` 提供只读门面方法（不改变任何评价行为或快照）：
- `engine.validate_request(request: EvaluationRequest) -> None`：复用 `_admit_request`，供异步提交接口在入队前做 fail-fast 准入与量规/dim 校验。
- `engine.meta -> EvaluationMeta` 与 `engine.default_rubric_id -> str | None`：供 `/healthz` 返回只读元信息。
- `engine.default_dim_count` 提供默认量规的指标总数。

---

## 3. 运行边界

- [配置与启动](../README.md#http-服务) 列出全部 `MAS_API_*` 变量。仅在 `scripts/serve.py` 读取 `.env`。配置未通过校验时终止启动。
- 应用生命周期内使用同一个引擎、同一个事件循环。关闭时先通过 `CancelToken` 通知在途评价，后台任务有 5 秒宽限期。
- 所有评价都走 `engine.arun`。异步任务先通过 `engine.validate_request`，再对规范化请求做幂等判断、检查在途上限并注册任务。以上操作在事件循环中连续完成，无异步等待点。
- LangChain 线程池回调通过 `call_soon_threadsafe` 交给服务事件循环。连接队列和近期事件各保留最多 256 条，终态后只回放 `done`。
- HTTP、进程级引擎和请求级文件共用 v4 Schema，评委链使用嵌套的 `decision: PointScore`。厂商错误文本在 HTTP 结果和阶段事件中脱敏，保留错误位置。逐指标离线文件为版本 3，另写请求级 `evaluation_result.json`（版本 4）。HTTP 不自动落盘。
- 请求和任务日志仅记录标识、状态、错误码、指标、耗时以及未预期异常的栈帧，不记录凭证、异常原文或数据包正文。

## 4. 对外契约

[接入指南](api-integration.md) 统一维护路由、鉴权、任务状态、错误码和重试语义。HTTP 封装模型见 [schemas.py](../src/api/schemas.py)，机器可读的路由契约由运行实例的 `/openapi.json` 提供。

## 5. 测试与验收清单（Definition of Done）

所有接口测试通过 `create_app(engine=..., settings=...)` 注入使用 `tests/support/fake_llm.py`（`ScriptedChatModel`）构造的 `Engine`，不发起真实外网 LLM 调用。

必须覆盖的场景：
1. `GET /healthz` 与 `GET /api/v1/schemas/{request,response}`（断言返回与 `docs/schemas/*.schema.json` 一致）。
2. 鉴权校验：无 Token / 错 Token 返回 `401`，正确 Token 放行；`MAS_API_AUTH_TOKEN` 为空且 `MAS_API_ALLOW_ANONYMOUS=false` 时启动失败。
3. 异步主流程：`POST /api/v1/evaluations` 返回 `202` 与 `Location`，轮询 `GET /api/v1/evaluations/{request_id}` 至 `completed`，`result` 通过 `EvaluationResult.model_validate`；覆盖默认量规与自定义量规两种路径。
4. Fail-Fast 校验：空包、超 `max_units`、超 `context_budget_tokens` 返回 `400` + `INPUT_REJECTED`；非法 `dims` 返回 `400` + `CONFIG_INVALID`；未知顶层字段返回 `422`；超大包返回 `413`。
5. 幂等与背压：同 `request_id` 同 payload 复用任务且不重复调用模型；同 `request_id` 异 payload 返回 `409`；超 `max_active_jobs` 返回 `429`；超 TTL / 容量按策略清理。
6. 失败隔离：单观测点失败时任务终态为 `partial`（含 `failed_points`）；全部观测点失败时终态为 `failed`（`dim.score is None`）。
7. SSE 事件流：实时收到 `dim_start`、`stage_*`、`dim_end`、`done`；任务完成后再订阅立即收到 `done` 并关闭流。
8. 取消与超时：对带延迟的假模型调用 `/cancel` 后进入 `cancelled`；超时后异步任务进入 `timeout`、同步端点 `:sync` 返回 `504`。
9. 并发闸门：多个并发 HTTP 请求同时运行时，验证 `CallLog.max_in_flight <= runtime.max_workers`。
10. 全仓五项提交前检查全绿：
    - `uv run pytest`（覆盖率不低于 85%，现有快照零意外改动）
    - `uv run ruff check . && uv run ruff format --check .`
    - `uv run mypy src`
    - `uv run lint-imports`
    - `uv run scripts/cli.py config validate --task experiment`
