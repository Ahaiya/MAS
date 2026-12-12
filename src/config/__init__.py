"""配置加载与校验：把 configs/ 下的 YAML 读成契约层的不可变模型。

- `compiler`: 量规、指引、仲裁策略、提示词的加载（`Rubric`/`Guidance`/`AdjudicationPolicy`）
- `errors`: 把 pydantic 校验错误格式化为中文「文件 + 字段 + 原因」
"""
