# 评价引擎重构计划（分支 `engine-refactor`）

> 基线：`1316774`，共 240 个测试，全部通过。
> 约束：[AGENTS.md](../../AGENTS.md)、[ADR-0007](../adr/0007-langchain-lightweight.md)（轻量使用 LangChain）、[ADR-0008](../adr/0008-rubric-structure.md)（量规结构）。目标模型：DeepSeek 和 Qwen。
> 执行时：每完成一项，就在下面的「进度」表里勾掉，并写上对应的提交号；计划本身需要调整时，直接修改本文件，和代码改动一起提交。

## 目标

| 目标 | 完成的标准 |
|---|---|
| **A. 性能** | 每个二级指标的墙钟时间，从大约 `6 + k + a` 轮串行 LLM 调用（k 为观测点数，a 为仲裁次数；实测见 0.3 基线表）降到大约 5 轮；不再出现每次调用都新建客户端、超时不生效、无效重试这类浪费 |
| **B. 为 API 服务做准备** | Engine 是一个可以常驻、多个请求共享、线程安全的库：输入输出都有类型化契约，并能导出 JSON Schema；评价过程不写盘；能报告进度、能取消；有全局并发上限；错误带错误码。**本分支不写 HTTP 服务** |

## 阶段顺序

```mermaid
flowchart LR
  S0["0 安全网与工具链"] --> S1["1 模型接入换成 LangChain"]
  S1 --> S2["2 内核重整"]
  S2 --> S3["3 量规结构迁移"]
  S3 --> S4["4 接口重塑与并发"]
  S4 --> S5["5 API 契约定稿"]
```

- **阶段 1、2**：只改内部实现，快照兜底，风险最低。
- **阶段 3**：一次性改掉配置和产物的格式。放在阶段 2 之后，是因为那时契约已经换成 pydantic、评委链也合并成了一份，改名只需改一次。
- **阶段 4**：在新结构上重塑接口、放开并发。
- **阶段 5**：定下 API 契约。这一步之后再改，代价会很大。

标记：🅰 服务性能 · 🅱 服务 API 准备 · 【内部】产物逐字节不变 · 【引擎 API】改 Python 接口 · 【配置】【产物】改外部格式

---

## 阶段 0：安全网与工具链

| 项 | 内容 | 验收 |
|---|---|---|
| 0.1 | 用 syrupy 给三份产物 JSON 做快照（用 fake 模型，去掉 `run_id` 和 `ms`），同时给五个阶段渲染出的 prompt 文本做快照 | 之后所有【内部】提交，快照都逐字节不变 |
| 0.2 | 把当前 `rubric_fingerprint` 的值钉进测试 | 阶段 1、2 不得改变它 |
| 0.3 | 性能基准：fake 模型加可配置的延迟，记录每次调用的时间线和最大同时调用数 | 得到一张基线表，之后每个阶段都拿它对照 |
| 0.4 | 工具链：先单独提交一次 `ruff --fix`；格式化改用 `ruff format`，去掉 black；规则加上 `SIM` `RUF` `PT` `N`；`src/` 开启 mypy strict，加 `types-PyYAML`；用 import-linter 约束分层；覆盖率门槛 85% | 做完后，删掉 AGENTS.md 里「存量问题不阻塞提交」这条例外 |
| 0.5 | **真实接口实测**（需要联网和密钥）：DeepSeek 用 `langchain-deepseek`；Qwen 分别试 `ChatOpenAI` 走 DashScope 兼容模式和 `langchain-qwq`。逐项确认：`with_structured_output` 用哪种方式（function_calling、json_mode 还是 json_schema）、能否拿到 `usage_metadata`、能否透传 `extra_body` | 结论写回 AGENTS.md 的 Qwen 那一行和 ADR-0007 |

### 性能基线（0.3）

`uv run python -m tests.bench.bench_engine --delay 0.1`：单个二级指标，每次调用固定延迟 0.1 秒；等效轮数 = 墙钟 / 延迟。

