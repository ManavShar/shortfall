import { useEffect, useMemo, useRef, useState } from "react";
import type { TraceEvent } from "../api";
import { Cited, shortId, citeClass } from "./Cited";

export const AGENT_META: Record<string, { label: string; color: string }> = {
  supervisor: { label: "Supervisor", color: "var(--a-supervisor)" },
  intake: { label: "Intake", color: "var(--a-intake)" },
  shortage_intel: { label: "Shortage intel", color: "var(--a-shortage)" },
  evidence: { label: "Clinical evidence", color: "var(--a-evidence)" },
  safety: { label: "Safety", color: "var(--a-safety)" },
  supply: { label: "Supply & allocation", color: "var(--a-supply)" },
  comms: { label: "Communications", color: "var(--a-comms)" },
  verifier: { label: "Verifier", color: "var(--a-verifier)" },
  dispatch: { label: "Dispatch", color: "var(--a-comms)" },
  pharmacist: { label: "Pharmacist", color: "var(--human)" },
  system: { label: "System", color: "var(--muted)" },
};

type Item = { ev: TraceEvent; result?: TraceEvent };

function summariseArgs(args?: Record<string, unknown>) {
  if (!args) return "";
  return Object.entries(args)
    .map(([k, v]) => `${k}=${typeof v === "string" ? JSON.stringify(v) : JSON.stringify(v)}`)
    .join(", ");
}

function ToolItem({ item, onCite }: { item: Item; onCite: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const r = item.result;
  const failed = r && !r.ok;
  const res = r?.result;
  const passages: any[] = res?.passages || [];
  const via: string | undefined = res?.retrieved_via;
  return (
    <div className={`tl-item tool ${failed ? "fail" : ""}`}>
      <div className="tl-tool">
        <span className="name">{item.ev.tool}</span>
        <span className="args" title={summariseArgs(item.ev.args)}>
          {summariseArgs(item.ev.args)}
        </span>
      </div>
      <div className="row small" style={{ marginTop: 2, flexWrap: "wrap" }}>
        {!r && <span className="pill">running</span>}
        {r && !failed && <span className="pill ok">ok · {r.latency_ms} ms</span>}
        {r && failed && <span className={`pill ${r.approval_required ? "human" : "bad"}`}>{r.approval_required ? "blocked: needs approval" : "failed"}</span>}
        {via && via.includes("unreachable") && <span className="pill warn">fallback: cache</span>}
        {passages.length > 0 && <span className="muted">{passages.length} passage(s)</span>}
        {r && (
          <button className="expander" onClick={() => setOpen(!open)}>
            {open ? "hide" : "details"}
          </button>
        )}
      </div>
      {failed && <div className="small" style={{ color: "var(--bad)", marginTop: 2 }}>{r?.error}</div>}
      {open && r && (
        <div className="tl-detail">
          {passages.length > 0 ? (
            passages.slice(0, 6).map((p) => (
              <div className="passage" key={p.id}>
                <button className={citeClass(p.id)} onClick={() => onCite(p.id)}>
                  {shortId(p.id)}
                </button>{" "}
                <span className="muted small">{p.title || p.section}</span>
                <div>{(p.text || "").slice(0, 320)}{(p.text || "").length > 320 ? "…" : ""}</div>
              </div>
            ))
          ) : (
            <pre>{JSON.stringify(res ?? r.error, null, 1).slice(0, 4000)}</pre>
          )}
        </div>
      )}
    </div>
  );
}

function Submit({ ev }: { ev: TraceEvent }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="tl-item">
      <span className="small">Structured result submitted</span>{" "}
      <button className="expander" onClick={() => setOpen(!open)}>
        {open ? "hide" : "view"}
      </button>
      {open && (
        <div className="tl-detail">
          <pre>{JSON.stringify(ev.output, null, 1).slice(0, 6000)}</pre>
        </div>
      )}
    </div>
  );
}

