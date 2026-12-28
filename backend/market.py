"""市场总览数据层 —— 市场情绪 + 板块资金流（板块/大盘级公开数据，不涉个股推荐）。

省流量：全站共享一份缓存（TTL 默认 5 分钟），多个用户/多次打开只抓一次；
盘中 5 分钟刷新足够，非交易时段数据本就不变。数据源全免费、无 key。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from datetime import datetime, timezone, timedelta

import astock
from astock import _now_shanghai as now_shanghai
import gstock
import source_health

BEIJING = timezone(timedelta(hours=8))

# 文件级共享缓存目录（刻意离开 release 目录，跨部署/重启持久，且多 worker 共享同一份）。
# 默认 ~/.vibe-research/market_cache；可用 AQSP_MARKET_CACHE_DIR 覆盖。
# 注意：os.path.join("", "market_cache") == "market_cache" 是**真值**，
# 直接写 `or os.path.join(os.environ.get("VR_DATA_DIR",""), ...)` 会让兜底永不生效，
# 退化成相对当前工作目录的 "market_cache"（多 worker 各写各的、且可能污染 release 目录）。
_VR_DATA_DIR = (os.environ.get("VR_DATA_DIR") or "").strip()
_MARKET_CACHE_DIR = (
    (os.environ.get("AQSP_MARKET_CACHE_DIR") or "").strip()
    or (os.path.join(_VR_DATA_DIR, "market_cache") if _VR_DATA_DIR else "")
    or os.path.expanduser("~/.vibe-research/market_cache")
)
_TTL = 300  # 5 分钟；全站共享，省数据源压力
# 空/失败结果的**负缓存**时长。原实现是"空结果不缓存、下次直接重试"，
# 结果上游故障时**每个请求都去撞**（实测 /api/global/indices 单次 14–53s），
# 把整页拖死。改成空结果也缓存 60s：既不再连环撞上游，又能较快自愈。
_NEG_TTL = 60
# stale-while-revalidate 窗口：超过 _TTL 但在该窗口内，返回旧值并后台刷新，
# 不阻塞请求（根治「首访/缓存过期后同步打上游 14–53s 转圈」）。默认 30 分钟，
# 可用 AQSP_MARKET_STALE_TTL 覆盖。
_STALE_TTL = int(os.environ.get("AQSP_MARKET_STALE_TTL", "1800"))


def _cache_path(key: str) -> str:
    """key 落盘路径（ASCII 化，避免非法文件名）。"""
    safe = "".join(c if c.isalnum() else "_" for c in key)
    return os.path.join(_MARKET_CACHE_DIR, f"{safe}.json")


_REFRESH_LOCK = threading.Lock()
_REFRESHING: set[str] = set()


def _write_cache(key: str, val) -> None:
    """原子写缓存（临时文件 + os.replace + chmod 640）。失败不抛，交由调用方兜底。"""
    now = time.time()
    path = _cache_path(key)
    entry = {"ts": now, "val": val}
    try:
        os.makedirs(_MARKET_CACHE_DIR, exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(entry, fh, ensure_ascii=False, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except Exception:
        pass


def _refresh_in_background(key: str, fn, valid) -> None:
    """SWR 后台刷新：计算成功后写盘；失败则保留旧值（不阻塞请求、不污染好数据）。"""

    def _run() -> None:
        try:
            val = fn()
            if valid(val):
                _write_cache(key, val)
        except Exception:
            pass
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=_run, daemon=True).start()


def _cached(key: str, fn, valid=bool):
    """TTL + stale-while-revalidate 文件级缓存。

    - 未过期（< _TTL）：直接返回，不刷新。
    - 过期但在 _STALE_TTL 内：立即返回旧值（即时），后台异步刷新（不阻塞请求）。
    - 超过 _STALE_TTL 或无缓存：同步计算（首次 / 极旧数据不应再服务）。
    - 空/失败结果仍走负缓存 _NEG_TTL（与之前一致）。

    这样市场页在「缓存过期那一刻」也永远即时返回，后台悄悄补数，
    彻底消除 #170 那种「首访/过期后同步打上游 14–53s 转圈」。
    """
    now = time.time()
    path = _cache_path(key)
    entry = None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            entry = json.load(fh)
    except Exception:
        entry = None

    if entry is not None:
        ts, val = entry["ts"], entry["val"]
        ttl = _TTL if valid(val) else _NEG_TTL
        age = now - ts
        if age < ttl:
            return val  # 新鲜，直接返回
        if age < _STALE_TTL:
            # 过期但可服务旧值：后台刷新，立即返回旧值（不阻塞）。
            with _REFRESH_LOCK:
                if key not in _REFRESHING:
                    _REFRESHING.add(key)
                    _refresh_in_background(key, fn, valid)
            return val
        # 超过 STALE 窗口：同步重算（数据过旧不应再服务）。
    val = fn()
    _write_cache(key, val)
    return val


def _num(v) -> int:
    try:
        return int(float(v))
    except (ValueError, TypeError):
        return 0


def _flow_num(value: object) -> float | None:
    """akshare 资金流表的数值单元格 → `float | None`（**不可用一律 None，不编 0**）。

    🔴 必须显式拒绝 NaN / inf，不能用 `float(v or 0)` 兜：**NaN 是真值**，
    `nan or 0` 仍然是 `nan`，`round(nan, 2)` 还是 `nan`，于是 payload 里出现 NaN；
    而 starlette 的 `JSONResponse.render` 是 `json.dumps(..., allow_nan=False)`
    ⇒ 抛 `ValueError: Out of range float values are not JSON compliant` ⇒
    **整个 `/api/market/overview` 500**。一个板块的涨跌幅缺失不该让整页打不开。

    `None` 在前端会被 `formatSignedPct` / `formatYi` / `changeClass` 渲染成「—」
    或无色（三者都接受 `null`），所以缺值走「显式未知」而不是「0.00%」。
    """
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _flow_round2(value: object) -> float | None:
    """同 `_flow_num`，保留 2 位小数；不可用时仍是 `None`（不是 0.0）。"""
    number = _flow_num(value)
    return None if number is None else round(number, 2)


# 🔴 同花顺「行业资金流」的金额列（流入资金 / 流出资金 / 净额）单位是**亿元**，
# 实测 2026-11-25：农产品加工 净额 = -4.71、养殖业 = -2.77（若当作元，那是 -4 块钱，
# 显然不可能）。而接口契约（`frontend/src/lib/api.ts` 的 `SectorFlow.net`）写的是**元**，
# 前端也按元算：`formatYi(net)` 除以 1e8、`chart-options.ts` 的 `row.net / 1e8`。
#
# 混用的后果不是「数字略偏」，而是**整块渲染成假的**：
#   - 列表里 4.71 亿的净流出 → `formatYi` → 「-0.0 亿」（看着像「资金基本持平」）；
#   - 柱状图 `4.71 / 1e8` → `0.00`，**每根柱子宽度为 0**，坐标轴还写着「净额(亿)」。
# 一个看起来合理的错答案比空白更糟，所以在**边界上一次性换成元**，前端不动。
_YI_TO_YUAN = 1e8


def _flow_yuan(value: object) -> float | None:
    """亿元单元格 → 元；不可用仍是 `None`。见上方 `_YI_TO_YUAN` 的说明。"""
    number = _flow_num(value)
    return None if number is None else round(number * _YI_TO_YUAN, 2)


def _flow_text(value: object) -> str:
    """单元格 → 去空白字符串；`None` / NaN / inf 一律当空串。

    🔴 不能直接 `str(value)`：pandas 的缺失值是 `float('nan')`，`str(nan)` 得到
    字面量 `"nan"` —— 缺名字的板块会以「nan」这个名字上榜。
    """
    if value is None:
        return ""
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return ""
    return str(value).strip()


# 本模块的 akshare 源（板块资金流）的**上游主机**（`akshare.xxx` 只是包装，
# 真正打的是这个域）。接进台账的理由：这个源失败时返回的是**空载荷**而不是抛
# 异常 —— `/api/market/overview` 照样回 200，前端显示「未返回」，从外部分不出
# 「源挂了」和「今天没数据」。（乐咕乐股那个源已在 #417 换成东财口径，不再使用。）
_AK_FUND_FLOW_HOST = "data.10jqka.com.cn"   # akshare.stock_fund_flow_industry

# 进程内涨跌家数记忆（30s）。overview 一次构建里 `_sentiment` 与情绪模型的宽度维度
# 会各取一次全 A 快照，同一请求打两遍东财纯属浪费；记忆只活在进程内、多 worker 各记
# 各的（跨 worker 共享由 `_cached` 的盘缓存负责，本记忆刻意不做全局共享状态）。
_BREADTH_MEMO_TTL = 30.0
_breadth_memo: tuple[float, dict | None] | None = None
_breadth_memo_lock = threading.Lock()


def _breadth_counts() -> dict | None:
    """全市场涨跌家数（进程内 30s 记忆；None = 源侧取数失败，调用方必须区分）。"""
    global _breadth_memo
    with _breadth_memo_lock:
        if (
            _breadth_memo is not None
            and time.time() - _breadth_memo[0] < _BREADTH_MEMO_TTL
        ):
            return _breadth_memo[1]
    counts = astock.market_breadth_counts()
    with _breadth_memo_lock:
        _breadth_memo = (time.time(), counts)
    return counts


def breadth_label(up: int | float, down: int | float) -> str:
    """Reuse the existing market breadth presentation bands, without changing them."""
    r = up / max(down, 1)
    if up < 600:
        breadth = "冰点"
    elif r < 0.7:
        breadth = "偏弱"
    elif r < 1.2:
        breadth = "中性"
    elif r < 2.5:
        breadth = "偏强"
    else:
        breadth = "普涨"
    return breadth


def _valid_breadth(value: object, *, current: datetime | None = None) -> bool:
    from strategy_market_source import valid_strategy_breadth

    return valid_strategy_breadth(value, current=current or now_shanghai())


def _breadth_date(value: dict) -> str:
    """Shanghai session date of an already validated source clock."""
    return datetime.fromisoformat(value["as_of"]).astimezone(BEIJING).date().isoformat()


def sanitize_market_overview(value: dict, *, current: datetime | None = None) -> dict:
    """Strip unauthenticated breadth on every read, including pre-fix caches.

    Independent limit-pool counters may survive; their date cannot authenticate
    full-market quotes. Never mutate the shared cache value in place.
    """
    sentiment = value.get("sentiment")
    if not isinstance(sentiment, dict):
        return {**value, "sentiment": {}}
    if _valid_breadth(sentiment, current=current):
        clean = {**sentiment, "date": _breadth_date(sentiment)}
        if clean.get("limit_pool_date") != clean["date"]:
            clean.update(zt=None, dt=None, zt_real=0, dt_real=0)
        return {**value, "sentiment": clean}
    pool = ({key: sentiment[key] for key in ("zt", "dt", "zt_real", "dt_real", "limit_pool_date")
             if key in sentiment} if sentiment.get("limit_pool_date") else {})
    return {**value, "sentiment": pool}


def _sentiment(emotion: dict | None = None) -> dict:
    """Keep full-market source facts independent from limit-pool evidence."""
    counts = _breadth_counts()
    if emotion is None:
        emotion = get_short_term_emotion() or {}
    pool = {}
    if emotion.get("zt_count") is not None or emotion.get("dt_count") is not None:
        pool = {"zt": emotion.get("zt_count"), "dt": emotion.get("dt_count"),
                "zt_real": 0, "dt_real": 0, "limit_pool_date": str(emotion.get("date") or "")}
    if not _valid_breadth(counts):
        return pool
    value = {**counts, "zt": emotion.get("zt_count"), "dt": emotion.get("dt_count"),
            "zt_real": 0, "dt_real": 0, "active": "", "speculation": "",
            "date": _breadth_date(counts), "limit_pool_date": str(emotion.get("date") or "")}
    return sanitize_market_overview({"sentiment": value})["sentiment"]


def _sectors() -> list[dict]:
    """行业资金流（按净额降序）。不含领涨股等个股字段。

    🔴 四处「不编数据」：
    1. **单行 NaN / inf** 走 `None`（显式未知），不走 0 —— `float(v or 0)` 兜不住
       NaN（NaN 是真值），payload 里出现 NaN 会让 starlette 的 `allow_nan=False`
       直接抛错 ⇒ **整个 `/api/market/overview` 500**。
    2. `net` 不可用的行**整行不进榜**：它是排序键，编个 0 会排到中间冒充「资金持平」。
    3. **名字缺失**的行跳过。`str(nan)` 会得到字面量 `"nan"`，不能让它冒充板块名。
    4. **有行却一行都用不上**（缺列 / 整列坏值）⇒ 记 `source_health` 错误，让页面能
       说清「是源侧结构问题」，而不是静默返回空数组被渲染成「今天没数据」。

    列名检测刻意**不依赖 `.columns`**（按行取键），因为这里只需要回答「这些行能不能用」，
    而这个判断对 pandas DataFrame 之外的实现（测试桩、别的返回类型）同样成立。
    """
    try:
        f = astock._akshare().stock_fund_flow_industry(symbol="即时")
    except Exception as exc:
        source_health.record_error(_AK_FUND_FLOW_HOST, exc)
        return []

    out: list[dict] = []
    saw_row = False
    unusable_keys: set[str] = set()
    for _, row in f.iterrows():
        saw_row = True
        name = _flow_text(row.get("行业"))
        net = _flow_num(row.get("净额"))
        if not name:
            unusable_keys.add("行业")
        if net is None:
            unusable_keys.add("净额")
        if not name or net is None:
            continue
        out.append(
            {
                "name": name,
                "pct": _flow_round2(row.get("行业-涨跌幅")),
                # 金额列在源里是**亿元**，出口统一换成元（见 `_YI_TO_YUAN`）。
                "net": round(net * _YI_TO_YUAN, 2),
                "inflow": _flow_yuan(row.get("流入资金")),
                "outflow": _flow_yuan(row.get("流出资金")),
                "firms": _num(row.get("公司家数")),
            }
        )

    if saw_row and not out:
        source_health.record_error(
            _AK_FUND_FLOW_HOST,
            RuntimeError(
                f"行业资金流没有可用行（缺列或整列坏值：{sorted(unusable_keys) or ['未知']}）"
            ),
        )
        return []
    # 单行坏值被跳过不算源故障：行级缺失由前端显示「—」承担，不升级成整源不可达。
    source_health.record_ok(_AK_FUND_FLOW_HOST)
    out.sort(key=lambda item: item["net"], reverse=True)
    return out


def get_overview() -> dict:
    """市场情绪 + 板块资金（含缓存）。资金轮动由前端从 sectors 头尾取。"""

    def build():
        emotion = get_short_term_emotion()
        sentiment = _sentiment(emotion)
        return {
            # #417：emotion 与 sentiment 都要用东财涨停池 ⇒ overview 一次构建里
            # 把 emotion 传进去，池子只打一遍（get_short_term_emotion 自带 5min 缓存）。
            "sentiment": sentiment,
            # 🔴 宽度失败时 `_sentiment()` 会**静默丢掉** `unavailable_reason`
            # （它只挑白名单字段），页面只剩「涨跌家数未返回」—— 于是「全A逐只行情取不到」
            # 和「非交易时段确实没宽度」被读成同一件事（M32，与 #716 / M30 / M31 同构）。
            # 这里显式自报原因：只在「宽度确实失败」时写，涨停池的原因不重复一遍
            # （emotion 区块自己会说）。
            "sentiment_unavailable_reason": (
                str(emotion.get("unavailable_reason") or "")
                if not _valid_breadth(sentiment)
                else ""
            ),
            "sectors": _sectors(),
            "updated": datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M"),
        }

    return sanitize_market_overview(_cached(
        "overview", build, valid=lambda v: bool(v.get("sentiment") or v.get("sectors"))
    ))


def _emotion() -> dict:
    """短线情绪（聚合口径，**零个股名**）：连板梯队 / 最高连板 / 炸板率 / 封板率 / 晋级率 / 涨跌停家数。

    数据源＝东财涨停板四池（push2ex）。只把池子聚合成计数与比率，
    **不输出任何个股 code/name**——守产品「零标的」红线（个股清单是甩名单，不做）。
    """
    # 定位最近交易日：从今天往前回溯，第一日有涨停池即取（非交易日/盘前返空则继续回溯）。
    # 🔴 回溯只对「成功但空」的日期进行。取数失败（None）时**必须停**：否则会把
    # 上一交易日的池当成今天的，页面标着「今天」却是一周前的连板梯队。
    # 🔴 四种「没有情绪数据」的原因**不能都回 `{}`**（2026-12-08，M31）：
    # 前端只看到空对象，就只能写一句「非交易日或盘前常见」，把源故障说成正常态。
    # 空 `{}` 保留给「真没有」的两种，失败态附 `unavailable_reason` 让前端说真话。
    today = datetime.now(BEIJING).date()
    resolved, zt = "", []
    for back in range(8):
        d = (today - timedelta(days=back)).strftime("%Y%m%d")
        pool = astock.em_zt_topic_pool("getTopicZTPool", d, "fbt:asc")
        if pool is None:
            return {"unavailable_reason": f"涨停池取数失败（{d}）：东财 push2ex 未返回"}
        if pool:
            resolved, zt = d, pool
            break
    if not resolved:
        # 八天都成功返回、但池子全空 —— 长假/停市，这是**确实没有**，不是失败。
        return {}

    zb = astock.em_zt_topic_pool("getTopicZBPool", resolved, "fbt:asc")  # 炸板池
    dt = astock.em_zt_topic_pool("getTopicDTPool", resolved, "fund:asc")  # 跌停池
    yzt = astock.em_zt_topic_pool("getYesterdayZTPool", resolved, "zs:desc")  # 昨涨停池

    # 炸板池/跌停池取不到就整块标「未返回」，不拿 0 冒充：
    # 「跌停 0 家」在强势日是事实，在取数失败时是假话，二者不能混。
    # 昨涨停池只影响晋级率，缺失时降级为 None 而不是抹掉整块。
    if zb is None or dt is None:
        missing = "、".join(
            name
            for name, pool in (("炸板池", zb), ("跌停池", dt))
            if pool is None
        )
        return {
            "unavailable_reason": f"{missing}取数失败（{resolved}）：不拿 0 家冒充"
        }
    yzt = yzt or []

    boards = [_num(p.get("lbc")) or 1 for p in zt]  # 每只连板数（缺省按 1 板）
    lianban = [b for b in boards if b >= 2]  # 2 板及以上（连板）
    # 连板梯队：2/3/4/5+ 各多少家（5 代表 5 板及以上），只保留有家数的档
    tiers = Counter(min(b, 5) for b in lianban)
    ladder = [{"boards": b, "count": tiers[b], "plus": b >= 5} for b in sorted(tiers)]

    # 连板股清单（2 板+，客观公开榜单数据；按连板数、成交额降序）。
    # 产品定位调整（2026-07-05）：从「零标的」→「展示客观榜单但不推荐/不预测/不评分」。
    lianban_stocks = sorted(
        (
            {
                "code": str(p.get("c", "")),
                "name": p.get("n", ""),
                "boards": _num(p.get("lbc")) or 1,
                "price": round((astock._numf(p.get("p")) or 0) / 1000, 2),
                "pct": round(astock._numf(p.get("zdp")) or 0, 2),
                "amount": astock._numf(
                    p.get("amount")
                ),  # 成交额,元（'-' 占位归一为 None，防排序对 str 取负崩溃）
                "float_cap": astock._numf(p.get("ltsz")),  # 流通市值,元
                "industry": p.get("hybk", ""),  # 概念/行业
            }
            for p in zt
            if (_num(p.get("lbc")) or 1) >= 2
        ),
        key=lambda x: (-x["boards"], -(x["amount"] or 0)),
    )

    zt_count, zb_count, yzt_count = len(zt), len(zb), len(yzt)
    attempts = zt_count + zb_count  # 尝试涨停 = 封住 + 炸板
    seal_rate = round(zt_count / attempts, 3) if attempts else None  # 封板率
    break_rate = round(zb_count / attempts, 3) if attempts else None  # 炸板率
    # 晋级率＝今日 2 板+（＝昨涨停今又停）÷ 昨日涨停家数
    promotion_rate = round(len(lianban) / yzt_count, 3) if yzt_count else None

    payload = {
        "date": f"{resolved[:4]}-{resolved[4:6]}-{resolved[6:]}",
        "zt_count": zt_count,
        "dt_count": len(dt),
        "zb_count": zb_count,
        "max_boards": max(boards) if boards else 0,
        "lianban_count": len(lianban),
        "ladder": ladder,
        "lianban_stocks": lianban_stocks,
        "seal_rate": seal_rate,
        "break_rate": break_rate,
        "promotion_rate": promotion_rate,
        "yzt_count": yzt_count,
    }

    # ---- 情绪周期评估（phase + 四维评分）----------------------------------
    # 纯逻辑在 ``aqsp.regime.emotion_cycle``（可单测、零 I/O），本函数只负责把
    # 涨停四池折算成快照。评估失败**不得**拖垮接口 —— 只是少一个展示字段，
    # 涨跌停/连板/炸板率这些核心数据必须照常返回（fail-soft）。
    assessment = _emotion_assessment(
        resolved=resolved,
        zt=zt,
        zb_count=zb_count,
        dt_count=len(dt),
        yzt=yzt,
        boards=boards,
        lianban_count=len(lianban),
        yzt_count=yzt_count,
        seal_rate=seal_rate,
        break_rate=break_rate,
        promotion_rate=promotion_rate,
    )
    if assessment:
        payload["emotion_model"] = assessment
    return payload


def _emotion_assessment(
    *,
    resolved: str,
    zt: list[dict],
    zb_count: int,
    dt_count: int,
    yzt: list[dict],
    boards: list[int],
    lianban_count: int,
    yzt_count: int,
    seal_rate: float | None,
    break_rate: float | None,
    promotion_rate: float | None,
) -> dict:
    """把涨停四池折算成 ``EmotionSnapshot`` 并跑情绪周期模型。

    任何一步失败都返回 ``{}``（调用方据此跳过该字段），绝不向上抛异常。
    """
    try:
        from aqsp.regime.emotion_cycle import (
            EmotionSnapshot,
            assess,
            derived_metrics,
            theme_shares_from_industries,
        )

        # 昨日涨停股今日表现 —— 赚钱效应最直接的观测。
        yzt_pcts = [v for v in (astock._numf(p.get("zdp")) for p in yzt) if v is not None]
        # 高标杀跌：只看最高板那一档的今日表现。
        high_boards = max(boards) if boards else 0
        high_pcts = [
            v
            for v in (
                astock._numf(p.get("zdp"))
                for p in zt
                if (_num(p.get("lbc")) or 1) == high_boards
            )
            if v is not None
        ]
        # 宽度维度：#417 起走东财全 A 逐只 f3 计数（乐咕换源）。取数失败时
        # `_breadth_counts()` 返回 None ⇒ 归一成 {}，0/0 让该维度降级为 None。
        breadth = _breadth_counts()
        trade_date = f"{resolved[:4]}-{resolved[4:6]}-{resolved[6:]}"
        if not _valid_breadth(breadth) or _breadth_date(breadth) != trade_date:
            breadth = {}
        snapshot = EmotionSnapshot(
            trade_date=trade_date,
            zt_count=len(zt),
            dt_count=dt_count,
            zb_count=zb_count,
            max_boards=high_boards,
            lianban_count=lianban_count,
            yzt_count=yzt_count,
            yzt_feedback=(sum(yzt_pcts) / len(yzt_pcts)) if yzt_pcts else None,
            yzt_up_ratio=(
                sum(1 for v in yzt_pcts if v > 0) / len(yzt_pcts)
                if yzt_pcts
                else None
            ),
            high_board_pct=(sum(high_pcts) / len(high_pcts)) if high_pcts else None,
            seal_rate=seal_rate,
            break_rate=break_rate,
            promotion_rate=promotion_rate,
            up_count=_num(breadth.get("up")),
            down_count=_num(breadth.get("down")),
            theme_shares=theme_shares_from_industries(
                str(p.get("hybk") or "") for p in zt
            ),
        )
        assessment = assess(snapshot)
        # 🔴 #394 情绪快照库：评估成功即落盘（幂等 upsert，同 trade_date 覆盖）。
        # fail-soft：写失败只丢历史行，绝不拖垮情绪接口。
        import emotion_history

        emotion_history.append_emotion_history(
            snapshot, assessment, derived_metrics(snapshot)
        )
        return {**assessment.as_dict(), "breadth_contract_version": 1,
                "breadth_evidence": dict(breadth) if breadth else None}
    except Exception:
        return {}


def get_short_term_emotion() -> dict:
    """短线情绪（含缓存，5 分钟）。"""
    value = _cached("emotion", _emotion)
    model = value.get("emotion_model")
    if not isinstance(model, dict):
        return value
    evidence = model.get("breadth_evidence")
    dimensions = model.get("dimensions")
    dimension = dimensions.get("breadth") if isinstance(dimensions, dict) else None
    if (type(model.get("breadth_contract_version")) is int
            and model["breadth_contract_version"] == 1
            and isinstance(dimension, dict)
            and ((evidence is None and dimension.get("score") is None)
                 or (_valid_breadth(evidence)
                     and _breadth_date(evidence) == model.get("trade_date")))):
        return value
    # Old cached aggregates may include the unverified 100/0 sample. Keep the
    # independent limit-pool payload, never relabel or silently recompute scores.
    return {key: item for key, item in value.items() if key != "emotion_model"}


def get_turnover_top() -> dict:
    """全市场成交额榜 Top20（客观公开榜单，含缓存 5 分钟）。

    ``updated`` 是**源给的行情时间**（clist 的 f124），不是取数时刻：盘中它比当前
    时间晚几秒，收盘后停在收盘时刻，盘前停在上一交易日 —— 后者正是 ``now()`` 会
    撒谎的场景（08:00 打开页面，榜单其实是昨天收盘的，却显示 08:00）。
    源未标注时留空串，由前端显示「未标注」，**不回退到取数时刻**。
    """

    def build():
        stocks = astock.market_turnover_rank(20)
        return {
            "stocks": stocks,
            "updated": astock.latest_as_of(s.get("as_of") for s in stocks) or "",
        }

    return _cached("turnover_top", build, valid=lambda v: bool(v.get("stocks")))


def get_global_indices() -> list[dict]:
    """全球指数快照（美股 / 港股，含缓存 5 分钟）。

    完整性用 ``gstock.is_complete`` 判定，不是 ``bool``：``bool`` 会把「2/5」当有效
    结果锁满 5 分钟（prod 实测 stock/get 会整批抖空），面板上就只剩两个指数，
    看起来像「源只有这两个」。部分缺失走 60s 负缓存，尽快重试。
    """
    return _cached("global_indices", gstock.global_indices, valid=gstock.is_complete)
