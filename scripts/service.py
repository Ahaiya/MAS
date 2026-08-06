#!/usr/bin/env python3
"""MAS 教师工作台的常驻服务入口。

用法：
  python scripts/service.py                    # 教师使用态，浏览器开 http://127.0.0.1:8000
  python scripts/service.py --port 8080 --reload

与 `cli.py` 分开的理由：一次性命令与常驻进程不同居。`cli.py` 一个字都不动。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import uvicorn
from dotenv import load_dotenv

from workbench.app import create_app
from workbench.deps import set_workspace
from workbench.paths import Workspace


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="MAS 教师工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认只开本机")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="开发态热重载")
    parser.add_argument("--root", type=Path, default=_PROJECT_ROOT, help="仓库根目录")
    args = parser.parse_args(argv)

    # 解析与评价都要读 .env 里的凭证；服务起来之前先加载，别等到跑批次才发现没配。
    load_dotenv()

    root: Path = args.root
    set_workspace(
        Workspace(
            configs_root=root / "configs",
            packages_root=root / "packages",
            artifacts_root=root / "artifacts",
            batches_root=root / "batches",
        )
    )

    # workers 写死 1，且不给命令行开这个口子：批次线程池与队列活在**进程内**，
    # 多开一个 worker 就会各有一份池、各有一份队列，两个进程抢同一批任务、
    # 各写各的 batches/*.json。这是个改一个数字就静默出错的地方。
    uvicorn.run(
        create_app() if not args.reload else "workbench.app:create_app",
        factory=args.reload,
        host=args.host,
        port=args.port,
        workers=1,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
