"""推送健康状态只读桥接的契约测试（#662）。

重点不是「能读出数字」，而是**该说不知道的时候必须说不知道**：

- 文件缺失 / 损坏 / 没有日期 ⇒ `available=False`，计数一律 `None`。
  **绝不能返回 0** —— 0 会被读成「今天跑了但一次没推」，是另一个结论。
- 文件是昨天的 ⇒ `available=True` 但 `is_today=False` + 原因带日期。
  昨天的 5 次成功不是今天的证据。
- `ok_count=0` 是合法值，必须原样带出，不能和「缺数」混成一个 `None`。
"""
from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import paper_arena_bridge as pb  # noqa: E402
import push_health_bridge as ph  # noqa: E402
from aqsp.core.time import now_shanghai  # noqa: E402


def _today() -> str:
    return now_shanghai().strftime("%Y-%m-%d")


def _days_ago(days: int) -> str:
    return (now_shanghai() - timedelta(days=days)).strftime("%Y-%m-%d")


def _write(path: Path, payload: dict | str) -> None:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


@pytest.fixture()
def health_path(tmp_path, monkeypatch) -> Path:
    target = tmp_path / "push_health.json"
    monkeypatch.setenv("AQSP_PUSH_HEALTH", str(target))
    return target


def _good(**over) -> dict:
    base = {
        "date": _today(),
        "ok_count": 5,
        "fail_count": 0,
        "skip_count": 7,
        "skip_reasons": {"no_signal": 7},
        "last_attempt": f"{_today()} 14:33:44",
        "last_ok": f"{_today()} 09:41:02",
        "last_skip": f"{_today()} 14:33:44",
        "last_skip_reason": "本轮无新触板、也无新模式信号",
        "last_error": "",
    }
    base.update(over)
    return base


# --- 三态之一：取数失败（缺失 / 损坏 / 结构非法）------------------------------


def test_missing_file_is_unavailable_not_zero(health_path) -> None:
    """🔴 文件不存在 ⇒ available=False 且计数为 None。

    这是本模块存在的第一理由：`ok_count: 0` 会被前端画成「今天 0 次推送」，
    而真相是「我们不知道今天推没推」。两者对用户的含义完全相反。
    """
    out = ph.payload()
    assert out["available"] is False
    assert "未回流" in out["reason"]
    assert out["ok_count"] is None
    assert out["fail_count"] is None
    assert out["skip_count"] is None
    assert out["skip_reasons"] == []


def test_corrupt_json_is_unavailable(health_path) -> None:
    _write(health_path, "{not json")
    out = ph.payload()
    assert out["available"] is False
    assert "解析" in out["reason"]
    assert out["ok_count"] is None


def test_non_object_top_level_is_unavailable(health_path) -> None:
    _write(health_path, "[1, 2, 3]")
    out = ph.payload()
    assert out["available"] is False
    assert "结构非法" in out["reason"]


def test_missing_date_is_unavailable(health_path) -> None:
    """没有 date 就无法判断数字属于哪一天 —— 当今日结论用就是纯猜测。"""
    payload = _good()
    payload.pop("date")
    _write(health_path, payload)
    out = ph.payload()
    assert out["available"] is False
    assert "date" in out["reason"]


def test_all_counts_missing_is_unavailable(health_path) -> None:
    _write(health_path, {"date": _today(), "last_skip_reason": "无信号"})
    out = ph.payload()
    assert out["available"] is False
    assert "计数" in out["reason"]


# --- 三态之二：有数据（今日）-------------------------------------------------


def test_today_payload_passes_through(health_path) -> None:
    _write(health_path, _good())
    out = ph.payload()
    assert out["available"] is True
    assert out["reason"] == ""
    assert out["is_today"] is True
    assert out["date"] == _today()
    assert (out["ok_count"], out["fail_count"], out["skip_count"]) == (5, 0, 7)
    assert out["skip_reasons"] == [{"code": "no_signal", "count": 7}]
    assert out["last_skip_reason"] == "本轮无新触板、也无新模式信号"
    assert out["generated_at"] is not None


