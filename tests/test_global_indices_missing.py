"""`/api/global/indices` 部分缺失必须自报缺了哪几个（M33）。

背景：`gstock.global_indices()` 的 docstring 写着「源无的档跳过」，补取一次仍拿不到
就**如实少一档**返回。于是 5 个指数只拿到 3 个时，接口仍是 200 + 3 行 ——
页面上只是「少了两张卡」，读起来像「这个源只提供三个指数」。

docstring 那句话对「源本来就不提供这一档」成立，对「这次没取到」是假话，
而两种情况在 payload 里长得完全一样。与 #716 / M30 / M31 / M32 同构。

契约：
- 缺档时信封带 `unavailable_reason`，并**逐一点名**缺了哪几个（中文名）；
- 5 档齐全时**不带**该字段（空列表 ≠ 有原因）；
- 非 list 输入（异常形状）交给 `is_complete` 的 fail-closed 兜，这里不编原因。
"""
from __future__ import annotations

import os
import sys

_BACKEND_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"
)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

import gstock  # noqa: E402  —— 必须在补完 sys.path 之后导入


def _row(key: str, name: str, region: str) -> dict:
    return {"key": key, "name": name, "region": region, "price": 1.0,
            "change_pct": 0.0, "as_of": None}


def test_missing_indexes_names_each_absent_one():
    rows = [_row("dji", "道琼斯", "美股"), _row("spx", "标普500", "美股")]

    missing = gstock.missing_indexes(rows)

    assert "恒生指数" in missing and "恒生科技" in missing and "纳斯达克" in missing
    assert "道琼斯" not in missing and "标普500" not in missing
    assert len(missing) == 3


def test_missing_indexes_is_empty_when_all_present():
    rows = [_row(idx["key"], idx["name"], idx["region"]) for idx in gstock._INDICES]

    assert gstock.missing_indexes(rows) == []


def test_missing_indexes_ignores_non_list_input():
    """异常形状（None / dict）不编原因 —— `is_complete` 的 fail-closed 会处理它。"""
    assert gstock.missing_indexes(None) == []
    assert gstock.missing_indexes({"dji": 1}) == []


def test_is_complete_still_fail_closed_on_partial():
    """补这条只是为了钉住「两个函数的判定不能分叉」。"""
    rows = [_row("dji", "道琼斯", "美股")]
    assert gstock.is_complete(rows) is False
    assert gstock.missing_indexes(rows) != []


def test_endpoint_reports_missing_indexes_in_envelope(monkeypatch):
    """端点层：缺档时信封带 `unavailable_reason`，齐全时不带。"""
    import app as backend_app
    from fastapi.testclient import TestClient

    client = TestClient(backend_app.app)
    rows = [_row("dji", "道琼斯", "美股")]
    monkeypatch.setattr(backend_app.market, "get_global_indices", lambda: rows)

    body = client.get("/api/global/indices").json()

    assert [r["key"] for r in body["data"]] == ["dji"]
    reason = body.get("unavailable_reason") or ""
    assert "恒生指数" in reason and "纳斯达克" in reason, (
        "部分缺失必须逐一点名，实际 %r" % reason
    )

    monkeypatch.setattr(
        backend_app.market,
        "get_global_indices",
        lambda: [_row(i["key"], i["name"], i["region"]) for i in gstock._INDICES],
    )
    assert "unavailable_reason" not in client.get("/api/global/indices").json()
