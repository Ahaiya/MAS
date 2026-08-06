# 后端 API 契约与代码归属

Type: grilling
Status: resolved
Blocked by: 02, 03, 04, 05
Parent: ../map.md

## Question

`scripts/service.py` 暴露哪些路由，服务端代码住在哪，它和 `src/` 里的引擎是什么关系？

要定死的：

- **路由清单**。按前面几张票定下的契约反推：task 与量规的读写、guidance 的读写、
  上传、发起 parse/eval、任务状态查询、审核数据的读写、导出。列全，标明读/写。
- **响应封套**。全局规则要求统一封套（成功标识 + 数据 + 错误信息）。定一份，别一半路由
  一个样。中文错误信息怎么从 `ConfigCompileError` 原样透到界面上。
- **代码归属**。`src/` 现在是纯引擎。web 层放哪——`src/web/`？`service/`？判据是：
  引擎绝不能反向依赖 web；而 web 要能直接调用引擎的加载、校验、聚合函数，**不重写任何
  一份规则**。
- **边界校验**。这是新的信任边界：路径参数里的 `task`/`submission` 会被拼进文件路径
  （`configs/tasks/<task>/...`、`artifacts/<task>/<submission>/...`）。**穿越攻击与非法
  标识必须在入口挡掉**，用 pydantic 定死格式，不靠下游函数碰巧报错。
- **前端资源托管**。`service.py` 托管构建产物的路径、开发态 vite 的跨域怎么处理
  （代理还是 CORS）、教师使用态怎么一条命令跑起来。
- **依赖**。要新增 `fastapi` / `uvicorn` / `python-multipart`（上传）。确认清单，写进
  `pyproject.toml` 的哪一组——它们是运行时依赖还是可选组？CLI 用户不该被迫装 web 栈。

产出应当细到可以直接照着写路由签名。

## Answer

### 代码归属：顶层 `workbench/` 包，`scripts/service.py` 只做入口

```
workbench/            # 应用层：HTTP 路由、批次执行、上传落盘、契约转换
src/                  # 引擎：解析、评价、聚合、配置加载（保持纯净）
scripts/service.py    # 常驻服务入口（照 cli.py 的样子自注入 sys.path）
scripts/cli.py        # 一次性命令入口，不动
frontend/             # Vue 3 + Vite 工程，含提交入库的 dist/
```

**依赖方向是物理事实而非自律**：`workbench/` 可以 `import src`，`src/` 里不存在任何
`import workbench`。以后同事接服务端时，该拿走哪一块也一目了然。

包名取 `workbench` 而非 `service`/`web`：它名的是**产品**（教师工作台）而不是传输方式——
里面不只有 HTTP，还有批次线程池、上传落盘、契约转换；也避免与入口文件 `service.py` 重名。

`pyproject.toml` 的 `include` 要加 `workbench*`。

### 依赖：全进主依赖

新增 `fastapi`、`uvicorn`、`python-multipart`（multipart 上传）、`ruamel.yaml`（04 的量规
round-trip）。不分可选组：分组的代价是「照文档装完却起不了服务」，报错还是
`ModuleNotFoundError: fastapi`，对非技术用户毫无意义；而只用 CLI 的那个人是开发者，
多装几个包无所谓。

### 路由清单

统一前缀 `/api`。

