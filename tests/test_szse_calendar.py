"""SZSE 官方交易日历源（``aqsp.data.szse_calendar``）测试。

覆盖：纯解析容错、缓存 TTL / 陈旧兜底、锚点月缺失降级、
以及接入 ``resolve_is_trading_day`` 后的运行时覆盖行为。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from aqsp.data import szse_calendar
from aqsp.data.szse_calendar import (
    SzseCalendarDay,
    SzseCalendarSource,
    clear_memo,
    month_key,
    months_between,
    parse_month_payload,
)
from aqsp.data.trading_calendar import (
    resolve_is_trading_day,
    resolve_next_trading_day,
    resolve_previous_trading_day,
)

SHANGHAI = szse_calendar.now_shanghai().tzinfo


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    """按 ``month`` 参数返回预置响应，并记录调用次数。"""

    def __init__(self, mapping: dict[str, _FakeResponse]) -> None:
        self.mapping = mapping
        self.calls: list[str] = []

    def get(self, url: str, params: dict | None = None, timeout: float | None = None):
        month = str((params or {}).get("month", ""))
        self.calls.append(month)
        response = self.mapping.get(month)
        if response is None:
            raise RuntimeError(f"unexpected month {month}")
        return response


def _payload(
    month: str,
    *,
    open_days: set[int] | None = None,
    closed_days: set[int] | None = None,
) -> dict:
    """构造一个月响应：默认只有周末休市。

    ``open_days`` 指定后完全接管交易日集合；``closed_days`` 在默认基础上
    追加休市日（用于表达国庆这类法定长假）。
    """
    year, mon = (int(part) for part in month.split("-"))
    days = []
    cursor = date(year, mon, 1)
    while cursor.month == mon:
        is_open = cursor.weekday() < 5
        if open_days is not None:
            is_open = cursor.day in open_days
        if closed_days and cursor.day in closed_days:
            is_open = False
        days.append(
            {
                "zrxh": cursor.isoweekday(),
                "jybz": "1" if is_open else "0",
                "jyrq": cursor.isoformat(),
            }
        )
        cursor += timedelta(days=1)
    return {"data": days}


@pytest.fixture(autouse=True)
def _reset_memo():
    clear_memo()
    yield
    clear_memo()


def _fixed_now(value: datetime):
    return lambda: value


# ---------------------------------------------------------------------------
# 纯解析
# ---------------------------------------------------------------------------


def test_parse_month_payload_maps_flags_to_open_days():
    payload = _payload("2026-10", closed_days={1, 2, 3, 4, 5, 6, 7})
    days = parse_month_payload(payload, month="2026-10")
    assert len(days) == 31
    by_date = {d.trade_date: d.is_open for d in days}
    assert by_date[date(2026, 10, 1)] is False  # 国庆
    assert by_date[date(2026, 10, 8)] is True
    assert by_date[date(2026, 10, 10)] is False  # 周六
    assert by_date[date(2026, 10, 16)] is True


def test_parse_month_payload_returns_empty_when_top_level_not_mapping():
    assert parse_month_payload(["not", "a", "dict"], month="2026-10") == ()


def test_parse_month_payload_returns_empty_when_data_not_list():
    assert parse_month_payload({"data": {"oops": 1}}, month="2026-10") == ()


def test_parse_month_payload_skips_unparsable_and_blank_dates():
    payload = {
        "data": [
            {"jybz": "1", "jyrq": "2026-10-08"},
            {"jybz": "1", "jyrq": ""},
            {"jybz": "1", "jyrq": "not-a-date"},
            {"jybz": "1"},
            "not-a-dict",
        ]
    }
    days = parse_month_payload(payload, month="2026-10")
    assert [d.trade_date for d in days] == [date(2026, 10, 8)]


def test_parse_month_payload_skips_dates_outside_requested_month():
    """上游串月时必须丢弃，否则别的月份的日子会被混进本月覆盖区间。"""
    payload = {
        "data": [
            {"jybz": "1", "jyrq": "2026-10-08"},
            {"jybz": "1", "jyrq": "2026-11-02"},
        ]
    }
    days = parse_month_payload(payload, month="2026-10")
    assert [d.trade_date for d in days] == [date(2026, 10, 8)]


def test_parse_month_payload_treats_unknown_flag_as_closed():
    payload = {"data": [{"jybz": "X", "jyrq": "2026-10-08"}]}
    days = parse_month_payload(payload, month="2026-10")
    assert len(days) == 1
    assert days[0].is_open is False


def test_parse_month_payload_sorts_ascending():
    payload = {
        "data": [
            {"jybz": "1", "jyrq": "2026-10-09"},
            {"jybz": "1", "jyrq": "2026-10-08"},
        ]
    }
    days = parse_month_payload(payload, month="2026-10")
    assert [d.trade_date for d in days] == [date(2026, 10, 8), date(2026, 10, 9)]


def test_month_key_accepts_date_and_datetime():
    assert month_key(date(2026, 3, 5)) == "2026-03"
    assert month_key(datetime(2026, 12, 31, 23, 59)) == "2026-12"


def test_months_between_spans_year_boundary():
    assert months_between(date(2026, 11, 20), date(2027, 2, 3)) == (
        "2026-11",
        "2026-12",
        "2027-01",
        "2027-02",
    )


def test_months_between_returns_empty_for_reversed_range():
    assert months_between(date(2026, 5, 1), date(2026, 4, 1)) == ()


# ---------------------------------------------------------------------------
# 取数 + 缓存
# ---------------------------------------------------------------------------


def test_load_month_fetches_and_persists_cache(tmp_path):
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    source = SzseCalendarSource(tmp_path, session=session)
    days = source.load_month("2026-10", allow_network=True)
    assert days is not None
    assert len(days) == 31
    assert session.calls == ["2026-10"]
    assert (tmp_path / "2026-10.json").is_file()


def test_load_month_never_fetches_without_explicit_opt_in(tmp_path):
    """🔴 离线默认：未显式 opt-in 时**一次网络都不许打**。

    这是 2026-10-16 CI 事故的直接回归守卫 —— ``is_trading_day()`` 高频路径
    不得隐式联网。
    """
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    source = SzseCalendarSource(tmp_path, session=session)
    assert source.load_month("2026-10") is None
    assert session.calls == []
    assert not (tmp_path / "2026-10.json").exists()


def test_load_month_uses_fresh_cache_without_network(tmp_path):
    now = datetime(2026, 10, 16, 10, 0, tzinfo=SHANGHAI)
    first = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    SzseCalendarSource(tmp_path, session=first, now=_fixed_now(now)).load_month(
        "2026-10", allow_network=True
    )
    clear_memo()

    later = now + timedelta(hours=1)
    second = _FakeSession({})
    # 故意不传 allow_network：离线路径必须能直接吃下新鲜缓存。
    days = SzseCalendarSource(
        tmp_path, session=second, now=_fixed_now(later)
    ).load_month("2026-10")
    assert days is not None and len(days) == 31
    assert second.calls == []  # 24h 内不打网络


def test_load_month_offline_ignores_stale_cache(tmp_path):
    """离线模式只认新鲜缓存：陈旧缓存没有「取数失败」可对照，不启用。"""
    now = datetime(2026, 10, 16, 10, 0, tzinfo=SHANGHAI)
    SzseCalendarSource(
        tmp_path,
        session=_FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))}),
        now=_fixed_now(now),
    ).load_month("2026-10", allow_network=True)
    clear_memo()

    later = now + timedelta(days=3)
    session = _FakeSession({})
    days = SzseCalendarSource(tmp_path, session=session, now=_fixed_now(later)).load_month(
        "2026-10"
    )
    assert days is None  # 宁可回退静态名单
    assert session.calls == []


def test_load_month_refetches_after_ttl_expiry(tmp_path):
    now = datetime(2026, 10, 16, 10, 0, tzinfo=SHANGHAI)
    first = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    SzseCalendarSource(tmp_path, session=first, now=_fixed_now(now)).load_month(
        "2026-10", allow_network=True
    )
    clear_memo()

    later = now + timedelta(hours=25)
    second = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    SzseCalendarSource(tmp_path, session=second, now=_fixed_now(later)).load_month(
        "2026-10", allow_network=True
    )
    assert second.calls == ["2026-10"]


def test_load_month_falls_back_to_stale_cache_within_seven_days(tmp_path):
    now = datetime(2026, 10, 16, 10, 0, tzinfo=SHANGHAI)
    SzseCalendarSource(
        tmp_path,
        session=_FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))}),
        now=_fixed_now(now),
    ).load_month("2026-10", allow_network=True)
    clear_memo()

    later = now + timedelta(days=3)
    failing = _FakeSession({"2026-10": _FakeResponse(503, None)})
    days = SzseCalendarSource(
        tmp_path, session=failing, now=_fixed_now(later)
    ).load_month("2026-10", allow_network=True)
    assert days is not None and len(days) == 31
    assert failing.calls == ["2026-10"]


def test_load_month_returns_none_when_cache_too_stale_and_fetch_fails(tmp_path):
    now = datetime(2026, 10, 16, 10, 0, tzinfo=SHANGHAI)
    SzseCalendarSource(
        tmp_path,
        session=_FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))}),
        now=_fixed_now(now),
    ).load_month("2026-10", allow_network=True)
    clear_memo()

    later = now + timedelta(days=30)
    failing = _FakeSession({"2026-10": _FakeResponse(500, None)})
    assert (
        SzseCalendarSource(
            tmp_path, session=failing, now=_fixed_now(later)
        ).load_month("2026-10", allow_network=True)
        is None
    )


def test_load_month_returns_none_when_no_cache_and_network_error(tmp_path):
    failing = _FakeSession({"2026-10": _FakeResponse(403, None)})
    assert (
        SzseCalendarSource(tmp_path, session=failing).load_month(
            "2026-10", allow_network=True
        )
        is None
    )


def test_load_month_returns_none_when_transport_raises(tmp_path):
    class _Boom:
        def get(self, *args, **kwargs):
            raise OSError("connection reset")

    assert (
        SzseCalendarSource(tmp_path, session=_Boom()).load_month(
            "2026-10", allow_network=True
        )
        is None
    )


def test_load_month_returns_empty_tuple_for_announced_empty_month(tmp_path):
    """成功但该月无数据 ⇒ 空元组（与「取数失败返回 None」严格区分）。"""
    session = _FakeSession({"2027-06": _FakeResponse(200, {"data": []})})
    days = SzseCalendarSource(tmp_path, session=session).load_month(
        "2027-06", allow_network=True
    )
    assert days == ()


def test_load_month_returns_none_when_disabled(tmp_path):
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    source = SzseCalendarSource(tmp_path, session=session, enabled=False)
    assert source.load_month("2026-10", allow_network=True) is None
    assert session.calls == []


def test_load_month_tolerates_corrupted_cache_file(tmp_path):
    (tmp_path / "2026-10.json").write_text("{ not json", encoding="utf-8")
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    days = SzseCalendarSource(tmp_path, session=session).load_month(
        "2026-10", allow_network=True
    )
    assert days is not None and len(days) == 31


# ---------------------------------------------------------------------------
# as_frame：锚点月覆盖规则
# ---------------------------------------------------------------------------


def test_as_frame_returns_tushare_compatible_schema(tmp_path):
    session = _FakeSession(
        {
            "2026-09": _FakeResponse(200, _payload("2026-09")),
            "2026-10": _FakeResponse(200, _payload("2026-10")),
            "2026-11": _FakeResponse(200, _payload("2026-11")),
        }
    )
    frame = SzseCalendarSource(tmp_path, session=session).as_frame(
        date(2026, 9, 15),
        date(2026, 11, 16),
        anchor=date(2026, 10, 16),
        allow_network=True,
    )
    assert frame is not None
    assert list(frame.columns) == ["cal_date", "is_open"]
    assert frame["cal_date"].min() == "2026-09-15"
    assert frame["cal_date"].max() == "2026-11-16"
    assert set(frame["is_open"].unique()) <= {0, 1}
    # 与既有消费者对齐：is_open_day_in_calendar 需要 ISO 字符串 + 0/1
    assert frame.dtypes["is_open"] == "int64"


def test_as_frame_returns_none_when_anchor_month_has_no_data(tmp_path):
    """锚点月尚未公布 ⇒ 必须降级，不能拿邻月数据假装覆盖。"""
    session = _FakeSession(
        {
            "2026-09": _FakeResponse(200, _payload("2026-09")),
            "2026-10": _FakeResponse(200, _payload("2026-10")),
            "2026-11": _FakeResponse(200, {"data": []}),
        }
    )
    frame = SzseCalendarSource(tmp_path, session=session).as_frame(
        date(2026, 9, 15),
        date(2026, 11, 16),
        anchor=date(2026, 11, 10),
        allow_network=True,
    )
    assert frame is None


def test_as_frame_returns_none_when_anchor_month_fetch_fails(tmp_path):
    session = _FakeSession(
        {
            "2026-09": _FakeResponse(200, _payload("2026-09")),
            "2026-10": _FakeResponse(503, None),
            "2026-11": _FakeResponse(200, _payload("2026-11")),
        }
    )
    frame = SzseCalendarSource(tmp_path, session=session).as_frame(
        date(2026, 9, 15),
        date(2026, 11, 16),
        anchor=date(2026, 10, 16),
        allow_network=True,
    )
    assert frame is None


def test_as_frame_tolerates_failing_neighbour_month(tmp_path):
    """邻月失败不该拖垮整个窗口 —— 锚点月可信即可用。"""
    session = _FakeSession(
        {
            "2026-09": _FakeResponse(503, None),
            "2026-10": _FakeResponse(200, _payload("2026-10")),
            "2026-11": _FakeResponse(503, None),
        }
    )
    frame = SzseCalendarSource(tmp_path, session=session).as_frame(
        date(2026, 9, 15),
        date(2026, 11, 16),
        anchor=date(2026, 10, 16),
        allow_network=True,
    )
    assert frame is not None
    assert frame["cal_date"].min().startswith("2026-10")
    assert frame["cal_date"].max().startswith("2026-10")


def test_as_frame_returns_none_for_reversed_range(tmp_path):
    source = SzseCalendarSource(tmp_path, session=_FakeSession({}))
    assert source.as_frame(date(2026, 10, 20), date(2026, 10, 1)) is None


# ---------------------------------------------------------------------------
# 接入 resolve_is_trading_day
# ---------------------------------------------------------------------------


def test_resolve_is_trading_day_uses_szse_calendar_for_unlisted_year(monkeypatch):
    """2028（静态名单未覆盖年）时，运行时日历必须能把它判成休市。

    这里直接注入 frame，等价于「缓存里已有该月的交易所口径」；离线读缓存
    的真实验证见 ``test_runtime_resolution_reads_szse_cache_without_network``。
    （2027 已于 #757 写入静态名单，不再属「未覆盖」。）
    """
    frame = pd.DataFrame(
        {
            "cal_date": ["2028-02-02", "2028-02-03", "2028-02-04"],
            "is_open": [0, 0, 1],
        }
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar",
        lambda start, end, **kwargs: frame,
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    assert resolve_is_trading_day(date(2028, 2, 3)) is False
    assert resolve_is_trading_day(date(2028, 2, 4)) is True


def test_static_holiday_list_still_overrides_runtime_calendar(monkeypatch):
    """静态名单是硬覆盖：运行时日历说「开市」也必须休市（issue #312 语义）。"""
    frame = pd.DataFrame({"cal_date": ["2026-10-01"], "is_open": [1]})
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar",
        lambda start, end, **kwargs: frame,
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    assert resolve_is_trading_day(date(2026, 10, 1)) is False


