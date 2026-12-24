# 监控运行边界（Monitoring Boundary）

> 本文档声明 `aqsp monitor` 的运行边界，防止“CI 绿灯”被误读为“系统健康”。
> 相关代码：`src/aqsp/monitor/checker.py`（`MonitorResult.skipped`）、`src/aqsp/cli.py`（`run_monitor`）。
> 相关配置：`config/monitors.yaml`、` .github/workflows/monitor.yml`。

## 1. 两套运行环境，职责不同

| 环境 | 命令 | data/ 是否持久 | 职责 |
| --- | --- | --- | --- |
| GitHub Actions | `aqsp monitor --allow-skipped` | 否（每次全新 runner） | **冒烟测试**：验证 monitor 命令能跑通、配置合法、不崩溃 |
| 生产服务器 cron | `aqsp monitor --notify` | 是（持久磁盘） | **权威监控**：真正执行业务正确性检查并推送告警 |

二者共用同一份 `config/monitors.yaml`。同一份配置在两种环境下含义不同，是因为
“数据是否存在”这一前提不同，而非配置本身分裂。

## 2. `skipped` ≠ 健康（核心原则）

数据依赖型检查（`data_freshness` / `screening_liveness` / `empty_picks` /
`walkforward_runtime`）在目标文件缺失时，**不会**误报，而是标记 `skipped=True`：

- CI 无持久 data/ → 这些检查被跳过，属预期现象。
- 生产有 data/ → 这些检查真正执行，缺失才会按 `required` 语义处理。

`skipped` 只表示“本次因子据不可用而无法评估”，**绝不等于该项健康**。
因此 `run_monitor` 会显式打印被跳过的数量；当**全部**检查都被跳过（零监控）时，
未加 `--allow-skipped` 会以退出码 2 失败，避免“零监控 = 健康”的假绿。

## 3. `required` 语义

| `required` | 目标文件缺失时的行为 |
| --- | --- |
| `false`（默认） | 标记 `skipped`，不误报（CI/无数据环境预期） |
| `true` | 按真实故障处理（`triggered=True`） |

当前 `config/monitors.yaml` 各项均为 `required: false`，以保证无数据 CI 稳定。
若生产环境希望把“缓存缺失”当作严重故障，可在服务器侧使用覆盖配置并将对应项设为
`required: true`（例如 `stale_data`）。

## 4. 为什么 GitHub Actions 不加 `--notify`

CI 中 `data/` 缺失 → 所有数据依赖型检查被跳过 → 无 `triggered` → 即便加 `--notify`
也不会推送任何内容。因此 CI 加 `--notify` 既无收益又有误推风险（一旦全局配置了
通知渠道）。真实告警推送只在生产服务器 cron（`aqsp monitor --notify`）进行。

## 5. 验收口径

- CI 运行：`skipped` 数量 > 0，打印“N/M 项检查因数据不可用被跳过”，退出码 0（已声明冒烟）。
- 生产运行：检查真正执行；筛选停更 / 0 标的 / 数据滞后 / walk-forward 过期等
  业务故障按 `severity` 触发并推送。
- 反例（必须避免）：CI 上报“✅ 所有监控项正常”却无任何检查真正执行（零监控假绿）。

## 6. 候选条件通知的同轮证据

- 候选监控先批量取得本轮报价，外发前复用这份原始报价并重新核对研究、归属、合同与源时点；不为每条通知再发单票行情请求。报价只作本次校验输入，不写入冻结通知，也不进入通知身份。
- 所有候选通知（包括缺源与需复核）沿用持仓跟进的检查时效预算；过旧、未来、无时区或损坏的检查时点不得外发。新报价或新检查不能给旧冻结消息续期。
- 旧内容校验失败先取消该未发批次；后续较新的有效检查才能替换已取消且未发的内容。已有成功凭据或外发结果不确定时，仍禁止重复发送，既有失败冷却继续生效。
- 到价仅证明报价比较成立，登记方向条件和人工量价前提分别显示；任何通知都不确认买卖、成交或收益。

本地隔离回归覆盖批量取价一次、发送前源过期、检查时间异常、缺源旧失败内容取消/恢复与成功去重；真实外发送达及长期噪音率仍需实际运行证据。


## 7. 定位失败点

| 症状 | 先检查 | 判定 |
|---|---|---|
| 有排期却无产物 | `scripts/monitor/check_cron_failures.py` 与最后一轮起止行 | `ok`、`failing`、`stale`、`missing` 分开。检测器失明为 `unknown`，旧错误不能覆盖新成功 |
| 没有候选 | 来源状态、请求成功率、过滤漏斗、门禁和日期 | 先排除未取到和未覆盖，再判定真正为空 |
| 策略健康下降 | `src/aqsp/monitor/strategy_health.py` 的样本口径、已结算及可成交样本 | 样本不足保留未知。健康降级不得触发自动调参 |
| 首页停更 | 任务状态、回传时间、研究日期、版本和前端请求轮次 | 查明生产端、回流端或展示端的首个分歧 |
| 通知未到 | 触发条件、去重身份、冷却期、渠道响应及回执 | 生成内容、请求成功、实际送达分别记录 |
| 日志与任务状态不符 | 按任务和时区定位最近完整轮次，检查异常退出和日志轮转 | 结构化记录任务、时间、结果、错误类型，禁止写入凭证及原始模型响应 |

定向回归用 `python -m pytest -q tests/test_monitor.py tests/test_monitor_business_checks.py tests/test_source_monitor.py tests/test_strategy_health.py`。线上只读核验方法见[双机运行](two-node-handoff.md)。
