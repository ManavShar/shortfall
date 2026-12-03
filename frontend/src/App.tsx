import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, streamEvents, type CaseView, type Scenario, type TraceEvent } from "./api";
import { PlanGraph } from "./components/PlanGraph";
import { Timeline } from "./components/Timeline";
import { GatePanel } from "./components/Gate";
import { AllocationView, AlternativesView, CaseSpecView, OutboxView, SourcesView } from "./components/Views";
import { shortId } from "./components/Cited";

const FAULTS: [string, string][] = [
  ["openfda", "openFDA down"],
  ["rxnav", "RxNav down"],
];

type Tab = "decision" | "case" | "alternatives" | "allocation" | "outputs" | "sources";

function statusPill(status?: string, busy?: boolean) {
  if (busy) return <span className="pill brand"><span className="dot live" /> working</span>;
  switch (status) {
    case "awaiting_human":
      return <span className="pill human"><span className="dot" /> needs decision</span>;
    case "done":
      return <span className="pill ok">complete</span>;
    case "refused":
      return <span className="pill bad">out of scope</span>;
    case "error":
      return <span className="pill bad">error</span>;
    default:
      return <span className="pill">{status || "new"}</span>;
  }
}

function Logo() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden>
      <rect width="32" height="32" rx="7" fill="var(--brand)" />
      <rect x="7" y="18" width="4" height="7" rx="1" fill="var(--brand-ink)" />
      <rect x="14" y="13" width="4" height="12" rx="1" fill="var(--brand-ink)" />
      <rect x="21" y="7" width="4" height="18" rx="1" fill="var(--accent)" />
    </svg>
  );
}