def test_resolve_falls_back_to_static_when_szse_returns_none(monkeypatch):
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar",
        lambda start, end, **kwargs: None,
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    assert resolve_is_trading_day(date(2026, 10, 16)) is True  # 周五
    assert resolve_is_trading_day(date(2026, 10, 17)) is False  # 周六


def test_tushare_takes_priority_over_szse(monkeypatch):
    tushare_frame = pd.DataFrame({"cal_date": ["2026-10-16"], "is_open": [0]})
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: tushare_frame,
    )

    def _should_not_be_called(*args, **kwargs):
        raise AssertionError("Tushare 有数据时不应回落到 SZSE")

    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar", _should_not_be_called
    )
    assert resolve_is_trading_day(date(2026, 10, 16)) is False


def test_load_month_result_is_sorted_and_deduplicated(tmp_path):
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    days = SzseCalendarSource(tmp_path, session=session).load_month(
        "2026-10", allow_network=True
    )
    assert days is not None
    assert isinstance(days[0], SzseCalendarDay)
    dates = [d.trade_date for d in days]
    assert dates == sorted(dates)
    assert len(dates) == len(set(dates))


# ---------------------------------------------------------------------------
# 性能红线：已覆盖年份不得联网
# ---------------------------------------------------------------------------


def test_static_calendar_covers_year_reads_holiday_years():
    from aqsp.data.trading_calendar import _static_calendar_covers_year

    # 真实 config/trading_holidays.json 含 2026 与 2027（#757 起）
    assert _static_calendar_covers_year(date(2026, 6, 1)) is True
    assert _static_calendar_covers_year(date(2027, 6, 1)) is True
    assert _static_calendar_covers_year(date(2028, 6, 1)) is False


