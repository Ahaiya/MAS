# 后端·审核视图合成与 review 落盘

Type: impl
Status: closed
Depends on: 13
Spec: ../spec.md ｜ 决策: 02-review-contract.md, 01-information-architecture.md

## 做什么

1. **提交列表**：状态全部从磁盘现推（source 在不在、`package.json` 在不在、各 dim 的
   `feedback.json` 在不在、`source: adjudicated`、`failed_codes`、指纹比对）。
   **不另存状态**。注意读 `packages/`，**不读 `artifacts/<task>/<sub>/package.json`**——
   那是解析层改造前的遗留物。
2. **审核视图**：把 feedback + rater_chains + run_trace + review 合成一份，含**现算**的
   二级指标分（用票 11 的薄壳）与两种过期标记（量规指纹变了 / 分数指纹变了，**原因要分开说**）。
3. **review 落盘**：按 02 的结构写 `review.json`——按观测点 `code` 存带 `from` 的覆盖项，
   逐 dim 记 `run_id` 与分数指纹，另记一份 `package_fingerprint`。**只有后端写这个文件**。
4. **定稿**：整份提交一次，带 `missing_dims` 的显式确认。
5. **重施**：分数与评语直接重施；**证据覆盖只在 `package_fingerprint` 未变时重施**，
   变了就作废并明示。
6. **孤儿覆盖**：量规删掉的观测点上的覆盖项保留、标记、不参与任何计算。

## 验收

- 手动改一份量规（不改分数）→ 该提交标「量规已变」而不是「分数已变」。
- 重跑一个 dim 但分数没变 → 该 dim 的 review **仍然有效**，不提示失效。
- 重新 parse 后 → 证据覆盖作废并明示，分数与评语覆盖仍在。
- 汇总分与 `aggregate_final_decisions` 在同一数据上一致；`review.json` 里**没有**存汇总分。
