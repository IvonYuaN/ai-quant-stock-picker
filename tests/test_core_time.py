from __future__ import annotations

from datetime import datetime, date

import pandas as pd

from aqsp.core.time import (
    now_shanghai,
    today_shanghai,
    to_shanghai,
    to_iso8601,
    parse_iso8601,
    is_trading_day,
    get_previous_trading_day,
    get_next_trading_day,
    market_hours,
    is_market_open,
    SHANGHAI_TZ,
)


def test_now_shanghai_has_timezone():
    dt = now_shanghai()
    assert dt.tzinfo is not None
    assert str(dt.tzinfo) == "Asia/Shanghai"


def test_today_shanghai_returns_date():
    d = today_shanghai()
    assert isinstance(d, date)


def test_to_shanghai_converts_naive():
    naive = datetime(2026, 5, 27, 10, 30)
    aware = to_shanghai(naive)
    assert aware.tzinfo == SHANGHAI_TZ
    assert aware.hour == 10


def test_to_shanghai_converts_other_tz():
    utc_dt = datetime(2026, 5, 27, 2, 30, tzinfo=SHANGHAI_TZ)
    result = to_shanghai(utc_dt)
    assert result.tzinfo == SHANGHAI_TZ


def test_to_iso8601_format():
    dt = datetime(2026, 5, 27, 10, 30, 45, tzinfo=SHANGHAI_TZ)
    iso_str = to_iso8601(dt)
    assert "2026-05-27T10:30:45+08:00" in iso_str


def test_parse_iso8601():
    iso_str = "2026-05-27T10:30:45+08:00"
    dt = parse_iso8601(iso_str)
    assert dt.year == 2026
    assert dt.month == 5
    assert dt.day == 27
    assert dt.hour == 10
    assert dt.tzinfo == SHANGHAI_TZ


def test_is_trading_day_weekdays():
    assert is_trading_day(date(2026, 5, 27))
    assert is_trading_day(date(2026, 5, 28))


def test_is_trading_day_weekends():
    assert not is_trading_day(date(2026, 5, 31))
    assert not is_trading_day(date(2026, 6, 7))


def test_is_trading_day_a_share_2026_holidays():
    assert not is_trading_day(date(2026, 2, 17))
    assert not is_trading_day(date(2026, 4, 6))
    assert not is_trading_day(date(2026, 6, 19))
    assert not is_trading_day(date(2026, 9, 25))
    assert is_trading_day(date(2026, 6, 18))
    assert is_trading_day(date(2026, 6, 22))
    assert get_previous_trading_day(date(2026, 6, 22)) == date(2026, 6, 18)
    assert get_next_trading_day(date(2026, 6, 18)) == date(2026, 6, 22)


def test_is_trading_day_2026_national_day_window_matches_exchange_notice():
    """2026 中秋/国庆窗口必须与交易所公告逐日一致。

    依据：深交所《关于2026年中秋节、国庆节休市安排的通知》（2026-09-17）原文：
      「9月25日（星期五）至9月27日（星期日）休市，9月28日（星期一）起照常开市。
        10月1日（星期四）至10月7日（星期三）休市，**10月8日（星期四）起照常开市**。
        另外，9月20日（星期日）、10月10日（星期六）为周末休市。」

    ⚠️ 回归守卫（issue #310）：`config/trading_holidays.json` 曾把 `2026-10-08`
    误列入 `holidays`，导致 prod 的 `data-refresh` 判其为「非交易日」而跳过 ⇒
    `daily_qfq` **永久缺失该交易日约 4400 只标的日线**（实测 range 停在 20260930）。
    该文件还曾把 `2026-09-27` / `2026-10-10` 放进 `makeup_workdays`，而
    `_is_basic_trading_day()` 对 `makeup_workdays` 无条件返回 True ⇒ 公告明写
    「周末休市」的两天被判成交易日。
    """
    # 中秋：9/25(五)–9/27(日) 休市，9/28(一) 照常开市
    assert not is_trading_day(date(2026, 9, 25))
    assert not is_trading_day(date(2026, 9, 27))  # 周日 + 公告「周末休市」
    assert is_trading_day(date(2026, 9, 28))

    # 国庆：10/1(四)–10/7(三) 休市
    for day in (1, 2, 5, 6, 7):
        assert not is_trading_day(date(2026, 10, day)), f"2026-10-0{day} 应休市"

    # 🔴 公告明写「10月8日（星期四）起照常开市」—— 本用例的核心回归点
    assert is_trading_day(date(2026, 10, 8)), (
        "2026-10-08 是交易日（交易所公告「照常开市」）；"
        "若判为休市，data-refresh 会静默跳过该日，永久缺失一根 K 线（issue #310）"
    )
    assert is_trading_day(date(2026, 10, 9))

    # 10/10(六) 公告「周末休市」⇒ 非交易日（调休上班日不是交易日）
    assert not is_trading_day(date(2026, 10, 10))

    # 链路：10-08 必须真的在交易日链上，不能被跳过
    assert get_previous_trading_day(date(2026, 10, 9)) == date(2026, 10, 8)
    assert get_next_trading_day(date(2026, 9, 30)) == date(2026, 10, 8)


