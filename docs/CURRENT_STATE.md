# AQSP 项目现状（Current State）

> **单一事实来源。** 最后核对：2026-12-10（基线 `origin/main` @ `6039057a`；**`bb44c61c` / `8d01e3fc` / `751c5d9e` / `6039057a` 均未发布 prod / 未同步 runner** —— prod 与 runner 仍停在 `dfc341b2`，发布须仓主授权；本轮新增**定时任务日志级失败告警**（PR #739：五态判定 + 备用通道，补上「排期了但每天在失败」这个缺口）；另核实 runner 日更链路 12-08 修复后连续两日数据完整（12-08 5155 / 12-09 5156，`close` 无 NULL），#728 推送通道已实测送达并关闭）。上次核对：2026-12-08 晚（基线 `origin/main` @ `8d01e3fc`；**`bb44c61c` / `8d01e3fc` 均未发布 prod / 未同步 runner** —— prod 与 runner 仍停在 `dfc341b2`，发布须仓主授权；修 runner 日更链路 4 个独立缺陷（PR #737）+ 新增腾讯快照兜底通道（PR #738），并手工补齐 runner 12-07 / 12-08 日线）。历史核对：2026-12-08（基线 `origin/main` @ `dfc341b2`；**`dfc341b2` 已于 16:50 发布 prod + 16:51 同步 runner**，rollback `8d8f5153`；数据诚实性 #650–#692 + M28–M36，`#662` 推送健康展示面**已于 15:14–15:25 随 `8d8f5153` 发布**；**企业微信通道整体移除、推送改走 Server酱（PR #731）**；**#693 变体刷新连续 5 日失败已修（PR #735）**；研究线 PR #706 已合并）。历史核对：2026-12-08 下午（基线 `origin/main` @ `3625fe09`）。历史核对：2026-12-08 早（基线 `origin/main` @ `95c1bef3`）。历史核对：2026-11-26（`edad4624` / #691（#675/#677/#685 已上线；#688 脚本已部署、cron 待授权；#691 修桥接读错 data root，待部署；#692 修变体刷新假成功）；数据诚实性 #650–#692）、2026-11-25（`ac52147c` / #688）、2026-11-24（`d660a31f` / #620）、2026-09-22（`ab6f5fef` / #173）。
> 本项目由**多个 agent 并行开发**，历史上积累了互相矛盾的阶段文档与任务清单。本文用于回答「**现在到底是什么样**」。
> 维护规则：本文只写「当前是什么」；历史/过程材料一律下沉 `docs/archive/`，不在此堆叠。

---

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

## 3. 运行时拓扑（四层）

| 层 | 入口 | 边界 |
|---|---|---|
| 本地 Mac | 开发 / 单测 / ruff | 不存生产密钥；重跑批一律放 runner |
| GitHub | 代码 / 文档 / 测试 / 可复现配置 | 不传 `.env`、token、ledger、私有库、运行报告 |
| 云服务器 `/opt/aqsp` | FastAPI `127.0.0.1:8900` + Vite preview `127.0.0.1:5899` | 宝塔/systemd；不放源码开发 |
| 公网 `lh.ifidy.cn` | Nginx → `5899`(React) / `8900`(API) | 旧 Streamlit `8501` = 历史回滚路径，**非当前入口** |

## 4. 数据面（`src/aqsp/data/`）

- **行情多源**：`source_factory` = mootdx / 腾讯 / 新浪 / akshare / baostock / efinance / sqlite_db / tdx_vipdoc。
  🔴 **baostock 服务端已下线**（`public-api.baostock.com` → `114.94.20.42`，全部端口
  `Connection refused`，两台机器同）⇒ 该源当前**不可用**，任何「baostock 兜底」都补不到数。
  🔴 **腾讯有两个等价历史 K 线入口**：`web.ifzq.gtimg.cn`（会被 WAF 501）与
  `proxy.finance.qq.com/ifzqgtimg`（不受影响）。只写一个 = 把整条链路押在某个域名的风控策略上。
  🔴 **第三条通道**：`qt.gtimg.cn` 实时快照（`scripts/data/backfill_from_qt_snapshot.py`），
  不受 WAF 影响，收盘后含当日完整 OHLC；GBK + `~` 位置型格式，`[4]` 是**昨收不是开盘**。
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

- **runner 日更链路停摆 —— 代码已修（PR #737 → `bb44c61c`）、数据已手工补齐，
  但「修好的代码」尚未部署到 runner。** 4 个缺陷、根因与验证见 §8 末条。
  当前**唯一**遗留的数据面单点：baostock 服务端下线（无替代），腾讯一挂就只剩
  `qt.gtimg.cn` 快照通道（PR #738）。
  🔴 **别把「runner DB 现在有 12-08 数据」当成链路已恢复** —— 那是手工补的。
  真正的验收要等 `bb44c61c` + PR #738 部署到 runner 之后，看**下一轮 cron 自然跑通**
  且 `[DATA FRESH]` 通过。发布属线上变更，须仓主授权。
- **cron 失败告警 —— 已补（PR #739 → `6039057a`，2026-12-10）。** 原缺口：6 条 exclusion
  cron 空转 5 个交易日，完全靠人工上机才发现；`check_scheduler.py` 只能回答「有没有排期」，
  回答不了「排期了是不是在失败」。
  新增 `cron_failure_watch.py` + `check_cron_failures.py` + `fetch_cron_logs.sh`，
  接进 `bt_task.sh fetch-runner-artifacts`（prod 拉 runner 日志尾部 → 判定 → 备用通道告警）。
  五态：`ok`/`failing`/`stale`/`missing` + 独立 `unknown`（检测器失明必须告警）。
  🔴 **轮次切分是本模块的核心，也是最容易写错的地方**：日志只追加不轮转，
  边界**只能**由「开头行」（`DB 最新…`/`===`）和「收尾行」（`[ok]`/带 `t=` 的 `累积:`）定义。
  把过程行（`累积:`）当终点、或把每行时间戳当边界，**都会把失败藏起来**
  （最后一轮变成成功 / 只剩最后一行）。两条都写成了回归测试。
  ⚠️ 尚未部署：`6039057a` 只在 main，prod 仍是 `dfc341b2`。
- **#716 催化报告失败态细分 —— 已合并（PR #717 → `3a638be7`，2026-12-08），
  issue 自动关闭。** `load_catalyst_report_artifact()` 原本把 11 种读取失败（缺文件、
  不可读、坏 UTF-8/JSON、非对象、schema 旧、退役源、反序列化失败、日期不符、
  时间非法/未来、过旧）全折成 `source_status="no_data"` + 固定「尚未生成」，
  取数失败被说成确实为空。现加**纯可选** `failure_reason` 收集器（其余 7 个调用方
  行为不变），端点逐码返回具体状态与可行动建议，前端 11 个中文标签 + 未识别码
  原样透传，跨语言守卫把后端码钉在前端标签表上。
  🔴 **不在今晚 `668532a2` release 内**：发布走 `git archive` + 预置制品，
  本修复要等下一次发布才上线；今晚容器仍显示旧文案，属预期。
  🔴 自己引入又被独立审查抓到的回归：拆 try 后 `UnicodeDecodeError`（`ValueError`
  子类）从优雅降级变成 502，已补读段 `ValueError` + 回归测试。
- **T3 双窗口门禁验证 —— 已结案（2026-09-24）：判「方案 A 不成立」。**
  3y 与 5y 两臂 8×8 变体全部跑完。**判据 = 同 `horizon` 层内的臂均值对比**（`compare_t3_dual_window.py`，
  2026-09-24 修，见 issue #194）：3y 同层 **持平**（ΔSharpe=+0.039，落在噪声带内）、
  5y **基线反超**（+1.01 vs +0.61）⇒ 方向不一致，不判成立。
  ⚠️ 旧判据「最佳 htf_mr vs 单个基线」**跨了 `h` 轴**（`WF-H07` 是 h=10、基线是 h=3），
  曾据此误判 3y「改善」；该口径在产物里保留但**显式标注为不可单独引用**。
  进展看 `outputs/T3_接力进展_*.md` 与 `outputs/T3_双窗口对比结论_*.md`；运行时权威记忆在 `.workbuddy-ai/memory/MEMORY.md`。

### 7.1 策略启用决策：`event_driven`（事件驱动）— 暂不启用

- **现状**：能力已完整 —— `strategies/event_driven.py` + `features/event_calendar.py`，事件数据由 `bt_task.sh event-data` 盘前刷入 `$AQSP_RUNTIME_DATA_ROOT/pit_cache/`（PR #183/#184/#185/#186，2026-09-23）。但 `StrategyConfig(enabled=False)`，且**不在 `config/strategy_sources.yaml` 策略来源清单**。
- **决策（2026-09-23）：暂不启用，保持 `enabled=False`。**
  - 依据：宪法红线（`strategies/__init__.py:69`、`event_driven.py:146` 均注明）——**未经 walk-forward 双门验证不上线**。T3 双窗口门禁验证已于 2026-09-24 结案（**不成立**，见 §7 首条），该路线关闭。
  - 事件面已通过 `GET /api/events` + 个股研究页「事件面」区块（PR #187）向用户展示；**数据有价值 ≠ 打分已验证**。
- **启用前置条件（全部满足后才开，缺一不可）**：
  1. 换一个因子族候选并通过双窗口门禁且结果可复核（原 T3 方案 A 已判否）；
  2. 加入 `config/strategy_sources.yaml` 策略来源清单；
  3. 若需独立阈值/权重段，按 AGENTS §3.5 更新 `thresholds.yaml` 并附验证报告、升 `version`；
  4. `StrategyConfig(enabled=True)` 由单独 PR 提交并附依据。

## 8. 过期 / 断链登记（多 agent 漂移遗留，逐次清理）

**已归档（2026-09-22 清理）**
- 根目录 4 份互相矛盾的任务清单 → `docs/archive/process/`：
  `CODEX任务清单.md` / `Codex深度问题修复清单.md` / `修正后的任务清单.md` / `最终修正版任务清单.md`
- `docs/BEGINNER_DASHBOARD_INTEGRATION.md`（自述"已不再渲染旧新手看板"）→ `docs/archive/process/`
- Pending Review 4 份的判定结果：
  - **留 Active**：`DASHBOARD_GUIDE.md`（被 `src/aqsp/web/README.md` 引用，内容与 `deploy/nginx/aqsp-dashboard.conf` 的 302/5899/8900 一致）、`STRATEGY_HEALTH_INTEGRATION.md`（`src/aqsp/monitor/strategy_health.py` 存在，阈值与 API 同源码一致，有 `tests/test_strategy_health.py` 覆盖）
  - **归档 → `docs/archive/process/`**：`model-handoff.md`（2026-06-03 接手快照，已被本文取代）、`FETCHER_USAGE.md`（描述非当前数据面 `MultiSourceFetcher`，且"Tushare 为主源"与 `create_default_fetcher()` 的占位实现不符）

**断链引用**（文档里提到、但 `docs/` 顶层已不存在的文件；已逐处修正）
- **已归档文件**，引用改为归档路径：
  - `walkforward-variants-manifest.md` → `docs/archive/experiments/walkforward-variants-manifest.md`
  - `momentum-direction-2026-05-28.md` → `docs/archive/process/momentum-direction-2026-05-28.md`（原引用在 `docs/archive/experiments/walkforward-failures.md`）
- **确认已移除**（全仓不存在，引用处标注"已移除"）：
  - `CONSTITUTION-IMPLEMENTATION.md`、`user_data_dir.md`、`research_absorption.md`、`open_source_quant_research.md`、`chromium_browser_vs_google_chrome.md`、`DOUBLE-GATE-DESIGN.md`
  - `research_absorption.md` / `open_source_quant_research.md` 由 `docs/open_source_research.md` 与 `docs/secret-and-upload-policy.md` 引用，已改为现状说明。同批失效的还有 `docs/research_pipeline.md`、`docs/source_level_absorption.md`、`docs/research_absorption.json`、`data/open_source_research.jsonl`，以及 `scripts/collect_open_source_research.py` / `absorb_research_findings.py` / `validate_research_registries.py` —— 整套旧「开源采集 → 吸收」流水线已被 `docs/research/repo_radar.md` + `scripts/collect_research_registry.py` 取代。
  - ⚠️ 其余引用点集中在 `outputs/`（已被 `.gitignore`，不在仓库跟踪内），按「历史产物不改造」处理，**未改动**。

