// 市场环境页：判断"今天能不能动"的外部前提。
//
// 数据全部来自后端已有的公开数据接口，只做客观展示（不评分、不预测、不推荐）。
// 每块独立降级：接口失败 → 提示可重试；接口返回空 → 说明数据源未覆盖。两者文案不同。
import { useMemo, useState } from "react";
import { Activity, BarChart3, Flame, Globe2, Layers, RefreshCw, TrendingUp } from "lucide-react";
import {
  Badge,
  EmptyState,
  LoadingState,
  SectionHeader,
  StatePanel,
  Tag,
  ToneCallout,
  clickableRowProps,
} from "@/components/ui/primitives";
import { EChart } from "@/components/ui/EChart";
import { PageOutline } from "@/components/ui/PageOutline";
import { cn } from "@/lib/utils";
import { changeClass, formatEvidenceTime, formatRate, formatSignedPct, formatYi } from "@/lib/format";
import { industryOption, ladderOption, sectorFlowOption } from "@/lib/chart-options";
import { useThemeMode } from "@/lib/theme-mode";
import { sectionAvailability, summarizeSourceHealth, type MarketView } from "@/lib/market-view";
import { useMarketData, useSourceHealth } from "@/components/aqsp/useMarketData";
import { MARKET_SECTION_LABELS, type MarketSection } from "@/lib/market-load";
import { StockDetailDrawer } from "@/components/aqsp/StockDetailDrawer";
import { MarketRiskBanner } from "@/components/aqsp/MarketRiskBanner";

function IndexCards({ view }: { view: MarketView }) {
  return (
    <div className="aq-index-grid">
      {view.indices.map((item) => (
        <div className="aq-index-card" key={item.key}>
          <span className="aq-index-name">{item.name}</span>
          <b className="aq-num">{item.price.toFixed(2)}</b>
          <span className={cn("aq-num aq-index-change", changeClass(item.changePct))}>
            {formatSignedPct(item.changePct)}
            <small>{item.changeAmt >= 0 ? `+${item.changeAmt.toFixed(2)}` : item.changeAmt.toFixed(2)}</small>
          </span>
        </div>
      ))}
    </div>
  );
}

function BreadthBlock({ view }: { view: MarketView }) {
  const b = view.breadth;
  if (!b) return null;
  const ratio = b.upDownRatio;
  return (
    <div className="aq-breadth-block">
      <div className="aq-breadth-metrics">
        <div>
          <span>上涨</span>
          <b className="aq-tone-up aq-num">{b.up}</b>
        </div>
        <div>
          <span>下跌</span>
          <b className="aq-tone-down aq-num">{b.down}</b>
        </div>
        <div>
          <span>平盘</span>
          <b className="aq-num">{b.flat}</b>
        </div>
        <div>
          <span>涨跌比</span>
          <b className="aq-num">{ratio == null ? "—" : ratio.toFixed(2)}</b>
        </div>
        <div>
          <span>涨停</span>
          <b className="aq-tone-up aq-num">{(b.ztReal || b.zt) ?? "—"}</b>
        </div>
        <div>
          <span>跌停</span>
          <b className="aq-tone-down aq-num">{(b.dtReal || b.dt) ?? "—"}</b>
        </div>
        <div>
          <span>宽度</span>
          <b>{b.breadth || "—"}</b>
        </div>
        <div>
          <span>题材投机</span>
          <b>{b.speculation || "—"}</b>
        </div>
      </div>
      {b.active ? <p className="aq-note">活跃度：{b.active}</p> : null}
      <p className="aq-note">源行情 {formatEvidenceTime(b.asOf)} · {b.source} · 已覆盖 {b.total} 只</p>
    </div>
  );
}

