"""变体刷新必须走已登记计算节点，不得在在线服务机本地计算。"""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DISPATCH = PROJECT_ROOT / "scripts" / "runner" / "dispatch_variant_refresh.sh"
BT_TASK = PROJECT_ROOT / "scripts" / "maintenance" / "bt_task.sh"


def test_dispatch_variant_refresh_has_runner_identity_and_resource_guard() -> None:
    text = DISPATCH.read_text(encoding="utf-8")

    assert 'RUNNER_NODE_ID="${RUNNER_NODE_ID:-aqsp-runner}"' in text
    assert 'RUNNER_NODE_ID" != "aqsp-runner"' in text
    assert '"$RUNNER_HOST" != "root@38.147.170.174"' in text
    assert "systemd-run --quiet --wait --collect" in text
    assert "CPUQuota=100%" in text
    assert "MemoryMax=3G" in text
    assert "RuntimeMaxSec=900" in text
    assert "AQSP_COMPUTE_NODE_ID=aqsp-runner" in text
    assert "AQSP_VARIANT_DB" in text
    assert "rsync -a" in text


def test_dispatch_variant_refresh_rejects_unbounded_or_missing_dependencies() -> None:
    text = DISPATCH.read_text(encoding="utf-8")

    assert "AQSP_VARIANT_DISPATCH_TIMEOUT_SECONDS" in text
    assert "必须是正整数" in text
    assert "command -v rsync" in text
    assert "command -v timeout" in text
    assert "runner raw SQLite 不存在或为空" in text


def test_bt_task_routes_variant_refresh_to_runner_dispatch() -> None:
    text = BT_TASK.read_text(encoding="utf-8")
    block = text.split("    variant-refresh)", 1)[1].split("    walkforward-gate)", 1)[0]

    assert "dispatch_variant_refresh.sh" in block
    assert "run_synced_task_with_result" not in block
    assert "变体刷新属于离线计算" in block
