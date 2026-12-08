"""美股 / 港股数据层 —— 移植自 global-stock-data（美港股全栈工具包）。

只并入「域内(东财)」的合规子集：全球指数 + 美港股行情 + 关键财务指标。
用途＝A 股「看隔夜外围脸色」+ 个股页支持美港股代码。

工程要点：
- 东财调用全部复用 `astock.em_get`（直连优先、避开用户 Clash 代理挂国内站）+
  `astock.eastmoney_datacenter`（datacenter 三表/指标已封装）。
- push2 stock/get 直连偶发掉连 → **push2 优先、失败降级 push2delay**（延时行情，研究场景足够），
  latch 到可用主机整进程复用（同成交额榜的做法）。
- Yahoo / SEC 等国外源不并入（需科学上网、且非必要）。

合规：只做客观数据整理，不预置标的、不推荐、不预测。
"""

from __future__ import annotations

import time

import astock

_UA_H = {"User-Agent": astock.UA}
_GS_HOSTS = ("push2.eastmoney.com", "push2delay.eastmoney.com")
_gs_host = [0]  # 当前可用主机下标；首次 push2 掉连后 latch 到 push2delay

# 全球指数（东财 push2 secid）—— A 股看隔夜外围脸色的核心几个，均已实测。
_INDICES = (
    {"key": "dji", "name": "道琼斯", "secid": "100.DJIA", "region": "美股"},
    {"key": "spx", "name": "标普500", "secid": "100.SPX", "region": "美股"},
    {"key": "ndx", "name": "纳斯达克", "secid": "100.NDX", "region": "美股"},
    {"key": "hsi", "name": "恒生指数", "secid": "100.HSI", "region": "港股"},
    {"key": "hstech", "name": "恒生科技", "secid": "124.HSTECH", "region": "港股"},
)

# 搜索返回的 MktNum → (secucode 后缀, 市场名)
_MKT = {
    105: (".O", "NASDAQ"),
    106: (".N", "NYSE"),
    107: (".O", "US"),
    116: (".HK", "HK"),
    177: (".KS", "KR"),
}  # 177=韩股（Kospi/Kosdaq，含三星/SK海力士等半导体龙头）；东财仅行情、无 F10 财务

_QUOTE_FIELDS = "f43,f44,f45,f46,f48,f57,f58,f59,f60,f116,f170"


def _push2_stock_get(secid: str, fields: str) -> dict | None:
    """东财 push2 stock/get：push2 优先、失败降级 push2delay；latch 可用主机。空数据返回 None。"""
    params = {"secid": secid, "fields": fields}
    for i in range(_gs_host[0], len(_GS_HOSTS)):
        try:
            r = astock.em_get(
                f"https://{_GS_HOSTS[i]}/api/qt/stock/get",
                params=params,
                headers=_UA_H,
                timeout=10,
            )
            d = r.json().get("data")
        except Exception:
            continue
        if d:
            _gs_host[0] = i
            return d
    return None


# 行情时间换算与 A 股侧共用一份实现（`astock.epoch_iso`），避免两处各写一遍
# 后对「0 = 未填充」这类细节产生分歧。本模块的字段是 ``stock/get`` 的 f86。
_epoch_iso = astock.epoch_iso


def _price(d: dict, key: str):
    """f43 等价格字段：除以 10^f59 还原。'-' / None → None。"""
    v = d.get(key)
    if not isinstance(v, (int, float)):
        return None
    dec = d.get("f59")
    if not isinstance(
        dec, int
    ):  # 注意：不能用 `or 2`——韩元等 f59=0 会被误判成 2，价格被多除 100 倍
        dec = 2
    return round(v / (10**dec), dec)


def _quote_from(d: dict) -> dict:
    chg = d.get("f170")
    return {
        "code": d.get("f57"),
        "name": d.get("f58"),
        "price": _price(d, "f43"),
        "open": _price(d, "f46"),
        "high": _price(d, "f44"),
        "low": _price(d, "f45"),
        "prev_close": _price(d, "f60"),
        "amount": d.get("f48") if isinstance(d.get("f48"), (int, float)) else None,
        "mcap": d.get("f116")
        if isinstance(d.get("f116"), (int, float)) and d.get("f116")
        else None,
        "change_pct": round(chg / 100, 2) if isinstance(chg, (int, float)) else None,
    }