**代码里的默认路径（2026-11-24 逐项复核，别再当成待修缺口）**

| 代码位置 | 默认路径 | 真实状态 | 结论 |
|---|---|---|---|
| `src/aqsp/cli.py:854` `aqsp walkforward --report` | `docs/walkforward-2026-05.md` | **文件仍存在**，git 有历史 | ✅ 不是缺口，勿动 |
| `scripts/diagnose_momentum.py:244` `--output` | `docs/momentum-direction-2026-05-28.md` | 已归档到 `docs/archive/process/` | ⚠️ 唯一真过期项；改动价值低，未动 |
| `src/aqsp/research/summary.py:147` `absorption_path` | `docs/research_absorption.json` | 文件不存在，但代码 `if absorption_file.exists() else []` **显式处理缺失**，`tests/test_research_summary.py:70,98` 专门覆盖 | ✅ 可选输入设计，勿改成必填 |

> 🔴 11-24 教训：Explore agent 和本文件旧版把这三项全列成"须单独 PR 的缺口"，实际只有 1 项弱真。
> 判断默认路径是否过期，**必须同时验三件事**：文件是否真不存在 + 代码读到缺失时是否显式处理 + 是否有测试覆盖。
> 「默认值指向不存在的文件」本身不等于 bug —— 可选输入是合法设计。

**孤儿 / 死代码（2026-09-22 后端只读审计发现，证据见本机 `outputs/后端审计_2026-09-22.md`，未入库）**

处置状态（2026-09-23，分支 `chore/prune-dead-modules`）：
- ✅ **已删** `scripts/quick_start.py`（289 行）：导入**不存在**的 `aqsp.strategies.regime_adaptive`，且全仓无人调用（能力已迁到 `aqsp/regime/*`）。删前 grep 自查确认仅审计文档引用，无活引用。
- ✅ **已删** `src/aqsp/strategies/param_version_manager.py`：**全仓 0 引用**（连测试都没有）。删前 grep 自查确认仅审计文档引用，无活引用。
- ✅ **已修复** `src/aqsp/core/`、`src/aqsp/runtime/` 缺 `__init__.py` 的脆弱点：两包已补含 docstring 的 `__init__.py`，不再依赖 PEP 420 隐式命名空间包（其余 23 个子包均有）。
- ⏸️ **保留** 12 个仅测试引用、生产不可达的模块：`risk/unified_risk.py`（619 行三层风控，**生产无调用**，别把它当成"风控三层已生效"）、`risk/stop_loss.py`、`strategies/adaptive_evolution.py`、`briefing/renderer.py` 等。这些是**能力未接线**，不是死代码，留待后续接线 PR 处置，本次一律不删。

**本地分支**
- 历史积累的 `codex/*` 分支多数对应已关闭/已 squash 的 PR，**不可按 `--merged` 批量删**（全 squash 合并不留祖先链）。逐个以 PR `merged_at` + 内容在 `origin/main` 的对应为准。
- 2026-11-24 已清理 4 条：`feat/filter-verdict-cli`、`codex/tickflow-personal-operating-system`（功能全在 main，删）、`codex/strategy-watch-workflow`（含未入库的 tickflow roadmap 文档，保留）、`feature/holder-concentration-factor`（#541 负结果实验唯一 git 历史，保留）。另有 `codex/*` 历史分支未动。

**数据诚实性（2026-11-24 起，PR #616–#679 共 54 个）**

验收口径：任何展示面在「取数失败 / 该日确实为空 / 有数据」三态下必须可区分；
**刷新失败不得静默沿用旧值**；后端说不可用时必须把它的 `reason` 透出来。

已治理（按 PR 顺序）：
- `#616` `buildEmotion` fail-closed：6 个 count 任一缺失/非法 ⇒ 整块 unavailable，不渲染「涨停 0 家」。
- `#617` 海外指数涨跌幅缺数 → `changeClass(null)` 留空样式 + 「—」，不染成「涨」。
- `#618` 未结算信号收益缺数 → 同上，不显示成盈利。
- `#619` 市场风险条缺数 → 新增 `formatSignedRatio`，不显示成「零风险」。
- `#627` 指数页两段取数**各自结算**（`safe.ts:settleSection`）：原来只有「两段都失败」才报错，
  单段失败会停在「正在读取…」永远转圈且吞掉原因。同 PR 修 KPI「最高 0.0 分」
  （`daily-view.ts:topCandidateScore`，全缺分返回 `null` → 「最高分未取得」）。
- `#628` 策略页市场面四态（`market-risk-status.ts`）：原来把「正在读 / 请求失败 /
  后端 `available:false`」折成一句「暂无数据」，丢掉了后端给的
  「样本不足（需 ≥65 个交易日且 ≥300 只票）」。同 PR 统一 `趋势20/广度/回撤252`
  走 `formatSignedRatio`/`formatRate`（与 M4 同口径）。
- `#629` 筛选器判读三态（`filter-verdict-status.ts`）：`.catch(() => {})` 把「读取失败」
  误诊成「runner 工件未就绪」——误诊比不诊断更糟，会把用户引去查 runner。
- `#630` 六页刷新失败提示（`refresh-warning.ts` + `SnapshotRefreshWarning`）：
  provider 每 60s 轮询且刻意不清空 data，页面原来只处理 `error && !data`，
  刷新失败时静默沿用旧快照。
- `#631` 后端 `ic-dual-verdict` 降级补 `reason`：四种「没有数」（未回流 / 读失败 /
  按龄陈旧 / 源库冻死）原来完全不可区分，且读失败时 `stale=False` 是假陈述。
- `#633` 研报页下载/删除失败「什么都不发生」（无 `.catch` 的裸 promise）：改具名 handler +
  删除失败重新读列表核对。
- `#634` 研报**索引**损坏被当成「没有研报」：`_load_index` 把 `JSONDecodeError` 与
  「文件不存在」一起吞成 `[]`，下一次上传会把空列表写回索引 ⇒ 旧研报全部失联。
  新增 `IndexUnreadable`（→500，文案含「不代表没有研报」）；`save_report` 改为
  先读索引再落盘；`delete_report` 删不掉时**不动索引**并抛错。
- `#635` 持仓**账本**损坏被当成「0 持仓」：`portfolio._load` 同样吞 `JSONDecodeError`，
  而 `get_portfolio()` 回填名称时会 `_load()`+`_save()` ⇒ **一次普通行情刷新**就把空账本
  覆盖掉真实仓位（数据丢失级）。新增 `PortfolioCorrupt` fail-closed + 全局 500 处理器；
  刻意不自动改名（自动改名会让下一次读取变静默空账本）。
- `#636` 事件面**读失败**被误诊成「缓存没生成」：`/api/events` fail-soft 回 200 + 空结构，
  而空结构只有 `has_*_data:false`。新增 `available`/`reason` + `eventsAvailability()`；
  缺缓存仍标 `available:true`（端点读成功了）。同 PR 修两处「失败后仍说暂无/正在读取」。
- `#637` 信号页把「没拿到」渲染成 0：`data.overall?.observations ?? 0` 在台账尚未可用时
  把标题写成「0 条」，而页面下方写着「台账尚未可用」。改「条数未知」+ `?? "—"` 同口径。
- `#638` 事件面「缺缓存」与「没事件」共用一句话：前端此前完全没消费 `has_*_data`，
  于是「哪一面没预加载」和「该股确实没有这类事件」渲染成同一句。新增
  `eventsFaceGaps()` 具名缺面 + `eventsEmptyDetail()` 按缺面数分档。
- `#640` 影子账户把「超额未知」渲染成「无超额」：`exc_mean` 可空
  （`paper_ledger.py` 在「有结算笔数但这些笔没有基准超额」时留 `None`），
  原判定 `(row.exc_mean ?? 0) > 0` 落到最后分支 → 标签写「无超额」（确定的否定），
  同一行的数字列却显示「—」。新增 `paper-arena-view.ts` 六态 `sleeveVerdict`
  + `unknownExcessCount` 在汇总卡披露「另有 N 个策略超额未知，未计入」。
- `#642` 成本未知的平仓成交被写成「0 元成本 / 0% 收益」（issue #641）：`_apply_close`
  在 `cost == 0`（legacy 补录、账本无对应持仓）时算 `pnl = price * shares`、
  `pnl_pct = 0.0`，`realized_pnl` 又把这些伪造值一起加总 ⇒ **已实现盈亏量级错误**。
  写入侧改 `None`；读取侧 `_with_known_cost` 纠正老账本（零迁移）；`realized_pnl`
  只累加有据成交 + `realized_pnl_unknown_count`；前端 `normalizeClosed` 改
  `asNullableNumber`（`asNumber` 会把 null 折回 0）、成本价 0 显示「—」。
- `#643` 「台账有信号但还没结算」被写成「没有信号记录」：`performance_payload()`
  的 `settled.empty` 分支把 `_unavailable()` 整包铺开、只改 `available`，于是
  `freshness` 仍是占位（`latest_signal_date: ""` ⇒ 页面写「最新信号日 未记录」，
  而 `signal_date` 就在 `rows` 里）、`overall` 仍是 `None`（⇒「条数未知」，
  而 0 条是**确定的零**）、`reason` 仍带「还没有已结算的信号」（available=True
  却带着不可用原因）。改为真实 `_freshness(rows, path)` + `overall` 零值 +
  `reason: ""`；前端新增 `strategyEmptyNotice()` 区分「有信号缺结算」与「没有记录」。
- `#644` 监控页**读取失败后仍显示「正在读取」**：`{error ? …}{!followups ? <LoadingState/>}`
  —— 失败时 `followups` 仍是 `null`，两句同时出现且永远转圈（与 M10 同类，只是没走
  `settleSection`）。新增 `safe.ts::readState()` 把「失败优先于正在读」写进函数；
  失败态补「这不代表没有需要跟进的方案」+ 重试按钮。
- `#645` 共享的时点格式化**没固定时区**：`formatAqspTime`（`useAqspSnapshot.tsx:142`）
  的 `toLocaleString("zh-CN", {...})` 少了 `timeZone`，走**浏览器本地时区** ⇒ 同一份快照
  在 UTC 机器（runner 就是 UTC）上显示的时刻差 8 小时，而这类时点正是「这份数据是什么
  时候的」的唯一依据（刷新提示 / 快照生成 / 候选冻结 / 研究任务记录，6 个调用点共用）。
  同 PR 补 `ReportsPage`（研报时间）与 `NotesPage`（笔记时间）两处。
  实现下沉到 `lib/format.ts`（纯函数，契约测试可直接求值），旧路径改 `export { … }`
  保持 6 个调用点不变。
  ⚠️ **反向验证的时区陷阱**：去掉 `timeZone` 后在本机（`TZ=Asia/Shanghai`）测试**全绿**，
  只有 `TZ=UTC npm test` 才转红 —— 时区类断言必须在 UTC 下复跑。
- `#646` 收评 6 段把「读失败」写成「还没生成」：6 个 `build_*_section` 在
  **文件不存在 / 读失败 / 表头残缺 / 读到了但没可用行**四种情况下一律 `return ""`，
  端点再折成 `available: false`，面板只能猜一句「盘后预载未落盘或数据源缺缓存」
  —— 误诊比不诊断更糟，它把「文件坏了 / 权限不对 / 磁盘满」引向了「等下一次调度」。
  builder 加 keyword-only out-param `diagnostics`（不传则零副作用，返回值仍是 `str`，
  上百处调用与测试不受影响）落 `SECTION_OK/MISSING/UNREADABLE/MALFORMED/EMPTY`；
  端点透出 `state`+`reason`，非 `ok` 必有原因；前端 `sectionGapCopy()` 按五态取徽标与
  说明（未生成 / 读取失败 / 产物残缺 / 无内容 / 状态未知），`allSectionsGapNotice()`
  汇总时优先点名故障。老后端没有 `state` ⇒ `unknown`，**不猜成 `missing`**。
