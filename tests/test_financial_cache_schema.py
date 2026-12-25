"""financials 表 schema 行为验证。

新证据：同一标的同披露日不同报告期在 financials 相互覆盖
（PK = (symbol, pubDate)，statDate 不在主键中）。

本文件用合成数据验证：
- 新库初始化后 PK = (symbol, pubDate, statDate)
- 旧两列键库迁移后两季保留并校验各自数值
- 同日多季保留（不再覆盖）
- 相同三元组更新幂等
- 同季不同披露日期保留
- 重复初始化安全
- 旧空 statDate 行不丢
- 其他表不变
- 未知结构迁移失败回滚
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from aqsp.data.cache import DataCache


# ── helpers ──────────────────────────────────────────────────────────

def _make_financial_df(
    symbol: str = "600000",
    pub_dates: list[str] | None = None,
    stat_dates: list[str] | None = None,
    roe_values: list[float] | None = None,
) -> pd.DataFrame:
    """构造合成财报 DataFrame。"""
    if pub_dates is None:
        pub_dates = ["2026-04-28"]
    if stat_dates is None:
        stat_dates = ["2026-03-31"]
    if roe_values is None:
        roe_values = [12.5]
    return pd.DataFrame(
        {
            "pubDate": pub_dates,
            "statDate": stat_dates,
            "roeAvg": roe_values,
            "npMargin": [5.0] * len(pub_dates),
            "gpMargin": [20.0] * len(pub_dates),
            "epsTTM": [0.8] * len(pub_dates),
            "totalShare": [10_000_000.0] * len(pub_dates),
        }
    )


def _insert_financial_row(
    conn: sqlite3.Connection,
    symbol: str,
    pub_date: str,
    stat_date: str | None,
    roe_avg: float,
    fetched_at: str,
) -> None:
    """直接 INSERT 一行到 financials 表（绕过 set_financial）。"""
    conn.execute(
        """
        INSERT INTO financials (
            symbol, pubDate, statDate, roeAvg, npMargin, gpMargin,
            epsTTM, totalShare, source, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            symbol,
            pub_date,
            stat_date,
            roe_avg,
            5.0,
            20.0,
            0.8,
            10_000_000.0,
            "test",
            fetched_at,
        ),
    )


def _create_old_pk_db(db_path: Path) -> None:
    """手工建旧两列主键库（PK = symbol, pubDate，模拟旧标准 schema）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE ohlcv (
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume REAL,
                amount REAL,
                suspended INTEGER DEFAULT 0,
                limit_up REAL DEFAULT 0.0,
                limit_down REAL DEFAULT 0.0,
                adj_factor REAL DEFAULT 1.0,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, date)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE adj_factors (
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                adj_factor REAL NOT NULL,
                PRIMARY KEY (symbol, date)
            )
            """
        )
        # 旧库数据：symbol=600000，pubDate=2026-04-28，statDate=2026-03-31（Q1）
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        # 旧库数据：symbol=600000，pubDate=2026-04-30，statDate=2025-12-31（Q2）
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-30",
            "2025-12-31",
            10.0,
            "2026-04-30T10:00:00+08:00",
        )
        # 旧库数据：symbol=000001，pubDate=2026-04-30，statDate=2026-03-31
        _insert_financial_row(
            conn,
            "000001",
            "2026-04-30",
            "2026-03-31",
            8.3,
            "2026-04-30T10:00:00+08:00",
        )
        # 旧库数据：symbol=600519，pubDate=2026-04-25，statDate 为空
        _insert_financial_row(
            conn,
            "600519",
            "2026-04-25",
            None,
            15.0,
            "2026-04-25T10:00:00+08:00",
        )
        # ohlcv 旧数据
        conn.execute(
            "INSERT INTO ohlcv (symbol, date, open, high, low, close, volume, amount) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("600000", "2026-04-20", 10.0, 10.5, 9.9, 10.2, 1000, 10000),
        )
        conn.commit()


# ── tests ────────────────────────────────────────────────────────────


