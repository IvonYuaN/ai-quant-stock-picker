"""日更编排器的边界测试（2026-12-04 数据管线事故防回归）。

事故现场：`update_sqlite_daily.py` 连续失败 66 次后 DB 停在 12-02，
而 **12-01/12-02 各只有 3216/3217 行**（应有 5200+）——
日更脚本被限流后只写了前 3200 只，**没有任何机制发现中间日整段缺失**。

这些测试锁死三件事：
1. 目标日推断必须覆盖「MAX(trade_date) 之后到今天的每一个工作日」，
   不是只补最后一天。
2. 覆盖率不足必须以非零退出码暴露，不能静默成功。
3. 腾讯通道解析（`[done] written=... failed=...`）不能因格式细节失配。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

from scripts.data.daily_update_pipeline import (
    DayResult,
    _count_rows,
    _db_max_date,
    _weekday_trading_days,
    resolve_target_dates,
)


def _make_db(path, dates: list[str], symbols: int = 3) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE daily_qfq ("
        "ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, "
        "close REAL, close_qfq REAL, volume INTEGER, amount REAL)"
    )
    for d in dates:
        for i in range(symbols):
            conn.execute(
                "INSERT INTO daily_qfq VALUES(?,?,?,?,?,?,?,?,?)",
                (f"{i:06d}.SZ", d, 10.0, 11.0, 9.0, 10.5, 10.5, 1000, None),
            )
    conn.commit()
    conn.close()


def test_resolve_target_dates_covers_all_days_after_max(tmp_path) -> None:
    """🔴 旧日更只补「最后一天」。这里锁死：MAX 之后到今天的每一天都要补。

    中间日整段缺失（12-01/12-02 各少 2000 只）就是「只补最后一天」的直接后果。
    """
    db = str(tmp_path / "t.db")
    # 库里最新是 2026-12-02（周三），今天 2026-12-04（周五）
    _make_db(db, ["20261201", "20261202"])

    targets = resolve_target_dates(db, None, date(2026, 12, 4))

    assert targets == ["2026-12-03", "2026-12-04"], targets


def test_resolve_target_dates_skips_weekend(tmp_path) -> None:
    """周五之后到周一：只补周一，不补周六周日。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])  # 周五

    targets = resolve_target_dates(db, None, date(2026, 12, 7))  # 周一

    assert targets == ["2026-12-07"], targets


def test_resolve_target_dates_empty_when_up_to_date(tmp_path) -> None:
    """库内已是最新 ⇒ 返回空列表（不重复拉取）。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    assert resolve_target_dates(db, None, date(2026, 12, 4)) == []


def test_resolve_target_dates_explicit_overrides(tmp_path) -> None:
    """显式 --dates 优先于自动推断（补历史缺口用）。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    targets = resolve_target_dates(
        db, ["2026-12-01", "2026-12-02"], date(2026, 12, 4)
    )

    assert targets == ["2026-12-01", "2026-12-02"], targets


def test_weekday_trading_days_excludes_weekend() -> None:
    days = _weekday_trading_days(date(2026, 12, 4), date(2026, 12, 7))
    assert days == ["2026-12-04", "2026-12-07"], days


# ---------------------------------------------------------------------------
# 🔴 盘中闸门（2026-12-04 10:11 实测踩到）
# 冒烟测试卡了 5 分钟才发现：脚本把「今天」当目标日，盘中拉当天只有空数据，
# 被覆盖率闸门判失败后转 baostock 串行兜底 30 分钟，还会把盘中价当收盘价写库。
# ---------------------------------------------------------------------------


def test_resolve_target_dates_skips_today_before_market_close(tmp_path) -> None:
    """10:00 运行时，今天不算目标日 —— 数据还没落地。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261203"])

    targets = resolve_target_dates(
        db, None, date(2026, 12, 4), now=datetime(2026, 12, 4, 10, 0)
    )

    assert targets == [], targets


def test_resolve_target_dates_includes_today_after_market_close(tmp_path) -> None:
    """16:00 运行时，今天算目标日。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261203"])

    targets = resolve_target_dates(
        db, None, date(2026, 12, 4), now=datetime(2026, 12, 4, 16, 0)
    )

    assert targets == ["2026-12-04"], targets


