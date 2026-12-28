"""#394 情绪快照库测试（写盘层：幂等 / 原子 / 并发安全 / fail-soft）。

快照库是「以后做 prev_phase 滞回、phase_days、历史分位」的地基，
地基歪了后面全歪 —— 因此重点守：

1. **幂等**：同一 trade_date 反复 append 只留一行、值取最新（TTL 缓存会反复触发）；
2. **原子**：写失败不留半文件、不留 .tmp 垃圾；
3. **fail-soft**：目录不可写时返回 False 且不抛（情绪接口绝不能被拖垮）；
4. **接线**：``_emotion_assessment`` 评估成功后真的落盘（变异验证：删掉调用即红）。
"""

from __future__ import annotations

import csv

import pytest

import emotion_history
import market
from aqsp.regime.emotion_cycle import EmotionSnapshot, assess

# 导入期捕获原函数（autouse 夹具会 patch emotion_history_dir；解析测试
# 需要真身，测完 monkeypatch 自动还原回夹具的替身）。
_ORIG_emotion_history_dir = emotion_history.emotion_history_dir


@pytest.fixture(autouse=True)
def _isolated_dir(tmp_path, monkeypatch):
    """每个用例独立目录，互不串数据。"""
    monkeypatch.setattr(emotion_history, "emotion_history_dir", lambda: tmp_path)
    yield tmp_path


def _snapshot(**kw) -> EmotionSnapshot:
    base = dict(
        trade_date="2026-12-28",
        zt_count=60,
        dt_count=8,
        zb_count=20,
        max_boards=5,
        lianban_count=12,
        yzt_count=40,
        yzt_feedback=3.2,
        yzt_up_ratio=0.65,
        high_board_pct=-2.1,
        seal_rate=0.75,
        break_rate=0.25,
        promotion_rate=0.30,
        up_count=3800,
        down_count=1200,
    )
    base.update(kw)
    return EmotionSnapshot(**base)


def _assessment(snapshot: EmotionSnapshot) -> object:
    return assess(snapshot)  # 默认 config（config/emotion_model.yaml）


# ---------------------------------------------------------------------------
# 落点解析（issue #394：跨 release 持久是硬承诺）
# ---------------------------------------------------------------------------


def _with_real_dir(monkeypatch):
    """临时换回真身解析函数（autouse 夹具的替身让位），测完自动还原。"""
    monkeypatch.setattr(emotion_history, "emotion_history_dir", _ORIG_emotion_history_dir)


def test_dir_explicit_env_wins(monkeypatch, tmp_path):
    _with_real_dir(monkeypatch)
    monkeypatch.setenv("AQSP_EMOTION_HISTORY_DIR", str(tmp_path / "explicit"))
    assert emotion_history.emotion_history_dir() == tmp_path / "explicit"


def test_dir_uses_runtime_root_when_set(monkeypatch, tmp_path):
    _with_real_dir(monkeypatch)
    monkeypatch.delenv("AQSP_EMOTION_HISTORY_DIR", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_DATA_ROOT", str(tmp_path))
    assert emotion_history.emotion_history_dir() == tmp_path / "emotion_history"


def test_dir_falls_back_to_home_when_no_env(monkeypatch, tmp_path):
    """🔴 prod API 服务对 /opt/aqsp/data 无写权限且 env 未设时，必须回落 HOME
    基址而不是 release 目录（否则下次发版快照全孤儿）。"""
    import pathlib

    _with_real_dir(monkeypatch)
    monkeypatch.delenv("AQSP_EMOTION_HISTORY_DIR", raising=False)
    monkeypatch.delenv("AQSP_RUNTIME_DATA_ROOT", raising=False)
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    assert emotion_history.emotion_history_dir() == tmp_path / ".vibe-research" / "emotion_history"


# ---------------------------------------------------------------------------
# 基础写入
# ---------------------------------------------------------------------------


def test_append_creates_monthly_csv_with_header_and_row():
    snap = _snapshot()
    ok = emotion_history.append_emotion_history(snap, _assessment(snap))
    assert ok is True
    path = tmp_dir_for(snap.trade_date)
    assert path.name == "2026-12.csv"
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["trade_date"] == "2026-12-28"
    assert rows[0]["zt_count"] == "60"
    assert rows[0]["phase"]  # phase 落库（滞回的地基）


def tmp_dir_for(trade_date: str):
    import pathlib

    return pathlib.Path(str(emotion_history.emotion_history_dir())) / f"{trade_date[:7]}.csv"


def test_append_writes_dimensions_phase_and_composite():
    snap = _snapshot()
    emotion_history.append_emotion_history(snap, _assessment(snap))
    path = tmp_dir_for(snap.trade_date)
    with open(path, encoding="utf-8", newline="") as fh:
        row = next(csv.DictReader(fh))
    # 四维评分 + composite + phase 全部落库（issue #394 schema）
    for key in ("profit", "loss", "breadth", "focus", "composite", "phase"):
        assert key in row
    assert row["phase"]  # 非空：今日有数据必出 phase


def test_append_writes_derived_metrics_from_passed_dict():
    snap = _snapshot()
    derived = {"top_theme_share": 0.42, "hhi": 0.18}
    emotion_history.append_emotion_history(snap, _assessment(snap), derived)
    path = tmp_dir_for(snap.trade_date)
    with open(path, encoding="utf-8", newline="") as fh:
        row = next(csv.DictReader(fh))
    assert row["top_theme_share"] == "0.4200"
    assert row["hhi"] == "0.1800"


# ---------------------------------------------------------------------------
# 幂等（TTL 缓存会反复触发同一交易日的 append）
# ---------------------------------------------------------------------------


def test_same_trade_date_twice_leaves_single_updated_row():
    snap = _snapshot()
    assessment = _assessment(snap)
    assert emotion_history.append_emotion_history(snap, assessment) is True
    # 第二次：模拟 TTL 过期重算（zt_count 变化）
    snap2 = _snapshot(trade_date="2026-12-28", zt_count=80)
    assert emotion_history.append_emotion_history(snap2, _assessment(snap2)) is True
    path = tmp_dir_for("2026-12-28")
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1, "同一 trade_date 不得产生重复行"
    assert rows[0]["zt_count"] == "80", "重写必须取最新值"


def test_different_trade_date_appends_and_sorts():
    d1 = _snapshot(trade_date="2026-12-26")
    d2 = _snapshot(trade_date="2026-12-28")
    emotion_history.append_emotion_history(d1, _assessment(d1))
    emotion_history.append_emotion_history(d2, _assessment(d2))
    path = tmp_dir_for("2026-12-28")
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["trade_date"] for r in rows] == ["2026-12-26", "2026-12-28"]