def test_new_db_init_preserves_schema(tmp_path: Path):
    """新库初始化后 financials 表存在且 PK 为 (symbol, pubDate, statDate)。"""
    db_path = tmp_path / "new.db"
    DataCache(db_path=db_path)
    assert db_path.exists()
    with sqlite3.connect(db_path) as conn:
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(financials)").fetchall()
        }
        pk_cols = [
            str(row[1])
            for row in sorted(
                conn.execute("PRAGMA table_info(financials)").fetchall(),
                key=lambda row: int(row[5]),
            )
            if row[5]
        ]
        assert "symbol" in cols
        assert "pubDate" in cols
        assert "statDate" in cols
        assert "roeAvg" in cols
        assert "npMargin" in cols
        assert "gpMargin" in cols
        assert "epsTTM" in cols
        assert "totalShare" in cols
        assert "source" in cols
        assert "fetched_at" in cols
        assert pk_cols == ["symbol", "pubDate", "statDate"], (
            f"PK 应为 (symbol, pubDate, statDate)，实际 {pk_cols}"
        )


def test_old_pk_db_init_preserves_rows(tmp_path: Path):
    """旧两列键库迁移后两季保留并校验各自数值。"""
    db_path = tmp_path / "old_pk.db"
    _create_old_pk_db(db_path)
    # 初始化 DataCache（触发迁移到三列键）
    cache = DataCache(db_path=db_path)
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 2, "同 symbol 不同 pubDate 两行应保留"
    # 按 pubDate 排序校验各自数值
    result = result.sort_values("pubDate").reset_index(drop=True)
    assert result["pubDate"].iloc[0] == "2026-04-28"
    assert result["statDate"].iloc[0] == "2026-03-31"
    assert result["roeAvg"].iloc[0] == 12.5
    assert result["source"].iloc[0] == "test"
    assert result["pubDate"].iloc[1] == "2026-04-30"
    assert result["statDate"].iloc[1] == "2025-12-31"
    assert result["roeAvg"].iloc[1] == 10.0

    result2 = cache.get_financial("000001", max_age_hours=9999)
    assert result2 is not None
    assert len(result2) == 1
    assert result2["pubDate"].iloc[0] == "2026-04-30"
    assert result2["roeAvg"].iloc[0] == 8.3


def test_same_day_multi_quarter_preserved(tmp_path: Path):
    """同日多季保留：同 (symbol, pubDate) 不同 statDate 两行均保留。

    修复后 PK 含 statDate，两季不再覆盖。
    """
    db_path = tmp_path / "multi_quarter.db"
    cache = DataCache(db_path=db_path)
    # 先写 Q1
    df_q1 = _make_financial_df(
        pub_dates=["2026-04-28"],
        stat_dates=["2026-03-31"],
        roe_values=[12.5],
    )
    cache.set_financial("600000", df_q1, source="test")
    # 再写 Q2，同 pubDate 不同 statDate
    df_q2 = _make_financial_df(
        pub_dates=["2026-04-28"],
        stat_dates=["2025-12-31"],
        roe_values=[10.0],
    )
    cache.set_financial("600000", df_q2, source="test")
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 2, "同 pubDate 不同 statDate 应保留 2 行"
    # 校验各自数值
    result = result.sort_values("statDate").reset_index(drop=True)
    assert result["statDate"].iloc[0] == "2025-12-31"
    assert result["roeAvg"].iloc[0] == 10.0
    assert result["statDate"].iloc[1] == "2026-03-31"
    assert result["roeAvg"].iloc[1] == 12.5


def test_same_triple_update_idempotent(tmp_path: Path):
    """相同三元组 (symbol, pubDate, statDate) 更新幂等。"""
    db_path = tmp_path / "idempotent.db"
    cache = DataCache(db_path=db_path)
    df = _make_financial_df(
        pub_dates=["2026-04-28"],
        stat_dates=["2026-03-31"],
        roe_values=[12.5],
    )
    cache.set_financial("600000", df, source="test")
    cache.set_financial("600000", df, source="test")
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 1
    assert result["roeAvg"].iloc[0] == 12.5


def test_same_stat_date_different_pub_date_preserved(tmp_path: Path):
    """同季不同披露日期保留：同 statDate 不同 pubDate 应各占一行。"""
    db_path = tmp_path / "multi_pub.db"
    cache = DataCache(db_path=db_path)
    # 同 statDate，不同 pubDate
    df1 = _make_financial_df(
        pub_dates=["2026-04-28"],
        stat_dates=["2026-03-31"],
        roe_values=[12.5],
    )
    cache.set_financial("600000", df1, source="test")
    df2 = _make_financial_df(
        pub_dates=["2026-04-30"],
        stat_dates=["2026-03-31"],
        roe_values=[11.0],
    )
    cache.set_financial("600000", df2, source="test")
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 2, "同 statDate 不同 pubDate 应保留 2 行"
    pub_dates = sorted(result["pubDate"].tolist())
    assert pub_dates == ["2026-04-28", "2026-04-30"]


