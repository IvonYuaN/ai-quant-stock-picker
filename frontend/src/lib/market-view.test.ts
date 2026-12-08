// 市场环境展示模型的契约断言（由 npm test 真正执行）。
//
// 重点覆盖三件容易错的事：
//   1. "接口失败"与"数据源没覆盖"必须可区分（sectionAvailability 全 false vs 部分 true）
//   2. 涨跌比在分母为 0 时返回 null，不能伪装成 0
//   3. 行业涨跌幅可能是 "-" 占位串，必须归一成 null 而不是 NaN
import type { GlobalIndex, IndexQuote, IndustryData, MarketOverview, ShortTermEmotion, TurnoverStock } from "./api";
import { buildMarketView, marketStripSummary, sectionAvailability, sectorFlowHeadTail, type MarketInput } from "./market-view";

const indicesFixture = [
  { name: "上证指数", price: 3210.5, change_pct: 0.82, change_amt: 26.1 },
  { name: "深证成指", price: 10120.3, change_pct: -0.31, change_amt: -31.4 },
] satisfies IndexQuote[];

const globalFixture = [
  { key: "DJI", name: "道琼斯", region: "美股", price: 42100.2, change_pct: 0.45 },
  { key: "HSI", name: "恒生指数", region: "港股", price: 19200.0, change_pct: null },
] satisfies GlobalIndex[];

const overviewFixture = {
  sentiment: {
    up: 3200,
    down: 1500,
    flat: 210,
    coverage_complete: true,
    total: 4910,
    source: "东方财富全A逐只行情宽度",
    as_of: "2026-09-11T15:00:00+08:00",
    latest_source_at: "2026-09-11T15:00:03+08:00",
    zt: 88,
    zt_real: 72,
    dt: 6,
    dt_real: 4,
    active: "偏高",
    breadth: "偏强",
    speculation: "活跃",
    date: "2026-09-11",
  },
  sectors: [
    { name: "电池", pct: 3.2, net: 12.5e8, inflow: 30e8, outflow: 17.5e8, firms: 62 },
    { name: "银行", pct: 0.4, net: 2.1e8, inflow: 8e8, outflow: 5.9e8, firms: 42 },
    { name: "地产", pct: -2.1, net: -9.8e8, inflow: 4e8, outflow: 13.8e8, firms: 88 },
  ],
  updated: "2026-09-11 15:30",
} satisfies MarketOverview;

/**
 * 源失败时后端返回的**真实形状**：`sentiment: {}`（不是 null）。
 * 前端 `?? 0` 会把每个字段兜成 0，必须当「没数据」而不是「全市场平盘」。
 */
const emptySentiment = {
  up: 0,
  down: 0,
  flat: 0,
  zt: 0,
  zt_real: 0,
  dt: 0,
  dt_real: 0,
  active: "",
  breadth: "",
  speculation: "",
  date: "",
} satisfies MarketOverview["sentiment"];

const emotionFixture = {
  date: "2026-09-11",
  zt_count: 88,
  dt_count: 6,
  zb_count: 22,
  max_boards: 5,
  lianban_count: 17,
  ladder: [
    { boards: 2, count: 11, plus: false },
    { boards: 3, count: 4, plus: false },
    { boards: 5, count: 2, plus: true },
  ],
  lianban_stocks: [
    {
      code: "300750",
      name: "宁德时代",
      boards: 2,
      price: 218.2,
      pct: 10.0,
      amount: 42e8,
      float_cap: 9600e8,
      industry: "电池",
    },
  ],
  seal_rate: 0.8,
  break_rate: 0.2,
  promotion_rate: 0.35,
  yzt_count: 60,
} satisfies ShortTermEmotion;

const turnoverFixture = [
  {
    code: "300750",
    name: "宁德时代",
    price: 218.2,
    pct: 10.0,
    amount: 42e8,
    mcap: 9600e8,
    float_cap: 8600e8,
    industry: "电池",
  },
] satisfies TurnoverStock[];

const industryFixture = {
  top: [{ rank: 1, name: "电池", change_pct: 3.2, code: "BK1033", up_count: 55, down_count: 7, as_of: "2026-09-11T15:00:00+08:00" }],
  // 后端可能给出 "-" 这类占位串，必须归一成 null
  bottom: [{ rank: 100, name: "地产", change_pct: "-", code: "BK0451", up_count: 8, down_count: 80, as_of: "2026-09-11T15:00:00+08:00" }],
  total: 100,
} satisfies IndustryData;