_INDEX_FIELDS = "f43,f57,f58,f59,f60,f170,f86"
# 缺项补取的间隔。东财 stock/get 会**整批**抖空（prod 实测：同一轮 dji/spx/ndx
# 三个全空，3 秒后全恢复），所以缺项值得补一次，而不是让面板少几个指数。
_INDEX_RETRY_SLEEP = 0.3


def _index_row(idx: dict, d: dict) -> dict:
    chg = d.get("f170")
    return {
        "key": idx["key"],
        "name": idx["name"],
        "region": idx["region"],
        "price": _price(d, "f43"),
        "change_pct": round(chg / 100, 2) if isinstance(chg, (int, float)) else None,
        "as_of": _epoch_iso(d.get("f86")),
    }


def is_complete(rows: object) -> bool:
    """5 个指数是否全部拿到。

    缓存层用它判断「部分缺失」：``valid=bool`` 会把 2/5 当有效结果锁满 5 分钟，
    面板上就只剩两个指数，看起来像「源只有这两个」。部分缺失应当走负缓存（60s），
    尽快重试。
    """
    return isinstance(rows, list) and len(rows) >= len(_INDICES)


def missing_indexes(rows: object) -> list[str]:
    """缺了哪几个指数（中文名）。

    🔴 为什么需要：部分缺失时页面只会显示「已取到的两三个」，而 `get_global_indices()`
    的 docstring 写着「源无的档跳过」—— 那句话对「源本来就不提供这一档」成立，
    对「这次没取到」是假话。两者在页面上无法区分（M33）。

    返回空列表 = 齐全（或输入根本不是 list，此时由 `is_complete` 的 fail-closed 兜住）。
    """
    if not isinstance(rows, list):
        return []
    got = {r.get("key") for r in rows if isinstance(r, dict)}
    return [idx["name"] for idx in _INDICES if idx["key"] not in got]


def global_indices() -> list[dict]:
    """全球指数快照（道指 / 标普500 / 纳斯达克 / 恒生 / 恒生科技）。

    ``as_of`` 取自 push2 的 ``f86``（该行行情的更新时间，Unix 秒），是**源给的
    真实时间**而非取数时刻：美股档会是上一个美股收盘时间，港股档是港股收盘时间，
    二者本来就不该相同。字段缺失时 ``as_of=None``，由接口层汇总成「无数据时间」。

    某一档取不到时会**补取一次**（仅补缺的那些），补不到才如实少一档；顺序始终
    按 ``_INDICES``，不因补取而乱。

    🔴 本函数**返回的少一档有两种含义**：源本来就不提供这一档，或这次没取到。
    这里不区分，也区分不了 —— 调用方（接口层）必须用 `missing_indexes()` 自报
    「这次没取到哪几档」，否则页面读起来就是「源只有这几个指数」（M33）。
    旧版 docstring 写的「源无的档跳过」对后一种情况是假话，已删。
    """
    out: list[dict] = []
    missing: list[dict] = []
    for idx in _INDICES:
        d = _push2_stock_get(idx["secid"], _INDEX_FIELDS)
        if d:
            out.append(_index_row(idx, d))
        else:
            missing.append(idx)

    if missing:
        time.sleep(_INDEX_RETRY_SLEEP)
        for idx in missing:
            d = _push2_stock_get(idx["secid"], _INDEX_FIELDS)
            if d:
                out.append(_index_row(idx, d))

    order = {idx["key"]: n for n, idx in enumerate(_INDICES)}
    out.sort(key=lambda r: order.get(r["key"], len(_INDICES)))
    return out


