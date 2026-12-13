# MAS HTTP API 服务实现规格

本文档是引擎重构完成后的下一阶段工程规格，用于指导在当前进程级 `Engine` 之上封装可被外部业务平台（如 PhyLab）直接调用的 HTTP API 服务。

前置阅读：
- 仓库规范：[AGENTS.md](../AGENTS.md)
- 领域术语：[CONTEXT.md](../CONTEXT.md)
- 对接与数据打包规范：[api-integration.md](api-integration.md)
- 正式入参/出参 Schema（`schema_version: 3`）：[evaluation_request.schema.json](schemas/evaluation_request.schema.json)、[evaluation_result.schema.json](schemas/evaluation_result.schema.json)
- 轻量 LangChain 与框架选型决策：[ADR-0007](adr/0007-langchain-lightweight.md)

---

## 1. 目标与边界

### 目标
- 提供一层薄、无领域规则的 FastAPI HTTP 服务，对外暴露异步任务提交、状态轮询、SSE 进度流、主动取消、健康检查、Schema 查询与可选同步调试端点。
- 复用现有进程级 `Engine` 与 `await engine.arun(...)`，天然共享全局 `ConcurrencyGate`（`runtime.max_workers`）与单点失败隔离能力。
- 开箱即可被调用方通过 HTTP + JSON + Bearer Token 正式联调，并通过仓库全部五项提交前检查。

### 非目标
- **不改评价逻辑与提示词**：不修改 `src/agents/`、`src/policies/`、`configs/prompts/` 与离线产物快照。
- **不改核心契约**：直接复用 `EvaluationRequest` 与 `EvaluationResult`（`schema_version: 3`），不破坏 `docs/schemas/*.schema.json` 一致性测试。
- **不做业务方数据打包**：业务平台自行按 [api-integration.md](api-integration.md) 组装标准 `DataPackage`。
- **不引入重框架与外部存储**：不使用 LangServe 或 LangGraph；首版任务状态采用进程内可替换的 `JobStore` 协议，不强制引入 Redis/数据库。

---

## 2. 依赖、分层与目录布局

### 依赖变更（`pyproject.toml`）
- `dependencies` 新增：`fastapi`、`uvicorn[standard]`。
- `[dependency-groups] dev` 新增：`httpx`（用于 `TestClient` / `AsyncClient` 路由测试）。

### 分层约束（`pyproject.toml` `tool.importlinter`）
- 层级契约将 `src.api` 与 `scripts.cli` 放在同一最外层（`src.engine` 之上）：`"scripts.cli | src.api"`。
- `providers 不知道任何领域概念` 的 `forbidden_modules` 补充 `"src.api"`。
- `src.api` 只做 HTTP 协议适配、鉴权、任务调度与错误码映射，不写任何评分、仲裁或准入业务规则。

### 推荐目录布局

| 路径 | 职责 |
|---|---|
| `src/api/__init__.py` | 导出 `create_app` 与 `ApiSettings` |
| `src/api/settings.py` | `ApiSettings(BaseSettings)`（`pydantic-settings`，环境变量前缀 `MAS_API_`） |
| `src/api/schemas.py` | HTTP 协议封装模型（`HealthResponse`、`JobAcceptedResponse`、`JobStatusResponse`、`ErrorResponse` 等，`frozen=True`） |
| `src/api/errors.py` | `MasError`、校验错误与未预期异常到统一 `ErrorResponse` 与 HTTP 状态码的映射 |
| `src/api/auth.py` | Bearer Token 鉴权依赖（使用 `hmac.compare_digest` 比对） |
| `src/api/store.py` | `JobStore` 协议、任务状态机与默认内存实现 `InMemoryJobStore`（含幂等索引、TTL/容量淘汰与 SSE 订阅广播） |
| `src/api/app.py` | `create_app(*, engine=None, settings=None, store=None) -> FastAPI` 工厂与 `lifespan` 管理 |
| `scripts/serve.py` | 服务启动入口；只在入口处调用 `load_dotenv()`，`src/api/*` 模块顶层不调用 `load_dotenv()` |

