// 每日研究的「展示模型」层。
//
// 为什么单独有这一层：快照字段是**服务端契约**，如果让每个页面各自去 if/fallback，
// 同一件事就会在不同页显示成不同结论 —— 例如门禁在复盘页说「仅供观察」、在推荐页却说
// 「已放行」；候选名在一处走了去重、在另一处没走，于是又冒出 "300750 300750"。
//
// 这里把原始 AqspSnapshot **只解析一次**，产出页面直接可渲染的结构；
// 判断逻辑因此只有一份，页面退化成纯渲染。新增模块时只要改这里，不会漏掉某个入口。
import { isAqspSnapshotStale } from "./snapshot-freshness";
import type {
  AqspAgentResult,
  AqspCandidate,
  AqspCandidateChange,
  AqspCrossMarket,
  AqspMarketContext,
  AqspMessage,
  AqspPhase,
  AqspRecommendationGate,
  AqspResearchChain,
  AqspSnapshot,
  AqspUniverse,
  AqspVariant,
} from "@/types/aqsp";
import {
  candidateName,
  candidateResearchReady,
  historicalVariantCount,
  latestVariantDate,
  messagesForCandidate,
  sourceCoverageLines,
} from "./candidate-chain";
import {
  gatePresentation,
  isCurrentEmptyObservation,
  latestReviewDate,
  messageSourceState,
  messageSourceUrl,
  snapshotConclusion,
  type MessageSourceState,
} from "./research-view";
import { asArray, asRecord, asString } from "./safe";
import { gateReasonLabel, strategyListLabel } from "./display-labels";

/** 统一的语气档：ok=可推进 / warn=需注意 / neutral=信息缺失。 */
export type Tone = "ok" | "warn" | "neutral";

export interface ToneView {
  tone: Tone;
  /** 一句话结论，用于标题位。 */
  label: string;
  /** 补充说明，用于正文位。 */
  detail: string;
}

export interface EmptyView {
  title: string;
  detail: string;
}

/** 页签 / 段内导航与正文共用同一份定义，避免"加了模块却漏了入口"。 */
export interface SectionView {
  id: TodaySectionId;
  number: string;
  label: string;
  tabLabel: string;
  description: string;
  count: string;
  empty: EmptyView | null;
}

export interface MetricView {
  key: string;
  label: string;
  value: string;
}

/**
 * 「今日」页的页签目录 —— 静态单一来源。
 *
 * 页签只放"细节"三类；回答"今天能不能动"的结论与门禁不放进页签，
 * 而是常驻在页面头部，任何页签下都第一眼可见。
 */
export const TODAY_SECTION_CATALOGUE = [
  { id: "candidates", number: "01", label: "今日关注", tabLabel: "今日关注", description: "AI 挑的几只 · 白话理由" },
  { id: "messages", number: "02", label: "为什么", tabLabel: "为什么", description: "相关消息与影响" },
  { id: "discussion", number: "03", label: "多空观点", tabLabel: "多空", description: "看多还是看空" },
] as const;

export type TodaySectionId = (typeof TODAY_SECTION_CATALOGUE)[number]["id"];

export const TODAY_SECTION_IDS = TODAY_SECTION_CATALOGUE.map((section) => section.id) as readonly TodaySectionId[];

export const DEFAULT_TODAY_SECTION: TodaySectionId = "candidates";

