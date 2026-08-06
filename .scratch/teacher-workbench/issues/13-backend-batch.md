# 后端·上传落盘、批次执行与批次记录

Type: impl
Status: closed
Depends on: 12
Spec: ../spec.md ｜ 决策: 05-batch-run-contract.md

## 做什么

1. **上传**：multipart 收文件，落 `packages/<task>/<submission>/source/`。服务端独立复核
   一遍学号合法性与同名文件（前端的清单只是引导）。
2. **批次记录** `batches/<batch_id>.json`：`kind`(parse|eval)、`task`、`status`、
   `items[]`（eval 一个（提交, 二级指标）一条，parse 一份提交一条，各带 state 与 error）。
   **进度按条目现算，不另存汇总计数**。
3. **评价并发：打平成一个全局池**，任务粒度（提交, 二级指标），**构造 Engine 时传
   `max_workers=1`**，并发只发生在批次层。上限复用 `model_config.yaml` 的
   `runtime.max_workers`，那段注释要从「观测点级并发上限」改过来。
4. **解析并发：独立的池与独立上限**，上限放 `configs/parse.yaml`，任务粒度是提交。
   顺带修既有隐患：`src/parse/pipeline.py` 的 `ThreadPoolExecutor(max_workers=len(to_parse))`
   没有上限，批量时会几十路怼向阿里云。
5. **幂等**：解析跳过已有 `raw/`（`force` 才重解析，**重解析要重新付费**）；
   评价跳过已有 `feedback.json`（可勾选「重新评价已有结果」）。
6. **失败隔离**：单个（提交, 二级指标）任务失败只标记该条，不影响同批其它任务。
   parse 失败是整份提交失败（`SubmissionParseError`，逐文件原因要落进记录）。
7. **进程重启**：未完成的批次标 `interrupted`，**不自动续跑**。

## 验收

- 30 份提交 × 7 个二级指标发起后，同时在飞的 LLM 调用数 ≤ `runtime.max_workers`
  （不是它的倍数）。
- 杀掉进程再起来：批次显示为中断且能看到跑到哪儿；重新发起时已完成的被跳过。
- 一份提交的某个 dim 抛异常 → 其余照常完成，记录里那条是 `failed` 且带原因。
