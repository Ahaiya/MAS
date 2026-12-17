# v4 数据契约

[升级方案](README.md) · [Prompt 输入与输出](prompts.md) · [打包规范](phylab.md) · [实施计划](../plans/mas-v4.md)

本文定义已实现的 v4 边界。冻结的 Pydantic 模型导出 Draft 2020-12 [Schema](../schemas/)，跨字段与跨阶段约束由模型和引擎校验。以下示例均为合成数据。

## 1. 版本和传输

| 边界 | v3 基线 | v4 当前 |
|---|---|---|
| 进程 | `EvaluationRequest` / `EvaluationResult`，默认 3 | 原位升级 `EvaluationRequest` / `EvaluationResult`，`run`、`arun` 只使用 v4 |
| HTTP | `/api/v1`，正文仅接受实际实现的版本 | 保留 `/api/v1`，完成升级后正文强制整数 4 |
| Schema | `docs/schemas/*.schema.json` | 原位更新 `docs/schemas/evaluation_{request,result}.schema.json`，`$id` 用 `mas://schemas/v4/…` |
| 离线 | 逐指标三文件的 `schema_version=2` | 新版逐指标文件使用独立的产物版本 3，请求级文件使用 API 版本 4 |

### 从 v3 迁移的字段

| v3 读写位置 | v4 对应位置及迁移动作 |
|---|---|
| `package.units[].metadata` 或混写的正文 | 可核验的贡献者、事件和时间提升为单元字段。明确评价学生行为时设置 `package.context.target=performance`。历史摘要不能直接推定角色 |
| `points[pid].score` 必有整数 | 先分支 `assessment_status`，再展示可空的 `score` 和 `evidence_gap`。存储列允许空值。现有 `unit_ids` 仍只表示最终引用 |
| `agreement=within_threshold` | 仅历史记录存在。v4 的差分一律仲裁，旧分数与旧来源不得重标为新版一致决定 |
| HTTP 审计链 `score.score / score.confidence` | 改读 `decision.assessment_status / decision.proposed_score`。删除自评置信度列的读取与展示逻辑 |
| 只渲染指标分、逐点 `feedback` | 同时渲染指标 `evidence_coverage` 与计数。新增请求级 `overall_feedback`。两级反馈均检查各自错误字段 |
| 仅依赖 `engine_version` 或文件名 | 先识别请求结果与逐指标产物的类型，再按各自 `schema_version` 选解码器 |

### HTTP 对接

以下路径相对 `/api/v1`。沿用[当前接入指南](../api-integration.md)的 Bearer 鉴权、任务句柄、错误外壳、限流与超时语义。服务发现仍用 `/healthz`。调用前读取目标路由的 `/schemas/request` 和 `/schemas/response`，核实 `x-schema-version=4`。目标路由不存在时停止提交。

| 动作 | 成功行为 |
|---|---|
| `POST /evaluations` | `202` 返回 `request_id/subject_id/package_id/status/created_at` 及 `poll_url/events_url/cancel_url`，`Location` 指向轮询地址 |
| `GET /evaluations/{request_id}` | `200` 返回任务状态、时间、`progress`、`result` 和 `error`。按返回链接轮询 |
| `GET /evaluations/{request_id}/events` | SSE 保留指标与阶段事件。`overall_feedback` 使用请求级阶段事件，`dim_id/point_id=null`。`done` 后取完整结果 |
| `POST /evaluations/{request_id}/cancel` | `202` 已请求取消，`200` 已结束 |
| `POST /evaluations:sync` | `200` 直接返回 `EvaluationResult`，与异步 `result` 相同，供调试 |