def test_repeated_init_safe(tmp_path: Path):
    """重复初始化安全：多次 DataCache 初始化不报错、不丢数据。"""
    db_path = tmp_path / "repeat.db"
    cache1 = DataCache(db_path=db_path)
    df = _make_financial_df(
        pub_dates=["2026-04-28"],
        stat_dates=["2026-03-31"],
        roe_values=[12.5],
    )
    cache1.set_financial("600000", df, source="test")
    # 第二次初始化
    cache2 = DataCache(db_path=db_path)
    result = cache2.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 1
    assert result["roeAvg"].iloc[0] == 12.5
    # 第三次初始化
    cache3 = DataCache(db_path=db_path)
    result3 = cache3.get_financial("600000", max_age_hours=9999)
    assert result3 is not None
    assert len(result3) == 1


def test_migration_idempotent(tmp_path: Path):
    """迁移幂等：旧两列键库迁移后再次初始化不报错、不丢数据。"""
    db_path = tmp_path / "idem.db"
    _create_old_pk_db(db_path)
    # 第一次初始化触发迁移
    cache1 = DataCache(db_path=db_path)
    result1 = cache1.get_financial("600000", max_age_hours=9999)
    assert result1 is not None
    assert len(result1) == 2
    # 第二次初始化（已迁移，应直接返回）
    cache2 = DataCache(db_path=db_path)
    result2 = cache2.get_financial("600000", max_age_hours=9999)
    assert result2 is not None
    assert len(result2) == 2


def test_old_empty_stat_date_preserved(tmp_path: Path):
    """旧空 statDate 行不丢：statDate 为 NULL 的行在初始化后保留。"""
    db_path = tmp_path / "empty_stat.db"
    _create_old_pk_db(db_path)
    cache = DataCache(db_path=db_path)
    result = cache.get_financial("600519", max_age_hours=9999)
    assert result is not None
    assert len(result) == 1
    assert result["pubDate"].iloc[0] == "2026-04-25"
    # statDate 在旧库中是 NULL，set_financial 会转为空字符串
    # 但旧行不会被 set_financial 覆盖，保留原值
    stat_val = result["statDate"].iloc[0]
    assert stat_val is None or str(stat_val).strip() == "", (
        f"空 statDate 应保留为 NULL 或空串，实际 {stat_val!r}"
    )
    assert result["roeAvg"].iloc[0] == 15.0


def test_other_tables_unchanged(tmp_path: Path):
    """初始化不影响其他表：ohlcv / adj_factors 在旧库初始化后数据不变。"""
    db_path = tmp_path / "other_tables.db"
    _create_old_pk_db(db_path)
    # 记录初始化前的 ohlcv 行数
    with sqlite3.connect(db_path) as conn:
        ohlcv_count_before = conn.execute(
            "SELECT COUNT(*) FROM ohlcv"
        ).fetchone()[0]
        adj_count_before = conn.execute(
            "SELECT COUNT(*) FROM adj_factors"
        ).fetchone()[0]
    # 初始化
    DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        ohlcv_count_after = conn.execute(
            "SELECT COUNT(*) FROM ohlcv"
        ).fetchone()[0]
        adj_count_after = conn.execute(
            "SELECT COUNT(*) FROM adj_factors"
        ).fetchone()[0]
    assert ohlcv_count_before == ohlcv_count_after, "ohlcv 行数不应变化"
    assert adj_count_before == adj_count_after, "adj_factors 行数不应变化"
    # 验证 ohlcv 数据完整（旧行缺 provenance 字段，get_ohlcv 返回 None 属预期）
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT close FROM ohlcv WHERE symbol = ? AND date = ?",
            ("600000", "2026-04-20"),
        ).fetchone()
    assert row is not None
    assert row[0] == 10.2