const fullInput: MarketInput = {
  indices: indicesFixture,
  global: globalFixture,
  overview: overviewFixture,
  emotion: emotionFixture,
  turnover: turnoverFixture,
  turnoverUpdated: "2026-09-11 15:32",
  industry: industryFixture,
};

const full = buildMarketView(fullInput);

function breadthWith(patch: Record<string, unknown>) {
  return buildMarketView({ overview: { ...overviewFixture,
    sentiment: { ...overviewFixture.sentiment, ...patch } as MarketOverview["sentiment"] } }).breadth;
}

export const marketViewContract = {
  /* ---- 指数与外围 ---- */
  indicesAreMapped: full.indices.length === 2 && full.indices[0].name === "上证指数",
  indexKeepsSignedChange: full.indices[1].changePct === -0.31,
  globalKeepsNullChange: full.global[1].changePct === null,

  /* ---- 涨跌家数 ---- */
  breadthIsMapped: full.breadth !== null && full.breadth.up === 3200,
  breadthUsesRealLimitCounts: full.breadth?.ztReal === 72 && full.breadth?.dtReal === 4,
  breadthRatioIsComputed: full.breadth?.upDownRatio !== null && Math.abs((full.breadth?.upDownRatio ?? 0) - 3200 / 1500) < 1e-9,
  // 分母为 0 时必须是 null，不能伪装成 0
  breadthRatioIsNullWhenNoDecliners: buildMarketView({
    overview: { ...overviewFixture, sentiment: { ...overviewFixture.sentiment, down: 0 } },
  }).breadth?.upDownRatio === null,
  breadthIsNullWithoutSentiment: buildMarketView({ overview: null }).breadth === null,
  legacyTop100CannotBecomeMarketDirection: (() => {
    const overview = { ...overviewFixture, sentiment: { ...emptySentiment,
      up: 100, down: 0, breadth: "冰点", date: "2026-10-29" } };
    const view = buildMarketView({ overview, indices: indicesFixture });
    const strip = marketStripSummary(view);
    return view.breadth === null && strip?.tone === "neutral" && strip.headline.includes("市场宽度未取得");
  })(),
  incompleteOrUnverifiableBreadthIsUnavailable: [
    { coverage_complete: false }, { coverage_complete: undefined }, { source: undefined },
    { source: "涨停池" }, { total: undefined }, { total: 100 }, { total: -1 },
    { up: true }, { up: "3200" }, { down: -1 }, { flat: 0.5 }, { up: NaN }, { total: Infinity },
    { as_of: undefined }, { as_of: "2026-09-11" }, { as_of: "2026-09-11T15:00:00" },
    { latest_source_at: "2026-09-11T14:59:00+08:00" },
  ].every((patch) => breadthWith(patch) === null),
  breadthKeepsIndependentSourceTimeAndCoverage: full.breadth?.asOf === overviewFixture.sentiment.as_of &&
    full.breadth.total === 4910 && full.breadth.source === overviewFixture.sentiment.source,

  /* ---- 板块资金：头尾按净额符号分区 ----
   * 🔴 原来的期望是 `sectorsTop.length === 3`（三行全进流入榜），但那把
   * **净额 −9.8 亿的「地产」也算进了「资金净流入前列」** —— 断言本身在编码 bug。
   * 现在只收 `net > 0`：电池 12.5e8 / 银行 2.1e8 进流入榜，地产 −9.8e8 进流出榜。
   */
  sectorsTopTakesHead: full.sectorsTop.length === 2 && full.sectorsTop[0].name === "电池",
  sectorsTopExcludesNegativeNet: full.sectorsTop.every((row) => row.net > 0),
  sectorsBottomIsReversed: full.sectorsBottom[0].name === "地产",
  sectorsBottomExcludesPositiveNet: full.sectorsBottom.every((row) => row.net < 0),

  /* ---- 短线情绪 ---- */
  emotionIsMapped: full.emotion !== null && full.emotion.ztCount === 88,
  emotionLadderIsMapped: full.emotion?.ladder.length === 3 && full.emotion?.ladder[2].plus === true,
  emotionKeepsRates: full.emotion?.sealRate === 0.8 && full.emotion?.breakRate === 0.2,
  emotionIsNullWithoutDate: buildMarketView({
    emotion: { ...emotionFixture, date: "" },
  }).emotion === null,
  emotionLianbanIsMapped: full.emotion?.lianbanStocks[0].code === "300750",
  // 🔴 取数失败/部分载荷不得被 ?? 0 兜成「涨停0家·最高0板」——必须整块 unavailable。
  // 与 buildBreadth 的 fail-closed 对称：count 类字段必须是非负安全整数。
  emotionIsNullOnMissingCounts: [
    { zt_count: undefined }, { dt_count: undefined }, { zb_count: undefined },
    { max_boards: undefined }, { lianban_count: undefined }, { yzt_count: undefined },
  ].every((patch) => buildMarketView({
    emotion: { ...emotionFixture, ...patch } as unknown as ShortTermEmotion,
  }).emotion === null),
  emotionIsNullOnInvalidCounts: [
    { zt_count: "88" }, { dt_count: -1 }, { zb_count: 1.5 },
    { max_boards: NaN }, { lianban_count: Infinity }, { yzt_count: true },
  ].every((patch) => buildMarketView({
    emotion: { ...emotionFixture, ...patch } as unknown as ShortTermEmotion,
  }).emotion === null),
  // 空对象（后端 `get_short_term_emotion()` 失败返回 {}）即使带了 date 也不能当有效情绪
  emotionIsNullOnEmptyPayloadWithDate: buildMarketView({
    emotion: { date: "2026-09-11" } as unknown as ShortTermEmotion,
  }).emotion === null,
  emotionRatesMayBeNull: buildMarketView({
    emotion: { ...emotionFixture, seal_rate: null, break_rate: null, promotion_rate: null },
  }).emotion?.sealRate === null,
  // 整块 unavailable 必须传导到 availability，页面才会显示「未取得」而不是空白
  emotionFailClosedMarksSectionUnavailable: sectionAvailability(buildMarketView({
    emotion: { date: "2026-09-11" } as unknown as ShortTermEmotion,
  })).emotion === false,

  /* ---- 成交额榜与行业榜 ---- */
  turnoverIsMapped: full.turnover.length === 1 && full.turnover[0].amount === 42e8,
  industryTotalIsKept: full.industryTotal === 100,
  industrySourceTimeIsKept: full.industryUpdated === "2026-09-11T15:00:00+08:00" && full.industryTop[0].asOf === full.industryUpdated,
  missingIndustrySourceTimeStaysMissing: buildMarketView({ industry: { total: 1, top: [{ ...industryFixture.top[0], as_of: null }], bottom: [] } }).industryUpdated === "",
  industryPlaceholderBecomesNull: full.industryBottom[0].changePct === null,
  industryBottomIsReversed: full.industryBottom[0].name === "地产",
  updatedIsKept: full.updated === "2026-09-11 15:30",
  // W3 证据链：turnover 接口自带的取数时间必须透传（此前在 useMarketData 被丢弃）
  turnoverUpdatedIsKept: full.turnoverUpdated === "2026-09-11 15:32",
  turnoverUpdatedIsEmptyWithoutSource: buildMarketView({ turnover: turnoverFixture }).turnoverUpdated === "",

  /* ---- 接口失败 vs 数据源没覆盖 ---- */
  availabilityIsAllFalseForEmptyView: Object.values(sectionAvailability(buildMarketView({}))).every((value) => value === false),
  availabilityIsAllTrueForFullView: Object.values(sectionAvailability(full)).every((value) => value === true),

  /* ---- 板块资金流不能因涨跌家数缺失而连坐 ----
     两块来自不同源（涨跌家数＝乐咕/东财聚合，板块资金流＝东财行业资金）。
     prod 曾出现 sentiment 恒空而 sectors 有 90 行，页面把两者放进同一个 section
     ⇒ 整块被「涨跌家数未返回」的空态替换，90 行正常数据一起消失。 */
  breadthIsNullWhenSentimentIsAllZero: (() => {
    // 后端在源失败时返回空对象 `{}`，经 `?? 0` 兜成全 0 —— 必须当「没数据」。
    const v = buildMarketView({ overview: { ...overviewFixture, sentiment: emptySentiment } });
    return v.breadth === null && sectionAvailability(v).breadth === false;
  })(),
  sectorsAvailableWithoutBreadth: (() => {
    const v = buildMarketView({ overview: { ...overviewFixture, sentiment: emptySentiment } });
    const a = sectionAvailability(v);
    return a.breadth === false && a.sectors === true;
  })(),
  breadthAvailableWithoutSectors: (() => {
    const v = buildMarketView({ overview: { ...overviewFixture, sectors: [] } });
    const a = sectionAvailability(v);
    return a.breadth === true && a.sectors === false;
  })(),
  breadthKeptWhenOnlyOneSideIsNonZero: (() => {
    // 单边为 0 是真实情况（涨停潮 / 全跌），不能被「全 0」规则误判成没数据。
    const v = buildMarketView({
      overview: { ...overviewFixture, sentiment: { ...overviewFixture.sentiment, down: 0, flat: 0 } },
    });
    return v.breadth !== null && v.breadth.up > 0;
  })(),

  breadthKeepsNullLimitCounts: (() => {
    // #417：涨停池取数失败时后端 zt/dt 是 null（不是 0）⇒ 涨跌家数照常显示，
    // 涨停/跌停保持 null（页面渲染「—」），绝不把取数失败讲成「0 家涨停」。
    const v = buildMarketView({
      overview: {
        ...overviewFixture,
        sentiment: { ...overviewFixture.sentiment, zt: null, dt: null },
      },
    });
    return v.breadth !== null && v.breadth.zt === null && v.breadth.dt === null;
  })(),

  /* ---- 顶部环境条摘要 ---- */
  stripIsNullWithoutAnyData: marketStripSummary(buildMarketView({})) === null,
  stripIsNullForNullView: marketStripSummary(null) === null,
  stripCallsRisingMarketOk: marketStripSummary(full)?.tone === "ok",
  stripCallsFallingMarketWarn: marketStripSummary(
    buildMarketView({
      overview: {
        ...overviewFixture,
        sentiment: { ...overviewFixture.sentiment, up: 400, down: 3800, breadth: "冰点" },
      },
    }),
  )?.tone === "warn",
  stripCallsMixedMarketNeutral: marketStripSummary(
    buildMarketView({
      overview: {
        ...overviewFixture,
        sentiment: { ...overviewFixture.sentiment, up: 2000, down: 2100, breadth: "中性" },
      },
    }),
  )?.tone === "neutral",
  // 指数涨跌不能替代全市场宽度；来源缺失时不生成方向性结论。
  indicesAloneCannotClaimMarketStrength: (() => {
    const summary = marketStripSummary(buildMarketView({ indices: indicesFixture }));
    return summary?.tone === "neutral" && summary.headline.includes("市场宽度未取得");
  })(),
  sectorOnlyDataRemainsVisible: marketStripSummary(buildMarketView({ industry: industryFixture })) !== null,
  stripHeadlineCountsBreadth: marketStripSummary(full)?.headline.includes("上涨 3200") === true,

  /* ---- 证据链（#317 W3）：数据时间取该组最新的一条，不是取数时刻 ---- */
  indicesUpdatedPicksNewest: buildMarketView({
    indices: [
      { ...indicesFixture[0], as_of: "2026-10-19T10:58:06+08:00" },
      { ...indicesFixture[1], as_of: "2026-10-19T10:58:03+08:00" },
    ],
  }).indicesUpdated === "2026-10-19T10:58:06+08:00",
  // 偏移量写法不同时按瞬时比较：02:00Z (=10:00 上海) 比 09:00+08:00 更晚
  indicesUpdatedComparesByInstant: buildMarketView({
    indices: [
      { ...indicesFixture[0], as_of: "2026-10-19T09:00:00+08:00" },
      { ...indicesFixture[1], as_of: "2026-10-19T02:00:00+00:00" },
    ],
  }).indicesUpdated === "2026-10-19T02:00:00+00:00",
  // 源没给就是空串，页面据此显示「未标注」，绝不拿 now() 顶替
  indicesUpdatedEmptyWhenSourceSilent: buildMarketView({ indices: indicesFixture }).indicesUpdated === "",
  indicesUpdatedSkipsUnparseable: buildMarketView({
    indices: [
      { ...indicesFixture[0], as_of: "not-a-time" },
      { ...indicesFixture[1], as_of: "2026-10-19T10:58:03+08:00" },
    ],
  }).indicesUpdated === "2026-10-19T10:58:03+08:00",
  globalUpdatedKeepsPriorSession:
    buildMarketView({
      global: [
        { ...globalFixture[0], as_of: "2026-10-17T04:00:00+08:00" },
        { ...globalFixture[1], as_of: "2026-10-16T16:08:38+08:00" },
      ],
    }).globalUpdated === "2026-10-17T04:00:00+08:00",
  globalUpdatedEmptyWhenSourceSilent: buildMarketView({ global: globalFixture }).globalUpdated === "",
};