**任务**
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/tasks` | 列 `configs/tasks/*` |
| POST | `/tasks` | 新建（建 `dimension/` 目录）。**无重命名、无删除**（04 已定为 Out of scope） |

**量规**
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/tasks/{task}/rubrics` | `list_task_dimension_ids` |
| GET | `/tasks/{task}/rubrics/{dim}` | 读一份 |
| PUT | `/tasks/{task}/rubrics/{dim}` | 保存：先 `validate_rubric()`，过了才 ruamel round-trip 写盘 |
| DELETE | `/tasks/{task}/rubrics/{dim}` | 删除 |
| GET | `/tasks/{task}/rubrics/{dim}/impact` | 影响面：该量规下已有多少份提交有结果 |

**评阅指引 / 解析配置**
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET·PUT | `/tasks/{task}/guidance` | 03 的契约；PUT 时校验 `by_dim` 的键都是真实 dim_id |
| GET·PUT | `/parse-config` | `configs/parse.yaml` 的三个开关（05 已定为全局配置） |

**材料与批次**
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/tasks/{task}/uploads` | multipart，落 `packages/{task}/{sub}/source/` |
| GET | `/tasks/{task}/submissions` | 提交列表 + 现推状态（01：全部从磁盘推） |
| POST | `/tasks/{task}/batches` | 发起批次：`kind`、`submissions[]`、`dims[]`、`force` |
| GET | `/batches/{batch_id}` | 前端轮询它 |
| POST | `/batches/{batch_id}/cancel` | 中止 |

**审核**
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/tasks/{task}/submissions/{sub}/package` | 单元流。**读 `packages/`，不读 `artifacts/` 下的同名遗留物**（01） |
| GET | `/tasks/{task}/submissions/{sub}/evaluation` | 审核视图：feedback + rater_chains + run_trace + review 合成，含**现算**汇总分与过期标记 |
| PUT | `/tasks/{task}/submissions/{sub}/review` | 存草稿（覆盖项） |
| POST | `/tasks/{task}/submissions/{sub}/review/finalize` | 定稿，带 `missing_dims` 确认 |
| POST | `/tasks/{task}/submissions/{sub}/review/reapply` | 重施失效的旧改判（02 的规则） |

**导出**：`GET /tasks/{task}/export/scores`、`/export/feedback`——具体格式见 08。

### 上传：清单在浏览器端算，不设服务端暂存区

`webkitdirectory` 上传时浏览器拿得到每个文件的相对路径，所以 05 要求的**确认清单**
（识别到哪些提交、异常标红、可改学号、忽略了几个 `__MACOSX`/`.DS_Store`）**在前端就能算出来**，
教师确认后才真正上传。

省掉了服务端的 staging 区与「暂存了但没确认」这种中间态。服务端仍要独立复核一遍
（前端校验只是引导，边界校验必须在入口）。

### 响应封套与错误

```jsonc
{"ok": true,  "data": {...}, "error": null}
{"ok": false, "data": null,  "error": {"code": "config_invalid", "message": "……中文原文……"}}
```

`ConfigCompileError` 的中文信息**原样透到 message**——它已经写明是哪份文件的哪个字段
（"观测点 A1-2 的 'anchors' 缺少档位 [4]"），这正是教师需要看到的话，不要在中间层改写或英文化。

分页现在不需要（一个班几十份），**不预留分页参数**。

### 边界校验：路径参数是新的信任边界

`task` / `submission` / `dim` 会被直接拼进 `configs/`、`packages/`、`artifacts/` 三处路径。

- 用 pydantic 定死格式（`^[A-Za-z0-9_-]+$`，非空，不以 `.` 开头），**在入口拒绝**，
  不靠下游函数碰巧报错。
- 所有落盘路径只经**一个共用的路径构造函数**，它再做一次 `resolve()` 后的根目录归属断言——
  正则加断言，两道；穿越攻击不能只靠正则。
- `submission` 不校验成「纯数字学号」（05 已定：换所学校就用不了）。

### 复用引擎，不重写规则

- 量规校验 → `validate_rubric()`
- 配置加载 → `src/config/compiler.py` 的现成函数
- 汇总分 → `aggregate_final_decisions`。02 要的那层薄壳（吃 `{code: score}`）**放在
  `src/policies/aggregation.py` 里**，让 `aggregate_final_decisions` 调用它：加权规则属于评分
  策略，是引擎的知识；放在 web 侧就等于把评分规则拆成了两处。方向也对——引擎不依赖 web。

### 前端托管与两种跑法

- **教师使用态**：`python scripts/service.py` → uvicorn 起 FastAPI，`/api/*` 走路由，
  其余路径托管 `frontend/dist/`（SPA 回退到 `index.html`）。教师只需 `uv sync` +
  一条命令，**不装 node**。
- **开发态**：另跑 `vite dev`，vite 的 proxy 把 `/api` 转发到后端。**不开 CORS**——
  同源代理比放开跨域干净，也不会让一个开发期的宽松配置留到教师机器上。

**构建产物 `frontend/dist/` 提交进仓库**：目标用户是非技术人员，「装 node 再 build」这一步
对他们不成立。用 `.gitattributes` 标 `linguist-generated` 折叠 diff。

### uvicorn 必须单 worker

批次线程池与队列活在**进程内**（05 的决定）。多开一个 worker 就会各有一份池、各有一份
队列，两个进程同时抢同一批任务、各写各的 `batches/*.json`。启动参数写死 `workers=1`
并在代码里注明原因——这是个改一个数字就静默出错的地方。

### 给下游票的约束

- **08**：导出走上面两个路由；返回文件流还是 JSON 由 08 定。
- **07**：审核详情页要的数据由 `/evaluation` 与 `/package` 两个路由供给，原型可以照这个形状假造。

---

**事后修订（08 关闭时）**：导出已划出本期范围，路由清单里的
`GET /tasks/{task}/export/scores` 与 `/export/feedback` **本期不实现**。
其余路由不受影响。见 [导出格式](08-export.md)。
