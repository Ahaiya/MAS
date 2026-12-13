# MAS HTTP API 接入指南

面向 PhyLab 等业务平台的后端。平台把一次数据快照组装成 `DataPackage`，提交评价后保存任务链接。收到终态后，取回并持久化分数、反馈和证据编号。MAS 不连接平台的业务库。

- HTTP 路由版本是 `/api/v1`，请求与评价结果的数据契约是 `schema_version: 3`。服务启动方式见 [README](../README.md)。
- [请求 Schema](schemas/evaluation_request.schema.json) 用于提交正文。[结果 Schema](schemas/evaluation_result.schema.json) 用于轮询响应中的 `result` 或同步接口的整个成功响应。两份文件均为 JSON Schema Draft 2020-12。
- 运行实例的 `GET /openapi.json` 描述 HTTP 外层结构、参数和错误体，`/docs` 提供交互调试。以实际部署的地址和超时上限为准。

## 1. 跑通一次评价

使用业务后端持有的服务令牌，通过 `Authorization: Bearer <token>` 发送。所有 `/api/v1/` 接口（包括 SSE）都需要该请求头。请使用 HTTPS 或受信的本机连接。令牌可访问该服务的所有任务，平台须自行检查用户对被评对象的访问权限。不要把令牌放在 URL 或学生端代码中。

| 方法 | 路径 | 成功响应 |
|---|---|---|
| GET | `/healthz` | `200`，无需鉴权。检查引擎版本、默认量规、模型标识、配置指纹和在途数，不探测上游模型可用性 |
| GET | `/api/v1/schemas/request`、`/api/v1/schemas/response` | `200`，分别返回上述两份 Schema |
| POST | `/api/v1/evaluations` | `202`，返回任务句柄，`Location` 等于 `poll_url` |
| GET | `/api/v1/evaluations/{request_id}` | `200`，返回任务状态、进度、结果或错误 |
| GET | `/api/v1/evaluations/{request_id}/events` | `200`，返回 `text/event-stream` |
| POST | `/api/v1/evaluations/{request_id}/cancel` | `202` 已发出取消信号，`200` 已是终态 |
| POST | `/api/v1/evaluations:sync` | `200`，直接返回 `EvaluationResult`，仅供调试 |

### 提交与重试

以下命令在同一 Bash 会话运行，需要 `curl`、`jq` 和已设置的 `MAS_API_AUTH_TOKEN`。示例依赖默认量规 `experiment` 中的 `D1`。在真实服务提交有效评价会产生模型调用费用。

```bash
base="${MAS_BASE_URL:-http://127.0.0.1:8000}"
auth="Authorization: Bearer ${MAS_API_AUTH_TOKEN:?请先设置服务令牌}"
curl -fsS "$base/healthz" | jq '{status, default_rubric_id, active_jobs}'

cat > request.json <<'JSON'
{
  "schema_version": 3,
  "request_id": "req-phylab-demo-001",
  "subject_id": "student-test-001",
  "dims": ["D1"],
  "package": {
    "package_id": "phylab/demo/snapshot-001",
    "units": [
      {"id": 0, "type": "analysis_job", "source_ref": "analysis_job:demo",
       "markdown": "选用非线性拟合，检查了残差分布，并对比不同初值下的结果。"}
    ]
  }
}
JSON

handle=$(curl -fsS -H "$auth" -H 'Content-Type: application/json' \
  --data-binary @request.json "$base/api/v1/evaluations?timeout_seconds=120") || exit 1
echo "$handle" | jq .
poll_url=$(jq -er .poll_url <<<"$handle")
events_url=$(jq -er .events_url <<<"$handle")
cancel_url=$(jq -er .cancel_url <<<"$handle")
```

首次提交的响应形如下面的句柄。三个链接是相对服务地址的路径，直接使用返回值，可避免自行拼接特殊字符产生的路径错误。

```json
{
  "request_id": "req-phylab-demo-001",
  "subject_id": "student-test-001",
  "package_id": "phylab/demo/snapshot-001",
  "status": "queued",
  "created_at": "2026-12-13T08:30:00Z",
  "poll_url": "/api/v1/evaluations/req-phylab-demo-001",
  "events_url": "/api/v1/evaluations/req-phylab-demo-001/events",
  "cancel_url": "/api/v1/evaluations/req-phylab-demo-001/cancel"
}
```

