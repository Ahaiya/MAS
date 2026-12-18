# 领域术语

本文件只放术语和标识符的对应关系。设计决策见 [docs/adr/](docs/adr/)。

## 量规结构

一个任务绑定一份量规，量规分三层，结构见 [ADR-0008](docs/adr/0008-rubric-structure.md)。

| 层级 | 英文名 | 节点字段 | 引用写法 | id 示例 | 定义 |
|---|---|---|---|---|---|
| 量规 | `rubric` | `id`、`name`、`scale`、`domains` | `rubric_id` | `experiment` | 一个任务的完整评分标准 |
| 一级指标 | `domain` | `id`、`name`、`dims` | `domain_id` | `A` | 能力域，只用于分组，不直接评分 |
| 二级指标 | `dim` | `id`、`name`、`description`，以及 `points` 或 `descriptors` 二选一 | `dim_id` | `A1` | 评价和产物的组织单位；引擎汇总分数只算到这一层 |
| 观测点 | `point` | `id`、`name`、`weight`、`descriptors` | `point_id` | `A1-1` | 最小评价粒度，每个观测点有唯一的最终分 |

- 节点自身的字段叫 `id`、`name`；在别处引用某个节点时，写成 `<层名>_id`。
- id 按量规原文书写，区分大小写。层级关系由树结构表达，不靠解析 id 字符串推断。
- `dim` 没有写 `points` 时，加载器会为它生成一个隐含观测点：`id`、`name`、`descriptors` 都取自该 `dim`，`weight` 为 `1`，并标记 `implicit: true`。

## 术语表

| 术语 | 标识符 | 定义 |
|---|---|---|
| 量表 | `scale`（`min` / `max` / `levels`） | 分数的取值范围和每一档的名称（如 4 = 优秀），整份量规共用一个 |
| 档位描述 | `descriptors` | 观测点（或没有观测点的 dim）在每一档上应该达到的样子 |
| 权重 | `weight` | 观测点在所属 dim 汇总分里的份量；同一个 dim 下的权重之和为 1 |
| dim 说明 | `description` | 二级指标的完整解释，只在 select 和 extract 阶段使用，见 [ADR-0004](docs/adr/0004-guidance-scope.md) |
| dim 分 | `dim_score` | 该 dim 下各观测点最终分按权重算出的加权平均；domain 分和总分由显示端自行计算 |
| 任务 | `task` | 一个评价场景，绑定一份量规和一份可选的评阅指引，在调用时指定 |
| 请求标识 | `request_id` | 单次 API 评价请求/异步任务的唯一追踪与幂等主键，入参可选、出参原样回传 |
| 被评对象 | `subject_id` | 业务侧被评价的主体标识（如学生 ID 或小组 ID），入参必填、出参原样回传 |
| 提交 | `submission` | 离线 CLI 场景下一次提交的落盘目录标识（如学号） |
| 单元 | `Unit` | 最小可引用片段：支持文档版面块（可选 `source_file` / `page`）与多源过程记录（可选 `source_ref` / `metadata`），带包内唯一整数编号 `id` |
| 数据包 | `DataPackage` | 引擎的输入：一次数据快照的全部单元（`package_id` 与 `unit_ids` 绑定），加上透传溯源信息 `provenance` |
| 编号锚点 | `unit_ids` | 证据的唯一表达方式，见 [ADR-0002](docs/adr/0002-unit-id-evidence.md) |
| 评委 | `rater_1` / `rater_2` | 独立完成「选段 → 取证 → 评分」的评价链路 |
| 评委链 | `RaterChainResult` | 一位评委对一个观测点的完整结果：选中的单元、证据、分数和理由 |
| 仲裁者 | `rater_3` | 双链分歧时介入，看不到双方分数（[ADR-0003](docs/adr/0003-independent-raters.md)）；单链失败且开启 `single_rater_fallback` 时也由其补位复核（[ADR-0013](docs/adr/0013-explicit-resilience-fallback.md)）；确无相关证据时可返回空证据列表（[ADR-0009](docs/adr/0009-adjudication-empty-evidence.md)） |
| 一致性 | `agreement` | 双评委一致性分类：`identical`（状态及分数相同）、`disagreed`（双链分歧或单链补位经 `rater_3` 复核） |
| 最终决策 | `FinalDecision` | 一个观测点的最终分；`source` 为 `consensus`（双链一致）或 `adjudicated`（经 `rater_3` 仲裁或补位复核） |
| 评阅指引 | `guidance` | 教师写给评委的本轮提示，见 [ADR-0004](docs/adr/0004-guidance-scope.md) |
| 角色 | `rater_1` / `rater_2` / `rater_3` / `feedback` / `overall_feedback` | 引擎中需要调用模型的岗位 |
| provider | `providers.<角色>`（代码里是 `ProviderEntry`） | 一个角色到一个模型端点的绑定（LangChain 集成 `client`、模型名、接口地址、参数） |
| 凭证 | `api_key_env` | 属于厂商账号，按厂商命名，多个角色可以共用 |
| 运行期参数 | `runtime` | 全局并发上限（`max_workers`）、超时、网络与校验重试（`max_retries` / `validation_retries`）、单链补位开关（`single_rater_fallback`）、初筛阈值（`select_skip_tokens` / `select_preview_bytes`）与准入预算（`context_budget_tokens` / `output_reserve_tokens` / `max_units`） |
| 指纹 | `*_fingerprint` | 用于判断量规、分数、指引、提示词与运行配置是否发生变化，见 [ADR-0005](docs/adr/0005-fingerprints.md) |
| 证据状态 | `assessment_status` | `scored` 表示当前材料足以判档；`insufficient_evidence` 表示暂缺充分证据，分数为空 |
| 证据覆盖率 | `evidence_coverage` | 可评分观测点的权重占本指标全部权重的比例 |
| 整体反馈 | `overall_feedback` | 整次评价中已观察到的活动、能力、改进方向、缺口和下一步活动 |
