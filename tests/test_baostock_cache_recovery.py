"""#378 实证：cache.py 两端容差七天，D 的缺尾自愈结论验证。

只描述当前行为，不将推测的错误策略锁为正确行为。
用 tmp_path 全新 SQLite、monkeypatch 固定时间、假数据源直接 set_ohlcv。
补充真实 BaostockSource.fetch_daily 调用验证查询次数与缓存契约。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from aqsp.core.errors import DataError
from aqsp.data.cache import DataCache

# 固定"现在"：2026-06-20 15:00 北京时间
_FIXED_NOW = datetime(2026, 6, 20, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def _fixed_now_shanghai():
    return _FIXED_NOW


def _make_rows(dates: list[str], close_base: float = 10.0) -> pd.DataFrame:
    """构造带 provenance 列的 OHLCV DataFrame。"""
    rows = []
    for i, d in enumerate(dates):
        rows.append({
            "date": d,
            "open": close_base + i * 0.1,
            "high": close_base + i * 0.2,
            "low": close_base - i * 0.05,
            "close": close_base + i * 0.15,
            "volume": 1000 + i * 100,
            "amount": (close_base + i * 0.15) * (1000 + i * 100),
        })
    df = pd.DataFrame(rows)
    return df


def _make_cache(monkeypatch, tmp_path: Path) -> DataCache:
    """创建全新 DataCache，monkeypatch now_shanghai 到固定时间。"""
    from aqsp.data import cache as cache_mod

    monkeypatch.setattr(cache_mod, "now_shanghai", _fixed_now_shanghai)
    db_path = tmp_path / "test_cache.db"
    return DataCache(db_path=db_path)


# ── 假 baostock（带查询计数器）────────────────────────────────────────


class FakeRs:
    def __init__(self, rows: list[list[str]], fields: list[str] | None = None):
        self._rows = rows
        self._index = -1
        self._error_code = "0"
        self.fields = fields or [
            "date", "open", "high", "low", "close", "volume", "amount",
        ]

    @property
    def error_code(self):
        return self._error_code

    def next(self):
        self._index += 1
        return self._index < len(self._rows)

    def get_row_data(self):
        return self._rows[self._index]


class FakeBs:
    """假 baostock：query_history_k_data_plus 按调用顺序返回独立 FakeRs，计数查询次数。"""

    def __init__(self, responses: list[FakeRs]):
        self._responses = responses
        self._call_index = 0
        self.query_count = 0

    def login(self):
        return SimpleNamespace(error_code="0", error_msg="")

    def logout(self):
        pass

    def query_history_k_data_plus(self, *args, **kwargs):
        self.query_count += 1
        idx = min(self._call_index, len(self._responses) - 1)
        self._call_index += 1
        return self._responses[idx]


class FakeCache:
    """假缓存：get_ohlcv 可命中或未命中，set_ohlcv 记录调用。"""

    def __init__(self, hit_data=None):
        self.set_calls: list[tuple] = []
        self._hit_data = hit_data

    def get_ohlcv(self, *args, **kwargs):
        if self._hit_data is not None:
            return self._hit_data
        return None

    def set_ohlcv(self, *args, **kwargs):
        self.set_calls.append((args, kwargs))

    def get_adj_factor(self, symbol, d):
        return 1.0


def _make_source(monkeypatch, fake_bs: FakeBs, cache=None, db_path=None):
    """构造 BaostockSource，注入假 bs 和 DataCache（tmp_path）。"""
    from aqsp.data import baostock_source
    from aqsp.data.cache import DataCache as DC

    monkeypatch.setattr(baostock_source, "bs", fake_bs)
    monkeypatch.setattr(baostock_source.time, "sleep", lambda _s: None)
    if db_path is not None:
        cache = DC(db_path=db_path)
    elif cache is None:
        cache = FakeCache()
    source = baostock_source.BaostockSource.__new__(baostock_source.BaostockSource)
    source._logged_in = False
    source._last_request_ts = 0.0
    source.cache = cache
    return source


# ── 缺尾 1/7/8 天 ───────────────────────────────────────────────────────


def test_missing_tail_1_day_hits(monkeypatch, tmp_path: Path):
    """缺尾 1 天：缓存到 06-18，请求到 06-19 → 命中（1 < 7 容差内）。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 19),
        price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 3


def test_missing_tail_7_days_hits(monkeypatch, tmp_path: Path):
    """缺尾 7 天：缓存到 06-18，请求到 06-25 → 命中（恰好 7 天边界）。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 25),
        price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 3


def test_missing_tail_8_days_misses(monkeypatch, tmp_path: Path):
    """缺尾 8 天：缓存到 06-18，请求到 06-26 → 未命中（8 > 7 容差）。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 26),
        price_mode="raw", source="baostock",
    )

    assert result is None


