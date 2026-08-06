# 教师工作台（配置写入 + 评价结果审核）

标签：`wayfinder:map`

## Destination

一份可动工的 `.scratch/teacher-workbench/spec.md` 加一组实施 issue，覆盖**一个本地
教师工作台**：教师在里面配量规与评阅指引、上传一个班的材料、发起解析与评价、审核并
改判结果。**导出已划出范围**（见下）。写代码不在这张图里——图走完的标志是「没有待定的设计决策，
可以直接按 issue 逐个 TDD 实施」。

## Notes

**领域**：教育评价。术语一律以根 `CONTEXT.md` 为准，界面文案也是——一级指标（domain）/
二级指标（dim）/ 观测点（code），不许在 UI 上另造一套叫法。

**每个 session 都该读的**：`CONTEXT.md`（术语）、`.scratch/parse-layer/spec.md`（解析层
契约与它遗留的 Out of Scope）、`scripts/README.md`（现有 CLI 的参数与产物布局）。

**每个 session 都该用的技能**：`/grilling` + `/domain-modeling`；UI 交互类的票用
`/prototype`。

**这张图只做决策，不做实现**。

### 已拍板的前提（charting 时定死，不再重开）

- 使用者：本期只做教师侧。学生页、账号权限、服务端部署归同事，不在这张图里。
- 栈：FastAPI + Vue 3 + Vite + Element Plus；一个应用内部分页，不拆成两个工程。
- 启动：单独一份 `scripts/service.py` 常驻进程，`scripts/cli.py` 不加 `serve`。
- 配置面只管：量规、task 管理、`parse.yaml` 三开关、guidance。`model_config.yaml`
  不进界面——非技术人员改错了会静默跑出垃圾结果。
- 量规靠纯表单手录，不做量规原文的 LLM 导入。档数可变，跟 `scale.min/max` 走。
- **review**＝教师对一份 submission 的改判，旁路落 `artifacts/{task}/{submission}/review.json`；
  `feedback.json` 是机器产物，永远不可变。
- **guidance（评阅指引）**＝任务级、教师写给评委的定向，落
  `configs/tasks/<task>/guidance.yaml`，由引擎注入 prompt。
- 全流程在界面里：上传文件夹/zip（内层目录名＝学号）→ parse → eval → 审核。
  批量是主场景。（导出本期不做。）
- 任务跑在后端进程内的后台线程，状态落盘，前端轮询。不引入 Celery/Redis。
- review 绑定它针对的那次 run；重跑后失效并在界面明示，不静默生效也不静默丢弃。
- 量规就地改写 yaml，eval 时把量规指纹写进产物，界面据此指出「这份结果是旧量规跑的」。
- 原文展示＝渲染 `package.json` 的单元流，带编号，与证据双向联动。
- 源文件上传后留存在 `packages/{task}/{submission}/source/`。
- 改分后的二级指标汇总分**复用引擎的聚合函数**，前端不另写一份加权逻辑。

## Decisions so far

<!-- 一行一张已关闭的票：足够判断相关性，细节去票里看 -->

- [教师工作台的信息架构与提交状态机](issues/01-information-architecture.md) — 先选 task
  再进工作区（量规/评阅指引/材料与进度/审核 四页签）；**状态只存两样**
  （review.json 的审核状态、run 记录的进度），其余一律从磁盘现推；列表用「单一状态 + 进度
  分数」，异常叠加不替换；定稿以整份提交为单位、中途存草稿；残缺可定稿但要显式确认并记录
  缺失项；默认视图＝仅看待审核。
- [review.json 的契约](issues/02-review-contract.md) — 一份提交一个文件，按观测点 `code`
  存**带改前值的覆盖项**（分数/评语/证据各自独立）；失效判定用**逐 dim 的分数层指纹**而非
  run_id（重跑但分数没变则审核继续有效）；证据覆盖另绑 package 指纹，重新 parse 则作废；
  汇总分永远用 `aggregate_final_decisions` 现算、不落盘；改分后评语标「与新分数不一致」由
  教师改，不自动重写。**注意：`artifacts/experiment/` 下多数是重构前的老格式，新界面加载不了；`2025213289` 是新格式的完整样本。**
- [评阅指引的契约与引擎注入点](issues/03-guidance-contract.md) — 只进 **select + extract**、
  不进 scoring（沿用 `rater.py:174` 已有先例；顺带让「与量规冲突的指引」结构上就到不了判档处），
  两条链都注入；结构＝`overall` 全局段 + 可选 `by_dim` 条目，整个文件可缺省但 `by_dim` 写了
  不存在的 dim_id 要报错；指引**全文 + 指纹**抄进 run_trace；不拦内容但界面须写明作用范围。
  含引擎侧五步实施要点。
