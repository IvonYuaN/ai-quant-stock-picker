// 推送健康状态的三态判读（`GET /api/aqsp/push-health`）。
//
// 为什么需要这一层（#662）：`#654` 之后推荐类推送只推已过门模式，当前 0 个模式过门
// ⇒ 盘中「今日推荐」长期静默。用户能观察到的只有「没收到消息」，而「刻意静默」
// 和「系统挂了」在面板上原本长得一模一样。
//
// 判读铁律（与后端 `backend/push_health_bridge.py` 的契约一一对应）：
//   1. `available=false` ⇒ 计数一律「—」。**绝不能渲染成 0**（0 会被读成
//      「今天跑了但一次没推」，是另一个结论）。
//   2. `is_today=false` ⇒ 文件是别的日期的。昨天的 5 次成功不是今天的证据，
//      结论只能是「今日未知」，不能拿旧数字当今日结论。
//   3. 静默 ≠ 故障。`no_pushable`（有成交但模式都不过门）是系统正常的证明。
import type { PushHealthPayload } from "./api";
import type { Tone } from "./daily-view";
import { skipReasonLabel } from "./display-labels";

export interface PushHealthView {
  tone: Tone;
  /** 一行结论。页面上最显眼的那句，必须能独立成立。 */
  headline: string;
  /** 补充说明：原因 / 错误 / 最近一次时间。空串表示无需补充。 */
  detail: string;
  /** 三个计数的展示值：缺数是 "—"，绝不是 "0"。 */
  counts: { ok: string; fail: string; skip: string };
  /** 静默原因分布（已翻译成人话，未知码原样透传）。 */
  skipRows: { code: string; label: string; count: number }[];
}

const DASH = "—";

function countText(value: number | null | undefined): string {
  // 🔴 `0` 是合法结论，`null/undefined` 是缺数 —— 两者必须显示成不同的东西。
  return typeof value === "number" && Number.isFinite(value) ? String(value) : DASH;
}

function skipSummary(payload: PushHealthPayload): string {
  const rows = (payload.skip_reasons ?? []).filter((row) => row.count > 0);
  if (rows.length === 0) return "";
  return rows.map((row) => `${skipReasonLabel(row.code)} ${row.count}`).join(" / ");
}

export function buildPushHealthView(
  payload: PushHealthPayload | null,
  error: string,
): PushHealthView {
  const emptyCounts = { ok: DASH, fail: DASH, skip: DASH };

  if (error) {
    return {
      tone: "warn",
      headline: "推送状态读取失败",
      detail: error,
      counts: emptyCounts,
      skipRows: [],
    };
  }
  if (!payload) {
    return {
      tone: "neutral",
      headline: "正在读取推送状态…",
      detail: "",
      counts: emptyCounts,
      skipRows: [],
    };
  }

  if (!payload.available) {
    // 缺失 ≠ 0 次推送。后端给的 reason 已经说清了是哪种缺失，直接透出去。
    return {
      tone: "neutral",
      headline: "推送状态暂无记录",
      detail: `${payload.reason || "runner 未回流"}（缺失不代表今日 0 次推送）`,
      counts: emptyCounts,
      skipRows: [],
    };
  }

  const counts = {
    ok: countText(payload.ok_count),
    fail: countText(payload.fail_count),
    skip: countText(payload.skip_count),
  };
  const skipRows = (payload.skip_reasons ?? [])
    .filter((row) => row.count > 0)
    .map((row) => ({ code: row.code, label: skipReasonLabel(row.code), count: row.count }));

  if (!payload.is_today) {
    return {
      tone: "neutral",
      headline: `最近一次记录是 ${payload.date ?? DASH}，不是今日`,
      detail: payload.reason || "今日是否推送未知",
      counts,
      skipRows,
    };
  }

  const fail = payload.fail_count ?? 0;
  const ok = payload.ok_count ?? 0;
  const skip = payload.skip_count ?? 0;

  if (fail > 0) {
    return {
      tone: "warn",
      headline: `今日推送失败 ${fail} 次`,
      detail: payload.last_error || "通道报错但未记录原因",
      counts,
      skipRows,
    };
  }
  if (ok > 0) {
    return {
      tone: "ok",
      headline: skip > 0 ? `今日已推 ${ok} 次，另有 ${skip} 次静默` : `今日已推 ${ok} 次`,
      detail: payload.last_ok ? `最近一次成功 ${payload.last_ok}` : "",
      counts,
      skipRows,
    };
  }
  if (skip > 0) {
    const summary = skipSummary(payload);
    return {
      tone: "neutral",
      headline: `今日静默 ${skip} 次（未推送）`,
      detail: summary
        ? `静默不是故障：${summary}`
        : "静默不是故障：本轮没有值得推的内容",
      counts,
      skipRows,
    };
  }
  return {
    tone: "neutral",
    headline: "今日尚无推送出口记录",
    detail: "计数全为 0 —— 不代表系统没跑，但也没有可展示的推送",
    counts,
    skipRows,
  };
}