- 建议提交前生成并保存全局唯一的 `request_id`（如 UUID）。网络中断后用原 ID 和原请求体重发。任务仍在时，规范化后相同的请求返回原句柄和当前状态，不重复计费。相同 ID 对应不同有效正文会返回 `409`。省略 ID 时每次生成新任务。
- 两个提交端点都接受查询参数 `timeout_seconds`，单位秒，默认 `300`，必须大于零且不超过服务上限（默认 `600`）。它不属于请求体，重发时修改它不会延长已有任务的截止时间。
- **任务只保存在服务进程中。** 默认最多保留最近完成的 500 个任务，完成后 3600 秒过期，重启即丢失。过期、淘汰或重启后，重发同一 ID 可能再次调用模型。平台需保存请求快照、任务状态和终态结果。

### 订阅进度并取回结果

可选的 SSE 订阅会在 `done` 后关闭。跳过订阅可直接轮询。中途断开连接不会取消评价。

```bash
curl -fsSN -H "$auth" -H 'Accept: text/event-stream' "$base$events_url"
```

| 事件 | JSON 数据 |
|---|---|
| `dim_start` | `dim_id` |
| `stage_start`、`stage_end`、`stage_error` | `dim_id`、`stage`、`point_id`、`rater`、`tokens`、`ms`、`error`。不同观测点和评委可交错 |
| `dim_end` | `dim_id`、`status`、`score`、`failed_points_count` |
| `done` | `request_id`、`status`，以及 `summary` 或 `error`。完整结果从 `poll_url` 获取 |

每帧由 `event:` 行、JSON 格式的 `data:` 行和空行组成。空闲 15 秒发送 `: keepalive` 注释。运行中订阅可回放最近 256 条事件，终态订阅只收到一条 `done`。慢连接可能丢失中间事件，重连也可能收到重复事件。请以轮询结果为准。

```bash
while true; do
  state=$(curl -fsS -H "$auth" "$base$poll_url") || exit 1
  status=$(jq -er .status <<<"$state") || exit 1
  jq '{status, progress}' <<<"$state"
  case "$status" in
    queued|running) sleep 2 ;;
    completed|partial|failed)
      jq -e .result <<<"$state" > result.json
      jq '{status, summary, score: .dims.D1.score, failures: .dims.D1.failed_points}' result.json
      break ;;
    cancelled|timeout|error) jq .error <<<"$state" >&2; break ;;
    *) echo "无法识别的任务状态 $status" >&2; exit 1 ;;
  esac
done
```

轮询响应带三层标识和 UTC 时间 `created_at`、`started_at`、`finished_at`，尚未发生的时间为 `null`。`progress` 包含目标数 `total_dims`、已结束数 `completed_dims`、当前指标 `current_dim` 和已结束的模型调用数 `completed_stages`（含失败）。结果中 `summary.completed_dims` 只计完全成功的指标。

| 任务状态 | `result` | `error` | 平台处理 |
|---|---|---|---|
| `queued`、`running` | `null` | `null` | 继续等待 |
| `completed` | 完整评价结果 | `null` | 保存并按权限展示 |
| `partial` | 含部分失败的结果 | `null` | 保存有效分数，标注失败点或缺失的反馈 |
| `failed` | 全部指标失败的结果 | `null` | 检查 `failed_points`，不得将空分计作零分 |
| `cancelled`、`timeout`、`error` | `null` | 错误对象 | 记录 `error.code`，按第 5 节处理 |

### 主动取消和同步调试

在任务仍运行时可单独执行取消命令。请求体及 `reason` 均可省略。取消在引擎检查点生效，已经发出的模型请求可能继续执行。响应只含三层标识、状态和创建时间，收到 `202` 后继续轮询到终态。再次取消终态任务不会改写结果。

```bash
curl -fsS -H "$auth" -H 'Content-Type: application/json' \
  -d '{"reason":"用户停止本次评价"}' "$base$cancel_url"
```

同步调试与异步任务共用并发上限。**每次调用同步接口都会独立执行，不复用异步任务，也不生成可轮询的句柄。** 客户端和网关的等待时间须覆盖引擎截止时间。建议生产调用使用异步入口。

