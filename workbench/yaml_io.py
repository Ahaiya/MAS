"""写回 yaml 而不毁掉人写的东西。

`configs/` 下的 yaml 是人写的：中文注释、`>` 折叠标量、精心排的键序。
`yaml.safe_dump` 会把这些统统抹平——教师在界面上存一次，文件就换了个模样，
注释没了，diff 全是噪声。所以写回一律走 ruamel 的 round-trip：加载原文档，
把新值**就地**并进去，只动真正变了的键。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from ruamel.yaml import YAML

# `typ="rt"` 才是 round-trip 模式（保注释、保引号、保标量风格）。
_yaml = YAML(typ="rt")
_yaml.preserve_quotes = True
# 锚点与指引都是长中文段落，默认 80 列会把它们折断成一堆续行。
_yaml.width = 4096


def load_document(path: Path) -> Any:
    """按 round-trip 模式加载（返回的容器带着注释，别当普通 dict 传出去）。"""
    return _yaml.load(path.read_text(encoding="utf-8"))


def dump_document(path: Path, document: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        _yaml.dump(document, handle)
    return path


def write_preserving(path: Path, data: Dict[str, Any]) -> Path:
    """**整份替换**：data 是这个文件的全部内容，原文里 data 没有的键会被删掉。

    量规与指引用它——教师删掉一个观测点，文件里就该少一个。只想改其中一段的
    （如 `parse.yaml` 的 options），自己 `load_document` + `merge_into` 那一段，
    别把整份文档交给它。"""
    if path.exists():
        document = load_document(path)
        merge_into(document, data)
    else:
        document = data
    return dump_document(path, document)


def merge_into(target: Any, source: Any) -> None:
    """把 source 的值就地并进 target（一个 ruamel 文档）。

    **有意的就地修改**：target 是刚从磁盘读出来、马上要写回去的文档对象，注释与
    标量风格都挂在它身上——重建一份新对象等于把它们全丢了。调用方刚加载完就写回，
    没有别人持有这个对象。

    只动变了的键：删掉 source 里没有的，加上 source 里新增的，其余原样保留（连同
    挂在它们上面的注释）。列表按下标对齐——观测点的顺序就是教师在界面上看到的顺序。"""
    if isinstance(target, dict) and isinstance(source, dict):
        for key in [k for k in target if k not in source]:
            del target[key]
        for key, value in source.items():
            if key in target and isinstance(target[key], (dict, list)):
                merge_into(target[key], value)
            else:
                target[key] = value
    elif isinstance(target, list) and isinstance(source, list):
        del target[len(source):]
        for index, value in enumerate(source):
            if index >= len(target):
                target.append(value)
            elif isinstance(target[index], (dict, list)):
                merge_into(target[index], value)
            else:
                target[index] = value


def plain(data: Any) -> Any:
    """ruamel 的容器类型转成朴素 dict/list，好让 FastAPI 直接序列化。

    键一律转成 str：JSON 的对象键只能是字符串（档位键在 yaml 里是整数）。"""
    if isinstance(data, dict):
        return {str(key): plain(value) for key, value in data.items()}
    if isinstance(data, list):
        return [plain(item) for item in data]
    return data
