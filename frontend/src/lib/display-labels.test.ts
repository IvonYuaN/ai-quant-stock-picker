// 展示层映射的契约断言（由 npm test 真正求值）。
//
// 两条铁律必须钉住：
//   1. 已知码 → 固定的中文名（界面口径不漂移）；
//   2. 未知码 → 原样透传（界面不撒谎、不吞码，后端加新码时至少可排查）。
import {
  evidenceLabel,
  factorLabel,
  gateReasonLabel,
  ledgerStatusLabel,
  ratingLabel,
  roleLabel,
  statusLabel,
  strategyLabel,
  strategyListLabel,
} from "./display-labels";

export const displayLabelsContract = {
  /* ---- 评级（与 src/aqsp/ratings.py 同源） ---- */
  ratingStrong: ratingLabel("strong_buy_candidate") === "重点跟踪",
  ratingBuy: ratingLabel("buy_candidate") === "继续观察",
  ratingWatch: ratingLabel("watch") === "观察名单",
  ratingAvoid: ratingLabel("avoid") === "回避（仅观察）",
  ratingUnknownPassthrough: ratingLabel("brand_new_rating") === "brand_new_rating",
  ratingEmptyDefault: ratingLabel("") === "仅观察",
  ratingNullDefault: ratingLabel(null) === "仅观察",

  /* ---- 候选状态 / 证据 ---- */
  statusValidated: statusLabel("validated") === "已确认",
  statusPending: statusLabel("pending") === "待确认",
  statusBreaker: statusLabel("blocked_by_circuit_breaker") === "风控拦截",
  statusUnknownPassthrough: statusLabel("some_new_status") === "some_new_status",
  statusEmptyDefault: statusLabel("") === "状态未记录",
  evidenceReady: evidenceLabel("evidence_ready") === "依据齐全",
  evidenceDefault: evidenceLabel("") === "依据不足",

  /* ---- 门禁原因 ---- */
  gateMissing: gateReasonLabel("recommendation_gate_missing") === "状态还没出来",
  gateByteBudget: gateReasonLabel("index_byte_budget") === "当天数据量超限，推荐状态没生成",
  gateUnknownPassthrough: gateReasonLabel("freshness_not_ready") === "freshness_not_ready",
  // walkforward_not_ready 带参数（`stale_78d>35d`），必须解析出天数而不是印原始码。
  // 2026-12-08 prod 快照里就带着 `validation_failed_or_missing`，此前会原样印成英文。
  gateWalkforwardFailed: gateReasonLabel("walkforward_not_ready:validation_failed_or_missing") ===
    "策略验证未通过，或还没有验证结果",
  gateWalkforwardMissingStamp: gateReasonLabel("walkforward_not_ready:missing_updated_at") ===
    "策略验证缺少更新时间",
  gateWalkforwardFuture: gateReasonLabel("walkforward_not_ready:updated_in_future") ===
    "策略验证时间在未来，不可信",
  gateWalkforwardStale: gateReasonLabel("walkforward_not_ready:stale_78d>35d") ===
    "策略验证结果已 78 天未更新（上限 35 天）",
  gateWalkforwardBare: gateReasonLabel("walkforward_not_ready") === "策略验证未就绪",
  // 子码未知：整串透传，别只留前缀把线索抹掉
  gateWalkforwardUnknownSubcodePassthrough:
    gateReasonLabel("walkforward_not_ready:brand_new") === "walkforward_not_ready:brand_new",
  // 没有前缀的码不受影响（防止解析器误伤）
  gateFreshnessStillPassthrough: gateReasonLabel("freshness_not_ready") === "freshness_not_ready",

  /* ---- 台账状态分布 ---- */
  ledgerValidated: ledgerStatusLabel("validated") === "已结算",
  ledgerPending: ledgerStatusLabel("pending") === "待结算",
  ledgerUnknownPassthrough: ledgerStatusLabel("x") === "x",

  /* ---- 策略名（目录全集抽样） ---- */
  strategyMomentum: strategyLabel("momentum") === "动量",
  strategyComposite: strategyLabel("composite") === "综合评分",
  strategyRpsMomentum: strategyLabel("rps_momentum") === "相对强弱动量",
  strategyMeanReversion: strategyLabel("mean_reversion") === "均值回归",
  strategyUnknownPassthrough: strategyLabel("custom_mine") === "custom_mine",
  strategyEmptyDefault: strategyLabel("") === "—",
  // 列表口径：空码被过滤，未知码原样透传（界面不藏策略），已知码翻译 —— 未知优先保留可排查性
  strategyListJoins: strategyListLabel(["ma_pullback", "bowl_rebound", "momentum", ""]) ===
    "ma_pullback · bowl_rebound · 动量",
  strategyListEmpty: strategyListLabel([]) === "—",
  strategyListNull: strategyListLabel(null) === "—",

  /* ---- IC 因子（runner 7 因子） ---- */
  factorMomentum: factorLabel("momentum") === "动量",
  factorTripleRise: factorLabel("triple_rise") === "三连涨",
  factorHtf: factorLabel("htf") === "高位窄幅整理",
  factorMr: factorLabel("mr") === "均值回归",
  factorVolume: factorLabel("volume") === "成交量突破",
  factorRps: factorLabel("rps") === "相对强弱",
  factorUnknownPassthrough: factorLabel("new_factor") === "new_factor",

  /* ---- 辩论角色（settings debate_roles 全集） ---- */
  roleBull: roleLabel("bull") === "看多方",
  roleBear: roleLabel("bear") === "看空方",
  roleRisk: roleLabel("risk_control") === "风控",
  roleSector: roleLabel("sector_leader") === "板块龙头",
  rolePolicy: roleLabel("policy_sensitive") === "政策敏感",
  roleNorthbound: roleLabel("northbound") === "北向资金",
  roleUnknownPassthrough: roleLabel("quant_analyst") === "quant_analyst",
};
