# MAS

量规化的评价引擎：双评委独立评分 + 分歧仲裁，证据以单元编号锚定。

引擎只认「量规 + 数据包（DataPackage）」。数据包由外部的文档解析服务产出，按约定放在
`packages/{task}/{submission}/package.json`；引擎不关心它从哪来。


## 快速开始

```bash
uv sync                       # 建 .venv，装依赖（含 dev 组）
cp .env.example .env          # 填入厂商密钥
uv run scripts/cli.py config validate --task experiment
```

`config validate` 走一遍配置：仲裁策略、五套 prompt、该任务下每个二级指标的量规、
model_config 的结构。刻意不建 provider、不读密钥，所以没有 `.env` 也能在 CI 里跑。

CLI 是单文件 `scripts/cli.py`，文件头自注入 `sys.path`，不需要安装 console_scripts。
不用 uv 的话走 venv 里的解释器：`.venv/bin/python scripts/cli.py --help`。


## 评价

```bash
# 评单个二级指标
uv run scripts/cli.py eval --task experiment --submission 2025213223 --dim a1

# 不传 --dim：评该任务下全部二级指标
uv run scripts/cli.py eval --task experiment --submission 2025213223
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--task` | 无，必填 | 任务 id，对应 `configs/tasks/<task>/`；漏传即报错并列出可选任务 |
| `--submission` | 无，必填 | 提交标识（学号）；按约定去 `packages/<task>/<submission>/package.json` 找包 |
| `--dim` | 全部二级指标 | 二级指标（如 `a1`） |
| `--configs` | `configs` | 配置根目录 |
| `--packages` | `packages` | 数据包根目录 |
| `--output-dir` | `artifacts` | 产物落盘根目录 |

执行流：读数据包 → 双链独立评价（select → extract → score，两个评委各跑一遍）→ 分歧时
Rater3 仲裁 → 生成反馈。一个观测点评价失败只记入 `run_trace.json` 的 `failed_codes`，
不影响其余观测点；一个分都没评出来时退出码非零。

回看某次运行发给模型的 prompt（不调 LLM）：

```bash
uv run scripts/cli.py prompt --task experiment --submission 2025213223 --dim d1 [--code D1-1] [--stage score]
```


## 配置

**`.env` 只装凭证值，其余一切都在 yaml**。任何一侧缺失都直接报错，不互相兜底。

| 文件 | 管什么 |
|---|---|
| `.env` | 只有密钥值，变量名按**厂商**取（`DEEPSEEK_API_KEY`），不按角色取 |
| `configs/model_config.yaml` | 各角色的模型、api_base、密钥的**变量名**、温度；以及并发/超时/重试（`runtime` 段） |
| `configs/adjudication.yaml` | 仲裁触发条件：两个整数 |
| `configs/tasks/<task>/` | 一个任务一套量规 `dimension/<dim>_rubric.yaml`，可选评阅指引 `guidance.yaml` |
| `configs/prompts/` | select / extraction / scoring / adjudication / feedback 五套提示词，文件名即阶段名 |

没有 bundle 文件——配置路径全部由约定固定。任务用 `--task` 在调用现场指定，不写在
配置里：改一个 tracked 文件来切任务，每次实验都会带一个脏 diff。

领域术语（二级指标 / 观测点 / 编号锚点 / 一致与仲裁……）见 [CONTEXT.md](CONTEXT.md)。


## 产物

```
artifacts/{task}/{submission}/{dim}/
├── feedback.json         # 最终分 + 雷达 + 证据编号 + 文字反馈；source 区分 consensus / adjudicated
├── rater_chains.json     # 审计：双链各自的选段、证据、评分 + 最终决策
└── run_trace.json        # 调用轨迹（成本/性能）、失败被隔离的观测点、量规/分数/指引指纹
```

数据包是**输入**（`packages/`），评价产出是**输出**（`artifacts/`），两者分开：后者觉得
不对随时整个删掉重跑。`packages/`、`artifacts/` 与 `data/` 都不入版本库（学生材料以学号
命名，隐私敏感）。
