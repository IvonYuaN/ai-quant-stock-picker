// 数据：来源健康、漏斗覆盖与快照时点。
//
// 2026-11-09 新增模块。判断结论之前先能回答"这些数是哪来的、新不新、漏了多少"。
import { useEffect, useState } from "react";
import { Database } from "lucide-react";
import { HeroState, LoadingState, SectionHeader, Tag } from "@/components/ui/primitives";
import { api, type HealthPayload, type PushHealthPayload } from "@/lib/api";
import { useWorkspaceSnapshot } from "@/components/aqsp/useAqspSnapshot";
import { SnapshotRefreshWarning } from "@/components/aqsp/SnapshotRefreshWarning";
import { buildDailyView } from "@/lib/daily-view";
import { buildPushHealthView } from "@/lib/push-health-view";
import { formatAqspTime } from "@/components/aqsp/useAqspSnapshot";

export function DataPage() {
  const { data, error, switching } = useWorkspaceSnapshot();
  const view = data && !switching ? buildDailyView(data) : null;
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [healthError, setHealthError] = useState("");
  // #662：推送出口健康（今日推了什么 / 为什么没推）。与快照解耦 ——
  // 快照读不到时这一块仍要能显示「runner 未回流」，否则又会退化成「什么都没有」。
  const [pushHealth, setPushHealth] = useState<PushHealthPayload | null>(null);
  const [pushHealthError, setPushHealthError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .health()
      .then((value) => { if (alive) setHealth(value); })
      .catch((reason: unknown) => {
        if (alive) setHealthError(reason instanceof Error ? reason.message : "读取失败");
      });
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    let alive = true;
    api
      .pushHealth()
      .then((value) => { if (alive) setPushHealth(value); })
      .catch((reason: unknown) => {
        if (alive) setPushHealthError(reason instanceof Error ? reason.message : "读取失败");
      });
    return () => { alive = false; };
  }, []);

  if (error && !data) {
    return <div className="aq-page"><HeroState tone="warn" title="读不到研究快照" detail={error} /></div>;
  }
  if (!view || !data) {
    return <div className="aq-page"><LoadingState label={switching ? "正在切换研究日期…" : "正在读取数据状态…"} /></div>;
  }

  const source = data.source;
  const pushView = buildPushHealthView(pushHealth, pushHealthError);
  const universe = data.universe;
  // 推送状态只描述「今天」：切到历史日期时它和本页的研究日期无关，
  // 直接渲染「今日静默 N 次」会被读成那天的状态（张冠李戴）。
  const historical = data.meta?.historical ?? false;
  const funnel = universe
    ? [
        ["全池", universe.total],
        ["已解析", universe.resolved],
        ["已筛选", universe.screened],
        ["入选", universe.final],
      ]
    : [];

  return (
    <div className="aq-page aq-module-page">
      <header className="aq-page-head">
        <div>
          <p className="aq-eyebrow"><Database aria-hidden="true" /> AQSP · 研究模块</p>
          <div className="aq-title-row">
            <h1>数据</h1>
            <strong>{view.date}</strong>
          </div>
          <p className="aq-page-sub">来源健康、漏斗覆盖与快照时点。</p>
        </div>
      </header>

      <SnapshotRefreshWarning
        error={error}
        hasData={Boolean(data)}
        switching={switching}
        generatedAt={data?.generated_at ?? ""}
      />

      <section className="aq-section" aria-label="来源健康">
        <SectionHeader
          number="01 · 来源健康"
          title="行情来源与时点"
          description="源给出的最新交易日与滞后天数，不是取数时刻。"
          count={source ? source.status : "未记录"}
        />
        <div className="aq-tag-row">
          {source ? (
            <>
              <Tag tone={source.lag_days > 0 ? "warn" : "ok"}>最新交易日 {source.latest_trade_date}</Tag>
              <Tag tone={source.lag_days > 0 ? "warn" : "neutral"}>滞后 {source.lag_days} 天</Tag>
              <Tag>生效口径 {source.effective}</Tag>
              {source.task_id ? <Tag>任务 {source.task_id}</Tag> : null}
            </>
          ) : (
            <p className="aq-note">当前快照没有来源健康记录。</p>
          )}
        </div>
        {source?.run_detail ? <p className="aq-note">运行说明：{source.run_detail}</p> : null}
      </section>

      <section className="aq-section" aria-label="漏斗覆盖">
        <SectionHeader
          number="02 · 漏斗覆盖"
          title="从全池到入选"
          description={universe?.source ? `口径 ${universe.source} · 上限 ${universe.max_universe}` : "候选漏斗"}
          count={universe?.coverage_pct !== undefined ? `${universe.coverage_pct}%` : undefined}
        />
        {funnel.length === 0 ? (
          <p className="aq-note">当前快照没有漏斗记录。</p>
        ) : (
          <>
            <div className="aq-table-wrap">
              <table className="aq-table aq-summary-table">
                <thead>
                  <tr>
                    <th>环节</th>
                    <th className="aq-num">数量</th>
                  </tr>
                </thead>
                <tbody>
                  {funnel.map(([label, value]) => (
                    <tr key={String(label)}>
                      <td><strong>{label}</strong></td>
                      <td className="aq-num">{value as number}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {universe?.batch_active ? <p className="aq-note">分批运行中：批次 {universe.batch_id ?? "—"} · 单批 {universe.batch_size ?? "—"} 只</p> : null}
            {universe?.last_error ? <p className="aq-note">最近错误：{universe.last_error}</p> : null}
          </>
        )}
      </section>

      <section className="aq-section" aria-label="服务状态">
        <SectionHeader
          number="03 · 服务状态"
          title="后端与各数据源"
          description={health ? `版本 ${health.version} · 发布 ${health.release_sha.slice(0, 8)}` : "读取中"}
          count={health?.sources.length}
        />
        {healthError ? <p className="aq-note">健康检查读取失败：{healthError}</p> : null}
        {health?.sources.length ? (
          <div className="aq-table-wrap">
            <table className="aq-table aq-summary-table">
              <thead>
                <tr>
                  <th>数据源</th>
                  <th>状态</th>
                  <th>最近成功</th>
                </tr>
              </thead>
              <tbody>
                {health.sources.map((row) => (
                  <tr key={row.source}>
                    <td><strong>{row.source}</strong></td>
                    <td>{row.healthy ? "正常" : `异常（连续 ${row.consecutive_errors} 次）`}</td>
                    <td>{row.last_ok_at ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <p className="aq-note">快照生成于 {formatAqspTime(data.generated_at)}</p>
      </section>

      <section className="aq-section" aria-label="推送状态">
        <SectionHeader
          number="04 · 推送状态"
          title="今日推送出口"
          description="盘中推荐卡的三种出口：已推 / 刻意静默（附原因）/ 推送失败。静默不是故障。"
          count={pushHealth?.available ? (pushHealth.date ?? undefined) : "未回流"}
        />
        <div className="aq-tag-row">
          <Tag tone={pushView.tone}>{pushView.headline}</Tag>
          <Tag>已推 {pushView.counts.ok}</Tag>
          <Tag>静默 {pushView.counts.skip}</Tag>
          <Tag>失败 {pushView.counts.fail}</Tag>
        </div>
        {historical ? (
          <p className="aq-note">
            当前是历史日期视图，推送状态只描述今天（{pushHealth?.today ?? "今日"}）；
            要判断「今天为什么没推」请切回今天。
          </p>
        ) : null}
        {pushView.detail ? <p className="aq-note">{pushView.detail}</p> : null}
        {pushView.skipRows.length > 0 ? (
          <div className="aq-table-wrap">
            <table className="aq-table aq-summary-table">
              <thead>
                <tr>
                  <th>静默原因</th>
                  <th className="aq-num">次数</th>
                </tr>
              </thead>
              <tbody>
                {pushView.skipRows.map((row) => (
                  <tr key={row.code}>
                    <td><strong>{row.label}</strong></td>
                    <td className="aq-num">{row.count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        {pushHealth?.last_attempt ? (
          <p className="aq-note">最近一次出口 {pushHealth.last_attempt}</p>
        ) : null}
      </section>
    </div>
  );
}
