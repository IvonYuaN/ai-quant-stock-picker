import type { CatalystData } from "./catalyst-client";
import { shanghaiDate } from "./portfolio-view";

// 🔴 #716：与后端 `CATALYST_FAILURE_CODES` 逐码对应（跨语言守卫见
// catalyst-sector-view.test.ts）。此前这些失败态全被后端折成 `no_data`，
// 把「JSON 损坏 / 旧 schema / 未来时间」说成「尚未生成」，用户会按错方向处理。
// 新增码必须同步这里，否则显示「来源状态未记录」—— 不吞线索，但也不隐瞒。
const sourceLabels = new Map([
  ["ok", "来源正常"], ["partial", "部分来源缺失"], ["failed", "来源失败"],
  ["timeout", "来源超时"], ["no_data", "报告尚未生成"],
  ["no_artifact", "催化报告尚未生成"],
  ["unreadable", "报告读不出（权限/磁盘）"],
  ["corrupt", "报告 JSON 损坏"],
  ["not_object", "报告结构非法"],
  ["schema_stale", "报告是旧版本格式"],
  ["retired_source", "报告含已退役数据源"],
  ["deserialize_failed", "报告字段不合法"],
  ["date_mismatch", "报告日期不符"],
  ["invalid_timestamp", "报告时间格式非法"],
  ["future_timestamp", "报告时间在未来，不可信"],
  ["too_old", "报告已过期"],
]);

export function catalystReportMetadata(data: CatalystData, currentDay = shanghaiDate()) {
  const rawDate = data.date || "";
  const timestamp = /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? Date.parse(`${rawDate}T00:00:00Z`) : NaN;
  const validDate = Number.isFinite(timestamp) && new Date(timestamp).toISOString().slice(0, 10) === rawDate;
  const dateStatus = !validDate ? "报告日期未验证"
    : rawDate < currentDay ? "历史报告 · 非今日信号"
      : rawDate > currentDay ? "报告日期异常 · 待核验" : "当日报告";
  return {
    reportDate: validDate ? rawDate : "未记录有效日期",
    dateStatus,
    current: validDate && rawDate === currentDay,
    // 未知码原样透传（后端 `unknown:<code>` 或新增码尚未同步标签时），别吞线索。
    sourceLabel: sourceLabels.get(data.source_status || "")
      || (data.source_status ? `来源状态未识别：${data.source_status}` : "来源状态未记录"),
    sourceOk: data.source_status === "ok",
    warningCount: data.warnings?.length || 0,
  };
}

/** Only report-provided HTTP(S) links can leave the page. */
export function catalystSourceUrl(value: string | undefined): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined;
  } catch {
    return undefined;
  }
}