| 观测点 k | 仲裁 a | max_workers | 调用数 | 墙钟 (s) | 等效轮数 | 最大同时调用 |
|---|---|---|---|---|---|---|
| 3 | 0 | 8 | 21 | 0.97 | 9.7 | 3 |
| 3 | 1 | 8 | 22 | 1.09 | 10.9 | 3 |
| 6 | 2 | 8 | 44 | 1.54 | 15.4 | 6 |
| 3 | 1 | 1 | 22 | 2.39 | 23.9 | 1 |

- 现状约为 `6 + a + k` 轮：观测点之间已并发，但每个观测点内两位评委串行（6 轮），仲裁和反馈逐个串行。
- 阶段 4 的目标是约 5 轮（select → extract → score → 仲裁 → 反馈），且与 k、a 无关。

## 阶段 1：模型接入换成 LangChain 🅰【内部】

| 项 | 内容 | 替换掉的代码 |
|---|---|---|
| 1.1 | 依赖：加回 pydantic，新增 `langchain-core`、`langchain-deepseek`、`langchain-openai`（0.5 选定：Qwen 用 `ChatOpenAI` 走 DashScope 兼容模式） | — |
| 1.2 | **模型工厂**：用 pydantic 的 `ModelConfig` 读 `model_config.yaml`，密钥用 `pydantic-settings` 读；为每个角色建一个 ChatModel，重试和超时用模型自带的参数 | `providers/base.py`、`openai_compatible.py`、`factory.py`、`guards.py` |
| 1.3 | **结构化输出**：每个阶段定义一个 pydantic 输出模型，用 `.with_structured_output` 取结果；越界编号的校验仍放在领域代码里 | `structured_output.py`、`llm_json.py`、三份手写的 JSON schema |
| 1.4 | **提示词**：从现有的 YAML 构建 `ChatPromptTemplate`（`template_format="jinja2"`） | `prompt_loader.py` |
| 1.5 | **调用追踪**：每次评价用一个回调收集器，通过 `config` 传进去；stage、rater、观测点从 `metadata` 取，token 从 `usage_metadata` 取；失败的调用也要记录。做完后 Engine 可以被多个线程同时使用 | `instrumented.py`，以及「开头清空所有记录」的做法 |
| 1.6 | **测试替身**：改用 `langchain_core` 自带的 fake chat model | `providers/fake.py` |

- **风险**：fake chat model 对 `with_structured_output` 的支持有限，可能需要一层很薄的适配，让它返回 tool call。1.6 开始前先验证这一点。
- **行为变化要单独提交**：现在模型漏给分数时，代码默认按最低分算；改完后会直接报错，该观测点记为失败（符合 ADR-0001）。
- **快照接缝**：快照和基准只依赖 `tests/support/fake_llm.py` 的 `Responder` 接口，1.6 时只改写其中的 `ScriptedProvider` 适配层。快照里的失败都是「调用成功、校验失败」，所以 1.5 开始记录失败调用不会动快照。

**阶段 1 实施记录**（与上表的出入）：

| 项 | 实际做法 | 原因 |
|---|---|---|
| 1.2 | provider 条目新增必填字段 `client`（`deepseek` / `openai`）；`runtime.retry_delay_seconds` 删除 | 选哪个集成包要显式写；重试间隔由 openai SDK 指数退避，旧字段写着却不生效会误导人 |
| 1.2 | 密钥用 `pydantic-settings` 按 `api_key_env` 动态建模型读取 | 变量名来自 yaml，无法写死成固定字段 |
| 1.4 | 渲染走 `ChatPromptTemplate.invoke`，漏传变量报 `KeyError` | LangChain 的 jinja2 用 `SandboxedEnvironment`、不是 `StrictUndefined`；`invoke` 会先检查顶层变量是否齐全 |
| 1.6 | 测试替身是 `tests/support/fake_llm.py` 里的 `ScriptedChatModel`（`BaseChatModel` 子类，约 60 行） | 自带的 fake chat model 没有 `bind_tools`，也拿不到调用 metadata，适配层比直接继承还厚 |
| 行为 | 两个单独提交：失败的调用也记入 `stage_traces`；漏给分数时报错 | 计划要求行为变化与重构分开 |

## 阶段 2：内核重整 🅱【内部】