- `#647`（CI，非展示面）前端契约断言**跑两遍时区**：`TZ=UTC` + `TZ=Asia/Shanghai`。
  `#645` 的坑是「本机 CST 全绿、只有 UTC 才红」，而 CI 原来靠 `ubuntu-latest` 默认
  UTC 才碰巧有效（镜像默认值 ≠ 契约）。两个方向各只能覆盖一半，必须都跑。
- `#648` 板块资金流把「没取到」渲染成「持平 0.00%」，且**一个坏单元格能把整页打成 500**：
  `_sectors()` 原来每列都写 `round(float(row.get(col, 0) or 0), 2)` ——
  ① `float(nan or 0)` **兜不住 NaN**（NaN 是真值）⇒ payload 里出现 NaN ⇒ starlette 的
  `JSONResponse.render` 是 `json.dumps(..., allow_nan=False)` ⇒ `ValueError` ⇒
  整个 `/api/market/overview` 500；② 整列缺失时「这一列没了」被渲染成「全板块 0.00%」；
  ③ `str(nan)` 得到字面量 `"nan"`，缺名字的板块会以「nan」上榜。
  改为 `_flow_num`/`_flow_round2`（NaN/inf/非数一律 `None`）+ `_flow_text`（NaN→空串）；
  `net` 不可用的行**整行不进榜**（它是排序键，编 0 会冒充「资金持平」）；
  有行却一行都用不上 ⇒ 记 `source_health` 错误说明是源侧结构问题。
  前端 `SectorFlow.pct` / `SectorFlowRow.pct` 改 `number | null`，交给已有的
  `formatSignedPct`（null → 「—」）与 `changeClass`（null → 不着色），**页面禁 `pct ?? 0`**。
- `#649` 板块资金「净流入前列 / 净流出前列」**按位置切片会重叠**：原写法
  `sectors.slice(0,6)` / `sectors.slice(-6).reverse()`，行数 ≥12 时没问题；一旦少于
  12 行，同一板块会同时出现在两个榜里 —— 一个**正净额**的板块被标成「资金净流出」。
  `#648` 起后端会把净额不可用的行整行剔除，数据源部分降级时行数就会变少，这条路径
  因此变得可达。改 `sectorFlowHeadTail()` **按净额符号分区**（流入榜只收 `net > 0`、
  流出榜只收 `net < 0`，`net === 0` 两边都不进），顺带修正语义。
  ⚠️ 原 `marketViewContract.sectorsTopTakesHead` 断言「3 行全进流入榜」，而 fixture 里
  净额 −9.8 亿的「地产」就在其中 —— **该断言本身在编码这个 bug**，已改为只收 `net > 0`。
- `#650` **响应边界兜底**：`#648` 只修了 `market._sectors()` 一处，但「一个 NaN 打挂
  整个端点」这条路径在后端 93 个端点里每一个都重新开着 —— 任何新写的
  `round(float(x), 2)` 都能把它打开（`float(v or 0)` 兜不住 NaN，NaN 是真值）。
  新增 `backend/json_safe.py`：`scrub_non_finite()` 深递归把非有限浮点映射成 `null`
  （= 未知，前端已有 `null → 「—」` 如实呈现），`SafeJSONResponse` 挂
  `FastAPI(default_response_class=...)` 一处接线覆盖全部「返回 dict」的端点。
  **这是兜底网不是免修许可证**：命中一律记 warning 带字段路径（`data.sectors[1].pct`），
  逐点的 `_flow_num` / `asNullableNumber` 仍要写（它们能给「为什么没有」的语义）。
  干净 payload **原样返回同一对象**（先做一次廉价探测，零复制零分配）。
  同 PR 修 `_events_jsonable` 的两个隐含假设：原实现只遍历**顶层 key** 且只认 NaN
  （不认 ±inf），能用纯粹是因为当前 5 个事件 dataclass 恰好扁平 —— 巧合不是契约。
- `#651` **涨跌配色口径分叉**：9 处页面手写 `x >= 0 ? "aq-tone-up" : "aq-tone-down"`，
  两个确定的错：① **`0` 被染成「涨」** —— `format.ts::changeClass` 的约定是「0 为中性」，
  `+0.00%` 染红等于把「没有变化」说成「上涨」；② **`null` 被染成「涨」** ——
  JS 里 `null >= 0 === true`，而 `#648`/`#650` 之后后端把「没取到」落成 `null` 是常态，
  于是同一行**数字列写「—」、颜色却报涨**，比不显示更糟：它给了一个不存在的方向。
  `BacktestPage` 更是同一文件里两种口径并存（局部 `tone()` 对 0 中性，第 205 行手写对 0 判涨）。
  统一走 `changeClass`（顺带把重复的符号拼接换成 `formatSignedPct`，删掉 `BacktestPage` 的重复实现）；
  新增**全仓 `.tsx` 扫描**守卫 `noPageHandRollsDirectionTone` —— 这个三元表达式没有任何
  合法用法（唯一正确实现在 `changeClass` 内部且是 `value > 0`，不被该正则命中），
  另配 `directionToneSitesUseChangeClass` 正向断言（防「整列删掉」蒙混）与
  `directionToneScanCoversFiles`（防路径走错导致的零命中假绿）。
- `#652` **金额单位错配：4.71 亿被渲染成「0.0 亿」，柱状图每根柱子零宽**。两个源的
  金额单位都不是元，而前端一律按元算（`api.ts` 的 `SectorFlow.net` 注释就写着「元」，
  `chart-options.ts` 是 `row.net / 1e8` + 轴标签「净额(亿)」，两页都走 `formatYi()`）：
  同花顺行业资金流的流入/流出/净额是**亿元**（实测 2026-11-25 农产品加工 `-4.71`、
  养殖业 `-2.77`），东财概念板块 f62 是元但 `ConceptBoardItem` 存**万元**
  （`concept_board.py` ÷1e4，收评 `board_fund` 段按万元读同一份 CSV，那条契约不动）。
  于是列表把 4.71 亿净流出写成「-0.0 亿」（看着像资金持平）、图表 `4.71/1e8 = 0.00`
  让**每根柱子宽度为 0** —— 一个看起来合理的错答案比空白更糟。
  修法在**出口一次性换成元**（`market._YI_TO_YUAN` / `_flow_yuan`、
  `info_stream` 的 `main_net_inflow` ×1e4），前端一行不动：它本来就是按元写的，
  是后端违反了自家契约。守卫写两条量级断言（`net / 1e8` 必须还原源里的亿元值、
  `formatYi` 口径必须是「2.7 亿」），外加「换算不改排序 / 不把未知洗成 0 /
  净占比是百分数不能跟着乘」。⚠️ 教训：**单位是契约的一部分，跨层共用同一个
  `formatYi` 时，谁的单位错了都不会报错，只会安静地给出一个像真的错数。**
- `#653` **非零净额被抹成「0.0 亿」**：`formatYi` 固定 `toFixed(1)` 后加「亿」，
  于是 −288.3 万元渲染成「**-0.0 亿**」—— 负号 + 零，自相矛盾；而同一行旁边还有
  红绿配色，颜色说「流出」、数字说「资金持平」，两个相反结论并排。
  实测可达（东财 bkzj 554 个概念板块）：**19 个板块**主力净额落在
  `0 < |x| < 1000 万元`（天津自贸区 −288.3 万 / 草甘膦 +291.7 万 / 资源开采概念 −955.5 万）。
  改成分档 `|v| ≥ 1 亿 → 亿(1位)`、`|v| ≥ 1 万 → 万(0位)`、否则 `元`；
  **恰好 0 仍给「0.0 亿」**（0 是真零，不失真，既有口径不动）。
  同口径修 `sectorFlowOption` 的提示框（原来也是 `toFixed(2) + " 亿"`，
  288 万的柱子提示「0.00 亿」）。守卫用 14 个非零探针断言
  **输出不以 0 开头**（`/^-?0(\.0+)?\s/`），比逐个写死期望值更难绕过。
- `#654` **推送把「已否证 / 未过门」的策略当推荐发**（老大 11-25 附截图：「这种通知
  全都都是失效的完全没必要出现 还影响视觉 我只需要有用的」）。截图那条「今日推荐」
  四个模式（P4 未过门 + P1/P2/P6 已否证）各带 2–3 只票。11-24 的处理是把判决词
  印在每行上，只解决**可读性**，没解决**该不该推**：四行里三行写着否证，读起来的净效果
  是「今天有四个模式在选股」，与事实（0 个过门）相反。
  改为**按状态拦截**：`mode_card.PUSHABLE_STATES = ("passed",)` + `is_pushable(sid)`，
  四个推荐出口（`render_picks_only` / `render_phase_card` / `render_daily_footer` /
  `render_settlement_card`）统一走同一道闸；全不可推时返回空串，调用方已有的
  `if not body: return 0` 直接静默。**静默必须留正证据**：日志区分「今日无成交」与
  「N 笔成交全落在未过门/已否证模式上（过门 0/6）」。收盘复盘里「明日 watchlist =
  上述涨停票次日再盯二板」这句行动建议改为中性事实（二板接力已否证，不作次日买入依据）。
  ⚠️ 契约反转：旧测试守的正是「未过门也要推」（`test_picks_only_sorts_rejected_last`），
  改契约时保留每个测试原本要守的东西（参数印出 / note 原样 / 未成交归并 / 截断 /
  footer / 结算口径），做法是 `monkeypatch` 该模式为 `passed`；另新增
  `test_no_mode_is_pushable_today`（当前 0 个过门 ⇒ 四个出口全空，**硬编码**而非从注册表
  推导，推导式断言会自己验自己）与 `test_gate_blocks_every_non_passed_state`
  （`unverified`/`rejected`/`control` 逐一验证被拦 —— `control` 是负向对照，推出去
  等于让老大按对照组下单；随后切回 `passed` 验证仍能推，闸门不是永久关闭）。
  ⚠️ 影响：当前 0 个模式过门 ⇒ **盘中「今日推荐」推送会停止**，这是预期效果不是故障。
- `#655`/`#658` **打板卡片的 B 格措辞**（⚠️ 第一版改错了，过程保留）：
  第一版把「可买」改成「B格(收盘封死·当日买不到)」，依据是「B 格 = 收盘封死，那个价买不到」。
  **这是错的** —— 两个层被混在一起：
  - **回测** B 格 = `收盘 ≥ 涨停 × 0.998`（日线只能这么判）⇒ 收盘价确实买不到，
    这是回测收益属于语义前视的原因（`executable_entry_probe.py` / `board_portfolio_sim.py`）；
  - **实盘检测** B 格 = `open 没顶死 + 摸板`（实时报价能判）⇒ 集合竞价确实成交了、
    盘中存在可买时点（`paper_strategies.py` 的 B 格说明）。
  实盘卡片显示的是**实盘检测**结果，所以「买不到」才是假陈述。而策略被否证的原因是
  **按可成交的「摸板即买」口径算收益为负**（首板 −0.94%/t−16.5 … 4板+ −2.80%/t−8.0），
  不是买不到 —— 把否证原因写成「买不到」是另一种不诚实。
  最终文案：`B格盘中可排进` / `B格(盘中可排进)` / `✅ 新增触板`（去掉「可买」的歧义，
  但不反过来说「买不到」）；判决由复盘结尾「二板接力已否证，不作次日买入依据」承担。
  守卫 `test_board_cards_state_fill_feasibility_not_a_buy_recommendation`（三件事：
  不出现「可买」、不出现「买不到」、复盘必须同时给判决）+ 源码级
  `test_no_source_uses_the_wrong_bcell_wording`（扫 `research/*.py`，`B格可买` 与
  `B格收盘封死` 都无合法用法）。
  ⚠️ 教训：**「可成交」与「有效」是两个维度**，一个维度的事实不能用来解释另一个维度的
  结论。当时照抄了 `test_mode_card.py` 里「B 格的定义是收盘封死在涨停」这句（那是回测口径的
  简写），没去读 `paper_strategies.py` 的完整说明，于是把正确的卡片改成了错误的。
  ⚠️ 反向验证踩坑：锚点用 `s.count("新增触板") == 1` 失败 —— 日志文案「本轮既无新增触板」
  也含这四个字。**锚点必须带上下文（`L.append("✅ 新增触板: "`）。**
