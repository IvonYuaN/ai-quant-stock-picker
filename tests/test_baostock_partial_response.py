"""#378 续验：半途断流是否被误报为成功。

离线假 rs 模拟三种场景，分别验证：
  - src/aqsp/data/baostock_source.py::_fetch_daily_single
  - scripts/data/update_sqlite_daily.py::_query_history_rows

场景：
  1. 正常结束（error_code 全程 "0"，next() 逐行 True 后 False）
  2. 读 N 行后错误码变化（error_code 从 "0" 变为 "10002007"，next() 返回 False）
  3. next() 抛异常

预期：
  - baostock_source 场景 2 应抛 DataError（重试耗尽后），零写缓存
  - update_sqlite_daily 场景 2 应返回非 "0" error_code（调用方判失败，不落盘）
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from aqsp.core.errors import DataError


# ── 假 baostock ResultData ──────────────────────────────────────────────


class FakeRs:
    """最小 baostock ResultData 替身。

    rows: 完整行数据。
    break_after_n: 读 N 行后 error_code 变为 break_error_code 且 next() 返回 False。
    initial_error_code: 初始 error_code（非 "0" 表示查询直接失败）。
    next_exc: 若非 None，next() 抛该异常。
    """

    def __init__(
        self,
        rows: list[list[str]],
        *,
        break_after_n: int = 0,
        break_error_code: str = "10002007",
        initial_error_code: str = "0",
        next_exc: Exception | None = None,
    ) -> None:
        self._rows = rows
        self._index = -1
        self._error_code = initial_error_code
        self._break_after_n = break_after_n
        self._break_error_code = break_error_code
        self._next_exc = next_exc
        self.fields = ["date", "open", "high", "low", "close", "volume", "amount"]

    @property
    def error_code(self) -> str:
        return self._error_code

    def next(self) -> bool:
        if self._next_exc is not None:
            raise self._next_exc
        self._index += 1
        if (
            self._break_after_n > 0
            and self._index >= self._break_after_n
            and self._error_code == "0"
        ):
            self._error_code = self._break_error_code
            return False
        return self._index < len(self._rows)

    def get_row_data(self) -> list[str]:
        return self._rows[self._index]


class FakeBs:
    """假 baostock 模块：query_history_k_data_plus 按调用顺序返回独立 FakeRs。

    传单个 FakeRs 则每次返回同一对象；传列表则每次返回下一个（用于重试场景）。
    """

    def __init__(self, responses: FakeRs | list[FakeRs]) -> None:
        if isinstance(responses, FakeRs):
            responses = [responses]
        self._responses = responses
        self._call_index = 0
        self.login_calls = 0
        self.logout_calls = 0

    def login(self):
        self.login_calls += 1
        return SimpleNamespace(error_code="0", error_msg="")

    def logout(self) -> None:
        self.logout_calls += 1

    def query_history_k_data_plus(self, *args, **kwargs):
        idx = min(self._call_index, len(self._responses) - 1)
        self._call_index += 1
        return self._responses[idx]


class FakeCache:
    """假缓存：get_ohlcv 可命中或未命中，set_ohlcv 记录调用。"""

    def __init__(self, hit_data=None) -> None:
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


# ── 共享行数据 ──────────────────────────────────────────────────────────

ROWS_3: list[list[str]] = [
    ["2026-06-16", "10.0", "10.5", "9.8", "10.2", "1000", "10200.0"],
    ["2026-06-17", "10.2", "10.8", "10.1", "10.5", "1100", "11500.0"],
    ["2026-06-18", "10.5", "11.0", "10.3", "10.8", "1200", "12960.0"],
]

ROWS_2: list[list[str]] = [
    ["2026-06-17", "10.2", "10.8", "10.1", "10.5", "1100", "11500.0"],
    ["2026-06-18", "10.5", "11.0", "10.3", "10.8", "1200", "12960.0"],
]

START = date(2026, 6, 16)
END = date(2026, 6, 18)


# ── baostock_source._fetch_daily_single ────────────────────────────────


def _make_source(monkeypatch, fake_bs: FakeBs, cache=None):
    """构造绕过 __init__ 的 BaostockSource，注入假 bs 和 cache。"""
    from aqsp.data import baostock_source

    monkeypatch.setattr(baostock_source, "bs", fake_bs)
    monkeypatch.setattr(baostock_source.time, "sleep", lambda _s: None)
    source = baostock_source.BaostockSource.__new__(baostock_source.BaostockSource)
    source._logged_in = False
    source._last_request_ts = 0.0
    source.cache = cache if cache is not None else FakeCache()
    return source


def test_baostock_source_normal_end_returns_full_frame(monkeypatch):
    """场景 1：正常结束应返回完整 3 行 DataFrame。"""
    source = _make_source(monkeypatch, FakeBs(FakeRs(ROWS_3)))

    df = source._fetch_daily_single("600000", START, END, "3")

    assert df is not None
    assert len(df) == 3
    assert df["close"].tolist() == [10.2, 10.5, 10.8]


def test_baostock_source_initial_error_code_raises_data_error(monkeypatch):
    """初始错误码（非 "0"）→ while 条件不满足，0 行。

    修复后：while 循环后检查 rs.error_code != "0" → raise ConnectionError →
    重试 3 次耗尽 → DataError（不返回 None）。
    """
    source = _make_source(
        monkeypatch,
        FakeBs(FakeRs(ROWS_3, initial_error_code="10002007")),
    )

    with pytest.raises(DataError, match="baostock 日线获取失败"):
        source._fetch_daily_single("600000", START, END, "3")


def test_baostock_source_initial_error_code_fetch_daily_raises(monkeypatch):
    """初始错误码 → fetch_daily 层面 DataError，零写缓存。"""
    cache = FakeCache()
    source = _make_source(
        monkeypatch,
        FakeBs(FakeRs(ROWS_3, initial_error_code="10002007")),
        cache,
    )

    with pytest.raises(DataError):
        source.fetch_daily(["600000"], START, END, adjust="")

    assert cache.set_calls == [], "初始错误码不应写缓存"


def test_baostock_source_mid_stream_error_raises_data_error(monkeypatch):
    """场景 2：读 2 行后错误码变化 → 重试耗尽抛 DataError。

    break_after_n=2：读 2 行（index 0,1）后 index=2 时 error_code 变为 10002007。
    修复后：while 循环后检查 rs.error_code != "0" → raise → 现有重试层捕获 →
    3 次耗尽后抛 DataError。
    """
    source = _make_source(monkeypatch, FakeBs(FakeRs(ROWS_3, break_after_n=2)))

    with pytest.raises(DataError, match="baostock 日线获取失败"):
        source._fetch_daily_single("600000", START, END, "3")


def test_baostock_source_mid_stream_error_zero_cache_writes(monkeypatch):
    """场景 2 扩展：fetch_daily 层面验证 DataError 且零写缓存。"""
    cache = FakeCache()
    source = _make_source(monkeypatch, FakeBs(FakeRs(ROWS_3, break_after_n=2)), cache)

    with pytest.raises(DataError):
        source.fetch_daily(["600000"], START, END, adjust="")

    assert cache.set_calls == [], "残缺响应不应写缓存"


def test_baostock_source_retry_succeeds_caches_full(monkeypatch):
    """失败后成功：第一次读 2 行后断流，第二次完整 → 仅缓存完整 3 行一次。"""
    cache = FakeCache()
    broken = FakeRs(ROWS_3, break_after_n=2)
    full = FakeRs(ROWS_3)
    source = _make_source(monkeypatch, FakeBs([broken, full]), cache)

    df = source._fetch_daily_single("600000", START, END, "3")

    assert df is not None
    assert len(df) == 3
    assert df["close"].tolist() == [10.2, 10.5, 10.8]
    assert cache.set_calls == [], "_fetch_daily_single 不直接写缓存"


def test_baostock_source_retry_succeeds_fetch_daily_caches_full_once(monkeypatch):
    """fetch_daily 层面：失败→成功，仅缓存完整 3 行一次。

    对照缓存写入的标的、日期、收盘价、复权模式和次数。
    """
    cache = FakeCache()
    broken = FakeRs(ROWS_3, break_after_n=2)
    full = FakeRs(ROWS_3)
    source = _make_source(monkeypatch, FakeBs([broken, full]), cache)

    result = source.fetch_daily(["600000"], START, END, adjust="")

    assert "600000" in result
    assert len(result["600000"]) == 3
    assert len(cache.set_calls) == 1, "仅成功那次写缓存一次"
    args, kwargs = cache.set_calls[0]
    # args[0] = symbol, args[1] = DataFrame
    assert args[0] == "600000"
    assert len(args[1]) == 3
    assert args[1]["close"].tolist() == [10.2, 10.5, 10.8]
    # kwargs: source="baostock", price_mode="raw"
    assert kwargs.get("source") == "baostock"
    assert kwargs.get("price_mode") == "raw"


def test_baostock_source_persistent_failure_retry_count(monkeypatch):
    """持续失败：3 次重试全部中途断流 → DataError，query 调用 3 次。"""
    fake_bs = FakeBs([FakeRs(ROWS_3, break_after_n=2)] * 10)
    source = _make_source(monkeypatch, fake_bs)

    with pytest.raises(DataError, match="baostock 日线获取失败"):
        source._fetch_daily_single("600000", START, END, "3")

    assert fake_bs._call_index == 3, "应恰好调用 3 次查询（_MAX_RETRIES）"


def test_baostock_source_cache_hit_bypasses_query(monkeypatch):
    """缓存命中 → 不调用 query，直接返回缓存数据。"""
    import pandas as pd

    cached_df = pd.DataFrame(ROWS_3, columns=FakeRs(ROWS_3).fields)
    for col in ["open", "high", "low", "close", "volume", "amount"]:
        cached_df[col] = pd.to_numeric(cached_df[col], errors="coerce")
    cache = FakeCache(hit_data=cached_df)
    fake_bs = FakeBs(FakeRs(ROWS_3))
    source = _make_source(monkeypatch, fake_bs, cache)

    result = source.fetch_daily(["600000"], START, END, adjust="")

    assert "600000" in result
    assert fake_bs._call_index == 0, "缓存命中不应调用 query"
    assert cache.set_calls == [], "缓存命中不应写缓存"


def test_baostock_source_multi_symbol_second_fails(monkeypatch):
    """多标的：第二只失败 → 第一只缓存已写，第二只零写。"""
    cache = FakeCache()
    # FakeBs 按调用顺序返回：第一只完整，第二只断流
    fake_bs = FakeBs([
        FakeRs(ROWS_3),                         # 第一只：完整
        FakeRs(ROWS_3, break_after_n=2),        # 第二只：读 2 行后断流
    ])
    source = _make_source(monkeypatch, fake_bs, cache)

    with pytest.raises(DataError):
        source.fetch_daily(["600000", "000001"], START, END, adjust="")

    # 第一只缓存已写
    assert len(cache.set_calls) == 1
    args, kwargs = cache.set_calls[0]
    assert args[0] == "600000"
    assert len(args[1]) == 3
    assert args[1]["close"].tolist() == [10.2, 10.5, 10.8]
    # 第二只零写
    assert all(a[0] != "000001" for a, _ in cache.set_calls), "第二只不应写缓存"


def test_baostock_source_empty_result_returns_none(monkeypatch):
    """正常空结果（0 行）应返回 None，不抛异常。"""
    source = _make_source(monkeypatch, FakeBs(FakeRs([])))

    df = source._fetch_daily_single("600000", START, END, "3")

    assert df is None


def test_baostock_source_next_raises_then_data_error(monkeypatch):
    """场景 3：next() 抛异常 → 重试 3 次后抛 DataError（预期行为）。"""
    source = _make_source(
        monkeypatch,
        FakeBs(FakeRs(ROWS_3, next_exc=BrokenPipeError("[Errno 32] Broken pipe"))),
    )

    with pytest.raises(DataError, match="baostock 日线获取失败"):
        source._fetch_daily_single("600000", START, END, "3")


# ── update_sqlite_daily._query_history_rows ────────────────────────────


def test_update_sqlite_normal_end_returns_all_rows(monkeypatch):
    """场景 1：正常结束返回 ('0', 全部行)。"""
    from scripts import update_sqlite_daily

    fake_bs = FakeBs(FakeRs(ROWS_3))
    ec, rows = update_sqlite_daily._query_history_rows(
        bs=fake_bs,
        ts_code="600000.SH",
        fetch_start_day=START,
        target_day=END,
        price_mode="raw",
        timeout_seconds=0,
    )

    assert ec == "0"
    assert len(rows) == 3


def test_update_sqlite_mid_stream_error_returns_error_code(monkeypatch):
    """场景 2：读 2 行后错误码变化。

    update_sqlite_daily 的 while ``rs.next()`` 不检查 error_code，
    但最终 ``return str(rs.error_code), rows`` 捕获了变更后的错误码
    ⇒ 调用方 _query_history_rows_with_retry 判为非 "0" ⇒ 失败，不落盘。
    """
    from scripts import update_sqlite_daily

    fake_bs = FakeBs(FakeRs(ROWS_3, break_after_n=2))
    ec, rows = update_sqlite_daily._query_history_rows(
        bs=fake_bs,
        ts_code="600000.SH",
        fetch_start_day=START,
        target_day=END,
        price_mode="raw",
        timeout_seconds=0,
    )

    # error_code 被捕获 ⇒ 调用方判失败，不会将残缺数据落盘
    assert ec == "10002007"
    assert len(rows) == 2  # 残缺行，但 error_code 标记了失败


def test_update_sqlite_initial_error_code_returns_immediately(monkeypatch):
    """初始错误码 → 立即返回 error_code，0 行。"""
    from scripts import update_sqlite_daily

    fake_bs = FakeBs(FakeRs(ROWS_3, initial_error_code="10002001"))
    ec, rows = update_sqlite_daily._query_history_rows(
        bs=fake_bs,
        ts_code="600000.SH",
        fetch_start_day=START,
        target_day=END,
        price_mode="raw",
        timeout_seconds=0,
    )

    assert ec == "10002001"
    assert len(rows) == 0


def test_update_sqlite_next_raises_propagates(monkeypatch):
    """场景 3：next() 抛异常传播到调用方。"""
    from scripts import update_sqlite_daily

    fake_bs = FakeBs(FakeRs(ROWS_3, next_exc=BrokenPipeError("[Errno 32] Broken pipe")))

    with pytest.raises(BrokenPipeError):
        update_sqlite_daily._query_history_rows(
            bs=fake_bs,
            ts_code="600000.SH",
            fetch_start_day=START,
            target_day=END,
            price_mode="raw",
            timeout_seconds=0,
        )