| 项 | 内容 |
|---|---|
| 2.1 | 契约换成 pydantic 冻结模型：`Unit`、`DataPackage`、`RaterChainResult`、`FinalDecision`；产物也建成模型：`FeedbackReport`、`RaterChainsReport`、`RunTrace`，输出的 JSON 不变。`RubricSnapshot` 不动，留到阶段 3 直接按新结构重写 |
| 2.2 | 评委链只保留一份：select → extract → score 写成一个 LCEL Runnable，Engine 和 CLI 的 `prompt` 命令都用它；参数多的函数改用参数对象 |
| 2.3 | 异常体系：建立带错误码的基类 `MasError(code)` 及其子类；CLI 只捕获这个基类 |
| 2.4 | 其余配置也换成 pydantic 模型：`AdjudicationPolicy`、`Guidance`；报错统一包装成中文的「文件 + 字段 + 原因」 |

## 阶段 3：量规结构迁移 🅱【配置】【产物】

依据 ADR-0008。整个阶段作为一次协调好的改动来做，快照在这次提交里有意更新。

| 项 | 内容 |
|---|---|
| 3.1 | 新的 `Rubric` pydantic 模型，层级是 rubric → domain → dim → point。校验规则：每个 dim 的 `points` 和 `descriptors` 二选一；观测点权重为正，且总和为 1；每一档都要有描述。dim 没写观测点时，自动生成一个隐含观测点 |
| 3.2 | 迁移脚本：把 7 份 `*_rubric.yaml` 合并成 `configs/tasks/experiment/rubric.yaml`，id 改用原文写法（`A1`、`A1-1`）。domain 的名称从 `main` 分支上的 `docs/rubric.md` 里取 |
| 3.3 | 代码内部改名：`dimension` → `point`，`code` → `point_id`，`anchors` → `descriptors`，`indicator_description` → `dim.description`；提示词模板里的变量名同步改（渲染出的文本不变） |
| 3.4 | 产物：键名改为 `point_id` 和 `points`，新增 `implicit` 和 `schema_version`；产物目录改用原文 id；量规指纹改为按 dim 子树计算，指纹版本升为 2；`drift_min_dimensions` 改名为 `drift_min_points` |
| 3.5 | CLI 的 `--dim` 改用原文 id；`config validate` 按树形输出；同步更新 README；清空 CONTEXT.md 里的差异表 |

## 阶段 4：引擎接口重塑与并发 🅰🅱

| 项 | 内容 | 接口 |
|---|---|---|
| 4.1 | **拆成两层**：进程级的 `Engine` 持有模型、提示词、仲裁策略和并发闸门；每次请求传入 `EvaluationRequest(package, rubric, guidance, dims)`，返回 `EvaluationResult`，过程中不写盘。保留 `Engine.from_configs(...).evaluate(...)` 作为兼容入口 | 【引擎 API】 |
| 4.2 | **写盘单独拆出**：用 `ArtifactSink` 负责落盘，写入改成原子写；task 和 submission 由调用方显式传入 | 【内部】 |
| 4.3 | **并发**：两位评委用 `RunnableParallel` 并行；各观测点、各次仲裁、各条反馈用 `.batch(max_concurrency=…)` 并行；所有请求共用一个全局并发闸门（一个很薄的信号量） | `runtime.max_workers` 的含义改为「全局同时调用数」【配置语义】 |
| 4.4 | **进度与取消**：把回调或 `astream_events` 转成 `EvaluationHooks`；每次调用前检查 `CancelToken`；支持设置一个整体截止时间 | 【引擎 API · 新增参数】 |
| 4.5 | **失败隔离扩展到仲裁和反馈**：仲裁失败的记进 `failed_points`；反馈失败的保留分数，并标上 `feedback_error` | 【产物 · 语义】 |
| 4.6 | **异步路径**：验证 `ainvoke` 和 `abatch` 能跑通整条链路 | 【内部】 |

验收：用 0.3 的基准测，每个二级指标大约 5 轮调用；同时调用数从不超过上限。

**阶段 4 实测基准**（`uv run python -m tests.bench.bench_engine --delay 0.1`，对照 0.3 基线）：