export function Timeline({ events, onCite, live }: { events: TraceEvent[]; onCite: (id: string) => void; live: boolean }) {
  const end = useRef<HTMLDivElement>(null);
  const [stick, setStick] = useState(true);

  const groups = useMemo(() => {
    const items: Item[] = [];
    const openCalls: Item[] = [];
    for (const ev of events) {
      if (["llm", "status", "agent_end"].includes(ev.kind)) continue;
      if (ev.kind === "tool_result") {
        const idx = openCalls.findIndex((c) => c.ev.tool === ev.tool && c.ev.agent === ev.agent);
        if (idx >= 0) {
          openCalls[idx].result = ev;
          openCalls.splice(idx, 1);
          continue;
        }
      }
      const it: Item = { ev };
      if (ev.kind === "tool_call") openCalls.push(it);
      items.push(it);
    }
    const out: { agent: string; items: Item[] }[] = [];
    for (const it of items) {
      const a = it.ev.agent;
      const last = out[out.length - 1];
      if (last && last.agent === a) last.items.push(it);
      else out.push({ agent: a, items: [it] });
    }
    return out;
  }, [events]);

  useEffect(() => {
    if (stick) end.current?.scrollIntoView({ block: "end" });
  }, [events.length, stick]);

  return (
    <div
      className="scroll"
      onScroll={(e) => {
        const el = e.currentTarget;
        setStick(el.scrollHeight - el.scrollTop - el.clientHeight < 80);
      }}
    >
      <div className="tl">
        {groups.length === 0 && <div className="empty">Agent activity will appear here.</div>}
        {groups.map((g, gi) => {
          const meta = AGENT_META[g.agent] || { label: g.agent, color: "var(--muted)" };
          return (
            <div key={gi}>
              <div className="tl-agent">
                <span className="badge" style={{ background: meta.color }}>
                  {meta.label}
                </span>
              </div>
              {g.items.map((it, i) => (
                <Row key={i} it={it} onCite={onCite} />
              ))}
            </div>
          );
        })}
        {live && (
          <div className="row small muted" style={{ marginTop: 10 }}>
            <div className="spinner" /> working
          </div>
        )}
        <div ref={end} />
      </div>
    </div>
  );
}

function Row({ it, onCite }: { it: Item; onCite: (id: string) => void }) {
  const ev = it.ev;
  switch (ev.kind) {
    case "request":
      return <div className="callout human">{ev.text}</div>;
    case "tool_call":
      return <ToolItem item={it} onCite={onCite} />;
    case "tool_result":
      return (
        <div className={`tl-item tool ${ev.ok ? "" : "fail"}`}>
          <span className="name mono">{ev.tool}</span> {ev.ok ? "ok" : ev.error}
        </div>
      );
    case "agent_start":
      return <div className="tl-item small muted">{ev.text}</div>;
    case "route":
      return <div className="tl-item small muted">{ev.text}</div>;
    case "thought":
      return (
        <div className="tl-item small" style={{ fontStyle: "italic", color: "var(--ink-2)" }}>
          <Cited text={ev.text} onCite={onCite} />
        </div>
      );
    case "submit":
      return <Submit ev={ev} />;
    case "plan":
      return (
        <div className="tl-item plan">
          <div className="callout plan">
            <strong>Plan</strong> · {ev.text}
            {ev.changed && ev.changed.length > 0 && <div className="small muted">Tasks affected: {ev.changed.join(", ")}</div>}
          </div>
        </div>
      );
    case "decision":
      return (
        <div className="tl-item decision">
          <div className="callout plan">{ev.text}</div>
        </div>
      );
    case "veto":
      return (
        <div className="tl-item veto">
          <div className="callout veto">
            <strong>Veto</strong> · {ev.text}
          </div>
        </div>
      );
    case "change":
      return (
        <div className="tl-item human">
          <div className="callout human">
            <strong>New information</strong> · {ev.text}
          </div>
        </div>
      );
    case "human":
      return (
        <div className="tl-item human">
          <div className="callout human">
            <strong>{ev.gate}</strong>: {ev.action}
            {ev.text && ev.text !== ev.action ? ` · ${ev.text}` : ""}
          </div>
        </div>
      );
    case "gate":
      return (
        <div className="tl-item human">
          <div className="callout human">Waiting for pharmacist approval</div>
        </div>
      );
    case "verification":
      return <div className="tl-item small">{ev.text}</div>;
    case "refusal":
      return <div className="callout err">{ev.text}</div>;
    case "done":
      return <div className="callout done">{ev.text}</div>;
    case "error":
      return <div className="callout err">{ev.text}</div>;
    default:
      return <div className="tl-item small muted">{ev.text}</div>;
  }
}