def test_is_trading_day_2026_spring_festival_window_matches_exchange_notice():
    """2026 春节窗口必须与交易所公告逐日一致（issue #312）。

    依据：上交所《关于2026年春节休市安排的公告》（上证公告〔2026〕5号）原文：
      「休市安排：2月15日（星期日）至2月23日（星期一）休市，
        2月24日（星期二）起照常开市。
        另外，2月14日（星期六）、2月28日（星期六）为周末休市。」
    （国务院办公厅 国办发明电〔2025〕7号：春节 2/15–2/23 放假调休共 9 天，
      2/14、2/28 上班——但调休上班日一律落在周末，交易所周末一律休市。）

    ⚠️ 回归守卫：`config/trading_holidays.json` 曾整段缺 `2026-02-23`（周一），
    使其落进「工作日即开市」回退而成为幽灵交易日；且 `makeup_workdays`
    曾把 `2026-02-15`（实为假期首日）与 `2026-02-28`（周末休市）无条件判成
    交易日，令交易日链错位（prev(02-17) 曾返回 02-15，正解 02-13）。
    """
    # 春节全窗口 02-15 ~ 02-23 休市（含周一 02-23，曾整段缺失）
    for day in range(15, 24):
        assert not is_trading_day(date(2026, 2, day)), f"2026-02-{day} 应休市"

    # 调休上班日（周末）不是交易日 —— makeup_workdays 语义已废除
    assert not is_trading_day(date(2026, 2, 14))
    assert not is_trading_day(date(2026, 2, 28))

    # 窗口两端照常开市
    assert is_trading_day(date(2026, 2, 13))
    assert is_trading_day(date(2026, 2, 24))

    # 交易日链不得再被周末调休拉偏
    assert get_previous_trading_day(date(2026, 2, 17)) == date(2026, 2, 13)
    assert get_next_trading_day(date(2026, 2, 13)) == date(2026, 2, 24)
    assert get_previous_trading_day(date(2026, 2, 24)) == date(2026, 2, 13)


def test_is_trading_day_2027_national_day_window_matches_exchange_notice():
    """2027 元旦/国庆窗口必须与交易所公告逐日一致（issue #314）。

    依据：国务院办公厅《关于2027年部分节假日安排的通知》
    （国办发明电〔2026〕10号，2026-11-05）原文：
      「元旦：1月1日（周五）至3日（周日）放假，共3天。」
      「国庆节：10月1日（周五）至7日（周四）放假调休，共7天。
        9月26日（周日）、10月9日（周六）上班。」
    上交所《关于2027年部分节假日休市安排的通知》（上证函〔2026〕4229号，
    2026-12-23）原文：
      「元旦：1月1日（星期五）至1月3日（星期日）休市，1月4日（星期一）起照常开市。」
      「国庆节：10月1日（星期五）至10月7日（星期四）休市，
        10月8日（星期五）起照常开市。另外，9月26日（星期日）、
        10月9日（星期六）为周末休市。」

    ⚠️ 调休上班日（1/31、2/14、5/8、9/26、10/9）一律落在周末，
    交易所周末一律休市 ⇒ 不是交易日（makeup_workdays 已废除，#313）。
    """
    # 元旦：01-01(五)–01-03(日) 休市，01-04(一) 照常开市
    assert not is_trading_day(date(2027, 1, 1))
    assert not is_trading_day(date(2027, 1, 2))  # 周六（窗口内）
    assert not is_trading_day(date(2027, 1, 3))  # 周日（窗口内）
    assert is_trading_day(date(2027, 1, 4))

    # 国庆：10-01(五)–10-07(四) 休市
    for day in (1, 2, 3, 4, 5, 6, 7):
        assert not is_trading_day(date(2027, 10, day)), f"2027-10-{day:02d} 应休市"

    # 🔴 公告明写「10月8日（星期五）起照常开市」
    assert is_trading_day(date(2027, 10, 8)), (
        "2027-10-08 是交易日（交易所公告「照常开市」）；"
        "若判为休市，data-refresh 会静默跳过该日，永久缺失一根 K 线（issue #310 同类）"
    )
    assert not is_trading_day(date(2027, 10, 9))  # 周六（调休上班日）休市

    # 链路：窗口边界不得错位
    assert get_previous_trading_day(date(2027, 10, 9)) == date(2027, 10, 8)
    assert get_next_trading_day(date(2027, 9, 30)) == date(2027, 10, 8)


