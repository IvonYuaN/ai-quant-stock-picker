"""`backfill_from_qt_snapshot.py` 的字段解析守卫。

## 为什么需要这个

2026-12-08 事故里 `web.ifzq.gtimg.cn` 和 `proxy.finance.qq.com` 同时被
腾讯 WAF 拦 501，`baostock` 也 `Connection refused`。唯一还能用的是
`qt.gtimg.cn`（实时快照）。

但它是 `~` 分隔的**位置型**格式 —— 下标错一位就会把「昨收」当「开盘」写进库，
而导入成功、行数对得上，没有任何环节会报错。所以必须锁死字段序。

字段序用 `sz000001` 的已知值对照过：
开 12.16 / 高 12.35 / 低 12.08 / 收 12.19 / 量 1408085（手）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "data"))

import backfill_from_qt_snapshot as snap  # noqa: E402

# 真实快照（sz000001，2026-12-08 收盘后），GBK 解码后的 `~` 字段
REAL_FIELDS = (
    "51~平安银行~000001~12.19~12.18~12.16~1408085~705748~702337~12.19~587~"
    "12.18~2323~12.17~2181~12.16~3135~12.15~4386~12.20~4656~12.21~4194~"
    "12.22~1708~12.23~3486~12.24~3335~~20261208161500~0.01~0.08~12.35~12.08~"
    "12.19/1408085/1720923539~1408085~172092~0.73~5.44~~12.35~12.08~2.22~"
    "2365.55~2365.58~0.50~13.40~10.96~1.15~-4767~12.22~4.53~5.55~~~0.02~"
    "172092.3539~72.7743~597~   A~GP-A~12.86~0.25~5.00~7.81~0.73~12.51~9.74"
).split("~")


def test_parse_real_snapshot_maps_fields_correctly() -> None:
    """用真实快照验证：开/高/低/收/量 都要落在正确字段上。"""
    row = snap.parse_snapshot(REAL_FIELDS, "000001.SZ", "20261208")

    assert row is not None
    ts_code, trade_date, open_, high, low, close, volume, close_dup = row
    assert ts_code == "000001.SZ"
    assert trade_date == "20261208"
    assert open_ == pytest.approx(12.16)
    assert high == pytest.approx(12.35)
    assert low == pytest.approx(12.08)
    assert close == pytest.approx(12.19)
    assert volume == 140808500, "主板快照成交量是「手」，要 ×100 换「股」"
    assert close_dup == pytest.approx(12.19)


def test_parse_rejects_snapshot_from_another_day() -> None:
    """🔴 快照是「最新一根」。跨交易日后调用会拿到别的日期，必须拒绝。"""
    assert snap.parse_snapshot(REAL_FIELDS, "000001.SZ", "20261207") is None


def test_parse_rejects_suspended_stock() -> None:
    """停牌时 close/open 可能是 0，不能写进库（会把日均价拉崩）。"""
    fields = list(REAL_FIELDS)
    fields[snap.IDX_CLOSE] = "0.00"
    fields[snap.IDX_OPEN] = "0.00"

    assert snap.parse_snapshot(fields, "000001.SZ", "20261208") is None


def test_parse_rejects_non_numeric_fields() -> None:
    fields = list(REAL_FIELDS)
    fields[snap.IDX_HIGH] = "abc"

    assert snap.parse_snapshot(fields, "000001.SZ", "20261208") is None


def test_parse_does_not_read_prev_close_as_open() -> None:
    """回归守卫：下标 4 是**昨收** 12.18，不是开盘 12.16。错位会把昨收当开盘。"""
    row = snap.parse_snapshot(REAL_FIELDS, "000001.SZ", "20261208")

    assert row is not None
    assert row[2] == pytest.approx(12.16), "开盘必须是字段 5，不是字段 4（昨收 12.18）"


def test_to_qt_maps_market_prefix() -> None:
    assert snap.to_qt("000001.SZ") == "sz000001"
    assert snap.to_qt("600000.SH") == "sh600000"
    assert snap.to_qt("688001.SH") == "sh688001"


def test_fetch_snapshot_returns_none_on_gbk_garbage(monkeypatch) -> None:
    """WAF 拦截页不是 GBK 可解的中文快照，必须返回 None 而不是抛。"""

    class _Resp:
        def read(self) -> bytes:
            return b"\xff\xfe\x00\x01 not a snapshot"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        snap.urllib.request, "urlopen", lambda *a, **k: _Resp()
    )

    assert snap.fetch_snapshot("000001.SZ") is None
