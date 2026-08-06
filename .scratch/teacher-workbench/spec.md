# 教师工作台 · 规格索引

**这份文件是索引，不是规格书正文。** 每条设计决策只存在于它自己的决策票里，这里只说范围、
术语、结构，以及「哪个问题去哪张票找答案」。改了票就是改了规格，不需要同步两处。

- **决策票**：`issues/01-08`（`Type: grilling` / `prototype`），寻路阶段产出，已全部关闭。
- **实施票**：`issues/10-19`（`Type: impl`），按可独立 TDD 的切片排序，本文件末尾有依赖图。
- **地图**：`map.md`，记录走过的路与划出范围的东西。
- **原型**：`prototypes/review-detail.html`（未入 git），审核详情页三变体，结论见票 07。

## 范围

一个**本地**教师工作台：教师配量规与评阅指引 → 上传一个班的材料 → 发起解析与评价 →
审核并改判结果。批量是主场景，教师是非技术人员。

栈：FastAPI + Vue 3 + Vite + Element Plus。一个应用内部分页。启动是单独一份
`scripts/service.py`，`scripts/cli.py` 不动。

**不做**：账号权限、服务端部署、学生页（归同事）；导出；`model_config.yaml` 界面化；
量规版本化回滚；量规原文 LLM 导入；PDF 版面标注；task 重命名与删除。
完整清单见 `map.md` 的 Out of scope。

## 术语

一律以根 `CONTEXT.md` 为准（一级指标 domain / 二级指标 dim / 观测点 code），界面文案也是。
本次寻路新增两个词，动工时要补进 `CONTEXT.md`：

| 词 | 含义 | 落点 |
| --- | --- | --- |
| **review** | 教师对**一份提交**的改判与审核状态 | `artifacts/<task>/<sub>/review.json` |
| **评阅指引（guidance）** | **任务级**、教师写给评委的定向，注入 prompt | `configs/tasks/<task>/guidance.yaml` |
| **批次（batch）** | 一次批量操作（解析或评价）的执行记录 | `batches/<batch_id>.json` |

**批次的 `batch_id` 与引擎的 `run_id` 是两回事**：`run_id` 是引擎给「一个二级指标的一次评价」
发的，一个批次会产出几百个。

## 目录结构

```
workbench/            # 应用层：路由、批次执行、上传落盘、契约转换。可 import src，反之不可
src/                  # 引擎，保持纯净
scripts/service.py    # 常驻服务入口
frontend/             # Vue 3 + Vite，dist/ 提交入库（教师不装 node）
batches/<id>.json     # 批次记录
```

## 三条不可让步的规则

贯穿全部实施票，评审时先看这三条：

1. **磁盘是唯一真相**。凡能从磁盘现推的状态一律不另存（已解析没、哪些 dim 跑完了、有没有
   仲裁、有没有失败）。只有两样真存：`review.json` 的审核状态、批次记录的进度。
2. **不重写引擎里的规则**。量规校验用 `validate_rubric()`，加权用
   `aggregate_final_decisions`，配置加载用 `src/config/compiler.py`。前端不另写一份判定。
3. **不静默**。任何降级、跳过、丢弃、失效都要在界面上说出来。这是本仓库一以贯之的底线，
   决策票里几乎每一条都由它推出。

## 问题索引

| 想知道…… | 去哪张票 |
| --- | --- |
| 页面怎么组织、提交有哪些状态、列表筛什么 | [01 信息架构与状态机](issues/01-information-architecture.md) |
| 教师的改判存成什么样、重跑后怎么失效、汇总分怎么算 | [02 review.json 契约](issues/02-review-contract.md) |
| 指引长什么样、注入哪几步、引擎怎么改 | [03 guidance 契约与注入点](issues/03-guidance-contract.md) |
| 量规表单怎么校验、档数改了怎么办、指纹怎么算 | [04 量规编辑器](issues/04-rubric-editor.md) |
| 并发怎么排、上传归属怎么定、重启了怎么办 | [05 批次执行与上传](issues/05-batch-run-contract.md) |
| 有哪些路由、封套长什么样、路径怎么防穿越 | [06 后端 API 契约](issues/06-backend-api.md) |
| 审核详情页长什么样、双链怎么显示 | [07 审核详情页原型](issues/07-review-detail-prototype.md) |
| 导出为什么不做、将来重开从哪接 | [08 导出（出范围）](issues/08-export.md) |

## 实施顺序与依赖

引擎侧先行（纯函数、最好测），再立后端骨架，最后前端由配置面走到审核台。

```
10 引擎·指引注入 ─┐
11 引擎·指纹与聚合 ─┴─> 12 后端·骨架与配置面路由 ─> 13 后端·上传与批次 ─> 14 后端·审核视图与 review
                                  │                        │                    │
                                  v                        v                    v
                        15 前端·骨架与托管 ─> 16 前端·配置面   17 前端·材料与进度   18 前端·审核列表
                                                                                      │
                                                                                      v
                                                                              19 前端·审核详情页
```

**第一个可验收的整体**：10 → 12 → 15 → 16，跑完教师就能在界面上编量规和指引了，
引擎那边也真的会读它们。
