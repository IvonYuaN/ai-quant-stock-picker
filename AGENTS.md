# AGENTS.md — 协作与编码硬约束

本项目由仓主(决策)+ 编码 agent(实现)+ 审查 agent(校验)协作。**校验通过的 PR 由 agent 直接合并（2026-09-24 修订，门槛见 §6.1），不再等待仓主。**

**所有 agent 在动手前必须先读 `docs/architecture.md`,以那份文件为唯一规划来源。本文件只补编码层面的硬约束。**

---

## 1. 角色分工

- **仓主(决策)**:确定优先级、定义业务边界;对 §5 红线争议与**线上变更**(部署 / cron / ACL / 重启)行使最终授权。
- **小米Pro(编码)**:按 `docs/architecture.md` 拆分的 PR 顺序提交;**自审通过即自行合并**(§6.1)。
- **Claude(审查)**:逐 PR 按本文件第 4 节"审查清单"逐项检查;P0 级别风险性修复也直接动手;审查通过即放行合并。

---

## 2. 必读顺序(每次开始工作前)

1. `docs/architecture.md`(项目宪法,边界 + 模块契约 + PR 顺序)
2. `AGENTS.md`(本文件,编码约定)
3. `docs/agent-operating-boundaries.md`(本地/GitHub/服务器/公网职责 + 后台调试边界)
4. 当前 PR 涉及模块的 spec 段落

不读上面三份,不允许动代码。

---

## 3. 编码硬约束

### 3.1 语言与工具链