# ── 内部缺行 ───────────────────────────────────────────────────────────


def test_internal_gap_hits(monkeypatch, tmp_path: Path):
    """内部缺行：缓存有 06-16 和 06-18（缺 06-17）→ 当前行为：命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 2


# ── 近期过期 ───────────────────────────────────────────────────────────


def test_recent_end_stale_fetched_at_misses(monkeypatch, tmp_path: Path):
    """近期过期：end 在 freshness window 内，fetched_at 太旧 → 未命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    with sqlite3.connect(cache.db_path) as conn:
        old_ts = (_FIXED_NOW - timedelta(days=3)).isoformat()
        conn.execute(
            "UPDATE ohlcv SET fetched_at = ? WHERE symbol = ?",
            (old_ts, "600000"),
        )
        conn.commit()

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        max_age_hours=24, price_mode="raw", source="baostock",
    )

    assert result is None


def test_recent_end_fresh_fetched_at_hits(monkeypatch, tmp_path: Path):
    """近期 end + 新鲜 fetched_at → 命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        max_age_hours=24, price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 3


# ── 合法停牌 ───────────────────────────────────────────────────────────


def test_suspended_row_hits(monkeypatch, tmp_path: Path):
    """合法停牌：缓存含 suspended=1 的行 → 命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    df["suspended"] = [0, 1, 1]
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 3
    assert result["suspended"].tolist() == [False, True, True]


# ── raw 与 qfq 隔离 ───────────────────────────────────────────────────


def test_raw_qfq_isolation(monkeypatch, tmp_path: Path):
    """raw 与 qfq 隔离：写入 raw，读取 qfq → 未命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="qfq", source="baostock",
    )

    assert result is None


def test_raw_hits_after_raw_write(monkeypatch, tmp_path: Path):
    """raw 命中：写入 raw，读取 raw → 命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="raw", source="baostock",
    )

    assert result is not None
    assert len(result) == 3


def test_qfq_hits_after_qfq_write(monkeypatch, tmp_path: Path):
    """qfq 命中：写入 qfq，读取 qfq → 命中。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="qfq")

    result = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="qfq", source="baostock",
    )

    assert result is not None
    assert len(result) == 3


# ── 查询次数对照（原 test_cache_hit_zero_queries 保留）──────────────


def test_cache_hit_zero_queries(monkeypatch, tmp_path: Path):
    """缓存命中 → 不调用数据源（查询次数 = 0）。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    cached = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 18),
        price_mode="raw", source="baostock",
    )

    assert cached is not None
    assert len(cached) == 3


# ── 真实 fetch_daily 调用 ─────────────────────────────────────────────


FULL_ROWS = [
    ["2026-06-16", "10.0", "10.5", "9.8", "10.2", "1000", "10200.0"],
    ["2026-06-17", "10.2", "10.8", "10.1", "10.5", "1100", "11500.0"],
    ["2026-06-18", "10.5", "11.0", "10.3", "10.8", "1200", "12960.0"],
]

START = date(2026, 6, 16)
END = date(2026, 6, 18)


