# AQSP 项目现状

2026-12-24 核对。下表记录运行版本和验收缺口。历史排查过程移至[故障与修复记录](archive/process/state-through-20261210.md)。

## 1. 定位与硬红线

- **local-first A 股量化「选股研究工作台」**：产出候选股、证据链、风险提示、Portfolio Manager 裁决、复盘与通知，供人决策。**不是交易机器人，不接券商下单。**
- 红线（`docs/CONSTITUTION.md` / `docs/architecture.md` §1.2/§5/§8）：
  - 不下单、不接券商、不引入交易执行；
  - **LLM 只作通知附件，不参与选股打分，不进 `ledger` 权重学习**；
  - 不写未来数据（无 `shift(-N)`、无中心化 rolling、无全期归一化）；回测走不复权 + PIT 复权因子；
  - 策略阈值走 `config/thresholds.yaml`，禁止字面量魔法数。

## 2. 权威边界文档（改代码前必读）

| 文件 | 作用 |
|---|---|
| `docs/CONSTITUTION.md` | 项目宪法（最高准则，16 条不可让步条款） |
| `docs/architecture.md` | 架构、边界、模块契约、PR 顺序 |
| `AGENTS.md` | 编码硬约束（类型/测试/浏览器调试边界等） |
| `docs/agent-operating-boundaries.md` | 本地 / GitHub / 服务器 / 公网四层职责边界 |

## 3. 运行位置

| 位置 | 职责 | 本次核验 |
|---|---|---|
| 本地 | 开发、测试、构建 | 未合并分支和主线分开核对 |
| GitHub | 代码、测试、文档 | 整理前 main 为 `ed801bd2` |
| 在线服务 | React 5899、FastAPI 8900、公网反向代理 | 两个服务均从发布目录运行，当前 `dfc341b2`，回滚 `8d8f5153` |
| 数据与计算 | 日线更新、研究计算、产物回流 | 当前 `dfc341b2`，回滚 `fc54fea7` |

核对服务工作目录和对应的 current 链接。普通工作树的 HEAD、其他目录下的同名链接都不能证明线上版本。数据机有自己的日更新任务，不能用旧的只读副本假设覆盖行情库。

## 4. 数据面（`src/aqsp/data/`）

- **行情多源**：`source_factory` = mootdx / 腾讯 / 新浪 / akshare / baostock / efinance / sqlite_db / tdx_vipdoc。
  12 月初排障时 baostock 不可用，腾讯历史行情入口也曾失败。回退实现与当日快照补数限制见[历史记录](archive/process/state-through-20261210.md)。当前可用性以每轮实际取数结果为准。
- **事件 / 风险面**（已实现取数 + 测试 + `scripts/fetch_*.py`）：
  - `longhubang.py` 龙虎榜 · `lockup.py` 限售解禁 · `cls_news.py` 财联社快讯 · `concept_board.py` 东财 slist 概念板块 · `dividend_plan.py` 分红送转 · `earnings_forecast.py` 业绩预告 · `suspend_resume.py` 停复牌。
  - **消费方**：`aqsp.features.event_calendar.EventCalendar.from_cache()` **只读** `$AQSP_RUNTIME_DATA_ROOT/pit_cache/*.csv`（`lockup.csv` / `longhubang.csv`，与各 Source 的 `_default_cache_path()` 同规则，不联网）；`strategies/event_driven.py` 经它取真实事件（默认 `enabled=False`）。
  - **调度（已接线）**：`scripts/preload_event_data.sh` 逐源预加载（best-effort）→ `bt_task.sh event-data` → 由 `install_server_cron.sh` 登记为**工作日 08:20 盘前**（`AQSP_ENABLE_EVENT_DATA_CRON`，`check_scheduler.py` 已纳入 `SCHEDULED_ACTIONS`）。
- **资讯雷达**：`backend/newsradar.py`（12 赛道 / 108 源 RSS）。
- **PIT / 复权**：`industry_pit.py`、`macro_pit.py`、`pit_financial.py`、`pit_policy.py`、`adjust.py`。
- **个股深度 API**（后端 `backend/app.py` + `astock.py`）：`/api/dragon-tiger`、`/api/lockup`、`/api/margin`、`/api/block-trade`、`/api/holders`、`/api/dividend`、`/api/fund-flow`、`/api/blocks`、`/api/hot-concepts`、`/api/investor-qa`。
  - 其中 `/api/dragon-tiger`、`/api/lockup` 与 `src/aqsp/data/longhubang.py`、`lockup.py` 是**同一东财接口的两套实现**（`RPT_DAILYBILLBOARD_DETAILSNEW` / `RPT_LIFT_STAGE`）；`astock.py` 刻意不与 aqsp 解耦，**东财改列名时两侧需同步**。

## 5. LLM / 研报 / 复盘能力（`src/aqsp/briefing/` + `backend/chat.py`）

| 能力 | 实现 |
|---|---|
| 多 Agent 讨论/辩论 | `agent_roles.py`（**9 个 A 股角色**）+ `debate.py` + `debate_tracker.py` + `conclusion.py` |
| 简报 / 研报生成与渲染 | `generator.py` + `schema.py` + `templates/`（`renderer.py` 仅测试引用，生产未接） |
| 收盘复盘 | `closing_review.py`（`aqsp closing-review`） |
| 研究引擎 / 报告 | `research_engine.py` + `report.py` |
| AI 对话（合规） | `backend/chat.py` `/api/chat`（五维投研框架，system prompt 强制中立：不荐股/不预测/不给时机） |
| 前端呈现 | `components/aqsp/sections/DiscussionSection.tsx`（多 Agent 委员会结论 + 可展开过程）、`CandidateSection`（讨论复核列 / 研究链） |