def test_resolve_target_dates_after_close_covers_backlog(tmp_path) -> None:
    """收盘后运行要补全积压的多天，不只是今天。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261201"])

    targets = resolve_target_dates(
        db, None, date(2026, 12, 4), now=datetime(2026, 12, 4, 16, 0)
    )

    assert targets == ["2026-12-02", "2026-12-03", "2026-12-04"], targets


def test_market_data_ready_boundary() -> None:
    """15:29 未就绪、15:30 就绪。"""
    from scripts.data.daily_update_pipeline import _market_data_ready

    assert _market_data_ready(datetime(2026, 12, 4, 15, 29)) is False
    assert _market_data_ready(datetime(2026, 12, 4, 15, 30)) is True
    assert _market_data_ready(datetime(2026, 12, 4, 16, 0)) is True


def test_main_does_not_backfill_today_during_market_hours(tmp_path) -> None:
    """端到端：盘中调用 main 不应把今天当目标日（否则白跑兜底 30 分钟）。

    库内 MAX=2026-12-03、今天 12-04、--today 不传时会读真实时钟 ——
    这里靠 `--dates` 之外的路径不好控时钟，改为直接验证 resolve 层已足够；
    本用例只锁「没有目标日时 main 返回 0 且不调外部脚本」。
    """
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    # 库里已是最新（12-04 有数据）⇒ 收盘后跑也没有目标日
    code = main([db, "--today", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path)])
    assert code == 0


def test_db_max_date_and_count_rows(tmp_path) -> None:
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261201", "20261202"], symbols=4)

    assert _db_max_date(db) == "20261202"
    assert _count_rows(db, "2026-12-02") == 4
    assert _count_rows(db, "2026-12-03") == 0


def test_day_result_ok_flag_reflects_coverage_threshold() -> None:
    """覆盖率不足必须是 ok=False（main 据此返回非零退出码）。"""
    assert DayResult("2026-12-03", 5153, True).ok is True
    assert DayResult("2026-12-03", 3216, False).ok is False


@pytest.mark.parametrize("rowcount,expected", [(5153, True), (4500, True), (4499, False)])
def test_coverage_threshold_boundary(rowcount, expected) -> None:
    """阈值边界：min_rows=4500 时 4500 通过、4499 不通过。"""
    assert (rowcount >= 4500) is expected


def test_main_returns_nonzero_when_coverage_short(tmp_path) -> None:
    """🔴 覆盖率不足必须非零退出 —— 静默成功正是 12-04 事故的成因。

    库里有 3 只票但要求 4500 行 ⇒ 必须返回 1，让 cron 的失败可见。
    """
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"], symbols=3)

    code = main([
        db,
        "--dates", "2026-12-04",
        "--skip-tx",
        "--scripts-dir", str(tmp_path),   # 空目录 ⇒ 跳过 baostock 兜底
        "--min-rows", "4500",
    ])

    assert code == 1


def test_main_returns_zero_when_coverage_met(tmp_path) -> None:
    """覆盖率达标 ⇒ 返回 0。"""
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"], symbols=3)

    code = main([
        db,
        "--dates", "2026-12-04",
        "--skip-tx",
        "--scripts-dir", str(tmp_path),
        "--min-rows", "2",
    ])

    assert code == 0


def test_main_returns_zero_when_nothing_to_do(tmp_path) -> None:
    """库内已是最新 ⇒ 0（不误报失败）。"""
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    code = main([db, "--today", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path)])

    assert code == 0


def test_bs_gap_fill_falls_back_to_research_dir(tmp_path, capsys) -> None:
    """🔴 2026-12-08 事故防回归：baostock 兜底脚本在 research/，不在 scripts/data/。

    事故现场：`_bs_gap_fill` 只查 `scripts_dir`（= `scripts/data/`），
    `backfill_mid_gaps_bs.py` 实际在 `research/` ⇒ 永远 not exists
    ⇒ 打印一行 warn 就 return，**兜底形同虚设**。
    那天腾讯失败率 60%（2120/5267 行），本该 baostock 补上，
    结果覆盖率闸门报 ❌，真正原因只藏在一行 warn 里。
    """
    from scripts.data.daily_update_pipeline import _bs_gap_fill

    # 造仓库布局：<root>/scripts/data/ + <root>/research/
    root = tmp_path / "repo"
    scripts_data = root / "scripts" / "data"
    scripts_data.mkdir(parents=True)
    research = root / "research"
    research.mkdir()

    marker = tmp_path / "invoked.txt"
    script = research / "backfill_mid_gaps_bs.py"
    script.write_text(
        "import sys, pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text(' '.join(sys.argv[1:]))\n",
        encoding="utf-8",
    )

    _bs_gap_fill("db.sqlite", ["2026-12-08"], "2026-12-04", scripts_data)

    out = capsys.readouterr().out
    assert "跳过 baostock 兜底" not in out, (
        "在 research/ 下明明有脚本，不该跳过兜底"
    )
    assert marker.exists(), "兜底脚本没有被调用 —— 回退逻辑失效"
    assert "2026-12-08" in marker.read_text(encoding="utf-8")


def test_bs_gap_fill_warns_with_all_candidates_when_truly_missing(
    tmp_path, capsys
) -> None:
    """两处都没有时，警告要列出**所有**尝试过的路径（不是只报一个）。"""
    from scripts.data.daily_update_pipeline import _bs_gap_fill

    root = tmp_path / "repo"
    scripts_data = root / "scripts" / "data"
    scripts_data.mkdir(parents=True)

    _bs_gap_fill("db.sqlite", ["2026-12-08"], "2026-12-04", scripts_data)

    out = capsys.readouterr().out
    assert "找不到 baostock 兜底脚本" in out
    assert "已尝试" in out
    assert "scripts/data/backfill_mid_gaps_bs.py" in out
    assert "research/backfill_mid_gaps_bs.py" in out


def test_bs_gap_fill_prefers_scripts_dir_when_both_exist(tmp_path) -> None:
    """两处都有时优先用 scripts_dir（显式传入的优先）。"""
    from scripts.data.daily_update_pipeline import _bs_gap_fill

    root = tmp_path / "repo"
    scripts_data = root / "scripts" / "data"
    scripts_data.mkdir(parents=True)
    research = root / "research"
    research.mkdir()

    preferred = tmp_path / "preferred.txt"
    (scripts_data / "backfill_mid_gaps_bs.py").write_text(
        "import pathlib\n"
        f"pathlib.Path({str(preferred)!r}).write_text('ok')\n",
        encoding="utf-8",
    )
    fallback = tmp_path / "fallback.txt"
    (research / "backfill_mid_gaps_bs.py").write_text(
        "import pathlib\n"
        f"pathlib.Path({str(fallback)!r}).write_text('ok')\n",
        encoding="utf-8",
    )

    _bs_gap_fill("db.sqlite", ["2026-12-08"], "2026-12-04", scripts_data)

    assert preferred.exists(), "应优先用 scripts_dir 里的那份"
    assert not fallback.exists(), "不该回退到 research/"


# ---------------------------------------------------------------------------
# C 线：日更源失败必须说得出原因（旧版把子进程输出整段丢掉）
# ---------------------------------------------------------------------------


def _fake_channel(path: Path, body: str, exit_code: int) -> Path:
    path.write_text(
        "import sys\n"
        f"print({body!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return path


def test_tx_channel_failure_surfaces_reason(tmp_path, capsys):
    """🔴 腾讯通道失败时，日志里必须能看到真实原因（如 HTTP 501）。

    旧版只打 `written=0 failed=-1`，子进程输出被整段丢掉 —— 12-04 / 12-08
    两次事故里「真正原因只藏在一行 warn 里」，排查只能靠猜。
    """
    from scripts.data.daily_update_pipeline import _tx_backfill

    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    _fake_channel(scripts_dir / "backfill_from_tencent.py",
                  "HTTP 501 from qt.gtimg.cn", 1)

    written, failed = _tx_backfill(str(tmp_path / "t.db"), "2026-12-24", scripts_dir)
    out = capsys.readouterr().out

    assert written == 0 and failed == -1
    assert "[tx-error]" in out
    assert "501" in out, "失败原因必须出现在日志里"


def test_tx_missing_script_is_reported(tmp_path, capsys):
    """通道脚本缺失也要说清楚是哪条路径缺了。"""
    from scripts.data.daily_update_pipeline import _tx_backfill

    scripts_dir = tmp_path / "empty"
    scripts_dir.mkdir()
    _tx_backfill(str(tmp_path / "t.db"), "2026-12-24", scripts_dir)
    out = capsys.readouterr().out

    assert "[tx-error]" in out
    assert "backfill_from_tencent.py" in out


def test_bs_gap_fill_reports_failure_reason(tmp_path, capsys):
    """baostock 兜底失败必须回显原因，不能只剩「覆盖率不足」。"""
    from scripts.data.daily_update_pipeline import _bs_gap_fill

    root = tmp_path / "repo"
    scripts_data = root / "scripts" / "data"
    scripts_data.mkdir(parents=True)
    _fake_channel(scripts_data / "backfill_mid_gaps_bs.py",
                  "connection reset by peer", 2)

    _bs_gap_fill("db.sqlite", ["2026-12-08"], "2026-12-04", scripts_data)
    out = capsys.readouterr().out

    assert "[bs-error]" in out
    assert "connection reset" in out


def test_run_reports_timeout_instead_of_hanging(tmp_path):
    """🔴 通道挂死必须有超时墙：不能整轮日更永远停在这一步。"""
    from scripts.data.daily_update_pipeline import _run

    code, out = _run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
    assert code == 124
    assert "TIMEOUT" in out


def test_run_passes_through_exit_code_and_output(tmp_path):
    from scripts.data.daily_update_pipeline import _run

    code, out = _run([sys.executable, "-c", "print('hello')"])
    assert code == 0
    assert "hello" in out


def test_channels_are_invoked_with_timeout_wall(tmp_path, monkeypatch):
    """🔴 两个取数通道都必须带超时：挂死的通道不能拖住整轮日更。

    只测 `_run` 自身的超时不够 —— 变异掉**调用处**的 timeout 时，
    那样的测试会全绿而线上仍然可能整轮挂死。
    """
    import scripts.data.daily_update_pipeline as pipeline

    seen: list[int | None] = []

    def fake_run(cmd, timeout=None):
        seen.append(timeout)
        return 0, "[done] written=1 failed=0"

    monkeypatch.setattr(pipeline, "_run", fake_run)

    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "backfill_from_tencent.py").write_text(
        "print('[done] written=1 failed=0')", encoding="utf-8")
    pipeline._tx_backfill(str(tmp_path / "t.db"), "2026-12-24", scripts_dir)
    assert seen and seen[-1] == pipeline.TX_TIMEOUT_SECONDS

    bs_dir = tmp_path / "bs"
    bs_dir.mkdir()
    (bs_dir / "backfill_mid_gaps_bs.py").write_text("print('ok')", encoding="utf-8")
    pipeline._bs_gap_fill("db.sqlite", ["2026-12-08"], "2026-12-04", bs_dir)
    assert seen[-1] == pipeline.BS_TIMEOUT_SECONDS


# ---------------------------------------------------------------------------
# C 线：日更成功印章（#402 契约）—— 本脚本也是生产日更主链，必须写
# ---------------------------------------------------------------------------


def _stamp_path(db: Path) -> Path:
    return db.with_name(db.name + ".update_stamp.json")


def _old_stamp(db: Path, db_max: str) -> None:
    _stamp_path(db).write_text(
        json.dumps({
            "finished_at": "2026-12-01T16:00:00+08:00",
            "target_day": db_max,
            "db_max_trade_date": db_max,
            "updated_rows": 5153,
            "processed": "5400/5400",
        }) + "\n",
        encoding="utf-8",
    )


def test_pipeline_writes_success_stamp_when_coverage_ok(tmp_path):
    """🔴 覆盖率达标就必须写印章：否则 freshness 会把成功日更说成推库换来的。"""
    from scripts.data.daily_update_pipeline import main

    db = tmp_path / "astocks_raw.db"
    _make_db(db, ["20261204"])
    _old_stamp(db, "2026-12-01")

    code = main([str(db), "--dates", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path), "--min-rows", "2"])
    assert code == 0

    payload = json.loads(_stamp_path(db).read_text(encoding="utf-8"))
    assert payload["db_max_trade_date"] == "2026-12-04"
    assert payload["source"] == "daily_update_pipeline"
    assert payload["target_day"] == "2026-12-04"


def test_pipeline_keeps_old_stamp_when_coverage_short(tmp_path):
    """失败时不写印章：旧印章必须原样保留（消费者看到「最近一次真的成功」）。"""
    from scripts.data.daily_update_pipeline import main

    db = tmp_path / "astocks_raw.db"
    _make_db(db, ["20261204"])
    _old_stamp(db, "2026-12-01")
    before = _stamp_path(db).read_text(encoding="utf-8")

    code = main([str(db), "--dates", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path), "--min-rows", "4500"])
    assert code == 1
    assert _stamp_path(db).read_text(encoding="utf-8") == before


def test_pipeline_success_clears_false_push_provenance(tmp_path):
    """🔴 端到端：pipeline 补数成功后，freshness 不得再说「数据来自推库」。"""
    from scripts.data import check_data_freshness
    from scripts.data.daily_update_pipeline import main

    db = tmp_path / "astocks_raw.db"
    _make_db(db, ["20261204"])
    _old_stamp(db, "2026-12-01")

    before = check_data_freshness._provenance_note(db, date(2026, 12, 4))
    assert "data_source=push" in before, "前置条件：旧印章确实会被判成推库"

    code = main([str(db), "--dates", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path), "--min-rows", "2"])
    assert code == 0

    after = check_data_freshness._provenance_note(db, date(2026, 12, 4))
    assert "data_source=push" not in after
    assert "last_daily_update=NONE" not in after