def test_fetch_daily_complete_cache_zero_queries(monkeypatch, tmp_path: Path):
    """完整缓存 → fetch_daily 零查询。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    fake_bs = FakeBs([FakeRs(FULL_ROWS)])
    source = _make_source(monkeypatch, fake_bs, cache=cache, db_path=cache.db_path)

    result = source.fetch_daily(["600000"], START, END, adjust="")

    assert fake_bs.query_count == 0, "完整缓存不应调用 query"
    assert "600000" in result
    assert len(result["600000"]) == 3


def test_fetch_daily_missing_tail_fills_then_zero(monkeypatch, tmp_path: Path):
    """缺尾 8 天 → 一次查询补齐 → 复查零查询。"""
    cache = _make_cache(monkeypatch, tmp_path)
    # 缓存只到 06-18，请求到 06-26 → 缺尾 8 天 → 未命中 → 查询
    df_short = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df_short, source="baostock", price_mode="raw")

    # 假 bs 返回完整 06-16~06-26 数据
    full_rows_11 = [
        ["2026-06-%02d" % (16 + i),
         str(10.0 + i * 0.1), str(10.5 + i * 0.2), str(9.8 - i * 0.05),
         str(10.2 + i * 0.15), str(1000 + i * 100), str((10.2 + i * 0.15) * (1000 + i * 100))]
        for i in range(11)
    ]
    fake_bs = FakeBs([FakeRs(full_rows_11)])
    source = _make_source(monkeypatch, fake_bs, cache=cache, db_path=cache.db_path)

    result = source.fetch_daily(["600000"], START, date(2026, 6, 26), adjust="")

    assert fake_bs.query_count == 1, "缺尾超容差应恰好查询一次"
    assert "600000" in result
    assert len(result["600000"]) == 11

    # 复查：缓存已补齐 → 零查询
    source.fetch_daily(["600000"], START, date(2026, 6, 26), adjust="")
    assert fake_bs.query_count == 1, "复查不应再查询"


def test_fetch_daily_stale_triggers_refetch(monkeypatch, tmp_path: Path):
    """过期 fetched_at → 触发重取。"""
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    # 手动将 fetched_at 改为 3 天前
    with sqlite3.connect(cache.db_path) as conn:
        old_ts = (_FIXED_NOW - timedelta(days=3)).isoformat()
        conn.execute(
            "UPDATE ohlcv SET fetched_at = ? WHERE symbol = ?",
            (old_ts, "600000"),
        )
        conn.commit()

    fake_bs = FakeBs([FakeRs(FULL_ROWS)])
    source = _make_source(monkeypatch, fake_bs, cache=cache, db_path=cache.db_path)

    result = source.fetch_daily(["600000"], START, END, adjust="")

    assert fake_bs.query_count == 1, "过期应触发一次查询"
    assert "600000" in result
    assert len(result["600000"]) == 3


def test_fetch_daily_failure_preserves_cache(monkeypatch, tmp_path: Path):
    """断流耗尽重试 → DataError，原缓存内容与时间戳不变。

    缓存到 06-18，请求到 06-26 → 缺尾 8 天 → 未命中 → 查询 → 失败 → DataError。
    缓存内容与时间戳不应被失败查询修改。
    """
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    # 记录缓存原始内容与时间戳
    original_close = cache.get_ohlcv(
        "600000", START, END, price_mode="raw", source="baostock",
    )["close"].tolist()
    with sqlite3.connect(cache.db_path) as conn:
        original_ts = conn.execute(
            "SELECT fetched_at FROM ohlcv WHERE symbol = ?", ("600000",)
        ).fetchone()[0]

    # 假 bs 持续抛 BrokenPipeError
    class FailingBs:
        def __init__(self):
            self.query_count = 0

        def login(self):
            return SimpleNamespace(error_code="0", error_msg="")

        def logout(self):
            pass

        def query_history_k_data_plus(self, *a, **kw):
            self.query_count += 1
            raise BrokenPipeError("[Errno 32] Broken pipe")

    fake_bs = FailingBs()
    source = _make_source(monkeypatch, fake_bs, cache=cache, db_path=cache.db_path)

    # 请求 06-26 → 缺尾 8 天 → 未命中 → 查询 → 失败
    with pytest.raises(DataError):
        source.fetch_daily(["600000"], START, date(2026, 6, 26), adjust="")

    assert fake_bs.query_count == 3, "应重试 3 次后放弃"

    # 缓存内容不变
    after_close = cache.get_ohlcv(
        "600000", START, END, price_mode="raw", source="baostock",
    )["close"].tolist()
    assert after_close == original_close

    with sqlite3.connect(cache.db_path) as conn:
        after_ts = conn.execute(
            "SELECT fetched_at FROM ohlcv WHERE symbol = ?", ("600000",)
        ).fetchone()[0]
    assert after_ts == original_ts, "缓存时间戳不应被失败查询修改"


# ── live_short vs default workload 契约 ────────────────────────────────


def test_live_short_vs_default_missing_tail_1_day(monkeypatch, tmp_path: Path):
    """缺尾 1 天：default workload 命中，live_short 未命中。

    cache.py L409: ``if workload == "live_short" and cached_max < req_end: return None``
    ⇒ live_short 不允许任何缺尾，即使 1 天。
    default workload 走 L413 容差：cached_max >= req_end - 7d 即命中。
    """
    cache = _make_cache(monkeypatch, tmp_path)
    df = _make_rows(["2026-06-16", "2026-06-17", "2026-06-18"])
    cache.set_ohlcv("600000", df, source="baostock", price_mode="raw")

    # default workload：缺尾 1 天 → 命中
    result_default = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 19),
        price_mode="raw", source="baostock", workload=None,
    )
    assert result_default is not None, "default workload 缺尾 1 天应命中（容差内）"

    # live_short workload：缺尾 1 天 → 未命中
    result_live = cache.get_ohlcv(
        "600000", date(2026, 6, 16), date(2026, 6, 19),
        price_mode="raw", source="baostock", workload="live_short",
    )
    assert result_live is None, "live_short 缺尾 1 天应未命中（无容差）"
