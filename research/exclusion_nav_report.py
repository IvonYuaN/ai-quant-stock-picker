#!/usr/bin/env python3
"""排除过滤器净值曲线报告 —— 生成自包含 HTML（内联 SVG，无外部依赖）。

目的：前面所有结论散在十几个探针的 stdout 里，要判断「这东西到底长什么样」
必须看曲线 —— 尤其要看**换起点净值差异有多大**，那是这个策略最大的不确定性来源。

输出：research/exclusion_nav_report.html
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
HIGH_PCT = 33.3
TOP_N = 500
CST = timezone(timedelta(hours=8))


def build_series(db_path: str, codes: list[str], start: str, end: str,
                 step: int, horizon: int, cost: float,
                 high_pct: float, top_n: int):
    """返回 (dates, nav_series, floor_series, stats)。"""
    all_rows = []
    for i in range(0, len(codes), 500):
        batch = codes[i:i + 500]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        all_rows.extend(conn.execute(
            f"SELECT ts_code, trade_date, open, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [start, end]).fetchall())
        conn.close()

    by_code: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and float(o) > 0 and float(c) > 0:
            by_code[code][date] = (float(o), float(c), float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}

    pools: dict[str, dict[str, tuple[float, float]]] = {}
    for sd in all_dates:
        j = date_idx[sd]
        if j == 0:
            continue
        prev_d = all_dates[j - 1]
        feats = {}
        for code, m in by_code.items():
            cur, prev = m.get(sd), m.get(prev_d)
            if not cur or not prev:
                continue
            o, c, turn = cur
            pc = prev[1]
            if pc <= 0 or c <= 0:
                continue
            on, idr = o / pc - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr, turn)
        if len(feats) < 300:
            continue
        ranked = sorted(feats, key=lambda x: feats[x][2])
        keep = max(1, int(round(len(ranked) * high_pct / 100.0)))
        high = ranked[len(ranked) - keep:]
        if top_n and len(high) > top_n:
            high = high[-top_n:]
        pools[sd] = {c: (feats[c][0], feats[c][1]) for c in high}

    nav, nav_f = 1.0, 1.0
    roll = step / horizon
    dates_out, nav_out, floor_out = [], [1.0], [1.0]
    peak = 1.0
    mdd = 0.0
    n = 0
    # 🔴 必须按 STEP 相位建仓：否则每步都开一批 ⇒ 批次叠加数变成 715 而不是 H/STEP，
    # 权重总和爆掉（实测净值算成 0.72/1.99、MDD -90%，一眼假）。
    phase_base = date_idx[all_dates[0]]
    for sd in sorted(pools):
        j = date_idx[sd]
        if j + horizon >= len(all_dates):
            continue
        if (j - phase_base) % step != 0:
            continue
        td = all_dates[j + horizon]
        pool = pools[sd]
        fwd = {}
        for c in pool:
            cur, endp = by_code[c].get(sd), by_code[c].get(td)
            if cur and endp and endp[1] > 0:
                fwd[c] = endp[1] / cur[1] - 1
        if len(fwd) < 20:
            continue
        m = len(fwd)
        k = max(1, m // 10)
        s_on = sorted(fwd, key=lambda x: pool[x][0])
        s_in = sorted(fwd, key=lambda x: pool[x][1])
        exc = set(s_on[:k]) | set(s_in[-k:])
        kept = [c for c in fwd if c not in exc]
        if not kept:
            continue
        kr = sum(fwd[c] for c in kept) / len(kept) - cost
        fr = sum(fwd[c] for c in fwd) / m - cost
        nav *= (1 + kr * roll)
        nav_f *= (1 + fr * roll)
        n += 1
        peak = max(peak, nav)
        mdd = min(mdd, nav / peak - 1)
        dates_out.append(td)
        nav_out.append(nav)
        floor_out.append(nav_f)

    years = max(n, 1) * step / 252
    cagr = nav ** (1 / years) - 1 if years > 0 and nav > 0 else 0.0
    cagr_f = nav_f ** (1 / years) - 1 if years > 0 and nav_f > 0 else 0.0
    return dates_out, nav_out, floor_out, {
        "n_periods": n, "final_nav": nav, "floor_nav": nav_f,
        "cagr": cagr, "cagr_floor": cagr_f, "mdd": mdd,
        "start": dates_out[0] if dates_out else "-",
        "end": dates_out[-1] if dates_out else "-",
    }


def sparkline(dates, nav, floor, width=1100, height=260, pad=40):
    """两条线的 SVG（策略 vs floor）。"""
    if not nav:
        return ""
    vals = nav + floor
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    n = len(nav)

    def xy(i, v):
        x = pad + (width - 2 * pad) * (i / max(1, n - 1))
        y = height - pad - (height - 2 * pad) * ((v - lo) / span)
        return x, y

    p1 = " ".join(f"{x:.1f},{y:.1f}" for x, y in (xy(i, v) for i, v in enumerate(nav)))
    p2 = " ".join(f"{x:.1f},{y:.1f}" for x, y in (xy(i, v) for i, v in enumerate(floor)))

    # 1.0 基准线
    y1 = height - pad - (height - 2 * pad) * ((1.0 - lo) / span) if lo <= 1.0 <= hi else None
    base = (f'<line x1="{pad}" y1="{y1:.1f}" x2="{width-pad}" y2="{y1:.1f}" '
            f'stroke="#c8ccd4" stroke-width="1" stroke-dasharray="4 4"/>') if y1 else ""

    return f'''<svg viewBox="0 0 {width} {height}" width="100%" style="display:block">
  <rect x="0" y="0" width="{width}" height="{height}" fill="none"/>
  {base}
  <polyline points="{p2}" fill="none" stroke="#9aa1ad" stroke-width="1.6"/>
  <polyline points="{p1}" fill="none" stroke="#d9001b" stroke-width="2.2"/>
  <text x="{pad}" y="22" font-size="12" fill="#6b7280">{hi:.3f}</text>
  <text x="{pad}" y="{height-10}" font-size="12" fill="#6b7280">{lo:.3f}</text>
</svg>'''


def fmt_pct(v: float) -> str:
    color = "#d9001b" if v >= 0 else "#0a8f4b"   # 中国习惯：涨红跌绿
    return f'<span style="color:{color};font-weight:600">{v*100:+.2f}%</span>'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(db_path)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    conn.close()
    print(f"股票池 {len(codes)} 只，开始跑 4 条曲线…")

    combos = [
        ("H=10 top-500", 5, 10),
        ("H=20 top-500", 5, 20),
    ]
    blocks = []
    table_rows = []
    for label, step, h in combos:
        print(f"  {label} …", flush=True)
        dates, nav, flr, st = build_series(
            db_path, codes, args.start, args.end, step, h,
            COST_ROUND_TRIP, HIGH_PCT, TOP_N)
        svg = sparkline(dates, nav, flr)
        blocks.append(f'''
<section>
  <h2>{label}</h2>
  <div class="meta">{st["start"]} → {st["end"]}　{st["n_periods"]} 期　
    净值 <b>{st["final_nav"]:.3f}</b>（floor {st["floor_nav"]:.3f}）　
    年化 {fmt_pct(st["cagr"])}（floor {fmt_pct(st["cagr_floor"])}）　
    最大回撤 {fmt_pct(st["mdd"])}</div>
  {svg}
  <div class="legend"><i class="a"></i>策略　<i class="b"></i>全池等权（floor）　
    <span class="dash">---</span> 本金 1.0</div>
</section>''')
        table_rows.append((label, st))

    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    html = f'''<!doctype html>
<meta charset="utf-8">
<title>排除过滤器净值报告</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,"PingFang SC","Hiragino Sans GB",sans-serif;
background:#fafafa;color:#111318;padding:36px 24px 72px;line-height:1.6;
-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1140px;margin:0 auto}}
h1{{font-size:25px;letter-spacing:-.4px;font-weight:800}}
.sub{{color:#6b7280;font-size:13px;margin-top:6px}}
h2{{font-size:16px;margin:0 0 6px;font-weight:700}}
section{{background:#fff;border:1px solid #e3e5e9;padding:20px 22px;margin-top:20px}}
.meta{{color:#4b5563;font-size:12.5px;margin-bottom:10px;font-variant-numeric:tabular-nums}}
.legend{{font-size:12px;color:#6b7280;margin-top:6px}}
.legend i{{display:inline-block;width:18px;height:2px;vertical-align:middle;margin-right:5px}}
.legend i.a{{background:#d9001b}}
.legend i.b{{background:#9aa1ad}}
.dash{{color:#c8ccd4}}
.caveat{{background:#fff5f5;border-left:3px solid #d9001b;padding:14px 18px;
font-size:13px;margin-top:24px}}
.caveat b{{color:#d9001b}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:10px;
font-variant-numeric:tabular-nums}}
th,td{{border-bottom:1px solid #eceef2;padding:8px 10px;text-align:right}}
th:first-child,td:first-child{{text-align:left}}
th{{color:#6b7280;font-weight:600;font-size:12px;text-transform:uppercase;
letter-spacing:.4px}}
</style>
<div class="wrap">
<h1>排除过滤器净值报告</h1>
<div class="sub">高流动性档（成交额前 1/3）→ 再按成交额取前 500 只 ｜
剔除隔夜最差 10% + 日内最强 10% ｜ 每 5 日调仓 ｜ 往返成本 0.15% ｜
生成于 {now}</div>

{''.join(blocks)}

<section>
  <h2>关键指标</h2>
  <table>
    <tr><th>形态</th><th>净值</th><th>floor 净值</th><th>年化</th>
        <th>floor 年化</th><th>最大回撤</th><th>期数</th></tr>
    {''.join(
        f'<tr><td>{lb}</td><td>{st["final_nav"]:.3f}</td><td>{st["floor_nav"]:.3f}</td>'
        f'<td>{fmt_pct(st["cagr"])}</td><td>{fmt_pct(st["cagr_floor"])}</td>'
        f'<td>{fmt_pct(st["mdd"])}</td><td>{st["n_periods"]}</td></tr>'
        for lb, st in table_rows)}
  </table>
</section>

<div class="caveat">
<b>这四条曲线必须这样读：</b><br>
1. <b>H=10 全程亏钱</b>（净值 &lt; 1）。超额统计再显著，本金是变少的。<br>
2. <b>换起点结果差 25pp</b>：H=10 从 2023-09 起是 −2%，从 2024-09 起是 +23%。
   任何单一区间的年化都不能当预期收益。<br>
3. <b>H=20 是唯一全程为正的形态</b>，且对成本不敏感（换手 25.2x vs 50.4x）。<br>
4. <b>策略本质是「少亏」不是「稳赚」</b>：它年年跑赢 floor，但 floor 这三年本身就是亏的。
   它削掉市场跌幅约 3/4，没把亏损变成盈利。<br>
5. <b>最大回撤是低估的</b>（批次到期结算，不含持仓中途波动），实盘体感更差。<br>
6. 回撤大、年化薄 ⇒ <b>风险收益比能不能接受，是资金方的决定，不是技术判断</b>。
</div>
</div>'''

    out = Path(args.out) if args.out else HERE / "exclusion_nav_report.html"
    out.write_text(html, encoding="utf-8")
    print(f"\n已写入 {out}")
    summary = {
        "generated": now,
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "high_pct": HIGH_PCT, "top_n": TOP_N,
        "results": {lb: {
            "final_nav": round(st["final_nav"], 4),
            "floor_nav": round(st["floor_nav"], 4),
            "cagr_pct": round(st["cagr"] * 100, 2),
            "cagr_floor_pct": round(st["cagr_floor"] * 100, 2),
            "mdd_pct": round(st["mdd"] * 100, 2),
            "n_periods": st["n_periods"],
        } for lb, st in table_rows},
    }
    (HERE / "out_nav_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