def test_zero_ok_count_is_preserved_as_zero(health_path) -> None:
    """0 次成功是**有数据的结论**，不是缺数 —— 必须原样带出。"""
    _write(health_path, _good(ok_count=0, skip_count=12))
    out = ph.payload()
    assert out["available"] is True
    assert out["ok_count"] == 0
    assert out["skip_count"] == 12


def test_skip_reasons_sorted_and_unknown_codes_kept(health_path) -> None:
    """按次数降序；未知码原样透传（后端新增原因时界面不能把它算漏）。"""
    _write(health_path, _good(skip_reasons={
        "no_signal": 2, "no_pushable": 9, "brand_new_reason": 4,
    }))
    out = ph.payload()
    assert [r["code"] for r in out["skip_reasons"]] == [
        "no_pushable", "brand_new_reason", "no_signal",
    ]


def test_invalid_skip_reason_entries_are_dropped(health_path) -> None:
    _write(health_path, _good(skip_reasons={"no_signal": 3, "": 1, "bad": "x", "neg": -2}))
    out = ph.payload()
    assert out["skip_reasons"] == [{"code": "no_signal", "count": 3}]


def test_bool_and_negative_counts_are_treated_as_missing(health_path) -> None:
    """`True` 不是 1、`-3` 不是计数 —— 非法值按缺数处理，不猜。"""
    _write(health_path, _good(ok_count=True, fail_count=-3, skip_count=4))
    out = ph.payload()
    assert out["ok_count"] is None
    assert out["fail_count"] is None
    assert out["skip_count"] == 4


# --- 三态之二点五：文件是旧的（有数据，但不是今日）-------------------------


def test_yesterday_file_is_not_reported_as_today(health_path) -> None:
    """🔴 昨天的 5 次成功不是今天的证据：is_today=False + 原因里带日期。"""
    old = _days_ago(1)
    _write(health_path, _good(date=old))
    out = ph.payload()
    assert out["available"] is True, "文件本身可读，不该判成缺失"
    assert out["is_today"] is False
    assert old in out["reason"]
    assert "今日状态未知" in out["reason"]
    assert out["ok_count"] == 5, "旧数字仍要带出（标明日期），不能抹成 None"


# --- 路径解析：写读必须同源（#684 的翻版）------------------------------------


def test_default_path_follows_runtime_data_root(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("AQSP_PUSH_HEALTH", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_DATA_ROOT", str(tmp_path))
    assert ph._path() == tmp_path / "push_health.json", "不能拼成 $ROOT/data/data/..."

    _write(tmp_path / "push_health.json", _good())
    assert ph.payload()["available"] is True


def test_path_root_matches_paper_arena_bridge(tmp_path, monkeypatch) -> None:
    """两份产物由同一台 runner 回流、落在同一个根：解析规则必须一致。

    两边各写一份 `_path()`（没有共享 helper），这条测试就是防它们漂移的钉子。
    """
    monkeypatch.delenv("AQSP_PUSH_HEALTH", raising=False)
    monkeypatch.delenv("AQSP_PAPER_ARENA", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_DATA_ROOT", str(tmp_path))
    assert ph._path().parent == pb._path().parent


def test_absolute_override_wins(tmp_path, monkeypatch) -> None:
    explicit = tmp_path / "elsewhere" / "health.json"
    monkeypatch.setenv("AQSP_PUSH_HEALTH", str(explicit))
    monkeypatch.setenv("AQSP_RUNTIME_DATA_ROOT", str(tmp_path / "root"))
    assert ph._path() == explicit


def test_no_runtime_data_root_falls_back_to_project_root(monkeypatch) -> None:
    monkeypatch.delenv("AQSP_PUSH_HEALTH", raising=False)
    monkeypatch.delenv("AQSP_RUNTIME_DATA_ROOT", raising=False)
    assert ph._path() == ph._PROJECT_ROOT / "data" / "push_health.json"


def test_relative_runtime_data_root_is_ignored(monkeypatch) -> None:
    monkeypatch.delenv("AQSP_PUSH_HEALTH", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_DATA_ROOT", "data")
    assert ph._path() == ph._PROJECT_ROOT / "data" / "push_health.json"