function SectorFlowBlock({ view }: { view: MarketView }) {
  const mode = useThemeMode();
  const { sectorsTop, sectorsBottom } = view;
  if (sectorsTop.length === 0 && sectorsBottom.length === 0) return null;
  const all = [...sectorsBottom].reverse().concat(sectorsTop); // 由低到高，纵向条形更好读
  const option = useMemo(() => sectorFlowOption(all, mode), [all.length, mode]);
  // pct 可空（后端在单元格缺失时给 null）：`formatSignedPct` → 「—」、`changeClass` → 不着色。
  // 不要在这里补 `?? 0`，那会把「没取到」显示成「持平 0.00%」。
  const row = (name: string, net: number, pct: number | null) => (
    <div className="aq-flow-row" key={name}>
      <span className="aq-flow-name">{name}</span>
      <span className={cn("aq-num", changeClass(pct))}>{formatSignedPct(pct)}</span>
      <span className={cn("aq-num", changeClass(net))}>{formatYi(net)}</span>
    </div>
  );
  return (
    <EChart
      option={option}
      height={Math.max(180, all.length * 26)}
      fallback={
        <div className="aq-flow-cols">
          <div>
            <p className="aq-label">资金净流入前列</p>
            {sectorsTop.map((item) => row(item.name, item.net, item.pct))}
          </div>
          <div>
            <p className="aq-label">资金净流出前列</p>
            {sectorsBottom.map((item) => row(item.name, item.net, item.pct))}
          </div>
        </div>
      }
    />
  );
}

