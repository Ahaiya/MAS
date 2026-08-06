# 引擎·评阅指引的加载与注入

Type: impl
Status: closed
Depends on: —
Spec: ../spec.md ｜ 决策: 03-guidance-contract.md

## 做什么

让引擎读 `configs/tasks/<task>/guidance.yaml` 并注入 select / extract 两个阶段的 prompt。

1. `src/config/compiler.py` 加 `load_task_guidance(configs_root, task_id)`：
   文件不存在返回空（**可缺省，这是它与量规的根本区别**）；`by_dim` 的键校验为该任务真实
   存在的 dim_id（`list_task_dimension_ids`），否则抛 `ConfigCompileError`。
2. 新增一个轻量快照类型，**不塞进 `RubricSnapshot`**（量规是跨轮次复用的官方标准，
   指引是本轮临时定向）。由 `Engine` 持有，按 dim 取用。
3. 拼接规则：进 prompt 的 `guidance` = `overall` + 该 dim 的 `by_dim` 条目，**拼接在引擎侧**，
   模板不做拼接逻辑。
4. `src/agents/rater.py` 的 `select()` / `extract()` 各加 `guidance: str` 参数，
   与现有 `indicator_description` 并列；**`score()` 不加**。
5. `configs/prompts/select.yaml`、`extraction.yaml` 各加 `{% if guidance %}` 块，
   标题连正文一起包住（照抄同文件里 `indicator_description` 的写法）。
6. `RunTraceSummary` 加两个字段：注入该 dim 的指引**全文**与指引指纹。

## 验收

- 无指引文件时一切照常，prompt 里**不出现空标题**。
- 有指引时：两条链的 select / extract prompt 都含它；**scoring prompt 不含**。
- `by_dim` 写了不存在的 dim_id → 加载即报错，错误信息指出是哪个键。
- `run_trace.json` 里能读到这次用的指引全文。

## 测试要点

`PromptLoader` 用 `StrictUndefined`——context 必须**永远带 `guidance` 键**（无指引传空串）。
测试要专门盖住「不传这个键会炸」这件事，否则会在真跑时才发现。