- `#659` **复盘卡把 20 只触板票全列**：`--recap --dry-run` 打真实数据才看出来 ——
  2026-11-25 当天 B 格 **22 只** + A 格 5 只，一条复盘消息 **30 行**。
  `mode_card.MAX_ROWS` 的注释早就写明「手机通知/详情页一屏大概 20 行，超了老大要
  滑屏才看得完，等于没推」—— **盘中卡片守了，复盘卡漏了同一个约束**。
  新增 `MAX_RECAP_ROWS = 8` + `_recap_rows()`：按**封单金额降序**取前 8，
  其余折成「…还有 N 只（按封单降序取前 8）」。按封单排序是因为封单厚度才是
  「排不排得进 / 封得牢不牢」的判断依据；截断必须写明还有多少与口径（静默丢弃更糟）。
- `#660` **影子账户摘要列六个已否证模式的笔数**：`P1 5笔(6持) 超t- ｜ P2 16笔…`
  六个模式全是未过门/已否证，这行既不是推荐也不构成判断依据（t 值还缺失），
  只是把判决结果又当成绩汇报一遍。与 `#654` 同一道闸：只列 `is_pushable` 的 sleeve。
  **全部不可推时不写「尚无信号」** —— 那是假陈述（明明有 388 笔成交），
  实际是「有成交但模式都不过门」。净值与敞口构成照旧保留（真实风险，不是模式成绩）。
- `#656` **静默无法解释「为什么没推」**：`#654` 之后「今天 0 次推送」变成常态，
  而 `push_health.json` 只有 `ok_count`/`fail_count`，于是「非盘中」「无新信号」
  「有成交但模式都不过门」三种情况全是 `ok_count:0, fail_count:0`，**完全不可区分**。
  新增 `SKIP_CODES` 固定枚举（`no_signal`/`no_fill`/`no_pushable`/`duplicate`/`other`）
  + `_record_skip(code)`，写 `skip_count`/`skip_reasons`/`last_skip_reason`；
  **静默不计入 `fail_count`**（混在一起会让这个数字失去意义：一天上百次静默 =
  上百次「推送失败」，然后就没人看了）；`_silence_reason(picks)` 区分「今天真没成交」
  与「成交了但模式都不过门」；`--health` 补两行人类可读摘要。
  `_load_health` 跨天重置改为「保留结构、清空计数」（原来直接赋新 dict，
  新增字段会被漏掉 —— `skip_reasons` 第一次实现就这么丢过一次）。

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

- `#663` **龙虎榜缺数渲染成 0，且 `'-'` 会打挂端点**：实测 2026-11-24 东财 datacenter，
  **可转债 `123283` 的 `TURNOVERRATE` 返回 `None`**（东财对部分标的不给该列）。
  原写法 `round(float(v or 0), 2)` 两个后果：① `None or 0` = 0 ⇒「未披露」变成
  「换手率 **0.00%**」「净买 **0 万元**」（上了龙虎榜的票换手率不可能是 0）；
  ② 东财用 `'-'` 占位时 `'-' or 0` 仍是 `'-'` ⇒ `float('-')` 抛 `ValueError`
  ⇒ 整个 `/api/stock/dragon-tiger` **500**（反向验证时实际打出）。
  新增 `_billboard_wan` / `_billboard_pct`（复用 `_numf`）：缺失/非数/`'-'`/NaN/±inf 一律 `None`。
  ⚠️ 该端点目前**没有前端消费者**（前端展示的是事件日历的 `recent_longhubang`，另一个数据源），
  但端点活着、可被直接调用，且修的是崩溃级问题，所以照常修；**未部署**（prod 需仓主授权）。
  ⚠️ 教训：扫 `or 0` 时要同时看「显示成 0」和「抛异常」两种后果 —— 后者更严重但更难发现。
- `#665` **复盘卡把已否证策略的执行口径当事实推出去**：`#654` 只给推荐类出口加了
  `mode_card.is_pushable` 闸门，复盘卡走的是另一条渲染路径（`build_recap` → `_recap_rows`
  → `_row`），仍在推 P1/P2/P6 的内容。2026-11-25 15:12 真实卡片每行都是
  `…·B格盘中可排进·封单6646万 T+1兑现·炸板-5%` —— 前半段是盘口事实、后半段是**已否证策略
  的执行计划**，读者只记住后半句。改三处：① 新增 `_recap_row`，复盘行只留
  代码/名称/现价/几板/是否一字/封单（盘中卡 `_row()` 语义不动）；② 标题「封二板」→
  「今日触板」（行里既有 1 板也有 5 板，标题与数据自相矛盾，且卡片免责句本来就写「当日触板事实」）；
  ③ 敞口标签「（P1+P2+P6）」改从 `paper_ledger.BOARD_SIDS` 派生，常量取不到就不印括号。
  真实卡片 18 行 → 16 行。已同步 runner 推送链路（`_bak/20261125g/`，md5 `84d5e408`→`7077db39`）。
  ⚠️ 顺带发现 `build_markdown()` / `_row()` 已不在推送路径（盘中出口是
  `mode_card.render_picks_only`），但**没有闸门** —— 谁把它接回去就会重演 #654 之前的状态，
  已登记 `#666`。
- `#667` **影子账户桥接测试写死日期，到期当天自己变红**：`tests/test_paper_arena_bridge.py`
  的 fixture 写 `generated_at = 2026-11-20T15:12:00+08:00`，而
  `paper_arena_bridge.STALE_AFTER_DAYS = 5` ⇒ 2026-11-25 当天越线，
  `test_good_payload_passes_through_verbatim` 断言 `stale is False` 失败。
  **红的是 `verify (shard 0)`，看起来像刚提交的改动坏了** —— 我这次先怀疑自己的改动，
  拉日志才排除。改为 `_stamp(days_ago)` 相对当前时间算（用 `now_shanghai()`，不裸
  `datetime.now()`），「多旧算旧」变成显式入参；新增「过期只标 `stale`、`available` 仍 True」
  一条。刻意不测「正好等于阈值」的边界（`timespec="seconds"` 截断微秒会让
  `> timedelta(days=N)` 判 True，变成靠运气过的线）。
  ⚠️ 同类风险已扫一遍：`test_performance_bridge` / `test_ic_dual_verdict_endpoint` /
  `test_aqsp_api` 的新鲜度断言都用相对时间或 `stale_after=2099-…`，**只有这一处**是
  「过去日期 + 断言新鲜」的危险方向。
- `#669` **复盘卡没有解释「为什么今天没有推荐」**：`#654` 闸门下当前 0/6
  过门 ⇒ 盘中「今日推荐」永远为空，`render_daily_footer` 全不可推时返回空串（对的），
  而**复盘卡是他当天唯一会收到的推送** —— 于是「闸门拦住了」和「链路坏了」长得一模一样。
  新增 `mode_card.render_gate_line()`：有模式过门 ⇒ 空串；全部不过门 ⇒
  `> 模式过门 0/6：其余未过门/已否证，盘中不发推荐`，接在复盘免责句之后。
  一行，不印笔数/t 值/模式成绩。这是 `#662`（健康状态没有展示面）的**轻量落点**：
  不新增展示面、不动 prod。`#662` 的 web 面板已实现（见下文 `#662` 条目），
  **待 prod 部署**。
  2026-11-25 runner 真机 dry-run 复核：17 行，事实字段一个不少。
  runner 同步 `_bak/20261125h/`：mode_card `ff786258`→`d54c6fb2`、
  shortline_cloud `7077db39`→`d7e902d0`。
- `#671` **结算失败把旧净值当今天的印出去**：`arena_close()` 内部 `except` 只 `print`
  就吞异常，调用方无从得知；`main()` 照常组卡，`_arena_brief()` 照常读账本 ⇒
  「今日结算失败、净值是几天前的」被印在**日期为今天**的卡片上。违反 GOAL 明写的
  「刷新失败不得静默沿用旧值」。三处接线：`arena_close() -> bool`（marker 只在成功后写）、
  `_arena_brief(stale=False)` 在净值后印 `（今日结算失败，净值/敞口为上次结果）`
  （加说明、不抹数字；`mix` 与净值同源，所以免责同时覆盖敞口）、
  `main()` 透成 `_arena_brief(stale=not close_ok)`。
  ⚠️ `test_main_wires_close_result_into_brief` 是**源码守卫**：单测只守函数本身，
  main 漏接的话线上照样静默沿用旧值，而单测全绿。反向验证 3 次逐条转红。
  runner 同步 `_bak/20261125i/`，shortline_cloud `d7e902d0`→`37a2f70b`；
  真机 dry-run 复核正常路径**不误报** stale。
- `#673` **`--health` 拿日志行数冒充 cron 触发次数**：原打印「今日 cron 触发 N 次」，
  N = `cron.log` 里含今日日期的行数 —— 卡片正文 `## 打板收盘复盘 2026-11-25` 含日期被算成触发，
  大量 `[cloud] …静默` 行不含日期一次都没算。今天报 53 次，既不是触发数也不是下界，
  而这段代码的注释写着「cron 是否真在跑（区分无信号 vs 系统没运行）」⇒ 会误导存活判断。
  改用健康文件里每次出口都记的三个精确计数：
  `今日推送出口 N 次（成功 A / 失败 B / 静默 C）；最近: <last>`；
  日志只保留「文件不存在 ⇒ 无法核对」的存在性检查。runner 真机复核 `23 = 6 + 0 + 17` 严格对账。
  runner 同步 `_bak/20261125j/`，shortline_cloud `37a2f70b`→`0fba643b`。
- `#675` **Web 把账本口径的统计显著性当策略过门判决**：runner 真实产物 P1
  `exc=+2.03 q=0.00`、P6 `exc=+2.93 q=0.00`，前端判「扛住多重检验」且 tone=ok（绿），
  KPI 印「扛住多重检验的策略 2/6」；而 `paper_strategies` 是 P1/P2/P3/P5/P6=`rejected`、
  P4=`unverified` ⇒ 推送闸门 **0/6 过门**，两边直接相反。
  根因：账本按「检测到信号时已封死也照买」记账（`#574`），封死那一下的收盘价买不到，
  那批超额含语义前视，正是 P1/P6 被否证的原因 —— 与「可成交 ≠ 有效」（`#655`/`#658`）
  同类错误。只改展示口径不动记账：label 去判决词（`超额显著` / `超额为正·未过FDR`）、
  tone 从绿降中性、为正两态带 detail 说明边界；KPI 改「账本口径超额显著」并印
  「不代表策略过门」。`不拦买入` 说明保留。
  前端契约 61 文件 / 1780 断言全绿，新增 7 条（含 2 条源码守卫），反向验证 3 次逐条转红。
  ⚠️ 纯前端改动，**不动 runner；prod 部署需仓主授权**。
