// 今日研究台的一行「推送」状态（#662 的第二落点）。
//
// 为什么不能只放在「数据」页：用户的真实问题是「今天怎么没收到推荐」，而他是在
// **今日研究**页问这句话的。把答案放在另一个模块里，等于要求他先知道去哪找。
//
// 判读全部复用 `@/lib/push-health-view`（三态与「缺失 ≠ 0 次推送」的规则只写一处），
// 这里只负责取数与排版。
//
// 🔴 只在**当天**渲染。历史日期下「今日推送」是另一个日期的状态，显示出来就是
// 张冠李戴 —— 与本仓「不拿今天的状态冒充历史日」同一条红线。
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Tag } from "@/components/ui/primitives";
import { api, type PushHealthPayload } from "@/lib/api";
import { buildPushHealthView } from "@/lib/push-health-view";

export function PushHealthLine() {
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
    <p className="aq-lead-detail">
      <b>推送</b>
      <span>
        <Tag tone={view.tone}>{view.headline}</Tag>
        {view.detail ? <span className="aq-status-muted"> {view.detail}</span> : null}
        {" "}
        <Link to="/data">明细</Link>
      </span>
    </p>
  );
}