### 允许对 `src/engine.py` 做的极小只读补充
为避免 `src/api/` 访问 `Engine` 的 `_` 私有成员，允许在 `src/engine.py` 补充只读门面方法（不改变任何评价行为或快照）：
- `engine.validate_request(request: EvaluationRequest) -> None`：复用 `_admit_request`，供异步提交接口在入队前做 fail-fast 准入与量规/dim 校验。
- `engine.meta -> EvaluationMeta` 与 `engine.default_rubric_id -> str | None`：供 `/healthz` 返回只读元信息。

---

## 3. 配置与进程生命周期

### 环境变量（`ApiSettings`，前缀 `MAS_API_`）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MAS_API_CONFIGS_ROOT` | `configs` | 配置根目录 |
| `MAS_API_DEFAULT_TASK` | `experiment` | 启动时加载的默认自带量规任务 ID；设为空串表示不加载默认量规 |
| `MAS_API_AUTH_TOKEN` | 无 | 接口 Bearer Token；非空时 `/api/v1/*` 必须校验 |
| `MAS_API_ALLOW_ANONYMOUS` | `false` | 为 `false` 且未配置 `MAS_API_AUTH_TOKEN` 时，**启动直接报错拒绝运行**（避免无鉴权裸奔） |
| `MAS_API_HOST` / `MAS_API_PORT` | `0.0.0.0` / `8000` | 服务监听地址与端口 |
| `MAS_API_CORS_ORIGINS` | `[]` | 允许跨域来源列表；默认不开启跨域 |
| `MAS_API_DEFAULT_TIMEOUT_SECONDS` | `300.0` | 单次评价默认整体截止时间（秒） |
| `MAS_API_MAX_TIMEOUT_SECONDS` | `600.0` | 调用方通过参数可指定的最大超时上限（秒） |
| `MAS_API_MAX_ACTIVE_JOBS` | `50` | 进程内允许同时在途（`queued`/`running`）的任务上限，超限返回 `429` |
| `MAS_API_JOB_TTL_SECONDS` | `3600` | 已进入终态的任务在内存中的保留时长（秒） |
| `MAS_API_MAX_RETAINED_JOBS` | `500` | 内存中最多保留的历史任务数，超限按最早完成顺序淘汰 |
| `MAS_API_MAX_REQUEST_BYTES` | `2097152` | 单次请求体最大字节数（2 MiB），超限返回 `413` |

同步在 `.env.example` 中补充 `MAS_API_*` 示例注释（模型参数与运行期并发仍在 `configs/model_config.yaml`）。

### 生命周期与部署约束
- **启动（`lifespan`）**：校验 `ApiSettings`；若 `create_app` 未注入外部 `engine`，执行 `Engine.from_configs(configs_root, default_task or None)` 创建进程级单一实例。
- **关闭（`lifespan` shutdown）**：对所有在途任务触发 `CancelToken.cancel("服务正在关闭")`，等待后台任务在合理宽限期内收尾。
- **单 Worker 约束**：首版 `InMemoryJobStore` 与 `ConcurrencyGate` 均驻留进程内存，**生产与联调启动必须固定 `--workers 1`**（例如 `uv run uvicorn scripts.serve:app --host 0.0.0.0 --port 8000 --workers 1`），并发能力由 asyncio 与 `runtime.max_workers` 共同承载。

---

## 4. HTTP 端点契约

核心请求体与评价结果严格复用 `EvaluationRequest` / `EvaluationResult`。因 `EvaluationRequest` 开启了 `extra="forbid"`，超时控制通过查询参数 `timeout_seconds` 传入，不改动请求体 Schema。

