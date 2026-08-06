# 引擎·指纹与聚合薄壳

Type: impl
Status: closed
Depends on: —
Spec: ../spec.md ｜ 决策: 04-rubric-editor.md, 02-review-contract.md

## 做什么

1. **量规指纹**：对**解析并规范化后的结构**求哈希（键序固定），不对文件字节。
   覆盖 `indicator_description`、`scale`、每个观测点的 `code`/`name`/`weight`/`anchors`；
   **排除 `dim_name`**——它只在 `src/config/compiler.py:49` 被读进快照，从不进任何 prompt
   或计算。写进 `run_trace.json`。
2. **分数层指纹**：对该 dim 下各观测点的 `final_score` + `source` 求哈希。这是 review 失效
   判定的依据（02），也写进 `run_trace.json`。
3. **聚合薄壳**：在 `src/policies/aggregation.py` 里加一个吃 `{code: score}` 与权重的函数，
   让现有 `aggregate_final_decisions` 调用它。web 侧手里只有裸分，需要这个入口。
   **放引擎侧不放 web 侧**：加权是评分策略，属于引擎的知识。

## 验收

- 改缩进、改注释、改 `dim_name` → 量规指纹**不变**。
- 改任一锚点文字 / 权重 / 档位 → 量规指纹变。
- 重跑但各观测点分数与 source 相同 → 分数指纹**不变**。
- 薄壳与 `aggregate_final_decisions` 在同一份数据上结果一致；缺观测点时按存活权重归一化
  （现有行为，别破坏）。

## 备注

`run_trace.json` 里还留着一个已不存在的 `bundle_ref` 字段（旧产物里可见），别照抄陈迹。
