// daily-view 展示模型的契约断言。
//
// 这些断言由 `npm test`（scripts/run-contracts.mjs）真正求值 —— 之前 `*.test.ts` 只被 tsc
// 做类型检查、布尔表达式从不执行，项目 IA 漂移就是这样漏过去的。
//
// 命名约定：`*Fixture` 是测试数据（内含刻意构造的 false），执行器会跳过；其余导出才算断言。
import type { AqspSnapshot, AqspVariantSuite } from "@/types/aqsp";
import {
  buildDailyView,
  DEFAULT_TODAY_SECTION,
  gateView,
  parameterSnapshotView,
  resolveTodaySection,
  symbolNames,
  TODAY_SECTION_IDS,
  topCandidateScore,
} from "./daily-view";

export const dailyViewFixture = {
  schema_version: "v1",
  generated_at: "2026-09-11T15:30:00+08:00",
  selected_date: "2026-09-11",
  available_dates: ["2026-09-11", "2026-09-10"],
  candidates: [
    {
      symbol: "300750",
      display_name: "300750 300750 宁德时代",
      score: 87.4,
      research_status: "通过筛选",
      next_step: "等回踩 MA20",
      context: "放量突破前高后缩量回踩。",
      deterministic_reasons: ["MA5/10/20 多头排列"],
      strategies: ["放量突破", "RPS 相对强度"],
      evidence_status: "已闭环",
      score_breakdown: ["动能 32", "趋势 28"],
      technical_metrics: [
        { key: "ret20_pct", label: "20日涨幅", value: "+18.4%" },
        { key: "rps", label: "RPS", value: "97" },
      ],
      data_source: "eastmoney",
      freshness: "fresh",
    },
    {
      symbol: "600036",
      display_name: "600036 招商银行",
      score: 71.2,
      research_status: "仅观察",
      next_step: "等待个股级消息证据",
      context: "低波趋势延续。",
      deterministic_reasons: ["均线缩量回踩"],
      strategies: ["均线缩量回踩"],
      evidence_status: "证据未闭环",
    },
  ],
  debates: [
    {
      symbol: "300750",
      display_name: "宁德时代",
      conclusion: "证据链闭环，可进入纸面复核。",
      primary_risk_gate: "板块集中度接近上限",
      next_trigger: "跌破 MA20 移出",
      active_roles: ["多头", "空头", "风控"],
      round_count: 3,
      bull_count: 2,
      bear_count: 1,
      neutral_count: 1,
      process_summary: "围绕量价结构讨论。",
      round_summaries: ["第1轮：突破有效。"],
      viewpoint_buckets: { bullish: ["放量突破前高"], bearish: ["板块拥挤"] },
      disagreement_points: ["突破是否被量能确认"],
    },
  ],
  summaries: ["盘中：判断：2 个对象通过筛选。"],
  source: { effective: "eastmoney", latest_trade_date: "2026-09-11", lag_days: 0, status: "fresh" },
  coldstart: { status: "完成", detail: "" },
  stale_after: "2026-09-12T15:30:00+08:00",
  message_status: "已产出",
  messages: [
    {
      title: "海外储能招标落地",
      summary: "利好电池环节。",
      impact: "利好",
      category: "行业",
      source: "公开财经媒体",
      published_at: "2026-09-11T09:12:00+08:00",
      source_url: "https://example.test/news/1",
      affected_sectors: ["电池", "储能"],
      affected_symbols: ["300750"],
      transmission_path: ["招标落地", "排产上修"],
      validation_signals: ["排产环比上行"],
      invalidation_signals: ["招标延期"],
    },
  ],
  market_context: {
    status: "已产出",
    overview: "外盘科技走强。",
    summary_lines: ["来源覆盖: 国内 9/9 路", "消息结果: 1 条高影响事件"],
    cross_market: [
      {
        rule_id: "r1",
        theme: "海外储能需求",
        strength: "中",
        action: "关注电芯",
        source_title: "t",
        source_region: "US",
        source_published_at: "2026-09-11T08:00:00+08:00",
        affected_sectors: ["电池"],
        transmission_path: ["海外招标", "国内排产"],
        validation_signals: ["排产上行"],
        invalidation_signals: ["招标延期"],
        summary: "需求传导。",
      },
    ],
    warnings: [],
  },
  recommendation_gate: {
    recommendation_allowed: false,
    status: "blocked",
    reasons: ["freshness_not_ready"],
  },
  phases: [
    {
      task_id: "pre_market",
      label: "盘前",
      status: "已产出",
      candidate_count: 3,
      unique_symbols: 3,
      overlap_symbols: 0,
    },
    {
      task_id: "intraday",
      label: "盘中",
      status: "已产出",
      candidate_count: 2,
      unique_symbols: 2,
      overlap_symbols: 1,
    },
  ],
  universe: { total: 5815, resolved: 5597, screened: 320, final: 2, max_universe: 0, coverage_pct: 0.9625 },
  variants: [],
  research_chain: {
    status: "linked",
    candidate_symbols: ["300750", "600036"],
    debated_symbols: ["300750"],
    pending_review_symbols: ["600036"],
    variant_candidate_symbols: ["300750"],
    variant_review_symbols: [],
    variant_holding_candidate_symbols: [],
    variant_holding_review_symbols: [],
    blocker: "",
  },
  meta: {
    historical: false,
    stale: false,
    freshness: { candidates: "fresh", messages: "fresh", cross_market: "fresh" },
  },
} satisfies AqspSnapshot;

