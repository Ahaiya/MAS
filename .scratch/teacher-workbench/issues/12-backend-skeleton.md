# 后端·骨架、路径安全与配置面路由

Type: impl
Status: closed
Depends on: 10, 11
Spec: ../spec.md ｜ 决策: 06-backend-api.md, 04-rubric-editor.md

## 做什么

1. 新建顶层 `workbench/` 包；`scripts/service.py` 做入口（照 `cli.py` 自注入 `sys.path`）。
   `pyproject.toml` 的 `include` 加 `workbench*`；新增依赖 `fastapi`、`uvicorn`、
   `python-multipart`、`ruamel.yaml`，**全进主依赖**。
2. **响应封套** `{ok, data, error}`，全局异常处理把 `ConfigCompileError` 的**中文原文**
   原样放进 `error.message`，不改写不英文化。
3. **路径安全**（新的信任边界）：`task`/`submission`/`dim` 用 pydantic 定死
   `^[A-Za-z0-9_-]+$`、非空、不以 `.` 开头，**入口即拒**；所有落盘路径只经一个共用的构造
   函数，它再做 `resolve()` 后的根目录归属断言。正则 + 断言两道。
4. **配置面路由**：tasks 列表/新建（无重命名无删除）、rubrics 增删改查 + `impact`、
   guidance 读写、parse-config 读写。清单见决策票 06。
5. 保存量规：先 `validate_rubric()`，过了才用 **ruamel.yaml round-trip** 写回
   （保住注释与块标量风格）。
6. **uvicorn 写死 `workers=1`** 并在代码里注明原因（批次池在进程内，多 worker 会各有一份）。

## 验收

- `../../etc/passwd`、`a/b`、`.hidden` 之类的 task/submission 一律 4xx，且**没有任何文件系统
  访问发生**。
- 存一份权重和不为 1 的量规 → 拒绝，返回的中文错误与 CLI 报的是同一句。
- 存一份合法量规 → 文件里的中文注释与 `>` 折叠标量**原样还在**。
- `import src` 在 `workbench/` 里到处都有；`grep -r "import workbench" src/` **零命中**。