- `#677` **影子账户净值没标数据截止日**：`paper_arena_bridge` 已透 `as_of`、
  `PaperArenaPayload` 也声明了，但 `BacktestPage` 一次都没渲染 —— `stale` 阈值 5 天，
  中间 1~4 天用户看到净值却不知道是哪天的。周末/长假不该误报过期，所以不做
  「早于今天就警告」，改为在「当前总净值」卡印 `数据截至 <as_of>`；
  缺日期给显式态「未取得（无法判断这些数字是哪天的）」，不显示空占位。
  不动后端桥接 / stale 阈值 / 账本。前端契约 1783 断言全绿，新增 3 条源码守卫，
  反向验证 2 次逐条转红。⚠️ 纯前端，**prod 部署需仓主授权**。
- **2026-11-25 16:52 前端上线**：#675/#677 的 `frontend/dist` 已发布到 prod
  （`aqsp-server` → `/opt/aqsp-releases/aqsp-scheduler-current/frontend/dist`），
  仅替换前端产物、不动后端、不切 release 软链。prod 上留 `dist.rollback.20261125`
  与 `dist.old` 两个回滚点。线上验证：nginx `-t` 通过、`https://lh.ifidy.cn/` 200、
  新版 chunk `BacktestPage-BSN2IgjU.js` 直连 200 且含「账本口径超额显著 /
  不代表策略过门 / 数据截至」，旧判决词「扛住多重检验」零残留。
- `#685` **后端 stale 误报时页面自行警告旧数据**（#684 的用户可见防线）：实测 prod
  `as_of=2026-11-20`、`generated_at=2026-11-23` 却 `stale=false`。新增
  `isAsOfStale(asOf, today)`（自然日差 ≥ 5 判旧，覆盖周末+缓冲），页面在
  `!arena.stale && asOfLooksStale` 时额外印「可能不是最新的，请核对 runner」。
  文案留余地（长假可能误报），缺 as_of 由既有显式态负责。前端契约 1790 断言全绿，
  反向验证转红。**已于 2026-11-25 17:10 经仓主明确授权部署上线**：
  新版 chunk `BacktestPage-BPoNdVGz.js`，线上 200，三处文案（含「可能不是最新的」）在位；
  回滚点 `dist.bak.20261125b` / `dist.prev` 留在 prod。
- `#688` **#684 的回流脚本**：新增 `scripts/data/fetch_paper_arena.sh`（顶层 symlink），
  复用 `fetch_ic_diagnosis.sh` 的单向 pull 范式（prod→runner，runner 无回连权限）。
  字段与 bridge 契约完全一致（v1），直接 copy；新鲜度用产物自述 `generated_at`
  （mtime 会被 rsync 重置）；陈旧/缺失/schema 非法/连不上 ⇒ 保留本地旧文件不覆盖
  （退出码 3/2/1），rsync 先落临时文件验 schema 后原子 mv。
  测试 7 条锁退出码与「陈旧绝不覆盖」，反向验证转红；
  真机 DRY_RUN 读到 `gen=2026-11-25T15:10`、age=18h<36h、exit 0。
  🔴 **脚本已部署到 prod `/opt/aqsp/scripts/`，但 cron 未装**（线上变更须仓主授权）。
  装 cron 后建议每日 15:30（北京时间）跑一次，runner 15:10 结算完成后 Pull。
- `#662` **推送健康状态补上展示面**（PR #705 squash 合并为 `54cfa466`，已于 2026-12-08
  收盘后随 `8d8f5153` 发布，见本节末「#662 推送健康展示面：已发布」）。
  链路四段：`scripts/data/fetch_push_health.sh`（顶层 symlink）回流 runner 的
  `shortline/push_health.json` → `daily_pipeline._step_pull_push_health`（best-effort，
  排在收盘复盘之前）→ `backend/push_health_bridge.py` → `GET /api/aqsp/push-health`
  → 数据页「04 · 推送状态」+ 今日研究台结论区一行「推送」。
  两个落点分工：今日研究台只给一行结论 + 「明细」链接（用户是在那里问「怎么没推」的），
  数据页给原因分布表。**两处都按 `meta.historical` 门控**：推送健康只描述今天，
  切到历史日期时渲染「今日静默 N 次」会被读成那天的状态（张冠李戴），
  数据页改为显式说明「当前是历史日期视图」而不是照旧渲染。
  🔴 与影子账户回流的关键差异：这份产物的价值是「最近一次状态是什么」，**旧不等于该丢**。
  脚本只在「远端缺产物 / 缺 date / 计数全缺 / 落盘校验失败」时不覆盖（exit 2），
  以及「远端 date 早于本地」时拒绝回退（exit 3）；**记录很旧照拉** —— 在回流层拦掉它，
  只会让页面从「最近记录是 12-05」退化成「未回流」，信息更少。
  三态在后端与前端各锁一次：`available=false` ⇒ 计数一律 `null`/「—」（**不是 0**，
  0 会被读成「今天跑了但一次没推」）；`is_today=false` ⇒ 结论只能是「今日未知」，
  昨天的 5 次成功不是今天的证据；静默 ≠ 故障，`no_pushable` 明确标注「静默不是故障」。
  测试：桥接 16 条（含路径与 `paper_arena_bridge` 同根守卫）、回流脚本 10 条、
  管线 4 条、前端契约 30 条 + 3 条页面源码守卫、跨语言守卫 1 条
  （`SKIP_CODES` 每个码必须在前端 `SKIP_REASON_LABELS` 有中文标签）。
  反向验证 4 次逐条转红（缺数折 0 / 撤掉单调性守卫 / 删一个前端标签 / 页面守卫）。
  ⚠️ 后端 + 前端改动，prod 部署需仓主授权（**已于 12-08 15:14–15:25 授权发布**）；
  未装 cron 前页面显示「runner 未回流」—— 这是正确态，不是故障。
- **数据页降级分支**（2026-12-08，同批）：`DataPage` 原来在 `error && !data` 时整页只剩一句
  「读不到研究快照」。但 01/02（来源健康、漏斗覆盖）依赖快照、03/04（服务状态、推送状态）
  **不依赖** —— 后端活着但快照没产出（早盘管线还没跑）是最常见的故障形态，被折成同一句话后
  用户无法区分「等一会儿就好」和「后端挂了」。改法：03/04 抽成 `ServiceHealthSection` /
  `PushHealthSection` 两个自取数据的组件，降级分支照常渲染；01/02 明确写「依赖快照，暂时没有」。
  新增守卫 `dataPageRendersSystemSectionsInBothBranches`（数两个组件在页面里各出现 2 次），
  反向验证：删掉降级分支里的两个组件即转红。
- `#692` **变体刷新失败不写状态 ⇒ 状态文件替失败背书**（与 `#684` 同属假成功）。
  prod 实测：`variant-refresh` 在 11-23、11-25 两次 `exit=124`（分段 1 超时），
  11-24 连日志都没有；而 `data/runtime/variant_refresh_status.json` 至今写着
  `status: completed` / `generated_at: 2026-11-20` / 「变体结果已通过完整契约校验」，
  产物 `variant_results.json` 停在 11-20。根因是写入端与展示端口径不齐：
  `write_home_snapshot._variant_refresh_status_error()` **已经**能渲染
  `timed_out/skipped_lock/rejected/failed` 为「变体未发布：…」，但
  `refresh_variant_results_from_market_db.py --status-only` 的 `choices` 只有
  `("waiting",)`，且 `variant_refresh.sh` 的分段失败分支只 `log` 不写状态 ⇒
  失败信号根本没有出口。改法：`--status-only` 取值收敛为模块常量
  `REFRESH_STATUS_CHOICES`（与展示端 allowed 集合同一套），新增 `--status-reason`；
  shell 侧加通用 `write_status`，失败分支按退出码落 `timed_out`(124/137) 或
  `failed`，**先写状态再刷快照**（顺序反了快照会带上旧状态）。
  测试：1 条源码守卫（锁 124→timed_out 与写状态早于刷快照）+ 1 条往返测试
  （CLI 写 `timed_out` → 展示端渲染「变体未发布：exit=124…」），反向验证两条均转红。
  ⚠️ 未改超时预算与变体算法；**超时本身是另一件事**（prod 2C/1.6G 跑 600 只 × 24 变体
  的容量问题），本次只保证「失败能被看见」。
- `#691` **`#684` 真正的根因：桥接读错 data root（写读各认一个根）**。
  `daily_pipeline` 的回流写 `$AQSP_RUNTIME_DATA_ROOT/paper_arena.json`（prod =
  `/opt/aqsp/data/`），而 `paper_arena_bridge._path()` 只认 `AQSP_PAPER_ARENA`，
  否则按 `_PROJECT_ROOT`（= release 根）解析 ⇒ 就算 `#688` 的 cron 装上去，
  也会「脚本报成功、页面日期不动」。**实测证据（2026-11-26）**：
  `/opt/aqsp/data/` 里管线产物全部新鲜（`runtime/home_dashboard_snapshot.json`
  10:13、`gate_notify_state.json` 11-25 18:02、`pit_cache/filter_verdict.json`），
  release 内 `data/` 只有后端自写的 `notify_state`/`llm_calls`/`source_health`，
  且 `paper_arena.json` 两份是**不同 inode**（1177943 vs 1854464，非软链非硬链）。
  改 `_path()` 认 `AQSP_RUNTIME_DATA_ROOT`（仅绝对路径生效，剥离 `data/` 前缀，
  与 `daily_pipeline._runtime_output_path` 同构），未配置时退回项目根保持原行为。
  新增 4 条路径契约测试（写读同源 / 显式覆盖优先 / 无 env 回退 / 相对 root 忽略），
  反向验证撤掉修复即转红。⚠️ 后端改动，**prod 部署需仓主授权**且须避开盘中。
- `#679` **`#666` 的防复发守卫**：`build_markdown()` / `_row()` 没有闸门且仍是
  手工排查用的活函数（不能删），行为断言只能证明「今天的 main 没接它」，挡不住
  明天有人改回去。改为源码守卫：断言 `main()` 必须走
  `body = mode_card.render_picks_only(picks)`、不得出现 `build_markdown(`；
  只看 `def main(` 之后的源码以避开同名注释造成假红。反向验证：出口改回
  `build_markdown(det)` → 转红。**#666 保持 open**（风险源还在，只是接回推送被锁住）。

⚠️ **待议（生产不可达，未改）**：`research/paper_report.py:452` 的说明文案仍写
「打板只买 B 格……说明确实存在可买时点，**照买**」—— 与 `#654`/`#658` 同一条问题
（拿已否证策略当行动建议）。但该模块生成的 `paper_report.html` 在后端/前端**没有任何
消费者**（`/api/aqsp/paper-arena` 读的是 `paper_export.py` 的 `paper_arena_api.json`），
按「生产不可达模块只标注不硬改」处理；接线前必须先改掉这句。

防复发守卫：
- `frontend/src/lib/data-honesty-pages.test.ts`——页面层源码守卫（含接线断言：
  6 页必须挂 `SnapshotRefreshWarning`、不许页面内联重复文案、候选清单非空前置、
  事件面空态必须被 `failed` 门槛拦住）。
- 三态/四态一律建模成 lib 层 discriminated union 再让页面消费，断言写在这些纯函数上
  （`settleSection` / `topCandidateScore` / `marketRiskStatus` / `filterVerdictFallback` /
  `shouldShowRefreshWarning` / `sidebarDataStatus` / `eventsAvailability`），比在 JSX 里堆 `??` 可测得多。
- 后端降级路径**必须带可辨识 `reason`**，且要有「遍历所有降级分支断言无空 reason」的测试
  （`test_ic_dual_verdict_endpoint.py::test_every_unavailable_response_carries_reason`、
  `test_closing_review_section_state.py::test_every_non_ok_state_carries_a_reason`）。
- 后端 fail-soft 的 builder 若要区分「为什么没数据」，用 **keyword-only `diagnostics`
  out-param**（`build_*_section(..., diagnostics=dict)`），**不要改返回值类型** ——
  返回值被上游渲染与上百处测试当 `str` 消费，改类型会牵连一整片；out-param 不传即零副作用。