def test_unknown_structure_rollback(tmp_path: Path):
    """未知结构迁移失败回滚：financials 有额外索引时迁移失败，原表不变。"""
    db_path = tmp_path / "rollback.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        # 额外索引 → 迁移应拒绝
        conn.execute(
            "CREATE INDEX idx_financials_symbol ON financials(symbol)"
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    # 初始化应失败（索引无法保留）
    with pytest.raises(RuntimeError, match="index"):
        DataCache(db_path=db_path)
    # 原表不变
    with sqlite3.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM financials"
        ).fetchone()[0]
        pk_cols = [
            str(row[1])
            for row in sorted(
                conn.execute("PRAGMA table_info(financials)").fetchall(),
                key=lambda row: int(row[5]),
            )
            if row[5]
        ]
    assert count == 1, "回滚后原表行数不变"
    assert pk_cols == ["symbol", "pubDate"], "回滚后 PK 不变"


def test_missing_column_rollback(tmp_path: Path):
    """缺列回滚：旧表缺 roeAvg 列时迁移失败，原表不变。"""
    db_path = tmp_path / "missing_col.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        # 直接 INSERT（缺 roeAvg 列）
        conn.execute(
            "INSERT INTO financials (symbol, pubDate, statDate, npMargin, gpMargin, "
            "epsTTM, totalShare, source, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("600000", "2026-04-28", "2026-03-31", 5.0, 20.0, 0.8, 1e7, "test", "2026-04-28T10:00:00+08:00"),
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="columns mismatch"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
    assert count == 1, "缺列时原表行数不变"


def test_view_referencing_rollback(tmp_path: Path):
    """视图引用回滚：financials 被视图引用时迁移失败，原表不变。"""
    db_path = tmp_path / "view.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        conn.execute(
            "CREATE VIEW v_financials AS SELECT symbol, roeAvg FROM financials"
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="view"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
        view_exists = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='view' AND name='v_financials'"
        ).fetchone()[0]
    assert count == 1, "视图引用时原表行数不变"
    assert view_exists == 1, "视图未被删除"


def test_migration_success_preserves_rows(tmp_path: Path):
    """迁移成功保留行：旧两列键库迁移后 2 行保留。"""
    db_path = tmp_path / "fail.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        # 两行同 (symbol, pubDate) 但不同 statDate → 旧 PK 下共存
        # 迁移到三列键后两行 statDate 非空 → 不冲突
        # 但若两行 statDate 都非空且相同 → 三列键下冲突 → INSERT 失败
        conn.execute(
            "INSERT INTO financials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("600000", "2026-04-28", "2026-03-31", 12.5, 5.0, 20.0, 0.8, 1e7, "test", "2026-04-28T10:00:00+08:00"),
        )
        conn.execute(
            "INSERT INTO financials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("600000", "2026-04-30", "2026-03-31", 10.0, 5.0, 20.0, 0.8, 1e7, "test", "2026-04-30T10:00:00+08:00"),
        )
        conn.commit()
    # 迁移应成功（两行 pubDate 不同，三列键不冲突）
    cache = DataCache(db_path=db_path)
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 2


def test_quoted_fk_rollback(tmp_path: Path):
    """引号外键回滚：REFERENCES "financials" 带引号时迁移失败，原表不变。"""
    db_path = tmp_path / "quoted_fk.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE holdings (
                id INTEGER PRIMARY KEY,
                symbol TEXT,
                FOREIGN KEY (symbol) REFERENCES "financials" (symbol)
            )
            """
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="FK"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
    assert count == 1, "引号外键时原表行数不变"


def test_unique_constraint_rollback(tmp_path: Path):
    """UNIQUE 约束回滚：financials 有 UNIQUE(symbol, statDate) 时迁移失败。"""
    db_path = tmp_path / "unique.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate),
                UNIQUE(symbol, statDate)
            )
            """
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="index"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
    assert count == 1, "UNIQUE 约束时原表行数不变"