- [量规编辑器的交互与校验](issues/04-rubric-editor.md) — 后端只收合法量规（复用
  `validate_rubric()`），草稿存 localStorage；写回 yaml 用 **ruamel.yaml round-trip** 保住注释与
  块风格；改档数必须明示、改小要列出将丢失的锚点原文；**量规指纹算在规范化后的结构上**
  （排除从不进 prompt 的 `dim_name`），与 02 的分数指纹分工明确、过期原因要能分开说；
  新建给「空白 + 从现有复制」两个入口；删除允许但不毁产物；task 只做新建，不做重命名与删除。
- [批量任务的执行、落盘与上传归属](issues/05-batch-run-contract.md) — 新术语**批次（batch）**
  （与引擎的 `run_id` 严格分开）；并发**打平成一个全局池**、粒度（提交, 二级指标）、
  Engine 传 `max_workers=1`，复用 `runtime.max_workers` 作唯一旋钮（乘积式并发被否决）；
  **解析走独立的池与独立上限**（阿里云配额 ≠ LLM 配额，且 `parse_submission` 现有并发无上限
  是既有隐患）；默认跳过已有产物，「只重跑失败的」即默认行为；进程重启标中断不自动续跑；
  批次记录落 `batches/<batch_id>.json`、进度按条目现算。
- [后端 API 契约与代码归属](issues/06-backend-api.md) — 顶层 **`workbench/`** 包（依赖方向是
  物理事实：`workbench` → `src`，反之不存在），`scripts/service.py` 只做入口；新依赖
  fastapi/uvicorn/python-multipart/ruamel.yaml **全进主依赖**；完整路由清单 + `{ok,data,error}`
  封套（`ConfigCompileError` 中文原样透出）；路径参数是新信任边界，正则 + 根目录归属断言两道；
  上传确认清单在浏览器端算、**不设服务端暂存区**；`frontend/dist/` 提交入库让教师**不装 node**，
  开发态走 vite proxy 不开 CORS；**uvicorn 必须单 worker**（批次池在进程内）。
- [单份审核详情页的证据联动](issues/07-review-detail-prototype.md) — 采用**三栏并置**
  （原文｜观测点｜双链），加一条**贴右边缘、hover 展开、可钉住的提交切换栏**（收起态用
  状态色点表示全班进度）；三向联动（点观测点高亮证据 / 点单元反查引用 / 原文里增删证据）；
  量规锚点常驻不折叠；双链默认只给分数与规模、证据按需展开。
  **`source: consensus` 不许写成「双链一致」**——`reconcile.py:70` 在未触发仲裁时直接取
  评委一的分，真实数据里 A1-3 就是 4 vs 3 却标 consensus。原型在
  `prototypes/review-detail.html`（未入 git）。

## 目的地已抵达

`spec.md`（薄索引）+ `issues/10-19`（实施票，按可独立 TDD 的切片排序）已产出。
决策票 01–08 全部关闭，无待决问题。**这张图到此为止**，后续是按实施票动工。

## Not yet specified


## Out of scope

- **导出（成绩表与逐人反馈）** —— 它是审核台之后的下游动作，显示与改判这条链没跑通之前定
  导出格式是空谈。已谈到的两条结论留在
  [导出格式](issues/08-export.md) 里，重开可直接接上。

- 账号体系、权限隔离、服务端部署 —— 归同事，本期只做本地教师侧。
- 学生视图与学生能看到什么的对外契约 —— 同上。
- `model_config.yaml` 的界面化（模型端点、密钥、并发旋钮）。
- 量规的版本化与回滚 —— 已选「就地改 + 产物记指纹」方案替代。
- 量规原文的 LLM 导入/结构化 —— 已选纯表单手录。
- 原始 PDF/PPT 版面渲染与坐标标注 —— 原文展示走单元流。
- **task 的重命名与删除** —— task id 同时是 `configs/`、`packages/`、`artifacts/` 三处的目录名，
  改名是跨三处的数据迁移、删除会毁掉花过钱的解析产物。见
  [量规编辑器的交互与校验](issues/04-rubric-editor.md)。
- 跨轮次追踪同一个学生 —— 引擎不把学号当学生实体，沿用 `CONTEXT.md` 的既有边界。
- 引擎侧的上下文预算与丢弃策略 —— `.scratch/parse-layer/spec.md` 已把它列为 Out of Scope，
  不在这张图里重开。
