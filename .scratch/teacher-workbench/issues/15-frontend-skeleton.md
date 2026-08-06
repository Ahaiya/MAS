# 前端·工程骨架、托管与四页签壳

Type: impl
Status: closed
Depends on: 12
Spec: ../spec.md ｜ 决策: 06-backend-api.md, 01-information-architecture.md

## 做什么

1. `frontend/`：Vue 3 + Vite + Element Plus。**`dist/` 提交入库**（教师不装 node），
   用 `.gitattributes` 标 `linguist-generated` 折叠 diff。
2. `service.py` 托管 `dist/`，SPA 回退到 `index.html`；`/api/*` 走路由。
3. 开发态：`vite dev` 用 **proxy** 把 `/api` 转到后端，**不开 CORS**。
4. 导航壳：首屏 task 列表 → 进入工作区后四页签（量规 / 评阅指引 / 材料与进度 / 审核）。
   **当前 task 走路由参数，不做隐形全局状态**。
5. 统一的封套解包与错误提示：`error.message` 是中文原文，直接展示。

## 验收

- 全新机器上 `uv sync` + `python scripts/service.py` 即可打开界面，**不需要 node**。
- 刷新任意页面不 404（SPA 回退生效）。
- 后端返回的中文校验错误在界面上原样可见。