```bash
curl -fsS -H "$auth" -H 'Content-Type: application/json' \
  --data-binary @request.json "$base/api/v1/evaluations:sync?timeout_seconds=120"
```

## 2. 入参契约（`EvaluationRequest`）

两个入口都发送 `Content-Type: application/json`，顶层禁止未声明字段（`extra="forbid"`）。三层标识用于请求对账、被评对象关联和证据定位。

| 字段 | 归属 | 是否必填 | 说明与示例 |
|---|---|---|---|
| `request_id` | 本次请求 | 可选（缺省自动生成） | 本次调用/异步任务的唯一追踪与幂等主键，如 `"req-20261213-001"` |
| `subject_id` | 被评对象 | **必填** | 业务侧被评主体 ID（如学生 ID `"student-001"` 或小组 ID） |
| `package.package_id` | 本次数据快照 | **必填** | 与本批 `unit_ids` 强绑定的快照 ID，如 `"phylab/student-001/2026-12-09"` |

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `schema_version` | `int` | 否（默认 `3`） | 契约版本号 |
| `request_id` | `string` | 否（自动生成） | 非空字符串，用于链路追踪与回参对账 |
| `subject_id` | `string` | **是** | 非空字符串，被评对象标识（例如学生 ID） |
| `package` | `DataPackage` | **是** | 标准化证据数据包，见第 3 节 |
| `rubric` | `Rubric \| null` | 否（默认 `null`） | 省略时使用引擎自带默认量规；传入时以调用方量规为准 |
| `guidance` | `Guidance` | 否（默认空） | 本轮评阅指引（`overall` + `by_dim`），只进入 `select` 与 `extract` 阶段帮助定位材料，不影响判档尺度 |
| `dims` | `list[string] \| null` | 否（默认 `null`） | 指定要评价的二级指标原文 ID（区分大小写，如 `["A3", "C3", "D1", "F2"]`）；为 `null` 时评价量规内全部二级指标 |

### 量规默认与覆盖规则
- **日常对接（推荐）**：直接省略 `rubric`，使用引擎托管的默认量规；如需只评部分可观测指标（例如尚未提交实验报告的纯过程数据阶段），通过 `dims` 指定子集即可。
- **自定义量规**：传入完整三层量规对象（`scale` + `domains → dims → points/descriptors`）；正式 Schema 使用显式 `points`，同一指标下权重须为正且和为 `1.0`。每个观测点的 `descriptors` 必须覆盖从 `scale.min` 到 `scale.max` 的所有整数档。引擎还支持直接在 `dim` 上写 `descriptors` 的简写，使用 JSON Schema 校验的客户端请使用显式写法。
- `dims` 建议传非空、无重复的 ID 数组。省略或设为 `null` 时评全部，空数组会得到没有指标的结果。HTTP 的 `guidance` 默认为空，平台需要的指引应在请求中显式提供。

### 输入准入上限（超限零调用直接拒绝）
引擎不做静默截断，进入模型调用前会校验数据包：
- `package.units` 不能为空；
- 单元数不得超过服务端 `runtime.max_units`（默认 `2000`）；
- 整包估算 token 数不得超过服务端 `runtime.context_budget_tokens`（默认 `48000`）。

超限时直接返回 `INPUT_REJECTED` 错误码，不消耗模型费用。HTTP 层另有请求体字节限制（默认 2 MiB），包括量规、指引和元数据。

---

## 3. 数据包（`DataPackage`）打包规范

`DataPackage` 由 `package_id`、`units`（证据单元列表）与 `provenance`（可选溯源信息，默认空对象，不进入结果）组成。

### `Unit` 字段说明