def test_is_trading_day_2027_spring_festival_window_matches_exchange_notice():
    """2027 春节窗口必须与交易所公告逐日一致（issue #314）。

    依据：国务院办公厅 国办发明电〔2026〕10号原文：
      「春节：2月5日（农历除夕、周五）至13日（农历正月初八、周六）
        放假调休，共9天。1月31日（周日）、2月14日（周日）上班。」
    上交所 上证函〔2026〕4229号原文：
      「春节：2月5日（星期五）至2月13日（星期六）休市，
        2月15日（星期一）起照常开市。
        另外，1月31日（星期日）、2月14日（星期日）为周末休市。」

    ⚠️ 2027 春节除夕（02-05）即假期首日；02-13（周六）是窗口末日；
    02-14（周日）是调休上班日但交易所周末休市 ⇒ 不是交易日。
    """
    # 春节全窗口 02-05 ~ 02-13 休市（含周五 02-05 除夕与周六 02-13）
    for day in range(5, 14):
        assert not is_trading_day(date(2027, 2, day)), f"2027-02-{day} 应休市"

    # 调休上班日（周末）不是交易日
    assert not is_trading_day(date(2027, 1, 31))
    assert not is_trading_day(date(2027, 2, 14))

    # 窗口两端照常开市
    assert is_trading_day(date(2027, 2, 4))
    assert is_trading_day(date(2027, 2, 15))

    # 交易日链不得被周末调休拉偏
    assert get_previous_trading_day(date(2027, 2, 8)) == date(2027, 2, 4)
    assert get_next_trading_day(date(2027, 2, 4)) == date(2027, 2, 15)
    assert get_previous_trading_day(date(2027, 2, 15)) == date(2027, 2, 4)


def test_static_holiday_overrides_runtime_calendar_open_flag():
    from aqsp.data.trading_calendar import resolve_is_trading_day

    calendar = pd.DataFrame([{"cal_date": "20260619", "is_open": 1}])

    assert not resolve_is_trading_day(date(2026, 6, 19), calendar_df=calendar)


def test_static_holiday_overrides_runtime_calendar_previous_and_next_trade_day():
    from aqsp.data.trading_calendar import (
        resolve_next_trading_day,
        resolve_previous_trading_day,
    )

    calendar = pd.DataFrame(
        [
            {"cal_date": "20260618", "is_open": 1},
            {"cal_date": "20260619", "is_open": 1},
            {"cal_date": "20260622", "is_open": 1},
        ]
    )

    assert resolve_previous_trading_day(
        date(2026, 6, 22), calendar_df=calendar
    ) == date(2026, 6, 18)
    assert resolve_next_trading_day(date(2026, 6, 18), calendar_df=calendar) == date(
        2026, 6, 22
    )


def test_get_previous_trading_day():
    friday = date(2026, 5, 30)
    assert get_previous_trading_day(friday) == date(2026, 5, 29)
    tuesday = date(2026, 6, 3)
    assert get_previous_trading_day(tuesday) == date(2026, 6, 2)


def test_market_hours():
    dt = datetime(2026, 5, 27, 12, 0, tzinfo=SHANGHAI_TZ)
    open_time, close_time = market_hours(dt)
    assert open_time.hour == 9
    assert open_time.minute == 30
    assert close_time.hour == 15
    assert close_time.minute == 0


def test_is_market_open():
    trading_hours = datetime(2026, 5, 27, 10, 0, tzinfo=SHANGHAI_TZ)
    assert is_market_open(trading_hours)
    after_close = datetime(2026, 5, 27, 16, 0, tzinfo=SHANGHAI_TZ)
    assert not is_market_open(after_close)
    weekend = datetime(2026, 5, 31, 10, 0, tzinfo=SHANGHAI_TZ)
    assert not is_market_open(weekend)
