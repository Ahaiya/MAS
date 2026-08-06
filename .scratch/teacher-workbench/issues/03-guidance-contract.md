# 评阅指引（guidance）的契约与引擎注入点

Type: grilling
Status: resolved
Blocked by: —
Parent: ../map.md

## Question

`configs/tasks/<task>/guidance.yaml` 长什么样，引擎在哪一步、以什么方式把它交给模型？

要定死的：

- **文件结构**。一段自由文本，还是分条目？要不要能按二级指标细分（「评 A3 时特别注意
  误差分析」这类天然是有指向的）？分条目意味着教师要选指标、界面更复杂，但不分条目
  就得把全部指引塞进每一个二级指标的 prompt，噪声大。
- **注入到哪几个阶段**。现有五套 prompt：`select` / `extraction` / `scoring` /
  `adjudication` / `feedback`。指引进哪几个？注入 `scoring` 会直接影响打分，注入 `select`
  会影响看哪里，注入 `feedback` 只影响措辞——三者的风险完全不同。
- **模板机制**。prompts 是 yaml + jinja2，指引以什么变量进模板、缺省（文件不存在）时
  模板怎么写才不会留下一段空标题。**必须真的生效**：教师写了却没进 prompt，是这个仓库
  一直在防的静默降级。
- **可追溯**。哪一次评价用的是哪一版指引——跟量规指纹是同一套机制，还是各记各的？
- **校验边界**。指引是自由文本，教师可能写出与量规冲突的话（「A1-1 一律不超过 2 分」）。
  拦不拦？怎么拦？还是明确「不拦，这是教师的权力」并在界面上写清楚它会直接影响分数？
- **引擎侧改动的最小形状**。读文件、进 `RubricSnapshot` 还是单独传？确认落点，别让它
  混进量规——量规是官方标准，指引是本轮次的临时定向，两者不能同居。

产物应包含引擎侧那一步的实施要点，图关掉时它要能直接变成一张实施 issue。

## Answer

### 注入点：只进 select + extract，不进 scoring

仓库里已经就「额外背景该注入哪几步」做过一次判断并落在代码上——`src/agents/rater.py:174`：

> 指标解释只进选段与取证：这两步判的是「相关不相关」，多给背景是净收益；判档阶段它会和
> 锚点抢判档依据，放大两位评委的分歧，故不注入。

guidance 沿用这条先例，理由更强一层：**指引的正当作用是「别漏看这一块」，不是「这块该给
几分」**。给几分是量规的事，量规才是官方标准；教师想改判分尺度，正确做法是改量规锚点，
不是在指引里绕过它。

这条选择顺带解决了「教师写出与量规冲突的话」这个难题：**结构上就注入不到判档处**，
不需要另做内容拦截。

也不进 `adjudication` 与 `feedback`：仲裁者的职责是在双链证据上重判，多一份教师定向会让
它偏离「独立第三方」的定位；feedback 只管措辞，指引进去没有意义。

代价明确记在案：`CONTEXT.md` 说双链独立性落在「看哪里」，而 select 正是那一步，
所以注入 select 确实会统一两个评委的注意力起点。接受它——见下一节。

### 两条链都注入

指引对两个评委一视同仁。独立性的本意是「**同样的输入下**，两个不同厂商的模型会不会看向
同一处」，而不是「喂他俩不同的输入」。只注入一条链会让分歧不再只反映模型差异，仲裁触发
规则（分差 > 1 / 同向漂移 ≥ 2）的含义随之漂移，而仲裁是真花钱的。

而且指引是粗粒度的（「留意误差分析」），不是「看第 129 号单元」——两条链仍各自决定具体
选哪些单元。

### 文件结构：全局一段 + 可选的按二级指标条目

`configs/tasks/<task>/guidance.yaml`：