/* ==========================================================================
 * 板块资金流的可空字段（`pct`）
 *
 * 后端在 akshare 单元格缺失时给 `null`（不是 0）——「没取到」与「持平 0.00%」
 * 是两个结论。这里守：null 一路原样传到视图层，不被折回 0；且该行仍算「有数据」，
 * 因为「这一列没取到」不等于「这个板块没数据」。
 * ========================================================================== */

function viewWithSectors(sectors: MarketOverview["sectors"]) {
  return buildMarketView({ overview: { ...overviewFixture, sectors } });
}

export const sectorPctNullContract = {
  // 🔴 关键：null 不能被折回 0（折回 0 就是把「没取到」显示成「持平」）
  nullPctStaysNull: viewWithSectors([
    { name: "电池", pct: null, net: 12.5e8, inflow: null, outflow: null, firms: 62 },
  ]).sectorsTop[0].pct === null,
  nullPctIsNotZero: viewWithSectors([
    { name: "电池", pct: null, net: 12.5e8, inflow: null, outflow: null, firms: 62 },
  ]).sectorsTop[0].pct !== 0,
  realZeroPctStaysZero: viewWithSectors([
    { name: "电池", pct: 0, net: 12.5e8, inflow: 1, outflow: 1, firms: 62 },
  ]).sectorsTop[0].pct === 0,
  // 一行里只有一个字段缺失，不代表整段没数据
  nullPctRowStillCountsAsAvailable: sectionAvailability(
    viewWithSectors([
      { name: "电池", pct: null, net: 12.5e8, inflow: null, outflow: null, firms: 62 },
    ]),
  ).sectors === true,
  // 前端**不重排**：头尾各自保持后端给的降序（排序在后端做，那里才知道净额是否可用）
  sectorsKeepBackendOrder: (() => {
    const view = viewWithSectors([
      { name: "大额", pct: null, net: 9e8, inflow: null, outflow: null, firms: 1 },
      { name: "小额", pct: null, net: -1e8, inflow: null, outflow: null, firms: 1 },
    ]);
    return view.sectorsTop[0].name === "大额" && view.sectorsBottom[0].name === "小额";
  })(),
};