def test_szse_source_is_never_called_for_years_covered_by_static_calendar(monkeypatch):
    """🔴 性能红线：静态名单已覆盖该年时**不得**联网。

    `is_trading_day()` 是高频路径；CI（GitHub runner 在境外）连不上 szse.cn，
    若每次调用都打接口，整个测试套件会被重试超时拖死。
    """
    calls: list[date] = []
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar",
        lambda start, end, **kwargs: calls.append(start) or None,
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    assert resolve_is_trading_day(date(2026, 10, 16)) is True
    assert resolve_is_trading_day(date(2026, 10, 17)) is False
    assert calls == []


def test_szse_source_is_called_for_years_missing_from_static_calendar(monkeypatch):
    """未覆盖年份会**读缓存**（不是联网）——调用必须显式带 ``allow_network=False``。"""
    calls: list[tuple[date, dict]] = []
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_szse_trade_calendar",
        lambda start, end, **kwargs: calls.append((start, kwargs)) or None,
    )
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    resolve_is_trading_day(date(2028, 2, 9))
    assert len(calls) == 1
    assert calls[0][1].get("allow_network") is False


def test_runtime_resolution_never_attempts_network_for_unlisted_year(monkeypatch):
    """🔴 红线：年份不在静态名单里时，运行时判定也**绝不允许联网**。

    回归 2026-10-16 CI 事故：``backend/tests`` 的
    ``test_ic_dual_verdict_stale_as_of_b_overridable_via_env`` 用
    ``DUAL_MAX_LAG_TRADING_DAYS=99999`` 驱动 ``get_previous_trading_day``
    逐日回退 ≈385 年，隐式联网版把深交所接口调了 **139,737 次**，
    ``verify (shard 3)`` 在 ``Tests`` 步挂死 17 分钟后被取消。

    这里用「``_fetch`` 一旦被调用就 AssertionError」把红线钉在**行为**上，
    而不是断言源码里有没有某个字符串。
    """

    def _boom(self, month):  # noqa: ANN001
        raise AssertionError(f"运行时判定不得联网（试图取 {month}）")

    monkeypatch.setattr("aqsp.data.szse_calendar.SzseCalendarSource._fetch", _boom)
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )

    assert resolve_is_trading_day(date(2099, 1, 5)) is True  # 周一
    assert resolve_is_trading_day(date(2099, 1, 4)) is False  # 周日
    # 逐日回退同样不得触网
    assert resolve_previous_trading_day(date(2099, 1, 5)) == date(2099, 1, 2)
    assert resolve_next_trading_day(date(2099, 1, 5)) == date(2099, 1, 6)