```yaml
# 整批材料的共性背景，进该任务下每一个二级指标的 select / extract prompt
overall: >
  这批是第一次做开放性实验的大二学生，报告普遍不规范。

# 可选：只进对应二级指标的 prompt。键是 dim_id，与 dimension/<dim_id>_rubric.yaml 对齐
by_dim:
  a3: >
    多数同学把「误差来源」写在结论段而不是单独成节，注意别漏看。
```

两段都可空；整个文件也可以不存在。只有全局一段的话，「评 A3 时……」这类指向性内容会进
全部 21 个指标的 prompt，噪声随指标数线性放大；只有按 dim 分条的话，共性背景要在每个指标下
抄一遍。

`by_dim` 的键必须是该任务下真实存在的 dim_id（`list_task_dimension_ids` 可查），
**写了不存在的 dim_id 要在加载时报错**——否则教师以为写了、实际一个字没进 prompt。

### 模板机制：StrictUndefined 决定了写法

`PromptLoader.render` 用的是 `Environment(undefined=StrictUndefined)`
（`src/providers/prompt_loader.py`）——模板里引用而 context 里没有的变量会直接抛
`UndefinedError`。因此：

- **context 必须永远带 `guidance` 这个键**，没有指引时传空串，而不是不传。
- 模板里用 `{% if guidance %}` 把**标题连同正文一起**包住，照抄现有
  `indicator_description` 的写法（`select.yaml` / `extraction.yaml` 里已有范例）——
  否则没指引时会渲染出一个空的 `## Teacher Guidance` 标题。

渲染进 prompt 的 `guidance` 是「全局段 + 该 dim 的条目」拼好的一段文本，拼接在引擎侧完成，
模板不做拼接逻辑。

### 溯源：全文抄进 run_trace.json，连同指纹

指引是自由文本、教师会反复改写重跑，而**指纹只能告诉你"变了"，答不了"当时写的是什么"**——
后者恰恰是教师调指引时唯一想对比的东西。指引就几百字，存全文成本可忽略。

`run_trace.json` 增两个字段：渲染进该 dim 的指引**全文**，以及指引指纹（快速判两次跑是不是
同一版）。教师不用 git，configs/ 的 git 历史对他们不存在，产物里不记就是真的丢了。

### 不拦内容，但界面要把作用范围说清楚

教师写出与量规冲突的话不做拦截——注入点的选择已经让它进不到判档处。但**界面上必须写明**：
指引只影响评委「看哪里、取哪些证据」，不改变判分标准；要改判分标准请去改量规锚点。
否则教师写完「A1-1 一律不超过 2 分」，会以为生效了。

不设长度硬上限（凭空定一个数字没有依据），但界面显示字数并提示它会进该任务每一个二级指标的
prompt。上下文预算的整体策略是 `.scratch/parse-layer/spec.md` 明确留到之后的事，这里不擅自开。

### 引擎侧改动的形状（这就是地图承诺的那张引擎票）

1. `src/config/compiler.py` 加 `load_task_guidance(configs_root, task_id)`：文件不存在返回空
   （**指引可缺省，这是它与量规的根本区别**，量规缺失必须报错）；`by_dim` 的键校验为该任务
   真实存在的 dim_id，否则 `ConfigCompileError`。
2. 指引**不进 `RubricSnapshot`**——量规是跨轮次复用的官方标准，指引是本轮次的临时定向，
   混在一起会让量规不再可复用。单独一个轻量快照，由 `Engine` 持有。
3. `src/agents/rater.py` 的 `select()` / `extract()` 各加一个 `guidance: str` 参数，
   与现有的 `indicator_description` 并列传入；`score()` **不加**。
4. `configs/prompts/select.yaml` 与 `extraction.yaml` 各加一个 `{% if guidance %}` 块。
5. `RunTraceSummary` 加指引全文与指纹两个字段。

测试要盖住的：无指引时 prompt 里不出现空标题；有指引时两条链的 select/extract prompt 都含它、
scoring prompt 不含它；`by_dim` 写了不存在的 dim_id 时加载报错。
