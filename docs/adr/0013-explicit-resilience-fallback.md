# ADR-0013 显式容错回退与无害格式规范化

## 背景

真实长包多指标评价中，LLM 工具调用偶发重复编号、空白字符串或初筛（`select`）误排截断单元，单个评委端点也可能出现偶发故障。按 [ADR-0001](0001-no-silent-fallback.md) 的一刀切失败策略，这些局部异常会直接导致观测点无分或整份整体反馈缺失。

业务需要在不破坏评分与证据真实性红线、不静默掩盖异常的前提下，尽可能产出完整可用的评价结果。

## 决定

在 [ADR-0001](0001-no-silent-fallback.md) 与 [ADR-0003](0003-independent-raters.md) 基础上，区分“评分红线”与“可审计的显式容错”：

1. 工具边界无害格式规范化：仅在 `src/agents/outputs.py` 的 LLM 工具入口对重复编号列表去重保序、将纯非负整数字符串（如 `"73"`）转为整数、将纯空白 `evidence_gap` 归一化为 `None`、将超过 3 条的 `next_steps` 截断为前 3 条；`src/contracts/` 数据契约及所有评分红线（越界编号、分数非法、`scored` 无证据、状态与分数矛盾）继续严格拒绝。
2. `select` 失败显式回退全包直通：初筛仅用于降噪，重试后仍失败（取消、截止时间、预算拒绝除外）时，保留 `stage_traces` 中的 `select` 失败记录，并显式回退为 `selection_mode="all"` 将全包送入 `extract`。
3. 单链失败由 `rater_3` 补位复核：通过 `runtime.single_rater_fallback`（默认 `true`）控制。当且仅当两条评委链恰好一条成功、另一条失败时，不以单链单独定分，而是将成功链的引用连同整包交由 `rater_3` 独立复核（`source="adjudicated"`），在 `audit.rater_chains` 与 `stage_traces` 中完整保留缺链与失败痕迹；若 `rater_3` 仍失败，则合并保留原始失败与补位失败原因并记入 `failed_points`。
4. 语法修复与分级校验重试：当模型调用了正确工具但参数 JSON 语法残缺（如整型数组漏 `[` / `]`）时，在 `src/agents/llm_call.py` 先通过 `json-repair` 做纯语法修复再跑完整的 Pydantic 与领域红线校验；无法修复时重试并自动切至带完整 JSON Schema 的 `json_mode` 兜底。`adjudicate` 与 `overall_feedback` 在 `validation_retries > 0` 时允许最多 2 次纠错重试（`validation_retries == 0` 时一并关闭）。

## 后果

- 局部格式抖动、残缺工具 JSON、初筛失败和单侧评委偶发故障不再轻易导致观测点或整体反馈丢失；所有修复、重试、回退与单链补位均可在 `stage_traces`、`audit.rater_chains` 和服务端日志中完整回查。
- 三个评委角色可绑定不同模型家族（如 `deepseek-chat`、`qwen-plus`、`kimi-k2.6`），既避免单一模型解码缺陷集中在仲裁环节，也使单链补位继续保持跨模型复核；对严格双链准入有硬性要求时可设 `runtime.single_rater_fallback: false`。
