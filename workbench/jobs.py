"""一条批次任务具体干什么：解析一份提交，或评价一个（提交, 二级指标）。

两个工厂都返回 `ItemRunner`：抛异常 = 这条失败，返回 False = 这条被跳过。
**幂等就在这里**：默认跳过已有产物，所以「只重跑失败的那几个」不需要任何特殊机制，
它就是重新发起一次的默认行为。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from src.contracts.package import DataPackage
from src.engine import Engine
from src.parse.config import load_parse_config, require_credentials
from src.parse.docmind import sdk_caller
from src.parse.pipeline import package_path, parse_submission
from workbench.batch_runner import ItemRunner
from workbench.envelope import NotFoundError
from workbench.paths import Workspace

# 界面上不参与解析的垃圾文件。忽略要**可见**（清单里显示忽略了几个），不静默。
IGNORED_NAMES = {".DS_Store", "Thumbs.db"}
IGNORED_DIRS = {"__MACOSX"}


def source_files(workspace: Workspace, task: str, submission: str) -> List[Path]:
    """一份提交里真正要送去解析的文件（排除垃圾文件与隐藏文件）。"""
    source = workspace.source_dir(task, submission)
    if not source.exists():
        return []
    return sorted(
        path
        for path in source.rglob("*")
        if path.is_file()
        and path.name not in IGNORED_NAMES
        and not path.name.startswith(".")
        and not any(part in IGNORED_DIRS for part in path.parts)
    )


def load_package(workspace: Workspace, task: str, submission: str) -> DataPackage:
    path = package_path(workspace.packages_root, task, submission)
    if not path.exists():
        raise NotFoundError(f"找不到数据包：{path}。这份提交还没解析过。")
    return DataPackage.from_dict(json.loads(path.read_text(encoding="utf-8")))


def make_parse_runner(workspace: Workspace, task: str, *, force: bool) -> ItemRunner:
    """解析一份提交。**重新解析要重新付费**，所以 force 之外一律跳过已有产物。"""
    config = load_parse_config(workspace.parse_config_file())
    credentials = require_credentials()  # 凭证缺失当场报错，不等跑起来才失败
    call = sdk_caller(config, credentials)

    def run(submission: str, dim: Optional[str] = None) -> bool:
        if not force and package_path(workspace.packages_root, task, submission).exists():
            return False
        files = source_files(workspace, task, submission)
        if not files:
            raise NotFoundError(
                f"提交 {submission} 的 source/ 下没有可解析的文件——先上传材料。"
            )
        # 任一文件失败 → 整份提交失败（SubmissionParseError 里逐个文件写明原因）。
        parse_submission(
            files,
            task=task,
            submission=submission,
            packages_root=workspace.packages_root,
            config=config,
            call=call,
            force=force,
        )
        return True

    return run


def make_eval_runner(workspace: Workspace, task: str, *, force: bool) -> ItemRunner:
    """评价一个（提交, 二级指标）。

    **每条任务各建一个 Engine**：Engine 的 trace 收集器挂在 provider 上，一个
    `_evaluate_one` 开头会把 provider 里攒着的记录全 drain 掉——同一个 Engine 被
    多个线程同时用，各自的 stage_traces 会串味。建一个 Engine 只是几次 yaml 读，
    相对一个二级指标 4 分钟的 LLM 时间可以忽略。"""

    def run(submission: str, dim: Optional[str] = None) -> bool:
        assert dim is not None, "评价任务的粒度是（提交, 二级指标），dim 不能为空"
        feedback = workspace.dim_artifact_dir(task, submission, dim) / "feedback.json"
        if not force and feedback.exists():
            return False
        package = load_package(workspace, task, submission)
        engine = Engine.from_configs(
            workspace.configs_root,
            task,
            output_dir=workspace.artifacts_root,
            # 并发全部发生在批次层，引擎内部串行——否则两层相乘，教师看到的旋钮
            # 与真实的同时调用数对不上。
            max_workers=1,
        )
        engine.evaluate(package, dim=dim)
        return True

    return run
