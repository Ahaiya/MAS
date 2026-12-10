# ADR-0007 轻量使用 LangChain

## 背景

当前的模型接入、重试、结构化输出、调用追踪和并发编排都是自己写的，代码约 1.2k 行，并且存在每次调用新建客户端、超时实际不生效、trace 不可重入等问题。项目下一步要做性能优化，并准备包装成 API 服务。

## 决定

- 采用 `langchain-core`，配合各厂商的集成包。计划使用的模型是 DeepSeek（`langchain-deepseek`）和 Qwen；Qwen 的接入方式在阶段 0 用真实接口实测后确定。
- 流水线用 LCEL 组合，并发用 `max_concurrency` 控制，调用追踪用回调，进度用事件流。
- 默认不引入 LangGraph。只有在出现检查点续跑、人工介入等需求时才引入，并且需要写一篇新的 ADR。
- 不使用 LangServe（已进入维护状态）。将来的 API 层自己用 FastAPI 包一层。
- 领域规则（仲裁、聚合、证据校验、指纹）不交给框架。

## 后果

- 删除自己写的 provider、守护层、结构化输出解析、trace 收集器和 fake provider。
- 跨请求的全局并发上限 LangChain 没有现成组件（`InMemoryRateLimiter` 限制的是请求速率，不是同时调用数），需要自己加一个很薄的信号量。
- 各厂商对结构化输出的支持方式不同（function calling 或 json_mode），需要按厂商分别配置和测试。
