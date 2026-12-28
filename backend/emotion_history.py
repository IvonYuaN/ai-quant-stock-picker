"""情绪快照库（issue #394）—— append-only、按交易日一行、跨部署持久。

落点解析（``emotion_history_dir()``）：

1. ``AQSP_EMOTION_HISTORY_DIR`` —— 显式覆盖（测试隔离用）；
2. ``AQSP_RUNTIME_DATA_ROOT`` 已设 ⇒ ``runtime_data_root()/emotion_history``
   （issue 指定落点；runner cron / 本地 dev / 设了 env 的入口走这条）；
3. 否则回落 ``~/.vibe-research/emotion_history`` —— 与 ``market.py`` 的
   market_cache 默认基址同族。**为什么必须回落**：prod API 服务（aqsp-vibe
   用户）对 ``/opt/aqsp/data`` 无写权限（root-only），若 env 未设而代码直落
   runtime_data_root()，快照会写进 **release 目录**——下次发版即孤儿，
   「跨部署持久」的承诺作废（2026-12-28 发版实测踩到）。HOME 基址对服务用户
   可写且跨 release 存活。

写盘纪律（issue #394 明确要求）：

- **幂等**：同一 ``trade_date`` 重写该行（upsert），不产生重复行 ——
  ``_emotion()`` 带 5 分钟 TTL 缓存，同一交易日会被反复计算 N 次。
- **原子**：tmp + ``os.replace``，读者永远看不到半行。
- **并发**：多 worker 同时 append 时用 ``fcntl.flock`` 排他锁串行化
  「读-改-写」，避免丢更新（两 worker 各写不同 trade_date 时后者覆盖前者）。
- **fail-soft**：任何失败（目录不可写、锁拿不到）只吞异常返回 ``False``，
  绝不拖垮情绪接口 —— 快照库是「以后做滞回/分位」的地基，不是当日展示链路。

schema v1（与 issue #394 一致）：原始观测 + 派生量 + 四维评分 + phase。
"""

from __future__ import annotations

import csv
import os
import tempfile
from pathlib import Path
from typing import Any

# schema 版本：列集合变化时 +1（读侧据此判断兼容性）。
SCHEMA_VERSION = 1

EMOTION_HISTORY_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "zt_count",
    "dt_count",
    "zb_count",
    "max_boards",
    "lianban_count",
    "yzt_count",
    "yzt_feedback",
    "yzt_up_ratio",
    "high_board_pct",
    "seal_rate",
    "break_rate",
    "promotion_rate",
    "up_count",
    "down_count",
    "top_theme_share",
    "hhi",
    "profit",
    "loss",
    "breadth",
    "focus",
    "composite",
    "phase",
)

# 允许用 env 覆盖根目录（测试隔离；生产恒走 runtime_data_root）。
_ENV_ROOT = "AQSP_EMOTION_HISTORY_DIR"


def emotion_history_dir() -> Path:
    """快照库目录（解析顺序见模块 docstring）。

    🔴 与 ``market.py`` 的 ``_MARKET_CACHE_DIR`` 同一教训：env 为空串时
    ``or`` 链必须显式跳过，否则退化成相对 cwd 的路径。
    """
    raw = (os.environ.get(_ENV_ROOT) or "").strip()
    if raw:
        return Path(raw).expanduser()
    runtime_root = (os.environ.get("AQSP_RUNTIME_DATA_ROOT") or "").strip()
    if runtime_root:
        from aqsp.core.runtime import runtime_data_root  # 局部导入，避免模块级循环

        return runtime_data_root() / "emotion_history"
    # env 未设：回落 HOME 基址（跨 release 持久；prod 服务用户对
    # /opt/aqsp/data 无写权限，直落 runtime_data_root 会写进 release 目录）。
    return Path.home() / ".vibe-research" / "emotion_history"


def _month_path(trade_date: str) -> Path:
    """``YYYY-MM.csv``（按月分文件；单文件不会无限膨胀，跨月天然切档）。"""
    month = trade_date[:7]
    if len(month) != 7 or month[4] != "-":
        raise ValueError(f"trade_date 格式非法：{trade_date!r}（需 YYYY-MM-DD）")
    return emotion_history_dir() / f"{month}.csv"