/* ==========================================================================
 * 资金轮动头尾：**按净额符号分区，不按位置切片**
 *
 * 原写法 `slice(0,6)` / `slice(-6).reverse()` 在行数 < 12 时会让同一板块同时出现在
 * 「净流入前列」和「净流出前列」—— 一个正净额的板块被标成资金流出。
 * 后端会把净额不可用的行整行剔除（#648），数据源部分降级时行数就会少于 12。
 * ========================================================================== */

function flowRows(netValues: number[]) {
  return netValues.map((net, index) => ({
    name: `板块${index}`,
    pct: null,
    net,
    inflow: null,
    outflow: null,
    firms: 1,
  }));
}

export const sectorFlowHeadTailContract = {
  // 🔴 核心：任何板块都不能同时出现在两个榜里
  noOverlapWhenFewerThanTwelve: (() => {
    const { top, bottom } = sectorFlowHeadTail(flowRows([9, 7, 5, 3, 1, -1, -3, -5, -7, -9]));
    const names = new Set(top.map((r) => r.name));
    return bottom.every((r) => !names.has(r.name));
  })(),
  // 正净额的板块绝不出现在「净流出前列」
  inflowNeverInOutflow: (() => {
    const { bottom } = sectorFlowHeadTail(flowRows([9, 7, 5, 3, 1, -1, -3]));
    return bottom.every((row) => row.net < 0);
  })(),
  outflowNeverInInflow: (() => {
    const { top } = sectorFlowHeadTail(flowRows([9, 7, 5, 3, 1, -1, -3]));
    return top.every((row) => row.net > 0);
  })(),
  // net === 0 既不是流入也不是流出：两边都不进（不是「流入 0 亿」）
  zeroNetIsInNeitherList: (() => {
    const { top, bottom } = sectorFlowHeadTail(flowRows([5, 0, -5]));
    return !top.some((r) => r.net === 0) && !bottom.some((r) => r.net === 0);
  })(),
  // 正常交易日（两侧都够 6 个）行为与原来一致
  normalDayTakesSixEach: (() => {
    const nets = [20, 18, 16, 14, 12, 10, 8, 6, -2, -4, -6, -8, -10, -12, -14, -16];
    const { top, bottom } = sectorFlowHeadTail(flowRows(nets));
    return top.length === 6 && bottom.length === 6;
  })(),
  // 降序：流入榜从大到小，流出榜从最负到较不负
  inflowDescending: (() => {
    const { top } = sectorFlowHeadTail(flowRows([20, 18, 16, 14, 12, 10, 8]));
    return top.every((row, i) => i === 0 || top[i - 1].net >= row.net);
  })(),
  outflowMostNegativeFirst: (() => {
    const { bottom } = sectorFlowHeadTail(flowRows([-2, -4, -6, -8]));
    return bottom.every((row, i) => i === 0 || bottom[i - 1].net <= row.net);
  })(),
  // 只有流入时，流出榜为空而不是重复一遍流入
  onlyInflowLeavesBottomEmpty: (() => {
    const { top, bottom } = sectorFlowHeadTail(flowRows([5, 3, 1]));
    return top.length === 3 && bottom.length === 0;
  })(),
  emptyInputGivesEmptyBoth: (() => {
    const { top, bottom } = sectorFlowHeadTail([]);
    return top.length === 0 && bottom.length === 0;
  })(),
  /* ---- M31：后端自报的取数失败必须能透到页面，不能被当成「今天没数据」 ---- */
  upstreamFailureIsExposed: (() => {
    const view = buildMarketView({
      // 后端在失败时返回空对象（HTTP 仍 200），这里按「没有可用情绪数据」喂 null。
      emotion: null,
      emotionUnavailableReason: "涨停池取数失败（20260801）：东财 push2ex 未返回",
    });
    return (
      view.emotion === null &&
      view.unavailableReasons.emotion === "涨停池取数失败（20260801）：东财 push2ex 未返回"
    );
  })(),
  healthyEmptyHasNoUpstreamFailure: (() => {
    const view = buildMarketView({ emotion: null });
    return view.emotion === null && view.unavailableReasons.emotion === undefined;
  })(),
  /* ---- M32：overview 的宽度失败原因同样要透出（与 emotion 同一类 200+空载荷） ---- */
  breadthUpstreamFailureIsExposed: (() => {
    const view = buildMarketView({
      // 宽度取不到时后端 sentiment 只剩空对象，原因在另一个字段里。
      overview: { ...overviewFixture, sentiment: emptySentiment },
      overviewUnavailableReason: "全A逐只行情取数失败：东财 clist 未返回",
    });
    return (
      view.breadth === null &&
      view.unavailableReasons.overview === "全A逐只行情取数失败：东财 clist 未返回"
    );
  })(),
  breadthHealthyEmptyHasNoUpstreamFailure: (() => {
    const view = buildMarketView({ overview: { ...overviewFixture, sentiment: emptySentiment } });
    return view.breadth === null && view.unavailableReasons.overview === undefined;
  })(),
  /* 两个源的原因不能互相顶掉：emotion 失败不该把 overview 的原因也写成自己的。 */
  bothReasonsCoexist: (() => {
    const view = buildMarketView({
      emotion: null,
      emotionUnavailableReason: "涨停池取数失败（20260801）",
      overview: { ...overviewFixture, sentiment: emptySentiment },
      overviewUnavailableReason: "全A逐只行情取数失败",
    });
    return (
      view.unavailableReasons.emotion === "涨停池取数失败（20260801）" &&
      view.unavailableReasons.overview === "全A逐只行情取数失败"
    );
  })(),
};