export default function App() {
  const [health, setHealth] = useState<any>(null);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [cases, setCases] = useState<any[]>([]);
  const [caseId, setCaseId] = useState<string | null>(() => new URLSearchParams(location.search).get("case"));
  const [view, setView] = useState<CaseView | null>(null);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [tab, setTab] = useState<Tab>("case");
  const [source, setSource] = useState<{ id: string; data?: any; err?: string } | null>(null);
  const [settings, setSettings] = useState(false);
  const [theme, setTheme] = useState<string>(() => {
    try {
      return localStorage.getItem("sf-theme") || "";
    } catch {
      return "";
    }
  });
  const refetch = useRef<number | null>(null);

  useEffect(() => {
    if (theme) document.documentElement.setAttribute("data-theme", theme);
    else document.documentElement.removeAttribute("data-theme");
    try {
      localStorage.setItem("sf-theme", theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const loadCases = useCallback(() => api.cases().then(setCases).catch(() => {}), []);
  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
    api.scenarios().then(setScenarios).catch(() => {});
    loadCases();
    const t = setInterval(() => api.health().then(setHealth).catch(() => {}), 30000);
    return () => clearInterval(t);
  }, [loadCases]);

  const loadView = useCallback(
    (id: string) =>
      api
        .getCase(id)
        .then((v) => {
          setView(v);
          if (v.gate && !v.busy) setTab("decision");
        })
        .catch(() => {}),
    [],
  );

  useEffect(() => {
    if (!caseId) {
      setView(null);
      setEvents([]);
      history.replaceState(null, "", location.pathname);
      return;
    }
    history.replaceState(null, "", `?case=${caseId}`);
    setEvents([]);
    setTab("case");
    loadView(caseId);
    const stop = streamEvents(caseId, (e) => {
      setEvents((prev) => (prev.some((p) => p.seq === e.seq) ? prev : [...prev, e]));
      if (["gate", "status", "plan", "agent_end", "done", "refusal", "human", "veto", "change", "error"].includes(e.kind)) {
        if (refetch.current) window.clearTimeout(refetch.current);
        refetch.current = window.setTimeout(() => {
          loadView(caseId);
          loadCases();
        }, 250);
      }
    });
    return stop;
  }, [caseId, loadView, loadCases]);

  // Fallback refresh while a case is working, in case the event stream is throttled or dropped.
  useEffect(() => {
    if (!caseId || !view?.busy) return;
    const t = window.setInterval(() => loadView(caseId), 5000);
    return () => window.clearInterval(t);
  }, [caseId, view?.busy, loadView]);

  const openSource = useCallback(
    (id: string) => {
      setSource({ id });
      api
        .source(id, caseId || undefined)
        .then((d) => setSource({ id, data: d }))
        .catch((e) => setSource({ id, err: String(e.message || e) }));
    },
    [caseId],
  );

  const lastPlan = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) if (events[i].kind === "plan") return events[i];
    return null;
  }, [events]);
  const plan = view?.plan?.length ? view.plan : lastPlan?.plan || [];
  // Highlight only tasks a re-plan touched, not every task of the first full plan.
  const changed = lastPlan && !(lastPlan.text || "").startsWith("Plan drawn up") ? lastPlan.changed || [] : [];
  const live = !!view?.busy || (events.length > 0 && !view);

  const counts = {
    alternatives: (view?.candidates || []).filter((c) => c.status !== "vetoed" && c.status !== "rejected").length,
    sources: Object.keys(view?.sources_used || {}).length,
    outputs: Object.keys(view?.drafts || {}).length,
  };

  const llmBadge = () => {
    const l = health?.llm;
    const active = l?.providers?.find?.((p: any) => p.configured && !p.cooling_down) || l?.active;
    if (!health) return <span className="pill bad">backend offline</span>;
    if (!active) return <span className="pill warn">no model configured</span>;
    return (
      <span className="pill ok" title={active.base_url || ""}>
        <span className="dot" /> {active.name || active.provider}: {String(active.model || "").split("/").pop()}
      </span>
    );
  };

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand">
          <Logo />
          <div>
            <div className="brand-name">Shortfall</div>
            <div className="brand-sub">Drug-shortage response</div>
          </div>
        </div>
        <div className="rail-section">
          <button className="btn primary block" onClick={() => setCaseId(null)}>
            New case
          </button>
        </div>
        <div className="rail-title" style={{ padding: "4px 18px" }}>
          Cases
        </div>
        <div className="rail-list">
          {cases.length === 0 && <div className="small muted" style={{ padding: "4px 6px" }}>No cases yet.</div>}
          {cases.map((c) => (
            <button key={c.case_id} className={`case-item ${c.case_id === caseId ? "active" : ""}`} onClick={() => setCaseId(c.case_id)}>
              <div className="t">{c.drug ? c.drug[0].toUpperCase() + c.drug.slice(1) : c.request}</div>
              <div className="s">
                {statusPill(c.status)}
                <span>{new Date(c.created * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
              </div>
            </button>
          ))}
        </div>
        <div className="rail-foot stack">
          <div>{llmBadge()}</div>
          <div className="row">
            <button className="btn sm" onClick={() => setSettings(true)}>
              Model settings
            </button>
            <button className="btn sm ghost" onClick={() => setTheme(theme === "dark" ? "light" : theme === "light" ? "" : "dark")} title="Theme">
              {theme === "dark" ? "Dark" : theme === "light" ? "Light" : "Auto"}
            </button>
          </div>
          <div className="small">Khor Health Network is fictional. Decision support for pharmacists only.</div>
        </div>
      </aside>

      <main className="main">
        {!caseId ? (
          <Start scenarios={scenarios} onStart={(id) => { setCaseId(id); loadCases(); }} />
        ) : (
          <>
            <div className="case-head">
              <div className="row">
                <h1 className="grow">{view?.case_spec?.drug ? `${view.case_spec.drug[0].toUpperCase()}${view.case_spec.drug.slice(1)} shortage` : "New case"}</h1>
                {view?.allocation?.tier && <span className="pill warn">{view.allocation.tier}</span>}
                {statusPill(view?.status, view?.busy)}
              </div>
              <div className="req">{view?.request || events.find((e) => e.kind === "request")?.text}</div>
              {view?.final_summary && <div className={`callout ${view.status === "refused" ? "err" : "done"}`} style={{ marginTop: 8 }}>{view.final_summary}</div>}
            </div>
            {plan.length > 0 && <PlanGraph key={plan.map((t) => t.id).join("|")} plan={plan} changed={changed} gateTask={view?.gate?.task} />}
            <div className="body">
              <section className="col">
                <div className="col-h">
                  <span className="title">Agent activity</span>
                  <span className="muted small">{events.filter((e) => e.kind === "tool_call").length} tool calls</span>
                  <span className="grow" />
                  {view?.faults && view.faults.length > 0 && <span className="pill warn">faults: {view.faults.join(", ")}</span>}
                </div>
                <Timeline events={events} onCite={openSource} live={live} />
                <ChangeBox caseId={caseId} view={view} />
              </section>
              <section className="col">
                <div className="tabs">
                  {view?.gate && !view.busy && (
                    <button className={`tab ${tab === "decision" ? "active" : ""}`} onClick={() => setTab("decision")}>
                      Decision <span className="count alert">1</span>
                    </button>
                  )}
                  {(["case", "alternatives", "allocation", "outputs", "sources"] as Tab[]).map((t) => (
                    <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
                      {t[0].toUpperCase() + t.slice(1)}
                      {t in counts && (counts as any)[t] > 0 && <span className="count">{(counts as any)[t]}</span>}
                    </button>
                  ))}
                </div>
                <div className="scroll">
                  <div className="panel">
                    {tab === "decision" && view?.gate && !view.busy && (
                      <GatePanel
                        gate={view.gate}
                        busy={!!view.busy}
                        onCite={openSource}
                        onSubmit={async (answer) => {
                          await api.resume(caseId, answer);
                          setTab("case");
                          setTimeout(() => loadView(caseId), 300);
                        }}
                      />
                    )}
                    {tab === "decision" && (!view?.gate || view.busy) && <div className="empty">No decision is waiting.</div>}
                    {tab === "case" && view && <CaseTab c={view} />}
                    {tab === "alternatives" && view && <AlternativesView c={view} onCite={openSource} />}
                    {tab === "allocation" && <AllocationView a={view?.allocation} onCite={openSource} />}
                    {tab === "outputs" && view && <OutboxView c={view} onCite={openSource} />}
                    {tab === "sources" && view && <SourcesView c={view} onCite={openSource} />}
                  </div>
                </div>
              </section>
            </div>
          </>
        )}
      </main>

      {source && <SourceDrawer s={source} onClose={() => setSource(null)} />}
      {settings && <Settings onClose={() => { setSettings(false); api.health().then(setHealth).catch(() => {}); }} />}
    </div>
  );
}

