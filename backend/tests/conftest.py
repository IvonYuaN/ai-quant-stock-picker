"""backend 测试全局夹具：隔离网络依赖。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "backend"))


@pytest.fixture(autouse=True)
def _disable_ex_right_guard(monkeypatch):
    """除权除息保护会额外拉一次复权行情：测试默认关闭，专项用例自行开启。"""
    import live_risk_service

    monkeypatch.setattr(live_risk_service, "EX_RIGHT_GUARD_ENABLED", False)


@pytest.fixture(autouse=True)
def _isolate_emotion_history(tmp_path, monkeypatch):
    """#394：``_emotion_assessment`` 成功后会把快照写进 emotion_history。

    不隔离的话，集成用例（test_emotion_model 等）会把测试数据写进
    **真实数据根**（env 未设时回落仓库根）——测试污染生产目录。
    专项用例（test_emotion_history）自己的夹具会覆盖本夹具。
    """
    import emotion_history

    monkeypatch.setattr(emotion_history, "emotion_history_dir", lambda: tmp_path)
