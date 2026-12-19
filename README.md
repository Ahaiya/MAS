# MAS

量规化的评价引擎：输入「量规 + 数据包」，由双评委独立评分，分歧时仲裁，输出分数、证据编号和反馈。

数据包（`DataPackage`）由外部的文档解析服务或业务平台产出，CLI 模式默认放在 `packages/{task}/{submission}/package.json`。术语见 [CONTEXT.md](CONTEXT.md)，开发约定见 [AGENTS.md](AGENTS.md)，设计决策见 [docs/adr/](docs/adr/)。

## 安装

```bash
uv sync
cp .env.example .env      # 填入各厂商的密钥
uv run scripts/cli.py config validate --task experiment
```

`config validate` 会按树形输出量规结构，并检查仲裁策略、六套提示词、量规与评阅指引以及 `model_config.yaml`。它不读取密钥，所以在没有 `.env` 的 CI 环境里也能运行。

## HTTP 服务

业务平台请先读 [HTTP API 接入指南](docs/api-integration.md)，其中包含可执行的提交、轮询、SSE 和取消示例。

在 `.env` 中填入模型厂商密钥，并单独设置 `MAS_API_AUTH_TOKEN`（可用 `openssl rand -hex 32` 生成）。未配置令牌时服务默认拒绝启动。只在隔离的本机开发环境中才考虑显式启用匿名访问。配置示例见 [.env.example](.env.example)。

```bash
# 在仓库根目录启动本机服务，端口默认 8000
MAS_API_HOST=127.0.0.1 uv run scripts/serve.py

# 在另一个终端检查就绪状态
curl -fsS http://127.0.0.1:8000/healthz

# 部署在受控网络或 HTTPS 反向代理之后，使用单进程
uv run uvicorn scripts.serve:app --host 0.0.0.0 --port 8000 --workers 1
```

**只运行一个服务进程（`--workers 1`）和一个实例。** 任务、幂等索引和并发闸门在进程内，重启后丢失。业务平台需及时保存结果。反向代理应关闭 SSE 缓冲、转发 `Authorization`，并允许长连接。服务不会写入 CLI 产物目录。

| 环境变量 | 默认值与作用 |
|---|---|
| `MAS_API_CONFIGS_ROOT`、`MAS_API_DEFAULT_TASK` | `configs`、`experiment`。任务设为空串时调用方必须传量规 |
| `MAS_API_AUTH_TOKEN`、`MAS_API_ALLOW_ANONYMOUS` | 无、`false`。只要配置了令牌就要求鉴权 |
| `MAS_API_HOST`、`MAS_API_PORT` | `0.0.0.0`、`8000`，仅直接运行 `scripts/serve.py` 时使用。Uvicorn 命令行使用自己的参数 |
| `MAS_API_CORS_ORIGINS` | JSON 数组，默认 `[]`，关闭跨域 |
| `MAS_API_DEFAULT_TIMEOUT_SECONDS`、`MAS_API_MAX_TIMEOUT_SECONDS` | 整次评价默认 `300` 秒，调用方最多指定 `600` 秒 |
| `MAS_API_MAX_ACTIVE_JOBS` | 同步与异步合计最多 `50` 个在途评价，模型调用并发另受 `runtime.max_workers` 限制 |
| `MAS_API_JOB_TTL_SECONDS`、`MAS_API_MAX_RETAINED_JOBS` | 终态保留 `3600` 秒，最多 `500` 个，按最早完成顺序淘汰 |
| `MAS_API_MAX_REQUEST_BYTES` | 请求体最多 `2097152` 字节（2 MiB） |

## CLI 使用

```bash
# 评价一个二级指标（--dim 使用量规中的原文 id，区分大小写）
uv run scripts/cli.py eval --task experiment --submission 2025213223 --dim A1

# 不传 --dim，评价该任务下的全部二级指标
uv run scripts/cli.py eval --task experiment --submission 2025213223

# 使用完整 v4 请求（含自定义量规），结果写入指定目录
uv run scripts/cli.py run-request --request docs/examples/text.request.json --output-dir artifacts

# 查看某次运行时发给模型的 prompt（不调用 LLM）
uv run scripts/cli.py prompt --task experiment --submission 2025213223 --dim D1 --point D1-1 --stage score
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--task` | 必填 | 任务 id，对应 `configs/tasks/<task>/` |
| `--submission` | 必填 | 提交标识，用来定位数据包 |
| `--dim` | 全部 | 二级指标原文 id，如 `A1`（区分大小写） |
| `--configs` | `configs` | 配置根目录 |
| `--packages` | `packages` | 数据包根目录 |
| `--output-dir` | `artifacts` | 产物根目录 |

