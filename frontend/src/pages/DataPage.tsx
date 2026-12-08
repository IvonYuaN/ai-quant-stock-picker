// 数据：来源健康、漏斗覆盖与快照时点。
//
// 2026-11-09 新增模块。判断结论之前先能回答"这些数是哪来的、新不新、漏了多少"。
//
// 2026-12-08 拆两段：01/02（来源健康、漏斗覆盖）依赖研究快照，03/04（服务状态、
// 推送状态）不依赖。快照读不到时仍渲染 03/04 —— 后端活着但快照没产出（早盘管线还没跑）
// 是最常见的故障形态，原来整页只剩一句「读不到研究快照」，把「后端活的、数据没到」
// 和「后端挂了」混成一种。
import { Database } from "lucide-react";
import { HeroState, LoadingState, SectionHeader, Tag } from "@/components/ui/primitives";
import { useWorkspaceSnapshot } from "@/components/aqsp/useAqspSnapshot";
import { SnapshotRefreshWarning } from "@/components/aqsp/SnapshotRefreshWarning";
import { ServiceHealthSection } from "@/components/aqsp/ServiceHealthSection";
import { PushHealthSection } from "@/components/aqsp/PushHealthSection";
import { buildDailyView } from "@/lib/daily-view";
import { formatAqspTime } from "@/components/aqsp/useAqspSnapshot";

function DataHeader({ date }: { date?: string }) {
  return (
    <header className="aq-page-head">
      <div>
        <p className="aq-eyebrow"><Database aria-hidden="true" /> AQSP · 研究模块</p>
        <div className="aq-title-row">
          <h1>数据</h1>
          {date ? <strong>{date}</strong> : null}
        </div>
        <p className="aq-page-sub">来源健康、漏斗覆盖与快照时点。</p>
      </div>
    </header>
  );
}

export function DataPage() {
  const { data, error, switching } = useWorkspaceSnapshot();
  const view = data && !switching ? buildDailyView(data) : null;

  // 快照拿不到：不把整页变成一句话，03/04 与快照无关，照常给出系统自身状态。
  if (!data) {
    if (!error) {
      return <div className="aq-page"><LoadingState label={switching ? "正在切换研究日期…" : "正在读取数据状态…"} /></div>;
    }
    return (
      <div className="aq-page aq-module-page">
        <DataHeader />
        <HeroState
          tone="warn"
          title="读不到研究快照"
          detail={`${error}。来源健康与漏斗覆盖依赖快照，暂时没有；下面两项是系统自身状态，不依赖快照。`}
        />
        <ServiceHealthSection />
        <PushHealthSection historical={false} />
      </div>
    );
  }
  if (!view) {
    return <div className="aq-page"><LoadingState label={switching ? "正在切换研究日期…" : "正在读取数据状态…"} /></div>;
  }

  const source = data.source;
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
      <DataHeader date={view.date} />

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

      <ServiceHealthSection generatedAt={formatAqspTime(data.generated_at)} />

      <PushHealthSection historical={historical} />
    </div>
  );
}
