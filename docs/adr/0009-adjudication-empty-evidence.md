# ADR-0009 仲裁阶段允许无证据返回

## 背景

[ADR-0003](0003-independent-raters.md) 曾规定仲裁结果必须引用至少一条证据单元（`supporting_unit_ids` 不能为空）。当数据包来自多源学习过程记录（例如学生尚未提交实验报告，某些观测点在整份数据包里确实没有任何相关证据）时，[adjudication.yaml](../../configs/prompts/adjudication.yaml) 已要求模型「证据不足时在理由中明确说明并保守打分」；此时模型如实返回空 `supporting_unit_ids: []` 却会被代码拦截为 `AdjudicationError` 并记入失败点，既与 `score` 阶段语义不一致，也会把正常的「无证据保守评分」误报成系统故障。

## 决定

- 取消仲裁阶段对 `supporting_unit_ids` 必须非空的强制校验，允许 `rater_3` 在数据包确实无相关证据时返回空列表 `[]`，与 `rater_1` / `rater_2` 的 `score` 阶段保持一致。
- 越界编号校验维持不变（[ADR-0002](0002-unit-id-evidence.md)）：`supporting_unit_ids` 非空时，其中每个编号都必须存在于当前 `DataPackage` 中，否则一律拒绝并抛 `EvidenceOutOfBoundsError`。
- 缺少 `rater_3` 配置仍抛 `AdjudicationError`，不静默降级（[ADR-0001](0001-no-silent-fallback.md)）。

## 后果

- 证据稀疏或缺失的观测点触发仲裁时，可以正常产出保守分数与说明理由，不再错误进入 `failed_points`。
- 下游和教师复核界面看到 `source=adjudicated` 且 `unit_ids=[]` 时，可结合 `rationale` 明确识别为「经仲裁确认缺乏相关证据」。
