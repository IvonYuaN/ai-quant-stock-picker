"""#378 续验：非日线四路径半途断流误报成功。

验证 src/aqsp/data/baostock_source.py 中四条非日线路径：
  - _fetch_intraday_single（分时）
  - _fetch_quote_single（实时报价）
  - _fetch_index_single（指数，有重试）
  - fetch_financial（财报）

每条路径配：完整成功对照、中途错误码变化、正常空结果、异常。
指数另配：首次断流→重试恢复。

正确行为：中途 error_code != "0" 应抛异常（不返回残缺结果）。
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
    break_after_n: 前 N 行正常后，error_code 变为 break_error_code 且 next() 返回 False。
    next_exc: 若非 None，next() 抛该异常。
    """

    def __init__(
        self,
        rows: list[list[str]],
        *,
        break_after_n: int = 0,
        break_error_code: str = "10002007",
        next_exc: Exception | None = None,
        next_exc_after_n: int = 0,
        fields: list[str] | None = None,
    ) -> None:
        self._rows = rows
        self._index = -1
        self._error_code = "0"
        self._break_after_n = break_after_n
        self._break_error_code = break_error_code
        self._next_exc = next_exc
        self._next_exc_after_n = next_exc_after_n
        self._next_call_count = 0
        self.fields = fields or [
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "amount",
        ]

    @property
    def error_code(self) -> str:
        return self._error_code

    def next(self) -> bool:
        self._next_call_count += 1
        if self._next_exc is not None and self._next_call_count > self._next_exc_after_n:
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
    """假 baostock：query_history_k_data_plus / query_profit_data 按调用顺序返回独立 FakeRs。"""

    def __init__(self, kline_responses: list[FakeRs], profit_responses: list[FakeRs] | None = None):
        self._kline = kline_responses
        self._profit = profit_responses or []
        self._kline_idx = 0
        self._profit_idx = 0
        self.login_calls = 0
        self.logout_calls = 0

    def login(self):
        self.login_calls += 1
        return SimpleNamespace(error_code="0", error_msg="")

    def logout(self) -> None:
        self.logout_calls += 1

    def query_history_k_data_plus(self, *args, **kwargs):
        idx = min(self._kline_idx, len(self._kline) - 1)
        self._kline_idx += 1
        return self._kline[idx]

    def query_profit_data(self, *args, **kwargs):
        idx = min(self._profit_idx, len(self._profit) - 1)
        self._profit_idx += 1
        return self._profit[idx]


class FakeCache:
    def get_ohlcv(self, *a, **kw):
        return None

    def set_ohlcv(self, *a, **kw):
        pass

    def get_adj_factor(self, symbol, d):
        return 1.0


# ── 共享行数据 ──────────────────────────────────────────────────────────

KLINE_ROWS_3: list[list[str]] = [
    ["2026-06-16", "10.0", "10.5", "9.8", "10.2", "1000", "10200.0"],
    ["2026-06-17", "10.2", "10.8", "10.1", "10.5", "1100", "11500.0"],
    ["2026-06-18", "10.5", "11.0", "10.3", "10.8", "1200", "12960.0"],
]

INTRADAY_ROWS_3: list[list[str]] = [
    ["2026-06-18", "09:30:00", "10.0", "10.5", "9.8", "10.2", "1000", "10200.0"],
    ["2026-06-18", "10:00:00", "10.2", "10.8", "10.1", "10.5", "1100", "11500.0"],
    ["2026-06-18", "10:30:00", "10.5", "11.0", "10.3", "10.8", "1200", "12960.0"],
]

INTRADAY_FIELDS = [
    "date", "time", "open", "high", "low", "close", "volume", "amount",
]

PROFIT_FIELDS = ["statDate", "roeAvg", "gpMargin", "epsTTM", "totalShare"]

# 各季度独立 statDate 和唯一值，确保可验证保留的是正确季度
Q1_ROWS: list[list[str]] = [
    ["2026-03-15", "0.11", "0.16", "1.0", "90000000"],
    ["2026-03-31", "0.15", "0.20", "1.2", "100000000"],
]
Q2_ROWS: list[list[str]] = [
    ["2026-06-15", "0.14", "0.19", "1.3", "110000000"],
    ["2026-06-30", "0.18", "0.22", "1.5", "120000000"],
]
Q3_ROWS: list[list[str]] = [
    ["2026-09-15", "0.17", "0.21", "1.4", "115000000"],
    ["2026-09-30", "0.20", "0.25", "1.6", "130000000"],
]

START = date(2026, 6, 16)
END = date(2026, 6, 18)


def _make_source(monkeypatch, fake_bs: FakeBs):
    from aqsp.data import baostock_source

    monkeypatch.setattr(baostock_source, "bs", fake_bs)
    monkeypatch.setattr(baostock_source.time, "sleep", lambda _s: None)
    source = baostock_source.BaostockSource.__new__(baostock_source.BaostockSource)
    source._logged_in = False
    source._last_request_ts = 0.0
    source.cache = FakeCache()
    return source


# ── _fetch_intraday_single ─────────────────────────────────────────────