def _search(q: str) -> dict | None:
    """东财搜索一次：市场过滤 + **精确代码匹配优先**，退而取第一条。

    只按 MktNum 过滤挑不出正股——东财搜 AAPL 会混入 AAPL22(票据)/AAPB(2倍做多ETF)，
    搜 BABA 混入 05593(窝轮)，且 SecurityType 分不开(正股与 ETF 同为 Type7、正股港股与窝轮同为 Type6)。
    正股的 Code 恰好等于查询词，故精确匹配 Code==q 最稳；无精确匹配(名称查询)才退回第一条。
    """
    url = "https://searchapi.eastmoney.com/api/suggest/get"
    params = {
        "input": q,
        "type": 14,
        "token": "D43BF722C8E33BDC906FB84D85E326E8",
        "count": 10,
    }
    try:
        r = astock.em_get(url, params=params, headers=_UA_H, timeout=10)
        rows = (r.json().get("QuotationCodeTable") or {}).get("Data") or []
    except Exception:
        return None
    matches = []
    for s in rows:
        try:
            mkt = int(s.get("MktNum"))
        except (TypeError, ValueError):
            continue
        if mkt in _MKT:
            matches.append((mkt, s))
    if not matches:
        return None
    mkt, s = next(
        ((m, x) for m, x in matches if str(x.get("Code", "")).upper() == q), matches[0]
    )
    suffix, market = _MKT[mkt]
    code = s.get("Code", "")
    return {
        "code": code,
        "name": s.get("Name", ""),
        "secid_prefix": mkt,
        "secucode": f"{code}{suffix}",
        "market": market,
    }


def resolve_symbol(query: str) -> dict | None:
    """代码/名称 → {code, name, secid_prefix, secucode, market}。认美股/港股/韩股。
    数字型港股短代码（如 `700`）补零到 5 位再试一次（东财按 `00700` 收）。
    韩股用国际后缀 `.KS`/`.KQ`/`.KR`（如三星 `005930.KS`）——韩股代码与 A 股同为 6 位数字，
    需显式后缀区分，否则前端会按 A 股处理、后端也搜不到韩股。"""
    q = query.strip().upper()
    if not q:
        return None
    for suf in (".KS", ".KQ", ".KR"):  # 剥掉韩股后缀，按裸代码搜（东财 177=韩股）
        if q.endswith(suf):
            q = q[: -len(suf)]
            break
    hit = _search(q)
    if hit is None and q.isdigit() and len(q) < 5:
        hit = _search(q.zfill(5))
    return hit


def _key_metrics(secucode: str) -> dict | None:
    """东财 GMAININDICATOR 最新一期关键财务指标（美股/港股中文字段）。"""
    market = "HK" if secucode.endswith(".HK") else "US"
    rows = astock.eastmoney_datacenter(
        f"RPT_{market}F10_FN_GMAININDICATOR",
        filter_str=f'(SECUCODE="{secucode}")',
        page_size=1,
        sort_columns="REPORT_DATE",
        sort_types="-1",
    )
    if not rows:
        return None
    m = rows[0]
    return {
        "report_date": str(m.get("REPORT_DATE") or "")[:10],
        "revenue": m.get("OPERATE_INCOME"),
        "revenue_yoy": m.get("OPERATE_INCOME_YOY"),
        "net_profit": m.get("PARENT_HOLDER_NETPROFIT") or m.get("HOLDER_PROFIT"),
        "eps": m.get("BASIC_EPS"),
        "roe": m.get("ROE_AVG"),
        "gross_margin": m.get("GROSS_PROFIT_RATIO"),
        "net_margin": m.get("NET_PROFIT_RATIO"),
        "debt_ratio": m.get("DEBT_ASSET_RATIO"),
    }


def us_hk_stock(query: str) -> dict:
    """个股聚合（美/港）：解析代码 → 行情 + 关键财务指标。查不到返回 {}。"""
    info = resolve_symbol(query)
    if not info:
        return {}
    d = _push2_stock_get(f"{info['secid_prefix']}.{info['code']}", _QUOTE_FIELDS)
    quote = _quote_from(
        d or {}
    )  # 行情临时取不到也返回完整 null 形状，契合 GlobalQuote 类型
    return {
        "code": info["code"],
        "name": info["name"] or quote.get("name") or info["code"],
        "market": info["market"],
        "quote": quote,
        "metrics": _key_metrics(info["secucode"])
        if info["market"] != "KR"
        else None,  # 韩股东财无 F10 财务
    }
