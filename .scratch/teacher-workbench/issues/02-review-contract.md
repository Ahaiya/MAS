# review.json 的契约

Type: grilling
Status: resolved
Blocked by: 01
Parent: ../map.md

## Question

`artifacts/{task}/{submission}/review.json` 里到底存什么？

要定死的：

- **字段结构**。已知要装下四类动作：改观测点分、改文字反馈、增删证据单元、定稿/需重评
  标记。存「覆盖后的值」还是存「覆盖这个动作」（含改前值、改的人、时间）？后者能回答
  「模型原判 vs 教师改判差多少」——这是以后调 prompt/换模型唯一的真实反馈信号，
  但结构更重。
- **粒度**。review 的粒度是 submission（一份文件），但改判发生在观测点上（`a3_2` 里的
  `A3-2` 之类），而产物按 dim 分目录。一份 review.json 怎么索引到跨 dim 的多个观测点？
- **与 run 的绑定**。存哪个标识（`run_trace.json` 里有 `run_id`，但每个 dim 一份 trace，
  一次批量评价里同一份提交的多个 dim 是同一个 run 吗？——查代码确认，别猜）。重跑后
  「失效」在数据上表现为什么：一个字段，还是靠比对 run 标识现推？
- **失效之后**。旧改判要「可查阅、可一键重施」——重施的语义是什么？观测点还在但分数
  变了，重施是把教师那个分再盖一次吗？观测点被量规删掉了呢？
- **汇总分的重算**。改了观测点分，二级指标分必须按权重重算，且**复用引擎的聚合函数**。
  确认那个函数现在能不能被前端路径直接调（读 `src/policies/` 或聚合所在处），要不要把它
  提成一个可独立调用的纯函数。
- **谁写**。只有后端写这份文件（前端提交动作、后端落盘），还是别的路径也会碰它？

不在这张票里：审核详情页的交互（见 07）、导出（见 08）。

## Answer

### 先摆三条查证到的事实

1. **`run_id` 是按二级指标发的**，不是按提交——`src/engine.py:246` 与 `:323` 各 mint 一个
   `run-{uuid}`，都在 `_evaluate_one` 内。所以「review 绑定它针对的那次评价」只能逐 dim 绑。
2. **聚合已经是可直接复用的纯函数**：`aggregate_final_decisions(decisions, weights)`
   （`src/policies/aggregation.py`），且**已按实际参与聚合的观测点归一化**——正是教师改分或
   某观测点缺失时需要的行为。它吃 `FinalDecision` 对象，review 路径手里是裸分，
   中间需要一层薄壳（重建对象或把算式提成吃 `{code: score}` 的函数）。**绝不另写加权逻辑。**
3. **产物按观测点 `code`（`"A1-1"`）建索引**（`src/agents/feedback.py:66`，radar 同）。
   `artifacts/experiment/` 下多数是重构前的老格式（键 `a3_2`、字段 `dimension_id`），
   **新界面加载不了它们**；但 **`2025213289` 是新格式的完整一套**（feedback/rater_chains/
   run_trace 三件齐全，`packages/experiment/2025213289/` 也有 package.json + raw），
   调界面与做原型用它。

### 文件形态

一份提交一个文件：`artifacts/<task>/<submission>/review.json`。

```jsonc
{
  "schema_version": 1,
  "task": "experiment",
  "submission": "2025213184",

  // 审核状态。草稿随改随写，定稿是对整份提交按一次（见 01）
  "status": "draft",              // draft | finalized
  "finalized_at": null,

  // 证据覆盖的有效性绑在数据包上：重新 parse 会让单元编号整体平移
  "package_fingerprint": "sha256:…",

  "dims": {
    "a1": {
      "run_id": "run-141d4099486b",     // 回指 rater_chains.json / run_trace.json
      "score_fingerprint": "sha256:…",  // 失效判定用，只盖分数层，见下
      "overrides": {
        "A1-2": {                        // 键是观测点 code，与产物一致
          "score":    {"from": 3, "to": 4,   "at": "2026-08-05T…"},
          "feedback": {"from": "…", "to": "…", "at": "…"},
          "unit_ids": {"from": [129,130], "to": [129,130,131], "at": "…"}
        }
      }
    }
  },

  // 定稿时的显式确认（见 01：残缺可定稿，但缺什么要在案）
  "finalize": {"missing_dims": ["c3", "f2"], "confirmed_at": "…"}
}
```