- 后端响应边界有**非有限浮点兜底**（`backend/json_safe.py` 的 `SafeJSONResponse`，
  挂在 `FastAPI(default_response_class=...)`）：NaN / ±inf → `null` + warning 带字段路径。
  它保证「一个坏单元格不会让整页 500」，但**不代表逐点可以不写守卫** ——
  逐点守卫给的是「为什么没有」的语义，兜底层只能给 `null`。新增端点不需要为它做任何事。
- 前端契约断言在 CI 里跑**两遍不同时区**（`TZ=UTC` + `TZ=Asia/Shanghai`，见 `ci.yml`
  的 `Frontend contracts (UTC)` / `(Asia/Shanghai)`）：时区类断言**每个环境只能覆盖一半** ——
  `#645` 就是「本机 CST 全绿、只有 UTC 才转红」，反方向（写死北京时区、只在东八区成立）
  同样存在。job 级 `TZ: UTC` 是显式钉住，不依赖 runner 镜像的默认值。

🔴 已核实**不是**缺口（勿重复排查）：
- `frontend/src/data/sectors.json` 的 17 个 `verified:false` 空骨架——前端零 import。
- `chart-options.ts` 的 `?? 0`——在 `.filter(changePct != null)` 之后的 TS 收窄。
- `PositionActionPlan` 的 `scenario.realized_pnl?.toFixed()`——`position_action_plan.py:143`
  限定 `choice ∈ {reduce, t_watch}`，`realized_pnl` 只在 `reduce` 有值，`t_watch` 已被三元短路 ⇒ 不可达。
- `AlertEvent.pnl_pct` 的 `asNumber` 兜 0——后端 `SellReminder.pnl_pct` 必填 float，不可达。
- `buildBreadth` 的 `s.flat ?? 0` / `industryTotal ?? 0`——前一行已严格校验 / 仅用于「是否加后缀」。
- `backend/astock.py:individual_info` 双源全失败返回 `{}`——`/api/info` 前端零调用（不可达）。
- `backend/astock.py:kline` 备源失败返回 `[]`——`/api/kline` 前端零调用（不可达）。
- `backend/market.py:_write_cache` / `_refresh_in_background` 静默失败——缓存写失败只会导致
  下次重算；SWR 旧值语义由下游时间戳承担，属有意设计。
- `backend/cli_runtime.py:_pump` 读线程异常后放 EOF 哨兵——随后 `proc.wait` 会拿到退出码，
  非零必抛；且该层不直接面向展示。
- `backend/alert_events.py` / `backend/watchlist.py` 的损坏处理——**已是对的范式**：
  另存 `.corrupt` 保留现场后再返回空。
- `catalyst-sector-view.ts:22` 的 `warnings?.length || 0`——消费端写的是
  `{warningCount ? <span>…</span> : null}`，0 时**不渲染任何东西**，不会显示「0 项告警」。
- `StockDetailDrawer.tsx:155` / `StockResearchPage.tsx:246` 的 `quote.turnover_pct.toFixed(2)`
  ——后端 `astock._parse_gtimg` 的 `num(i)` 恒返回 `float`（`float(vals[i]) if vals[i] else 0.0`，
  `ValueError`/`IndexError` 都兜成 `0.0`），所以 `.toFixed()` 不会抛。
  ⚠️ 实测 8 只票（含亏损股 `pe` 为负值）腾讯行情**没有**空串字段，`turnover_pct`/`pe_ttm`/
  `pb`/`vol_ratio` 全部有值 ⇒ 该 `num()` 把「缺失折成 0.0」的语义在真实数据上**未观测到**
  （`float | None` 化的爆炸半径覆盖 `Quote` 全部消费点，没有可达性证据不动）。
  同理 `market.py:391` 的 `round((astock._numf(p.get("p")) or 0) / 1000, 2)`——
  `_numf` 只把非 `int/float` 归 `None`，push2ex 是 JSON（JSON 没有 NaN）⇒ 走不到 NaN。
- `src/aqsp/data/concept_board.py::_to_float` 把 `None`/`""`/非数折成 `0.0`——
  **实测 2026-11-25 东财 bkzj 全 554 个概念板块，f3/f62/f184/f104/f105 全部是数值**，
  没有 `None`、没有字符串占位 ⇒ 折 0 的路径在真实数据上未观测到，不改。
  （它的兄弟问题「金额单位」是真缺口，已由 #652 修。）
- `CandidateSection.tsx:669` 的 `index.history_window ?? 0`——`aqsp_bridge.py:928`
  恒写 `len(dates)`（int），且 `types/aqsp.ts:284` 声明为非空 `number`，不可达。
- `performance-view.ts:168` 的 `asRecord(record.status_counts) ?? {}`——`statusCounts`
  **全仓无任何消费方**（只在 :72 定义、:168 计算），是死字段，不构成展示面。
- `DiscussionSection.tsx:203` 的 `disagreement_points?.length ?? 0`——`aqsp_bridge.py:1766`
  用 `_list_like(item.get(..., []))` 恒产出 tuple，序列化时也在字段列表内，不会缺键。
- `paper_arena_bridge.py:166` 的 `trading_days … or 0`——`research/paper_export.py:102`
  恒写 `trading_days`，只有本仓以外的老产物才会缺这个键。
- `OperationRecorder.tsx:102` 的 `holding?.cost ?? 0`——`portfolio._apply_close:396`
  在持仓存在时**用 `holding["cost"]` 覆盖**客户端传的 cost，所以那个 0 到不了账本；
  只有「补历史成交、本就没有持仓记录」的 legacy 路径会用到它（该路径另见下方已知问题）。
- `BacktestPage.tsx:77` 的 `Math.round(value).toLocaleString("zh-CN")` 没带 `timeZone`
  —— 那是**金额**（number，非日期），`timeZone` 对它无意义；带时区的日期格式化在
  `#645` 已全部补齐（全仓仅剩这一处无 `timeZone` 的 `toLocaleString`，即本项）。
- `SectorFlow.firms` 的 `_num()` 缺值兜 0——`firms` **全仓无消费方**
  （只在 `market-view.ts` 的 `toSectorRow` 透传一次，没有任何渲染/判断读它），
  不构成展示面。同结构里真正被展示的 `pct` 已在 `#648` 改成可空。

方法：grep `?? 0` 展示面 → 三重验证（类型可空 + 后端契约 + **可达性**）→ 复用现成 helper →
反向验证（临时破坏实现看测试红不红，破坏方式须「语义坏但类型合法」）→ 独立 PR。
已靠「可达性验证」拦下上列十余项伪缺口（每一项都追到了后端契约或消费端）。

🔴 已知未修（已登记 issue #641，勿重复审计）：
- ~~`backend/portfolio.py:_apply_close` 在「成本未知」（`cost == 0`，只有 legacy
  「补历史成交、无持仓记录」路径会走到）时，仍写入 `pnl = (price - 0) * shares`
  与 `pnl_pct = 0.0` ⇒ 平仓记录显示「收益率 0%」且 `realized_pnl` 被抬高整笔成交额。~~
  **已修（PR #642）**：写入侧 `pnl`/`pnl_pct` 在 `cost <= 0` 时写 `None`；读取侧
  `_with_known_cost` 把老账本里已写坏的记录一并纠正（不需要数据迁移）；
  `realized_pnl` 只累加有据成交，另出 `realized_pnl_unknown_count`；
  前端 `normalizeClosed` 改用 `asNullableNumber`（`asNumber` 会把 null 折回 0，白改）。

- **信号页台账读不到时仍断言「无记录」（M28，已修）**：`performance_bridge._unavailable()`
  为了让字段同名，仍填 `strategies:[]` / `recent_picks:[]` / `status_counts:{}` /
  `cold_start.independent_signal_days:0`。`SignalsPage` 原来只加一段「台账尚未可用」
  说明就继续渲染，同屏出现「0 天」「无记录」「还没有可展示的已了结信号」，
  把取数失败说成确实为空（与 #716 催化报告同构）。现在 `!data.available` **早退**，
  只留诚实缺失态；源码契约 2 条锁住早退位置，反向验证转红归位。
  ⚠️ 今晚预置制品不变（仍出自 `668532a2`），本修复在下一轮发布才上线。
- **策略页「当前市场面」缺时点（M29，已修）**：`/api/market-risk` 缺省取库内最新交易日，
  不按所选日期取数；策略页历史日期视图页头写着 `view.date`，02 节却把无日期戳的
  「当前市场面」照常渲染，会被读成那天的事实。现在印出 `as_of`（缺失明说「时点未记录」），
  历史视图额外标「非 {所选日}」；源码守卫 2 条，反向验证转红归位。
  同样不进今晚 `668532a2` release。
- **消息源失败被读成「当天确实没有消息」（M30，已修）**：生产者
  `write_home_snapshot._parse_news_report_payload()` 把 `超时 / 失败 / 未产出 /
  无可用消息 / 来源失败 / 旧缓存已排除` 都写进 `message_status`，但前端只用它做
  空态的补充说明，有消息时完全不展示；`messages.length === 0` 时又无条件印
  「当天未形成可引用消息证据 / 0 条」。消息雷达挂了，页面读起来就是「今天没有
  值得引用的消息」—— 与 #716 催化报告、M28 信号页同构。修法：`research-view.ts`
  新增 `messageSourceState()`（healthy / historical / failed / unknown，**未知取值
  不并入 healthy**），`daily-view.ts` 据此分档出空态标题与计数（失败态计数为
  「条数未知」而不是 0），`MessageSection` 在非 healthy 时印出来源状态行。
  真实快照实测：线上 `部分可用` 仍判 healthy 显示「3 条」；模拟 `超时/失败/未产出`
  均显示「条数未知 + 消息来源未取到 · <状态>」，`无高影响消息` 仍为「0 条」。
  同样不进今晚 `668532a2` release。
- **短线情绪四种「没有数据」被折成同一个空对象（M31，已修）**：`backend/market.py::_emotion()`
  在「涨停池取数失败 / 炸板池取数失败 / 跌停池取数失败 / 八天都成功但全空」四种情形下
  一律 `return {}`，HTTP 仍是 200。前端拿到的只是「空」，只能写一句「非交易日或盘前常见」——
  源挂了被说成今天没数据，与 #716 / M28 / M30 同构。而且 `summarizeSourceHealth` 兜不住：
  `push2ex` 失败时 `consecutive_errors` 未必累积（实测 `error_count=1` 而 `healthy=True`），
  提示条不保证出现。修法：前两种失败返回 `{"unavailable_reason": "..."}`（列明缺哪个池、
  哪一天），「八天都成功但全空」仍返回纯 `{}`（长假/停市 = 确实没有）；前端
  `ShortTermEmotion.unavailable_reason` → `market-load` → `MarketView.unavailableReasons`
  → `MarketPage.section()` 在 `200 + 空载荷` 时渲染「此项取数失败：<原因>」，
  emotion 空态文案改写为「连续回溯 8 个自然日，涨停池都成功返回但为空」。
  后端 5 条 + 前端 2 条契约，反向验证均转红归位。同样不进今晚 `668532a2` release。
- **市场宽度失败原因在 `_sentiment()` 里被静默丢掉（M32，已修）**：`_sentiment()` 的宽度分支
  只挑白名单字段（`up/down/flat/zt/dt/date/...`），涨停池的 `unavailable_reason` 在那一层
  就被丢了。于是「市场宽度」空态只剩一句「市场活跃度数据源本次未返回」——
  「全A逐只行情取不到」（该修源）与「非交易时段宽度还没算出来」（正常态）读起来一模一样，
  用户无法判断该不该点「刷新」。与 #716 / M28 / M30 / M31 同构。修法：`get_overview()`
  在**宽度确实失败**时额外写 `sentiment_unavailable_reason`（宽度正常时为空串，
  涨停池的原因不重复塞进宽度字段）；前端 `MarketOverview.sentiment_unavailable_reason`
  → `market-load` → `MarketView.unavailableReasons.overview` → `MarketPage.section()`
  的既有 `upstreamReason` 分支自动渲染「此项取数失败：<原因>」。
  后端 2 条 + 前端 3 条契约，反向验证均转红归位。同样不进今晚 `668532a2` release。
