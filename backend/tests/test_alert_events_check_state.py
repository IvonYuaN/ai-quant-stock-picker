"""M34：提醒事件簿损坏时，「检查状态未知」不能被读成「从未检查」。

## 缺口

`backend/alert_events.py::_save()` 每次写入都会先从磁盘回读 `last_checked_at` /
`last_check` 再整份重写。`_load()` 在文件损坏时返回 `[]`（另存 `.corrupt` 保留现场），
但那个保护只挡住了「读到什么」，**没挡住「随后用空簿整份重写」**：回读得到 `None`，
写回去就把「最近一次检查」抹成 `null`。

前端 `AlertInbox` 把 `last_checked_at === null` 读成「尚未检查」，并印出
「持仓已就绪，今天尚未完成检查 / 运行一次持仓检查」—— 用户以为系统从没跑过，
而真相是事件簿坏了、检查结果丢失。与 #716 / M28 / M30 / M31 / M32 / M33 同构。

## 修法

1. `_read_doc()` 返回 `(events, damaged)`，把「读不出来」显式交给写入方；
   异常捕获用 `ValueError`（`UnicodeDecodeError` 是它的子类，不是 `JSONDecodeError`）。
2. `_save()` 在 `damaged` 时写 `check_state_damaged: true`，不把 `None` 当成事实。
3. `_read_field()` 用 `_DAMAGED` 哨兵区分「读不出来」与「确实没有」；
   `check_state_damaged()` 对外的布尔出口。
4. `GET /api/alerts` 的 `data` 带 `check_state_damaged`；前端 `AlertData` 承载，
   `AlertInbox` 印「状态未知（事件簿损坏）」而不是「尚未检查」。
"""
from __future__ import annotations

import json

import pytest


def _events(alert_events):
    return alert_events


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """把事件簿钉到 tmp，避免污染本机/其它用例的 runtime 目录。"""
    import alert_events

    monkeypatch.setattr(alert_events, "CACHE_DIR", str(tmp_path))
    return alert_events


def test_corrupt_store_is_not_silently_overwritten_as_never_checked(store) -> None:
    """损坏的簿被 `_save()` 重写后，必须留下「检查状态损坏」的痕迹，而不是干净的 null。"""
    path = store._file()
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"version": 1, "events": [{"id": "x"')  # 半截 JSON

    # 一次正常的事件簿写入（用户点「忽略」就会走到这里）
    store._save([])

    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    assert doc["check_state_damaged"] is True, (
        "损坏后重写必须标记 check_state_damaged，否则 last_checked_at=null 会被读成「从未检查」"
    )
    assert store.check_state_damaged() is True


def test_healthy_store_reports_not_damaged(store) -> None:
    """正常簿（包括「确实从未检查」）不能被误报成损坏 —— 反向也必须成立。"""
    store.mark_checked({"checked": ["600000:POSITION"], "skipped": []})
    assert store.check_state_damaged() is False
    assert store.last_checked_at() is not None


def test_empty_but_valid_store_is_not_damaged(store) -> None:
    """首写之后（last_checked_at 为 null 但文件合法）是「确实没检查过」，不是损坏。"""
    store._save([])
    assert store.check_state_damaged() is False
    assert store.last_checked_at() is None


def test_unreadable_encoding_is_treated_as_damaged(store) -> None:
    """非法编码是 `UnicodeDecodeError`（`ValueError` 子类，**不是** `JSONDecodeError`）。

    只捕 `JSONDecodeError` 的写法会漏掉它，让「读不出来」冒成崩溃或静默变空簿。
    """
    path = store._file()
    with open(path, "wb") as f:
        f.write(b'{"version": 1, "events": [], "last_checked_at": "\xff\xfe"}')

    assert store.check_state_damaged() is True
    store._save([])
    with open(path, encoding="utf-8") as f:
        assert json.load(f)["check_state_damaged"] is True


def test_endpoint_exposes_check_state_damaged(monkeypatch, store) -> None:
    """`GET /api/alerts` 的 `data` 必须带这个标记，前端才有依据换文案。"""
    from fastapi.testclient import TestClient

    import app as backend_app

    client = TestClient(backend_app.app)
    body = client.get("/api/alerts").json()
    assert body["data"]["check_state_damaged"] is False, "正常簿不该报损坏"

    with open(store._file(), "w", encoding="utf-8") as f:
        f.write("{not json")
    body = client.get("/api/alerts").json()
    assert body["data"]["check_state_damaged"] is True
    assert body["data"]["last_checked_at"] is None
