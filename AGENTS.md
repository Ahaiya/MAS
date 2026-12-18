# AGENTS.md

领域术语见 [CONTEXT.md](CONTEXT.md)，设计决策见 [docs/adr/](docs/adr/)，API 契约与对接规范见 [docs/api-integration.md](docs/api-integration.md)（业务打包见 [docs/data-packaging.md](docs/data-packaging.md)，HTTP 服务规格见 [docs/api-service-spec.md](docs/api-service-spec.md)）。

## 项目

MAS 是一个量规化的评价引擎：输入「数据包（`DataPackage`）+（可选）量规」，由双评委独立评分，分歧时仲裁，输出分数、证据编号和反馈。数据包由外部文档解析服务或业务平台产出，不在本仓库范围内。

| 路径 | 内容 |
|---|---|
| `src/contracts/` | 跨阶段与 API 边界数据结构（`EvaluationRequest` / `EvaluationResult` / `Rubric` / `DataPackage` / `MasError`） |
| `src/policies/` | 纯领域规则：仲裁触发、加权聚合、输入准入检查 |
| `src/agents/` | 各阶段的 LLM 调用与并发编排：`select` / `extract` / `score` / `adjudicate` / `feedback` / `overall_feedback` |
| `src/providers/` | 模型接入：按 provider 条目建 LangChain ChatModel、加载提示词；不含领域概念 |
| `src/config/`、`src/engine_config.py` | 配置加载与校验 |
| `src/artifacts.py` | 逐指标三文件与请求级结果原子落盘（`ArtifactSink`） |
| `src/engine.py` | 进程级引擎门面（`run` / `arun` 与兼容入口 `evaluate`） |
| `src/api/` | FastAPI 协议适配、任务注册、调度与进度推送 |
| `scripts/cli.py`、`scripts/serve.py` | 命令行与 HTTP 服务入口 |
| `configs/` | 模型、仲裁策略、提示词、各任务的量规；只放程序会读的文件 |
| `docs/schemas/` | 导出的 API JSON Schema（`schema_version: 4`），由单测钉死与模型同步 |

## 常用命令

```bash
uv sync                                                # 安装依赖
uv run pytest                                          # 测试（含快照，覆盖率低于 85% 即失败）
uv run ruff check . && uv run ruff format --check .    # lint 与格式
uv run mypy src                                        # 类型检查（strict）
uv run lint-imports                                    # 分层约束
uv run scripts/cli.py config validate --task experiment
uv run python -m tests.bench.bench_engine              # 性能基准（验证并发轮数与同时调用上限）
```

提交前，前五项检查必须全部通过。快照需要有意更新时运行 `uv run pytest tests/snapshot --snapshot-update`，并在提交说明里写明影响。

## 编码规范

### 框架优先，不造轮子

通用基础设施一律使用成熟库，领域规则自己写。

| 用途 | 使用 |
|---|---|
| LLM 调用、重试、超时、结构化输出 | `langchain-core`；DeepSeek 用 `langchain-deepseek`；Qwen（及百炼上的其他模型）用 `langchain-openai` 的 `ChatOpenAI` 走 DashScope 兼容模式；结构化输出统一 `method="function_calling"`，见 [ADR-0007](docs/adr/0007-langchain-lightweight.md) |
| 流水线编排、并发、进度事件、调用追踪 | LCEL（`Runnable`、`RunnableParallel`、`.batch` 配合 `max_concurrency`）、回调、`astream_events` |
| 提示词模板 | `ChatPromptTemplate`（`template_format="jinja2"`） |
| 测试用的假模型 | `tests/support/fake_llm.py` 的 `ScriptedChatModel`（薄继承 `langchain_core` `BaseChatModel`，支持 `bind_tools` 与同步/异步） |
| 数据模型、配置校验、序列化 | pydantic v2；环境变量用 `pydantic-settings` |
| CLI | typer |
| 快照测试 / 分层约束 | syrupy / import-linter |

- **自己写**：仲裁规则、加权聚合、证据编号校验、指纹、量规的业务规则。
- **需要先写 ADR 才能引入**：LangGraph（只在需要检查点续跑或人工介入时）、`langchain` 元包、`langchain-community`。
- **不用**：LangServe（已进入维护状态）。
- **新增依赖的条件**：持续维护、被广泛使用、解决的不是十几行就能写完的问题；只装需要的子包。

### 风格

- **类型**：使用现代语法（`list[int]`、`X | None`），`src/` 下 mypy 开 strict。
- **数据模型**：跨边界的数据（输入、输出、配置、产物）用 pydantic `BaseModel(frozen=True)`；纯内部的值对象用 `@dataclass(frozen=True)`。
- **格式**：只用 ruff 做 format 和 lint，行宽 100。
- **函数签名**：超过 3 个参数时，后面的参数改成仅限关键字（`*`）；超过 5 个参数就改用参数对象；不允许可变默认值。
- 命名：标识符用英文，并遵循 [CONTEXT.md](CONTEXT.md) 里「术语 ↔ 标识符」的映射；除约定好的缩写外，不随意缩写。
- 错误处理：不静默降级，见 [ADR-0001](docs/adr/0001-no-silent-fallback.md)；可审计的显式容错回退边界见 [ADR-0013](docs/adr/0013-explicit-resilience-fallback.md)。所有异常继承统一基类并带错误码；`except Exception` 只允许出现在失败隔离或显式回退边界，并且要注明原因。配置错误统一包装成中文，说明「文件 + 字段 + 原因」。
- **分层**：`contracts ← policies ← agents ← engine ← cli / api`；`providers` 不知道任何领域概念。由 import-linter 强制检查。
- **同步与异步**：流水线写成 Runnable，同一套代码同时提供同步和异步接口；CLI 用同步，API 用异步。
- **日志**：用标准库 `logging`，日志上下文带 `run_id`、`dim`、`code`；库代码里不 `print`。
- **测试**：优先在公共接缝（Engine）上测行为；LLM 一律用 fake 模型；覆盖率不低于 85%。

### 提交

- 使用 Conventional Commits，主题行用中文，例如 `refactor(engine): 合并评委链编排`。
- 一个提交只做一件事；重构和行为变更不放在同一个提交里。
- 会改变产物 JSON、配置语义或提示词内容的提交，要在提交说明里写清楚影响。

## 文档规范

- **文件分工**：README 讲怎么装、怎么配、怎么跑；CONTEXT.md 只放术语表；设计决策写成 ADR，放在 `docs/adr/NNNN-标题.md`；进行中的工作计划放在 `docs/plans/`，完成后删除。同一件事只在一个地方写，其他地方用链接引用。
- **ADR**：固定写「背景 / 决定 / 后果」三段，每篇不超过一页。新增或推翻一个决策时，写一篇新的 ADR。
- **注释**：默认不写；只在「为什么这样做」不显而易见时写一两行。历史和踩坑经过写进提交信息或 ADR。注释用中文。
- **Docstring**：公共 API 写一句话说明它做什么，必要时加 Args/Returns/Raises（Google 风格）；私有函数可以不写。
- **语言与排版**：以中文为主，标识符、命令、专有名词保留英文并用反引号标出。列举用表格或列表；粗体只用来标真正的警告；单个段落不超过 4 行。
- **回复用户**：先给结论，再说细节；需要用户决策的事项单独列出。