- 🔴 **预构建前端制品与 `--ref` 未绑定（issue #710，已修）**：`--frontend-dist-source`
  只校验「上传的 `index.html` 与操作者给的 sha256 一致」，**证明不了它属于哪个 commit**
  —— 拿 A 版本构建的 dist 配 B 版本的 `--ref` 发布，哈希校验全过，线上却是另一套前端。
  2026-12-08 实测撞上：要确认 `/tmp/aqsp-dist-deploy` 真出自 `668532a2`，只能人工去
  bundle 里 grep 只有该 commit 才有的文案（`策略验证结果已…` 四条），**那是猜不是校验**。
  修法：新增 `scripts/deploy/build_frontend_dist.sh`（拒绝脏树构建、写
  `.aqsp-dist-manifest` 记全 sha + index sha256、校验 index 引用资源齐全）；
  `deploy_immutable_release.sh` 的 `verify_prebuilt_frontend_provenance` 要求清单
  `ref` 与本次解析出的 commit 逐字相等，**缺清单即 fail-closed**。清单复制进 dist 前删除
  （不能留在 nginx 托管目录里）。
- **外围指数缺档不自报（M33，已修）**：`/api/global/indices` 声明 5 档（道指 / 纳指 / 标普 /
  日经 / 恒生），实际只取到 3 档时，页面只渲染取到的三行，`get_global_indices()` 的 docstring
  写着「源无的档跳过」—— 那句话对「源本来就不提供这一档」成立，对「这次没取到」是假话，
  两者在页面上无法区分。修法：`gstock.missing_indexes(rows)` 给出具名缺档清单，
  `global_indices()` 在信封层写 `unavailable_reason`（**不是**在 `data` 里塞伪行，避免污染
  `is_complete` 口径）；前端 `globalIndices` 由 `get` 改走 `getEnvelope`（`get` 会把信封塌成
  `data` 数组、原因随之丢失），`IndicesPage` 另存 `globalMissing` state 并渲染 warn 面板，
  明写「不代表其余指数不存在」。后端 5 条 + 前端 3 条守卫，反向验证均转红归位
  （含「把 `getEnvelope` 改回 `get` ⇒ `globalIndicesUsesEnvelope` 转红」）。
  同样不进今晚 `668532a2` release。
- **提醒事件簿损坏被读成「从未检查」（M34，已修）**：`alert_events._save()` 每次写入都先从
  磁盘回读 `last_checked_at` / `last_check` 再整份重写。`_load()` 在文件损坏时返回 `[]`
  （另存 `.corrupt` 保留现场），但那个保护只挡住「读到什么」，**没挡住随后用空簿整份重写**
  —— 回读得到 `None`，写回去就把「最近一次检查」抹成 `null`。前端 `AlertInbox` 把
  `last_checked_at === null` 一律读成「尚未检查 / 今天尚未完成检查」，用户以为系统从没跑过，
  真相是簿坏了、检查结果丢了。与 #716 / M28 / M30 / M31 / M32 / M33 同构。修法：
  `_read_doc()` 返回 `(events, damaged)` 把「读不出来」交给写入方（异常捕 `ValueError`，
  `UnicodeDecodeError` 是其子类而非 `JSONDecodeError`）；`_save()` 在损坏时写
  `check_state_damaged: true` 并在覆盖前存 `.corrupt`（`_load()` 不再当场改名，否则同请求内
  后续读取看不到损坏态）；`_read_field()` 用哨兵区分「读不出来」与「确实没有」，
  `FileNotFoundError` 单列（文件不存在 = 从未检查，不是损坏）；端点 `data` 带该标记，
  前端 `AlertInbox` 印「状态未知（事件簿损坏）」+ 明写「这不等于从未检查过」。
  后端 5 条 + 前端 2 条守卫，反向验证均转红归位。同样不进今晚 `668532a2` release。
- **#662 推送健康展示面：已发布（2026-12-08 15:14–15:25）**。ref `668532a2` →
  `8d8f5153`（#727），rollback `fc54fea7`。端点 404 → 200；回流前 `available:false` +
  `ok_count:null`（**不是 0**），回流后 `available:true / is_today:true`。
  制品 `index.html` sha256 `bbbd746a…` 与预置制品逐字一致，公网 200，`nginx -t` 通过。
  **面板第一次有数据就抓到 `errcode 850003`**（当时的推送通道是企微机器人，消息权限已过期；
  该通道已于 2026-12-08 整体移除，见本节末「彻底移除企微」）—— 见 §状态 / issue #728。
- **回流调度补全（#727，`8d8f5153`）**：`fetch_paper_arena.sh` / `fetch_push_health.sh`
  此前**没有任何调度方**（`push_health.json` 从未被拉过，面板 404 是「没人拉」不是「没数据」）。
  新增 `bt_task.sh fetch-runner-artifacts`（cron `40 15 * * *`），与其它定时任务同范式：
  cron 只调 `release_task_entrypoint.sh`，脚本由 immutable release 提供。
  🔴 两个脚本用 exit 2/3 表达「无产物 / 远端更旧」——**判定不是故障**，故新增
  `run_best_effort_script`（吞退出码 + `[WARN]` 日志），避免正常判定把 cron 标红、淹没真故障。
- **检测取数失败被记成「本轮无新信号」（M35，已修）**：`shortline_cloud.main()` 里
  `run_detection()` 抛异常后 `det` 仍是 `{}`，与「检测成功但确实没有新信号」是**同一个表达式**
  `not det.get("new_hits")` ⇒ 两者一起落到 `_record_skip("no_signal")`。网络抖动取数失败，
  在健康面板上被记成「本轮无新触板、也无新模式信号」。cron.log 实测已发生 2 次
  （`detection rc=1: … urllib …`）。与 #716 / M28–M34 同构。修法：新增 `detection_failed`
  原因码（文案明写「信号未知（不等于没有信号）」），静默出口**先判异常**再判无信号；
  前端 `SKIP_REASON_LABELS` 同步（跨语言守卫）。`b8fa7a65`。
- **推送失败摘要把续期链接截断（M36，已修）**：`_record_health` 用 `out[:150]` 截断，而
  当时通道（`wecom-cli`）失败 JSON 里 `errcode` 在前、`help_message`（**含续期链接**）在尾部 ⇒
  链接必然被切。实测 850003 只剩 `…more info at https://open.work.`，
  「当前机器人「消息」使用权限已过期，点这里续期」整段没了 —— 面板上写着「推送失败」，
  却把「怎么修」删了。修法：`_send_error_summary()` 解析 JSON 重组
  `errcode` + `errmsg` + **完整** `help_message` 链接，去掉 `hint:` / `from ip:` /
  `more info at` 三段噪音；上限 200 → 600。
  该函数后来重写为**服务无关**（同时认 `code` / `errcode` / `errno` 与
  `message` / `errmsg` / `info`），因为 12-08 起通道换成了 Server酱。
  ⚠️ **过程教训**：这一条曾因「改动留在工作区没提交、随后 `git reset --hard`」而丢失，
  而 squash 的 commit message 却写着它 —— 本次重做并**先提交再合并**。
- **推送通道坏了没人知道（#728，已补告警兜底 + 通道已更换，仍未关闭）**：11-25 起当时的
  推送通道（企微机器人）「消息」权限过期（`errcode 850003`），**连续 8 个交易日、18 次推送
  全部失败**而无人发现。原因不是「没记录」，而是：①`push_health.json` **跨天重置**，
  `fail_count` 永远只是「今天失败几次」，每天看都像偶发；②唯一会主动通知的渠道（企微机器人）
  正是坏掉的那个 —— 自报警是死循环。
  修法（`feat/push-failure-log-728` / PR #731）：
  · runner 侧新增 `push_failures.jsonl`（只追加、120 天窗口），**成功也记**（它是「连续失败」
    的断点，只记失败会让 streak 永不归零）；`failure_streak()` 给出 `consecutive_fail_days`，
    `--health` 直接印出来，台账不存在时明说「无记录不等于没失败」（三态铁律）。
  · `scripts/monitor/alert_push_channel.py`：读 prod 侧回流台账，连续 ≥2 个交易日失败就走
    `aqsp.notification_runtime`（serverchan / 飞书 webhook / telegram / bark）—— **别的通道**；
    `kind` 带 streak 天数，天数增加才再发。850003 属**已移除**通道的历史错误码，正文改为
    「台账仍记 850003 ⇒ runner 上的 `shortline_cloud.py` 还是旧版」+ 当前通道的排查三步。
  · `fetch_push_health.sh` 顺带回流台账（缺失**不改退出码**）；`bt_task.sh fetch-runner-artifacts`
    在回流**之后**调告警，新增 `run_best_effort_cmd`（`run_best_effort_script` 硬编码
    `/bin/bash`，跑 .py 会被当脚本读 → 语法错 → 被 best-effort 吞掉，表现成「跑过了但什么都没发生」）。
  🔴 **#728 仍不能关**：告警兜底只保证「再坏能被发现」，而**通道本身能否送达尚未在 prod
  验证**。runner 侧已配好 `SERVERCHAN_SENDKEY`（`serverchan_sendkey`，600）且协议探测
  `code:0` 成功，但**端到端真实推送**按仓主决定留到 12-09 盘中 cron 自然触发
  （不额外打扰用户）。根因从「企微后台重新授权」变成了「Server酱 key 是否可用」。
- **彻底移除企业微信，推送统一走 Server酱（PR #731 / `009e0648`）**：用户明确要求
  「不要接入企业微信机器人」→「彻底移除企微相关的一切」。不只新写的告警脚本，连 runner 上
  生产推送链路原本的 `wecom-cli` 也一并换掉。
  · `research/shortline_cloud.py`：`wecom_send()` → `push_send()`，`WECOM_CONFIG` →
    `SENDKEY_FILE`（`shortline/serverchan_sendkey`，600），key 取 `SERVERCHAN_SENDKEY`
    环境变量优先、其次该文件；删除 `_sh()`（已无调用方）。
    🔴 **成功判据是 body 的 `code == 0`，不是 HTTP 200** —— Server酱 失败也常返 200，
    实测错误 key 的响应体是 `{"message":"[AUTH]错误的Key","code":40001,...}`。
    key 缺失时**明确记一条失败**并印「推送**没有发出**（这不是「无需推送」）」，不许静默成功。
  · 控制面 `backend/review_control.py` 的 `ALLOWED_CHANNELS` 去掉 `wecom`：留着枚举值会让
    控制面「校验通过」一个根本发不出去的渠道 —— 配置看着合法、通知永远到不了。
  · `src/aqsp/notifier.py` 删 `_send_wechat()` 及其全部接线（`_all_senders` /
    `_summary_senders` / `configured_notification_channels` / `_has_configured_summary_channels` /
    `_extract_business_error`）；`settings.py` 删 `wechat_webhook_url`；
    `server_doctor.py` 的 `channel_envs` 删 `wechat`（留着会报假绿）；
    `deploy/setup.sh` 的 `.env` 模板改 `SERVERCHAN_SENDKEY`；`mode_card.py` / `bt_task.sh` /
    `fetch_push_health.sh` 的企微措辞同步。
  · 守卫：`test_no_wecom_left_in_push_path` 断言 `wecom_send` / `WECOM_CONFIG` 不存在，
    且**代码行**（剔除整行注释）里无 `"wecom-cli"` / `WECOM_CLI_CONFIG_DIR`；
    `test_markdown_has_no_wecom_instructions` 断言告警正文不再教人去企微后台。
    反向验证 3 组（只看 HTTP 200 / 缺 key 返回 True / `ALLOWED_CHANNELS` 加回 `wecom`）均转红归位。
  ✅ **runner 已同步（12-08 16:0x）**：`/opt/aqsp-runner/shortline/shortline_cloud.py`
  md5 `13d7a5c2…`（= `origin/main` `3625fe09`）、`mode_card.py` `842000e6…`；
  `serverchan_sendkey` 已放（`600`，从 prod `.env` 直传 32 字符）；旧版备份在
  `_bak/20261208-serverchan/`；`cron_wrapper.sh` 的 `wecom-cli` 注释已改。
  `env -i` 干净 cron 环境验证 `sendkey_len=32`；**协议探测 `code:0` / `pushid:54165390`**；
  `--recap --dry-run` 真机 17 行、闸门说明行在位。探测造成的台账污染**已恢复原状**
  （`fail_count:1` + 850003 历史记录、`push_failures.jsonl` 不存在）。