单个观测点评价失败时，只会记入 `run_trace.json` 的 `failed_points`，不影响其他观测点。全部技术失败时命令以非零退出码结束；全部缺证属于有效评价。

## 配置

| 文件 | 内容 |
|---|---|
| `.env` | 厂商密钥（如 `DEEPSEEK_API_KEY`）和 HTTP 进程配置（`MAS_API_*`） |
| `configs/model_config.yaml` | 必需的五个角色（`rater_1`、`rater_2`、`rater_3`、`feedback`、`overall_feedback`）的模型端点配置与 `runtime` 运行参数；密钥值不进入结果或指纹 |
| `configs/adjudication.yaml` | 仲裁模式 `mode: any_disagreement`，任意分差或状态分歧均仲裁 |
| `configs/prompts/<stage>.yaml` | select、extraction、scoring、adjudication、feedback、overall_feedback 六个阶段的提示词 |
| `configs/tasks/<task>/rubric.yaml` | 量规，一个任务一份，结构为 `rubric → domain → dim → point` |
| `configs/tasks/<task>/guidance.yaml` | 评阅指引，可以不写；`by_dim` 键使用原文 `dim_id` |

`configs/model_config.yaml` 的 `runtime` 常用项：

| 字段 | 默认值 | 说明 |
|---|---|---|
| `max_workers`、`timeout_seconds`、`max_retries` | `8`、`60`、`3` | 全局并发上限、单次调用超时与网络层重试（连接错误/429/5xx） |
| `validation_retries` | `1` | 结构化或领域校验失败时的纠错重试次数；非零时 `adjudicate` 与 `overall_feedback` 最多重试 2 次，`0` 表示关闭 |
| `single_rater_fallback` | `true` | 单条评委链失败时是否交由 `rater_3` 补位复核并在审计链留痕，见 [ADR-0013](docs/adr/0013-explicit-resilience-fallback.md) |
| `select_skip_tokens`、`select_preview_bytes` | `24000`、`400` | 中短包跳过 `select` 直通 `extract`（`0` 表示始终筛选）；截断预览单元不可被排除 |
| `context_budget_tokens`、`output_reserve_tokens`、`max_units` | `48000`、`4096`、`2000` | 输入准入预算、输出预留（同时作为默认 `max_tokens` 上限，显式配置不得超过它）与最大单元数 |

## 产物

```text
artifacts/{task}/{submission}/
├── evaluation_result.json    # v4 请求级结果（含整体反馈）
└── {dim_id}/
    ├── feedback.json        # 二级指标分（dim_score）、各观测点的最终分/来源/implicit、证据编号、文字反馈
    ├── rater_chains.json    # 双链各自的选段、证据、分数与理由，以及最终决策
    └── run_trace.json       # 每次 LLM 调用的耗时与 token、失败的观测点（failed_points）、指纹
```

`packages/`、`artifacts/`、`data/`、`tmp/` 含有学生材料或本地临时数据，不进版本库。

## API 契约

作为进程级库接入服务时，使用 `Engine.from_configs("configs", "experiment")` 构造常驻实例（传入任务 ID 以加载默认自带量规；省略则要求每次请求自带量规），通过 `engine.run(request)` 或 `await engine.arun(request)` 执行评价（纯内存、不写盘，支持 `EvaluationHooks`、`CancelToken` 与 `timeout_seconds`）。

出入参的正式契约说明、JSON Schema（`schema_version: 4`）与 HTTP 服务规格位于：
- HTTP API 接入指南：[docs/api-integration.md](docs/api-integration.md)
- 业务数据打包规范：[docs/data-packaging.md](docs/data-packaging.md)
- HTTP 服务实现规格：[docs/api-service-spec.md](docs/api-service-spec.md)
- 入参 Schema：[docs/schemas/evaluation_request.schema.json](docs/schemas/evaluation_request.schema.json)
- 出参 Schema：[docs/schemas/evaluation_result.schema.json](docs/schemas/evaluation_result.schema.json)
- 请求与结果样例：[docs/examples/](docs/examples/)

当前正文契约为 `schema_version: 4`，HTTP 路由为 `/api/v1`。缺证评分、两级反馈与显式容错边界见 [ADR-0011](docs/adr/0011-evidence-based-assessment.md)、[ADR-0012](docs/adr/0012-v4-contract-boundary.md) 和 [ADR-0013](docs/adr/0013-explicit-resilience-fallback.md)。
