"""短线推送健康状态只读桥接 —— 把「今天推了什么、为什么没推」暴露给前端。

架构位置
--------
与 `paper_arena_bridge.py`（影子账户）、`performance_bridge.py`（台账绩效）并列：
本模块只负责**推送出口的健康状态**这一份产物，不碰选股、不碰推送、不碰账本。

为什么需要它（#662）
--------------------
`#654` 让推荐类推送只推已过门模式，而当前 6 个模式 **0 个过门** ⇒ 盘中「今日推荐」
会长期静默。静默的原因（非盘中 / 无新信号 / 有成交但都不过门）只有 runner 本地
`push_health.json` 里写着，**面板上什么都没有**。对用户来说，「静默」和「系统挂了」
长得完全一样 —— 这违反本仓验收口径：取数失败 / 确实为空 / 有数据 三态必须可区分。

铁律
----
1. **只读**：只读 runner 回流的 JSON，绝不触发检测、推送或任何计算。
2. **不返 0 冒充**：文件缺失/损坏时 `ok_count` 等一律 `None` + `available=False`，
   **绝不返回 0** —— 0 会被读成「今天系统跑了但一次没推」，那是另一个结论。
3. **跨天不冒充今日**：健康文件带 `date`。日期不是今天就 `is_today=False` 并说明
   「最近一次记录是 X 日，今日状态未知」。昨天的 5 次成功**不是**今天的证据。
4. **计数口径唯一**：数字由 runner 侧 `research/shortline_cloud.py` 写，这里不重算。

产物格式见 `research/shortline_cloud.py` 的 `_load_health` / `_record_health` /
`_record_skip`（`HEALTH_FILE = shortline/push_health.json`）：

    {
      "date": "2026-11-25",
      "ok_count": 5, "fail_count": 0, "skip_count": 7,
      "skip_reasons": {"no_signal": 7},
      "last_attempt": "2026-11-25 14:33:44",
      "last_ok": "2026-11-25 09:41:02",
      "last_skip": "2026-11-25 14:33:44",
      "last_skip_reason": "本轮无新触板、也无新模式信号",
      "last_error": ""
    }
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "v1"
DEFAULT_PATH = "data/push_health.json"

# 与 performance_bridge / paper_arena_bridge 同源：项目根 = backend/ 的上一级。
# 官方部署是 `cd backend && uvicorn app:app`，所以相对路径必须按**项目根**解析，
# 不能按 cwd —— 否则上线后找不到 data/。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 计数三元组：缺任何一个都不该被折成 0。
_COUNT_FIELDS = ("ok_count", "fail_count", "skip_count")


def _path() -> Path:
    """产物路径。解析规则与 `paper_arena_bridge._path` 逐条一致（写读必须同源）。

    🔴 #684 的翻版：回流脚本写 `$AQSP_RUNTIME_DATA_ROOT/data/push_health.json`，
    这里若按 `_PROJECT_ROOT` 解析就会「脚本报成功、页面永远没有」。
    `tests/test_push_health_bridge.py::test_path_root_matches_paper_arena_bridge`
    把两者的根钉在一起。
    """
    raw = os.environ.get("AQSP_PUSH_HEALTH", "").strip() or DEFAULT_PATH
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    runtime_data_root = os.environ.get("AQSP_RUNTIME_DATA_ROOT", "").strip()
    if runtime_data_root:
        base = Path(runtime_data_root).expanduser()
        if base.is_absolute():
            # 与 daily_pipeline._runtime_output_path 同构：`data/` 前缀已经由
            # base 表达，不能拼成 $ROOT/data/data/push_health.json。
            parts = path.parts[1:] if path.parts and path.parts[0] == "data" else path.parts
            return base.joinpath(*parts) if parts else base
    return _PROJECT_ROOT / path


def _today() -> str:
    from aqsp.core.time import now_shanghai

    return now_shanghai().strftime("%Y-%m-%d")


def _int_or_none(value: Any) -> int | None:
    """`0` 是合法值，`None`/`""`/非数字 是缺数 —— 两者绝不可混。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        out = int(value)
    except (TypeError, ValueError):
        return None
    return out if out >= 0 else None


