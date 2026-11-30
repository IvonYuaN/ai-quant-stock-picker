from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping, Sequence

from aqsp.backtest.audit import audit_backtest_assumptions
from aqsp.core.time import SHANGHAI_TZ


MIN_DSR = 1.0
MAX_PBO = 0.5
MAX_GATE_AGE_DAYS = 35
MIN_PRODUCTION_GATE_SYMBOLS = 3000
MIN_PRODUCTION_GATE_COVERAGE_RATIO = 0.9
# CSCV 的 PBO 只有在足够多的变体档位下才可信：n_variants < 8 时 λ 网格粗糙、
# 中性组合（λ=0）占比偏高，PBO 系统性上偏（见 walk_forward.calculate_cscv_pbo
# 的 cscv_warnings）。门禁据此 fail-closed：变体数不足即视为「未经有效 CSCV 验证」，
# 不允许通过双门（对齐宪法 §17.7「禁止 N=1 伪 CSCV」的同一精神）。
MIN_CSCV_VARIANTS = 8
# 窗口一致性前置：单一窗口的收益结论极易被样本区间主导（同一条 WF-001
# 3y −15.30% vs 5y +47.65%）。要求同一策略在 >= 2 个不重叠窗口上方向一致
# （both_pass 全真或全假），否则视为「窗口依赖、不予采信」，门禁 fail-closed。
MIN_CONSISTENT_WINDOWS = 2

# thresholds 版本在 gate sidecar 里缺失时的展示占位（健康报告 #R8）。
#
# 语义边界：内部校验仍用 None（严格、fail-closed，缺失即 blocker），只有在
# **展示/审计输出**时才替换为 "unknown"。二者不可混用——若把内部值也兜底成
# "unknown"，就会与真实存在的版本号 "unknown" 混淆，且掩盖「gate 未记录版本」
# 这一事实。生产 data/walkforward_gate.json 当前即无 thresholds_version 字段。
UNKNOWN_THRESHOLDS_VERSION = "unknown"


