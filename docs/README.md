# AQSP 工作指南

先看[项目现状](CURRENT_STATE.md)，确认正在运行的版本、未验收项和数据单位。按任务选择一条入口。

| 要做什么 | 从哪里开始 |
|---|---|
| 开发或评审 | [架构和交付顺序](architecture.md) → [编码规则](../AGENTS.md) → [操作边界](agent-operating-boundaries.md)。原则见[项目宪法](CONSTITUTION.md) |
| 使用和验收工作台 | [页面、候选、持仓与提醒](DASHBOARD_GUIDE.md) · [路由和刷新](information-architecture.md) |
| 维护服务和数据 | [两机分工、配置、备份与恢复](two-node-handoff.md) · [告警和故障排查](monitoring-boundary.md) |
| 做研究或复核结论 | [实验与数据门禁](experiment_framework.md) · [历史对照](walkforward-failures.md) · [人工参考前检查](checklist_before_live.md) |
| 配置外发或上传 | [密钥与上传范围](secret-and-upload-policy.md) · [邮件配置](email-setup.md) |

## 维护方式

每个主题只维护一份正文。更新时替换旧结论，删除失效说明。运行日志、发布回执和阶段进展留在对应 PR，不另建总结。CLI 默认报告、原始数据审计及三个可单独加载的操作手册保留各自路径。