const missingCoverageFixture = buildDailyView({
  ...dailyViewFixture,
  candidates: dailyViewFixture.candidates.map((candidate) => ({
    ...candidate, coverage_note: "本轮无新研究；保留原依据与讨论",
  })),
});
export const missingCoverageKeepsCandidateAndDiscussion =
  missingCoverageFixture.candidates[0].symbol === "300750" &&
  missingCoverageFixture.candidates[0].debateConclusion === dailyViewFixture.debates[0].conclusion &&
  missingCoverageFixture.candidates[0].coverageNote === "本轮无新研究；保留原依据与讨论" &&
  !missingCoverageFixture.candidates[0].ready;

const variantSuiteFixture = {
  schema_version: "v1",
  generated_at: "2026-09-11T15:00:00+08:00",
  data_mode: "historical_raw_unadjusted",
  end_date: "2026-08-12",
  variant_count: 1,
  selected_symbols: 4412,
  supported_symbols: 5597,
  batch_active: false,
  batch_id: "b1",
  batch_size: 500,
  cycle_id: 3,
  coverage_pct: 0.7883,
  filters: "",
  last_error: "",
} satisfies AqspVariantSuite;

const view = buildDailyView(dailyViewFixture);

// M30：消息源失败时，空态与计数不得把「没取到」说成「确实为空」。
const failedMessageFixture = buildDailyView({
  ...dailyViewFixture,
  messages: [],
  message_status: "超时",
});
const healthyEmptyMessageFixture = buildDailyView({
  ...dailyViewFixture,
  messages: [],
  message_status: "无高影响消息",
});
const historicalMessageFixture = buildDailyView({
  ...dailyViewFixture,
  messages: [],
  message_status: "历史消息已排除",
});
const partialMessageFixture = buildDailyView({ ...dailyViewFixture, message_status: "部分可用" });

export const failedMessageSourceIsNotReportedAsEmpty = {
  countIsUnknownNotZero: failedMessageFixture.sections.find((s) => s.id === "messages")?.count === "条数未知",
  emptyTitleNamesTheFailure:
    failedMessageFixture.sections.find((s) => s.id === "messages")?.empty?.title.includes("消息来源未取到") === true,
  emptyDetailDeniesEmptyClaim:
    failedMessageFixture.sections.find((s) => s.id === "messages")?.empty?.detail.includes("不是「今天确实没有可引用消息」") === true,
  stateIsFailed: failedMessageFixture.messageSourceState === "failed",
  healthyEmptyKeepsZeroCount: healthyEmptyMessageFixture.sections.find((s) => s.id === "messages")?.count === "0 条",
  healthyEmptyKeepsOriginalTitle:
    healthyEmptyMessageFixture.sections.find((s) => s.id === "messages")?.empty?.title === "当天未形成可引用消息证据",
  historicalEmptySaysExcluded:
    historicalMessageFixture.sections.find((s) => s.id === "messages")?.empty?.title.includes("旧消息已排除") === true,
  partialSourceIsExposed: partialMessageFixture.messageSourceState === "healthy" && partialMessageFixture.messageSourceStatus === "部分可用",
};