def test_intraday_normal_end_returns_full_frame(monkeypatch):
    """完整成功对照：正常结束返回完整 3 行。"""
    source = _make_source(monkeypatch, FakeBs([FakeRs(INTRADAY_ROWS_3, fields=INTRADAY_FIELDS)]))

    df = source._fetch_intraday_single("600000", "5")

    assert df is not None
    assert len(df) == 3


def test_intraday_mid_stream_error_raises(monkeypatch):
    """中途错误码变化 → 应抛 DataError，不返回残缺。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(INTRADAY_ROWS_3, break_after_n=1, fields=INTRADAY_FIELDS)]),
    )

    with pytest.raises(DataError, match="baostock 分时获取失败"):
        source._fetch_intraday_single("600000", "5")


def test_intraday_empty_returns_none(monkeypatch):
    """正常空结果 → 返回 None。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs([], fields=INTRADAY_FIELDS)]),
    )

    df = source._fetch_intraday_single("600000", "5")

    assert df is None


def test_intraday_next_raises_data_error(monkeypatch):
    """next() 抛异常 → 抛 DataError。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(INTRADAY_ROWS_3, next_exc=BrokenPipeError("broken"), fields=INTRADAY_FIELDS)]),
    )

    with pytest.raises(DataError, match="baostock 分时获取失败"):
        source._fetch_intraday_single("600000", "5")


# ── _fetch_quote_single ─────────────────────────────────────────────────


def test_quote_normal_end_returns_dict(monkeypatch):
    """完整成功对照：正常结束返回报价 dict。"""
    source = _make_source(monkeypatch, FakeBs([FakeRs(KLINE_ROWS_3)]))

    quote = source._fetch_quote_single("600000")

    assert quote is not None
    assert quote["price"] == 10.8


def test_quote_mid_stream_error_raises(monkeypatch):
    """中途错误码变化 → 应抛 DataError，不返回残缺报价。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(KLINE_ROWS_3, break_after_n=1)]),
    )

    with pytest.raises(DataError, match="baostock 实时报价获取失败"):
        source._fetch_quote_single("600000")


def test_quote_empty_returns_none(monkeypatch):
    """正常空结果 → 返回 None。"""
    source = _make_source(monkeypatch, FakeBs([FakeRs([])]))

    quote = source._fetch_quote_single("600000")

    assert quote is None


def test_quote_next_raises_data_error(monkeypatch):
    """next() 抛异常 → 抛 DataError。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(KLINE_ROWS_3, next_exc=BrokenPipeError("broken"))]),
    )

    with pytest.raises(DataError, match="baostock 实时报价获取失败"):
        source._fetch_quote_single("600000")


# ── _fetch_index_single ────────────────────────────────────────────────


def test_index_normal_end_returns_full_frame(monkeypatch):
    """完整成功对照：正常结束返回完整 3 行。"""
    source = _make_source(monkeypatch, FakeBs([FakeRs(KLINE_ROWS_3)]))

    df = source._fetch_index_single("000001", START, END)

    assert df is not None
    assert len(df) == 3


def test_index_mid_stream_error_raises(monkeypatch):
    """中途错误码变化 → 应抛 DataError（重试耗尽后），不返回残缺。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(KLINE_ROWS_3, break_after_n=1)]),
    )

    with pytest.raises(DataError, match="baostock 指数获取失败"):
        source._fetch_index_single("000001", START, END)


def test_index_retry_recovers(monkeypatch):
    """首次断流 → 重试恢复：第一次中途出错，第二次完整 → 返回完整 3 行。"""
    broken = FakeRs(KLINE_ROWS_3, break_after_n=1)
    full = FakeRs(KLINE_ROWS_3)
    source = _make_source(monkeypatch, FakeBs([broken, full]))

    df = source._fetch_index_single("000001", START, END)

    assert df is not None
    assert len(df) == 3


def test_index_empty_returns_none(monkeypatch):
    """正常空结果 → 返回 None。"""
    source = _make_source(monkeypatch, FakeBs([FakeRs([])]))

    df = source._fetch_index_single("000001", START, END)

    assert df is None


def test_index_next_raises_data_error(monkeypatch):
    """next() 抛异常 → 重试 3 次后抛 DataError。"""
    source = _make_source(
        monkeypatch,
        FakeBs([FakeRs(KLINE_ROWS_3, next_exc=BrokenPipeError("broken"))]),
    )

    with pytest.raises(DataError, match="baostock 指数获取失败"):
        source._fetch_index_single("000001", START, END)


# ── fetch_financial ────────────────────────────────────────────────────


