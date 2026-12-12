# ADR-0007 轻量使用 LangChain

## 背景

当前的模型接入、重试、结构化输出、调用追踪和并发编排都是自己写的，代码约 1.2k 行，并且存在每次调用新建客户端、超时实际不生效、trace 不可重入等问题。项目下一步要做性能优化，并准备包装成 API 服务。

## 决定

- 采用 `langchain-core`，配合各厂商的集成包：DeepSeek 用 `langchain-deepseek` 的 `ChatDeepSeek`；Qwen 及百炼上的其他模型用 `langchain-openai` 的 `ChatOpenAI` 走 DashScope 兼容模式，厂商参数（如 `enable_thinking`）经 `extra_body` 透传。
- 结构化输出统一用 `with_structured_output(..., method="function_calling")`。
- 流水线用 LCEL 组合，并发用 `max_concurrency` 控制，调用追踪用回调，进度用事件流。
- 默认不引入 LangGraph。只有在出现检查点续跑、人工介入等需求时才引入，并且需要写一篇新的 ADR。
- 不使用 LangServe（已进入维护状态）。将来的 API 层自己用 FastAPI 包一层。
- 领域规则（仲裁、聚合、证据校验、指纹）不交给框架。

## 后果

- 删除自己写的 provider、守护层、结构化输出解析、trace 收集器和 fake provider。
- 跨请求的全局并发上限 LangChain 没有现成组件（`InMemoryRateLimiter` 限制的是请求速率，不是同时调用数），需要自己加一个很薄的信号量。
- 阶段 0.5 实测（2026-12，`langchain-core` 1.9、`langchain-deepseek` 1.2、`langchain-openai` 1.8、`langchain-qwq` 0.4；`deepseek-chat`、`qwen-plus`）：
  - 三种方式在两家都能用；`ChatDeepSeek` 的 `json_schema` 实际退化为工具调用，`json_mode` 要求提示词里出现「JSON」，所以统一选 `function_calling`。
  - 结构化调用和普通调用都能拿到 `usage_metadata`（含 `include_raw=True` 时的原始消息）。
  - `ChatOpenAI` 的 `extra_body` 会透传（用 `max_tokens` 截断验证过），但它不解析百炼返回的 `reasoning_content`；我们关闭思考，不受影响。
  - 不用 `langchain-qwq`：功能上也全部通过，但它是社区包、版本还在 0.x，不满足新增依赖的条件；只有将来需要读取思考内容时再考虑。
  - 百炼业务空间的 key（`sk-ws-…`）在公共地址和业务空间专属地址上都能用，配置里用专属地址。
