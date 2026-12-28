from __future__ import annotations

import argparse
import ast
import json
import logging
import os
import pandas as pd
import sys
import traceback
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from aqsp.presentation import (
    format_review_meta,
    format_watch_review_line,
    normalize_research_tone,
    review_priority_label,
)
from aqsp.core.errors import DataError, FreshnessError
from aqsp.core.time import now_shanghai, today_shanghai
from aqsp.utils.jsonl_io import append_jsonl, atomic_write_text

_DEFAULT_FETCH_HISTORY_DAYS = 260
_DEFAULT_FETCH_LOOKBACK_DAYS = max(_DEFAULT_FETCH_HISTORY_DAYS * 2, 365)
_DEFAULT_DAILY_MAX_UNIVERSE = 300


def _runtime_path_env(
    env_name: str,
    default: str,
    *,
    project_root: Path,
) -> str:
    raw = str(os.getenv(env_name, "") or "").strip()
    if raw:
        return raw
    return default


def _runtime_data_root(project_root: Path) -> Path:
    raw = str(os.getenv("AQSP_RUNTIME_DATA_ROOT", "") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        if path.is_absolute():
            return path.resolve(strict=False)
    return project_root


def _runtime_output_path(
    env_name: str,
    default: str,
    *,
    project_root: Path,
) -> Path:
    raw = str(os.getenv(env_name, "") or "").strip()
    base = _runtime_data_root(project_root)
    path = Path(raw or default).expanduser()
    if path.is_absolute():
        return path.resolve(strict=False)
    if base != project_root and path.parts and path.parts[0] == "data":
        path = Path(*path.parts[1:]) if len(path.parts) > 1 else Path("")
    return (base / path).resolve(strict=False)


def _gate_notify_state_path(project_root: Path) -> Path:
    raw = str(
        os.getenv("AQSP_GATE_NOTIFY_STATE_PATH", "data/gate_notify_state.json") or ""
    ).strip()
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path.resolve(strict=False)
    return (project_root / path).resolve(strict=False)


@dataclass(frozen=True)
class PipelineConfig:
    project_root: Path
    source: str
    mode: str
    limit: int
    max_universe: int
    min_avg_amount: float
    max_data_lag_days: int
    enable_online_factors: bool
    allow_online_fallback: bool
    ledger_path: str
    report_path: str
    csv_path: str
    briefing_path: str
    paper_report_path: str
    dashboard_html: str
    dashboard_db: str
    paper_ledger: str
    closing_review_path: str
    notify: bool
    notify_mode: str
    dry_run: bool
    enable_debate: bool
    enable_auto_evolution: bool
    requested_source: str = ""
    source_override_reason: str = ""
    daily_digest_path: str = "reports/daily_digest.md"
    daily_digest_json_path: str = "reports/daily_digest.json"


@dataclass
class StepResult:
    name: str
    success: bool
    duration_seconds: float
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class PipelineResult:
    started_at: str
    finished_at: str
    duration_seconds: float
    steps: list[StepResult]
    overall_success: bool
    summary: str
    notify_status: dict[str, Any] = field(default_factory=dict)


def _setup_logging(verbose: bool, log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    today_str = today_shanghai().isoformat()
    log_file = log_dir / f"{today_str}.log"

    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(fmt))

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.setFormatter(logging.Formatter(fmt))

    logger = logging.getLogger("aqsp.pipeline")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


def _is_trade_day(d: date) -> bool:
    from aqsp.core.time import is_trading_day

    return is_trading_day(d)


def _run_step(
    name: str,
    fn: Any,
    logger: logging.Logger,
    dry_run: bool = False,
) -> StepResult:
    import time

    logger.info("▶ 开始: %s", name)
    start = time.monotonic()
    try:
        if dry_run:
            logger.info("  [dry-run] 跳过实际执行")
            elapsed = time.monotonic() - start
            return StepResult(
                name=name,
                success=True,
                duration_seconds=elapsed,
                message="dry-run 跳过",
            )

        result = fn()
        elapsed = time.monotonic() - start
        if isinstance(result, dict):
            exit_code = result.get("exit_code")
            if isinstance(exit_code, int) and exit_code != 0:
                message = str(result.get("error") or f"exit_code={exit_code}")
                logger.error("✗ 失败: %s - %s", name, message)
                return StepResult(
                    name=name,
                    success=False,
                    duration_seconds=elapsed,
                    message=message,
                    details=result,
                )
        logger.info("✓ 完成步骤: %s (%.1fs)", name, elapsed)
        if isinstance(result, dict):
            return StepResult(
                name=name, success=True, duration_seconds=elapsed, details=result
            )
        return StepResult(name=name, success=True, duration_seconds=elapsed)

    except (DataError, FreshnessError) as exc:
        elapsed = time.monotonic() - start
        logger.error("✗ 数据错误: %s - %s", name, exc)
        return StepResult(
            name=name,
            success=False,
            duration_seconds=elapsed,
            message=f"数据错误: {exc}",
        )

    except Exception as exc:
        elapsed = time.monotonic() - start
        logger.error("✗ 失败: %s - %s", name, exc)
        logger.debug(traceback.format_exc())
        return StepResult(
            name=name, success=False, duration_seconds=elapsed, message=str(exc)
        )


def _latest_validation_details(result: PipelineResult) -> dict[str, Any]:
    for step in reversed(result.steps):
        if step.name == "预测验证" and step.success and step.details:
            return step.details
    return {}


def _format_validation_digest_lines(result: PipelineResult) -> list[str]:
    details = _latest_validation_details(result)
    if not details:
        return []

    checked = int(details.get("checked") or 0)
    skipped = int(details.get("skipped_not_executable") or 0)
    if checked <= 0 and skipped <= 0:
        return ["- 策略自检: 暂无可验证历史预测"]

    pieces: list[str] = []
    if checked > 0:
        wins = int(details.get("wins") or 0)
        pieces.append(f"验证 {checked} 条")
        pieces.append(f"胜率 {wins / checked * 100:.1f}%")
        pieces.append(f"平均收益 {float(details.get('avg_return_pct') or 0.0):.2f}%")
    if skipped > 0:
        pieces.append(f"不可成交跳过 {skipped} 条")

    lines = ["- 策略自检: " + " / ".join(pieces)]
    reasons = details.get("not_executable_reasons") or {}
    if skipped > 0 and isinstance(reasons, dict) and reasons:
        top_reasons = sorted(
            ((str(reason), int(count)) for reason, count in reasons.items()),
            key=lambda item: (-item[1], item[0]),
        )[:3]
        lines.append(
            "- 不可成交原因: "
            + ", ".join(f"{reason}×{count}" for reason, count in top_reasons)
        )
    rates = details.get("strategy_not_executable_rates") or {}
    if skipped > 0 and isinstance(rates, dict) and rates:
        top_rates = sorted(
            ((str(strategy), float(rate)) for strategy, rate in rates.items()),
            key=lambda item: (-item[1], item[0]),
        )[:3]
        lines.append(
            "- 不可成交策略: "
            + ", ".join(f"{strategy} {rate:.0%}" for strategy, rate in top_rates)
        )
    return lines


def _step_update_data(config: PipelineConfig, logger: logging.Logger) -> dict[str, Any]:
    from aqsp.data import fetch_with_source

    logger.info("  拉取最新行情数据 (source=%s)", config.source)

    source = _build_data_source(config)
    symbols = _resolve_symbols(config, logger)
    workload_setter = getattr(source, "set_workload", None)
    if not callable(workload_setter):
        raise DataError("生产日行情源缺少 live_short workload contract")
    workload_setter("live_short")
    try:
        frames = fetch_with_source(source, symbols, days=260)
    finally:
        workload_setter(None)

    missing_symbols = [
        symbol
        for symbol in symbols
        if symbol not in frames
        or not isinstance(frames.get(symbol), pd.DataFrame)
        or frames[symbol].empty
    ]
    if missing_symbols:
        raise DataError(
            "生产日行情取数不完整，拒绝继续: " + ", ".join(missing_symbols[:20])
        )

    fresh_count = sum(1 for df in frames.values() if df is not None and not df.empty)
    logger.info("  获取到 %d 只标的数据", fresh_count)

    from aqsp.data.cache import DataCache

    cache = DataCache()
    cleared = cache.clear_expired(
        max_age_hours=168,
        workloads=("live_short",),
    )
    if cleared > 0:
        logger.info("  清理过期缓存: %d 条", cleared)

    return {"symbol_count": fresh_count, "cache_cleared": cleared}


def _build_data_source(config: PipelineConfig) -> Any:
    from aqsp.data.source_factory import build_data_source

    return build_data_source(config.source)


def _build_resilient_history_source(config: PipelineConfig) -> Any:
    from aqsp.data.source_factory import build_data_source

    if config.source in {"auto", "local_first"}:
        return build_data_source("local_first")
    return build_data_source("online_first")


def _resolve_live_runtime_source(
    source_name: str,
) -> tuple[str, str]:
    from aqsp.data.source_readiness import (
        source_role_for_workload,
        workload_guard_message,
    )

    normalized = str(source_name or "auto").strip() or "auto"
    if normalized in {"auto", "local_first"}:
        return (
            "online_first",
            (
                f"数据源 {normalized} 是实时运行别名，已改写为 online_first，"
                "避免 live_short 链路先读取本地历史源。"
            ),
        )
    if normalized in {"online_first", "multi"}:
        return normalized, ""
    if source_role_for_workload(normalized, "live_short") == "realtime":
        return normalized, ""
    guard = workload_guard_message(normalized, "live_short")
    if not guard:
        guard = (
            f"数据源 {normalized} 仅可作为 observation 层，"
            "不能形成正式 live_short 结果。"
        )
    return "online_first", guard


def _live_runtime_max_data_lag_days(configured_days: int) -> int:
    return min(max(0, int(configured_days)), 1)


def _live_runtime_max_universe(cli_value: int, env_value: int) -> int:
    if cli_value > 0:
        return cli_value
    raw_daily = str(os.getenv("AQSP_DAILY_MAX_UNIVERSE", "") or "").strip()
    if raw_daily:
        try:
            return max(int(raw_daily), 1)
        except ValueError:
            return _DEFAULT_DAILY_MAX_UNIVERSE
    if env_value > 0:
        return env_value
    return _DEFAULT_DAILY_MAX_UNIVERSE


def _fetch_history_frames_resilient(
    config: PipelineConfig,
    symbols: list[str],
    *,
    days: int,
    logger: logging.Logger,
    benchmark_symbols: list[str] | None = None,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    from aqsp.data import fetch_with_source

    frames: dict[str, pd.DataFrame] = {}
    attempted_sources = [config.source]
    if symbols or benchmark_symbols:
        try:
            source = _build_data_source(config)
            primary_benchmark = benchmark_symbols[0] if benchmark_symbols else None
            frames = fetch_with_source(
                source,
                symbols,
                days=days,
                benchmark_symbol=primary_benchmark,
            )
            missing_benchmarks = [
                symbol for symbol in (benchmark_symbols or []) if symbol not in frames
            ]
            if missing_benchmarks:
                end = today_shanghai()
                start = end - timedelta(days=max(days * 2, 120))
                frames.update(source.fetch_index(missing_benchmarks, start, end))
        except Exception as exc:
            logger.warning("  主数据源历史取数失败，准备兜底: %s", exc)
            frames = {}

    missing_symbols = [symbol for symbol in symbols if symbol not in frames]
    missing_benchmarks = [
        symbol for symbol in (benchmark_symbols or []) if symbol not in frames
    ]
    if not missing_symbols and not missing_benchmarks:
        return frames, attempted_sources

    attempted_sources.append("resilient_history")
    try:
        fallback_source = _build_resilient_history_source(config)
        before = len(frames)
        if missing_symbols:
            frames.update(
                fetch_with_source(fallback_source, missing_symbols, days=days)
            )
        if missing_benchmarks:
            end = today_shanghai()
            start = end - timedelta(days=max(days * 2, 120))
            frames.update(fallback_source.fetch_index(missing_benchmarks, start, end))
        logger.info(
            "  历史取数兜底完成: recovered=%d still_missing=%d",
            max(0, len(frames) - before),
            len([symbol for symbol in missing_symbols if symbol not in frames])
            + len([symbol for symbol in missing_benchmarks if symbol not in frames]),
        )
    except Exception as exc:
        logger.warning("  兜底历史取数失败: %s", exc)
    return frames, attempted_sources


def _resolve_symbols(config: PipelineConfig, logger: logging.Logger) -> list[str]:
    from aqsp.universe import DEFAULT_SYMBOLS
    from aqsp.universe.runtime import resolve_run_symbols

    explicit_symbols = ",".join(_explicit_runtime_symbols())

    def get_source(source_name: str) -> object:
        if source_name == config.source:
            return _build_data_source(config)
        from aqsp.data.source_factory import build_data_source

        return build_data_source(source_name)

    symbols = resolve_run_symbols(
        config.source,
        explicit_symbols,
        get_source_fn=get_source,
        default_symbols=DEFAULT_SYMBOLS,
        max_universe=config.max_universe,
        min_avg_amount=config.min_avg_amount,
    )
    if explicit_symbols:
        logger.info("  使用显式标的 %d 只", len(symbols))
    elif len(symbols) <= len(DEFAULT_SYMBOLS):
        logger.warning("  自动选取标的失败或不足，使用默认池 %d 只", len(symbols))
    else:
        logger.info("  自动选取 %d 只流动性标的", len(symbols))
    return symbols


def _explicit_runtime_symbols() -> list[str]:
    try:
        from aqsp.config import load_runtime_config

        return list(load_runtime_config().symbols)
    except Exception:
        return [
            item.strip()
            for item in os.getenv("AQSP_SYMBOLS", "").split(",")
            if item.strip()
        ]


def _strategy_step_disabled_by_env() -> bool:
    """#453：prod 小机上「策略运行」步（45 分钟全池回测）是晚间内存峰值来源之一。

    `AQSP_SKIP_STRATEGY_STEP=1` 时该步变 no-op（日志留痕、步骤计 success，
    下游步骤照常跑）；策略选股由 runner 侧链路承担，prod 只留展示产物。
    默认关 —— 不设该变量时行为完全不变。启用属线上变更（deploy 侧开关）。
    """
    return os.getenv("AQSP_SKIP_STRATEGY_STEP", "").strip().lower() in {"1", "true", "yes"}


def _run_strategy_step(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """策略运行步：env 门控 no-op（#453）或正常执行。"""
    if _strategy_step_disabled_by_env():
        logger.warning(
            "  策略运行步已跳过 (AQSP_SKIP_STRATEGY_STEP) —— 选股由 runner 侧承担，"
            "prod 只留展示产物"
        )
        return {"skipped": True, "reason": "AQSP_SKIP_STRATEGY_STEP"}
    return _step_run_strategy(config, logger)


def _step_run_strategy(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  执行选股策略 (mode=%s, limit=%d)", config.mode, config.limit)
    explicit_symbols = _explicit_runtime_symbols()

    argv = [
        "run",
        "--source",
        config.source,
        "--symbols",
        ",".join(explicit_symbols),
        "--mode",
        config.mode,
        "--limit",
        str(config.limit),
        "--max-universe",
        str(config.max_universe),
        "--min-avg-amount",
        str(config.min_avg_amount),
        "--max-data-lag-days",
        str(config.max_data_lag_days),
        "--benchmark-symbol",
        "000300",
        "--ledger",
        config.ledger_path,
        "--report",
        config.report_path,
        "--output-csv",
        config.csv_path,
    ]
    if config.enable_debate:
        argv.append("--enable-debate")
    if config.enable_online_factors:
        argv.append("--enable-online-factors")

    from aqsp.cli import main

    exit_code = main(argv)

    if exit_code != 0:
        if exit_code == 2:
            logger.warning("  策略运行完成但熔断器触发 (exit_code=2)")
        else:
            raise DataError(f"策略运行失败, exit_code={exit_code}")

    report_path = Path(config.project_root / config.report_path)
    report_size = report_path.stat().st_size if report_path.exists() else 0
    report_text = (
        report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    )
    gate_blocked = (
        "未通过 walk-forward 双门验证" in report_text
        or report_text.startswith("> ⚠️ **未通过 walk-forward 双门验证")
    )
    logger.info("  报告已生成: %s (%d bytes)", config.report_path, report_size)

    result: dict[str, Any] = {
        "exit_code": 0,
        "raw_exit_code": exit_code,
        "report_size": report_size,
        "gate_ok": not gate_blocked,
    }
    if exit_code == 2:
        result["circuit_breaker"] = True
        result["circuit_breaker_message"] = "组合保护已触发"
    return result


def _step_morning_breakout(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  执行早盘打板策略")
    explicit_symbols = _explicit_runtime_symbols()

    argv = [
        "morning-breakout",
        "--source",
        config.source,
        "--symbols",
        ",".join(explicit_symbols),
        "--max-universe",
        str(config.max_universe),
        "--benchmark-symbol",
        "000300",
        "--top",
        "5",
    ]
    if _notify_fanout_enabled(config):
        argv.append("--notify")

    from aqsp.cli import main

    exit_code = main(argv)

    return {"exit_code": exit_code}


def _step_closing_premium(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  执行尾盘溢价策略")
    explicit_symbols = _explicit_runtime_symbols()

    argv = [
        "closing-premium",
        "--source",
        config.source,
        "--symbols",
        ",".join(explicit_symbols),
        "--max-universe",
        str(config.max_universe),
        "--benchmark-symbol",
        "000300",
        "--top",
        "5",
    ]
    if _notify_fanout_enabled(config):
        argv.append("--notify")

    from aqsp.cli import main

    exit_code = main(argv)

    return {"exit_code": exit_code}


def _step_pull_ic_diagnosis(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """best-effort：单向 pull runner 的因子 IC 诊断产物，供收评日报消费。

    红线：本步骤绝不阻断跑批。fetch 的退出码语义（0 拉取 / 1 连不上 / 2 无新结果
    / 3 陈旧）都只记录、不视为失败——无新结果或陈旧时保留本地旧产物，收评日报
    的「因子 IC 健康」段读不到就自动降级不渲染（build_factor_ic_section 已保证）。
    """
    import subprocess

    logger.info("  拉取 runner 因子 IC 诊断（best-effort，不阻断）")
    script = config.project_root / "scripts" / "fetch_ic_diagnosis.sh"
    if not script.exists():
        logger.info("  fetch_ic_diagnosis.sh 不存在（%s），跳过 IC 回流", script)
        return {
            "exit_code": 0,
            "pulled": False,
            "reason": "script_missing",
            "fetch_exit_code": None,
        }

    data_root = _runtime_data_root(config.project_root)
    env = dict(os.environ)
    # 与 build_factor_ic_section 写读同源：统一落到 runtime data root
    env["DEST_DIR"] = str(data_root / "pit_cache" / "factor_ic")
    env["LOG_FILE"] = str(data_root / "logs" / "ic_diagnosis" / "fetch.log")

    def _ok(reason: str, fetch_rc: int | None, pulled: bool) -> dict[str, Any]:
        # best-effort：exit_code 恒 0，pull 步骤永不判失败、不影响 overall_success；
        # fetch 的真实退出码（0/1/2/3）保留在 fetch_exit_code 供观测。
        logger.info("  IC 回流判定 %s（fetch_exit_code=%s），不阻断", reason, fetch_rc)
        return {
            "exit_code": 0,
            "pulled": pulled,
            "reason": reason,
            "fetch_exit_code": fetch_rc,
        }

    try:
        proc = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            cwd=str(config.project_root),
            timeout=300,
        )
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        logger.warning("  IC 回流超时（>300s），保留本地旧产物，不阻断")
        return _ok("timeout", None, False)
    except Exception as exc:
        logger.warning("  IC 回流异常：%s（保留本地旧产物，不阻断）", exc)
        return _ok("exception", None, False)

    verdict = {
        0: "PULLED",
        1: "RUNNER_UNREACHABLE",
        2: "NO_RESULT",
        3: "STALE",
    }.get(rc, f"UNKNOWN_{rc}")
    return _ok(verdict, rc, rc == 0)


def _step_pull_paper_arena(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """best-effort：单向 pull runner 的影子账户产物，供 `/api/aqsp/paper-arena` 消费。

    🔴 #684：prod 的 `data/paper_arena.json` 曾是 11-23 发版快照，runner 每天
    15:10 更新却没有回流通道 ⇒ Web 显示 5 天前的净值且后端误标 stale=false。
    本步骤补上回流，复用 `fetch_ic_diagnosis.sh` 的 best-effort 范式。

    红线：本步骤绝不阻断跑批。fetch 退出码 0/1/2/3（拉取 / 连不上 / 无新结果 /
    陈旧）都只记录、不判失败 —— 陈旧或失败时脚本保留本地旧文件，绝不覆盖。
    """
    import subprocess

    logger.info("  拉取 runner 影子账户产物（best-effort，不阻断）")
    script = config.project_root / "scripts" / "fetch_paper_arena.sh"
    if not script.exists():
        logger.info("  fetch_paper_arena.sh 不存在（%s），跳过回流", script)
        return {
            "exit_code": 0,
            "pulled": False,
            "reason": "script_missing",
            "fetch_exit_code": None,
        }

    data_root = _runtime_data_root(config.project_root)
    env = dict(os.environ)
    # 与 backend/paper_arena_bridge.py 的 DEFAULT_PATH 写读同源
    env["DEST"] = str(data_root / "paper_arena.json")

    def _ok(reason: str, fetch_rc: int | None, pulled: bool) -> dict[str, Any]:
        logger.info("  影子账户回流判定 %s（fetch_exit_code=%s），不阻断", reason, fetch_rc)
        return {
            "exit_code": 0,
            "pulled": pulled,
            "reason": reason,
            "fetch_exit_code": fetch_rc,
        }

    try:
        proc = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            cwd=str(config.project_root),
            timeout=300,
        )
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        logger.warning("  影子账户回流超时（>300s），保留本地旧产物，不阻断")
        return _ok("timeout", None, False)
    except Exception as exc:
        logger.warning("  影子账户回流异常：%s（保留本地旧产物，不阻断）", exc)
        return _ok("exception", None, False)

    verdict = {
        0: "PULLED",
        1: "RUNNER_UNREACHABLE",
        2: "NO_RESULT",
        3: "STALE",
    }.get(rc, f"UNKNOWN_{rc}")
    return _ok(verdict, rc, rc == 0)


def _step_pull_push_health(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """best-effort：单向 pull runner 的推送健康状态，供 `/api/aqsp/push-health` 消费。

    🔴 #662：`#654` 之后推荐类推送只推已过门模式，当前 0 个模式过门 ⇒ 盘中
    「今日推荐」长期静默。静默原因只写在 runner 的 `push_health.json`，
    面板上没有展示面 ⇒ 用户分不清「刻意静默」和「系统挂了」。本步骤补回流。

    红线：本步骤绝不阻断跑批。退出码 0/1/2/3（拉取 / 连不上 / 无新结果 /
    远端比本地旧）都只记录、不判失败 —— 失败时脚本保留本地旧文件，绝不覆盖。
    """
    import subprocess

    logger.info("  拉取 runner 推送健康状态（best-effort，不阻断）")
    script = config.project_root / "scripts" / "fetch_push_health.sh"
    if not script.exists():
        logger.info("  fetch_push_health.sh 不存在（%s），跳过回流", script)
        return {
            "exit_code": 0,
            "pulled": False,
            "reason": "script_missing",
            "fetch_exit_code": None,
        }

    data_root = _runtime_data_root(config.project_root)
    env = dict(os.environ)
    # 与 backend/push_health_bridge.py 的 DEFAULT_PATH 写读同源
    env["DEST"] = str(data_root / "push_health.json")

    def _ok(reason: str, fetch_rc: int | None, pulled: bool) -> dict[str, Any]:
        logger.info("  推送健康回流判定 %s（fetch_exit_code=%s），不阻断", reason, fetch_rc)
        return {
            "exit_code": 0,
            "pulled": pulled,
            "reason": reason,
            "fetch_exit_code": fetch_rc,
        }

    try:
        proc = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            cwd=str(config.project_root),
            timeout=120,
        )
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        logger.warning("  推送健康回流超时（>120s），保留本地旧产物，不阻断")
        return _ok("timeout", None, False)
    except Exception as exc:
        logger.warning("  推送健康回流异常：%s（保留本地旧产物，不阻断）", exc)
        return _ok("exception", None, False)

    verdict = {
        0: "PULLED",
        1: "RUNNER_UNREACHABLE",
        2: "NO_RESULT",
        3: "REGRESS",
    }.get(rc, f"UNKNOWN_{rc}")
    return _ok(verdict, rc, rc == 0)


def _step_refresh_risk_datasources(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """best-effort：预载排雷层 / 事件日历依赖的 pit_cache 数据源。

    红线：本步骤绝不阻断跑批。各数据源独立 try/except，单源失败只记录、不视为
    失败——未产出时对应过滤器 / 事件日历自动降级为 data_missing（已在
    filters_lethal 与 event_calendar 内保证），不影响 overall_success。

    修复 09-22 审计发现的「静默失效」：
      (A) filters_lethal 三过滤器此前因 pit_cache/*.csv 从无产出方而恒
          passed=True、零日志（整层保护从未生效）；
      (B) event_calendar 只读 pit_cache/lockup.csv + longhubang.csv，同名
          产出方此前未被任何调度方调用。
    本步把 aqsp.data.* 四个生产者接入每日管线，使这两类产物真正落盘
    （缓存优先：CSV 存在时只读缓存不联网，缺失时才 fetch 一次）。
    """
    from aqsp.data.announcement import AnnouncementSource
    from aqsp.data.holder_num import HolderNumSource
    from aqsp.data.lockup import LockupSource
    from aqsp.data.longhubang import LongHubangSource

    logger.info("  预载排雷/事件 pit_cache 数据源（best-effort，不阻断）")

    producers = [
        ("holder_count", lambda: HolderNumSource().load()),
        ("announcements", lambda: AnnouncementSource().load()),
        ("lockup", lambda: LockupSource().load()),
        ("longhubang", lambda: LongHubangSource().load()),
    ]

    results: dict[str, str] = {}
    for name, loader in producers:
        try:
            items = loader()
            results[name] = "OK" if items else "EMPTY"
            logger.info(
                "  排雷数据源 %s：%s（%d 条）",
                name,
                results[name],
                len(items) if items else 0,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort，单源失败不阻断
            results[name] = f"ERROR:{type(exc).__name__}"
            logger.warning("  排雷数据源 %s 预载异常：%s（不阻断）", name, exc)

    ok_count = sum(1 for v in results.values() if v in ("OK", "EMPTY"))
    logger.info(
        "  排雷/事件数据源预载完成：%d/%d 源成功", ok_count, len(producers)
    )
    # best-effort：exit_code 恒 0，永不判失败、不影响 overall_success
    return {
        "exit_code": 0,
        "sources": results,
        "ok_count": ok_count,
        "total": len(producers),
    }


def _step_closing_review(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  执行收盘复盘")
    report_date = today_shanghai().isoformat()
    latest_output = config.project_root / config.closing_review_path
    dated_output = latest_output.with_name(f"closing_review-{report_date}.md")

    argv = [
        "closing-review",
        "--date",
        report_date,
        "--output",
        config.closing_review_path,
    ]
    if _notify_fanout_enabled(config):
        argv.append("--notify")

    from aqsp.cli import main

    exit_code = main(argv)

    if exit_code == 0 and latest_output.exists():
        atomic_write_text(dated_output, latest_output.read_text(encoding="utf-8"))

    return {
        "exit_code": exit_code,
        "report_path": config.closing_review_path,
        "dated_report_path": str(dated_output.relative_to(config.project_root)),
        "report_size": latest_output.stat().st_size if latest_output.exists() else 0,
    }


def _history_row_symbol(row: dict[str, Any]) -> str:
    """Exclude run receipts from a quote plan without changing ledger rows."""
    symbol = str(row.get("symbol") or "")
    if not symbol.strip() or symbol == "__RUN__" or row.get("name") == "run_event":
        return ""
    return symbol


def _step_validate_predictions(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  验证历史预测结果")

    ledger_path = config.project_root / config.ledger_path
    if not ledger_path.exists():
        logger.info("  Ledger 文件不存在, 跳过验证")
        return {"checked": 0, "skipped": True}

    from aqsp.ledger import validate_predictions
    from aqsp.ledger.base import is_ledger_row_paper_review_eligible, read_ledger
    from aqsp.ratings import is_tradable_rating

    rows = read_ledger(str(ledger_path))
    if not rows:
        logger.info("  Ledger 为空, 跳过验证")
        return {"checked": 0, "skipped": True}

    symbols_in_ledger: list[str] = []
    benchmark_symbols: list[str] = []
    seen_symbols: set[str] = set()
    seen_benchmarks: set[str] = set()
    for row in rows:
        # Match the validator's price-consuming branch. Other pending rows
        # still reach it below so their watch_only transition is preserved.
        if (row.get("status") != "pending" or not is_tradable_rating(row.get("rating"))
                or not is_ledger_row_paper_review_eligible(row)):
            continue
        sym = _history_row_symbol(row)
        if not sym:
            continue
        if sym and sym not in seen_symbols:
            seen_symbols.add(sym)
            symbols_in_ledger.append(sym)
        benchmark = str(row.get("benchmark_symbol", "") or "")
        if benchmark and benchmark != "__RUN__" and benchmark not in seen_benchmarks:
            seen_benchmarks.add(benchmark)
            benchmark_symbols.append(benchmark)

    frames, attempted_sources = ({}, [])
    if symbols_in_ledger:
        frames, attempted_sources = _fetch_history_frames_resilient(
            config,
            symbols_in_ledger,
            days=60,
            logger=logger,
            benchmark_symbols=benchmark_symbols,
        )

    validation = validate_predictions(str(ledger_path), frames)

    result: dict[str, Any] = {
        "checked": validation.checked,
        "wins": validation.wins,
        "avg_return_pct": round(validation.avg_return_pct, 2),
        "avg_excess_pct": round(validation.avg_excess_pct, 2),
        "skipped_not_executable": int(
            getattr(validation, "skipped_not_executable", 0) or 0
        ),
        "not_executable_reasons": getattr(validation, "not_executable_reasons", None)
        or {},
        "strategy_not_executable_rates": getattr(
            validation, "strategy_not_executable_rates", None
        )
        or {},
        "frames_loaded": len(frames),
        "sources_attempted": attempted_sources,
    }

    if validation.checked > 0:
        win_rate = validation.wins / validation.checked * 100
        logger.info("  验证完成: %d 条, 胜率 %.1f%%", validation.checked, win_rate)
        logger.info(
            "  平均收益: %.2f%%, 平均超额: %.2f%%",
            validation.avg_return_pct,
            validation.avg_excess_pct,
        )
    else:
        logger.info("  暂无可验证的历史预测")

    return result


def _step_sync_paper_trades(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  同步虚拟盘持仓")

    ledger_path = config.project_root / config.ledger_path
    paper_ledger_path = config.project_root / config.paper_ledger
    paper_report_path = config.project_root / config.paper_report_path
    if not ledger_path.exists():
        logger.info("  Ledger 文件不存在, 跳过虚拟盘同步")
        return {"skipped": True}

    from aqsp.ledger.base import is_ledger_row_paper_review_eligible, read_ledger
    from aqsp.paper import read_paper_trades, render_paper_report, sync_paper_trades
    from aqsp.ratings import is_tradable_rating

    signal_rows = read_ledger(str(ledger_path))
    paper_rows = read_paper_trades(paper_ledger_path)
    existing_signal_ids = {str(row.get("signal_id", "")) for row in paper_rows}

    symbols: list[str] = []
    seen: set[str] = set()
    eligible_signals = [row for row in signal_rows
                        if row.get("status") in {"pending", "validated"}
                        and str(row.get("id", ""))
                        and str(row.get("id", "")) not in existing_signal_ids
                        and is_tradable_rating(row.get("rating"))
                        and is_ledger_row_paper_review_eligible(row)]
    # Open trades always need an exit update, regardless of old signal gates.
    # Ineligible pending entries become watch_only without reading a price.
    active_trades = [row for row in paper_rows if row.get("status") == "open"
                     or (row.get("status") == "pending_entry" and is_ledger_row_paper_review_eligible(row))]
    for row in eligible_signals + active_trades:
        symbol = _history_row_symbol(row)
        if symbol and symbol not in seen:
            seen.add(symbol)
            symbols.append(symbol)

    frames, attempted_sources = ({}, [])
    if symbols:
        frames, attempted_sources = _fetch_history_frames_resilient(
            config,
            symbols,
            days=60,
            logger=logger,
        )
    summary = sync_paper_trades(
        signal_ledger=ledger_path,
        paper_ledger=paper_ledger_path,
        frames=frames,
    )
    paper_rows = read_paper_trades(paper_ledger_path)
    report = render_paper_report(summary=summary, trades=paper_rows)
    atomic_write_text(paper_report_path, report)

    logger.info(
        "  虚拟盘同步完成: opened=%d closed=%d open_positions=%d pending=%d",
        summary.opened,
        summary.closed,
        summary.open_positions,
        summary.pending_entry,
    )

    return {
        "opened": summary.opened,
        "closed": summary.closed,
        "open_positions": summary.open_positions,
        "pending_entry": summary.pending_entry,
        "not_executable": summary.not_executable,
        "frames_loaded": len(frames),
        "sources_attempted": attempted_sources,
        "report_size": paper_report_path.stat().st_size
        if paper_report_path.exists()
        else 0,
    }


def _step_adaptive_learning(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  自适应学习: 分析历史表现生成策略权重提案")

    ledger_path = config.project_root / config.ledger_path
    if not ledger_path.exists():
        logger.info("  Ledger 不存在, 跳过学习")
        return {"skipped": True}

    from aqsp.ledger.base import ledger_rows_to_frame, read_ledger
    from aqsp.ledger.learner import (
        PerformanceLearner,
        StrategyDecayDetector,
        format_decay_alerts,
    )
    from aqsp.ledger.runtime import count_independent_signal_days

    rows = read_ledger(str(ledger_path))
    if not rows:
        logger.info("  Ledger 为空, 跳过学习")
        return {"skipped": True}

    ledger_df = ledger_rows_to_frame(rows)
    independent_signal_days = count_independent_signal_days(str(ledger_path))

    learner = PerformanceLearner()
    weights = learner.compute_weights(ledger_df)

    result: dict[str, Any] = {
        "weights_proposed": bool(weights),
        "weights_applied": False,
        "independent_signal_days": independent_signal_days,
    }
    if weights:
        logger.info("  学习到的策略权重提案（仅研究观察，未应用到正式筛选）:")
        for k, v in sorted(weights.items()):
            logger.info("    %s: %.3f", k, v)
        result["proposed_weights"] = {k: round(v, 3) for k, v in weights.items()}

    if independent_signal_days < learner.config.min_independent_signal_days:
        logger.info(
            "  冷启动未满: %d/%d 个独立信号日，跳过策略衰减告警",
            independent_signal_days,
            learner.config.min_independent_signal_days,
        )
        result["decay_alerts"] = 0
        result["cold_start_skip"] = True
        return result

    decay_detector = StrategyDecayDetector()
    decay_alerts = decay_detector.detect(ledger_df)
    if decay_alerts:
        logger.warning("  检测到策略衰减:")
        alert_text = format_decay_alerts(decay_alerts)
        for line in alert_text.split("\n"):
            if line.strip():
                logger.warning("    %s", line)
        result["decay_alerts"] = len(decay_alerts)
    else:
        result["decay_alerts"] = 0

    return result


def _resolve_evolution_timeout_budget() -> int:
    """策略自进化子进程超时预算（秒）。

    由 env AQSP_EVOLUTION_TIMEOUT_SECONDS 覆盖，默认 600，clamp 到 [60, 3600]；
    非法值（非整数）回退默认 600。
    """
    default = 600
    raw = str(os.getenv("AQSP_EVOLUTION_TIMEOUT_SECONDS", "") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return min(max(value, 60), 3600)


def _step_auto_evolution(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  执行策略自进化")

    if not config.enable_auto_evolution:
        logger.info("  自进化已禁用，跳过")
        return {"skipped": True, "reason": "disabled"}

    import subprocess

    explicit_symbols = os.getenv("AQSP_SYMBOLS", "").strip()
    tushare_token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not explicit_symbols and not tushare_token:
        logger.info("  缺少 TUSHARE_TOKEN 且未显式配置 AQSP_SYMBOLS，跳过策略自进化")
        return {"skipped": True, "reason": "missing_tushare_or_symbols"}

    output_path_abs = (config.project_root / "data" / "evolution_result.json").resolve()
    output_path_abs.parent.mkdir(parents=True, exist_ok=True)

    argv = [
        sys.executable,
        "-m",
        "aqsp",
        "evolve",
        "--source",
        config.source,
        "--max-universe",
        str(config.max_universe),
        "--output",
        str(output_path_abs),
    ]
    timeout_budget = _resolve_evolution_timeout_budget()

    # 子进程隔离：策略自进化是「仅研究观察」步，挂死/失败不得拖死主链路。
    # 主进程不再 import aqsp.cli 进程内执行 —— ThreadPool socket 阻塞时
    # 工作线程 join 无界等待，曾导致 prod 外层 timeout 强杀整棵进程树。
    try:
        proc = subprocess.run(
            argv,
            cwd=str(config.project_root),
            timeout=timeout_budget,
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "  策略自进化超时（预算 %ss），优雅跳过",
            timeout_budget,
        )
        return {"skipped": True, "exit_code": None, "reason": "timeout_budget_exceeded"}

    output_text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    lines = [line for line in output_text.splitlines() if line.strip()]
    if len(lines) > 40:
        logger.info("  自进化子进程输出超长，仅保留最后 40 行")
        lines = lines[-40:]
    for line in lines:
        logger.info("  %s", line)

    exit_code = proc.returncode
    if exit_code != 0:
        logger.warning(
            "  策略自进化失败 exit_code=%s，优雅跳过（不影响后续步骤）",
            exit_code,
        )
        return {"skipped": True, "exit_code": exit_code, "reason": "evolve_failed"}

    payload: dict[str, Any] = {}
    if output_path_abs.exists():
        try:
            payload = json.loads(output_path_abs.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}

    if payload.get("status") == "skipped":
        reason = str(payload.get("reason") or "preflight_skipped")
        logger.info("  自进化预检跳过: %s", reason)
        return {
            "skipped": True, "exit_code": exit_code, "reason": reason,
            "cooldown_days_remaining": payload.get("cooldown_days_remaining", 0),
        }

    strategy_name = str(payload.get("strategy_name", "") or "")
    confidence = float(payload.get("confidence", 0) or 0)
    improvement = float(payload.get("performance_improvement", 0) or 0)
    reason = str(payload.get("reason", "") or "当前无需进化")

    if strategy_name:
        logger.info(
            "  自进化结果: strategy=%s improvement=%.2f%% confidence=%.2f%%",
            strategy_name,
            improvement * 100,
            confidence * 100,
        )
        if _notify_fanout_enabled(config):
            from aqsp.notification_runtime import (
                dispatch_notification_once,
                notification_state_path,
            )

            run_date = today_shanghai().isoformat()
            dispatch_notification_once(
                "\n".join(
                    [
                        f"# 策略自进化-{run_date}",
                        "",
                        "## 结论",
                        "",
                        f"- 策略: {strategy_name}",
                        f"- 性能提升: {improvement:.2%}",
                        f"- 置信度: {confidence:.2%}",
                        f"- 结果: {reason}",
                    ]
                ),
                mode=config.notify_mode,
                prefix="auto evolution notify",
                kind=f"auto-evolution:{run_date}",
                state_path=notification_state_path(
                    config.project_root / "data" / "notify_state.json"
                ),
            )
    else:
        logger.info("  自进化结果: %s", reason)

    return {
        "exit_code": exit_code,
        "evolved": bool(strategy_name),
        "strategy_name": strategy_name,
        "confidence": confidence,
        "performance_improvement": improvement,
        "reason": reason,
    }


def _step_generate_report(
    config: PipelineConfig, logger: logging.Logger, *, allow_notify: bool = True
) -> dict[str, Any]:
    logger.info("  生成每日简报")

    argv_briefing = [
        "briefing",
        "--ledger",
        config.ledger_path,
        "--output",
        config.briefing_path,
    ]
    if allow_notify and _notify_fanout_enabled(config):
        argv_briefing.append("--notify")

    from aqsp.cli import main

    exit_code = main(argv_briefing)

    briefing_path = config.project_root / config.briefing_path
    briefing_size = briefing_path.stat().st_size if briefing_path.exists() else 0

    logger.info("  简报已生成: %s (%d bytes)", config.briefing_path, briefing_size)

    return {"exit_code": exit_code, "briefing_size": briefing_size}


def _step_refresh_dashboard(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    logger.info("  刷新 Dashboard")

    try:
        sys.path.insert(0, str(config.project_root / "scripts"))
        from export_dashboard_db import export_db
        from render_dashboard import read_preferred_candidates, render_all_panels
        from aqsp.web.entrypoint import write_dashboard_artifact

        csv_path = config.project_root / config.csv_path
        ledger_path = config.project_root / config.ledger_path
        paper_ledger_path = config.project_root / config.paper_ledger
        output_path = config.project_root / config.dashboard_html
        db_path = config.project_root / config.dashboard_db
        intraday_csv_path = config.project_root / "reports" / "intraday_latest.csv"
        candidate_selection = read_preferred_candidates(
            csv_path,
            intraday_csv_path=intraday_csv_path,
        )

        html = render_all_panels(
            candidates=candidate_selection.candidates,
            ledger_path=str(ledger_path),
            paper_ledger_path=str(paper_ledger_path),
        )
        write_dashboard_artifact(output_path, html)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        export_db(candidate_selection.path, ledger_path, db_path)
        logger.info("  Dashboard 已保存: %s", config.dashboard_html)
        logger.info("  Dashboard 数据库已保存: %s", config.dashboard_db)
        snapshot_result = _refresh_home_snapshot(config, logger)
        if snapshot_result.get("error"):
            return {
                "exit_code": 1,
                "error": f"首页快照刷新失败: {snapshot_result['error']}",
                "home_snapshot": snapshot_result,
            }
        return {
            "exit_code": 0,
            "html_size": len(html),
            "db_size": db_path.stat().st_size if db_path.exists() else 0,
            "home_snapshot": snapshot_result,
        }
    except Exception as exc:
        logger.warning("  Dashboard 刷新失败(非致命): %s", exc)
        return {"exit_code": 1, "error": str(exc)}


def _refresh_home_snapshot(
    config: PipelineConfig, logger: logging.Logger
) -> dict[str, Any]:
    """Refresh the legacy-compatible home artifact from the daily inputs."""
    try:
        sys.path.insert(0, str(config.project_root / "scripts"))
        from write_home_snapshot import build_home_snapshot, build_home_snapshot_index
        from aqsp.web.data_provider import DashboardDataProvider
        from aqsp.web.home_snapshot import (
            HomeSnapshotDay,
            load_home_dashboard_snapshot,
            write_home_dashboard_snapshot,
            write_home_snapshot_index,
        )

        snapshot_path_raw = str(
            os.getenv(
                "AQSP_HOME_SNAPSHOT_PATH",
                "data/runtime/home_dashboard_snapshot.json",
            )
            or "data/runtime/home_dashboard_snapshot.json"
        ).strip()
        snapshot_path = Path(snapshot_path_raw).expanduser()
        if not snapshot_path.is_absolute():
            snapshot_path = config.project_root / snapshot_path
        index_path = snapshot_path.with_name("home_dashboard_snapshot_index.json")
        configured_index = os.getenv("AQSP_HOME_SNAPSHOT_INDEX_PATH", "").strip()
        if configured_index:
            index_path = Path(configured_index).expanduser()
            if not index_path.is_absolute():
                index_path = config.project_root / index_path

        provider = DashboardDataProvider(
            ledger_path=str(config.project_root / config.ledger_path),
            paper_ledger_path=str(config.project_root / config.paper_ledger),
            reports_dir=str(config.project_root / "reports"),
            debate_results_path=str(
                config.project_root / "data" / "debate_results.jsonl"
            ),
            intraday_ledger_path=str(
                config.project_root / "data" / "intraday_predictions.jsonl"
            ),
            intraday_latest_path=str(
                config.project_root / "reports" / "intraday_latest.csv"
            ),
        )
        snapshot = build_home_snapshot(provider)
        index = build_home_snapshot_index(
            provider,
            initial_snapshot=snapshot,
        )
        write_home_dashboard_snapshot(snapshot_path, snapshot)
        # The index is the API's preferred surface. Seed it with the persisted
        # roster so rebuilding an absent index cannot undo the daily freeze.
        frozen_snapshot = load_home_dashboard_snapshot(snapshot_path)
        if frozen_snapshot is None:
            raise DataError("written home snapshot could not be read back")
        index = replace(
            index,
            days=tuple(
                HomeSnapshotDay(day.date, frozen_snapshot)
                if day.date == frozen_snapshot.selected_date
                else day
                for day in index.days
            ),
        )
        snapshot = frozen_snapshot
        write_home_snapshot_index(index_path, index)
        logger.info(
            "  首页快照已保存: %s (index=%s date=%s candidates=%d days=%d)",
            snapshot_path,
            index_path,
            snapshot.selected_date,
            len(snapshot.candidates),
            len(index.days),
        )
        return {
            "path": str(snapshot_path),
            "index_path": str(index_path),
            "date": snapshot.selected_date,
            "candidate_count": len(snapshot.candidates),
            "day_count": len(index.days),
        }
    except Exception as exc:
        logger.warning("  首页快照刷新失败: %s", exc)
        return {"error": str(exc)}


def _step_cleanup(config: PipelineConfig, logger: logging.Logger) -> dict[str, Any]:
    logger.info("  清理过期数据和日志")

    from aqsp.data.cache import DataCache

    cache = DataCache()
    cleared = cache.clear_expired(max_age_hours=168, workloads=("live_short",))
    logger.info("  清理缓存: %d 条", cleared)

    log_dir = config.project_root / "logs" / "daily"
    if log_dir.exists():
        import time

        cutoff = time.time() - 30 * 86400
        removed_logs = 0
        for log_file in log_dir.glob("*.log"):
            if log_file.stat().st_mtime < cutoff:
                log_file.unlink()
                removed_logs += 1
        if removed_logs > 0:
            logger.info("  清理旧日志: %d 个文件", removed_logs)
    else:
        removed_logs = 0

    return {"cache_cleared": cleared, "logs_removed": removed_logs}


def run_pipeline(config: PipelineConfig) -> PipelineResult:
    logger = logging.getLogger("aqsp.pipeline")
    started = now_shanghai()
    steps: list[StepResult] = []

    logger.info("=" * 60)
    logger.info("AI量化选股 - 每日跑批开始")
    logger.info("时间: %s", started.isoformat(timespec="seconds"))
    logger.info("模式: %s", "dry-run" if config.dry_run else "正式运行")
    requested_source = config.requested_source or config.source
    logger.info("数据源: requested=%s effective=%s", requested_source, config.source)
    if config.source_override_reason:
        logger.warning("数据源改写: %s", config.source_override_reason)
    logger.info("=" * 60)

    today = today_shanghai()
    if not _is_trade_day(today):
        logger.info(
            "今日 (%s) 非交易日, 跳过行情更新和信号写入，仅刷新展示产物",
            today.isoformat(),
        )

    pipeline_steps: list[tuple[str, Any]] = [
        ("数据更新", lambda: _step_update_data(config, logger)),
        ("排雷/事件数据预载", lambda: _step_refresh_risk_datasources(config, logger)),
        (
            "策略运行",
            lambda: _run_strategy_step(config, logger),
        ),
        ("预测验证", lambda: _step_validate_predictions(config, logger)),
        ("虚拟盘同步", lambda: _step_sync_paper_trades(config, logger)),
        # 收评日报的「因子 IC 健康」段读 runner 诊断产物 ⇒ 必须放在收盘复盘之前拉取；
        # best-effort：pull 失败/无新结果/陈旧都保留本地旧产物、不阻断（步骤恒 success）。
        ("因子IC回流", lambda: _step_pull_ic_diagnosis(config, logger)),
        # #684：`/api/aqsp/paper-arena` 读的 data/paper_arena.json 由 runner 每日 15:10
        # 生成；必须在这里回流，否则 Web 一直显示发版时的旧快照。同 IC 回流，best-effort。
        ("影子账户回流", lambda: _step_pull_paper_arena(config, logger)),
        # #662：`/api/aqsp/push-health` 读的 data/push_health.json 同样来自 runner；
        # 不回流的后果是面板上「今日为什么没推」永远没有答案。同 IC 回流，best-effort。
        ("推送健康回流", lambda: _step_pull_push_health(config, logger)),
        ("收盘复盘", lambda: _step_closing_review(config, logger)),
        ("自适应学习", lambda: _step_adaptive_learning(config, logger)),
        ("策略自进化", lambda: _step_auto_evolution(config, logger)),
        ("报告生成", lambda: _step_generate_report(config, logger)),
        ("Dashboard刷新", lambda: _step_refresh_dashboard(config, logger)),
        ("数据清理", lambda: _step_cleanup(config, logger)),
    ]
    if not _is_trade_day(today):
        pipeline_steps = [
            (
                "报告生成",
                lambda: _step_generate_report(config, logger, allow_notify=False),
            ),
            ("Dashboard刷新", lambda: _step_refresh_dashboard(config, logger)),
            ("数据清理", lambda: _step_cleanup(config, logger)),
        ]

    for step_name, step_fn in pipeline_steps:
        result = _run_step(step_name, step_fn, logger, dry_run=config.dry_run)
        steps.append(result)

        if not result.success and step_name in ("数据更新", "策略运行"):
            logger.error("关键步骤 '%s' 失败, 终止后续流程", step_name)
            break

    finished = now_shanghai()
    duration = (finished - started).total_seconds()
    success_count = sum(1 for s in steps if s.success)
    total_count = len(steps)
    overall_success = all(s.success for s in steps)

    summary_lines = [
        f"跑批完成: {success_count}/{total_count} 步骤成功",
        f"总耗时: {duration:.1f}s",
    ]
    for s in steps:
        status = "✓" if s.success else "✗"
        summary_lines.append(
            f"  {status} {s.name}: {s.duration_seconds:.1f}s"
            + (f" - {s.message}" if s.message else "")
        )

    summary = "\n".join(summary_lines)
    logger.info(summary)
    logger.info("=" * 60)

    return PipelineResult(
        started_at=started.isoformat(timespec="seconds"),
        finished_at=finished.isoformat(timespec="seconds"),
        duration_seconds=duration,
        steps=steps,
        overall_success=overall_success,
        summary=summary,
    )


def _notify_fanout_enabled(config: PipelineConfig) -> bool:
    return config.notify and config.notify_mode == "fanout"


def _latest_source_status_from_ledger(ledger_path: Path) -> dict[str, Any] | None:
    if not ledger_path.exists():
        return None
    latest: dict[str, Any] | None = None
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("run_requested_source") or row.get("run_actual_source"):
            latest = row
    if latest is None:
        return None
    return {
        "requested_source": str(latest.get("run_requested_source", "") or ""),
        "actual_source": str(latest.get("run_actual_source", "") or ""),
        "health_label": str(latest.get("run_source_health_label", "") or "unknown"),
        "health_message": str(
            latest.get("run_source_health_message", "") or "暂无说明"
        ),
    }


def _latest_portfolio_summary(config: PipelineConfig) -> Any | None:
    csv_path = config.project_root / config.csv_path
    if not csv_path.exists():
        return None

    try:
        df = pd.read_csv(csv_path)
    except Exception as exc:
        logging.getLogger("aqsp.pipeline").warning(
            "读取候选 CSV 失败，无法生成组合摘要: %s",
            exc,
        )
        return None
    if df.empty:
        return None

    from aqsp.core.types import PickResult
    from aqsp.portfolio.manager import PortfolioDecision, summarize_portfolio_decisions

    def _text(value: Any) -> str:
        if value is None or pd.isna(value):
            return ""
        return str(value).strip()

    def _symbol(value: Any) -> str:
        text = _text(value)
        if not text:
            return ""
        if "." in text:
            text = text.split(".", 1)[0]
        return text.zfill(6) if text.isdigit() else text

    def _num(value: Any) -> float:
        if value is None or pd.isna(value):
            return 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def _int(value: Any) -> int:
        return int(_num(value))

    def _text_tuple(value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, (list, tuple)):
            return tuple(str(item).strip() for item in value if str(item).strip())
        if isinstance(value, float) and pd.isna(value):
            return ()
        text = str(value).strip()
        if not text:
            return ()
        parsed: Any | None = None
        if text[0:1] in ("[", "("):
            for parser in (json.loads, ast.literal_eval):
                try:
                    parsed = parser(text)
                    break
                except (SyntaxError, ValueError, TypeError, json.JSONDecodeError):
                    parsed = None
        if isinstance(parsed, (list, tuple)):
            return tuple(str(item).strip() for item in parsed if str(item).strip())
        normalized = text.replace("\n", "；").replace(";", "；")
        return tuple(part.strip() for part in normalized.split("；") if part.strip())

    def _metrics_from_row(row: dict[str, Any], action: str) -> dict[str, Any]:
        return {
            "portfolio_action": action,
            "cross_market_primary_theme": _text(row.get("cross_market_primary_theme")),
            "cross_market_linkage_basis": _text(row.get("cross_market_linkage_basis")),
            "cross_market_action": _text(row.get("cross_market_action")),
            "cross_market_strength": _text(row.get("cross_market_strength")),
            "cross_market_lead_window": _text(row.get("cross_market_lead_window")),
            "cross_market_observation_window": _text(
                row.get("cross_market_observation_window")
            ),
            "cross_market_priority_score": _int(row.get("cross_market_priority_score")),
            "cross_market_validation_signals": _text_tuple(
                row.get("cross_market_validation_signals")
            ),
            "cross_market_invalidation_signals": _text_tuple(
                row.get("cross_market_invalidation_signals")
            ),
            "cross_market_support_event_count": _int(
                row.get("cross_market_support_event_count")
            ),
            "cross_market_conflict_event_count": _int(
                row.get("cross_market_conflict_event_count")
            ),
            "cross_market_evidence_stack_summary": _text(
                row.get("cross_market_evidence_stack_summary")
            ),
            "debate_research_verdict": _text(row.get("debate_research_verdict")),
            "debate_primary_risk_gate": _text(row.get("debate_primary_risk_gate")),
            "debate_next_trigger": _text(row.get("debate_next_trigger")),
            "debate_support_points": _text_tuple(row.get("debate_support_points"))
            or _text_tuple(row.get("support_points")),
            "debate_opposition_points": _text_tuple(row.get("debate_opposition_points"))
            or _text_tuple(row.get("opposition_points")),
            "debate_watch_items": _text_tuple(row.get("debate_watch_items"))
            or _text_tuple(row.get("watch_items")),
            "debate_role_reliability_lines": _text_tuple(
                row.get("debate_role_reliability_lines")
            )
            or _text_tuple(row.get("role_reliability_lines")),
            "debate_historical_context_note": _text(
                row.get("debate_historical_context_note")
            ),
            "debate_historical_context_sample_count": _int(
                row.get("debate_historical_context_sample_count")
            ),
            "debate_historical_context_accuracy": _num(
                row.get("debate_historical_context_accuracy")
            ),
        }

    picks: list[PickResult] = []
    decisions: list[PortfolioDecision] = []
    for row in df.to_dict(orient="records"):
        action = _text(row.get("portfolio_action")) or "keep"
        picks.append(
            PickResult(
                symbol=_symbol(row.get("symbol")),
                name=_text(row.get("name")),
                date=_text(row.get("date")),
                close=_num(row.get("close")),
                score=_num(row.get("score")),
                rating=_text(row.get("rating")),
                entry_type=_text(row.get("entry_type")),
                ideal_buy=_num(row.get("ideal_buy")),
                stop_loss=_num(row.get("stop_loss")),
                take_profit=_num(row.get("take_profit")),
                position=_text(row.get("position")),
                strategies=tuple(),
                reasons=tuple(),
                risks=tuple(),
                metrics=_metrics_from_row(row, action),
            )
        )
        decisions.append(
            PortfolioDecision(
                symbol=_symbol(row.get("symbol")),
                action=action,
                score_delta=0.0,
                reasons=("保持原排序",),
            )
        )
    return summarize_portfolio_decisions(picks, decisions)


def _read_latest_candidates(config: PipelineConfig) -> list[dict[str, Any]]:
    csv_path = config.project_root / config.csv_path
    if not csv_path.exists():
        return []
    try:
        df = pd.read_csv(csv_path)
    except Exception as exc:
        logging.getLogger("aqsp.pipeline").warning(
            "读取候选 CSV 失败，无法生成候选摘要: %s",
            exc,
        )
        return []
    if df.empty:
        return []

    from aqsp.ratings import portfolio_action_label, rating_label

    def _text(value: Any) -> str:
        if value is None or pd.isna(value):
            return ""
        return str(value).strip()

    def _symbol(value: Any) -> str:
        text = _text(value)
        if not text:
            return ""
        if "." in text:
            text = text.split(".", 1)[0]
        return text.zfill(6) if text.isdigit() else text

    def _score(value: Any) -> float:
        if value is None or pd.isna(value):
            return 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def _split_points(value: Any, limit: int = 2) -> tuple[str, ...]:
        text = _text(value)
        if not text:
            return ()
        parts = [
            part.strip() for part in text.replace(";", "；").split("；") if part.strip()
        ]
        return tuple(parts[:limit])

    def _review_priority_label(value: Any) -> str:
        return review_priority_label(_text(value))

    candidates: list[dict[str, Any]] = []
    for row in df.to_dict(orient="records"):
        symbol = _symbol(row.get("symbol"))
        name = _text(row.get("name"))
        display = symbol if not name or name == symbol else f"{symbol} {name}"
        raw_rating = _text(row.get("rating"))
        raw_action = _text(row.get("portfolio_action")) or "keep"
        candidates.append(
            {
                "symbol": symbol,
                "display": display,
                "date": _text(row.get("date")),
                "score": _score(row.get("score")),
                "rating": raw_rating,
                "rating_label": rating_label(raw_rating),
                "action": raw_action,
                "action_label": portfolio_action_label(raw_action),
                "reasons": _split_points(row.get("reasons")),
                "risks": _split_points(row.get("risks")),
                "candidate_status": _text(row.get("candidate_status")),
                "candidate_blocker": _text(row.get("candidate_blocker")),
                "candidate_next_step": _text(row.get("candidate_next_step")),
                "candidate_review_window": _text(row.get("candidate_review_window")),
                "candidate_review_priority": _review_priority_label(
                    row.get("candidate_review_priority")
                ),
            }
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates


def _dedupe_points(points: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for point in points:
        clean = str(point).strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        deduped.append(clean)
        if len(deduped) >= limit:
            break
    return deduped


def _format_candidate_summary_line(candidate: dict[str, Any]) -> str:
    parts = [
        candidate["display"],
        candidate["rating_label"],
    ]
    status = str(candidate.get("candidate_status", "") or "")
    if status:
        parts.append(status)
    parts.append(f"PM {candidate['action_label']}")
    parts.append(f"评分 {candidate['score']:.1f}")
    return "- " + " | ".join(parts)


def _format_candidate_review_meta(candidate: dict[str, Any]) -> str:
    return format_review_meta(
        str(candidate.get("candidate_review_priority", "") or ""),
        str(candidate.get("candidate_review_window", "") or ""),
    )


def _build_pipeline_digest(
    config: PipelineConfig,
    result: PipelineResult,
    *,
    gate_block_reason: str = "",
) -> str:
    step_total = len(result.steps)
    step_success = sum(1 for step in result.steps if step.success)
    failed_steps = [step for step in result.steps if not step.success]

    portfolio_summary = _latest_portfolio_summary(config)
    candidates = _read_latest_candidates(config)
    latest_signal_day = next(
        (str(item.get("date", "")).strip() for item in candidates if item.get("date")),
        "",
    )

    summary_target = ""
    if portfolio_summary is not None and portfolio_summary.top_focus:
        summary_target = "、".join(portfolio_summary.top_focus[:2])
    elif portfolio_summary is not None and portfolio_summary.watchlist:
        summary_target = "、".join(
            str(item).split("(", 1)[0] for item in portfolio_summary.watchlist[:2]
        )

    if gate_block_reason:
        conclusion = "正常候选未放行"
    elif failed_steps:
        conclusion = "主流程未全绿"
    elif portfolio_summary is not None and portfolio_summary.top_focus:
        conclusion = summary_target
    elif portfolio_summary is not None and portfolio_summary.watchlist:
        conclusion = f"观察 {summary_target}"
    else:
        conclusion = "暂无重点名单"

    review_candidates = [
        candidate
        for candidate in candidates
        if candidate.get("candidate_next_step") or candidate.get("candidate_blocker")
    ]

    core_lines = [f"- 结论: {conclusion}"]
    if config.source_override_reason:
        requested_source = config.requested_source or config.source
        core_lines.append(
            "- 数据源改写: "
            f"{requested_source} -> {config.source} | "
            f"{normalize_research_tone(config.source_override_reason)}"
        )
    if portfolio_summary is not None and portfolio_summary.headline:
        core_lines.append(f"- PM: {portfolio_summary.headline}")
    if portfolio_summary is not None and portfolio_summary.debate_focus:
        core_lines.append(
            "- 讨论结论: "
            + "；".join(
                normalize_research_tone(str(item))
                for item in portfolio_summary.debate_focus[:2]
            )
        )
    if portfolio_summary is not None and portfolio_summary.debate_next_triggers:
        core_lines.append(
            "- 执行触发: "
            + "；".join(
                normalize_research_tone(str(item))
                for item in portfolio_summary.debate_next_triggers[:2]
            )
        )
    if gate_block_reason:
        core_lines.append(f"- 阻塞: {gate_block_reason}")
    if latest_signal_day:
        core_lines.append(f"- 信号日期: {latest_signal_day}")
    if portfolio_summary is not None and portfolio_summary.top_focus:
        core_lines.append("- 重点名单: " + "、".join(portfolio_summary.top_focus))
    elif portfolio_summary is not None and portfolio_summary.watchlist:
        core_lines.append(
            "- 观察名单: "
            + "、".join(
                str(item).split("(", 1)[0] for item in portfolio_summary.watchlist[:3]
            )
        )
    if portfolio_summary is not None and portfolio_summary.execution_blockers:
        core_lines.append(
            "- 当前限制: "
            + "；".join(
                normalize_research_tone(str(item))
                for item in portfolio_summary.execution_blockers[:2]
            )
        )
    elif review_candidates:
        blockers = [
            str(candidate.get("candidate_blocker", "") or "")
            for candidate in review_candidates
            if candidate.get("candidate_blocker")
        ]
        if blockers:
            core_lines.append(
                "- 当前限制: "
                + "；".join(normalize_research_tone(item) for item in blockers[:2])
            )
    if review_candidates:
        lead_review = review_candidates[0]
        lead_meta = _format_candidate_review_meta(lead_review)
        lead_line = f"- 首要复核: {lead_review['display']}"
        if lead_meta:
            lead_line += f" | {lead_meta}"
        core_lines.append(lead_line)
    core_lines.append(
        f"- 流程: {step_success}/{step_total} 成功 | {result.duration_seconds:.1f}s"
    )
    if failed_steps:
        core_lines.append(
            "- 异常步骤: " + "、".join(step.name for step in failed_steps[:3])
        )

    main_chain_lines: list[str] = []
    if candidates:
        for candidate in candidates[:3]:
            main_chain_lines.append(_format_candidate_summary_line(candidate))
            if candidate["reasons"]:
                main_chain_lines.append(
                    "  关注点: " + "；".join(candidate["reasons"][:2])
                )
            if candidate.get("candidate_blocker"):
                main_chain_lines.append(
                    "  当前限制: "
                    + normalize_research_tone(str(candidate["candidate_blocker"]))
                )
            if candidate.get("candidate_next_step"):
                main_chain_lines.append(
                    "  下一步: "
                    + normalize_research_tone(str(candidate["candidate_next_step"]))
                )
            review_meta = _format_candidate_review_meta(candidate)
            if review_meta:
                main_chain_lines.append("  再看时间: " + review_meta)
        if portfolio_summary is not None and portfolio_summary.watchlist:
            main_chain_lines.append(
                "- 继续观察名单: "
                + "、".join(
                    str(item).split("(", 1)[0]
                    for item in portfolio_summary.watchlist[:5]
                )
            )
        if portfolio_summary is not None and portfolio_summary.top_focus:
            main_chain_lines.append(
                "- 先看顺序: " + " → ".join(portfolio_summary.top_focus[:3])
            )
        elif review_candidates:
            main_chain_lines.append("- 后续关注:")
            for candidate in review_candidates[:2]:
                main_chain_lines.append(
                    "  - "
                    + format_watch_review_line(
                        candidate["display"],
                        priority=str(
                            candidate.get("candidate_review_priority", "") or ""
                        ),
                        review_window=str(
                            candidate.get("candidate_review_window", "") or ""
                        ),
                        next_step=str(candidate.get("candidate_next_step", "") or ""),
                    )
                )
    elif portfolio_summary is not None:
        if portfolio_summary.top_focus:
            main_chain_lines.append(
                "- 今日重点名单: " + "、".join(portfolio_summary.top_focus)
            )
        elif portfolio_summary.watchlist:
            main_chain_lines.append(
                "- 继续观察名单: " + "、".join(portfolio_summary.watchlist)
            )
    else:
        main_chain_lines.append("- 暂无可用候选输出")

    discussion_lines: list[str] = []
    if portfolio_summary is not None:
        if portfolio_summary.cross_market_overview:
            discussion_lines.append(
                "- 跨市主线: "
                + normalize_research_tone(portfolio_summary.cross_market_overview)
            )
        elif portfolio_summary.cross_market_focus:
            discussion_lines.append(
                "- 跨市焦点: "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.cross_market_focus[:2]
                )
            )
        if portfolio_summary.debate_focus:
            discussion_lines.append(
                "- 讨论焦点: "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_focus[:2]
                )
            )
        if portfolio_summary.debate_support_points:
            discussion_lines.append(
                "- 讨论支持: "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_support_points[:2]
                )
            )
        if portfolio_summary.debate_opposition_points:
            discussion_lines.append(
                "- 讨论反对: "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_opposition_points[:2]
                )
            )
        if portfolio_summary.debate_watch_items:
            discussion_lines.append(
                "- 讨论待确认: "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_watch_items[:2]
                )
            )
        execution_parts: list[str] = []
        if portfolio_summary.debate_risk_gates:
            execution_parts.append(
                "卡点 "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_risk_gates[:1]
                )
            )
        if portfolio_summary.debate_next_triggers:
            execution_parts.append(
                "触发 "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_next_triggers[:1]
                )
            )
        if portfolio_summary.debate_priority_queue:
            execution_parts.append(
                "顺序 "
                + "；".join(
                    normalize_research_tone(str(item))
                    for item in portfolio_summary.debate_priority_queue[:1]
                )
            )
        if execution_parts:
            discussion_lines.append("- 讨论执行: " + "；".join(execution_parts))

    risk_points: list[str] = []
    if portfolio_summary is not None and not portfolio_summary.top_focus:
        risk_points.append("当前没有进入纸面复核区的主链候选，纸面仓位不宜放大。")
    if portfolio_summary is not None and portfolio_summary.downgrade_count > 0:
        risk_points.append(
            f"PM 已将 {portfolio_summary.downgrade_count} 只候选降级，说明拥挤度或确定性仍不足。"
        )
    if portfolio_summary is not None:
        for blocker in portfolio_summary.execution_blockers[:2]:
            risk_points.append(str(blocker))
        for hotspot in portfolio_summary.action_hotspots[:2]:
            risk_points.append(str(hotspot))
    for candidate in candidates[:3]:
        for risk in candidate["risks"][:1]:
            risk_points.append(f"{candidate['display']}: {risk}")
    if gate_block_reason:
        risk_points.append(f"正常候选通知已被阻塞: {gate_block_reason}")
    if not result.overall_success:
        risk_points.append("总流程未全绿，先排查失败步骤再继续自动化。")
    risk_lines = [f"- {point}" for point in _dedupe_points(risk_points, limit=4)]
    validation_lines = _format_validation_digest_lines(result)
    if validation_lines:
        risk_lines.extend(validation_lines)
    if not risk_lines:
        risk_lines.append("- 当前流程正常，保持纸面复核节奏。")

    lines = [
        "## 结果",
        *core_lines,
        "",
        "## 候选",
        *main_chain_lines,
        "",
        *(
            [
                "## 讨论",
                *discussion_lines,
                "",
            ]
            if discussion_lines
            else []
        ),
        "## 风险",
        *risk_lines,
    ]
    from aqsp.notification_style import compact_notification_markdown

    return compact_notification_markdown("\n".join(lines))


def _write_pipeline_digest_artifacts(
    config: PipelineConfig,
    *,
    run_date: str,
    digest: str,
    result: PipelineResult,
    gate_block_reason: str = "",
) -> None:
    markdown_path = config.project_root / config.daily_digest_path
    json_path = config.project_root / config.daily_digest_json_path
    markdown = f"# 收盘总览-{run_date}\n\n{digest}\n"
    atomic_write_text(markdown_path, markdown)
    payload = {
        "date": run_date,
        "generated_at": now_shanghai().isoformat(timespec="seconds"),
        "overall_success": result.overall_success,
        "gate_block_reason": gate_block_reason,
        "steps": [
            {
                "name": step.name,
                "success": step.success,
                "duration_seconds": step.duration_seconds,
                "message": step.message,
            }
            for step in result.steps
        ],
        "markdown_path": config.daily_digest_path,
        "markdown": digest,
    }
    atomic_write_text(
        json_path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def _send_pipeline_digest(
    config: PipelineConfig,
    result: PipelineResult,
    logger: logging.Logger,
) -> None:
    def set_status(status: str, reason: str, **extra: Any) -> None:
        result.notify_status = {
            "mode": config.notify_mode,
            "status": status,
            "reason": reason,
            **extra,
        }

    run_date = (
        result.started_at[:10] if result.started_at else today_shanghai().isoformat()
    )
    try:
        digest_date = date.fromisoformat(run_date)
    except ValueError:
        digest_date = today_shanghai()
    if not _is_trade_day(digest_date):
        logger.info("收盘汇总通知跳过：%s 非交易日", run_date)
        set_status("skipped", "non_trading_day", date=run_date)
        return
    gate_block_reason = ""
    if not _pipeline_strategy_gate_ok(result):
        logger.info("收盘汇总通知降级：策略运行未明确通过双门 gate")
        gate_block_reason = "strategy_gate_not_confirmed"
    digest = _build_pipeline_digest(
        config,
        result,
        gate_block_reason=gate_block_reason,
    )
    try:
        source_status = _latest_source_status_from_ledger(
            config.project_root / config.ledger_path
        )
        if source_status:
            from aqsp.notifier import prepend_source_status_banner

            digest = prepend_source_status_banner(digest, source_status)
        _write_pipeline_digest_artifacts(
            config,
            run_date=run_date,
            digest=digest,
            result=result,
            gate_block_reason=gate_block_reason,
        )
    except Exception as exc:
        logger.warning("收盘汇总产物写入失败(非致命): %s", exc)
    if not config.notify:
        set_status("skipped", "notify_disabled", date=run_date)
        return
    if config.notify_mode != "summary":
        set_status("skipped", f"notify_mode={config.notify_mode}", date=run_date)
        return
    if config.dry_run:
        set_status("skipped", "dry_run", date=run_date)
        return
    if gate_block_reason and _gate_block_notification_already_recorded(
        config.project_root,
        run_date,
    ):
        logger.info("收盘汇总通知跳过：当日 gate-block 通知已由主链发送")
        set_status("skipped", "gate_block_already_notified", date=run_date)
        return

    try:
        from aqsp.notifier import send_notification

        from aqsp.notification_runtime import (
            mark_notification_sent,
            mark_notification_failed,
            notification_state_path,
            reserve_notification,
            should_send_notification,
        )

        state_path = notification_state_path(
            config.project_root / "data" / "notify_state.json"
        )
        notification_state = (
            "gate_block"
            if gate_block_reason
            else "ok"
            if result.overall_success
            else "failure"
        )
        notification_key = f"pipeline-summary:{run_date}:{notification_state}"
        state_markdown = f"# 收盘总览-{run_date}\n\n{digest}"
        if not should_send_notification(
            kind=notification_key,
            markdown=state_markdown,
            state_path=state_path,
        ):
            logger.info("收盘汇总通知已发送过，跳过重复发送 (date=%s)", run_date)
            set_status("skipped", "duplicate_sent", date=run_date)
            return
        if not reserve_notification(
            kind=notification_key,
            markdown=state_markdown,
            state_path=state_path,
        ):
            logger.info("收盘汇总通知已预占位，跳过重复发送 (date=%s)", run_date)
            set_status("skipped", "duplicate_reserved", date=run_date)
            return
        notify_results = send_notification(f"收盘总览-{run_date}", digest)
        if notify_results:
            channel_summary = ", ".join(
                f"{result.channel}={'ok' if result.ok else 'failed'}({result.detail})"
                for result in notify_results
            )
            if any(result.ok for result in notify_results):
                mark_notification_sent(
                    kind=notification_key,
                    markdown=state_markdown,
                    state_path=state_path,
                )
                set_status(
                    "sent",
                    "gate_block_summary_sent" if gate_block_reason else "ok",
                    date=run_date,
                    channels=channel_summary,
                )
            else:
                mark_notification_failed(
                    kind=notification_key,
                    markdown=state_markdown,
                    state_path=state_path,
                )
                set_status(
                    "failed",
                    "all_channels_failed",
                    date=run_date,
                    channels=channel_summary,
                )
            logger.info(
                "已发送收盘汇总通知 (mode=summary, channels=%s)",
                channel_summary,
            )
        else:
            logger.warning("收盘汇总通知未发送：未配置任何通知通道")
            set_status("skipped", "no_channels_configured", date=run_date)
    except Exception as exc:
        logger.warning("收盘汇总通知发送失败(非致命): %s", exc)
        set_status("failed", str(exc), date=run_date)


def _gate_block_notification_already_recorded(
    project_root: Path, run_date: str
) -> bool:
    path = _gate_notify_state_path(project_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    sent_by_date = payload.get("sent_by_date", {})
    if not isinstance(sent_by_date, dict):
        return False
    entry = sent_by_date.get(str(run_date))
    if isinstance(entry, str):
        return bool(entry)
    if not isinstance(entry, dict):
        return False
    return str(entry.get("status") or "") in {"pending", "sent", "failed"}


def _pipeline_strategy_gate_ok(result: PipelineResult) -> bool:
    for step in result.steps:
        if step.name != "策略运行":
            continue
        if not step.success:
            return False
        return step.details.get("gate_ok") is True
    return False


def _build_config(args: argparse.Namespace) -> PipelineConfig:
    from aqsp.config import load_runtime_config

    env = load_runtime_config()
    requested_source = args.source or os.getenv("AQSP_SOURCE", "auto").strip() or "auto"
    runtime_source, source_override_reason = _resolve_live_runtime_source(
        requested_source
    )

    project_root = (
        Path(args.project_root)
        if args.project_root
        # parents[2] = 仓库根（真身在 scripts/<子目录>/；resolve() 跟随根软链 ⇒ 需上跳 2 层）
        else Path(__file__).resolve().parents[2]
    )

    return PipelineConfig(
        project_root=project_root,
        source=runtime_source,
        mode=args.mode or env.mode,
        limit=args.limit or env.limit,
        max_universe=_live_runtime_max_universe(args.max_universe, env.max_universe),
        min_avg_amount=args.min_avg_amount or env.min_avg_amount,
        max_data_lag_days=_live_runtime_max_data_lag_days(
            args.max_data_lag_days or env.max_data_lag_days
        ),
        enable_online_factors=args.enable_online_factors or env.enable_online_factors,
        allow_online_fallback=env.allow_online_fallback,
        ledger_path=args.ledger
        or _runtime_path_env(
            "AQSP_LEDGER",
            "data/predictions.jsonl",
            project_root=project_root,
        ),
        report_path=args.report
        or _runtime_path_env(
            "AQSP_REPORT",
            "reports/latest.md",
            project_root=project_root,
        ),
        csv_path=args.csv
        or _runtime_path_env(
            "AQSP_OUTPUT_CSV",
            "reports/latest.csv",
            project_root=project_root,
        ),
        briefing_path=args.briefing
        or _runtime_path_env(
            "AQSP_BRIEFING",
            "reports/briefing.md",
            project_root=project_root,
        ),
        paper_report_path=_runtime_path_env(
            "AQSP_PAPER_REPORT",
            "reports/paper.md",
            project_root=project_root,
        ),
        dashboard_html=args.dashboard_html
        or _runtime_path_env(
            "AQSP_DASHBOARD_HTML",
            "dist/dashboard/index.html",
            project_root=project_root,
        ),
        dashboard_db=args.dashboard_db
        or _runtime_path_env(
            "AQSP_DASHBOARD_DB",
            "dist/dashboard/aqsp.db",
            project_root=project_root,
        ),
        paper_ledger=args.paper_ledger
        or _runtime_path_env(
            "AQSP_PAPER_LEDGER",
            "data/paper_trades.jsonl",
            project_root=project_root,
        ),
        closing_review_path="reports/closing_review.md",
        notify=args.notify or env.notify,
        notify_mode=env.notify_mode,
        dry_run=args.dry_run,
        enable_debate=args.enable_debate or env.enable_debate,
        enable_auto_evolution=env.enable_auto_evolution,
        requested_source=requested_source,
        source_override_reason=source_override_reason,
    )


def _write_result_file(result: PipelineResult, project_root: Path) -> None:
    result_dir = _runtime_output_path(
        "AQSP_PIPELINE_LOG_DIR",
        "logs/pipeline",
        project_root=project_root,
    )
    result_dir.mkdir(parents=True, exist_ok=True)

    result_date = result.finished_at[:10] or today_shanghai().isoformat()
    result_file = result_dir / f"{result_date}.json"

    payload = {
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "duration_seconds": round(result.duration_seconds, 1),
        "overall_success": result.overall_success,
        "notify_status": result.notify_status,
        "steps": [
            {
                "name": s.name,
                "success": s.success,
                "duration_seconds": round(s.duration_seconds, 1),
                "message": s.message,
                "details": s.details,
            }
            for s in result.steps
        ],
    }

    atomic_write_text(result_file, json.dumps(payload, ensure_ascii=False, indent=2))
    _append_daily_run_history(result, project_root)


def _append_daily_run_history(result: PipelineResult, project_root: Path) -> None:
    history_path = _runtime_output_path(
        "AQSP_DAILY_RUN_HISTORY",
        "data/daily_run_history.jsonl",
        project_root=project_root,
    )
    history_path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "date": result.finished_at[:10],
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "success": result.overall_success,
        "exit_code": 0 if result.overall_success else 1,
        "successful_steps": sum(1 for step in result.steps if step.success),
        "total_steps": len(result.steps),
    }
    append_jsonl(history_path, row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="daily_pipeline",
        description="AI量化选股 - 每日跑批主脚本",
    )

    parser.add_argument("--dry-run", action="store_true", help="试运行, 不实际执行策略")
    parser.add_argument("--verbose", action="store_true", help="详细日志输出")
    parser.add_argument("--notify", action="store_true", help="发送通知")
    parser.add_argument(
        "--enable-debate", action="store_true", help="启用多Agent辩论分析"
    )
    parser.add_argument(
        "--enable-online-factors", action="store_true", help="启用在线因子"
    )
    parser.add_argument("--source", default="", help="数据源")
    parser.add_argument("--mode", default="", help="选股模式 (open/close)")
    parser.add_argument("--limit", type=int, default=0, help="候选数量")
    parser.add_argument("--max-universe", type=int, default=0, help="最大标的池")
    parser.add_argument(
        "--min-avg-amount", type=float, default=0, help="最低日均成交额"
    )
    parser.add_argument(
        "--max-data-lag-days", type=int, default=0, help="最大数据延迟天数"
    )
    parser.add_argument("--ledger", default="", help="Ledger 文件路径")
    parser.add_argument("--report", default="", help="报告输出路径")
    parser.add_argument("--csv", default="", help="CSV 输出路径")
    parser.add_argument("--briefing", default="", help="简报输出路径")
    parser.add_argument("--dashboard-html", default="", help="Dashboard HTML 路径")
    parser.add_argument("--dashboard-db", default="", help="Dashboard 数据库路径")
    parser.add_argument("--paper-ledger", default="", help="模拟交易 Ledger 路径")
    parser.add_argument("--project-root", default="", help="项目根目录")

    args = parser.parse_args(argv)

    config = _build_config(args)

    log_dir = _runtime_output_path(
        "AQSP_DAILY_LOG_DIR",
        "logs/daily",
        project_root=config.project_root,
    )
    logger = _setup_logging(args.verbose, log_dir)

    try:
        result = run_pipeline(config)
        _send_pipeline_digest(config, result, logger)
        _write_result_file(result, config.project_root)

        if result.overall_success:
            logger.info("跑批成功完成")
            return 0
        else:
            logger.warning("跑批完成但有步骤失败")
            return 1

    except KeyboardInterrupt:
        logger.warning("用户中断")
        return 130
    except Exception as exc:
        logger.critical("跑批异常终止: %s", exc)
        logger.debug(traceback.format_exc())
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