- 直接使用唯一的当前模型校验原始 JSON。同步、异步、进程入口同样校验。版本错配、空 `dims`、未知字段、重复编号等结构错误返回 `422 VALIDATION_ERROR`。禁止先用 v3 解析再转 v4。
- 请求体过大返回 `413 PAYLOAD_TOO_LARGE`。空包、单元数或上下文预算超限返回 `400 INPUT_REJECTED`。引用未知指标或指引键返回 `400 CONFIG_INVALID`。均须在调用模型前拒绝。
- 同一版本内 `request_id` 绑定规范化请求，重复提交复用有效句柄，内容冲突返回 `409 REQUEST_ID_CONFLICT`。任务、取消与 SSE 共用任务存储及并发上限。
- `queued → running → completed/partial/failed` 的后三者带结果。`cancelled/timeout/error` 为无结果的运行终态，返回错误详情。正在排队时也可取消或超时。所有指标结束后可能仍在生成整体反馈，不能用进度计数代替终态。

## 2. 输入 EvaluationRequest

输入与输出的结构对象默认禁止额外字段。动态字典和显式开放的 `metadata/provenance` 例外。`?` 表示允许 `null`，字段能否省略另列。标识符去除首尾空白后非空，严格整数拒绝布尔值、数字字符串及小数。正文保留原文。

| 字段 | 类型 | 必填或默认值 | 约束 |
|---|---|---|---|
| `schema_version` | `Literal[4]` | 默认 4 | 版本不做类型转换 |
| `request_id` | `str` | 省略时生成 | 生产端预生成并保存，便于重试 |
| `subject_id` | `str` | 必填 | 业务侧被评对象的匿名标识，可为作品、小组或个人 |
| `package` | `DataPackage` | 必填 | 见下表 |
| `rubric` | `Rubric?` | `null` | 省略时用服务默认量规。显式传入时整份替换 |
| `dims` | `list[str]?` | `null` | 省略或空值表示全部。显式数组非空、无重复且都存在 |
| `guidance` | `Guidance` | `{}` | `overall` 默认空串，`by_dim` 默认空字典。只影响检索与取证 |

保留[现有量规结构](../adr/0008-rubric-structure.md)。量表 `min/max` 为整数，`max > min`，`levels` 与每个 `descriptors` 覆盖连续整数区间，JSON 对象键使用十进制字符串。二级指标 ID 在量规内唯一，观测点 ID 只保证同一指标内唯一。各点权重为正、每个指标内总和为 1。隐含点先展开，再进入流水线与统计。

### DataPackage

| 字段 | 类型 | 必填或默认值 | 用途 |
|---|---|---|---|
| `package_id` | `str` | 必填 | 一个不可变材料快照。与 `Unit.id` 联合定位 |
| `units` | `list[Unit]` | 必填，至少一个 | 数组顺序定义阅读顺序。禁止按编号重新排序 |
| `context` | `PackageContext` | `{}` | 模型可见的结构化上下文，见下文 |
| `provenance` | JSON 对象 | `{}` | 导出器版本、采集范围、缺源清单等，供平台复核，模型不可见 |

`context.target` 取 `artifact`（默认，评价作品）或 `performance`（评价被评者的行为和表现）。`context.stage` 可选非空短字符串，默认 `null`，仅说明任务阶段，如“实验进行中”。不得夹带打分要求。过程包和评价学生行为的混合包须显式选择 `performance`。

`context.artifact_scope` 取 `complete/excerpt/unknown`，默认 `unknown`。`complete` 表示平台确认提交的是此次待评作品的完整内容，仅允许在 `artifact` 下声明。过程记录即使全部导出，也不能据此声称已覆盖学生的全部行为。材料来源和媒体类型不决定评价对象。

### Unit

| 字段 | 类型 | 必填或默认值 | 模型可见性 |
|---|---|---|---|
| `id` | `int` | 必填，包内唯一，允许 0 和稀疏编号 | 可见 |
| `type` | `str` | 必填，非空，接入方自定义 | 可见。引擎不维护业务枚举 |
| `markdown` | `str` | 必填，非纯空白 | 可见。Select 可使用标明截断的预览 |
| `actor` | `student/system/ai/teacher/unknown` | `unknown` | 可见。指本单元内容的贡献者或动作执行者 |
| `event_id` | `str?` | `null` | 可见。包内关联同一事件的匿名键，允许多个单元共用 |
| `occurred_at` | 带时区的 RFC 3339 时间或 `null` | `null` | 可见。未知时不推算 |
| `source_ref` | `str?` | `null` | 不可见。源记录版本与片段定位 |
| `source_file`、`page` | `str?`、非负整数或 `null` | 均为 `null` | 不可见。页码从 0 起 |
| `metadata` | JSON 对象 | `{}` | 不可见。片段偏移、折叠记录索引等 |