| 字段 | 类型 | 必填 | 引擎是否喂给模型 | 说明 |
|---|---|---|---|---|
| `id` | `int` | **是** | 是 | 包内全局唯一整数编号；回参的 `unit_ids` 唯一锚定于此 |
| `type` | `string` | **是** | 是 | 片段类型原值，如 `"knowledge_progress"`、`"dataset_record"`、`"analysis_job"`、`"chat_turn"`、`"report_text"` |
| `markdown` | `string` | **是** | 是 | 给评委阅读的 Markdown 正文 |
| `source_file` | `string \| null` | 否 | 否 | 文档类来源的文件名（PDF/Word 解析场景使用） |
| `page` | `int \| null` | 否 | 否 | 文档类来源的页码，0 起 |
| `source_ref` | `string \| null` | 否 | 否 | 业务库原生记录定位键，如 `"analysis_job:job_dae65cdc94"` |
| `metadata` | `object` | 否 | 否 | 任意定位、时间戳、表名等扩展信息，引擎不解读，供调用方反查 |

### 打包建议

1. **必须隔离 AI 助教/对话助手的回复，防止污染评分**
   - `score` 使用所选证据全文，`adjudicate` 可看到完整数据包正文和评委的证据与理由，两个阶段都不接收 `guidance`。如果把 AI 助教的长篇物理分析原样放进 `chat_turn`，评委极易把 AI 的能力误判成学生本人的高分表现。
   - **要求**：对话打包时只把学生本人的提问/发言作为主体；AI 助教回复要么省略，要么压缩为一句话背景并明确标注 `【AI 助教回复摘要（仅作上下文，非学生本人作答，不可作为学生能力证据）】`。
2. **重复操作记录必须去重或折叠，同时保留真实缺失项**
   - 同一份 CSV 多次重复上传、同一套参数多次重复点击拟合，应合并为一条 `Unit` 并标注重复次数（例如“重复运行 7 次”），不要把 7 份几乎相同的 JSON 原样塞入。
   - 缺失项（如 `description` 为空、未勾选课内方程比对、`experiment_reports=0`）请如实写明，不要替学生补全或省略。
3. **正文用高密度短 Markdown，首行必须亮出核心摘要**
   - `select` 阶段只读取每个 `Unit` 的**前 400 UTF-8 字节**（约 130 个汉字）做初筛。**切忌直接 `json.dumps` 原始对象**，否则前 400 字节全是 ID 和键名，核心结论被截断会导致漏选。
   - 建议每条 `Unit` 的第一行写 `### [类别] 核心事实与关键指标`，再在下面用简明条目展开细节。
4. **不要把学生真实姓名、学号等 PII 写入 `markdown`**
   - 身份关联通过顶层 `subject_id` 与 `package_id` 完成，避免姓名偏差与隐私外泄。

### 标准打包样例（多源实验平台过程数据）

```json
{
  "schema_version": 3,
  "request_id": "req-20261213-001",
  "subject_id": "student-test-001",
  "dims": ["A3", "C3", "D1", "F2"],
  "guidance": {
    "overall": "本批次数据来自磁学物理实验平台过程记录，学生尚未提交实验报告。"
  },
  "package": {
    "package_id": "phylab/student-test-001/2026-12-09",
    "units": [
      {
        "id": 0,
        "type": "knowledge_progress",
        "source_ref": "missions:summary",
        "markdown": "### [磁学知识图谱进度] 已点亮 10/37 个知识节点（覆盖磁场、自旋散射、GMR 完整链路及 TMR 入门）\n\n- 已完成（100%）：root、magnetic_field、spin_scattering、spin_valve、gmr_effect、gmr_disk、gmr 等 9 个节点。\n- 进度较低：tmr（8%）；其余 27 个节点（霍尔、AMR、MRAM 等）暂未触发。"
      },
      {
        "id": 1,
        "type": "dataset_record",
        "source_ref": "dataset:data_068df91cc6",
        "markdown": "### [实验数据集] 上传 TMR 数据 `tmr1012.csv`（21 行，列：Im、Uout_inc、Uout_dec；重复上传 5 次，未填写数据说明）\n\n- 全部 5 次上传均无 `description` 说明，当前未提交实验报告（`experiment_reports=0`）。",
        "metadata": { "dataset_id": "data_068df91cc6", "collapsed_count": 5 }
      },
      {
        "id": 2,
        "type": "analysis_job",
        "source_ref": "analysis_job:job_dae65cdc94",
        "markdown": "### [TMR 拟合与符号回归 #1] 使用 `tmr_tanh_response` 拟合（R²=0.999992）并运行 PySR（同类配置运行 7 次，未选课内方程比对）\n\n- 拟合方程：`Uout_inc = 66.76 + 1485.33 * tanh((Im - 20.98) / 578.29)`，RMSE=1.270，MAE=1.071。\n- PySR 候选：多次得到 `coth(x)-1/x` 类方程，1 次得到三次/二次多项式；未见学生对模型差异或过拟合的讨论。",
        "metadata": { "latest_job_id": "job_dae65cdc94", "collapsed_count": 7 }
      },
      {
        "id": 3,
        "type": "chat_turn",
        "source_ref": "chat_history:turn_1",
        "markdown": "### [平台 Agent 交互记录（共 1 轮）] 学生发起 1 次笼统分析请求，无追问或自主分析\n\n- **【学生提问】**：“这是 TMR 实验。请根据本次数据和拟合方程，分析变化趋势、拟合质量及方程反映的物理含义。”\n- **【AI 助教回复摘要（仅作上下文，非学生本人作答，不可作为学生能力证据）】**：AI 助教解释了饱和响应、弱磁滞与参数物理含义；学生未作进一步评价或追问。"
      }
    ],
    "provenance": { "source_system": "phylab", "exported_at": "2026-12-09T06:40:45Z" }
  }
}
```