def _format_value(value: Any) -> str:
    """CSV 单元格：None → 空串（缺失 ≠ 0，与评分侧「缺失不填 0」同纪律）。"""
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _row_from(
    snapshot: Any, assessment: Any, derived: Any = None
) -> dict[str, str]:
    """快照 + 评估（+ 派生量）→ 一行 dict（键与 ``EMOTION_HISTORY_COLUMNS`` 对齐）。

    ``derived`` 由调用方从 ``emotion_cycle.derived_metrics(snapshot)`` 传入 ——
    派生量只在评分侧算一次（单一事实源），本模块绝不自己重算。
    """
    dims = getattr(assessment, "dimensions", {}) or {}
    phase = getattr(assessment, "phase", None)
    row: dict[str, str] = {
        "trade_date": str(getattr(snapshot, "trade_date", "") or ""),
        "zt_count": _format_value(getattr(snapshot, "zt_count", 0)),
        "dt_count": _format_value(getattr(snapshot, "dt_count", 0)),
        "zb_count": _format_value(getattr(snapshot, "zb_count", 0)),
        "max_boards": _format_value(getattr(snapshot, "max_boards", 0)),
        "lianban_count": _format_value(getattr(snapshot, "lianban_count", 0)),
        "yzt_count": _format_value(getattr(snapshot, "yzt_count", 0)),
        "yzt_feedback": _format_value(getattr(snapshot, "yzt_feedback", None)),
        "yzt_up_ratio": _format_value(getattr(snapshot, "yzt_up_ratio", None)),
        "high_board_pct": _format_value(getattr(snapshot, "high_board_pct", None)),
        "seal_rate": _format_value(getattr(snapshot, "seal_rate", None)),
        "break_rate": _format_value(getattr(snapshot, "break_rate", None)),
        "promotion_rate": _format_value(getattr(snapshot, "promotion_rate", None)),
        "up_count": _format_value(getattr(snapshot, "up_count", 0)),
        "down_count": _format_value(getattr(snapshot, "down_count", 0)),
        "top_theme_share": _format_value((derived or {}).get("top_theme_share")),
        "hhi": _format_value((derived or {}).get("hhi")),
        "profit": _format_value(_dim_score(dims, "profit")),
        "loss": _format_value(_dim_score(dims, "loss")),
        "breadth": _format_value(_dim_score(dims, "breadth")),
        "focus": _format_value(_dim_score(dims, "focus")),
        "composite": _format_value(getattr(assessment, "composite", None)),
        "phase": _format_value(getattr(phase, "name", None) if phase else None),
    }
    return row


def _dim_score(dims: Any, name: str) -> Any:
    """四维评分（缺失维度 → None → 空串）。"""
    dim = dims.get(name) if isinstance(dims, dict) else None
    if dim is None:
        return None
    return getattr(dim, "score", None)


def _read_rows(path: Path) -> list[dict[str, str]]:
    """读既有行（表头不匹配/读失败 ⇒ 空表，交由写侧重建）。"""
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames != list(EMOTION_HISTORY_COLUMNS):
                return []  # schema 演进：旧文件整体重建（数据只有当月，代价可忽略）
            return [dict(r) for r in reader]
    except Exception:
        return []


def append_emotion_history(
    snapshot: Any, assessment: Any, derived: Any = None
) -> bool:
    """把一次评估落进快照库（幂等 upsert + flock + 原子写）。

    ``derived`` 为 ``derived_metrics(snapshot)`` 的结果（派生量单一事实源）。
    返回 ``True`` 表示已写入；``False`` 表示失败（调用方忽略即可，
    快照库失败不得影响情绪接口）。
    """
    trade_date = str(getattr(snapshot, "trade_date", "") or "")
    if not trade_date:
        return False
    path = _month_path(trade_date)
    row = _row_from(snapshot, assessment, derived)
    try:
        import fcntl

        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(".lock")
        with open(lock_path, "w") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)  # 阻塞等锁：写入低频（每日一次），不值得重试
            rows = _read_rows(path)
            rows = [r for r in rows if r.get("trade_date") != trade_date]
            rows.append(row)
            rows.sort(key=lambda r: r.get("trade_date", ""))
            fd, tmp_name = tempfile.mkstemp(
                dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(EMOTION_HISTORY_COLUMNS))
                    writer.writeheader()
                    writer.writerows(rows)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp_name, 0o640)
                os.replace(tmp_name, path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        return True
    except Exception:
        return False


def read_emotion_history(trade_date: str | None = None) -> list[dict[str, str]]:
    """读快照库（可选只取某一天；按日升序）。供后续滞回/分位/phase_days 用。"""
    if trade_date:
        return _read_rows(_month_path(trade_date))[:1]
    root = emotion_history_dir()
    out: list[dict[str, str]] = []
    try:
        months = sorted(p.stem for p in root.glob("????-??.csv"))
    except Exception:
        return out
    for month in months:
        out.extend(_read_rows(root / f"{month}.csv"))
    out.sort(key=lambda r: r.get("trade_date", ""))
    return out