function EmotionBlock({ view, onPick }: { view: MarketView; onPick: (symbol: string) => void }) {
  const mode = useThemeMode();
  const e = view.emotion;
  const ladderChart = useMemo(
    () => (e && e.ladder.length > 0 ? ladderOption(e.ladder, mode) : null),
    [e, mode],
  );
  if (!e) return null;
  return (
    <div className="aq-emotion-block">
      {e.date ? <p className="aq-note">数据交易日 {e.date}（东财涨停板四池，回溯定位最近有数据的交易日）</p> : null}
      <div className="aq-breadth-metrics">
        <div>
          <span>涨停家数</span>
          <b className="aq-tone-up aq-num">{e.ztCount}</b>
        </div>
        <div>
          <span>跌停家数</span>
          <b className="aq-tone-down aq-num">{e.dtCount}</b>
        </div>
        <div>
          <span>炸板家数</span>
          <b className="aq-num">{e.zbCount}</b>
        </div>
        <div>
          <span>最高连板</span>
          <b className="aq-num">{e.maxBoards} 板</b>
        </div>
        <div>
          <span>封板率</span>
          <b className="aq-num">{formatRate(e.sealRate)}</b>
        </div>
        <div>
          <span>炸板率</span>
          <b className="aq-num">{formatRate(e.breakRate)}</b>
        </div>
        <div>
          <span>晋级率</span>
          <b className="aq-num">{formatRate(e.promotionRate)}</b>
        </div>
        <div>
          <span>昨日涨停</span>
          <b className="aq-num">{e.yztCount}</b>
        </div>
      </div>

      {ladderChart ? (
        <div className="aq-ladder">
          <p className="aq-label">连板梯队</p>
          <EChart
            option={ladderChart}
            height={150}
            fallback={
              <div className="aq-ladder-rows">
                {e.ladder.map((tier) => (
                  <span className="aq-ladder-chip" key={tier.boards}>
                    {tier.plus ? `${tier.boards} 板+` : `${tier.boards} 板`}
                    <b>{tier.count}</b>
                  </span>
                ))}
              </div>
            }
          />
        </div>
      ) : null}

      {e.lianbanStocks.length > 0 ? (
        <div className="aq-ladder">
          <p className="aq-label">
            连板股清单 · 共 {e.lianbanStocks.length} 只
            {e.lianbanStocks.length > 20 ? " · 仅展示前 20" : ""} · 客观榜单，非推荐
          </p>
          <div className="aq-table-wrap">
            <table className="aq-table">
              <thead>
                <tr>
                  <th>代码 / 名称</th>
                  <th className="aq-num">连板</th>
                  <th className="aq-num">现价</th>
                  <th className="aq-num">涨跌幅</th>
                  <th className="aq-num">成交额</th>
                  <th>行业 / 概念</th>
                </tr>
              </thead>
              <tbody>
                {e.lianbanStocks.slice(0, 20).map((item) => (
                  <tr key={item.code} {...clickableRowProps(() => onPick(item.code), "查看个股详情")}>
                    <td>
                      <strong>{item.name}</strong>
                      <div className="aq-code">{item.code}</div>
                    </td>
                    <td className="aq-num">
                      <Badge tone="warn">{item.boards} 板</Badge>
                    </td>
                    <td className="aq-num">{item.price.toFixed(2)}</td>
                    <td className={cn("aq-num", changeClass(item.pct))}>{formatSignedPct(item.pct)}</td>
                    <td className="aq-num">{formatYi(item.amount)}</td>
                    <td>{item.industry || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function TurnoverBlock({ view, onPick }: { view: MarketView; onPick: (symbol: string) => void }) {
  if (view.turnover.length === 0) return null;
  return (
    <div className="aq-table-wrap">
      <table className="aq-table">
        <thead>
          <tr>
            <th>#</th>
            <th>代码 / 名称</th>
            <th className="aq-num">现价</th>
            <th className="aq-num">涨跌幅</th>
            <th className="aq-num">成交额</th>
            <th className="aq-num">流通市值</th>
            <th>行业</th>
          </tr>
        </thead>
        <tbody>
          {view.turnover.map((item, index) => (
            <tr key={item.code} {...clickableRowProps(() => onPick(item.code), "查看个股详情")}>
              <td className="aq-num">{index + 1}</td>
              <td>
                <strong>{item.name}</strong>
                <div className="aq-code">{item.code}</div>
              </td>
              <td className="aq-num">{item.price == null ? "—" : item.price.toFixed(2)}</td>
              <td className={cn("aq-num", changeClass(item.pct))}>{formatSignedPct(item.pct)}</td>
              <td className="aq-num">{formatYi(item.amount)}</td>
              <td className="aq-num">{formatYi(item.floatCap)}</td>
              <td>{item.industry || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function IndustryBlock({ view }: { view: MarketView }) {
  const mode = useThemeMode();
  if (view.industryTop.length === 0 && view.industryBottom.length === 0) return null;
  const rows = [...view.industryBottom].reverse().concat(view.industryTop);
  const option = useMemo(() => industryOption(rows, mode), [rows.length, mode]);
  const table = (title: string, list: MarketView["industryTop"]) => (
    <div>
      <p className="aq-label">{title}</p>
      <div className="aq-table-wrap">
        <table className="aq-table">
          <thead>
            <tr>
              <th>#</th>
              <th>行业</th>
              <th className="aq-num">涨跌幅</th>
              <th className="aq-num">上涨 / 下跌</th>
            </tr>
          </thead>
          <tbody>
            {list.map((item) => (
              <tr key={`${title}-${item.code}-${item.rank}`}>
                <td className="aq-num">{item.rank}</td>
                <td>{item.name}</td>
                <td className={cn("aq-num", changeClass(item.changePct))}>{formatSignedPct(item.changePct)}</td>
                <td className="aq-num">
                  <span className="aq-tone-up">{item.upCount}</span> /{" "}
                  <span className="aq-tone-down">{item.downCount}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
  return (
    <EChart
      option={option}
      height={Math.max(200, rows.length * 24)}
      fallback={
        <div className="aq-flow-cols">
          {table("涨幅前列", view.industryTop)}
          {table("跌幅前列", view.industryBottom)}
        </div>
      }
    />
  );
}

function GlobalBlock({ view }: { view: MarketView }) {
  if (view.global.length === 0) return null;
  return (
    <div className="aq-index-grid">
      {view.global.map((item) => (
        <div className="aq-index-card" key={item.key}>
          <span className="aq-index-name">
            {item.name}
            <Tag>{item.region}</Tag>
          </span>
          <b className="aq-num">{item.price == null ? "—" : item.price.toFixed(2)}</b>
          <span className={cn("aq-num aq-index-change", changeClass(item.changePct))}>
            {formatSignedPct(item.changePct)}
          </span>
        </div>
      ))}
    </div>
  );
}

export function MarketPage() {
  const { view, loading, failedSections, pendingSections, refresh } = useMarketData();
  const sources = useSourceHealth();
  const sourceNotice = summarizeSourceHealth(sources);
  const [picked, setPicked] = useState<string | null>(null);
  const availability = view ? sectionAvailability(view) : null;

  const section = (opts: {
    id: string;
    source: MarketSection;
    title: string;
    description: string;
    icon: typeof Activity;
    available: boolean;
    emptyTitle: string;
    emptyDetail: string;
    children: React.ReactNode;
    auxiliary?: boolean;
  }) => {
    // 🔴 后端 200 + 空载荷也要能说清「是源失败」：`failedSections` 只认接口抛错。
    const upstreamReason = view?.unavailableReasons[opts.source] ?? "";
    return (
      <section id={opts.id} className="aq-section">
        <SectionHeader title={opts.title} description={opts.description} icon={opts.icon} />
        {pendingSections.includes(opts.source) ? (
          <LoadingState label={`正在读取${MARKET_SECTION_LABELS[opts.source]}…`} />
        ) : failedSections.includes(MARKET_SECTION_LABELS[opts.source]) ? (
          <StatePanel tone="warn">此项读取失败，可点页头“刷新”重试；其余数据独立显示。</StatePanel>
        ) : upstreamReason && !opts.available ? (
          <StatePanel tone="warn">
            此项取数失败：{upstreamReason}。这不代表今天没有数据，可点页头“刷新”重试。
          </StatePanel>
        ) : opts.available ? (
          opts.auxiliary ? (
            <details className="aq-workspace-fold">
              <summary>展开{opts.title}<span>已取得数据 · 补充观察</span></summary>
              <div className="aq-workspace-fold-body">{opts.children}</div>
            </details>
          ) : opts.children
        ) : (
          <EmptyState title={opts.emptyTitle} detail={opts.emptyDetail} />
        )}
      </section>
    );
  };

  return (
    <div className="aq-page">
      <header className="aq-page-head">
        <div>
          <p className="aq-eyebrow">
            <Globe2 aria-hidden="true" />
            AQSP · 市场环境
          </p>
          <div className="aq-title-row">
            <h1>市场环境</h1>
            {/* 这是**取数时刻**，不是数据时间。各板块的数据时间在各自区头标注
                （指数/外围/成交额榜），没有的就写「未标注」——不要用这个时间兜底。 */}
            {view?.updated ? <strong>取数 {view.updated}</strong> : null}
          </div>
          <p className="aq-page-sub">先看大盘整体，再看行业强弱；情绪与榜单作为补充依据。</p>
        </div>
        <button type="button" className="aq-btn" onClick={refresh} title={loading ? "取消未完成的读取并重新刷新" : "刷新市场数据"}>
          <RefreshCw className={cn(loading && "aq-spin")} aria-hidden="true" />
          {loading ? "重新读取" : "刷新"}
        </button>
      </header>

      {view && availability ? <PageOutline items={[
        { id: "market-overall", label: "大盘整体" },
        { id: "market-industries", label: "行业方向" },
        { id: "market-supporting", label: "情绪、成交与外围" },
      ]} /> : null}

      {/* 「接口成功但源不可达」这一档：各板块的 failedSections 覆盖不到它，
          因为后端在这种情况下返回的是 200 + 空载荷。没有这条提示，
          空面板会被读成「今天没数据」——那是一句关于市场的假陈述。 */}
      {sourceNotice ? (
        <ToneCallout tone="warn" title={sourceNotice.title} detail={sourceNotice.detail} />
      ) : null}

      {/* 市场级风险提示：回答"今天能不能动"。只做提示，不参与打分。 */}
      <MarketRiskBanner />

      {loading && !view ? <LoadingState label="正在读取市场环境数据…" /> : null}

      {!loading && !view ? (
        <StatePanel tone="warn">市场环境数据暂不可用，请确认后端已启动。</StatePanel>
      ) : null}

      {view && availability ? (
        <>
          <section id="market-overall" className="aq-module-group" aria-label="大盘整体">
            <SectionHeader number="01 · 大盘整体" title="市场在什么状态" description="指数表现和全市场宽度分别核对，不能相互替代。" />
          {section({
            id: "market-indices",
            source: "indices",
            title: "大盘指数",
            description: `上证 / 深证成指 / 创业板指 / 沪深300${view.indicesUpdated ? ` · 数据时间 ${formatEvidenceTime(view.indicesUpdated)}` : " · 数据时间未标注"}`,
            icon: TrendingUp,
            available: availability.indices,
            emptyTitle: "指数行情未返回",
            emptyDetail: "行情源未返回指数数据，可稍后刷新重试。",
            children: <IndexCards view={view} />,
          })}
          {section({
            id: "market-breadth",
            source: "overview",
            title: "市场宽度",
            description: "涨跌家数 · 涨跌停 · 宽度分档",
            icon: BarChart3,
            available: availability.breadth,
            emptyTitle: "涨跌家数未返回",
            emptyDetail: "市场活跃度数据源本次未返回；成交额榜、行业榜与板块资金流不受影响。",
            children: <BreadthBlock view={view} />,
          })}
          </section>
          <section id="market-industries" className="aq-module-group" aria-label="行业方向">
            <SectionHeader number="02 · 行业方向" title="哪些方向更强" description="先比较行业涨跌，再核对资金流；强弱榜单不等于个股买点。" />
          {section({
            id: "market-industry-ranking",
            source: "industry",
            title: "行业涨跌榜",
            description: `全行业涨跌幅排名${view.industryTotal ? ` · 共 ${view.industryTotal} 个行业` : ""}`,
            icon: Activity,
            available: availability.industry,
            emptyTitle: "行业排名未返回",
            emptyDetail: "行业板块数据源本次未返回。",
            children: <IndustryBlock view={view} />,
          })}
          {section({
            id: "market-sector-flow",
            source: "overview",
            title: "板块资金流",
            description: "行业资金净流入 / 净流出前列",
            icon: BarChart3,
            available: availability.sectors,
            emptyTitle: "板块资金流未返回",
            emptyDetail: "行业资金流数据源本次未返回；涨跌家数不受影响。",
            children: <SectorFlowBlock view={view} />,
          })}
          </section>
          <section id="market-supporting" className="aq-module-group" aria-label="补充观察">
            <SectionHeader number="03 · 补充观察" title="情绪、成交与外围" description="需要时展开数据；读取状态保持可见，不单独形成买卖结论。" />
          {section({
            id: "market-emotion",
            source: "emotion",
            auxiliary: true,
            title: "短线情绪",
            description: `连板梯队 · 封板率 / 炸板率 / 晋级率 · 连板股清单${view.emotion?.date ? ` · 数据交易日 ${view.emotion.date}（回溯最近有数据的交易日）` : " · 数据交易日未标注"}`,
            icon: Flame,
            available: availability.emotion,
            emptyTitle: "短线情绪未返回",
            emptyDetail: "连续回溯 8 个自然日，涨停池都成功返回但为空 —— 通常是长假或停市；源取数失败会另行标注，不会被说成「今天没有数据」。",
            children: <EmotionBlock view={view} onPick={setPicked} />,
          })}
          {section({
            id: "market-turnover",
            source: "turnover",
            auxiliary: true,
            title: "成交额榜",
            description: `全市场成交额 Top20 · 客观榜单，非推荐${view.turnoverUpdated ? ` · 数据时间 ${formatEvidenceTime(view.turnoverUpdated)}` : " · 数据时间未标注"}`,
            icon: Layers,
            available: availability.turnover,
            emptyTitle: "成交额榜未返回",
            emptyDetail: "行情中心本次未返回榜单数据。",
            children: <TurnoverBlock view={view} onPick={setPicked} />,
          })}
          {section({
            id: "market-global",
            source: "global",
            auxiliary: true,
            title: "隔夜外围",
            description: `美股 / 港股指数 —— A 股开盘前的外部环境${view.globalUpdated ? ` · 数据时间 ${formatEvidenceTime(view.globalUpdated)}` : " · 数据时间未标注"}`,
            icon: Globe2,
            available: availability.global,
            emptyTitle: "外围指数未返回",
            emptyDetail: "海外指数数据源本次未返回。",
            children: <GlobalBlock view={view} />,
          })}
          </section>
        </>
      ) : null}

      <StockDetailDrawer symbol={picked} onClose={() => setPicked(null)} />
    </div>
  );
}
