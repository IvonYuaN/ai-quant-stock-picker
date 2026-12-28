"""market_exhaustion spike 探针（预注册 research/market_exhaustion_preregistration.md）。

冻结定义：
- 触发日 T：profit 评分 ≤ 25（冰点，生产 emotion_model.yaml 口径）
- 动作：T+1 开盘买入 T 日全市场等权池，T+2 开盘卖出（H=1，无重叠采样）
- 成本：双边 0.15%；基准 = 同池同窗口全市场等权 T+1→T+2
- 命中：扣成本超额 > 0 且非重叠 t ≥ 2.0；先过绝对收益再谈 t
- n_trials = 1（单类单定义，不扫变体）

最简实现交叉验证（口径纪律 §3.6.1-4）：冰点 = 当日涨停家数 ≤ 20 的极端口径，
两者冲突信最简。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

DB = sys.argv[1] if len(sys.argv) > 1 else "/opt/aqsp-runner/data/astocks_raw.db"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "out_market_exhaustion.json")
COST = 0.0015  # 双边 0.15%
PROFIT_FREEZE = 25.0


def limit_pct(ts_code: str) -> float:
    """主板 10%，创业板/科创板 20%（ST 简化忽略——v1 口径同生产模型）。"""
    head = ts_code[:3]
    if head.startswith(("688", "300", "301")):
        return 20.0
    return 10.0


def main() -> None:
    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA busy_timeout = 60000")

    # 全量日线：code -> list of (date, open, close, high, low, pct)
    rows = conn.execute(
        "SELECT ts_code, trade_date, open, close, high, low FROM daily_qfq"
        " WHERE open IS NOT NULL AND close IS NOT NULL AND open > 0 AND close > 0"
        " AND trade_date >= 20230905 ORDER BY ts_code, trade_date"
    ).fetchall()
    by_sym: dict[str, list[tuple[str, float, float, float, float, float]]] = {}
    for sym, d, o, c, h, low_ in rows:
        by_sym.setdefault(sym, []).append((d, o, c, h, low_))

    dates = sorted({r[1] for r in rows})
    date_idx = {d: i for i, d in enumerate(dates)}

    # 日度截面（按日期对齐）
    OPEN = np.full((len(dates), len(sorted(by_sym))), np.nan)
    C = np.full((len(dates), len(sorted(by_sym))), np.nan)
    HIGH = np.full((len(dates), len(sorted(by_sym))), np.nan)
    syms = sorted(by_sym)
    col = {s: i for i, s in enumerate(syms)}
    for s in syms:
        for d, o, c, h, low_ in by_sym[s]:
            OPEN[date_idx[d], col[s]] = o
            C[date_idx[d], col[s]] = c
            HIGH[date_idx[d], col[s]] = h

    prev_close = np.vstack([np.full((1, len(syms)), np.nan), C[:-1]])
    pct = (C - prev_close) / prev_close * 100.0

    # 涨停判定：涨幅 ≥ limit-0.5（收盘接近涨停价；v1 不细分封板/炸板）
    is_zt = np.zeros_like(pct, dtype=bool)
    for j, s in enumerate(syms):
        lim = limit_pct(s)
        is_zt[:, j] = pct[:, j] >= (lim - 0.5)

    zt_count = is_zt.sum(axis=1)

    # ---- profit 维度评分（emotion_model.yaml 口径）----
    # yzt_feedback：昨日涨停股今日平均涨跌幅；[floor=-3, ceil=6] 归一化 0-100
    # yzt_up_ratio：昨日涨停股今日上涨占比；[0.20, 0.80]
    # seal_rate：用「涨停且收在最高价附近」近似封板（high ≥ close*0.999）——v1 简化
    # promotion_rate：昨日 ≥2 板今日仍涨停占比（晋级）——用连续涨停近似
    yzt_feedback = np.full(len(dates), np.nan)
    yzt_up_ratio = np.full(len(dates), np.nan)
    seal_rate = np.full(len(dates), np.nan)
    promotion_rate = np.full(len(dates), np.nan)

    H = C.shape[0]
    for i in range(1, H):
        zt_yday = is_zt[i - 1]  # 昨日涨停集合
        zt_today = is_zt[i]
        if zt_yday.sum() < 5:  # 样本太少不评（与生产 fail-closed 同精神）
            continue
        fb = pct[i][zt_yday].mean()  # 昨日涨停股今日平均涨跌幅
        yr = (pct[i][zt_yday] > 0).mean()
        # 封板近似：今日涨停票中收盘 ≥ 最高价×0.995（收在最高附近 = 封住）
        seal = np.mean(
            np.where(
                zt_today,
                HIGH[i] <= C[i] * 1.005,
                False,
            )
        )
        # 晋级：昨日涨停且今日仍涨停（连续 2 板）占昨日涨停比例
        promo = (zt_today & zt_yday).sum() / max(zt_yday.sum(), 1)
        yzt_feedback[i] = fb
        yzt_up_ratio[i] = yr
        seal_rate[i] = seal
        promotion_rate[i] = promo

    def norm(v: float, floor: float, ceil: float) -> float | None:
        if v is None or np.isnan(v):
            return None
        if v <= floor:
            return 0.0
        if v >= ceil:
            return 100.0
        return (v - floor) / (ceil - floor) * 100.0

    profit = np.full(len(dates), np.nan)
    for i in range(len(dates)):
        parts = [
            (norm(yzt_feedback[i], -3.0, 6.0), 0.40),
            (norm(yzt_up_ratio[i], 0.20, 0.80), 0.20),
            (norm(seal_rate[i], 0.45, 0.90), 0.20),
            (norm(promotion_rate[i], 0.05, 0.40), 0.20),
        ]
        vals = [v for v, _ in parts if v is not None]
        if not vals:
            continue  # fail-closed
        wsum = sum(w for v, w in parts if v is not None)
        profit[i] = sum(v * w for v, w in parts if v is not None) / wsum

    freezing = (profit <= PROFIT_FREEZE) & ~np.isnan(profit)
    n_freeze = int(freezing.sum())
    print(f"freezing days: {n_freeze} / {len(dates)}")

    # ---- T+1→T+2 收益（位置索引，禁 shift(-N)）----
    # universe：T 日有行的票；buy at T+1 open, sell at T+2 open
    def next_ret(i: int) -> float:
        """T 日池票的 T+1→T+2 开盘收益中位数（等权用均值更稳，用均值）。"""
        if i + 2 >= H:
            return np.nan
        mask = ~np.isnan(OPEN[i])  # T 日有行情（近似在市）
        r = OPEN[i + 2][mask] / OPEN[i + 1][mask] - 1.0
        r = r[np.isfinite(r) & (r > -0.95)]  # 剔退市极端与坏数据
        return float(r.mean()) if len(r) > 100 else np.nan

    signal_rets, bench_rets = [], []
    for i in range(len(dates) - 2):
        if freezing[i] and not np.isnan(next_ret(i)):
            signal_rets.append((dates[i], next_ret(i)))
        if not np.isnan(next_ret(i)):
            bench_rets.append(next_ret(i))

    sig = np.array([r for _, r in signal_rets])
    bench = np.array(bench_rets)
    sig_excess = sig - COST * 2
    bench_net = bench - COST * 2

    t_stat = (
        float(sig_excess.mean() / sig_excess.std() * np.sqrt(len(sig_excess)))
        if len(sig_excess) > 2 and sig_excess.std() > 0
        else float("nan")
    )
    bench_mean = float(bench_net.mean())

    # 择时检验：冰点日次日收益 vs 非冰点日次日收益（两样本 Welch t）
    # α/β 归因不适用：信号仓位 = 全市场等权（纯择时无选股），信号日收益与该日
    # 市场收益同源，分解天然退化 ⇒ 标注 N/A（诚实口径）
    alpha = beta = float("nan")
    day_ret = {}
    for i in range(len(dates) - 2):
        v = next_ret(i)
        if not np.isnan(v):
            day_ret[dates[i]] = v
    frz = np.array([day_ret[d] - COST * 2 for d, _ in signal_rets])
    non_frz = np.array(
        [v - COST * 2 for d, v in day_ret.items() if d not in {x for x, _ in signal_rets}]
    )
    if len(frz) > 2 and len(non_frz) > 2 and frz.std() > 0 and non_frz.std() > 0:
        # Welch t（不等方差两样本）
        m1, m2 = frz.mean(), non_frz.mean()
        v1, v2 = frz.var(ddof=1), non_frz.var(ddof=1)
        n1, n2 = len(frz), len(non_frz)
        welch_t = (m1 - m2) / np.sqrt(v1 / n1 + v2 / n2)
        t_stat = float(welch_t)
        signal_mean_excess = float(m1 - m2)
    else:
        signal_mean_excess = float(sig_excess.mean() - bench_mean)

    # ---- 最简实现交叉验证：冰点 = 涨停 ≤ 20 家 ----
    simple_freeze = zt_count[:-1] <= 20
    simple_rets = []
    for i in range(len(dates) - 2):
        if simple_freeze[i] and not np.isnan(next_ret(i)):
            simple_rets.append(next_ret(i) - COST * 2)
    simple_arr = np.array(simple_rets)
    simple_mean = float(simple_arr.mean()) if len(simple_arr) else float("nan")
    simple_t = (
        float(simple_arr.mean() / simple_arr.std() * np.sqrt(len(simple_arr)))
        if len(simple_arr) > 2 and simple_arr.std() > 0
        else float("nan")
    )

    result = {
        "window": [dates[0], dates[-1]],
        "n_freezing_days": n_freeze,
        "n_signal_samples": int(len(sig)),
        "signal_mean_net": float(sig.mean() - COST * 2),
        "signal_mean_excess": float(signal_mean_excess),
        "bench_mean_net": bench_mean,
        "t_stat": t_stat,
        "alpha": alpha,  # N/A：纯择时信号，α/β 分解天然退化
        "beta": beta,
        "simple_impl_freeze_def": "zt_count <= 20",
        "simple_n": int(len(simple_arr)),
        "simple_mean_net": simple_mean,
        "simple_t": simple_t,
        "verdict": None,
    }
    # 判定（预注册 §2）
    if n_freeze < 20:
        result["verdict"] = "UNDERDETERMINED（冰点日 <20，样本不足）"
    elif result["signal_mean_net"] <= 0:
        result["verdict"] = "MISS（绝对收益 ≤ 0，先过绝对）"
    elif t_stat < 2.0:
        result["verdict"] = "MISS（t < 2.0，不显著）"
    else:
        result["verdict"] = "HIT（待复核：两个独立实现一致才升格）"

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