最小单元为 `{"id":0,"type":"text","markdown":"校门口应增加遮雨棚。"}`。缺少操作者或事件字段不影响对作品表达的评价。`unknown` 不能作为学生实施行为的证明。由平台验证归属，MAS 不从文件名、第一人称或用户 ID 猜测身份。

完整请求见[单篇文本](examples/text.request.json)、[过程记录](examples/process.request.json)和[混合材料](examples/mixed.request.json)。同一接口、同一结果结构，不需要为不同业务增设三套入口。

## 3. 从模型输出到最终决定

### 中间对象

所有模型工具参数均必填，包含可空键。拒绝额外键、非法类型、重复引用和越界编号。引用列表按原材料顺序规范化。模型仅返回编号，原文由引擎按包内索引查回。模型返回的 JSON 不携带 `request_id`、`point_id`、权重或流程状态等由程序掌握的字段，整体反馈的关联引用除外。

| 工具 | 必填字段 | 接受条件 |
|---|---|---|
| `ExcludedUnits` | `excluded_unit_ids: int[]` | 属于本次预览，截断单元不得排除。未运行 Select 时由程序置空 |
| `EvidenceUnits` | `evidence_unit_ids: int[]` | 属于按原序取补集得到的 `selected_unit_ids`，允许为空 |
| `RaterScore` / `AdjudicatedScore` | 以下五个字段 | 评委引用仅限本链提取集，仲裁引用可在整包内 |
| `PointFeedback` | `feedback: str` | 非空，单段学生反馈 |
| `OverallFeedback` | 第 5 节的五个列表 | 引用有效决定，且符合各列表限制 |

| 字段 | `scored` | `insufficient_evidence` |
|---|---|---|
| `assessment_status` | 字面量 `scored` | 字面量 `insufficient_evidence` |
| `proposed_score` | 属于当前量表的严格整数 | `null` |
| `supporting_unit_ids` | 非空，能支撑判档 | 可空数组。非空时仅指能核实部分事实的单元 |
| `rationale` | 非空，事实与判据如何对应 | 非空，说明已知范围和判断边界 |
| `evidence_gap` | `null` | 非空，具体指出还缺的材料或行为证据 |

删除 `confidence`，包括工具定义、决策、审计、API、离线文件和新快照。实验材料中的统计置信区间等原始数据保留。禁止默认赋分、截断越界分、自动丢弃非法 ID 或把解析失败包装为缺证。

`selected = units − excluded`。若无候选，跳过 Extract 并记录空提取集。若无提取项，跳过 Score，由引擎构造缺证决定，理由为“本次取证未找到可用于该观测点的材料”，缺口为“缺少能直接说明『观测点名称』的作品片段或操作记录”。两条链仍须比较。跳过、调用失败和模型主动返回空列表可通过审计与追踪区分。

### 双链合并

| 评委一、评委二 | 行为 | `source / agreement` |
|---|---|---|
| 都可评分且同分 | 形成一致决定 | `consensus / identical` |
| 都缺证 | 保留缺证与空分 | `consensus / identical` |
| 都可评分且不同分，包括相差 1 | 第三评委独立判定一次 | `adjudicated / disagreed` |
| 一方缺证，另一方可评分 | 同上，允许裁决为任一状态 | `adjudicated / disagreed` |
| 任一链或必要仲裁失败 | 进入 `failed_points`，不选另一方兜底 | 无最终决定 |

`identical` 仅指状态和分数一致。首版一致时固定取评委一的整组理由、引用和缺口，保留两链以供复核，不拼接相互矛盾的论据。仲裁成功则整体采用仲裁输出，允许引用两链都漏掉的单元和给出不同于两方的分数。仲裁失败不再重裁或求平均。取消、超时优先遵守请求生命周期。