---

## 4. 出参契约（`EvaluationResult`）

[下载完整结果示例](examples/evaluation_result.json)。这是第 1 节请求通过 HTTP 实际返回的 `result`，使用本地脚本化模型生成，仅供解析和字段映射测试。分数、理由、反馈和成本数据不代表真实模型表现。

### 顶层结构

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | `int` | 固定为 `3` |
| `request_id` / `subject_id` / `package_id` | `string` | 与入参一一对应的三层标识 |
| `rubric_id` | `string` | 实际生效的量规 ID（省略入参 `rubric` 时为默认量规 ID） |
| `status` | `"completed" \| "partial" \| "failed"` | 整次请求状态；出现任意失败观测点或反馈错误时为 `partial`，全部失败为 `failed` |
| `scale` | `Scale` | 量表定义（`min` / `max` / `levels`），供前端直接换算雷达图刻度，无需反查量规 |
| `dims` | `dict[dim_id, DimResult]` | 按二级指标原文 ID 索引的评价结果 |
| `summary` | `EvaluationSummary` | 请求级统计（`total_dims` / `completed_dims` / `partial_dims` / `failed_dims` / `total_tokens` / `total_ms`） |
| `meta` | `EvaluationMeta` | 全请求共享的可追溯元数据（`engine_version`、`configs_fingerprint`、`models`、`prompt_fingerprints`） |

### 二级指标与观测点（`DimResult` & `PointResult`）

每个 `dims[dim_id]` 自带 `dim_name`、`domain_id`、`domain_name`、`status`、`score`（二级指标加权分；全部观测点失败时为 `null`，与「得 0 分」严格区分）、`failed_points`、`fingerprints`（`rubric` / `score` / `guidance`）、`audit` 与 `trace`。

`dims[dim_id].points[point_id]` 一站汇总单个观测点的全部决策数据：

| 字段 | 类型 | 说明 |
|---|---|---|
| `point_id` / `point_name` / `weight` / `implicit` | 基础元数据 | `implicit=true` 表示该二级指标未拆观测点、直接整体评分 |
| `score` | `int` | 量表整数档位分 |
| `source` | `"consensus" \| "adjudicated"` | 未触发仲裁或经第三评委仲裁 |
| `agreement` | `"identical" \| "within_threshold" \| "disagreed"` | 细分一致性：完全同分 / 分差在阈值内未仲裁（取评委一）/ 分歧触发仲裁 |
| `unit_ids` | `list[int]` | 证据锚点编号列表；**数据包确无相关证据时允许为空 `[]`**（见 ADR-0009） |
| `rationale` | `string` | 最终定分理由（面向教师复核或下游汇总） |
| `feedback` | `string` | 面向学生的改进建议；反馈生成失败时为空串 `""` |
| `feedback_error` | `string \| null` | 反馈生成失败时的脱敏提示；此时 `score` 与 `unit_ids` 依然保留 |

### 分数、审计与耗时

