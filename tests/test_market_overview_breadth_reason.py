"""`market.get_overview` 的宽度失败原因必须自报（M32）。

背景：`_sentiment()` 的宽度分支只挑白名单字段（up/down/flat/zt/dt/date/...），
涨停池的 `unavailable_reason` 在 `_sentiment()` 里**被静默丢掉**。于是页面
「市场宽度」空态只剩一句「涨跌家数未返回」：

- 全A逐只行情取不到（源挂了）—— 该去修源；
- 非交易时段/盘前，宽度本来就还没算出来 —— 正常态。

两者读起来一模一样，用户无法判断该不该「刷新重试」。与 #716 催化报告、
M30 消息源、M31 短线情绪同构。

契约：
- 宽度确实失败时，`get_overview()` 必须带 `sentiment_unavailable_reason`；
- 宽度正常时该字段为空串（不是缺失，也不是 None）——调用方无需区分两态；
- 涨停池的原因**不**塞进这个字段（情绪区块自己会说，重复只会让人以为宽度也挂了）。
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


def _no_cache(monkeypatch):
    """绕过文件缓存：直接跑 build()，避免读到上一次的 overview 缓存。"""
    monkeypatch.setattr(
        market, "_cached", lambda key, fn, valid=bool: fn()
    )


def test_overview_reports_reason_when_breadth_unavailable(monkeypatch):
    _no_cache(monkeypatch)
    monkeypatch.setattr(market, "_breadth_counts", lambda: None)
    monkeypatch.setattr(
        market,
        "get_short_term_emotion",
        lambda: {"unavailable_reason": "涨停池取数失败（20261208）：东财 push2ex 未返回"},
    )
    monkeypatch.setattr(market, "_sectors", lambda: [])

    payload = market.get_overview()

    reason = payload.get("sentiment_unavailable_reason")
    assert reason, "宽度取不到时必须自报原因，不能只留空 sentiment"
    assert "涨停池" in reason


def test_overview_keeps_quiet_when_breadth_is_healthy(monkeypatch):
    """宽度正常 ⇒ 字段为空串。**不能**把涨停池的失败原因挂到宽度头上。"""
    _no_cache(monkeypatch)
    good = {
        "up": 2600,
        "down": 2100,
        "flat": 200,
        "total": 4900,
        "source": "东方财富全A逐只行情宽度",
        "coverage_complete": True,
        "as_of": "2026-12-08T14:30:00+08:00",
        "latest_source_at": "2026-12-08T14:30:00+08:00",
    }
    monkeypatch.setattr(market, "_valid_breadth", lambda value, current=None: bool(value))
    monkeypatch.setattr(market, "_breadth_counts", lambda: good)
    monkeypatch.setattr(
        market,
        "get_short_term_emotion",
        lambda: {"unavailable_reason": "涨停池取数失败（20261208）：东财 push2ex 未返回"},
    )
    monkeypatch.setattr(market, "_sectors", lambda: [])

    payload = market.get_overview()

    assert payload.get("sentiment_unavailable_reason") == "", (
        "宽度正常时不该带失败原因，实际 %r" % payload.get("sentiment_unavailable_reason")
    )