/** hash（#candidates）→ 合法的段 id；无法识别时回到首段。 */
export function resolveTodaySection(raw: string): TodaySectionId {
  const value = raw.replace(/^#/, "").trim();
  return TODAY_SECTION_IDS.includes(value as TodaySectionId) ? (value as TodaySectionId) : DEFAULT_TODAY_SECTION;
}

/** 候选行：候选研究表与推荐清单共用，保证两处口径完全一致。 */
export interface CandidateRow {
  symbol: string;
  name: string;
  score: number;
  scoreText: string;
  status: string;
  evidence: string;
  /** 消息证据 + 讨论 + 链路确认三者齐备，才允许进入纸面复核。 */
  ready: boolean;
  strategies: string;
  keyMetric: string;
  messageCount: number;
  firstMessageTitle: string;
  debateRounds: number | null;
  debateConclusion: string;
  variantCount: number;
  nextStep: string;
  context: string;
  reasons: readonly string[];
  metrics: readonly MetricView[];
  breakdown: readonly string[];
  provenance: string;
  technicalProvenance?: { summary: string; detail: string };
  coverageNote?: string;
}

export interface MessageRow {
  key: string;
  title: string;
  summary: string;
  category: string;
  impact: string;
  impactTone: Tone;
  eventType: string;
  publishedAt: string;
  source: string;
  sourceUrl: string;
  sectors: readonly string[];
  transmissionPath: readonly string[];
  transmissionHypothesis: string;
  validation: readonly string[];
  invalidation: readonly string[];
}

export interface PhaseLaneView {
  id: string;
  label: string;
  status: string;
  candidateCount: number;
  overlapSymbols: number;
  note: string;
  produced: boolean;
}

export interface CrossMarketView {
  theme: string;
  strength: string;
  watch: string;
  confirm: string;
  invalid: string;
}

/** 消息证据段要用的市场背景（比页首的「四段式」更完整，含原始条目）。 */
export interface CrossMarketLinkView {
  ruleId: string;
  theme: string;
  action: string;
  summary: string;
  sourceTitle: string;
}

export interface MarketContextView {
  status: string;
  overview: string;
  summaryLines: readonly string[];
  crossMarket: readonly CrossMarketLinkView[];
  warnings: readonly string[];
}

export interface DailyView {
  date: string;
  dateLabel: { day: string; weekday: string };
  generatedAt: string;
  frozenAt?: string;
  parameterSnapshot: ToneView;
  candidateChanges?: readonly AqspCandidateChange[];
  isHistorical: boolean;

  conclusion: string;
  /** 门禁/推荐状态：全站唯一口径。 */
  gate: ToneView;
  /** 研究链是否闭环（候选 → 消息 → 讨论 → 复核）。 */
  chain: ToneView;
  chainDetail: string;

  candidates: readonly CandidateRow[];
  messages: readonly MessageRow[];
  /** 消息来源原始状态（后端 `message_status`），空态与来源行共用。 */
  messageSourceStatus: string;
  /** 三档判读：healthy / historical / failed / unknown —— 见 research-view。 */
  messageSourceState: MessageSourceState;
  debates: readonly AqspAgentResult[];
  sections: readonly SectionView[];

  /** 当天是否有实时产物；false 时不应用历史数据顶替。 */
  hasLiveContent: boolean;
  /** 当前日期没有任何候选/消息且门禁未放行 —— 用于「当天暂无产物」提示。 */
  isEmptyObservation: boolean;
  previousReviewDate: string;

  phaseLanes: readonly PhaseLaneView[];
  universe: AqspUniverse | null;
  coverageText: string;
  crossMarket: CrossMarketView | null;
  marketContext: MarketContextView | null;
  /** 消息采集侧的数据告警，空态里用于说明"为什么没有可引用证据"。 */
  marketWarnings: readonly string[];
  sourceCoverage: readonly string[];
  researchChain: AqspResearchChain | null;
  variants: readonly AqspVariant[];
  variantLatestDate: string;
  /** 数据缺失时的诚实提示，避免把 "0/0" 当成真实覆盖率。 */
  variantCoverageText: string;
}

const MARKET_PHASES = [
  { id: "pre", label: "盘前", keywords: ["盘前", "pre_market", "pre-market"] },
  { id: "intraday", label: "盘中", keywords: ["盘中", "intraday"] },
  { id: "post", label: "盘后", keywords: ["盘后", "post_market", "post-market"] },
] as const;

/** 与展示无关的纯文本工具：去重、截断。 */
export function unique(values: readonly string[] | undefined, limit = 4): string[] {
  return Array.from(new Set((values ?? []).map((value) => value.trim()).filter(Boolean))).slice(0, limit);
}

/** 把一批代码转成"代码 名称"的紧凑文本；只需要 symbol + display_name 两个字段。 */
export function symbolNames(
  symbols: readonly string[],
  candidates: readonly Pick<AqspCandidate, "symbol" | "display_name">[],
): string {
  const names = new Map(candidates.map((candidate) => [candidate.symbol, candidateName(candidate)]));
  return symbols.map((symbol) => (names.get(symbol) ? `${symbol} ${names.get(symbol)}` : symbol)).join(" · ");
}

/**
 * 候选最高分；**没有任何一行给出有限分数时返回 null**，绝不兜成 0。
 *
 * 为什么必须返回 null：KPI 卡片原来写 `reduce((max, row) => Math.max(max, row.score ?? 0), 0)`，
 * 当候选行缺 score（后端部分载荷）时整块显示「最高 0.0 分」——而同一批候选在候选表里
 * 逐行显示的是「—」。同一个数字在两处给出相反说法，且 0.0 分是编出来的。
 * 与 `CandidateRow.scoreText` 的 `Number.isFinite` 口径保持一致。
 */
export function topCandidateScore(rows: readonly Pick<CandidateRow, "score">[]): number | null {
  let top: number | null = null;
  for (const row of rows) {
    if (!Number.isFinite(row.score)) continue;
    if (top === null || row.score > top) top = row.score;
  }
  return top;
}

/**
 * 门禁状态的唯一判定入口。
 * 先走 research-view 的 gatePresentation 得到分支，再只在这里做一次文案映射。
 */
export function gateView(gate: AqspRecommendationGate | undefined): ToneView {
  const presentation = gatePresentation(gate);
  if (presentation === "unavailable") {
    return {
      tone: "neutral",
      label: "状态还没出来",
      detail: "还没拿到推荐状态，先只看能核实的数据。",
    };
  }
  if (presentation === "ready") {
    return {
      tone: "ok",
      label: "可以细看",
      detail: "结果可以细看，但不会自动下单。",
    };
  }
  const reason = gate?.reasons?.[0] ?? "";
  if (gate?.status === "research_display" || reason.startsWith("research_display")) {
    return {
      tone: "warn",
      label: "只供研究参考",
      detail: "标记为研究参考，不进正式推荐。",
    };
  }
  if (reason.startsWith("freshness_not_ready")) {
    return {
      tone: "warn",
      label: "行情还不够新",
      detail: "行情或消息还不够新，先当研究参考。",
    };
  }
  if (reason.startsWith("circuit_breaker")) {
    return {
      tone: "warn",
      label: "系统在冷静期",
      detail: "熔断冷静期里不推新票，信号仅供参考。",
    };
  }
  return {
    tone: "warn",
    label: "先观察，别急",
    detail: reason ? `未放行原因：${gateReasonLabel(reason)}` : "当前结果先观察，不进正式推荐。",
  };
}

function buildPhaseLanes(phases: readonly AqspPhase[]): PhaseLaneView[] {
  return MARKET_PHASES.map((phase) => {
    const record = phases.find((item) => {
      const text = `${item.task_id} ${item.label}`.toLowerCase();
      return phase.keywords.some((keyword) => text.includes(keyword.toLowerCase()));
    });
    return {
      id: phase.id,
      label: phase.label,
      status: record?.status || "未产出",
      candidateCount: record?.candidate_count ?? 0,
      overlapSymbols: record?.overlap_symbols ?? 0,
      produced: Boolean(record),
      note: record
        ? `候选 ${record.candidate_count} · 重叠 ${record.overlap_symbols}${
            record.status === "复用盘中结果" ? " · 未形成独立复盘" : " · 独立产出"
          }`
        : "未产出独立数据段",
    };
  });
}

function buildCrossMarket(link: AqspCrossMarket | undefined): CrossMarketView | null {
  if (!link) return null;
  return {
    theme: [link.theme, link.action].filter(Boolean).join(" · ") || link.summary || "暂无跨市主线",
    strength: link.strength || "",
    watch: unique([...link.affected_sectors, ...link.transmission_path], 3).join(" → ") || "等待产业链传导信号",
    confirm: unique(link.validation_signals, 2).join("；") || "暂无确认信号",
    invalid: unique(link.invalidation_signals, 2).join("；") || "暂无失效信号",
  };
}

function buildMarketContext(context: AqspMarketContext | null): MarketContextView | null {
  if (!context) return null;
  return {
    status: context.status,
    overview: context.overview,
    summaryLines: context.summary_lines,
    crossMarket: context.cross_market.map((link) => ({
      ruleId: link.rule_id,
      theme: link.theme,
      action: link.action,
      summary: link.summary,
      sourceTitle: link.source_title,
    })),
    warnings: context.warnings,
  };
}

function buildCandidateRows(snapshot: AqspSnapshot): CandidateRow[] {
  const debates = new Map(snapshot.debates.map((debate) => [debate.symbol, debate]));
  return snapshot.candidates.map((candidate) => {
    const symbol = candidate.symbol;
    const messages = messagesForCandidate(snapshot.messages, symbol);
    const debate = debates.get(symbol);
    const metrics = (candidate.technical_metrics ?? []).map((metric) => ({
      key: metric.key,
      label: metric.key === "close" ? "快照现价（单独更新）" : metric.label,
      value: metric.value,
    }));
    const basis = candidate.technical_basis;
    const validDay = basis?.precision === "day" && /^\d{4}-\d{2}-\d{2}$/.test(basis.as_of)
      && Number.isFinite(Date.parse(basis.as_of)) && new Date(Date.parse(basis.as_of)).toISOString().slice(0, 10) === basis.as_of
      && basis.as_of <= snapshot.selected_date;
    const validTimestamp = basis?.precision === "timestamp" && /(?:Z|[+-]\d{2}:\d{2})$/.test(basis.as_of)
      && Number.isFinite(Date.parse(basis.as_of)) && Date.parse(basis.as_of) <= Date.parse(snapshot.generated_at);
    const sourceRecorded = !!basis?.source && (validDay || validTimestamp)
      && basis.research_date === snapshot.selected_date;
    const technicalProvenance = metrics.some((metric) => metric.key !== "close") ? {
      summary: sourceRecorded ? `冻结研究依据 · ${basis.research_date}` : "冻结研究依据 · 原来源未记录或待核验",
      detail: sourceRecorded
        ? `原行情来源：${basis.source} · ${basis.as_of}${basis.precision === "day" ? "（日线）" : ""}；参数 ${basis.parameter_snapshot?.version || "未记录"}。这些指标随原研究保留，现价刷新不代表指标重算。`
        : "原指标来源与时点未核验，不能用最新报价的时点代替，也不能据此认定当前买卖条件成立。",
    } : undefined;
    const keyMetric =
      metrics.find((metric) => metric.key === "ret20_pct") ?? metrics[0] ?? null;
    return {
      symbol,
      name: candidateName(candidate),
      score: candidate.score,
      scoreText: Number.isFinite(candidate.score) ? candidate.score.toFixed(1) : "—",
      status: candidate.research_status || "状态未记录",
      coverageNote: candidate.coverage_note || "",
      evidence: candidate.evidence_status || "证据未记录",
      ready: !candidate.coverage_note && !(snapshot.candidate_changes ?? []).some(
        (change) => change.symbol === symbol && change.status === "invalidated",
      ) && candidateResearchReady(snapshot, symbol),
      strategies: strategyListLabel(candidate.strategies),
      keyMetric: keyMetric ? `${keyMetric.label} ${keyMetric.value}` : "",
      messageCount: messages.length,
      firstMessageTitle: messages[0]?.title ?? "",
      debateRounds: debate ? debate.round_count : null,
      debateConclusion: debate?.conclusion ?? "",
      variantCount: historicalVariantCount(snapshot, symbol),
      nextStep: candidate.next_step,
      context: candidate.context,
      reasons: candidate.deterministic_reasons,
      metrics,
      technicalProvenance,
      breakdown: candidate.score_breakdown ?? [],
      provenance: [candidate.data_source, candidate.data_fetched_at, candidate.freshness].filter(Boolean).join(" · "),
    };
  });
}

function buildMessageRows(messages: readonly AqspMessage[]): MessageRow[] {
  return messages.map((message, index) => ({
    key: `${message.title}-${message.published_at}-${index}`,
    title: message.title,
    summary: message.summary,
    category: message.category,
    impact: message.impact,
    impactTone: message.impact === "利空" ? "warn" : message.impact === "利好" ? "ok" : "neutral",
    eventType: message.event_type ?? "",
    publishedAt: message.published_at,
    source: message.source,
    sourceUrl: messageSourceUrl(message),
    sectors: unique(message.affected_sectors, 4),
    transmissionPath: unique(message.transmission_path, 4),
    transmissionHypothesis: message.transmission_hypothesis ?? "",
    validation: unique(message.validation_signals, 2),
    invalidation: unique(message.invalidation_signals, 2),
  }));
}

/**
 * 把服务端返回的快照补齐成结构完整、可直接渲染的对象。
 *
 * 为什么需要：页面到处在读 `snapshot.candidates.length` / `available_dates.map`，
 * 任一字段缺失都会直接抛错白屏（而且被 ErrorBoundary 接住后只显示一句"页面加载失败"，
 * 很难定位）。快照由多源聚合而来，不能假设每个数组都在。
 *
 * 归一化只在数据入口做一次（见 useAqspSnapshot），下游都拿到结构完整的对象。
 */
export function normalizeSnapshot(raw: unknown): AqspSnapshot {
  const source = asRecord(raw) as Partial<AqspSnapshot>;
  return {
    ...(source as AqspSnapshot),
    schema_version: asString(source.schema_version),
    generated_at: asString(source.generated_at),
    selected_date: asString(source.selected_date),
    available_dates: asArray<string>(source.available_dates),
    candidates: asArray<AqspCandidate>(source.candidates),
    debates: asArray<AqspAgentResult>(source.debates),
    summaries: asArray<string>(source.summaries),
    source: source.source ?? { effective: "", latest_trade_date: "", lag_days: 0, status: "" },
    coldstart: source.coldstart ?? { status: "", detail: "" },
    stale_after: asString(source.stale_after),
    message_status: asString(source.message_status),
    messages: asArray<AqspMessage>(source.messages),
    market_context: source.market_context ?? null,
    phases: asArray<AqspPhase>(source.phases),
    variants: asArray<AqspVariant>(source.variants),
  };
}

export function parameterSnapshotView(snapshot: AqspSnapshot): ToneView {
  const identity = snapshot.parameter_snapshot;
  if (
    !identity ||
    typeof identity.version !== "string" ||
    !identity.version.trim() ||
    !/^\d{4}-\d{2}-\d{2}$/.test(identity.effective_from) ||
    identity.effective_from > snapshot.selected_date ||
    !/^[0-9a-f]{64}$/.test(identity.fingerprint)
  ) {
    return {
      tone: "neutral",
      label: "参数快照待生成 · 未验证",
      detail: "当前产物未记录完整参数身份，候选冻结时间不能代替参数快照。",
    };
  }
  return {
    tone: "neutral",
    label: `参数快照已冻结生效 · ${identity.version} · 生效于 ${identity.effective_from} · 指纹 ${identity.fingerprint.slice(0, 12)}`,
    detail: `参数指纹 SHA256 ${identity.fingerprint}；来自候选生成时的配置和运行权重。`,
  };
}

export function buildDailyView(snapshot: AqspSnapshot): DailyView {
  const candidates = buildCandidateRows(snapshot);
  const messages = buildMessageRows(snapshot.messages);
  const messageSource = messageSourceState(snapshot.message_status);
  const chain = snapshot.research_chain ?? null;
  const readyCount = candidates.filter((row) => row.ready).length;
  const total = candidates.length;

  const sourceGate = gateView(snapshot.recommendation_gate);
  const gate: ToneView = snapshot.meta?.historical
    ? { tone: "neutral", label: "历史记录 · 仅供回看", detail: `以下为 ${snapshot.selected_date} 当时记录，不表示当前推荐状态。` }
    : isAqspSnapshotStale(snapshot) && sourceGate.tone === "ok"
      ? { tone: "warn", label: "快照过期 · 仅供观察", detail: "现有记录保留供研究，重新取得有效快照前不作为当前放行依据。" }
      : sourceGate;

  const chainView: ToneView =
    total === 0
      ? { tone: "neutral", label: "当天没有候选", detail: "当前没有通过数据质量与短线筛选的对象。" }
      : readyCount === total
        ? { tone: "ok", label: "依据已齐全", detail: "候选、相关消息、多空讨论都看过了。" }
        : {
            tone: "warn",
            label: "依据还没齐",
            detail: `${readyCount}/${total} 个候选材料已齐，其余先观察。`,
          };

  const chainDetail =
    total === 0
      ? "当前没有候选，无需再看。"
      : readyCount === total
        ? "候选、相关消息、多空讨论都看过了。"
        : `${candidates.filter((row) => row.debateRounds !== null).length}/${total} 个候选有多空讨论，${
            candidates.filter((row) => row.messageCount > 0).length
          }/${total} 个有可引用消息；其余先观察。`;

  const universe = snapshot.universe ?? null;
  const coverageText =
    universe?.coverage_pct == null ? "—" : `${(universe.coverage_pct * 100).toFixed(1)}%`;

  const variants = snapshot.variants ?? [];
  const suite = snapshot.variant_suite;
  const variantCoverageText =
    suite && (suite.supported_symbols > 0 || suite.selected_symbols > 0)
      ? `${suite.selected_symbols}/${suite.supported_symbols} · ${(suite.coverage_pct * 100).toFixed(1)}%`
      : "覆盖率未记录";

  const isEmptyObservation = isCurrentEmptyObservation(snapshot);

  // 各页签的「计数 + 空态原因」只在这里定义一次；页签栏与正文读同一份。
  const sectionContent: Record<TodaySectionId, { count: string; empty: EmptyView | null }> = {
    candidates: {
      count: `${total} 个`,
      empty:
        total === 0
          ? {
              title: "当天没有候选",
              detail: "当前没有通过数据质量与短线筛选的对象，不用历史候选填充。",
            }
          : null,
    },
    messages: {
      // 🔴 消息源失败时计数不能报成「0 条」—— 0 会被读成「跑过了、确实没有」。
      count:
        messages.length === 0 && messageSource === "failed"
          ? "条数未知"
          : `${messages.length} 条`,
      empty:
        messages.length === 0
          ? messageSource === "failed"
            ? {
                title: `消息来源未取到 · ${snapshot.message_status}`,
                detail:
                  "这不是「今天确实没有可引用消息」，而是消息雷达本身没产出/没取到。" +
                  "空态不代表当日无事件，先修消息刷新再看。",
              }
            : messageSource === "historical"
              ? {
                  title: `旧消息已排除 · ${snapshot.message_status}`,
                  detail: "产物里的消息不属于当日，已按短线窗口剔除；这不代表当日没有消息。",
                }
              : messageSource === "unknown"
                ? {
                    title: "消息来源状态未记录",
                    detail:
                      "产物没有记录消息来源状态，无法区分「确实为空」与「没取到」；按未知处理。",
                  }
                : {
                    title: "当天未形成可引用消息证据",
                    detail:
                      snapshot.market_context?.summary_lines?.[0] ||
                      snapshot.message_status ||
                      "消息产物未提供可展示事件。",
                  }
          : null,
    },
    discussion: {
      count: `${snapshot.debates.length} 条`,
      empty:
        snapshot.debates.length === 0
          ? {
              title: "当天讨论未启动",
              detail: "缺少带原文链接的个股级支持、反证与可证伪条件，因此不生成模板化讨论。",
            }
          : null,
    },
  };

  const sections: SectionView[] = TODAY_SECTION_CATALOGUE.map((section) => ({
    ...section,
    ...sectionContent[section.id],
  }));

  return {
    date: snapshot.selected_date,
    dateLabel: formatDateParts(snapshot.selected_date),
    generatedAt: snapshot.generated_at,
    frozenAt: snapshot.frozen_at ?? "",
    parameterSnapshot: parameterSnapshotView(snapshot),
    candidateChanges: snapshot.candidate_changes ?? [],
    isHistorical: snapshot.meta?.historical ?? false,
    conclusion: snapshotConclusion(snapshot),
    gate,
    chain: chainView,
    chainDetail,
    candidates,
    messages,
    messageSourceStatus: snapshot.message_status,
    messageSourceState: messageSource,
    debates: snapshot.debates,
    sections,
    hasLiveContent: total > 0 || messages.length > 0 || snapshot.debates.length > 0,
    isEmptyObservation,
    previousReviewDate: latestReviewDate(snapshot),
    phaseLanes: buildPhaseLanes(snapshot.phases ?? []),
    universe,
    coverageText,
    crossMarket: buildCrossMarket(snapshot.market_context?.cross_market?.[0]),
    marketContext: buildMarketContext(snapshot.market_context),
    marketWarnings: snapshot.market_context?.warnings ?? [],
    sourceCoverage: sourceCoverageLines(snapshot),
    researchChain: chain,
    variants,
    variantLatestDate: latestVariantDate(snapshot),
    variantCoverageText,
  };
}

function formatDateParts(date: string): { day: string; weekday: string } {
  const value = new Date(`${date}T00:00:00+08:00`);
  if (Number.isNaN(value.getTime())) return { day: date, weekday: "" };
  return {
    day: new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit" }).format(value),
    weekday: new Intl.DateTimeFormat("zh-CN", { weekday: "short" }).format(value),
  };
}