v4 不输出 `within_threshold`。旧 `score_gap_threshold / drift_min_points` 留在 v3。v4 使用单独的分歧比较函数，状态分歧不能靠数值阈值表示。越界引用报告 `EVIDENCE_OUT_OF_BOUNDS`，工具结构或状态组合非法报告 `STRUCTURED_OUTPUT_INVALID`，缺仲裁配置报告 `ADJUDICATION_ERROR`。

## 4. 输出 EvaluationResult

参考[完整合成结果](examples/text.result.json)。除明确说明外，以下结果键必有，空值用 `null`、空数组或空对象显式表达。示例中的模型名、耗时和指纹只用于展示格式。

| 顶层字段 | 类型和语义 |
|---|---|
| `schema_version` | 整数 4 |
| `request_id/subject_id/package_id/rubric_id` | 字符串，分别关联本次调用、被评对象、材料快照和实际量规 |
| `status`、`scale` | `completed/partial/failed`，实际量表对象 |
| `dims` | `dict[dim_id, DimResult]`，每个请求指标都有条目 |
| `overall_feedback`、`overall_feedback_error` | `OverallFeedback?` 和 `str?`，独立于逐点反馈 |
| `summary` | 非负整数 `total_dims/completed_dims/partial_dims/failed_dims`、`total_points/scored_points/insufficient_evidence_points/failed_points`、`total_tokens` 与非负数 `total_ms` |
| `stage_traces` | 请求级 `StageTrace[]`，只包含跨指标阶段，当前为整体反馈 |
| `meta` | `engine_version/configs_fingerprint` 字符串，`models/prompt_fingerprints` 为角色或阶段到字符串的映射 |

### DimResult 与 PointResult

| 指标字段 | 约束 |
|---|---|
| `dim_id/dim_name/domain_id/domain_name` | 量规中的 ID 与显示名 |
| `status/score/evidence_coverage` | 运行状态、可空加权分和 `[0,1]` 权重覆盖率 |
| `scored_points/insufficient_evidence_points` | 非负整数计数 |
| `points` | `dict[point_id, PointResult]`，包括正常缺证点 |
| `failed_points` | `[{point_id,code,error}]`，含稳定错误码和脱敏说明。与 `points` 不重叠，合并后完整覆盖该指标 |
| `audit`、`trace`、`fingerprints` | 第 6 节的教师复核与追踪字段 |

`PointResult` 保留 `point_id/point_name` 两个字符串、`weight` 数值、`implicit` 布尔值和合并后的 `source/agreement`。将最终判断的 `proposed_score` 映射为 `score`，`supporting_unit_ids` 映射为 `unit_ids`，原样保留 `assessment_status/rationale/evidence_gap` 及其约束。

逐点反馈成功时 `feedback` 为非空字符串，`feedback_error=null`。失败时 `feedback=null`，`feedback_error` 为脱敏的非空错误说明，仍保留完整判断。引用一律解析到本次 `package_id`。结果不回传整包原文。

### 计分与运行状态

设 `P` 是指标的全部请求观测点，`S` 是其中最终为 `scored` 的点。权重来自请求使用的量规，计算期间不舍入。

```text
evidence_coverage = sum(weight[p] for p in S) / sum(weight[p] for p in P)
score = sum(weight[p] * score[p] for p in S) / sum(weight[p] for p in S)
当 S 为空时，score = null，evidence_coverage = 0
```

以 `D1` 为例，`D1-1` 得 3，`D1-2` 得 2，`D1-3` 缺证。覆盖率为 `(0.3 + 0.4) / 1 = 70%`，指标分为 `(0.3 × 3 + 0.4 × 2) / 0.7 ≈ 2.43`。若第三点改为技术失败，两项数值不变，状态变为 `partial`。覆盖率表示可评分权重，不能解释为正确率或模型把握程度。

