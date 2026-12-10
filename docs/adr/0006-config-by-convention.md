# ADR-0006 配置按约定组织

## 背景

配置文件之间如果靠引用互相关联（bundle 或引用解析），会让"实际生效的配置是什么"变得难以追查。如果把任务写在被版本库跟踪的配置文件里，每次切换任务都会留下一个脏 diff，多个任务并行时还会互相冲突。

## 决定

- 配置路径全部由约定固定：`configs/model_config.yaml`、`configs/adjudication.yaml`、`configs/prompts/<stage>.yaml`、`configs/tasks/<task>/rubric.yaml`（见 ADR-0008）、`configs/tasks/<task>/guidance.yaml`。
- 任务由调用方在调用时指定（CLI 用 `--task`），不写进任何配置文件。
- 凭证属于厂商账号，不属于评委角色：环境变量按厂商命名（如 `DEEPSEEK_API_KEY`），多个角色可以共用同一个凭证。
- `configs/` 只放程序会读的文件；不放手写模板，需要参照时直接复制一份正在使用的真实量规。

## 后果

- 换一个任务不需要改任何被跟踪的文件。
- 将来做 API 服务时，量规可能直接由请求带入，`configs/` 的约定只是其中一种来源（见重构计划 3.1）。
