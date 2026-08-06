"""工作台路由测试的公共装置：一份 tmp_path 下的 Workspace + TestClient。"""

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from workbench.app import create_app
from workbench.batch_runner import BatchRunner
from workbench.deps import get_runner, get_workspace
from workbench.paths import Workspace

_RUBRIC: Dict[str, Any] = {
    "dim_id": "a1",
    "dim_name": "A1 复杂问题的识别和界定",
    "indicator_description": "考察学生识别关键变量的能力。",
    "scale": {"min": 1, "max": 4, "levels": {"4": "优秀", "3": "良好", "2": "合格", "1": "待改进"}},
    "dimensions": [
        {
            "code": "A1-1",
            "name": "关键变量识别的全面性",
            "weight": 0.6,
            "anchors": {"4": "四档", "3": "三档", "2": "二档", "1": "一档"},
        },
        {
            "code": "A1-2",
            "name": "边界条件的界定",
            "weight": 0.4,
            "anchors": {"4": "四档", "3": "三档", "2": "二档", "1": "一档"},
        },
    ],
}


@pytest.fixture
def rubric() -> Dict[str, Any]:
    """一份最小合法量规（两个观测点，权重 0.6/0.4）。每个用例拿到独立副本。"""
    return copy.deepcopy(_RUBRIC)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    space = Workspace(
        configs_root=tmp_path / "configs",
        packages_root=tmp_path / "packages",
        artifacts_root=tmp_path / "artifacts",
        batches_root=tmp_path / "batches",
    )
    (space.configs_root / "tasks" / "t1" / "dimension").mkdir(parents=True)
    return space


@pytest.fixture
def client(workspace: Workspace) -> TestClient:
    app = create_app(frontend_dist=Path("does-not-exist"))
    # 两个都要换：批次登记处不换的话，用例会把 batches/*.json 写到真的仓库里。
    runner = BatchRunner(workspace)
    app.dependency_overrides[get_workspace] = lambda: workspace
    app.dependency_overrides[get_runner] = lambda: runner
    return TestClient(app, raise_server_exceptions=False)
