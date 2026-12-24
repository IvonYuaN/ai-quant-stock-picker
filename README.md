# AQSP 量化选股研究工作台

本项目是一个 **local-first A 股量化选股工作台**：代码放 GitHub 做版本同步，数据、账本、日志、Dashboard 和密钥留在本地或私有服务器。它不是交易机器人，也不接券商下单接口；它只负责把每天的候选股、证据链、风险提示、Portfolio Manager 裁决、复盘和通知稳定地产出给人决策。

它的目标是：每天基于最新 A 股数据筛选开盘/尾盘候选股，把“选了什么、依据是什么、风险是什么、参考买点/止损/止盈、是否只观察”输出到本地报表、静态面板和通知渠道。系统只负责筛选、复盘、监控和通知，最终下单由人完成。

选股逻辑主要来自公开开源量化项目、A 股常见交易理论和持续的 walk-forward 验证；当前主策略家族包括 RPS 相对强度、放量突破、均线缩量回踩、碗口反弹和低波趋势。日报、通知和面板部分则继续吸收适合本地工作台的产品形态。

当前重点只做 A 股主链。港股、美股、券商交易接口、截图 OCR 等扩展方向已经记录，但在仓主明确确认前不进入开发。

## 项目定位

- 开发环境：本地 Mac，在线服务与数据计算分别部署
- 主数据位置：本地私有数据目录、外部数据源、运行时缓存
- 正式看板：AQSP React + FastAPI；前端监听 `127.0.0.1:5899`，API 监听 `127.0.0.1:8900`
- GitHub 作用：备份代码、保存文档、可选跑 Actions
- 不上传：本地大数据、账本、缓存、私钥、token、运行日志

## 当前运行方式

[项目现状](docs/CURRENT_STATE.md)列出两台机器的运行版本、待验收项和数据单位。在线服务机同时运行 React 和 FastAPI。数据机负责日线更新与研究计算，结果回流在线服务。部署前核对两端实际发布链接和各自的回滚版本。

## 快速使用

```bash
pip install -e ".[dev]"
python -m aqsp.cli screen --symbols 600519,300750 --mode close --limit 20
python -m aqsp.cli screen --pool zz500 --mode close --limit 20
```

如果要在本地启动 AQSP React + FastAPI 看板：

```bash
pip install -e ".[api]"
(cd frontend && npm ci)
bash scripts/start_vibe_research.sh
```

默认地址为 `http://127.0.0.1:5899`。`start_vibe_research.sh` 是兼容历史内部命名的启动脚本，实际启动的是 AQSP FastAPI 与 React 看板；正式服务器使用对应的 systemd target。

定时任务同款命令。本地有 TDX `private_data/tdx` 时，`AQSP_SYMBOLS` 留空会先按最新成交额从全市场预筛 `AQSP_MAX_UNIVERSE` 只，再进入策略评分；显式传 `--symbols` 则只跑指定小池。默认 100 只是为了本地每日定时稳定，手动研究可提高到 300/800/1500：

```bash
pip install -e ".[data]"
aqsp run --mode close --source auto --max-universe 100 --notify
aqsp run --mode close --pool sh300 --notify
```

北向资金、融资融券属于附加观察因子，默认不联网抓取，避免本地定时被外部接口拖慢；需要时加 `--enable-online-factors` 或设置 `AQSP_ENABLE_ONLINE_FACTORS=true`。

使用本地 CSV：

```bash
python -m aqsp.cli screen --csv data/sample_ohlcv.csv --mode close --limit 10
```

生成 Markdown 报告：

```bash
python -m aqsp.cli screen --csv data/sample_ohlcv.csv --mode open --report reports/open.md
```

页面会展示当天候选、消息汇总、多 Agent 讨论和按日期回看。生产域名只反代 AQSP React 与 FastAPI；离线归档产物不作为公网根入口。

验证 Tushare PIT 接口：

```bash
export TUSHARE_TOKEN='...'
python -m aqsp.cli pit --kind trade_calendar --start 2026-06-01 --end 2026-06-10 --json
python -m aqsp.cli pit --kind index_weights --index-code 000300.SH --start 2026-06-01 --end 2026-06-10
python -m aqsp.cli pit --kind disclosure_dates --symbols 600519,300750 --start 2026-04-01 --end 2026-06-30
```