| 情形 | 指标状态 | 请求状态 |
|---|---|---|
| 所有点有决定，含全部缺证，所有必要反馈成功 | `completed` | 所有指标完成且整体反馈成功则 `completed` |
| 至少一个决定，另有失败点或逐点反馈错误 | `partial` | 有任一决定且存在任一技术失败则 `partial` |
| 全部点技术失败 | `failed` | 仅当所有指标均失败时 `failed`，跳过整体反馈，两项整体字段均为 `null` |
| 仅整体反馈失败 | 保持原状 | `partial`，整体对象为 `null`，整体错误非空 |

`summary.total_points = scored_points + insufficient_evidence_points + failed_points`。请求级计数跨指标求和，`failed_points` 在汇总中为数量，在指标中为明细。请求级不额外计算总分或人为分配指标权重。

## 5. 整体反馈 OverallFeedback

一次成功调用生成以下五个必填数组。每项为 `{text: str, related_points: [{dim_id: str, point_id: str}]}`，文本非空，引用非空、去重、可解析。用组合键避免不同指标下同名点串联。原文引用沿关联点的 `unit_ids` 回溯。

| 数组 | 允许关联 | 内容 |
|---|---|---|
| `observed_activities` | 有实际引用的有效决定 | 客观活动或作品中呈现的内容，允许描述缺证点上已核实的部分 |
| `demonstrated_strengths` | 仅 `scored` | 有依据的具体能力或作品优势 |
| `areas_for_improvement` | 仅 `scored` | 材料明确暴露的可改进表现 |
| `evidence_gaps` | 仅 `insufficient_evidence` | 合并同类缺口，引用集合覆盖全部缺证点 |
| `next_steps` | 任一有效决定 | 按优先级给 1–3 项行动，包含做法和可提交产物 |

前四类无依据时可为空。不得把技术失败点列为缺口。整体反馈独立使用最终决定，即使逐点评语生成失败也可运行。只要有缺证点，至少一项下一步要关联缺证点。单次汇总输出无法通过校验时进入整体反馈错误分支。

## 6. 审计、性能与落盘

- `audit.adjudicated_points` 记录实际触发的观测点 ID，包括失败尝试。`audit.rater_chains` 是成功完成的独立链列表。每条含 `rater_id/point_id`、`selection_mode`（`all/exclude`）、`excluded_unit_ids/selected_unit_ids/evidence_unit_ids` 和嵌套 `decision`（第 3 节五字段）。`all` 表示跳过 Select。仲裁后的决定以 `points` 为准。
- `trace` 含 `run_id/total_tokens/total_ms/guidance/stage_traces`。`StageTrace` 保留 `stage/rater/point_id/llm_calls/tokens/ms`，新增 `status`（`completed/skipped/failed`）。跳过时调用数与 token 为 0。请求级阶段的 `point_id=null`。`summary.total_tokens` 合计指标与请求级消耗，`total_ms` 为实际墙钟时间，并发耗时不可相加。
- `fingerprints` 保留 `rubric/score/guidance`。按 [ADR-0005](../adr/0005-fingerprints.md) 保留量规和指引算法。新版 `score` 指纹增加版本前缀 `v4:`，按点 ID 排序，输入包括状态、可空分、来源及失败点 ID。`configs_fingerprint` 覆盖策略、模型参数、预算和 Prompt 版本，排除密钥值。Prompt 指纹覆盖两段消息模板和工具定义。
- HTTP 默认只保留进程内任务，[ADR-0010](../adr/0010-http-service.md) 的持久化边界不变。离线显式指定输出目录时，逐指标保留 `feedback.json/rater_chains.json/run_trace.json`，允许空分与反馈错误，雷达仅含可评分点。双链均用嵌套 `decision`，取消 v3 HTTP 与离线的展平差异。
- 离线在本次运行目录最后原子写入 `evaluation_result.json`，内容和进程结果一致，保存整体反馈及其成本。写入失败显式报错。旧三文件只按其原版本读取，不从旧最低分猜测缺证，也不把 v4 空分写入旧格式。