function CaseTab({ c }: { c: CaseView }) {
  const m = c.metrics || {};
  const totals = Object.values(m).reduce(
    (acc: any, a: any) => ({ llm: acc.llm + (a.llm_calls || 0), tools: acc.tools + (a.tool_calls || 0) }),
    { llm: 0, tools: 0 },
  );
  const providers = Array.from(new Set(Object.values(m).flatMap((a: any) => a.providers || [])));
  return (
    <div className="stack">
      <CaseSpecView c={c} />
      {(c.plan || []).length > 0 && (
        <div className="card">
          <div className="card-h">
            <h3>Plan progress</h3>
            <span className="small muted">
              {(c.plan || []).filter((t) => t.status === "done").length}/{(c.plan || []).length} done
            </span>
          </div>
          <div className="card-b">
            <table className="t">
              <tbody>
                {(c.plan || []).map((t) => (
                  <tr key={t.id}>
                    <td style={{ width: 22 }}>
                      <span className={`dot`} style={{ color: t.status === "done" ? "var(--ok)" : t.status === "running" ? "var(--brand)" : t.status === "failed" ? "var(--bad)" : "var(--line)" }} />
                    </td>
                    <td>
                      {t.title}
                      {t.note && <div className="muted small">{t.note}</div>}
                    </td>
                    <td className="muted small">{t.result}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <div className="card">
        <div className="card-h">
          <h3>Run</h3>
        </div>
        <div className="card-b small">
          {totals.llm} model calls, {totals.tools} tool calls{providers.length ? ` · ${providers.join(", ")}` : ""}
        </div>
      </div>
    </div>
  );
}

function ChangeBox({ caseId, view }: { caseId: string; view: CaseView | null }) {
  const [text, setText] = useState("");
  const [msg, setMsg] = useState("");
  const [faults, setFaults] = useState<string[]>([]);
  useEffect(() => setFaults(view?.faults || []), [view?.faults]);
  const done = view?.status === "refused";
  return (
    <div className="composer">
      <div className="row">
        <textarea
          className="textarea grow"
          style={{ minHeight: 42, height: 42 }}
          placeholder="Add new information at any time, e.g. 'ICU census up by 6' or 'patients include penicillin anaphylaxis'"
          value={text}
          disabled={done}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && text.trim()) {
              e.preventDefault();
              api.change(caseId, text.trim()).then((r) => setMsg(`Change ${r.result}`));
              setText("");
            }
          }}
        />
        <button
          className="btn"
          disabled={!text.trim() || done}
          onClick={() => {
            api.change(caseId, text.trim()).then((r) => setMsg(`Change ${r.result}`));
            setText("");
          }}
        >
          Send
        </button>
      </div>
      <div className="row small muted" style={{ marginTop: 6 }}>
        <span>Simulate:</span>
        {FAULTS.map(([k, label]) => (
          <label key={k} className="toggle">
            <input
              type="checkbox"
              checked={faults.includes(k)}
              disabled={!!view?.busy}
              onChange={(e) => {
                const f = e.target.checked ? [...faults, k] : faults.filter((x) => x !== k);
                setFaults(f);
                api.faults(caseId, f).catch((err) => setMsg(String(err.message)));
              }}
            />
            {label}
          </label>
        ))}
        <span className="grow" />
        <span>{msg}</span>
      </div>
    </div>
  );
}

function Start({ scenarios, onStart }: { scenarios: Scenario[]; onStart: (id: string) => void }) {
  const [text, setText] = useState("");
  const [faults, setFaults] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const go = async (req: string, f: string[]) => {
    setBusy(true);
    setErr("");
    try {
      const r = await api.newCase(req, f);
      onStart(r.case_id);
    } catch (e: any) {
      setErr(e.message || String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="start">
      <h1>Medicine shortage response</h1>
      <p className="lead">
        Describe a shortage. A team of agents establishes the facts, finds and safety-checks alternatives from FDA labels, WHO guidance and network
        policy, plans how to allocate remaining stock across the three sites, and drafts the protocol and notifications. You approve each decision.
      </p>
      <div className="card">
        <div className="card-b">
          <textarea
            className="textarea"
            style={{ minHeight: 110 }}
            placeholder="e.g. Cisplatin 50 mg/50 mL vials are on national shortage. The oncology centre uses most of it..."
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="row" style={{ marginTop: 10 }}>
            <span className="small muted">Simulate outage:</span>
            {FAULTS.map(([k, label]) => (
              <label key={k} className="toggle">
                <input type="checkbox" checked={faults.includes(k)} onChange={(e) => setFaults(e.target.checked ? [...faults, k] : faults.filter((x) => x !== k))} />
                {label}
              </label>
            ))}
            <span className="grow" />
            <button className="btn primary" disabled={busy || text.trim().length < 3} onClick={() => go(text.trim(), faults)}>
              {busy ? "Starting" : "Start case"}
            </button>
          </div>
          {err && <div className="small" style={{ color: "var(--bad)", marginTop: 6 }}>{err}</div>}
        </div>
      </div>
      {scenarios.length > 0 && (
        <>
          <div className="rail-title" style={{ marginTop: 26, padding: 0 }}>
            Scenarios
          </div>
          <div className="scen-grid">
            {scenarios.map((s) => (
              <button key={s.id} className="scen" onClick={() => go(s.request, s.faults || [])} disabled={busy}>
                <div className="st">{s.title}</div>
                <div className="sd">{s.request}</div>
                <div className="row" style={{ marginTop: 8, flexWrap: "wrap" }}>
                  {(s.tests || []).slice(0, 3).map((t) => (
                    <span key={t} className="pill">
                      {t.replace("_", " ")}
                    </span>
                  ))}
                  {(s.faults || []).length > 0 && <span className="pill warn">outage</span>}
                  {(s.changes || []).length > 0 && <span className="pill human">mid-run change</span>}
                </div>
              </button>
            ))}
          </div>
          <p className="small muted" style={{ marginTop: 10 }}>
            Scenarios with a mid-run change list the change text in the evaluation file; type it into the activity box when the named step is reached.
          </p>
        </>
      )}
    </div>
  );
}

function SourceDrawer({ s, onClose }: { s: { id: string; data?: any; err?: string }; onClose: () => void }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const d = s.data;
  return (
    <>
      <div className="drawer-bg" onClick={onClose} />
      <div className="drawer" role="dialog" aria-label="Source passage">
        <div className="drawer-h">
          <div className="grow">
            <div className="mono small" style={{ color: "var(--brand)" }}>
              {shortId(s.id)}
            </div>
            <div style={{ fontWeight: 600 }}>{d?.title || "Loading source"}</div>
            {d?.url && (
              <a className="small" href={d.url.startsWith("http") ? d.url : undefined} target="_blank" rel="noreferrer">
                {d.url}
              </a>
            )}
            {d?.meta?.synthetic && <div className="pill warn" style={{ marginTop: 4 }}>synthetic policy document</div>}
          </div>
          <button className="btn sm" onClick={onClose}>
            Close
          </button>
        </div>
        <div className="drawer-b">{s.err ? <span style={{ color: "var(--bad)" }}>{s.err}</span> : d?.text || <div className="spinner" />}</div>
      </div>
    </>
  );
}

function Settings({ onClose }: { onClose: () => void }) {
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [token, setToken] = useState("");
  const [msg, setMsg] = useState("");
  return (
    <>
      <div className="drawer-bg" onClick={onClose} />
      <div className="drawer" role="dialog" aria-label="Model settings">
        <div className="drawer-h">
          <div className="grow">
            <div style={{ fontWeight: 600 }}>Model endpoint</div>
            <div className="small muted">
              Point Shortfall at any OpenAI-compatible endpoint (Groq, a self-hosted vLLM or Ollama server). Several models can be given, comma-separated.
            </div>
          </div>
          <button className="btn sm" onClick={onClose}>
            Close
          </button>
        </div>
        <div className="drawer-b stack" style={{ whiteSpace: "normal" }}>
          <input className="input" placeholder="Base URL, e.g. https://api.groq.com/openai/v1" value={url} onChange={(e) => setUrl(e.target.value)} />
          <input className="input" placeholder="API key" type="password" value={key} onChange={(e) => setKey(e.target.value)} />
          <input className="input" placeholder="Model (optional)" value={model} onChange={(e) => setModel(e.target.value)} />
          <input className="input" placeholder="Admin token (required on the public deployment)" type="password" value={token} onChange={(e) => setToken(e.target.value)} />
          <button
            className="btn primary"
            disabled={!url || !key}
            onClick={() =>
              api
                .setPrimary(url, key, model, token)
                .then(() => setMsg("Saved. The endpoint is used for new model calls."))
                .catch((e) => setMsg(`Failed: ${e.message}`))
            }
          >
            Save
          </button>
          {msg && <div className="small">{msg}</div>}
        </div>
      </div>
    </>
  );
}
