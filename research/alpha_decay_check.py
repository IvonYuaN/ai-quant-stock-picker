#!/usr/bin/env python3
"""危机防御 α 的存活检验 —— 信号在衰减吗？

背景：H=20 非重叠 17 年超额 t=3.78，但分年 t 显示 2015-2019 强（2.65~4.31）、
2020-2026 弱或负。目测「衰减」不可靠 —— 逐年 t 受单年噪声影响大。
正式检验：把 199 期按信号日年份切成 2010-2019 vs 2020+，Welch t 检验
两子样本均值差（是否显著低于前期），并给出各自 CI。

用法：python _alpha_decay_check.py
"""
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 从 probe 输出无法拿逐期数据 —— 复用 probe 的 period() 重算（只算一次）
sys.path.insert(0, str(HERE))
from exclusion_h20_nowf_17y import load, period, H  # noqa: E402

DB = str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")


def main() -> int:
    px, op, turn, days = load(DB, "20100104", "20261106")
    excess_by_year = {}
    for j in range(0, len(days) - H, H):
        sd = days[j]
        r = period(sd, days, px, op, turn, exclude=True)
        f = period(sd, days, px, op, turn, exclude=False)
        if r is not None and f is not None:
            y = sd[:4]
            excess_by_year.setdefault(y, []).append((r - f) * 100)

    pre = []   # 2010-2019
    post = []  # 2020+
    for y, vals in excess_by_year.items():
        (pre if int(y) < 2020 else post).extend(vals)

    def stats(v):
        n = len(v)
        m = sum(v) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1))
        se = sd / math.sqrt(n)
        t = m / se if sd > 1e-9 else None
        lo, hi = m - 1.96 * se, m + 1.96 * se
        return n, m, t, lo, hi

    n1, m1, t1, lo1, hi1 = stats(pre)
    n2, m2, t2, lo2, hi2 = stats(post)
    # Welch t：两子样本均值差是否显著
    diff = m2 - m1
    se_diff = math.sqrt((sum((x - m1) ** 2 for x in pre) / (n1 - 1) / n1 +
                         sum((x - m2) ** 2 for x in post) / (n2 - 1) / n2))
    welch_t = diff / se_diff if se_diff > 1e-12 else None
    # Mann-Whitney 符号秩替代（分布稳健）：先看符号
    pos_post = sum(1 for x in post if x > 0)

    print(f"=== α 存活检验（H=20 非重叠）===")
    print(f"  2010-2019: n={n1}, mean={m1:+.4f}%/期 (95%CI [{lo1:+.4f},{hi1:+.4f}]), t={t1:.2f}")
    print(f"  2020-2026: n={n2}, mean={m2:+.4f}%/期 (95%CI [{lo2:+.4f},{hi2:+.4f}]), t={t2:.2f}")
    print(f"  差值(post-pre): {diff:+.4f}%/期, Welch t={welch_t:.2f}")
    print(f"  2020+ 为正比例: {pos_post}/{n2} = {pos_post/n2:.0%}")
    print(f"  ⇒ {'衰减显著' if welch_t and welch_t < -2 and m2 < m1 else '衰减不显著/样本噪声'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
