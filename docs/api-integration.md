# MAS 评价引擎 API 对接与数据打包规范

本文档面向接入 MAS 评价引擎的业务方后端研发（如实验教学平台），约定标准入参、数据包打包规范、出参消费方式与错误码处理。

正式机器校验 Schema（Draft 2020-12，`schema_version: 3`）：
- 入参：[evaluation_request.schema.json](schemas/evaluation_request.schema.json)
- 出参：[evaluation_result.schema.json](schemas/evaluation_result.schema.json)

---

## 1. 定位与对接方式

MAS 是无状态的量规化评价引擎：接收「数据包 +（可选）量规 +（可选）评阅指引」，内部执行双评委独立取证评分（`select → extract → score`）、分歧仲裁（`adjudicate`）与反馈生成（`feedback`），返回结构化分数、证据编号 `unit_ids`、定分理由与反馈。

- **不绑定业务库表**：MAS 不直接读取业务方数据库，也不接收平台原生表结构；调用方需将学生作品或过程记录组装为标准 `DataPackage`。
- **三层主键标识**（入参传入，出参原样回传，避免同一学生多次评价撞车）：

| 字段 | 归属 | 是否必填 | 说明与示例 |
|---|---|---|---|
| `request_id` | 本次请求 | 可选（缺省自动生成） | 本次调用/异步任务的唯一追踪与幂等主键，如 `"req-20261213-001"` |
| `subject_id` | 被评对象 | **必填** | 业务侧被评主体 ID（如学生 ID `"student-001"` 或小组 ID） |
| `package.package_id` | 本次数据快照 | **必填** | 与本批 `unit_ids` 强绑定的快照 ID，如 `"phylab/student-001/2026-12-09"` |

- **耗时与调用形态提示**：单个二级指标（3～4 个观测点）约需 4～6 轮串行 LLM 调用；若一次评价 7 个二级指标，端到端耗时通常在数十秒级，**接入 HTTP 网关时建议采用异步任务提交 + 轮询或 SSE 进度推送**，不要用短超时同步接口干等。

---

## 2. 入参契约（`EvaluationRequest`）

顶层禁止未声明字段（`extra="forbid"`）。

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
- **自定义量规**：传入完整三层量规对象（`scale` + `domains → dims → points/descriptors`）；每个 `dim` 必须在 `points` 和 `descriptors` 之间二选一，观测点权重须为正且和为 `1.0`。

### 输入准入上限（超限零调用直接拒绝）
引擎不做静默截断，进入模型调用前会校验数据包：
- `package.units` 不能为空；
- 单元数不得超过服务端 `runtime.max_units`（默认 `2000`）；
- 整包估算 token 数不得超过服务端 `runtime.context_budget_tokens`（默认 `48000`）。

超限时直接返回 `INPUT_REJECTED` 错误码，不消耗模型费用。

---

## 3. 数据包（`DataPackage`）打包规范与铁律

`DataPackage` 由 `package_id`、`units`（证据单元列表）与 `provenance`（调用方溯源信息，引擎透传不解读）组成。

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

### 打包铁律（直接决定评分质量）

1. **必须隔离 AI 助教/对话助手的回复，防止污染评分**
   - `score` 与 `adjudicate` 阶段只看证据单元原文，**看不到 `guidance`**。如果把 AI 助教的长篇物理分析原样放进 `chat_turn`，评委极易把 AI 的能力误判成学生本人的高分表现。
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
| `source` | `"consensus" \| "adjudicated"` | 分数来源：双评委一致或经 Rater3 仲裁 |
| `agreement` | `"identical" \| "within_threshold" \| "disagreed"` | 细分一致性：完全同分 / 分差在阈值内未仲裁（取评委一）/ 分歧触发仲裁 |
| `unit_ids` | `list[int]` | 证据锚点编号列表；**数据包确无相关证据时允许为空 `[]`**（见 ADR-0009） |
| `rationale` | `string` | 最终定分理由（面向教师复核或下游汇总） |
| `feedback` | `string` | 面向学生的改进建议；反馈生成失败时为空串 `""` |
| `feedback_error` | `string \| null` | 反馈生成失败时的错因；此时 `score` 与 `unit_ids` 依然保留 |

### 消费与权限建议