| 方法与路径 | 鉴权 | 成功码 | 用途 |
|---|---|---|---|
| `GET /healthz` | 否 | `200` | 存活与就绪检查：返回 `status`、`engine_version`、`default_rubric_id`、`configs_fingerprint`、`models`、`active_jobs` |
| `GET /api/v1/schemas/request` | 是 | `200` | 返回 `evaluation_request_schema()` |
| `GET /api/v1/schemas/response` | 是 | `200` | 返回 `evaluation_result_schema()` |
| `POST /api/v1/evaluations` | 是 | `202` | 主入口：异步提交评价任务，可选查询参数 `timeout_seconds` |
| `GET /api/v1/evaluations/{request_id}` | 是 | `200` | 查询任务状态、实时进度、终态结果或错误信息 |
| `GET /api/v1/evaluations/{request_id}/events` | 是 | `200` | SSE 实时推送阶段与维度事件（`text/event-stream`） |
| `POST /api/v1/evaluations/{request_id}/cancel` | 是 | `200` / `202` | 触发对应任务的 `CancelToken.cancel(reason)` |
| `POST /api/v1/evaluations:sync` | 是 | `200` | 可选同步调试端点：直接等待并返回裸 `EvaluationResult`，可选查询参数 `timeout_seconds` |

### `POST /api/v1/evaluations` 关键行为
1. **前置 Fail-Fast 校验**：在入队返回 `202` 前先调用 `engine.validate_request(request)`；若触发 `INPUT_REJECTED`、`CONFIG_INVALID` 或 `ENGINE_CONFIG_INVALID`，立即同步返回错误，不入队。
2. **基于 `request_id` 的幂等**：计算请求体规范化哈希。若相同 `request_id` 尚在 `JobStore` 中且哈希一致，直接返回既有任务句柄（不重复触发模型调用）；若哈希不同，返回 `409 Conflict`（`REQUEST_ID_CONFLICT`）。
3. **背压控制**：在途任务数达到 `MAS_API_MAX_ACTIVE_JOBS` 时拒绝入队，返回 `429 Too Many Requests`（带 `Retry-After` 响应头）。
4. **响应体与响应头**：返回 `202 Accepted` 与 `Location: /api/v1/evaluations/{request_id}`，响应体包含 `request_id`、`subject_id`、`package_id`、`status`（`queued`）、`created_at` 与 `poll_url` / `events_url` / `cancel_url`。
5. **后台执行**：使用 `asyncio.create_task` 调用 `await engine.arun(request, hooks=..., cancel_token=..., timeout_seconds=...)`。

### `GET /api/v1/evaluations/{request_id}` 状态机与响应结构
- `status` 取值：`queued`、`running`、`completed`、`partial`、`failed`、`cancelled`、`timeout`、`error`。
  - `arun` 正常返回时，任务 `status` 直接映射为 `result.status`（`completed` / `partial` / `failed`），`result` 为完整 `EvaluationResult`，`error` 为 `null`。
  - `arun` 抛 `EvaluationCancelledError` → `cancelled`；抛 `DeadlineExceededError` → `timeout`；抛其他异常 → `error`，`result` 为 `null`，`error` 为 `{code, message}`。
- `progress`：由 `EvaluationHooks` 实时维护 `{total_dims, completed_dims, current_dim, completed_stages}`。
- 时间戳：`created_at`、`started_at`、`finished_at`（ISO-8601 UTC）。

### `GET /api/v1/evaluations/{request_id}/events`（SSE）
- 通过 `EvaluationHooks` 驱动以下标准 SSE 事件（`event:` + JSON `data:`）：
  - `dim_start`：`{"dim_id": "A3"}`
  - `stage_start` / `stage_end` / `stage_error`：`StageEvent` 字段（`dim_id`、`stage`、`point_id`、`rater`、`tokens`、`ms`、`error`）
  - `dim_end`：`{"dim_id": "A3", "status": "completed", "score": 2.5, "failed_points_count": 0}`
  - `done`：任务终态事件（含 `request_id`、`status`、`summary` 或 `error`），推送后服务端主动关闭流。
- 若订阅时任务已进入终态，立即推送一条 `done` 事件后关闭；运行中每 15 秒无新事件时发送 `: keepalive\n\n` 注释保活。
- 客户端断开 SSE 连接只注销订阅队列，**不得取消后台正在执行的评价任务**。