🔴 以上全部 **advisory-only**，不回流打分/权重。

## 6. 前端 IA（`frontend/src/lib/ia.ts`）

- 主区：**今日研究** / **市场环境** / **资讯雷达** / **策略实验室** / **结论归档** / **选股绩效**
- 我的：**自选** / **持仓** / **笔记** / **研报**

## 7. 当前进行中

- **日更与告警**。#737、#738、#739 已进主线，两台机器的当前发布版本均未包含这些提交。数据机 12 月 23 日日更日志报告 5148 行，不能据此认定新版回退和告警已生效。发布后分别验收自然日更、失败告警和恢复。
- **变体刷新 #693**。#735 已发布。预算和截止日修复在独立分支 `fix/variant-refresh-runtime-budget`（`bb25b975`）。先核对接续 PR，再验证分段完成、最新交易日和首页快照一致。
- **发布校验 #714**。核对生产实际调用的部署脚本能否拒绝版本不符的制品。服务健康检查无法证明这一点。
- **策略边界**。T3 双窗口验证未通过。保留人工决策、数据过期阻断、T+1 和不可成交隔离。

### 7.1 策略启用决策：`event_driven`（事件驱动）— 暂不启用

- **现状**：能力已完整 —— `strategies/event_driven.py` + `features/event_calendar.py`，事件数据由 `bt_task.sh event-data` 盘前刷入 `$AQSP_RUNTIME_DATA_ROOT/pit_cache/`（PR #183/#184/#185/#186，2026-09-23）。但 `StrategyConfig(enabled=False)`，且**不在 `config/strategy_sources.yaml` 策略来源清单**。
- **决策（2026-09-23）：暂不启用，保持 `enabled=False`。**
  - 依据：宪法红线（`strategies/__init__.py:69`、`event_driven.py:146` 均注明）——**未经 walk-forward 双门验证不上线**。T3 双窗口门禁验证已于 2026-09-24 结案（**不成立**，见历史记录 §7），该路线关闭。
  - 事件面已通过 `GET /api/events` + 个股研究页「事件面」区块（PR #187）向用户展示；**数据有价值 ≠ 打分已验证**。
- **启用前置条件（全部满足后才开，缺一不可）**：
  1. 换一个因子族候选并通过双窗口门禁且结果可复核（原 T3 方案 A 已判否）；
  2. 加入 `config/strategy_sources.yaml` 策略来源清单；
  3. 若需独立阈值/权重段，按 AGENTS §3.5 更新 `thresholds.yaml` 并附验证报告、升 `version`；
  4. `StrategyConfig(enabled=True)` 由单独 PR 提交并附依据。

## 8. 数据单位及历史问题

**金额 / 比率单位契约（`#652`/`#653` 的根因台账，改动前先查这张表）**

🔴 单位是契约的一部分：跨层共用同一个 `formatYi` / `formatSignedPct` 时，
**谁的单位错了都不报错、不崩、不进日志**，只安静给出一个像真的错数。

| 数据源 / 字段 | 源里的单位 | 内部/出口 | 备注 |
|---|---|---|---|
| 同花顺行业资金流：流入/流出/净额 | **亿元** | 出口换**元**（`_YI_TO_YUAN`） | 实测农产品加工 `-4.71`、养殖业 `-2.77` |
| 东财 bkzj `f62`（主力净额） | **元** | `ConceptBoardItem` 存**万元**（÷1e4）；`info_stream` 出口再 ×1e4 回元 | 收评 `board_fund` 段按万元读同一份 CSV |
| 东财 bkzj `f3` / `f184` | ×100 | ÷100 → 百分数 | |
| 东财 clist `f6`（成交额）/ `f20`（总市值）/ `f21`（流通市值） | **元** | 元 | 直接喂 `formatYi` |
| 东财 push2ex `amount` / `ltsz` | **元** | 元 | 实测 723435472（7.23 亿）/ 7132689321（71.3 亿） |
| 东财 datacenter 龙虎榜净额 | **元** | ÷1e4 存**万元** | |
| `market_risk` 的 `trend_20`/`trend_60`/`breadth`/`drawdown_252` | **比率**（0~1） | 比率 | 走 `formatSignedRatio`，不是百分数 |
| 涨停四池 `seal_rate`/`break_rate`/`promotion_rate` | **比率**（0~1） | 比率 | 走 `formatRate` |
| `SectorFlow.net`（接口契约） | **元** | 元 | `api.ts` 注释即契约；前端 `formatYi` / `÷1e8` 都按元 |

⚠️ 写测试夹具时**量级必须真实**：`净额: 100.0`（=100 亿写成 100）、`"1.25e8"`（=1.25 亿亿）
这类夹具会让「单位错了」在测试里完全看不出来（`#652` 顺手修了两处）。

旧路径、断链、数据缺失和展示问题按编号查[历史记录](archive/process/state-through-20261210.md)。复查时以当前调用链和可复现用例为准。

## 9. 给后续 agent 的两条硬规则

1. **吸收任何外部仓库前**，先读 `docs/research/repo_radar.md` + 对应 `*_absorption_*.md`，并核查 AQSP 是否**已实现**该能力（技能 `aqsp-external-repo-intake`）。
2. **别新建重复的阶段文档**；更新本文或对应 Active 文档。历史材料下沉 `docs/archive/`。