- 部分观测点失败时，指标分按成功点的权重重新归一化。全部失败时 `points` 为空且 `score` 为 `null`。反馈生成失败的观测点仍参与计分。
- `dims[dim_id].audit.rater_chains[*].score` 是嵌套的 `PointScore`，包含 `score`、`supporting_unit_ids`、`rationale`、`confidence`。观测点最终分取 `points[point_id].score`。离线文件中的评委链字段布局不同。
- `summary.total_ms` 汇总阶段调用耗时，并发调用的时间会累加。任务实际历时用 `finished_at - started_at` 计算。
- `source_ref`、`metadata`、`provenance` 和单元正文不会作为数据包随结果返回。请在平台保存 `package_id` 对应的原始快照。

### 消费与权限建议

- **渲染雷达图**：按二级指标画图直接取 `dims[*].score` 与 `dim_name`；若需画一级域（A–F）雷达图，可按 `domain_id` 分组聚合，刻度上下限直接读顶层 `scale`。
- **证据溯源跳转**：调用方后端用 `package_id` 找回当时打包的 `units`，再凭 `unit_ids` 反查 `source_ref` / `metadata`（如跳转对应拟合任务或 PDF 页码）。
- **学生端脱敏**：调用方后端应将完整 `EvaluationResult` 入库供教师复核与审计；**下发给学生前端时建议裁剪每个 dim 下的 `audit` 与 `trace` 字段**。
- **缓存与人工改判失效判断**：
  - 比较 `fingerprints.rubric`：变化说明评分标准已改，建议重跑；
  - `fingerprints.score` 只覆盖分数和来源。证据、理由或反馈仍可能变化，平台应按审核范围判断是否需要再次确认。

## 5. 错误和重试策略

提交时先校验输入。非 2xx 响应包含统一错误对象，无法识别请求时 `request_id` 可为 `null`。调用方按 `code` 分支，提示文字仅供排查。

```json
{
  "error": {
    "code": "INPUT_REJECTED",
    "message": "数据包 'phylab/demo/snapshot-001' 没有任何证据单元（units 为空）。",
    "request_id": "req-phylab-demo-001"
  }
}
```

| HTTP | `error.code` | 含义和建议 |
|---|---|---|
| 400 | `INPUT_REJECTED` | 空包、单元超限或估算 token 超预算。整理数据包后重提 |
| 400 | `CONFIG_INVALID` | 如 `dims` 引用了量规外的指标，修正 ID |
| 401 | `UNAUTHORIZED` | 检查服务令牌和 Bearer 请求头 |
| 404 | `JOB_NOT_FOUND` | 查无任务。核对链接、保留期及服务重启情况，先查平台已有结果 |
| 409 | `REQUEST_ID_CONFLICT` | 同一 ID 绑定了不同正文。核对重试内容，新评价使用新 ID |
| 413 | `PAYLOAD_TOO_LARGE` | 请求体超过字节上限，缩减数据或协调服务配置 |
| 422 | `VALIDATION_ERROR` | JSON、必填字段、顶层多余字段、量规结构或超时参数不合法。检查提示中的字段位置 |
| 429 | `TOO_MANY_REQUESTS` | 服务满载，按 `Retry-After` 秒数等待，再用相同请求重试 |
| 409 / 504 | `CANCELLED` / `DEADLINE_EXCEEDED` | 同步执行取消或超时。确认是否需要重新执行 |
| 500 | `ENGINE_CONFIG_INVALID` / `ADJUDICATION_ERROR` | 如服务未装载默认量规且请求未传量规，或分歧需要仲裁而缺少仲裁者。联系服务管理员 |
| 500 | `STRUCTURED_OUTPUT_INVALID` / `EVIDENCE_OUT_OF_BOUNDS` / `EVALUATION_ERROR` / `INTERNAL_ERROR` | 请求级执行异常。保留请求标识和错误码，排查后再决定是否重试 |

异步任务已受理后，轮询成功一律返回 `200`，包括任务超时、取消和执行异常。此时根据 `status` 与 `error.code` 判断。已进入终态的任务需要重新评价时，使用新的 `request_id`。单点异常通常体现在 `result.dims[*].failed_points` 或 `points[*].feedback_error`，不会变成 HTTP 错误。