若使用 `walkforward --source baostock` 或 `walkforward --source sqlite_db`，并且本地已配置 `TUSHARE_TOKEN`，系统会自动用披露日覆盖 Baostock 财报公告时点，避免把晚披露财报提前泄漏进回测。
若 `walkforward` 未显式传 `--symbols`，默认沪深300股票池也会优先按回测开始日读取可选 Tushare 指数成分；没有 `TUSHARE_TOKEN` 时才退回仓库内置快照。

## 策略框架

核心不是单一神奇公式，而是多因子打分 + 风控否决：

- 趋势：MA5/10/20/60 多头排列、均线斜率、MACD 状态。
- 动能：20 日相对强度、20 日新高、近 5/10/20 日收益。
- 量价：量比、放量突破、缩量回踩。
- 买点：强趋势回踩、平台突破、底部反转三类入口。
- 风险：过度乖离、破 MA20、流动性不足、连续下跌、尾盘长上影。

`mode=open` 更保守，只用最新完整日线，偏向“次日开盘观察池”；`mode=close` 允许使用最新交易日收盘形态，偏向“尾盘/收盘后备选池”。

## 研究来源与数据层

策略进入主链路前，必须先写入 registry、转成可测试纯函数，并通过样本外 walk-forward 验证。数据层按“本地优先、外部补充”的方式组织：

- 本地优先：TDX / 私有 SQLite / 本地缓存
- 公网补充：AKShare、Sina、Eastmoney、Tencent、可选 Tushare PIT
- 研究吸收：公开开源项目、论文、交易理论、产品形态调研

- 文档索引：`docs/README.md`
- 测试索引：`tests/README.md`
- 数据源清单：`config/data_sources.yaml`
- 策略来源清单：`config/strategy_sources.yaml`
- 本地 registry 输出：`python scripts/collect_research_registry.py`

## 仓库入口

- `docs/README.md`: 当前有效文档入口；阶段性试验和过程记录已经移到 `docs/archive/`
- `tests/README.md`: 测试分层说明，方便定位该跑哪一组回归
- `scripts/README.md`: 脚本边界说明，避免把临时采集工具误接入主链路

## 调度与私有数据

生产调度见[运行边界](docs/agent-operating-boundaries.md)。GitHub 的 `scheduled-screen.yml` 由手动触发。行情库、持仓、账本、报告和密钥留在私有环境。日常检查只读状态，避免重复跑批或发送通知。

## 每日验证与自优化

每次 `aqsp run` 会先验证 `data/predictions.jsonl` 中已经到期的历史预测，再生成今天的新候选并追加到账本。验证指标包括：

- `entry_price`: 信号日之后下一交易日开盘价成交，不使用信号日收盘价假装能买到。
- `return_pct`: 买入参考价到验证日收盘价的收益。
- `fee_bps/slippage_bps`: 默认计入交易成本和滑点。
- `stop_loss/take_profit`: 验证窗口内触发止损/止盈则按触发价退出，否则按持有期最后收盘退出。
- `win`: 收益是否大于 0。
- `excess_return_pct`: 相对基准的超额收益；学习优先按超额收益加权。
- `strategy_weights`: 至少 30 个独立信号日后，按胜率和平均超额收益生成研究观察用权重提案；冷启动期不应用到正式筛选。

GitHub Actions 当前不上传 `data/predictions.jsonl`。如果需要跨运行保留验证账本,优先部署到私有服务器或对象存储,不要把 ledger 提交到 GitHub。

如果服务器需要手机通知，建议把开关拆开配置：

- `AQSP_NOTIFY=true`: 允许发送收盘总览等正常汇总通知
- `AQSP_GATE_NOTIFY=false`: 默认不要单独推“双门未放行”通知

只有在你明确希望收到 gate 阻塞手机通知时，才打开 `AQSP_GATE_NOTIFY=true`。

这个协议避免“事后数据预测”：当天只产生信号，不把当天收盘当作可成交价；下一次运行才用后来真实出现的 K 线验证。

## 风险声明

本项目只做研究和自动化筛选，不构成交易指令或投资建议。A 股数据接口可能变化，实盘前必须做滚动回测、样本外验证、交易成本和滑点评估，并通过 `python3 scripts/check_before_live.py` 的失败关闭检查。

## 开发交接

依次阅读[架构](docs/architecture.md)、[编码约束](AGENTS.md)、[运行边界](docs/agent-operating-boundaries.md)和对应模块规格。按[项目现状](docs/CURRENT_STATE.md)核对待办，测试入口见[测试说明](tests/README.md)。
