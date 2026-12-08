// 推送健康三态判读的契约断言（由 node scripts/run-contracts.mjs 求值）。
//
// 核心不变量：**「不知道」不能渲染成「0 次推送」**。
// 后端在产物缺失/损坏时返回 `available=false` + 计数 `null`；如果这里把 null
// 折成 0，页面就会显示「今日已推 0 次」——一个确定的否定结论，而真相是没数据。
// 反向也必须成立：真的 `ok_count=0` 是有效结论，必须显示成 0，不能被抹成「—」。
import type { PushHealthPayload } from "./api";
import { buildPushHealthView } from "./push-health-view";

function payload(over: Partial<PushHealthPayload> = {}): PushHealthPayload {
  return {
    schema_version: "v1",
    available: true,
    reason: "",
    today: "2026-12-08",
    date: "2026-12-08",
    is_today: true,
    ok_count: 5,
    fail_count: 0,
    skip_count: 7,
    skip_reasons: [{ code: "no_signal", count: 7 }],
    last_attempt: "2026-12-08 14:33:44",
    last_ok: "2026-12-08 09:41:02",
    last_skip: "2026-12-08 14:33:44",
    last_skip_reason: "本轮无新触板、也无新模式信号",
    last_error: null,
    generated_at: "2026-12-08T15:10:00+08:00",
    age_hours: 0.5,
    ...over,
  };
}

const missing = payload({
  available: false,
  reason: "runner 未回流推送健康文件（缺失不等于今日 0 次推送）",
  date: null,
  is_today: false,
  ok_count: null,
  fail_count: null,
  skip_count: null,
  skip_reasons: [],
  last_attempt: null,
  last_ok: null,
  last_skip: null,
  last_error: null,
  generated_at: null,
  age_hours: null,
});

const missingView = buildPushHealthView(missing, "");
const loadingView = buildPushHealthView(null, "");
const errorView = buildPushHealthView(null, "Network Error");
const staleView = buildPushHealthView(
  payload({ date: "2026-12-05", is_today: false, reason: "最近一次记录是 2026-12-05，不是今日（2026-12-08）—— 今日状态未知" }),
  "",
);
const pushedView = buildPushHealthView(payload(), "");
const failedView = buildPushHealthView(
  payload({ ok_count: 0, fail_count: 3, skip_count: 1, last_error: "no_chat_id: 取不到授权人" }),
  "",
);
const silentView = buildPushHealthView(
  payload({ ok_count: 0, skip_count: 12, skip_reasons: [{ code: "no_pushable", count: 12 }] }),
  "",
);
const zeroView = buildPushHealthView(
  payload({ ok_count: 0, fail_count: 0, skip_count: 0, skip_reasons: [] }),
  "",
);

export const pushHealthViewContract = {
  // 🔴 缺失 ⇒ 计数是「—」，绝不是 0
  missingCountIsDash: missingView.counts.ok === "—",
  missingCountIsNotZero: missingView.counts.ok !== "0",
  missingHeadlineDoesNotClaimZeroPush: !missingView.headline.includes("0 次"),
  missingDetailKeepsBackendReason: missingView.detail.includes("未回流"),
  // 缺失不是告警（不知道 ≠ 故障）
  missingToneIsNeutral: missingView.tone === "neutral",

  // 读取中 / 读取失败 都不能伪装成「0 次推送」
  loadingCountIsDash: loadingView.counts.ok === "—",
  loadingHeadlineIsReading: loadingView.headline.includes("正在读取"),
  errorToneIsWarn: errorView.tone === "warn",
  errorDetailIsErrorText: errorView.detail === "Network Error",
  errorCountIsDash: errorView.counts.ok === "—",

  // 非今日 ⇒ 旧数字带出来但明确标注「不是今日」，结论是「今日未知」
  staleHeadlineCarriesDate: staleView.headline.includes("2026-12-05"),
  staleHeadlineSaysNotToday: staleView.headline.includes("不是今日"),
  staleToneIsNeutral: staleView.tone === "neutral",
  staleCountsPreserved: staleView.counts.ok === "5",
  staleDetailIsBackendReason: staleView.detail.includes("今日状态未知"),

  // 今日已推
  pushedToneIsOk: pushedView.tone === "ok",
  pushedHeadlineHasCount: pushedView.headline.includes("5"),
  pushedSkipRowTranslated: pushedView.skipRows[0]?.label === "本轮无新触板、也无新模式信号",
  pushedDetailIsLastOk: pushedView.detail.includes("09:41:02"),

  // 失败优先于静默：有失败时不能只报「静默 1 次」
  failedToneIsWarn: failedView.tone === "warn",
  failedHeadlineHasFailCount: failedView.headline.includes("3"),
  failedDetailIsLastError: failedView.detail.includes("no_chat_id"),

  // 静默不是故障：必须显式说出来，否则用户会以为要人去修
  silentToneIsNeutral: silentView.tone === "neutral",
  silentHeadlineHasSkipCount: silentView.headline.includes("12"),
  silentDetailSaysNotAFault: silentView.detail.includes("不是故障"),
  silentDetailTranslatesReason: silentView.detail.includes("模式全部未过门"),

  // 未知原因码原样透传（后端新增码时界面不撒谎，也不吞掉）
  unknownCodePassesThrough:
    buildPushHealthView(
      payload({ skip_reasons: [{ code: "brand_new_reason", count: 2 }] }),
      "",
    ).skipRows[0]?.label === "brand_new_reason",

  // 🔴 反向对照：真的 0 次必须显示 0，不能被抹成「—」
  zeroIsRenderedAsZero: zeroView.counts.ok === "0",
  zeroDiffersFromMissing: zeroView.counts.ok !== missingView.counts.ok,
  zeroHeadlineIsNotFailure: !zeroView.headline.includes("失败"),
};