def _text_or_none(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    out = value.strip()
    return out or None


def _unavailable(reason: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "available": False,
        "reason": reason,
        "today": _today(),
        "date": None,
        "is_today": False,
        "ok_count": None,
        "fail_count": None,
        "skip_count": None,
        "skip_reasons": [],
        "last_attempt": None,
        "last_ok": None,
        "last_skip": None,
        "last_skip_reason": None,
        "last_error": None,
        "generated_at": None,
        "age_hours": None,
    }


def _mtime_iso(path: Path) -> str | None:
    """文件写入时刻（带时区）。只用于「这份产物有多旧」，不是业务时间。"""
    try:
        from aqsp.core.time import now_shanghai

        ts = datetime.fromtimestamp(path.stat().st_mtime, tz=now_shanghai().tzinfo)
    except OSError:
        return None
    return ts.isoformat(timespec="seconds")


def _age_hours(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        from aqsp.core.time import now_shanghai

        stamp = datetime.fromisoformat(iso)
    except ValueError:
        return None
    delta = now_shanghai() - stamp
    return round(delta.total_seconds() / 3600.0, 2)


def _skip_reasons(raw: Any) -> list[dict]:
    """`{code: count}` → 按次数降序的列表。

    未知码**原样透传**（与 `display-labels.ts` 的「未知码不吞不猜」同规则）：
    后端新增静默原因时，界面至少不会把它算漏。
    """
    if not isinstance(raw, dict):
        return []
    rows = []
    for code, count in raw.items():
        n = _int_or_none(count)
        if not isinstance(code, str) or not code.strip() or n is None:
            continue
        rows.append({"code": code.strip(), "count": n})
    rows.sort(key=lambda r: (-r["count"], r["code"]))
    return rows


def payload() -> dict:
    """推送健康状态（只读）。缺失/损坏/非今日一律显式说明，绝不折成 0。"""
    path = _path()
    if not path.exists():
        return _unavailable("runner 未回流推送健康文件（缺失不等于今日 0 次推送）")

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _unavailable("回流文件无法解析（JSON 损坏或不可读）")

    if not isinstance(raw, dict):
        return _unavailable("回流文件结构非法（顶层不是对象）")

    date = _text_or_none(raw.get("date"))
    if not date:
        # 没有日期就无法判断这份数字属于哪一天 —— 拿它当今日结论是纯猜测。
        return _unavailable("回流文件缺少 date 字段，无法判断属于哪一天")

    counts = {field: _int_or_none(raw.get(field)) for field in _COUNT_FIELDS}
    if all(value is None for value in counts.values()):
        return _unavailable("回流文件没有任何推送计数（ok/fail/skip 全缺）")

    today = _today()
    is_today = date == today
    reason = ""
    if not is_today:
        # 昨天的成功不是今天的证据；今天可能压根没跑，也可能跑了没回流。
        reason = f"最近一次记录是 {date}，不是今日（{today}）—— 今日状态未知"

    generated_at = _mtime_iso(path)
    return {
        "schema_version": SCHEMA_VERSION,
        "available": True,
        "reason": reason,
        "today": today,
        "date": date,
        "is_today": is_today,
        "ok_count": counts["ok_count"],
        "fail_count": counts["fail_count"],
        "skip_count": counts["skip_count"],
        "skip_reasons": _skip_reasons(raw.get("skip_reasons")),
        "last_attempt": _text_or_none(raw.get("last_attempt")),
        "last_ok": _text_or_none(raw.get("last_ok")),
        "last_skip": _text_or_none(raw.get("last_skip")),
        "last_skip_reason": _text_or_none(raw.get("last_skip_reason")),
        "last_error": _text_or_none(raw.get("last_error")),
        "generated_at": generated_at,
        "age_hours": _age_hours(generated_at),
    }
