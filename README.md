# MAS

量规化的评价引擎：输入「量规 + 数据包」，由双评委独立评分，分歧时仲裁，输出分数、证据编号和反馈。

数据包（`DataPackage`）由外部的文档解析服务产出，默认放在 `packages/{task}/{submission}/package.json`。术语见 [CONTEXT.md](CONTEXT.md)，开发约定见 [AGENTS.md](AGENTS.md)，设计决策见 [docs/adr/](docs/adr/)。

## 安装

```bash
uv sync
cp .env.example .env      # 填入各厂商的密钥
uv run scripts/cli.py config validate --task experiment
```

`config validate` 会检查仲裁策略、五套提示词、该任务下的所有量规以及 `model_config.yaml` 的结构。它不读取密钥，所以在没有 `.env` 的 CI 环境里也能运行。

## 使用

```bash
# 评价一个二级指标
uv run scripts/cli.py eval --task experiment --submission 2025213223 --dim a1

# 不传 --dim，评价该任务下的全部二级指标
uv run scripts/cli.py eval --task experiment --submission 2025213223

# 查看某次运行时发给模型的 prompt（不调用 LLM）
uv run scripts/cli.py prompt --task experiment --submission 2025213223 --dim d1 --code D1-1 --stage score
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--task` | 必填 | 任务 id，对应 `configs/tasks/<task>/` |
| `--submission` | 必填 | 提交标识，用来定位数据包 |
| `--dim` | 全部 | 二级指标，如 `a1` |
| `--configs` | `configs` | 配置根目录 |
| `--packages` | `packages` | 数据包根目录 |
| `--output-dir` | `artifacts` | 产物根目录 |

单个观测点评价失败时，只会记入 `run_trace.json` 的 `failed_codes`，不影响其他观测点。如果一个分都没有评出来，命令以非零退出码结束。

## 配置

| 文件 | 内容 |
|---|---|
| `.env` | 只放密钥的值，变量名按厂商命名，如 `DEEPSEEK_API_KEY` |
| `configs/model_config.yaml` | 各角色使用的 LangChain 集成（`client`）、模型、接口地址、密钥变量名、模型参数；`runtime` 段配置并发、超时、重试 |
| `configs/adjudication.yaml` | 仲裁触发阈值 |
| `configs/prompts/<stage>.yaml` | select、extraction、scoring、adjudication、feedback 五个阶段的提示词 |
| `configs/tasks/<task>/dimension/<dim>_rubric.yaml` | 量规，一个二级指标一份 |
| `configs/tasks/<task>/guidance.yaml` | 评阅指引，可以不写 |

## 产物

```text
artifacts/{task}/{submission}/{dim}/
├── feedback.json        # 二级指标分、各观测点的最终分与来源、证据编号、文字反馈
├── rater_chains.json    # 双链各自的选段、证据、分数与理由，以及最终决策
└── run_trace.json       # 每次 LLM 调用的耗时与 token、失败的观测点、指纹
```

`packages/`、`artifacts/`、`data/` 含有学生材料，不进版本库。