def test_set_authorizer_rollback(tmp_path: Path, monkeypatch):
    """set_authorizer 只拦截 DROP financials_legacy → 真实回滚 → 原表不变。"""
    db_path = tmp_path / "auth.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-30",
            "2025-12-31",
            10.0,
            "2026-04-30T10:00:00+08:00",
        )
        conn.commit()

    _real_connect = sqlite3.connect
    intercepted = {"dropped_legacy": False}

    def _blocked_connect(*args, **kwargs):
        conn = _real_connect(*args, **kwargs)

        def _auth(action: int, a1, _a2, _db, _src) -> int:
            if action == 11 and a1 == "financials_legacy":  # SQLITE_DROP_TABLE
                intercepted["dropped_legacy"] = True
                return 1  # DENY
            return 0  # OK

        conn.set_authorizer(_auth)
        return conn

    monkeypatch.setattr(sqlite3, "connect", _blocked_connect)

    with pytest.raises(sqlite3.DatabaseError):
        DataCache(db_path=db_path)

    assert intercepted["dropped_legacy"], "authorizer 必须拦截 DROP financials_legacy"

    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
        cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(financials)").fetchall()
        }
        pk = [
            r[1]
            for r in sorted(
                conn.execute("PRAGMA table_info(financials)").fetchall(),
                key=lambda r: int(r[5]),
            )
            if r[5]
        ]
        roe = conn.execute(
            "SELECT roeAvg FROM financials WHERE symbol='600000' AND pubDate='2026-04-28'"
        ).fetchone()[0]
        fetched = conn.execute(
            "SELECT fetched_at FROM financials WHERE symbol='600000' AND pubDate='2026-04-28'"
        ).fetchone()[0]
        legacy = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='financials_legacy'"
        ).fetchone()
    assert count == 2, "回滚后原表行数不变"
    assert "roeAvg" in cols, "回滚后字段不变"
    assert pk == ["symbol", "pubDate"], "回滚后 PK 不变"
    assert roe == 12.5, "回滚后数据不变"
    assert fetched == "2026-04-28T10:00:00+08:00", "回滚后时间戳不变"
    assert legacy is None, "无遗留表"


def test_case_insensitive_fk_rollback(tmp_path: Path):
    """大小写外键回滚：REFERENCES "FINANCIALS" 大写时迁移失败。"""
    db_path = tmp_path / "case_fk.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE holdings (
                id INTEGER PRIMARY KEY,
                symbol TEXT,
                FOREIGN KEY (symbol) REFERENCES "FINANCIALS" (symbol)
            )
            """
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="FK"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
    assert count == 1, "大小写外键时原表行数不变"


def test_cross_table_trigger_rollback(tmp_path: Path):
    """跨表触发器回滚：其他表触发器引用 financials 时迁移失败。"""
    db_path = tmp_path / "cross_trig.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY,
                msg TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TRIGGER trg_audit
            AFTER INSERT ON audit_log
            BEGIN
                INSERT INTO financials (symbol, pubDate, statDate, roeAvg,
                    npMargin, gpMargin, epsTTM, totalShare, source, fetched_at)
                VALUES ('TRIGGER', '2026-01-01', '2026-01-01', 0, 0, 0, 0, 0, 'test', '2026-01-01T00:00:00+08:00');
            END
            """
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="trigger"):
        DataCache(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
    assert count == 1, "跨表触发器时原表行数不变"


def test_unrelated_table_with_spaces(tmp_path: Path):
    """含空格和单引号的无关表不受影响：迁移正常完成。"""
    db_path = tmp_path / "spaces.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE financials (
                symbol TEXT NOT NULL,
                pubDate TEXT NOT NULL,
                statDate TEXT,
                roeAvg REAL,
                npMargin REAL,
                gpMargin REAL,
                epsTTM REAL,
                totalShare REAL,
                source TEXT,
                fetched_at TEXT,
                PRIMARY KEY (symbol, pubDate)
            )
            """
        )
        # 表名含空格和单引号
        conn.execute(
            'CREATE TABLE "other records" (id INTEGER PRIMARY KEY, note TEXT)'
        )
        _insert_financial_row(
            conn,
            "600000",
            "2026-04-28",
            "2026-03-31",
            12.5,
            "2026-04-28T10:00:00+08:00",
        )
        conn.commit()
    # 迁移应成功（无关表不触发语法错误）
    cache = DataCache(db_path=db_path)
    result = cache.get_financial("600000", max_age_hours=9999)
    assert result is not None
    assert len(result) == 1
    # 无关表仍在
    with sqlite3.connect(db_path) as conn:
        exists = conn.execute(
            'SELECT COUNT(*) FROM sqlite_master WHERE type=\'table\' AND name=\'other records\''
        ).fetchone()[0]
    assert exists == 1, "含空格的无关表应保留"
