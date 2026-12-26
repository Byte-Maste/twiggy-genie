// Tool trace: the readable list of tools Genie called for one reply (name, arguments, result, time).

export interface TraceItem {
  tool: string;
  args: Record<string, unknown>;
  ok?: boolean;        // undefined while the tool is still running
  summary?: string;
  latency_ms?: number;
}

// {"max_price": 300, "veg_only": true} -> "max_price=300, veg_only=true"
function formatArgs(args: Record<string, unknown>) {
  const parts = Object.entries(args).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`);
  return parts.join(", ");
}

export function ToolTrace({ items, live }: { items: TraceItem[]; live: boolean }) {
  if (items.length === 0) return null;
  return (
    <details className="trace" open={live}>
      <summary>{live ? "Working…" : "How Genie did it"} · {items.length} tool call{items.length > 1 ? "s" : ""}</summary>
      <ol>
        {items.map((item, i) => (
          <li key={i} className={item.ok === undefined ? "running" : item.ok ? "ok" : "failed"}>
            <span className="badge">{item.ok === undefined ? "…" : item.ok ? "ok" : "refused"}</span>
            <code>{item.tool}({formatArgs(item.args)})</code>
            {item.summary && <span className="muted"> → {item.summary}</span>}
            {item.latency_ms !== undefined && <span className="muted small"> · {item.latency_ms} ms</span>}
          </li>
        ))}
      </ol>
    </details>
  );
}