def test_runtime_resolution_reads_szse_cache_without_network(tmp_path, monkeypatch):
    """离线路径必须真能吃到新鲜磁盘缓存（否则 SZSE 源在运行时是死代码）。"""
    now = szse_calendar.now_shanghai()
    (tmp_path / "2028-02.json").write_text(
        json.dumps(
            {
                "month": "2028-02",
                "fetched_at": now.isoformat(timespec="seconds"),
                "source": szse_calendar.SZSE_MONTH_LIST_URL,
                # 交易所口径示例：02-03/02-04 休市，02-07 开市
                "days": {
                    "2028-02-03": False,
                    "2028-02-04": False,
                    "2028-02-07": True,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(szse_calendar, "_default_cache_dir", lambda: tmp_path)

    def _boom(self, month):  # noqa: ANN001
        raise AssertionError("不得联网")

    monkeypatch.setattr("aqsp.data.szse_calendar.SzseCalendarSource._fetch", _boom)
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )

    assert resolve_is_trading_day(date(2028, 2, 4)) is False  # 缓存说休市
    assert resolve_is_trading_day(date(2028, 2, 7)) is True  # 缓存说开市


def test_runtime_resolution_falls_back_to_static_when_szse_cache_is_empty(monkeypatch):
    """缓存为空 ⇒ 静默回退静态名单，且不联网、不抛异常。"""

    def _boom(self, month):  # noqa: ANN001
        raise AssertionError("不得联网")

    monkeypatch.setattr("aqsp.data.szse_calendar.SzseCalendarSource._fetch", _boom)
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: None,
    )
    assert resolve_is_trading_day(date(2028, 2, 9)) is True  # 周三，静态口径开市


def test_fetch_months_is_the_explicit_network_entry_point(tmp_path):
    """``fetch_months`` 是唯一允许联网的入口（离线批处理用）。"""
    session = _FakeSession({"2026-10": _FakeResponse(200, _payload("2026-10"))})
    out = szse_calendar.fetch_months(
        ["2026-10", "2026-11"],
        source=SzseCalendarSource(tmp_path, session=session),
    )
    assert set(out) == {"2026-10", "2026-11"}
    assert out["2026-10"] is not None and len(out["2026-10"]) == 31
    assert out["2026-11"] is None  # 预置里没有 ⇒ 取数失败（None），不是 ()
    assert session.calls == ["2026-10", "2026-11"]


def test_tushare_result_short_circuits_before_the_year_guard(monkeypatch):
    """Tushare 有数据时直接返回，不触发年份判定，也不碰 SZSE。"""
    tushare_frame = pd.DataFrame({"cal_date": ["2027-02-09"], "is_open": [0]})
    monkeypatch.setattr(
        "aqsp.data.trading_calendar.load_optional_trade_calendar",
        lambda *args, **kwargs: tushare_frame,
    )

    def _boom(*args, **kwargs):
        raise AssertionError("Tushare 命中时不应走到 SZSE")

    monkeypatch.setattr("aqsp.data.trading_calendar.load_szse_trade_calendar", _boom)
    assert resolve_is_trading_day(date(2027, 2, 9)) is False


def test_repeated_failures_do_not_refetch_within_failure_memo(tmp_path):
    """网络不可达时，同一进程内不得反复重试（失败 memo 兜住）。"""
    failing = _FakeSession({"2026-10": _FakeResponse(503, None)})
    source = SzseCalendarSource(tmp_path, session=failing)
    assert source.load_month("2026-10", allow_network=True) is None
    assert source.load_month("2026-10", allow_network=True) is None
    assert source.load_month("2026-10", allow_network=True) is None
    assert failing.calls == ["2026-10"]  # 只打了一次