def test_financial_normal_returns_rows(monkeypatch):
    """完整成功对照：Q1(2行) + Q2(2行) + Q3(2行) + Q4(空) → 6 行，顺序正确。"""
    q1 = FakeRs(Q1_ROWS, fields=PROFIT_FIELDS)
    q2 = FakeRs(Q2_ROWS, fields=PROFIT_FIELDS)
    q3 = FakeRs(Q3_ROWS, fields=PROFIT_FIELDS)
    q4_empty = FakeRs([], fields=PROFIT_FIELDS)
    source = _make_source(
        monkeypatch,
        FakeBs([], profit_responses=[q1, q2, q3, q4_empty]),
    )

    out = source.fetch_financial(["600000"], 2026, 2026)

    assert "600000" in out
    assert len(out["600000"]) == 6
    # 验证顺序：Q1 → Q2 → Q3
    assert out["600000"]["statDate"].tolist() == [
        "2026-03-15", "2026-03-31",
        "2026-06-15", "2026-06-30",
        "2026-09-15", "2026-09-30",
    ]


def test_financial_mid_stream_discards_quarter(monkeypatch):
    """Q2 断流 → 整季丢弃，Q1/Q3 完整保留，不抛异常。

    按季暂存契约：Q2 的 while 循环后 error_code != "0" → quarter_rows 清空 →
    Q2 行不进 rows。Q1/Q3 正常收集。Q4 空。
    Q2 break_after_n=1：只读 1 行（2026-06-15）后 error_code 变化 → 整季丢弃。
    """
    q1 = FakeRs(Q1_ROWS, fields=PROFIT_FIELDS)
    q2_broken = FakeRs(Q2_ROWS, break_after_n=1, fields=PROFIT_FIELDS)
    q3 = FakeRs(Q3_ROWS, fields=PROFIT_FIELDS)
    q4_empty = FakeRs([], fields=PROFIT_FIELDS)
    source = _make_source(
        monkeypatch,
        FakeBs([], profit_responses=[q1, q2_broken, q3, q4_empty]),
    )

    out = source.fetch_financial(["600000"], 2026, 2026)

    assert "600000" in out
    # Q1(2行) + Q3(2行) = 4 行；Q2 整季丢弃，Q4 空
    assert len(out["600000"]) == 4
    # 验证保留的是 Q1 和 Q3（不是 Q2 的残缺行）
    assert out["600000"]["statDate"].tolist() == [
        "2026-03-15", "2026-03-31",
        "2026-09-15", "2026-09-30",
    ]
    # Q2 的 statDate 不在结果中
    assert "2026-06-15" not in out["600000"]["statDate"].tolist()
    assert "2026-06-30" not in out["600000"]["statDate"].tolist()


def test_financial_empty_returns_empty_dict(monkeypatch):
    """正常空结果 → 返回空 dict（无该 symbol）。"""
    profit_rs = FakeRs([], fields=PROFIT_FIELDS)
    source = _make_source(monkeypatch, FakeBs([], profit_responses=[profit_rs]))

    out = source.fetch_financial(["600000"], 2026, 2026)

    assert "600000" not in out


def test_financial_next_raises_swallowed(monkeypatch):
    """Q2 成功读一行后第二次 next() 抛 BrokenPipeError → 整季丢弃。

    next_exc_after_n=2：第一次 next() 返回 True（读到 2026-06-15），
    第二次 next() 抛 BrokenPipeError → quarter_rows 被丢弃。
    Q1/Q3 正常保留。断言 Q2 的首行值不在结果中（证明确实读过一行后被丢弃）。
    """
    q1 = FakeRs(Q1_ROWS, fields=PROFIT_FIELDS)
    q2_exc = FakeRs(
        Q2_ROWS, next_exc=BrokenPipeError("broken"),
        next_exc_after_n=2, fields=PROFIT_FIELDS,
    )
    q3 = FakeRs(Q3_ROWS, fields=PROFIT_FIELDS)
    q4_empty = FakeRs([], fields=PROFIT_FIELDS)
    source = _make_source(
        monkeypatch,
        FakeBs([], profit_responses=[q1, q2_exc, q3, q4_empty]),
    )

    out = source.fetch_financial(["600000"], 2026, 2026)

    # Q1 保留，Q2 读了一行后异常被吞丢弃，Q3 保留
    assert "600000" in out
    assert out["600000"]["statDate"].tolist() == [
        "2026-03-15", "2026-03-31",
        "2026-09-15", "2026-09-30",
    ]
    # Q2 的首行（2026-06-15）确实被读过但被丢弃
    assert "2026-06-15" not in out["600000"]["statDate"].tolist()


def test_financial_all_quarters_exception_not_in_out(monkeypatch):
    """全季抛异常 → 600000 不在 out（独立断言：所有季度均失败）。"""
    q1_exc = FakeRs(Q1_ROWS, next_exc=BrokenPipeError("broken"), fields=PROFIT_FIELDS)
    q2_exc = FakeRs(Q2_ROWS, next_exc=BrokenPipeError("broken"), fields=PROFIT_FIELDS)
    q3_exc = FakeRs(Q3_ROWS, next_exc=BrokenPipeError("broken"), fields=PROFIT_FIELDS)
    q4_exc = FakeRs([], next_exc=BrokenPipeError("broken"), fields=PROFIT_FIELDS)
    source = _make_source(
        monkeypatch,
        FakeBs([], profit_responses=[q1_exc, q2_exc, q3_exc, q4_exc]),
    )

    out = source.fetch_financial(["600000"], 2026, 2026)

    assert "600000" not in out
