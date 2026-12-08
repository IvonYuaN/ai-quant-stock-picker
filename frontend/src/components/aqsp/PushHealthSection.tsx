// 「推送状态」段（数据页 04）：今日推了什么 / 为什么没推（#662）。
//
// 自取数据、不依赖研究快照 —— 快照读不到时这一块仍要能回答「推送通道还活着吗」，
// 否则又会退化成「什么都没有」，正是 #662 要消灭的那种状态。
//
// 🔴 `historical` 由页面传入：推送健康只描述**今天**，`push_health.json` 里没有历史。
// 切到历史日期时渲染「今日静默 N 次」会被读成那天的状态。
import { useEffect, useState } from "react";
import { SectionHeader, Tag } from "@/components/ui/primitives";
import { api, type PushHealthPayload } from "@/lib/api";
import { buildPushHealthView } from "@/lib/push-health-view";

export function PushHealthSection({ historical }: { historical: boolean }) {
  const [payload, setPayload] = useState<PushHealthPayload | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .pushHealth()
      .then((value) => { if (alive) setPayload(value); })
      .catch((reason: unknown) => {
        if (alive) setError(reason instanceof Error ? reason.message : "读取失败");
      });
    return () => { alive = false; };
  }, []);

  const view = buildPushHealthView(payload, error);

  return (
    <section className="aq-section" aria-label="推送状态">
      <SectionHeader
        number="04 · 推送状态"
        title="今日推送出口"
        description="盘中推荐卡的三种出口：已推 / 刻意静默（附原因）/ 推送失败。静默不是故障。"
        count={payload?.available ? (payload.date ?? undefined) : "未回流"}
      />
      <div className="aq-tag-row">
        <Tag tone={view.tone}>{view.headline}</Tag>
        <Tag>已推 {view.counts.ok}</Tag>
        <Tag>静默 {view.counts.skip}</Tag>
        <Tag>失败 {view.counts.fail}</Tag>
      </div>
      {historical ? (
        <p className="aq-note">
          当前是历史日期视图，推送状态只描述今天（{payload?.today ?? "今日"}）；
          要判断「今天为什么没推」请切回今天。
        </p>
      ) : null}
      {view.detail ? <p className="aq-note">{view.detail}</p> : null}
      {view.skipRows.length > 0 ? (
        <div className="aq-table-wrap">
          <table className="aq-table aq-summary-table">
            <thead>
              <tr>
                <th>静默原因</th>
                <th className="aq-num">次数</th>
              </tr>
            </thead>
            <tbody>
              {view.skipRows.map((row) => (
                <tr key={row.code}>
                  <td><strong>{row.label}</strong></td>
                  <td className="aq-num">{row.count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {payload?.last_attempt ? (
        <p className="aq-note">最近一次出口 {payload.last_attempt}</p>
      ) : null}
    </section>
  );
}
