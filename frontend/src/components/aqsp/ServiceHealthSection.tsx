// 「服务状态」段（数据页 03）：后端版本 + 各数据源健康。
//
// 2026-12-08 从 DataPage 抽出来：研究快照读不到时，这一块**仍然应该能显示**。
// 后端活着但快照没产出（早盘管线还没跑）是最常见的故障形态，那时页面只剩一句
// 「读不到研究快照」，把「后端是活的、只是数据没到」和「后端挂了」混成一种。
// 自取数据（不依赖快照）才能在这两种情况下给出不同答案。
import { useEffect, useState } from "react";
import { SectionHeader } from "@/components/ui/primitives";
import { api, type HealthPayload } from "@/lib/api";

export function ServiceHealthSection({ generatedAt }: { generatedAt?: string }) {
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .health()
      .then((value) => { if (alive) setHealth(value); })
      .catch((reason: unknown) => {
        if (alive) setError(reason instanceof Error ? reason.message : "读取失败");
      });
    return () => { alive = false; };
  }, []);

  return (
    <section className="aq-section" aria-label="服务状态">
      <SectionHeader
        number="03 · 服务状态"
        title="后端与各数据源"
        description={health ? `版本 ${health.version} · 发布 ${health.release_sha.slice(0, 8)}` : "读取中"}
        count={health?.sources.length}
      />
      {error ? <p className="aq-note">健康检查读取失败：{error}</p> : null}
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
      {generatedAt ? <p className="aq-note">快照生成于 {generatedAt}</p> : null}
    </section>
  );
}
