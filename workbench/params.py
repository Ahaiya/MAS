"""路径参数的格式约束，三个路由文件共用一份。

这是信任边界的**第一道**（正则在入口拒绝，不靠下游函数碰巧报错）；第二道是
`workbench/paths.py` 里 `resolve()` 之后的根目录归属断言。两道缺一不可。

不放进 `paths.py`：那个模块不该认识 HTTP，它只管磁盘路径。"""

from __future__ import annotations

from typing import Any

from fastapi import Path as PathParam

from workbench.paths import SAFE_ID


def id_param() -> Any:
    """task / submission / dim / batch_id 的路径参数约束，路由拿它当默认值。

    **每次调用返回新实例**：FastAPI 会往这个对象上写参数名（alias），共用一个实例
    会让两个路径参数互相串味——`{task}` 拿到 `{dim}` 的值（真踩过）。
    不匹配的请求被 FastAPI 变成 422，走统一封套。"""
    return PathParam(pattern=SAFE_ID.pattern, min_length=1)