- **渲染雷达图**：按二级指标画图直接取 `dims[*].score` 与 `dim_name`；若需画一级域（A–F）雷达图，可按 `domain_id` 分组聚合，刻度上下限直接读顶层 `scale`。
- **证据溯源跳转**：调用方后端用 `package_id` 找回当时打包的 `units`，再凭 `unit_ids` 反查 `source_ref` / `metadata`（如跳转对应拟合任务或 PDF 页码）。
- **学生端脱敏**：调用方后端应将完整 `EvaluationResult` 入库供教师复核与审计；**下发给学生前端时建议裁剪每个 dim 下的 `audit` 与 `trace` 字段**。
- **缓存与人工改判失效判断**：
  - 比较 `fingerprints.rubric`：变化说明评分标准已改，建议重跑；
  - 比较 `fingerprints.score`：重跑后不变说明分数和来源未变，教师此前挂的审核确认继续有效。

### 精简响应样例

```json
{
  "schema_version": 3,
  "request_id": "req-20261213-001",
  "subject_id": "student-test-001",
  "package_id": "phylab/student-test-001/2026-12-09",
  "rubric_id": "experiment",
  "status": "completed",
  "scale": { "min": 1, "max": 4, "levels": { "4": "优秀", "3": "良好", "2": "合格", "1": "待改进" } },
  "dims": {
    "D1": {
      "dim_id": "D1",
      "dim_name": "工具的评估、选择、运用和优化",
      "domain_id": "D",
      "domain_name": "技术使用与掌控能力",
      "status": "completed",
      "score": 2.1,
      "points": {
        "D1-2": {
          "point_id": "D1-2",
          "point_name": "工具运用的熟练度与优化能力",
          "weight": 0.4,
          "implicit": false,
          "score": 3,
          "source": "consensus",
          "agreement": "identical",
          "unit_ids": [2],
          "rationale": "成功完成 tanh 拟合与 PySR 符号回归，但未展示参数优化策略。",
          "feedback": "你已能熟练完成模型拟合与符号回归，建议进一步对比不同模型残差并记录参数调优思路。",
          "feedback_error": null
        }
      },
      "failed_points": [],
      "fingerprints": { "rubric": "e4cf1ab8c396b0ef", "score": "a1b2c3d4e5f60718", "guidance": "87da7414f8f081d5" },
      "audit": { "adjudicated_points": [], "rater_chains": [] },
      "trace": { "run_id": "run-a1b2c3d4e5f6", "total_tokens": 2150, "total_ms": 4320.5, "guidance": "...", "stage_traces": [] }
    }
  },
  "summary": { "total_dims": 1, "completed_dims": 1, "partial_dims": 0, "failed_dims": 0, "total_tokens": 2150, "total_ms": 4320.5 },
  "meta": {
    "engine_version": "0.0.1",
    "configs_fingerprint": "2526b24da7493520",
    "models": { "rater_1": "deepseek-chat", "rater_2": "qwen-plus", "rater_3": "deepseek-chat", "feedback": "deepseek-chat" },
    "prompt_fingerprints": { "select": "...", "extraction": "...", "scoring": "...", "adjudication": "...", "feedback": "..." }
  }
}
```

---

## 5. 错误码表（`ErrorCode`）

请求级异常均继承 `MasError` 并携带稳定 `code`（单个观测点的模型/校验错误会被隔离进 `failed_points` 或 `feedback_error`，不会抛顶层异常）：

| 错误码 | 触发场景 | 建议调用方处理方式 |
|---|---|---|
| `INPUT_REJECTED` | `units` 为空、单元数超过 `max_units` 或估算 token 超过 `context_budget_tokens` | **勿重试**；检查去重折叠逻辑或提示用户先补充学习数据 |
| `CONFIG_INVALID` | 传入的 `dims` 不在量规中，或自定义 `rubric` / `guidance` 校验失败 | **勿重试**；修正请求参数中的 `dims` 或量规结构 |
| `ENGINE_CONFIG_INVALID` | 请求未传 `rubric` 且服务端未配置默认量规，或服务端模型/密钥配置错误 | 告警运维检查 MAS 服务端配置 |
| `ADJUDICATION_ERROR` | 触发仲裁但服务端未配置 `rater_3` 模型或仲裁模板 | 告警运维补齐 `rater_3` 配置 |
| `CANCELLED` | 调用方主动触发 `CancelToken` 取消本次评价 | 按业务取消态记录，不计为故障 |
| `DEADLINE_EXCEEDED` | 超过调用方设置的整体截止时间 `timeout_seconds` | 可按需重试，或拆小单次请求的 `dims` 范围 |
| `STRUCTURED_OUTPUT_INVALID` / `EVIDENCE_OUT_OF_BOUNDS` / `EVALUATION_ERROR` | 内部结构化输出解析或越界校验异常（通常在观测点层被隔离，极少直接冒泡） | 记录日志；单点失败见 `dims[*].failed_points` |