def test_cross_month_writes_two_files():
    d1 = _snapshot(trade_date="2026-11-30")
    d2 = _snapshot(trade_date="2026-12-01")
    emotion_history.append_emotion_history(d1, _assessment(d1))
    emotion_history.append_emotion_history(d2, _assessment(d2))
    root = emotion_history.emotion_history_dir()
    assert (root / "2026-11.csv").exists()
    assert (root / "2026-12.csv").exists()


# ---------------------------------------------------------------------------
# 原子性 / fail-soft
# ---------------------------------------------------------------------------


def test_failed_write_leaves_no_tmp_garbage(monkeypatch, tmp_path):
    # mkstemp 成功但 replace 前崩溃：不得留下 .tmp 半文件（.lock 是锁句柄，允许残留）
    import emotion_history as eh

    def _boom(src, dst):
        raise OSError("disk on fire")

    monkeypatch.setattr(eh.os, "replace", _boom)
    snap = _snapshot()
    assert eh.append_emotion_history(snap, _assessment(snap)) is False
    leftovers = [p.name for p in tmp_path.iterdir() if ".tmp" in p.name]
    assert leftovers == [], f"失败写盘留下垃圾：{leftovers}"


def test_unwritable_root_returns_false_without_raising(tmp_path, monkeypatch):
    # 根目录下挡一个文件 ⇒ mkdir(parents=True) 必然失败（模拟只读 fs）
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file, not a dir")
    import emotion_history as eh

    monkeypatch.setattr(
        eh, "emotion_history_dir", lambda: blocker / "emotion_history"
    )
    snap = _snapshot()
    assert eh.append_emotion_history(snap, _assessment(snap)) is False


def test_missing_trade_date_returns_false():
    assert emotion_history.append_emotion_history(_snapshot(trade_date=""), _assessment(_snapshot())) is False


# ---------------------------------------------------------------------------
# 读侧
# ---------------------------------------------------------------------------


def test_read_returns_rows_sorted_across_months():
    for d in ("2026-11-30", "2026-12-01", "2026-12-26"):
        snap = _snapshot(trade_date=d)
        emotion_history.append_emotion_history(snap, _assessment(snap))
    rows = emotion_history.read_emotion_history()
    assert [r["trade_date"] for r in rows] == ["2026-11-30", "2026-12-01", "2026-12-26"]


def test_read_single_day_returns_one_row():
    snap = _snapshot(trade_date="2026-12-28")
    emotion_history.append_emotion_history(snap, _assessment(snap))
    rows = emotion_history.read_emotion_history("2026-12-28")
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# 接线：_emotion_assessment 评估成功后真的落盘
# ---------------------------------------------------------------------------


def test_assessment_success_writes_history(monkeypatch, tmp_path):
    """变异验证点：删掉 market.py 里的 append 调用，本用例即红。"""
    from breadth_fixtures import complete_breadth

    zt = [{"c": "000001", "lbc": 3, "zdp": 10.0, "hybk": "金融"}]
    yzt = [{"c": "000002", "zdp": 5.0}]
    monkeypatch.setattr(
        market.astock,
        "em_zt_topic_pool",
        lambda endpoint, date, sort="fbt:asc": (
            zt if endpoint == "getTopicZTPool" else yzt if endpoint == "getYesterdayZTPool" else []
        ),
    )
    monkeypatch.setattr(market, "_breadth_counts", lambda: complete_breadth("20261228", up=4000, down=900))

    result = market._emotion_assessment(
        resolved="20261228",
        zt=zt,
        zb_count=5,
        dt_count=2,
        yzt=yzt,
        boards=[3],
        lianban_count=1,
        yzt_count=1,
        seal_rate=0.8,
        break_rate=0.2,
        promotion_rate=1.0,
    )
    assert result, "评估必须成功（否则谈不上落盘）"
    rows = emotion_history.read_emotion_history("2026-12-28")
    assert len(rows) == 1, "_emotion_assessment 成功后必须落一行快照"
    assert rows[0]["zt_count"] == "1"
    assert rows[0]["phase"]


def test_assessment_failure_writes_nothing(monkeypatch, tmp_path):
    """评估抛异常 ⇒ 什么都不写，且接口照常返回 {}（fail-soft 双保险）。"""
    def _boom(snapshot, config=None):
        raise RuntimeError("model exploded")

    monkeypatch.setattr("aqsp.regime.emotion_cycle.assess", _boom)
    result = market._emotion_assessment(
        resolved="20261228",
        zt=[{"c": "000001", "lbc": 3, "zdp": 10.0}],
        zb_count=5,
        dt_count=2,
        yzt=[],
        boards=[3],
        lianban_count=1,
        yzt_count=0,
        seal_rate=0.8,
        break_rate=0.2,
        promotion_rate=None,
    )
    assert result == {}
    assert emotion_history.read_emotion_history() == []
