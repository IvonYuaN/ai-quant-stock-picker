import type { AqspAgentResult, AqspSnapshot } from "./api";
import {
  debateProcessText,
  cleanDebateRoundText,
  dedupeResearchText,
  gatePresentation,
  isCurrentEmptyObservation,
  latestReviewDate,
  mergeAvailableResearchDates,
  messageSourceState,
  messageSourceUrl,
  sameResearchText,
  snapshotConclusion,
  snapshotMatchesSelectedDate,
} from "./research-view";

const emptySnapshot = {
  schema_version: "v1",
  generated_at: "2026-07-15T09:30:00+08:00",
  selected_date: "2026-07-15",
  available_dates: ["2026-07-15"],
  candidates: [],
  debates: [],
  summaries: [],
  source: { effective: "", latest_trade_date: "", lag_days: 0, status: "" },
  coldstart: { status: "", detail: "" },
  stale_after: "",
  message_status: "未产出",
  messages: [],
  market_context: null,
} satisfies AqspSnapshot;

const currentBlockedSnapshot = {
  ...emptySnapshot,
  meta: { historical: false, stale: false },
  // 真实快照的 available_dates 一定包含 selected_date（日期条据此渲染并高亮当前项）。
  // 这里必须与 available_dates 保持一致，否则 latestReviewDate 的断言前提不成立。
  selected_date: "2026-07-19",
  available_dates: ["2026-07-19", "2026-07-18", "2026-07-17"],
  recommendation_gate: {
    recommendation_allowed: false,
    status: "blocked",
    reasons: ["freshness_not_ready"],
  },
} satisfies AqspSnapshot;

const debateWithoutProcess = {
  symbol: "000001",
  display_name: "示例对象",
  conclusion: "",
  primary_risk_gate: "",
  next_trigger: "",
  active_roles: ["风险视角"],
  round_count: 2,
  bull_count: 0,
  bear_count: 1,
  neutral_count: 1,
  process_summary: "",
} satisfies AqspAgentResult;

// Compile-time and deterministic checks run through the package test command.
export const researchViewContractChecks = {
  emptyConclusion: snapshotConclusion(emptySnapshot) === "",
  currentEmptyObservationIsExplicit: isCurrentEmptyObservation(currentBlockedSnapshot),
  researchDisplayIsObservationOnly: gatePresentation({ recommendation_allowed: true, status: "research_display", reasons: ["research_display_override"] }) === "research_only",
  historicalEmptySnapshotIsNotCurrentObservation: !isCurrentEmptyObservation({
    ...currentBlockedSnapshot,
    meta: { historical: true, stale: true },
  }),
  allowedEmptySnapshotIsNotCurrentObservation: !isCurrentEmptyObservation({
    ...currentBlockedSnapshot,
    recommendation_gate: { recommendation_allowed: true, status: "ready", reasons: [] },
  }),
  latestReviewDateUsesPreviousIndexedDate: latestReviewDate(currentBlockedSnapshot) === "2026-07-18",
  latestReviewDateIsEmptyWhenNoPreviousDate: latestReviewDate({
    ...currentBlockedSnapshot,
    available_dates: ["2026-07-19"],
  }) === "",
  processFallback: debateProcessText(debateWithoutProcess) === "2 轮讨论 · 角色 风险视角",
  legacyVoteTextIsRemoved: debateProcessText({ ...debateWithoutProcess, process_summary: "2 轮；看多 2 / 看空 2 / 中性 5" }) === "2 轮",
  legacyRoundTextIsRemoved: cleanDebateRoundText("看多 2 / 看空 2 / 中性 5；跨市传导复核") === "跨市传导复核",
  selectedDateMatches: snapshotMatchesSelectedDate(emptySnapshot, "2026-07-15"),
  selectedDateRejectsPreviousSnapshot: !snapshotMatchesSelectedDate(emptySnapshot, "2026-07-14"),
  emptySelectionAcceptsCurrentSnapshot: snapshotMatchesSelectedDate(emptySnapshot, ""),
  duplicateResearchTextCollapses: dedupeResearchText(["  过程摘要  ", "过程   摘要", "另一条"]).join("|") === "过程摘要|另一条",
  equalResearchTextMatches: sameResearchText("标题", "标题"),
  differentResearchTextDoesNotMatch: !sameResearchText("标题", "摘要"),
  dateIndexCompletesSnapshotDates: mergeAvailableResearchDates(["2026-07-14"], ["2026-07-14", "2026-07-11"]).join("|") === "2026-07-14|2026-07-11",
  legacyMessageUrlRemainsVisible: messageSourceUrl({ url: "https://example.test/news" }) === "https://example.test/news",
  activePhaseBecomesConclusion: snapshotConclusion({ ...emptySnapshot, summaries: ["盘前：未产出。", "盘中：判断：3 个对象通过筛选。", "盘后：复用盘中结果。"] }) === "盘中：判断：3 个对象通过筛选。",
  // M30：消息来源状态判读。生产者的取值集合见 write_home_snapshot._parse_news_report_payload。
  messageSourceHealthyWhenAvailable: messageSourceState("可用") === "healthy",
  messageSourceHealthyWhenPartial: messageSourceState("部分可用") === "healthy",
  messageSourceHealthyWhenTrulyEmpty: messageSourceState("无高影响消息") === "healthy",
  messageSourceHealthyWhenNoData: messageSourceState("无数据") === "healthy",
  messageSourceFailedWhenTimeout: messageSourceState("超时") === "failed",
  messageSourceFailedWhenFailed: messageSourceState("失败") === "failed",
  messageSourceFailedWhenNotProduced: messageSourceState("未产出") === "failed",
  messageSourceHealthyWhenNoUsable: messageSourceState("无可用消息") === "healthy",
  messageSourceFailedWhenSourceFailed: messageSourceState("来源失败") === "failed",
  messageSourceFailedWhenStaleCache: messageSourceState("旧缓存已排除") === "failed",
  messageSourceHistoricalWhenOldExcluded: messageSourceState("历史消息已排除") === "historical",
  messageSourceUnknownWhenBlank: messageSourceState("") === "unknown",
  messageSourceUnknownWhenMissing: messageSourceState(undefined) === "unknown",
  messageSourceFailedWhenUnrecognized: messageSourceState("something-new") === "failed",
};