### `POST /api/v1/evaluations/{request_id}/cancel`
- 接受可选 JSON body `{"reason": "..."}`。
- 任务仍在 `queued` / `running` 时触发 `CancelToken.cancel(reason)` 并返回 `202 Accepted` 与最新任务摘要；任务已处于终态时幂等返回 `200 OK`；任务不存在返回 `404 Not Found`。

---

## 5. 错误码与 HTTP 状态码映射

所有非 2xx 错误统一返回如下 JSON 结构（同步端点、异步提交前置校验与任务错误体保持一致）：

```json
{
  "error": {
    "code": "INPUT_REJECTED",
    "message": "数据包估算 token 数为 62000，超过上下文预算 48000。",
    "request_id": "req-20261213-001"
  }
}
```

| 错误来源 / `ErrorCode` | HTTP 状态码 | `error.code` | 说明 |
|---|---|---|---|
| 缺少或错误 Bearer Token | `401` | `UNAUTHORIZED` | 鉴权失败 |
| `request_id` 不存在或已过期 | `404` | `JOB_NOT_FOUND` | 轮询 / SSE / 取消查无任务 |
| 请求体超 `MAS_API_MAX_REQUEST_BYTES` | `413` | `PAYLOAD_TOO_LARGE` | 请求体过大 |
| FastAPI / Pydantic 参数校验失败 | `422` | `VALIDATION_ERROR` | 字段类型错误、缺必填或 `extra="forbid"` |
| `ErrorCode.INPUT_REJECTED` | `400` | `INPUT_REJECTED` | 空包、单元数超限或 token 超预算 |
| `ErrorCode.CONFIG_INVALID` | `400` | `CONFIG_INVALID` | 非法 `dims`、量规或指引校验失败 |
| 同 `request_id` 不同 payload | `409` | `REQUEST_ID_CONFLICT` | 幂等键冲突 |
| `ErrorCode.CANCELLED`（同步端点） | `409` | `CANCELLED` | 评价被取消 |
| 超过 `MAS_API_MAX_ACTIVE_JOBS` | `429` | `TOO_MANY_REQUESTS` | 在途任务满载（附 `Retry-After`） |
| `ErrorCode.DEADLINE_EXCEEDED`（同步端点） | `504` | `DEADLINE_EXCEEDED` | 超过整体截止时间 |
| `ErrorCode.ENGINE_CONFIG_INVALID` | `500` | `ENGINE_CONFIG_INVALID` | 缺默认量规或服务端模型/密钥配置错误 |
| `ErrorCode.ADJUDICATION_ERROR` | `500` | `ADJUDICATION_ERROR` | 触发仲裁但服务端未配置 `rater_3` |
| 其他 `MasError` | `500` | 对应 `ErrorCode` | 内部结构化或越界校验异常 |
| 未预期异常 | `500` | `INTERNAL_ERROR` | 服务端日志记完整堆栈，对外不泄露密钥或路径 |

---

## 6. 日志、安全与文档同步

- **日志**：使用标准库 `logging`，每条请求/任务日志携带 `request_id`、`subject_id`、`dim`、`code`、`status`、`elapsed_ms`；库代码不 `print`，绝不记录 `Authorization` 头、厂商密钥或学生数据包正文。
- **鉴权与大小限制**：Token 校验使用 `hmac.compare_digest`；请求体大小检查同时校验 `Content-Length` 与实际读取字节数，防止伪造头绕过。
- **文档同步**：API 服务落地完成后，同步更新：
  - [README.md](../README.md)：补充本地与生产启动服务命令、环境变量说明与 `--workers 1` 约束；
  - [api-integration.md](api-integration.md)：补充 HTTP 端点清单、鉴权头、异步提交 + 轮询/SSE 的完整 `curl` 联调示例与 HTTP 状态码映射。

---

## 7. 测试与验收清单（Definition of Done）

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
