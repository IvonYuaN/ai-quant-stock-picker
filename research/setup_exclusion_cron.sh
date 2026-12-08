#!/bin/bash
# 排除过滤器 paper sleeve cron 部署脚本
# 🔴 线上变更（cron 增删改）须老大确认后执行
#
# 部署内容：
#   - runner crontab 每日 15:10（UTC 07:10 = 北京 15:10）运行 exclusion_paper_sleeve.py
#   - 记录当日篮子收益 vs 全池等权
#   - 产物 exclusion_sleeve.json 累积统计
#
# 验证前置（部署前确认）：
#   1. exclusion_paper_sleeve.py 已同步到 runner release（md5 一致）
#   2. runner DB 可用（astocks_raw.db 存在且当日有数据）
#   3. exclusion_sleeve.json 已回填历史（避免重复记录）
#
# 回滚：crontab -l | grep -v exclusion_paper_sleeve | crontab -

set -euo pipefail

RUNNER="aqsp-runner"
# 🔴 用 current 软链，不要写死 release sha。
# 2026-12-08 事故：这里写死 `fc54fea720...`，之后该 release 被 GC/替换，
# 6 条 exclusion cron 从 12-01 起每天 `can't open file` 空转，
# 而日志只追加报错、没人看见。改成软链后每次发版自动跟随。
RELEASE_DIR="/opt/aqsp-runner/aqsp-scheduler-current"
DB_PATH="/opt/aqsp-runner/data/astocks_raw.db"
SCRIPT="research/exclusion_paper_sleeve.py"

echo "=== 排除过滤器 paper sleeve cron 部署 ==="

# 1. 确认脚本存在
echo "检查脚本..."
ssh "$RUNNER" "test -f $RELEASE_DIR/$SCRIPT" || { echo "ERROR: 脚本不存在"; exit 1; }
echo "  ✓ 脚本存在"

# 2. 确认 DB 存在
echo "检查 DB..."
ssh "$RUNNER" "test -f $DB_PATH" || { echo "ERROR: DB 不存在"; exit 1; }
echo "  ✓ DB 存在"

# 3. 确认账本已回填
echo "检查账本回填..."
LEDGER_EXISTS=$(ssh "$RUNNER" "test -f $RELEASE_DIR/research/exclusion_sleeve.json && echo yes || echo no")
if [ "$LEDGER_EXISTS" = "no" ]; then
  echo "  ⚠️ 账本不存在，先回填历史..."
  ssh "$RUNNER" "cd $RELEASE_DIR && nice -n 15 /opt/aqsp-runner/venv/bin/python $SCRIPT --db $DB_PATH --backfill --start 2023-09-11 --end $(date +%Y-%m-%d)"
  echo "  ✓ 回填完成"
else
  echo "  ✓ 账本已存在"
fi

# 4. 安装 cron（北京 15:10 = UTC 07:10）
#    周一到周五运行（交易日）
CRON_LINE="10 7 * * 1-5 cd $RELEASE_DIR && /opt/aqsp-runner/venv/bin/python $SCRIPT --db $DB_PATH >> /opt/aqsp-runner/logs/exclusion_sleeve.log 2>&1"
echo "安装 cron: $CRON_LINE"

# 检查是否已存在
EXISTS=$(ssh "$RUNNER" "crontab -l 2>/dev/null | grep exclusion_paper_sleeve || echo none")
if [ "$EXISTS" = "none" ]; then
  # 追加到现有 crontab
  ssh "$RUNNER" "crontab -l 2>/dev/null; echo '$CRON_LINE' | crontab -"
  echo "  ✓ cron 已安装"
else
  echo "  ⚠️ cron 已存在，跳过安装"
fi

# 5. 验证
echo "验证 cron..."
CRON_CHECK=$(ssh "$RUNNER" "crontab -l 2>/dev/null | grep exclusion_paper_sleeve")
if [ -n "$CRON_CHECK" ]; then
  echo "  ✓ cron 验证通过"
  echo "  $CRON_CHECK"
else
  echo "  ❌ cron 验证失败"
  exit 1
fi

# 6. 手动跑一次验证管道
echo "手动验证（今日数据）..."
ssh "$RUNNER" "cd $RELEASE_DIR && /opt/aqsp-runner/venv/bin/python $SCRIPT --db $DB_PATH" || echo "  ⚠️ 今日数据可能不可用（非交易日或数据未更新）"

echo ""
echo "=== 部署完成 ==="
echo "产物: $RELEASE_DIR/research/exclusion_sleeve.json"
echo "日志: /opt/aqsp-runner/logs/exclusion_sleeve.log"
echo "回滚: ssh $RUNNER \"crontab -l | grep -v exclusion_paper_sleeve | crontab -\""
