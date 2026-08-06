"""教师工作台的应用层：HTTP 路由、批次执行、上传落盘、契约转换。

**依赖方向是物理事实，不是自律**：`workbench` 可以 `import src`，`src/` 里不存在
任何 `import workbench`。引擎保持纯净，以后同事接服务端时该拿走哪一块也一目了然。

这里不重写任何一条引擎的规则：量规校验用 `validate_rubric()`，配置加载用
`src/config/compiler.py`，加权用 `src/policies/aggregation.py`。前端更不另写一份。

包名取 `workbench`（产品名）而非 `web`/`service`（传输方式）：里面不只有 HTTP。"""
