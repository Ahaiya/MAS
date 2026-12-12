# 领域术语

本文件只放术语和标识符的对应关系。设计决策见 [docs/adr/](docs/adr/)。

## 量规结构

一个任务绑定一份量规，量规分三层，结构见 [ADR-0008](docs/adr/0008-rubric-structure.md)。

| 层级 | 英文名 | 节点字段 | 引用写法 | id 示例 | 定义 |
|---|---|---|---|---|---|
| 量规 | `rubric` | `id`、`name`、`scale`、`domains` | `rubric_id` | `engineering-competency` | 一个任务的完整评分标准 |
| 一级指标 | `domain` | `id`、`name`、`dims` | `domain_id` | `A` | 能力域，只用于分组，不直接评分 |
| 二级指标 | `dim` | `id`、`name`、`description`，以及 `points` 或 `descriptors` 二选一 | `dim_id` | `A1` | 评价和产物的组织单位；引擎汇总分数只算到这一层 |
| 观测点 | `point` | `id`、`name`、`weight`、`descriptors` | `point_id` | `A1-1` | 最小评价粒度，每个观测点有唯一的最终分 |

- 节点自身的字段叫 `id`、`name`；在别处引用某个节点时，写成 `<层名>_id`。
- id 按量规原文书写，区分大小写。层级关系由树结构表达，不靠解析 id 字符串推断。
- dim 没有写 `points` 时，加载器会为它生成一个**隐含观测点**：`id`、`name`、`descriptors` 都取自该 dim，`weight` 为 1，并标记 `implicit: true`。

## 术语表

| 术语 | 标识符 | 定义 |
|---|---|---|
| 量表 | `scale`（`min` / `max` / `levels`） | 分数的取值范围和每一档的名称（如 4 = 优秀），整份量规共用一个 |
| 档位描述 | `descriptors` | 观测点（或没有观测点的 dim）在每一档上应该达到的样子 |
| 权重 | `weight` | 观测点在所属 dim 汇总分里的份量；同一个 dim 下的权重之和为 1 |
| dim 说明 | `description` | 二级指标的完整解释，只在 select 和 extract 阶段使用，见 [ADR-0004](docs/adr/0004-guidance-scope.md) |
| dim 分 | `dim_score` | 该 dim 下各观测点最终分按权重算出的加权平均；domain 分和总分由显示端自行计算 |
| 任务 | `task` | 一个评价场景，绑定一份量规和一份可选的评阅指引，在调用时指定 |
| 提交 | `submission` | 一名学生交上来的一批材料，以学号标识 |
| 单元 | `Unit` | 最小可引用片段，对应解析服务切出的一个版面块，带全局连续编号、来源文件和页码 |
| 数据包 | `DataPackage` | 引擎的输入：一次提交的全部单元，加上溯源信息 `provenance` |
| 编号锚点 | `unit_ids` | 证据的唯一表达方式，见 [ADR-0002](docs/adr/0002-unit-id-evidence.md) |
| 评委 | `rater_1` / `rater_2` | 独立完成「选段 → 取证 → 评分」的评价链路 |
| 评委链 | `RaterChainResult` | 一位评委对一个观测点的完整结果：选中的单元、证据、分数和理由 |
| 仲裁者 | `rater_3` | 双链分歧时介入，看不到双方的分数，见 [ADR-0003](docs/adr/0003-independent-raters.md) |
| 最终决策 | `FinalDecision` | 一个观测点的最终分；`source` 为 `consensus`（未触发仲裁）或 `adjudicated`（经过仲裁） |
| 评阅指引 | `guidance` | 教师写给评委的本轮提示，见 [ADR-0004](docs/adr/0004-guidance-scope.md) |
| 角色 | `rater_1` / `rater_2` / `rater_3` / `feedback` | 引擎中需要调用模型的岗位 |
| provider | `providers.<角色>`（代码里是 `ProviderEntry`） | 一个角色到一个模型端点的绑定（LangChain 集成 `client`、模型名、接口地址、参数） |
| 凭证 | `api_key_env` | 属于厂商账号，按厂商命名，多个角色可以共用 |
| 运行期参数 | `runtime` | 并发上限、超时、重试 |
| 指纹 | `*_fingerprint` | 用于判断量规、分数、指引是否发生变化，见 [ADR-0005](docs/adr/0005-fingerprints.md) |

## 与现有代码的差异（重构中迁移）

| 现有代码 | 目标 |
|---|---|
| 每个 dim 一份 `dimension/<dim>_rubric.yaml`，各自带一份量表 | 每个任务一份 `rubric.yaml`，只有一份量表 |
| 没有 domain 节点，靠 id 首字母推断 | domain 是显式节点，必填 |
| 观测点在代码里叫 `dimension` / `dimensions`（如 `RubricSnapshot.dimensions`、`get_dimension()`、`DimensionScore`、提示词变量 `dimension_name`） | `point` / `points` |
| 观测点标识符叫 `code`，dim 标识符是小写的 `a1` | `point_id`（`A1-1`）、`dim_id`（`A1`） |
| `anchors` | `descriptors` |
| `indicator_description` | `dim.description` |
| 每个 dim 必须写观测点 | 观测点可以不写，由隐含观测点兜底 |
| `drift_min_dimensions` | `drift_min_points` |