export const dailyViewContract = {
  /* ---- 门禁口径：全站唯一来源，信息缺失不得被当成"放行" ---- */
  gateMissingIsNeutralNotReady: gateView(undefined).tone === "neutral",
  gateMissingSaysUnrecorded: gateView(undefined).label === "状态还没出来",
  gateFreshnessReasonIsMapped:
    gateView({ recommendation_allowed: false, status: "blocked", reasons: ["freshness_not_ready"] }).label ===
    "行情还不够新",
  gateCircuitBreakerReasonIsMapped:
    gateView({ recommendation_allowed: false, status: "blocked", reasons: ["circuit_breaker_daily"] }).label ===
    "系统在冷静期",
  gateResearchDisplayIsWarnNotReady:
    gateView({ recommendation_allowed: true, status: "research_display", reasons: ["research_display_override"] })
      .tone === "warn",
  gateExplicitAllowIsOk: gateView({ recommendation_allowed: true, status: "ready", reasons: [] }).tone === "ok",
  gateUnknownReasonFallsBackToObserve:
    gateView({ recommendation_allowed: false, status: "blocked", reasons: ["something_new"] }).label ===
    "先观察，别急",

  /* ---- 页签必须覆盖全部正文分段（原 bug：候选段无入口） ---- */
  sectionsCoverEveryTab: view.sections.map((section) => section.id).join("|") === TODAY_SECTION_IDS.join("|"),
  sectionsAreThree: view.sections.length === 3,
  unknownHashFallsBackToFirstSection: resolveTodaySection("#nope") === DEFAULT_TODAY_SECTION,
  knownHashResolves: resolveTodaySection("#discussion") === "discussion",

  /* ---- 候选名与就绪判定 ---- */
  repeatedSymbolPrefixIsRemoved: view.candidates[0].name === "宁德时代",
  singleSymbolPrefixIsRemoved: view.candidates[1].name === "招商银行",
  readyCandidateIsMarkedReady: view.candidates[0].ready === true,
  frozenTimestampPassesIntoCandidateView:
    buildDailyView({ ...dailyViewFixture, frozen_at: "2026-09-11T09:15:00+08:00" }).frozenAt === "2026-09-11T09:15:00+08:00",
  legacyParameterSnapshotIsUnverified:
    parameterSnapshotView({ ...dailyViewFixture, frozen_at: "2026-09-11T09:15:00+08:00" }).label === "参数快照待生成 · 未验证",
  realParameterSnapshotShowsItsEffectiveDateAndFingerprint:
    parameterSnapshotView({ ...dailyViewFixture, parameter_snapshot: { version: "test-version", effective_from: "2026-09-01", fingerprint: "a".repeat(64) } }).label === "参数快照已冻结生效 · test-version · 生效于 2026-09-01 · 指纹 aaaaaaaaaaaa",
  parameterSnapshotDoesNotInventFutureExpiry:
    !parameterSnapshotView({ ...dailyViewFixture, parameter_snapshot: { version: "test-version", effective_from: "2026-09-01", fingerprint: "a".repeat(64) } }).label.includes("冻结至"),
  invalidParameterFingerprintIsUnverified:
    parameterSnapshotView({ ...dailyViewFixture, parameter_snapshot: { version: "test-version", effective_from: "2026-09-01", fingerprint: "fake" } }).label.includes("未验证"),
  futureParameterSnapshotIsUnverified:
    parameterSnapshotView({ ...dailyViewFixture, parameter_snapshot: { version: "test-version", effective_from: "2026-09-12", fingerprint: "a".repeat(64) } }).label.includes("未验证"),
  parameterIdentityPassesIntoCandidateView:
    buildDailyView({ ...dailyViewFixture, parameter_snapshot: { version: "test-version", effective_from: "2026-09-01", fingerprint: "a".repeat(64) } }).parameterSnapshot.label.includes("test-version"),
  invalidatedCandidateIsNeverReadyDespitePreviousEvidence:
    buildDailyView({ ...dailyViewFixture, candidate_changes: [{ symbol: "300750", display_name: "宁德时代", status: "invalidated" }] }).candidates[0].ready === false,
  intradayDifferencePassesIntoCandidateView:
    buildDailyView({ ...dailyViewFixture, candidate_changes: [{ symbol: "600001", display_name: "测试", status: "added" }] }).candidateChanges?.[0].status === "added",
  candidateWithoutEvidenceIsNotReady: view.candidates[1].ready === false,
  chainIsWarnWhenPartiallyReady: view.chain.tone === "warn",
  chainDetailReportsRatio: view.chainDetail.includes("1/2"),
  keyMetricPrefersRet20: view.candidates[0].keyMetric === "20日涨幅 +18.4%",
  legacyTechnicalMetricsDoNotBorrowLatestQuoteSource:
    buildDailyView({ ...dailyViewFixture, candidates: [{ ...dailyViewFixture.candidates[0], data_source: "最新报价源", data_fetched_at: "2026-09-11T15:30:00+08:00" }] }).candidates[0].technicalProvenance?.summary.includes("待核验") === true,
  frozenTechnicalSourceSurvivesQuoteRefresh:
    buildDailyView({ ...dailyViewFixture, candidates: [{ ...dailyViewFixture.candidates[0], data_source: "最新报价源", data_fetched_at: "2026-09-11T15:30:00+08:00", technical_basis: {
      source: "原研究源", as_of: "2026-09-11T10:00:00+08:00", precision: "timestamp", timestamp_source: "provider", research_date: "2026-09-11",
      parameter_snapshot: { version: "v1", effective_from: "2026-09-01", fingerprint: "a".repeat(64) }, facts: [],
    } }] }).candidates[0].technicalProvenance?.detail.includes("原研究源 · 2026-09-11T10:00:00+08:00") === true,
  futureTechnicalSourceIsNotPresentedAsVerified:
    buildDailyView({ ...dailyViewFixture, candidates: [{ ...dailyViewFixture.candidates[0], technical_basis: {
      source: "未来来源", as_of: "2026-09-12T10:00:00+08:00", precision: "timestamp", timestamp_source: "provider", research_date: "2026-09-11",
      parameter_snapshot: { version: "v1", effective_from: "2026-09-01", fingerprint: "a".repeat(64) }, facts: [],
    } }] }).candidates[0].technicalProvenance?.summary.includes("待核验") === true,
  dailyTechnicalSourceDoesNotInventClockTime:
    buildDailyView({ ...dailyViewFixture, candidates: [{ ...dailyViewFixture.candidates[0], technical_basis: {
      source: "原日线源", as_of: "2026-09-11", precision: "day", timestamp_source: "frame.date", research_date: "2026-09-11",
      parameter_snapshot: { version: "v1", effective_from: "2026-09-01", fingerprint: "a".repeat(64) }, facts: [],
    } }] }).candidates[0].technicalProvenance?.detail.includes("2026-09-11（日线）") === true,

  /* ---- 诚实回退：数据缺失不伪装成 0 ---- */
  missingVariantSuiteSaysUnrecorded:
    buildDailyView({ ...dailyViewFixture, variant_suite: undefined }).variantCoverageText === "覆盖率未记录",
  presentVariantSuiteShowsRealCoverage:
    buildDailyView({ ...dailyViewFixture, variant_suite: variantSuiteFixture }).variantCoverageText ===
    "4412/5597 · 78.8%",

  /* ---- 空态与边界 ---- */
  emptyCandidatesKeepSectionEmptyReason:
    buildDailyView({ ...dailyViewFixture, candidates: [], debates: [], messages: [] }).sections[0].empty !== null,
  emptyCandidatesMakeChainNeutral:
    buildDailyView({ ...dailyViewFixture, candidates: [], debates: [], messages: [] }).chain.tone === "neutral",
  emptyCandidatesCountIsZero: buildDailyView({ ...dailyViewFixture, candidates: [] }).sections[0].count === "0 个",
  emptyCandidatesHaveNoRows: buildDailyView({ ...dailyViewFixture, candidates: [] }).candidates.length === 0,

  /* ---- 其他派生 ---- */
  gateIsWarnForBlockedSnapshot: view.gate.tone === "warn",
  crossMarketThemeIsParsed: view.crossMarket !== null && view.crossMarket.theme.includes("海外储能需求"),
  phaseLaneAlwaysHasThreeSlots: view.phaseLanes.length === 3,
  unproducedPhaseIsFlagged: view.phaseLanes[2].produced === false,
  sourceCoverageOnlyKeepsCoverageLines: view.sourceCoverage.length === 2,
  messageKeepsSourceUrl: view.messages[0].sourceUrl === "https://example.test/news/1",
  bullishMessageIsToneOk: view.messages[0].impactTone === "ok",
  historicalSnapshotIsFlagged:
    buildDailyView({ ...dailyViewFixture, meta: { historical: true, stale: true } }).isHistorical === true,
  symbolNamesJoinsCodeAndName:
    symbolNames(["300750"], [{ symbol: "300750", display_name: "300750 300750 宁德时代" }]) ===
    "300750 宁德时代",

  /* ---- topCandidateScore：缺分不兜 0（与候选表 scoreText 的「—」口径一致）---- */
  topScorePicksMaximum: topCandidateScore([{ score: 61.2 }, { score: 88.5 }, { score: 70 }]) === 88.5,
  topScoreOfSingle: topCandidateScore([{ score: 42 }]) === 42,
  topScoreEmptyIsNull: topCandidateScore([]) === null,
  // 关键：全部缺分时必须 null，不能是 0 —— 否则 KPI 卡会写「最高 0.0 分」
  topScoreAllMissingIsNull:
    topCandidateScore([{ score: Number.NaN }, { score: undefined as unknown as number }]) === null,
  topScoreIgnoresMissingRows:
    topCandidateScore([{ score: Number.NaN }, { score: 55 }]) === 55,
  // 真的 0 分是有效分数，必须与「缺分」区分开
  topScoreKeepsRealZero: topCandidateScore([{ score: 0 }]) === 0,
  topScoreInfinityIgnored: topCandidateScore([{ score: Number.POSITIVE_INFINITY }, { score: 3 }]) === 3,
};
