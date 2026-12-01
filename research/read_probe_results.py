#!/usr/bin/env python3
"""读 gate + probe-b 产物，汇总判决。"""
import json
from pathlib import Path

def read_json(path):
    p = Path(path)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))

def main():
    # Gate
    gate = read_json("/opt/aqsp-runner/gate-20261201/honest_gate.json")
    if gate:
        print("=== Gate 结果 ===")
        overall = gate.get("overall", {})
        print(f"总收益: {overall.get('total_return', 'N/A')}")
        print(f"年化: {overall.get('annual_return', 'N/A')}")
        print(f"Sharpe: {overall.get('sharpe', 'N/A')}")
        print(f"胜率: {overall.get('win_rate', 'N/A')}")
        print(f"笔数: {overall.get('trade_count', 'N/A')}")
        print(f"DSR: {gate.get('deflated_sharpe', 'N/A')}")
        print(f"PBO: {gate.get('pbo', 'N/A')}")
        print(f"毛: {overall.get('gross_return', 'N/A')}")
        print(f"净: {overall.get('net_return', 'N/A')}")
        print(f"成本: {overall.get('cost_total', 'N/A')}")
        print(f"regime 来源: {gate.get('regime_source_counts', 'N/A')}")
    else:
        print("Gate 产物尚未生成")

    # Probe-b
    # probe-b 产物在 probe.log 里（纯文本），不在 JSON
    probe_log = Path("/opt/aqsp-runner/probe-20261201-b/probe.log")
    if probe_log.exists():
        print("\n=== Probe-b 结果 ===")
        text = probe_log.read_text(encoding="utf-8")
        # 提取结果表
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if "臂" in line and ("总收益" in line or "Sharpe" in line or "毛" in line):
                # 打印表头后的几行
                for j in range(i, min(i + 5, len(lines))):
                    print(lines[j])
                print()
            if "过滤器效应" in line:
                print(line)
    else:
        print("Probe-b 产物尚未生成")

if __name__ == "__main__":
    main()
