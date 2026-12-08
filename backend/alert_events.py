"""P0-2 alert_event 数据层 —— 该卖提醒收件箱（站内红点数据源）+ 去重。

合规（与 portfolio.py 同款）：提醒是用户持仓触发的本地事件，存
``~/.vibe-research`` 下按租户隔离，**不进仓库、不上传**。

存储位置：``~/.vibe-research/alert_events.json``（local 租户）或
``~/.vibe-research/users/<tid>/alert_events.json``（其它租户），可用
``VR_DATA_DIR`` 覆盖根目录（与 portfolio.py 共用同一约定，测试同一
conftest 重定向即可隔离）。

alert_event schema（PRD 7.2 新增 2）：
    id, level, symbol, position_id(nullable),
    trigger_at(price), threshold_at(price),
    basis_json{rule, actual, evidence},
    status(OPEN|HANDLED|IGNORED|EXPIRED),
    handled_at, handled_note,
    ignore_streak(int), freq_mode, frequency_note, created_at, updated_at

去重键：持仓唯一 ID + 规则 ID + 显式设置/成本版本；兼容旧事件的代码/级别/位价键。
同一持续条件只更新证据，按 once/daily/always 控制外发，不复活已处置条件。

外发不在此层：见 ``app.py`` /api/live-risk/check（调 notification_runtime
的现成去重状态机 + notifier 10 通道），本层只管站内事件簿。
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Sequence
from uuid import uuid4

from aqsp.core.time import now_shanghai
from aqsp.utils.jsonl_io import advisory_lock

import tenant as _tenant

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.environ.get("VR_DATA_DIR") or os.path.join(
    os.path.expanduser("~"), ".vibe-research"
)
# 可重入锁：公共方法（upsert/list/transition）持锁后会再调内部 _load/_save
# （它们各自也 with _LOCK）。用 threading.Lock 会在同线程嵌套时自我死锁
# （live_risk_check 端点实测卡死）。RLock 放行同线程重入、跨线程仍排他。
_LOCK = threading.RLock()

#: PRD 7.2 合法状态机：OPEN 只能到 HANDLED / IGNORED / EXPIRED（终态）
_VALID_TRANSITIONS = {
    "OPEN": {"HANDLED", "IGNORED", "EXPIRED"},
}


def _tenant_dir() -> str:
    tid = _tenant.current_tenant.get()
    if tid == "local":
        return CACHE_DIR
    return os.path.join(CACHE_DIR, "users", tid)


def _file() -> str:
    return os.path.join(_tenant_dir(), "alert_events.json")


def _now_iso() -> str:
    return now_shanghai().isoformat(timespec="seconds")


def _read_doc() -> tuple[list[dict], bool]:
    """读整份事件簿文档；返回 ``(events, damaged)``。

    ``damaged=True`` 表示文件在但**读不出来**（半截 JSON / 权限 / 不是对象）。
    调用方必须据此区分「确实没有事件」与「簿读不了」——把后者当空簿整份重写，
    会把 ``last_checked_at`` / ``last_check`` 一起抹成 ``null``，前端就把
    「检查状态未知」读成「从未检查」（与 #716 / M28 / M30 / M31 / M32 / M33 同构）。

    🔴 为什么 ``damaged`` 而不是直接返回空：``_load()`` 的历史行为是「损坏 ⇒ 另存
    ``.corrupt`` 再返回空」，那是为了不把半截 JSON 当空簿**覆盖**旧数据；但那个保护
    只挡住了「读到什么」，没挡住「随后用空簿整份重写」。这里把「读不出来」这件事
    显式交给写入方，由它决定要不要写。
    """
    path = _file()
    if not os.path.exists(path):
        return [], False
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        # ValueError 覆盖 JSONDecodeError 与 UnicodeDecodeError（后者是 ValueError 子类，
        # 不是 JSONDecodeError —— 只捕 JSONDecodeError 会漏掉非法编码的簿）。
        return [], True
    if not isinstance(data, dict):
        return [], True
    events = data.get("events")
    return (events if isinstance(events, list) else []), False


def _load() -> list[dict]:
    """读事件簿；文件缺失/损坏 ⇒ 空簿（不静默吞掉旧数据——损坏时另存 .corrupt）。

    🔴 损坏时**不改名**：`.corrupt` 存档改由 `_save()` 在真正重写前做。原因是
    `GET /api/alerts` 先调 `list_events()`（→ `_load()`）再问 `check_state_damaged()`，
    如果 `_load()` 当场把文件挪走，后一次读就变成「文件不存在」= 「从未检查」，
    「簿坏了」这个事实在同一个请求里就丢了（M34 端点测试实测踩到）。
    保留原文件不动，损坏态才能被同一请求内的后续读取看见。
    """
    with _LOCK:
        events, _damaged = _read_doc()
        return events


def _save(events: list[dict]) -> None:
    """原子写（tmp + os.replace），与 portfolio.py 同款——并发读不撞半截 JSON。

    ``last_checked_at`` / ``last_check`` 从磁盘**原样保留**。但如果磁盘上那份读不出来，
    回读会得到 ``None``，写回去就把「检查状态」抹成「从未检查」——所以这里先判
    ``damaged``：损坏时**保留原文件的 ``last_checked_at`` / ``last_check`` 字段**（能
    解析出多少算多少），并在 ``check_state_damaged`` 上留痕，让前端能说「检查状态未知」
    而不是「尚未检查」。
    """
    with _LOCK:
        os.makedirs(_tenant_dir(), exist_ok=True)
        path = _file()
        tmp = path + ".tmp"
        _events_on_disk, damaged = _read_doc()
        checked_at = last_checked_at()
        check_summary = last_check()
        doc: dict = {
            "version": 1,
            "updated": _now_iso(),
            "events": events,
            "last_checked_at": checked_at,
            "last_check": check_summary,
        }
        if damaged:
            # 读不出来 ⇒ 上面两个值是 None，不能当成事实写回去。
            # 明确标记「这份簿的检查状态不可信」，而不是留一个会被读成「从未检查」的 null。
            doc["check_state_damaged"] = True
            # 重写前把坏档另存现场（原先由 `_load()` 做，但它会让同请求内的后续读取
            # 看不到损坏态，见 `_load()` docstring）。只在真正要覆盖时存档，且不覆盖旧存档。
            corrupt = path + ".corrupt"
            if not os.path.exists(corrupt):
                try:
                    os.replace(path, corrupt)
                except OSError:
                    pass
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def _dedup_key(event: dict) -> str:
    if event.get("rule_id"):
        return f"{event['rule_id']}|{event.get('position_id') or ''}|{event.get('rule_revision', 0)}"
    return f"{event.get('symbol')}|{event.get('level')}|{round(float(event.get('threshold_at') or 0), 2)}"


def upsert_from_reminders(
    reminders: list[dict],
    *,
    checked_symbols: set[str] | None = None,
    checked_rules: set[str] | None = None,
    active_symbols: set[str] | None = None,
) -> list[dict]:
    """把 ``live_risk.SellReminder.to_dict()`` 列表落进事件簿（去重、更新位价）。

    同一持仓/规则 OPEN 仅更新价格与证据；终态保持到条件确实解除再触发。
    daily 可跨日重开，always 持续发送但不会把已处置的同一持续条件立即复活。

    Returns: 本次新增（或重新 OPEN）的事件列表。
    """
    with _LOCK, advisory_lock(_file()):
        return _upsert_reminders_locked(
            reminders, checked_symbols=checked_symbols,
            checked_rules=checked_rules, active_symbols=active_symbols,
        )


def _upsert_reminders_locked(
    reminders: list[dict], *, checked_symbols: set[str] | None = None,
    checked_rules: set[str] | None = None, active_symbols: set[str] | None = None,
) -> list[dict]:
    """Apply a check while the caller owns both alert locks."""
    new_events: list[dict] = []
    events = _load()
    by_key = {_dedup_key(e): e for e in events}
    current_keys: set[str] = set()
    stamp = _now_iso()
    for rem in reminders:
        symbol = str(rem.get("symbol") or "")
        if not symbol:
            continue
        key = _dedup_key(
            {
                "symbol": symbol,
                "level": rem.get("level"),
                "threshold_at": rem.get("threshold_price"),
                "rule_id": rem.get("rule_id"),
                "position_id": rem.get("position_id"),
                "rule_revision": rem.get("rule_revision", 0),
            }
        )
        current_keys.add(key)
        existing = by_key.get(key)
        mode = rem.get("freq_mode", "once")
        same_day = bool(
            existing
            and str(
                existing.get("last_emitted_at") or existing.get("created_at", "")
            )[:10]
            == stamp[:10]
        )
        continuous = bool(existing and existing.get("condition_active", True))
        if (
            existing
            and existing.get("status") != "OPEN"
            and continuous
            and (mode != "daily" or same_day)
        ):
            existing["updated_at"] = stamp
            continue
        base = {
            "id": uuid4().hex,
            "level": rem.get("level"),
            "symbol": symbol,
            "position_id": rem.get("position_id") or None,
            "trigger_at": rem.get("current_price"),
            "threshold_at": rem.get("threshold_price"),
            "pnl_pct": rem.get("pnl_pct"),
            "position_context": rem.get("position_context"),
            "sellable_now": rem.get("sellable_now"),
            "action_hint": rem.get("action_hint"),
            "t1_note": rem.get("t1_note", ""),
            "basis_json": rem.get("basis_json") or {},
            "status": "OPEN",
            "handled_at": None,
            "handled_note": "",
            "ignore_streak": 0,
            "created_at": stamp,
            "rule_id": rem.get("rule_id", ""),
            "rule_revision": rem.get("rule_revision", 0),
            "freq_mode": mode,
            "condition_active": True,
            "last_notified_at": None,
            "last_emitted_at": stamp,
        }
        # PRD 7.3-4：无依据不入库
        if not base["basis_json"].get("rule") or not base["basis_json"].get(
            "actual"
        ):
            continue
        if existing and existing.get("status") == "OPEN":
            # 同键 OPEN：只刷现价与证据，不新增
            existing["trigger_at"] = base["trigger_at"]
            existing["threshold_at"] = base["threshold_at"]
            existing["pnl_pct"] = base["pnl_pct"]
            existing["position_context"] = base["position_context"]
            existing["sellable_now"] = base["sellable_now"]
            existing["action_hint"] = base["action_hint"]
            existing["t1_note"] = base["t1_note"]
            existing["freq_mode"] = mode
            existing["condition_active"] = True
            existing["basis_json"] = base["basis_json"]
            existing["updated_at"] = _now_iso()
            if mode == "always" or (mode == "daily" and not same_day):
                existing["last_emitted_at"] = stamp
                new_events.append(existing.copy())
            continue
        base["updated_at"] = _now_iso()
        events.append(base)
        by_key[key] = base
        new_events.append(base)
    for event in events:
        if (
            active_symbols is not None
            and event.get("symbol") not in active_symbols
            and event.get("status") == "OPEN"
        ):
            event.update(status="EXPIRED", condition_active=False, updated_at=stamp)
        evaluated = (event.get("rule_id") in (checked_rules or set())) or (
            not event.get("rule_id")
            and event.get("symbol") in (checked_symbols or set())
        )
        if evaluated and _dedup_key(event) not in current_keys:
            event["condition_active"] = False
            if event.get("status") == "OPEN":
                event["status"] = "EXPIRED"
                event["updated_at"] = stamp
    _save(events)
    return new_events


def list_events(status: str | None = None, symbol: str | None = None) -> list[dict]:
    """收件箱数据源：默认按 created_at 倒序；``status`` 过滤（GET /api/alerts 用）。"""
    with _LOCK:
        events = _load()
    # Current plans have one position root; terminal events are only entry paths.
    # Copy the projection rather than writing it back into the event journal.
    import portfolio as pf
    with pf._LOCK:
        roots = pf._load().get("position_reviews", {}) if os.path.isfile(pf._pf_file()) else {}
    for event in events:
        root = roots.get(event.get("position_id"))
        if root is not None:
            event["review_plan"] = root.get("review_plan", {})
            event["position_analysis"] = root.get("comparison")
    if status:
        events = [e for e in events if e.get("status") == status]
    if symbol:
        events = [e for e in events if e.get("symbol") == symbol]
    return sorted(events, key=lambda e: str(e.get("created_at", "")), reverse=True)


def record_review_plan(event_id: str, choice: str, *, expected_position: dict | None = None,
                       expected_revision: str | None = None) -> dict | None:
    """Compatibility entry; never bypass canonical position CAS with event writes."""
    from position_plan_service import save_action_plan
    return save_action_plan(event_id, choice, expected_position=expected_position, expected_revision=expected_revision)


def transition(
    event_id: str,
    action: str,
    note: str = "",
    *,
    before_commit: Callable[[dict, bool], dict | None] | None = None,
) -> dict | None:
    """OPEN → HANDLED / IGNORED（终态）。

    - ``action``: ``handled`` | ``ignored``
    - ``ignored`` 时 ``ignore_streak`` +1（P1-2 灵敏度自适应的数据源）
    - 非 OPEN 状态的操作返回 None（前端据此 409）
    - before_commit(event, recovery) 先持久化规则处置；失败保持 OPEN。
      EXPIRED 只能凭已存在的同动作凭据恢复，不能新计数。
    """
    with _LOCK, advisory_lock(_file()):
        events = _load()
        target = next((e for e in events if e.get("id") == event_id), None)
        if target is None:
            return None
        current = str(target.get("status") or "OPEN")
        if action not in {"handled", "ignored"}:
            raise ValueError("action 必须是 handled 或 ignored")
        dest = "HANDLED" if action == "handled" else "IGNORED"
        recovery = current == "EXPIRED" and before_commit is not None
        if not recovery and (
            current not in _VALID_TRANSITIONS or dest not in _VALID_TRANSITIONS[current]
        ):
            return None
        target["status"] = dest
        target["handled_at"] = _now_iso()
        target["handled_note"] = note or ""
        if dest == "IGNORED":
            target["ignore_streak"] = int(target.get("ignore_streak") or 0) + 1
        else:
            target["ignore_streak"] = 0
        rule = before_commit(target.copy(), recovery) if before_commit else None
        if recovery and rule is None:
            return None
        if rule is not None:
            for key in ("ignore_streak", "freq_mode", "frequency_note"):
                target[key] = rule[key]
        target["updated_at"] = _now_iso()
        _save(events)
        return target


def _read_field(key: str):
    """读文档里的单个顶层字段；**读不出来与字段缺失要能区分**（返回哨兵）。

    ``None`` 在这个模块里的含义是「确实没有检查过」。文件读不出来时若也返回 ``None``，
    「簿坏了」就被读成「从未检查」—— 前端 `AlertInbox` 会印「尚未检查」，用户以为
    系统从没跑过，而真相是事件簿坏了（M34）。所以损坏时返回 `_DAMAGED` 哨兵。
    """
    try:
        with open(_file(), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        # 文件根本不存在 = 从未检查过。这是「确实没有」，不是「不知道」。
        return None
    except (OSError, ValueError):
        return _DAMAGED
    if not isinstance(data, dict):
        return _DAMAGED
    if data.get("check_state_damaged") is True:
        return _DAMAGED
    return data.get(key)


class _Damaged:
    """哨兵：事件簿存在但读不出来，或曾被损坏写入过。"""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return "<check-state-damaged>"

    def __bool__(self) -> bool:
        return False


_DAMAGED = _Damaged()


def check_state_damaged() -> bool:
    """事件簿的「最近检查」状态是否不可信（文件损坏，或被损坏后重写过）。"""
    return _read_field("last_checked_at") is _DAMAGED


def last_checked_at() -> str | None:
    """The last successful evaluation, independent from event creation times."""
    value = _read_field("last_checked_at")
    if value is _DAMAGED:
        return None
    return value if isinstance(value, str) and value else None


def pending_notifications(eligible_rules: set[str] | None = None) -> list[dict]:
    """Read-only checks must not consume the later background delivery allowance."""
    today = _now_iso()[:10]
    with _LOCK, advisory_lock(_file()):
        events = _load()
        pending = [
            e
            for e in events
            if e.get("status") == "OPEN"
            and (e.get("level") != "L1" or e.get("sellable_now"))
            and (
                eligible_rules is None
                or e.get("rule_id") in eligible_rules
                or _dedup_key(e) in eligible_rules
            )
            and e.get("condition_active", True)
            and (
                e.get("freq_mode") == "always"
                or not e.get("last_notified_at")
                or (
                    e.get("freq_mode") == "daily"
                    and str(e["last_notified_at"])[:10] != today
                )
            )
        ]
        for event in pending:
            period = today if event.get("freq_mode") == "daily" else "once"
            if (
                event.get("delivery_period") != period
                or not event.get("delivery_view")
                or event.get("freq_mode") == "always"
            ):
                event["delivery_period"] = period
                event["delivery_view"] = {
                    key: event.get(key)
                    for key in (
                        "symbol",
                        "level",
                        "basis_json",
                        "action_hint",
                        "t1_note",
                        "position_context",
                    )
                }
        _save(events)
        return [event.copy() for event in pending]


def mark_notified(event_id: str) -> None:
    """A delivery allowance is consumed only after a channel confirms success."""
    with _LOCK, advisory_lock(_file()):
        events = _load()
        for event in events:
            if event["id"] == event_id:
                event["last_notified_at"] = _now_iso()
        _save(events)


def mark_notified_many(event_ids: Sequence[str], *, notified_at: str) -> None:
    """Atomically consume a delivered batch at its actual receipt timestamp.

    A recovered old receipt cannot move today's daily allowance backwards or
    consume a newer day. The caller must supply a confirmed delivery timestamp.
    """
    from datetime import datetime

    parsed = datetime.fromisoformat(notified_at)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("送达凭据时间必须包含时区")
    wanted = set(event_ids)
    with _LOCK, advisory_lock(_file()):
        events = _load()
        changed = False
        for event in events:
            if event.get("id") not in wanted:
                continue
            prior = event.get("last_notified_at")
            if prior and datetime.fromisoformat(str(prior)) >= parsed:
                continue
            event["last_notified_at"] = notified_at
            changed = True
        if changed:
            _save(events)


def last_check() -> dict | None:
    """Read persisted rule-level coverage from the last successful request."""
    value = _read_field("last_check")
    if value is _DAMAGED:
        return None
    return value if isinstance(value, dict) else None


def mark_checked(checks: dict | None = None) -> str:
    """Persist successful checks even when no condition triggered."""
    with _LOCK, advisory_lock(_file()):
        events = _load()
        _save(events)
        with open(_file(), encoding="utf-8") as handle:
            data = json.load(handle)
        data["last_checked_at"] = _now_iso()
        data["last_check"] = checks
        tmp = _file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp, _file())
        return data["last_checked_at"]


def close_from_operation(
    code: str, date: str, price: float, shares: float, cost: float,
    operation_id: str | None = None,
) -> dict:
    """Record a global actual sale and reconcile its position alerts server-side.

    The portfolio receipt is committed first. Repeating the same operation repairs
    an interrupted event save without another sale or touching a reentered lot.
    Partial sales keep risk open; full sales handle only the matching position.
    Lock order matches close_from_event (alerts, then portfolio).
    """
    import portfolio as pf

    receipt_id = operation_id or f"manual_sale:{uuid4().hex}"
    with _LOCK, advisory_lock(_file()):
        events = _load()
        portfolio = pf.close_position(code, date, price, shares, cost, receipt_id)
        # The visible portfolio projection may hide old history; idempotency
        # and alert reconciliation must use the durable raw receipt.
        receipt = next(row for row in pf._load().get("closed", []) if row.get("operation_id") == receipt_id)
        position_id = receipt.get("position_id")
        stamp = _now_iso()
        changed = False
        for event in events:
            if event.get("symbol") != code or event.get("status") != "OPEN":
                continue
            legacy_closed = (
                not event.get("position_id")
                and receipt.get("position_closed")
                and not any(holding["code"] == code for holding in portfolio["holdings"])
            )
            if not legacy_closed and (not position_id or event.get("position_id") != position_id):
                continue
            sale = {key: receipt[key] for key in ("operation_id", "date", "price", "shares")}
            if event.get("last_sale") == sale:
                continue
            event.update(last_sale=sale, updated_at=stamp)
            if receipt.get("position_closed"):
                event.update(
                    status="HANDLED", condition_active=False, handled_at=stamp,
                    handled_note=f"已回录全部卖出；本次 {shares:g} 股 @ {price:g}",
                    operation_id=receipt_id,
                )
            changed = True
        if changed:
            _save(events)
        return portfolio


def close_from_event(event_id: str, date: str, price: float, shares: float) -> dict:
    """Recoverable two-file disposition: portfolio persists the idempotency key first."""
    import portfolio as pf

    with _LOCK, advisory_lock(_file()):
        events = _load()
        event = next((e for e in events if e["id"] == event_id), None)
        if event is None:
            raise ValueError("提醒不存在")
        operation_id = f"alert:{event_id}"
        if event["status"] != "OPEN":
            # A monitor may expire the event between the durable sale and a failed
            # event write. The portfolio receipt, not the alert status, proves it
            # is safe to finish that interrupted disposition without another sale.
            # Hidden history remains a durable idempotency receipt.  Reading the
            # visible projection would make an interrupted retry look like a
            # missing sale and could deduct the same fill twice.
            receipt_exists = any(
                closed.get("operation_id") == operation_id
                for closed in pf._load().get("closed", [])
            )
            if not receipt_exists:
                raise ValueError("提醒已处理，不能重复回录")
        portfolio = pf.close_position(
            event["symbol"], date, price, shares, 0, operation_id, require_holding=True,
            expected_position_id=event.get("position_id") or None,
        )
        sale_receipt = next(
            (
                closed
                for closed in pf._load().get("closed", [])
                if closed.get("operation_id") == operation_id
            ),
            None,
        )
        position_closed = bool(sale_receipt and sale_receipt.get("position_closed"))
        stamp = _now_iso()
        for target in events:
            if target["id"] == event_id:
                # A partial sale must leave the triggering condition OPEN.  The
                # position still exists and the next check must be able to keep
                # showing/notify the risk; marking it HANDLED here would make a
                # once-frequency alert disappear until its condition resets.
                target.update(
                    last_sale={
                        "operation_id": operation_id,
                        "date": date,
                        "price": price,
                        "shares": shares,
                    },
                    updated_at=stamp,
                    operation_id=operation_id,
                )
                if position_closed:
                    target.update(
                        status="HANDLED",
                        condition_active=False,
                        handled_at=stamp,
                        handled_note=f"已回录全部卖出 {shares:g} 股 @ {price:g}",
                    )
            elif (
                position_closed
                and target["symbol"] == event["symbol"]
                and target["status"] == "OPEN"
                and (
                    not target.get("position_id")
                    or target.get("position_id") == event.get("position_id")
                )
            ):
                target.update(
                    status="HANDLED",
                    condition_active=False,
                    handled_at=stamp,
                    handled_note=f"已回录全部卖出 {shares:g} 股 @ {price:g}",
                    updated_at=stamp,
                    operation_id=operation_id,
                )
        _save(events)
        return {"event": event, "portfolio": portfolio}


__all__ = ["list_events", "transition", "upsert_from_reminders"]