- Python 3.10+。
- 所有公共函数必须有 type hints。
- 风格:**CI 只卡 `ruff check .`**;`ruff format` 为本地约定,**CI 不 gate**(全仓历史欠账大,暂不加 `ruff format --check` 门禁 —— 取舍过程见 issue #351)。
- 包管理:`pyproject.toml`,不要再加 `requirements.txt`。

### 3.2 命名与结构

- DataFrame 列名统一英文小写下划线,中文列在 `normalize_ohlcv` 入口转一次。
- 错误类型:数据问题 `DataError`,新鲜度 `FreshnessError`,不可成交 `NotExecutableError`,配置 `ValueError`。
- 测试命名:`test_<module>_<behavior>_when_<condition>`。
- commit message:Conventional Commits(`feat:` / `fix:` / `refactor:` / `test:` / `docs:` / `chore:`)。

### 3.3 数据模型

- 公共数据结构优先 `@dataclass(frozen=True)`,不用裸 dict。
- 不允许从函数返回神秘 `None` 表示失败 → 要么抛异常,要么返回 `Optional[T]` 并在文档说明。
- DataFrame 必须有列 schema 注释或在模块顶部声明。

### 3.4 时间

- 全项目禁止裸 `datetime.now()`,统一用 `core/time.py:now_shanghai()`。
- 时间戳序列化必须带时区(ISO 8601 with offset)。
- cron 表达式注释里必须写明"北京时间 X:XX"。

### 3.5 配置 & 阈值

- 策略阈值禁止字面量,必须从 `thresholds.yaml` 注入。
- 任何"魔法数字"(滑点、手续费、止损倍数等)必须有出处或 walk-forward 验证报告链接。
- 阈值 yaml 改动必须更新 `version` 字段并附 PR 说明。

### 3.6 回测 / 学习

- 回测/校验路径必须用 **不复权** 价格 + point-in-time 复权因子;前复权数据只用于展示。
- 不允许 `df.shift(-N)`、中心化 rolling、用全期 mean/std 归一化。
- 任何"自适应/学习"机制必须有最低样本量门槛和冷却期。
- `not_executable` 状态的 ledger 行不进入胜率统计。

#### 3.6.1 结论口径六条红线（2026-12-04 一天内 15 次自我修正后定，违反任何一条都可能把一个
#### 不存在的 alpha 当成成果；案例见 `research/exclusion_h10_verification_report.md`）

1. **alpha 结论先过「扣成本后绝对收益 + 真实净值」，再谈 t 值和 IC。**
   「跑赢基准」≠「能赚钱」。当日案例：某策略超额 t=5.9，但绝对年化 −1.9%（亏钱仍显著）。
2. **净值 / 回撤必须逐日 mark-to-market**，批次到期结算只能粗看。
   批次口径漏掉持仓中途波动，实测把 MDD 从 −48% 报成 −32%。
3. **净值实现必须与「逐期收益复利」对账，误差 >2% 即判实现有 bug，不得用于结论。**
   当日案例：净值实测 1.12 vs 应有 1.44，差 22%，连出四版才对齐。
4. **任何复杂回测必须有 20 行以内的最简实现做交叉验证；两者冲突时无条件信最简的。**
   当日案例：完整 walk-forward 报 t=4.93，最简实现报 t=0.10，差 47 倍。
5. **任何「推翻既有结论」的验证，必须由两个独立实现同时支持，否则只标「待查」，不改结论。**
   当日案例：最简验证自己有 bug，把正确的复杂实现错杀，又改回来一次。
6. 🔴 **时序数据的显著性检验必须用非重叠采样（STEP ≥ H），或明确报告 Newey-West 等
   自相关调整；重叠窗口的 t 值一律先除以 2~4 再看。**
   当日案例（最致命）：H=30 用 STEP=5 采样，相邻样本重叠 83%、有效独立样本只有 24 个而
   非 138 个，t 从 5.54 虚高；非重叠后 1.96（不显著）。全市场信号同样从 t=−2.37 掉到 −0.32。

**这六条的共同背景：** 当日 15 次修正中，公式错 3 次、把相对当绝对 3 次、口径混用 3 次、
实现 bug 4 次、采样方法论错 2 次。**前四类都能靠「这个数字不对劲」发现，最后一类不能** ——
它让所有数字都漂亮，且多个「独立实现」若共享同一缺陷会一致地错，交叉验证查不出来。

### 3.7 CLI & 业务分层

- `cli.py` 只做参数解析 + 调 service 层,不允许写业务逻辑。
- service 层不允许直接 import `akshare`,必须走 `data.source.DataSource` 抽象。

### 3.8 测试

- 每个新模块的 PR 必须带测试（含边界与失败路径）。
- **覆盖率不设数字门禁**：历史条文「覆盖率 < 80% 的 PR 不合并」从未落地，且**无法**按现状落地 ——
  全量实测已 **82%**（达标），但 CI 是 **4 shard 各自度量**（单 shard 仅 ~40%），跨 shard 合并又被
  artifact 守卫禁止、`pytest-cov` 不在 `dev` extra ⇒ 加 `--cov-fail-under` 会 4 shard 全红。
  改为**定性要求**：新增/改动的模块必须自带针对性测试。取舍过程见 issue #351。
- 单元测试用合成数据;`tests/fixtures/` 放脱敏真实数据用于回归。
- 涉及随机性的测试必须 `random.seed` / `np.random.seed`。

### 3.9 PR 体量

- PR 描述必须包含:做了什么 / 为什么 / 风险 / 怎么验证。

### 3.10 浏览器调试边界

- 禁止使用用户前台 Chrome/浏览器、Codex Browser/Chrome 插件、已有 Playwright 会话或固定调试端口调试本项目。
- UI 验证优先用 `curl`、日志和 `scripts/headless_dashboard_check.py`。
- 必须截图时,只能启动独立无头 Chromium/Chrome,并使用临时 profile、`--remote-debugging-port=0` 和独立输出文件。
- 同机有其它项目跑无头浏览器时,必须用 AQSP 专属临时 profile、随机调试端口和 AQSP 专属锁(`/tmp/aqsp-headless-dashboard.lock` 或 `AQSP_HEADLESS_LOCK`)。
- `scripts/open_dashboard.py --open-browser` 也必须同时设置 `AQSP_ALLOW_FOREGROUND_BROWSER=1`,否则不得打开系统前台浏览器。

---

## 4. PR 审查清单(每个 PR 必过;自审与 Claude 审查共用)

```
[ ] 公共接口有完整 type hints,且符合 docs/architecture.md 中契约
[ ] 没有硬编码魔法数字(都在 yaml 或 dataclass 默认值里)
[ ] 没有 look-ahead:无 shift(-N)、中心化 rolling、全期归一化
[ ] 没有裸 datetime.now()
[ ] 测试覆盖正常 + 边界 + 错误三类场景
[ ] 不复权数据走 ledger;前复权只走展示
[ ] 信号写入 ledger 时记录 thresholds.version
[ ] 任何"加权/学习"机制有最低样本量门槛和冷却期
[ ] not_executable 状态正确标记,不污染胜率
[ ] 没有从 evaluate/纯计算函数访问磁盘或网络
[ ] PR 描述完整(做了什么/为什么/风险/怎么验证)
[ ] CHANGELOG / docs 同步更新
```

---

## 5. 红线(发现立即拒绝合并)

- 在策略代码里使用未来数据(包括隐式:复权、归一化、index 中心化)
- 把 LLM 输出直接覆盖打分结果
- 引入"看到上周亏损就调参数"的逻辑(违反冻结原则)
- 在 GitHub Actions 跑屏幕截图采集
- 把交易/下单逻辑塞进本仓库(本项目 explicit 不下单)
- 把 secrets / API key 硬编码进代码或 yaml

---

## 6. 提交工作流

```
1. 读 docs/architecture.md 确认 PR 在拆分表的位置
2. 拉新分支 feat/<module-name> 或 fix/<scope>
3. 写代码 + 单元测试
4. 本地跑 ruff + pytest 全绿
5. 提 PR,描述按 §3.9 模板
6. 按 §4 清单自审(或交 Claude 审查)
7. 校验通过即由 agent 直接合并(squash),不等仓主 —— 门槛见 §6.1
8. 合并后继续下一步开发
```

### 6.1 合并授权(2026-09-24 修订)

**默认:agent 有权直接合并自己提的 PR。** 必须**同时**满足:

- §4 清单逐项通过,且 PR 描述含"做了什么 / 为什么 / 风险 / 怎么验证"
- CI 全绿(`ruff check .` + pytest),GitHub `mergeable_state = clean`
- **不触发 CI 的改动**(如纯 `docs/**` / `AGENTS.md` / `README.md` —— `ci.yml` 的 `paths` 不含它们):
  以本地门禁替代,即 `scripts/preflight_upload.py` + `ruff check .` +
  `pytest tests/test_runtime_redline_guard.py` 全绿,并把三条命令的实际输出写进 PR 描述
- 未引入未讨论的新依赖
- 合并方式统一 **squash**

**以下情形 agent 不得自行合并,必须留 PR 并开 issue 交仓主:**

- 触及 §5 红线任一条
- 修改 `docs/architecture.md` 的"项目宪法"小节(§1)
- 改动 `config/thresholds.yaml` 的策略阈值(需附 walk-forward 验证报告)
- CI 红 / `mergeable_state != clean` / 存在未解决的 review comment

**合并 ≠ 发布。** 合并进 main 只代表代码入库;任何**线上变更**(prod / runner 部署、cron 增删改、ACL 调整、服务重启)仍须仓主单独授权后执行。

**本 Goal 的持续发布授权（2026-10-27）**：仓主明确要求“自动发布，不要问了，我只在乎最终结果”。本 Goal 中通过上述合并门禁的常规应用版本，由 agent 自动发布并完成公网验收，不再逐版本询问；授权包含 immutable release 切换及必要的 API/preview 服务重启。沿用本地构建制品、服务器不运行 npm/vite 或重型测试、失败回滚的发布方式；主机重启、cron、ACL 与系统配置变更不属于常规应用发布。纯文档提交无需为改变版本号而重启线上服务。

---

## 7. 状态恢复

如果会话被打断或 agent 失忆:

1. 读 `docs/architecture.md` §7 "PR 顺序" 找当前 PR 位置
2. 读 `git log --oneline -20` 确认最新进度
3. 跑 `pytest` 看现状是否绿
4. 继续下一个 PR

---

## 8. 不要做的事(给小米Pro)

- ❌ 自行扩大 PR 范围(发现额外问题 → 开 issue,不要顺手改)
- ❌ 删除测试或跳过失败的测试
- ❌ 修改 `docs/architecture.md` 的"项目宪法"小节(§1)
- ❌ 引入新的全局状态或单例
- ❌ 提交未运行过的代码
- ❌ 使用 `os.system` / `subprocess.shell=True` 调用外部
- ❌ 引入新的运行时大依赖(>10MB)而不开 issue 讨论