- **换通道暴露的三处判定/解析缺口（PR #733 → `3625fe09`）**：都是在 runner 上打**真实响应体**
  才抓到的，169 条单测全绿都没拦住。
  · `_send_error_summary()` 只认**非 0** 的码 ⇒ 成功体 `parts` 只剩 `head` ⇒ 掉进兜底分支，
    把 `{"code":0,"message":"SUCCESS"}` 读成错误摘要。修法：解析出 JSON 后先判
    `code`/`errcode`/`errno` 是否全为 0，是则返回空串。
  · `_append_failure_log()` 只 `re.search(r"errcode=")` ⇒ Server酱 摘要是 `code=40001`，
    **台账 `errcode` 永远缺失** ⇒ 告警正文的「错误码」行与 850003 分支双双失效。
    修法：依次认 `errcode=` / `"errcode":` / `code=` / `"code":`（`errcode` 排前：
    `errcode=850003` 里也含子串 `code=850003`）。
  · `build_markdown()` 印「`errcode=40001`」⇒ 让人去 Server酱 文档找不存在的字段。
    修法：只印值「错误码：`40001`」，台账列名仍叫 `errcode`（兼容已回流副本）。
  反向验证 3 组全转红归位；七文件定向集 169 passed。
  🔴 **教训**：「换通道」不是改 URL，是**一整套字段契约的迁移**（错误码名 / 成功判据 /
  摘要解析 / 台账字段 / 下游展示标签 / 每一条断言字符串）。
  🔴 **「不许出现 X」类断言要想清楚 X 在别处出现是否合理**：`assert "errcode=850003" not in md`
  会误伤「最近错误」代码块 —— 那里是台账**原文**，出现旧通道的码是对的。应改成先筛出
  `- 错误码：` 开头的那一行再比整行。
- ⚠️ **#728 仍未关闭**：端到端**真实送达**未验证（仓主选择等 12-09 盘中 cron 自然触发）。
  明早确认三件事后再关：①`ok_count` 变 1 或 `skip_reasons` 全为正常静默；②
  `push_failures.jsonl` 首次生成且**不再有 `errcode: 850003`**；③若失败，码应是
  Server酱 的 `code=xxxxx`。原根因口径「需企微后台重新授权」**已作废**，
  现为「Server酱 key 是否可用」。
- **#693 变体刷新连续 5 个交易日失败（PR #735 → `dfc341b2`，已发布）**：
  runner 的 `variant_run/logs/variant-refresh-2026-12-0{1,2,3,4,7}.log` **每天一条**
  「拒绝运行变体刷新：运行时 Python 不存在或不可执行:
  `/opt/aqsp-runner/aqsp-scheduler-current/.venv/bin/python3`」。
  （最初误判「日志停在 11-27」是看错了目录 —— prod 的是 `/opt/aqsp/data/logs/variants/`，
  runner 的是 `/opt/aqsp-runner/variant_run/logs/`。**根因一直在，只是没人上 runner 看。**）
  根因三层：① `runtime_python.sh` 猜不到时**无条件**回落 `${project_root}/.venv`，
  而 immutable release **不含 venv**；② `dispatch_variant_refresh.sh` 被 cron 直接调用，
  不经过 entrypoint（那里才 export `AQSP_RUNTIME_VENV_DIR`）；③ 远端 stderr 被
  `timeout ... ssh` 吞掉，prod 只 `exit 1`。
  修法：候选清单 + 存在性探测；失败时印远端退出码 + 产物状态 + **runner 日志尾部**。
  🔴🔴 **两个二次踩坑**（第一版修复在 runner 上实测仍失败）：
  · **文件系统解析 `..` 是物理的，不是逻辑的** —— `[ -x ".../current/../venv/bin/python3" ]`
    实际查 `releases/venv`（不存在）；而 `cd <symlink>/..` 走**逻辑**路径得到
    `/opt/aqsp-runner`。这个不一致正是坑。必须 `cd && pwd -P` 后再拼。
  · **层级也不同**：runner 是 `<root>/releases/<sha>` + `<root>/venv` ⇒ 相对 release 是
    **`../../venv`**，不是 `../venv`。
  真机验证：runner → `/opt/aqsp-runner/venv/bin/python3`（3.10.12）、prod →
  `/opt/aqsp-vibe-venv/bin/python3`（3.12.3），三种 project_root 全 OK。
  16:52 手工跑 entrypoint：runner 日志从「拒绝运行」变成
  「当前未到北京时间 21:00，跳过变体刷新」+ 快照写入成功 ⇒ **修复真生效**。
  `variant_refresh_status.json` 为 `waiting`（21:00 门禁，**设计行为不是失败**）。
  ⚠️ 手工裸调 `dispatch_variant_refresh.sh`（不设 `AQSP_PROJECT_ROOT`）会因
  `PROJECT_ROOT` 默认 `/opt/aqsp` 而报 `/opt/aqsp/.venv` 不存在 —— 那是**调用方式不对**，
  真实 cron 走 entrypoint（`export AQSP_PROJECT_ROOT=<release>`）无此问题。
- **🔴 runner 日更链路整体停摆：4 个独立缺陷叠在同一晚（PR #737 → `bb44c61c`，未发布）**。
  12-08 晚查数据时发现 runner 的 `astocks_raw.db` 12-07 整天 0 行、12-08 只有 2147/5156 只。
  顺着日志挖出的是**四个互不相干、同时生效**的缺陷，任一个都足以让日更失真：
  · **① 腾讯主域名被 WAF 拦，没有备用入口。** `web.ifzq.gtimg.cn` 在 runner 上稳定返回
    `waf.tencent.com/501page.html`（HTTP 501），当天 5155 只全部失败。
    `proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get` 是**同一份数据的另一个入口**，
    实测 20/20 成功、字段一致 ⇒ `backfill_from_tencent.py` 改 `API_HOSTS` 元组逐个尝试。
    🔴 只在**传输层失败**时换域名；`msg=param error` 是数据问题，换域名没用，直接抛。
    🔴 顺手补了 `node.get("day") or node.get("qfqday")` —— 带 `qfq` 后缀的请求只给
    `qfqday`、`day` 为 `None`，只读 `day` 会**静默返回空列表**，被上层当成「这只票没数据」。
  · **② baostock 兜底脚本路径永远找不到。** `daily_update_pipeline._bs_gap_fill()` 只在
    `scripts/data/` 下找 `backfill_mid_gaps_bs.py`，而它一直在 `research/` ⇒ 永远 `not exists`
    ⇒ 打一行 `[warn] 缺少 ...` 就 return，**兜底形同虚设**。当天本该由它补 2120/5267 行，
    结果覆盖率闸门报 ❌，而真正原因只在一行 warn 里。改为 `scripts_dir → 仓库根 research/` 两处探测。
  · **③ 6 条 exclusion cron 硬编码某个 release sha，空转 5 个交易日。** runner crontab 里
    `exclusion_paper_sleeve*` 6 条写死 `fc54fea720...`，该 release 被替换后从 12-01 起每天
    `can't open file '.../research/exclusion_paper_sleeve.py'`，**日志只追加报错、没有任何告警**。
    真机改为 `aqsp-scheduler-current` 软链（备份 `crontab.bak.20261208_hardcoded_sha`），
    `research/setup_exclusion_cron.sh` 同步改 —— 那里就是硬编码的源头。
  · **④ 发版不校验 cron 引用的脚本存在。** `runner_code_sync.sh` 新增一段：切 `current` 前
    收集 crontab 里所有 `aqsp-scheduler-current/` 相对路径，任一新 release 内不存在就
    `CRON_SCRIPT_MISSING:` + `exit 5` 拒绝切换。真机双向验证（正常 → `OK cron-scripts` 6 个路径；
    插入假路径 → 报缺并拒绝）。
  🔴 **教训**：这四条没有一条是「代码写错」，全是「**默认路径/默认域名/默认假设在环境变化后
  不再成立，而失效表现为静默**」。跟数据诚实性主线完全同构，只是发生在调度层。
- **baostock 服务端已下线（无替代，通道实质空缺）**：`public-api.baostock.com` →
  `114.94.20.42`，端口 `10030/10031/80/443` 在 **runner 与 prod 两台机器全部 `Connection refused`**。
  不是网络策略问题，是对端没了。⇒ 缺陷 ② 的「兜底」即便路径修对也补不到数。
  **这是当前数据面唯一的单点依赖**：腾讯一挂就只剩快照通道。
- **第三条通道：`qt.gtimg.cn` 实时快照（PR #738 → `8d01e3fc`，已合并未发布）**。
  `scripts/data/backfill_from_qt_snapshot.py`：`qt.gtimg.cn/q=<sym>` 是 GBK、`~` 分隔的
  位置型格式，**不受 WAF 影响**，收盘后返回当日完整 OHLC。
  · 下标（0-based，用 `sz000001` 已知值逐个对照过）：`[3]`收 `[4]`昨收 `[5]`开 `[6]`量(手)
    `[30]`时间戳 `[33]`高 `[34]`低。**`[4]` 是昨收不是开盘** —— 错位一格就全盘皆错。
  · 🔴 **必须核对快照日期**：快照是「最新一根」，调用时点跨了交易日就会拿到**别的日期**的数据，
    静默写进去会污染那一天。`parse_snapshot()` 用 `[30]` 前缀比对 `expect_date`，不符返回 `None`。
  · 🔴 停牌时 OHLC 可能为 0 ⇒ `close<=0 or open<=0` 直接拒写。
  · 并发敏感：实测 8 并发触发 501，`DEFAULT_WORKERS = 3` 稳定。
  · 真机效果：912 只待补 → **911 只成功**，唯一失败 `603778.SH` 停牌。
  · 数据准确性对照：`sz000001` 开 12.16 / 高 12.35 / 低 12.08 / 收 12.19 / 量 140808500，
    与 fqkline 逐字一致。
- **runner 12-07 / 12-08 日线已手工补齐（2026-12-08 晚）**：
  `20261207` 0 → 5156 行、`20261208` 2147 → 5155 行（差 1 只为停牌 `603778.SH`），
  `close IS NULL` 计数 0；`[DATA FRESH] expected_last_trading_day=2026-12-07
  db_max=2026-12-08 behind_by_calendar_days=-1`。DB 备份
  `/opt/aqsp-runner/data/astocks_raw.db.bak.20261208`（628M）。
  ⚠️ 这是**手工补数据**，不是链路已修 —— 链路修复（`bb44c61c` + PR #738）**尚未部署到 runner**。
- **cron 失败无告警（本轮暴露，未修）**：缺陷 ③ 空转 5 个交易日完全靠人工上机才看到。
  现有告警只覆盖**推送通道**（#728），**定时任务连续失败没有任何检测**。
  这是本轮留下的最大缺口，下次优先做。

**`outputs/`（阶段产物）**
- 属本地工作区产物，`outputs/` 已被 `.gitignore`；不在仓库历史中，按需本地清理即可。

---

## 9. 给后续 agent 的两条硬规则

1. **吸收任何外部仓库前**，先读 `docs/research/repo_radar.md` + 对应 `*_absorption_*.md`，并核查 AQSP 是否**已实现**该能力（技能 `aqsp-external-repo-intake`）。
2. **别新建重复的阶段文档**；更新本文或对应 Active 文档。历史材料下沉 `docs/archive/`。
