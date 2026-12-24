# 双机运行与故障处理

## 1. 先确认运行位置

线上机同时运行 React、FastAPI 和部分调度，计算机独立更新日线、刷新变体并产出研究结果。先查[版本和回滚位置](CURRENT_STATE.md)，再查对应服务。下面的命令只读取状态。

```sh
ssh aqsp-server 'systemctl show aqsp-vibe-research-{api,preview} -p WorkingDirectory -p MainPID -p ActiveState; readlink -e /opt/aqsp-releases/aqsp-scheduler-{current,rollback}'
ssh aqsp-runner 'cd /opt/aqsp-runner && readlink -e aqsp-scheduler-{current,rollback} && tail -n 8 logs/data_update_3y_cron.log'
curl -fsS --max-time 10 https://lh.ifidy.cn/api/health
python3 scripts/headless_dashboard_check.py --url https://lh.ifidy.cn --mode raw
```

运行目录可能与普通工作树不同。先看服务实际工作目录，再解析链接。逐一核对 API 版本、首页制品、两机运行版本及回滚目标。只查进程或 HTTP 状态无法判断业务数据是否有效。

## 2. 按交易日检查

| 环节 | 核验 | 异常时 |
|---|---|---|
| 日更 | 北京时间的最近已完成交易日、行情最大日期、当日覆盖和原始收盘价 | 区分停市、数据源故障和真实缺口。当日快照不能回填往日 |
| 盘中 | 批次身份、实际成功标的和冻结清单 | 覆盖不够不推进游标。盘中结果不写正式台账 |
| 变体 | 分段预算、游标、输入截止日、完成标记及结果身份 | 不拉取中间产物。单次超时后查退出原因及临时库占用 |
| 回流 | 比对来源和接收端的任务、日期、版本和文件状态 | 任一环节缺证据就报告未知，旧文件不能证明新任务成功 |
| 收盘 | daily 的候选、复盘、台账、首页及通知凭据 | 先查最后一次完整运行，禁止为了体检重跑 daily 或补发通知 |
| 监控 | 检测覆盖、最近一轮结果、告警和恢复 | 见[监控排障](monitoring-boundary.md) |

## 3. 计算机环境和同步

`/opt/aqsp-runner/venv/bin/python` 应可执行。核对真实解释器、磁盘余量、锁、截止日和可用内存。在线机不跑重型研究或前端构建。原始库、因子缓存和输出目录相互隔离。禁止将数据机当作空白副本整库覆盖。

`scripts/runner/runner_sync.sh` 涉及代码及数据同步。先核对数据所有者、两端写入窗口、同步方向、SHA、回滚目标、时区及实际调度。启用每周同步时，须在 gate 前完成，不能把脚本模板当作已安装排期。拉取结果要核对是否来自本轮，远端断连或传输失败不得提升旧结果。

## 4. 配置、备份与恢复

- 运行配置从 `src/aqsp/settings.py` 的 `get_settings` 进入。先检查 `AQSP_ENV`、对应的 `config/settings.<env>.yaml` 及环境覆盖。迁移时核对各调用者实际读取的键，避免在日志中打印配置值。策略参数及版本单独受 `config/thresholds.yaml` 约束。
- 备份前检查脚本实际包含的目录、可用空间和数据库一致性。用 `bash scripts/backup.sh --dry-run` 查看计划，`bash scripts/restore.sh --list` 枚举已有备份。用 `bash scripts/restore.sh --backup "$FILE" --verify-only` 校验选定文件。完整性检查不等于恢复演练。
- 恢复前暂停冲突写入需要相应授权。先在隔离目录验证日期、行数、账本、持仓和归属，再确定切换与回退方案。不得用覆盖恢复排查问题。
- 清理前排除运行版、回滚版、调度、子项目软链、打开文件和未提交工作。过期构建与测试缓存直接清理。独有的业务记录、数据库和未验证备份不能按目录年龄删除。

## 5. 发布与故障

本机从已核对的提交构建，按 `scripts/deploy_immutable_release.sh` 校验制品与提交身份。审批范围和服务操作见[运行边界](agent-operating-boundaries.md)。切换前核实回滚目标可用。切换后逐项检查服务、版本、首页及关键结果，失败按授权退回已验证版本。应用回滚不回写业务数据。

SSH、首页和 API 同时超时，先从另一节点交叉验证。能连接时检查内存、交换区、进程峰值和系统日志。过去曾因在线构建耗尽内存，当前故障仍需当次证据。连接未恢复时停止写操作，不自动重启主机。
