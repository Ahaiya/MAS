"""应用装配：前端托管与入口。"""

import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from workbench.app import create_app

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_missing_dist_says_so_instead_of_404(tmp_path: Path) -> None:
    """dist 还没构建时后端照跑（开发态前端在 vite 那边），但根路径要说清是怎么回事，
    而不是给一个 404 让人以为服务没起来。"""
    client = TestClient(create_app(frontend_dist=tmp_path / "nope"))

    response = client.get("/")

    assert response.status_code == 200
    assert "vite" in response.json()["message"]


def test_built_dist_is_served_with_spa_fallback(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=app></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    client = TestClient(create_app(frontend_dist=dist))

    assert client.get("/assets/app.js").text == "console.log(1)"
    # 前端路由（/review/2025213289）没有对应文件，回退到 index.html
    assert "<div id=app>" in client.get("/review/2025213289").text


def test_service_entry_boots_far_enough_to_parse_args() -> None:
    """入口能 import 到 workbench（自注入 sys.path 那一段真的管用）。"""
    result = subprocess.run(
        [sys.executable, str(_PROJECT_ROOT / "scripts" / "service.py"), "--help"],
        capture_output=True,
        text=True,
        cwd=_PROJECT_ROOT,
    )

    assert result.returncode == 0
    assert "教师工作台" in result.stdout