**存覆盖项、带改前值**，三类覆盖各自独立（只改评语不动分数是常态）。不存改了又改的历史——
没人要看教师自己改了三次的过程；但 `from` 必须留着，它是「模型原判 vs 教师改判」的偏差信号，
也是失效提示里最该告诉教师的那句话（「你当时把它从 3 改成了 4」）。

### 失效判定：run_id + 分数层指纹

`score_fingerprint` **只盖分数层**：该 dim 下各观测点的 `final_score` 与 `source`
（规范化后哈希，键序固定）。

- 分数与仲裁来源没变 → review 继续有效，哪怕重跑过。
- 变了 → 该 dim 的 review 失效，界面明示，旧改判可查、可一键重施。

不用 run_id 当判据：它每次重跑必是新 uuid，等价于「重跑必失效」。教师为调 guidance 重跑一次
就让全班审核作废，实际效果是逼得教师不敢重跑。也不把评语与证据纳入指纹：`feedback` provider
温度 0.1（`configs/model_config.yaml`），评语几乎每跑必变，纳进来就退化成同一件事。
run_id 仍然逐 dim 记下——它是回指 `rater_chains.json` / `run_trace.json` 的钥匙。

### 重施的规则

- **分数与评语**：直接重施，它们不依赖单元编号。
- **证据覆盖**：只在 `package_fingerprint` 未变时重施。变了（重新 parse 过）→ 证据覆盖
  一律作废并明示，因为那些编号现在可能指着别的内容。这条是 `CONTEXT.md` 里
  「编号锚点不能随代码改动漂移」的直接推论。

### 孤儿覆盖：保留、标记、不生效

量规改了、某个观测点被删掉，挂在它上面的覆盖项**保留在文件里并标为孤儿，不参与任何计算**，
界面在该 dim 上列出来。不静默丢弃——教师当时那条判断是真实发生过的信息。

### 汇总分：永远现推，不落盘

界面与导出展示的二级指标分，一律用 `aggregate_final_decisions` 在**覆盖后的分数**上现算，
`review.json` 里**不存重算结果**——存了就是第二个真相，迟早和覆盖项对不上。
`feedback.json` 的 `primary_score` 与 `radar` 同理：有覆盖时界面展示现算值，
并标出「已含教师改判」。

### 改分导致评语失真：告警，不自动重写

现有评语正文里写死了分数（「你在本次观察点……中获得了 3 分」）。教师改分后，把该观测点的评语
标为「与新分数不一致」并高亮，由教师就地改。不自动调 feedback provider 重写——每改一个分就是
一次 LLM 调用加几秒等待，而且生成的话未必是教师改分的理由，多半还要再改一遍。

### 写入方与保存时机

**只有后端写这个文件**，前端提交动作、后端落盘。草稿随改随存（前端去抖，避免每个键入一次写盘），
定稿是一次显式动作，带缺失项确认。

### 给下游票的约束

- **06**：需要一层把 `{code: score}` 接到 `aggregate_final_decisions` 的薄壳，定好它住在哪
  （引擎侧还是 web 侧——判据是引擎不能反向依赖 web）。
- **08**：导出的分数取覆盖后的现算值；`finalize.missing_dims` 决定成绩表里哪些列标空。
- **04**：`score_fingerprint` 与量规指纹是两件事——前者是「结果变没变」，后者是
  「评分标准变没变」，两者都会让界面打上「结果已过期」，但原因要能分开说。