| 观测点 k | 仲裁 a | max_workers | 调用数 | 0.3 基线轮数 | 阶段 4 轮数 | 最大同时调用 |
|---|---|---|---|---|---|---|
| 3 | 0 | 8 | 21 | 9.7 | 4.7 | 6 |
| 3 | 1 | 8 | 22 | 10.9 | 5.7 | 6 |
| 6 | 2 | 8 | 44 | 15.4 | 9.2 | 8 |
| 3 | 1 | 1 | 22 | 23.9 | 24.2 | 1 |

- `k=3`（6 条评委链 ≤ `max_workers=8`）已压到 4.7 / 5.7 轮（含 ~0.07s 本地框架调度开销，理论关键路径 4 / 5 轮）。
- `k=6`（12 条评委链 > `max_workers=8`）受全局并发闸门严格限流（最大同时调用 8），从 15.4 轮降到 9.2 轮。

## 阶段 5：API 契约定稿 🅱

| 项 | 内容 |
|---|---|
| 5.1 | 重构 `EvaluationRequest`（`request_id` / `subject_id` / `package` / `rubric` / `guidance` / `dims`）与分层 `EvaluationResult`（`status` / `scale` / `dims` / `summary` / `meta`），导出 JSON Schema 至 `docs/schemas/`（`schema_version: 3`）；离线落盘通过 `DimResult.to_dim_evaluation()` 保持三文件投影 |
| 5.2 | 新增 `agreement` 字段，取值为 `identical`、`within_threshold` 或 `disagreed`（见 ADR-0003） |
| 5.3 | 可追溯元数据：`run_trace` 与 `EvaluationMeta` 记录各角色模型 id、提示词指纹、引擎版本；`configs_ref` 改为记录路径无关的配置指纹 |
| 5.4 | 输入准入：检查空包、单元数上限（`runtime.max_units`）与估算 token 数（`runtime.context_budget_tokens`），超限直接拒绝 |
| 5.5 | 去掉全局副作用：`load_dotenv()` 挪进 CLI 的 `main()` 入口函数 |

**阶段 5 接入前置调整**（结合 PhyLab 多源过程数据讨论定稿）：
- 允许仲裁在数据包确无相关证据时返回空 `supporting_unit_ids`（见 [ADR-0009](../adr/0009-adjudication-empty-evidence.md)）；
- `select` 阶段默认预览字节上限从 200 调至 400；
- `Unit` 泛化：`source_file` / `page` 改为可选，新增 `source_ref` 与透传 `metadata`。

## 不在本分支范围

- **压缩 token 成本**：会改变评分结果，需要先在历史数据包上做 A/B 对比。
- **API 服务本身**：用 FastAPI 实现，见 ADR-0007。
- **文档解析服务**。

## 遇到再定

| 问题 | 在哪一步遇到 | 目前的倾向 |
|---|---|---|
| `context_budget_tokens` 当准入检查用，还是实现成截断 | 5.4 | 当准入检查：超了就拒绝，不改变模型看到的内容 |

## 进度

| 项 | 状态 | 提交 |
|---|---|---|
| 0.1 产物与 prompt 快照 | ☑ | `9057fd2` |
| 0.2 钉死指纹 | ☑ | `c7bed57` |
| 0.3 性能基准 | ☑ | `d115cd1` |
| 0.4 工具链 | ☑ | `5267ef7` `274f0f8` `6f60677` `68ccc8f` |
| 0.5 真实接口实测 | ☑ | `c3b1753`（rater_2 接入地址 `354b375`） |
| 1.1–1.6 模型接入换成 LangChain | ☑ | `1f70998` `c831743` `110aa18` `4e47e99` `560daba` `d0ac3f7` |
| 2.1–2.4 内核重整 | ☑ | `a137c9c` `55488a7` `e0f625c` `df81d8c` |
| 3.1–3.5 量规结构迁移 | ☑ | `c2dd96a` `860368b` `ee13f0e` `14e764d` `00cfbff` |
| 4.1–4.6 接口重塑与并发 | ☑ | `9d345c5` `2c0d3d7` `8076f92` `e65500a` `3fb7afe` `f0d3df2` |
| 5.1–5.5 API 契约定稿 | ☑ | `7847a97` `d2ffe6c` `ec48a41` `15329c7` `a28ca73` `16c8198` `eaa07d9` `015632e` |
