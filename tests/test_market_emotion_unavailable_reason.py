"""`market._emotion` 的四种「没有情绪数据」原因必须可区分（M31）。

背景：`/api/market/emotion` 在涨停池取不到、炸板池/跌停池取不到时都曾 `return {}`，
HTTP 仍是 200。前端 `useMarketData` 的 `failedSections` 只认接口抛错，这类
「200 + 空载荷」落不到它头上，页面就走 `EmptyState` 写「非交易日或盘前常见」——
把源故障说成正常态（与 #716 催化报告、M30 消息源同构）。

契约：
- 取数失败（`None`）→ 空对象 + `unavailable_reason`（说清是哪一步、哪一天）；
- 八天都成功返回但池子全空 → **纯空对象**，不带 `unavailable_reason`
  （长假/停市是「确实没有」，不是失败）。
"""
from __future__ import annotations

import os
import sys

_BACKEND_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"
)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

import market  # noqa: E402  —— 必须在补完 sys.path 之后导入


def _patch_pools(monkeypatch, mapping):
    """按 endpoint 名打桩 `em_zt_topic_pool`；mapping 的值可以是 list 或 None。"""

    def fake(endpoint, date, sort="fbt:asc"):
        value = mapping.get(endpoint, [])
        if callable(value):
            return value(date)
        return value

    monkeypatch.setattr(market.astock, "em_zt_topic_pool", fake)


def test_emotion_reports_zt_pool_failure_when_source_unreachable(monkeypatch):
    _patch_pools(monkeypatch, {"getTopicZTPool": None})

    payload = market._emotion()

    assert payload.get("unavailable_reason"), "取数失败必须自报原因，不能只回空对象"
    assert "涨停池" in payload["unavailable_reason"]
    # 不能顺手编出计数：没有池子就没有计数
    assert "zt_count" not in payload


def test_emotion_reports_zb_dt_failure_when_partial_pool_missing(monkeypatch):
    _patch_pools(
        monkeypatch,
        {
            "getTopicZTPool": [{"c": "600000", "lbc": "2"}],
            "getTopicZBPool": None,
            "getTopicDTPool": [],
            "getYesterdayZTPool": [],
        },
    )

    payload = market._emotion()

    assert "炸板池" in payload.get("unavailable_reason", "")
    # 跌停池这次是「成功返回空」，不该被算进失败名单
    assert "跌停池" not in payload.get("unavailable_reason", "")


def test_emotion_stays_silent_when_all_pools_succeed_but_empty(monkeypatch):
    """八天全部成功返回空 = 长假/停市，这是「确实没有」，不能报成失败。"""
    _patch_pools(monkeypatch, {"getTopicZTPool": []})

    payload = market._emotion()

    assert payload == {}, f"确实为空时必须是纯空对象，实际 {payload!r}"


def test_emotion_success_has_no_unavailable_reason(monkeypatch):
    _patch_pools(
        monkeypatch,
        {
            "getTopicZTPool": [{"c": "600000", "lbc": "3", "n": "浦发银行"}],
            "getTopicZBPool": [],
            "getTopicDTPool": [],
            "getYesterdayZTPool": [],
        },
    )

    payload = market._emotion()

    assert payload.get("zt_count") == 1
    assert "unavailable_reason" not in payload