def production_status_blocks_gate(
    status: Mapping[str, object], gate: Mapping[str, object]
) -> bool:
    """较新或无法确定先后的证据阻断状态覆盖旧 gate。"""
    if status.get("status") != "blocked_evidence":
        return False
    try:
        updated = datetime.fromisoformat(str(status["updated_at"]))
        if updated.utcoffset() is None:
            return True
        run_date = date.fromisoformat(str(gate["run_date"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return True
    return updated.astimezone(SHANGHAI_TZ).date() >= run_date


def display_thresholds_version(value: str | None) -> str:
    """把可能缺失的 thresholds 版本渲染为审计可读文本。

    None / 空串 → "unknown"，其余原样返回。仅用于展示与告警正文，
    不参与任何版本一致性比对（比对请用原始值，见 _gate_blockers）。
    """
    if value is None:
        return UNKNOWN_THRESHOLDS_VERSION
    cleaned = value.strip()
    return cleaned or UNKNOWN_THRESHOLDS_VERSION


@dataclass(frozen=True)
class WalkForwardGateValidation:
    ok: bool
    dsr: float | None
    pbo: float | None
    n_periods: int | None
    run_date: date | None
    age_days: int | None
    dsr_pass: bool | None
    pbo_pass: bool | None
    pbo_valid: bool | None
    both_pass: bool | None
    n_variants: int | None
    cscv_reliable: bool | None
    data_end: date | None
    thresholds_version: str | None
    assumption_audit_ok: bool | None
    assumption_audit_blockers: tuple[str, ...]
    blockers: tuple[str, ...]
    detail: str


@dataclass(frozen=True)
class WalkForwardGateEvidence:
    """可嵌入研究 proposal 的只读双门证据。"""

    ok: bool
    status: str
    dsr: float | None
    pbo: float | None
    n_periods: int | None
    n_variants: int | None
    run_date: date | None
    data_end: date | None
    thresholds_version: str | None
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class WalkForwardMarketCoverageValidation:
    ok: bool
    effective_symbols: int | None
    stock_symbols: int | None
    min_symbols: int
    required_symbols: int | None
    coverage_ratio: float | None
    blockers: tuple[str, ...]
    detail: str


def build_window_consistency(
    windows: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """由多个不重叠窗口的双门结果构造一致性证据（供 gate 前置校验）。

    - 每个窗口项建议含 ``label`` / ``start`` / ``end`` / ``total_return`` / ``both_pass``。
    - ``consistent`` = 窗口数 >= :data:`MIN_CONSISTENT_WINDOWS` 且所有窗口
      ``both_pass`` 取值相同（全真 → 同向「有效」；全假 → 同向「无效」；
      混合 → 窗口依赖，不一致）。

    仅做结构化整理，不改变任何门禁判定；判定在
    :func:`validate_walkforward_gate_payload` 内对 ``windows`` 重新计算（不轻信
    传入的 ``consistent`` 布尔）。
    """
    normalized = [dict(window) for window in windows]
    verdicts = [bool(window.get("both_pass")) for window in normalized]
    consistent = (
        len(normalized) >= MIN_CONSISTENT_WINDOWS and len(set(verdicts)) == 1
    )
    return {
        "n_windows": len(normalized),
        "consistent": consistent,
        "windows": normalized,
    }


def build_walkforward_gate_payload(
    *,
    dsr: float,
    pbo: float,
    run_date: str,
    start: str,
    end: str,
    n_periods: int,
    n_variants: int | None = None,
    window_consistency: Mapping[str, object] | None = None,
    thresholds_version: str | None = None,
    metadata: Mapping[str, object] | None = None,
) -> dict[str, object]:
    pbo_valid = pbo is not None and pbo > 0.0
    dsr_pass = dsr > MIN_DSR
    pbo_pass = pbo_valid and pbo < MAX_PBO
    # CSCV 可信度前置：n_variants < 8 时 PBO 系统性上偏，不得据其通过门禁。
    # 单序列（n_variants=1，未做 grid CSCV）本就无法出有效 PBO，同样不计入。
    cscv_reliable = n_variants is not None and n_variants >= MIN_CSCV_VARIANTS
    payload: dict[str, object] = {
        "run_date": run_date,
        "deflated_sharpe": dsr,
        "pbo": pbo,
        "pbo_valid": pbo_valid,
        "n_variants": n_variants if n_variants is not None else 0,
        "cscv_reliable": cscv_reliable,
        "dsr_pass": dsr_pass,
        "pbo_pass": pbo_pass,
        "both_pass": dsr_pass and pbo_pass and cscv_reliable,
        "data_start": start,
        "data_end": end,
        "n_periods": n_periods,
    }
    if metadata:
        payload.update({str(key): value for key, value in metadata.items()})
    if thresholds_version is not None:
        payload["thresholds_version"] = thresholds_version
    if window_consistency is not None:
        payload["window_consistency"] = dict(window_consistency)
    return payload


def validate_walkforward_market_coverage(
    payload: Mapping[str, object],
    *,
    min_symbols: int = MIN_PRODUCTION_GATE_SYMBOLS,
    min_coverage_ratio: float = MIN_PRODUCTION_GATE_COVERAGE_RATIO,
) -> WalkForwardMarketCoverageValidation:
    raw_count = payload.get("effective_symbols")
    raw_stock_symbols = payload.get("stock_symbols")
    selected_symbols = None
    if not isinstance(raw_stock_symbols, int):
        coverage_payload = payload.get("production_gate_coverage")
        if isinstance(coverage_payload, Mapping):
            raw_stock_symbols = coverage_payload.get("stock_symbols")
            selected_raw = coverage_payload.get("selected_symbols")
            if isinstance(selected_raw, int) and not isinstance(selected_raw, bool):
                selected_symbols = selected_raw
    blockers: list[str] = []
    effective_symbols = raw_count if isinstance(raw_count, int) else None
    stock_symbols = selected_symbols
    if stock_symbols is None:
        stock_symbols = (
            raw_stock_symbols if isinstance(raw_stock_symbols, int) else None
        )
    if isinstance(raw_count, bool) or not isinstance(raw_count, int):
        effective_symbols = None
        blockers.append("effective_symbols missing/invalid")
    if isinstance(raw_stock_symbols, bool) or (
        raw_stock_symbols is not None and not isinstance(raw_stock_symbols, int)
    ):
        stock_symbols = None
        blockers.append("stock_symbols invalid")

    required_symbols = min_symbols
    coverage_ratio = None
    if stock_symbols is not None and stock_symbols > 0:
        required_symbols = max(
            min_symbols, int(math.ceil(stock_symbols * min_coverage_ratio))
        )
        if effective_symbols is not None:
            coverage_ratio = effective_symbols / stock_symbols
    if effective_symbols is not None and effective_symbols < required_symbols:
        blockers.append(
            f"effective_symbols={effective_symbols} < required_symbols={required_symbols}"
        )

    if effective_symbols is None:
        detail = f"effective_symbols invalid; require >= {min_symbols}"
    elif stock_symbols is None:
        detail = f"{effective_symbols}/{required_symbols} effective symbols"
    else:
        ratio_text = (
            f"; coverage={coverage_ratio:.1%}" if coverage_ratio is not None else ""
        )
        detail = (
            f"{effective_symbols}/{stock_symbols} effective symbols; "
            f"require >= {required_symbols}{ratio_text}"
        )
    return WalkForwardMarketCoverageValidation(
        ok=not blockers,
        effective_symbols=effective_symbols,
        stock_symbols=stock_symbols,
        min_symbols=min_symbols,
        required_symbols=required_symbols,
        coverage_ratio=coverage_ratio,
        blockers=tuple(blockers),
        detail=detail,
    )


def validate_walkforward_gate_payload(
    payload: Mapping[str, object],
    *,
    today: date,
    max_age_days: int = MAX_GATE_AGE_DAYS,
    heldout_cutoff: date | None = None,
    expected_thresholds_version: str | None = None,
    require_assumption_audit: bool = False,
) -> WalkForwardGateValidation:
    run_date = _parse_date(payload.get("run_date"))
    dsr = _strict_float(payload.get("deflated_sharpe"))
    pbo = _strict_float(payload.get("pbo"))
    n_periods = _strict_int(payload.get("n_periods"))
    dsr_pass = _strict_bool(payload.get("dsr_pass"))
    pbo_pass = _strict_bool(payload.get("pbo_pass"))
    pbo_valid = _strict_bool(payload.get("pbo_valid"))
    both_pass = _strict_bool(payload.get("both_pass"))
    n_variants = _strict_int(payload.get("n_variants"))
    cscv_reliable = _strict_bool(payload.get("cscv_reliable"))
    skip_pit_financials = payload.get("skip_pit_financials") is True
    thresholds_version = _strict_text(payload.get("thresholds_version"))
    window_mode = (
        str(
            payload.get("window_mode")
            or payload.get("coverage_mode")
            or (
                payload.get("production_gate_coverage", {}).get("coverage_mode")
                if isinstance(payload.get("production_gate_coverage"), Mapping)
                else ""
            )
            or ""
        )
        .strip()
        .lower()
    )

    data_end = None
    if payload.get("data_end"):
        data_end = _parse_date(payload.get("data_end"))

    data_start = None
    if payload.get("data_start"):
        data_start = _parse_date(payload.get("data_start"))

    age_days = (today - run_date).days if run_date is not None else None
    blockers = _gate_blockers(
        dsr=dsr,
        pbo=pbo,
        n_periods=n_periods,
        run_date=run_date,
        age_days=age_days,
        max_age_days=max_age_days,
        dsr_pass=dsr_pass,
        pbo_pass=pbo_pass,
        pbo_valid=pbo_valid,
        both_pass=both_pass,
        n_variants=n_variants,
        cscv_reliable=cscv_reliable,
        window_consistency=payload.get("window_consistency"),
        raw_data_end=payload.get("data_end"),
        data_end=data_end,
        raw_data_start=payload.get("data_start"),
        data_start=data_start,
        heldout_cutoff=heldout_cutoff,
        window_mode=window_mode,
        thresholds_version=thresholds_version,
        expected_thresholds_version=expected_thresholds_version,
    )
    # 价格口径 gate 可为节省内存显式跳过 PIT 财务，但这份证据不能解锁
    # 有效策略推荐。把事实纳入同一结构校验，避免未来 DSR/PBO 偶然通过时
    # 把非 PIT 结果误当成生产推荐证据。
    if skip_pit_financials:
        blockers.append(
            "pit_financials_skipped: 该回测跳过 point-in-time 财务数据，不能解锁推荐"
        )
    assumption_audit_ok = None
    assumption_audit_blockers: tuple[str, ...] = ()
    raw_assumptions = payload.get("backtest_assumptions")
    if isinstance(raw_assumptions, Mapping):
        audit = audit_backtest_assumptions(raw_assumptions)
        assumption_audit_ok = audit.ok
        assumption_audit_blockers = audit.blockers
        blockers.extend(f"assumption_audit: {item}" for item in audit.blockers)
    elif require_assumption_audit:
        blockers.append("assumption_audit missing/invalid")
    return WalkForwardGateValidation(
        ok=not blockers,
        dsr=dsr,
        pbo=pbo,
        n_periods=n_periods,
        run_date=run_date,
        age_days=age_days,
        dsr_pass=dsr_pass,
        pbo_pass=pbo_pass,
        pbo_valid=pbo_valid,
        both_pass=both_pass,
        n_variants=n_variants,
        cscv_reliable=cscv_reliable,
        data_end=data_end,
        thresholds_version=thresholds_version,
        assumption_audit_ok=assumption_audit_ok,
        assumption_audit_blockers=assumption_audit_blockers,
        blockers=tuple(blockers),
        detail=_format_gate_detail(
            dsr=dsr,
            pbo=pbo,
            n_periods=n_periods,
            age_days=age_days,
            dsr_pass=dsr_pass,
            pbo_pass=pbo_pass,
            pbo_valid=pbo_valid,
            both_pass=both_pass,
            n_variants=n_variants,
            cscv_reliable=cscv_reliable,
            thresholds_version=thresholds_version,
            blockers=blockers,
        ),
    )


def build_walkforward_gate_evidence(
    payload: Mapping[str, object],
    *,
    today: date,
    max_age_days: int = MAX_GATE_AGE_DAYS,
    heldout_cutoff: date | None = None,
    expected_thresholds_version: str | None = None,
    require_assumption_audit: bool = False,
) -> WalkForwardGateEvidence:
    """将 sidecar 校验结果整理为 proposal 可审计的证据摘要。

    该函数只读取和校验 payload，不改变 gate 判定，也不触碰 runtime 配置。
    """
    validation = validate_walkforward_gate_payload(
        payload,
        today=today,
        max_age_days=max_age_days,
        heldout_cutoff=heldout_cutoff,
        expected_thresholds_version=expected_thresholds_version,
        require_assumption_audit=require_assumption_audit,
    )
    return WalkForwardGateEvidence(
        ok=validation.ok,
        status="pass" if validation.ok else "fail",
        dsr=validation.dsr,
        pbo=validation.pbo,
        n_periods=validation.n_periods,
        n_variants=validation.n_variants,
        run_date=validation.run_date,
        data_end=validation.data_end,
        thresholds_version=validation.thresholds_version,
        reasons=validation.blockers,
    )


def _gate_blockers(
    *,
    dsr: float | None,
    pbo: float | None,
    n_periods: int | None,
    run_date: date | None,
    age_days: int | None,
    max_age_days: int,
    dsr_pass: bool | None,
    pbo_pass: bool | None,
    pbo_valid: bool | None,
    both_pass: bool | None,
    n_variants: int | None,
    cscv_reliable: bool | None,
    window_consistency: object,
    raw_data_end: object,
    data_end: date | None,
    raw_data_start: object,
    data_start: date | None,
    heldout_cutoff: date | None,
    window_mode: str,
    thresholds_version: str | None,
    expected_thresholds_version: str | None,
) -> list[str]:
    blockers: list[str] = []
    if raw_data_start and data_start is None:
        blockers.append(f"data_start malformed: {raw_data_start!r}")
    if raw_data_end and data_end is None:
        blockers.append(f"data_end malformed: {raw_data_end!r}")
    if data_start is not None and data_end is not None and data_end < data_start:
        blockers.append(
            f"data_end={data_end.isoformat()} < data_start={data_start.isoformat()}"
        )
    if run_date is None:
        blockers.append("run_date missing/invalid")
    elif age_days is not None and age_days > max_age_days:
        blockers.append(f"gate stale: {age_days} days > {max_age_days}")

    if dsr is None:
        blockers.append("deflated_sharpe missing/invalid")
    elif dsr <= MIN_DSR:
        blockers.append(f"DSR={dsr:.4f} <= {MIN_DSR}")

    if pbo is None:
        blockers.append("pbo missing/invalid")
    elif not (0.0 < pbo < MAX_PBO):
        blockers.append(f"PBO={pbo:.2%} outside (0%, {MAX_PBO:.0%})")

    if n_periods is None:
        blockers.append("n_periods missing/invalid")
    elif n_periods <= 0:
        blockers.append("n_periods=0")

    # CSCV 可信度硬前置：变体数 < MIN_CSCV_VARIANTS 时 PBO 系统性上偏，
    # 视为「未经有效 CSCV 验证」，门禁 fail-closed。
    # 仅当字段「明确不足」时拦截（缺席视为未提供，向后兼容手工 payload）；
    # 生产侧由 build_walkforward_gate_payload 始终填充 n_variants/cscv_reliable，
    # 且 both_pass 已纳入口径 → 生产仍 fail-closed。
    if n_variants is not None and n_variants < MIN_CSCV_VARIANTS:
        blockers.append(
            f"n_variants={n_variants} < {MIN_CSCV_VARIANTS} (CSCV 变体不足，PBO 不可信)"
        )
    if cscv_reliable is False:
        blockers.append("cscv_reliable flag false (CSCV 变体不足)")

    # 窗口一致性前置：当 sidecar 携带多窗口证据时，要求 >= 2 个不重叠窗口
    # both_pass 方向一致（重新从 windows 计算，不轻信传入的 consistent 布尔）。
    # 缺席视为未提供（向后兼容单窗口 sidecar）。
    if isinstance(window_consistency, Mapping):
        raw_windows = window_consistency.get("windows")
        if isinstance(raw_windows, list) and raw_windows:
            verdicts = [
                bool(item.get("both_pass"))
                for item in raw_windows
                if isinstance(item, Mapping)
            ]
            if len(verdicts) < MIN_CONSISTENT_WINDOWS:
                blockers.append(
                    f"window_consistency: 仅 {len(verdicts)} 个窗口 < "
                    f"{MIN_CONSISTENT_WINDOWS}（不足以判定方向一致）"
                )
            elif len(set(verdicts)) > 1:
                blockers.append(
                    "window_consistency: 窗口方向不一致（both_pass 混合，窗口依赖）"
                )
        elif window_consistency.get("consistent") is False:
            blockers.append("window_consistency: 标记为不一致（窗口依赖）")

    if dsr_pass is not True:
        blockers.append("dsr_pass flag missing/invalid/false")
    if pbo_pass is not True:
        blockers.append("pbo_pass flag missing/invalid/false")
    if pbo_valid is not True:
        blockers.append("pbo_valid flag missing/invalid/false")
    if both_pass is not True:
        blockers.append("both_pass flag missing/invalid/false")

    if expected_thresholds_version is not None:
        if thresholds_version is None:
            blockers.append("thresholds_version missing/invalid")
        elif thresholds_version != expected_thresholds_version:
            blockers.append(
                "thresholds_version mismatch: "
                f"{thresholds_version!r} != {expected_thresholds_version!r}"
            )

    if (
        heldout_cutoff is not None
        and raw_data_end
        and window_mode
        not in {
            "auto_recent_window",
            "rolling_recent",
            "rolling_recent_window",
        }
    ):
        if data_end is None:
            blockers.append(f"data_end malformed: {raw_data_end!r}")
        elif data_end > heldout_cutoff:
            blockers.append(
                f"data_end={data_end.isoformat()} > heldout_cutoff={heldout_cutoff.isoformat()}"
            )
    return blockers


def _format_gate_detail(
    *,
    dsr: float | None,
    pbo: float | None,
    n_periods: int | None,
    age_days: int | None,
    dsr_pass: bool | None,
    pbo_pass: bool | None,
    pbo_valid: bool | None,
    both_pass: bool | None,
    n_variants: int | None,
    cscv_reliable: bool | None,
    thresholds_version: str | None,
    blockers: list[str],
) -> str:
    metric_detail = (
        f"both_pass={_status_label(both_pass)}, "
        f"DSR={_metric_status(dsr, dsr is not None and dsr > MIN_DSR)}"
        f"({_fmt_float(dsr)} > {MIN_DSR}), "
        f"PBO={_metric_status(pbo, pbo is not None and 0.0 < pbo < MAX_PBO)}"
        f"({_fmt_pct(pbo)} in (0%, {MAX_PBO:.0%})), "
        f"pbo_valid={_status_label(pbo_valid)}, "
        f"dsr_pass={_status_label(dsr_pass)}, "
        f"pbo_pass={_status_label(pbo_pass)}, "
        f"cscv_reliable={_status_label(cscv_reliable)}, "
        f"n_variants={_metric_status(n_variants, n_variants is not None and n_variants >= MIN_CSCV_VARIANTS)}"
        f"({_fmt_int(n_variants)} >= {MIN_CSCV_VARIANTS}), "
        f"n_periods={_metric_status(n_periods, n_periods is not None and n_periods > 0)}"
        f"({_fmt_int(n_periods)}), "
        f"age_days={_fmt_int(age_days)}, "
        f"thresholds_version={display_thresholds_version(thresholds_version)}"
    )
    if blockers:
        return f"{metric_detail}; blockers: {', '.join(blockers)}"
    return metric_detail


def _parse_date(value: object) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _strict_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _strict_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _strict_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _strict_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _status_label(value: bool | None) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "FAIL"
    return "INVALID"


def _metric_status(value: object, ok: bool) -> str:
    return "INVALID" if value is None else _status_label(ok)


def _fmt_float(value: float | None) -> str:
    return "invalid" if value is None else f"{value:.4f}"


def _fmt_pct(value: float | None) -> str:
    return "invalid" if value is None else f"{value:.2%}"


def _fmt_int(value: int | None) -> str:
    return "invalid" if value is None else str(value)
