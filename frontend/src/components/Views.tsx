import type { CaseView } from "../api";
import { Cited, CiteList, citeClass, shortId } from "./Cited";
import { CandidateCard } from "./Gate";

const pct = (v?: number) => (v === undefined || v === null ? "-" : `${Math.round(v * 100)}%`);

export function AllocationView({ a, onCite }: { a: any; onCite: (id: string) => void }) {
  if (!a || !a.allocations) return <div className="empty">No allocation plan yet.</div>;
  const cov = a.coverage_by_priority || {};
  const unmet = a.unmet_by_priority || {};
  return (
    <div className="stack">
      <div className="small muted">
        {a.product} · horizon {a.horizon_days} days · {a.tier}
      </div>
      <div className="stat-row">
        <div className="stat">
          <div className="v">{a.network_on_hand}</div>
          <div className="l">units on hand</div>
        </div>
        <div className="stat">
          <div className="v">{a.network_days_on_hand ?? "-"}</div>
          <div className="l">network days on hand</div>
        </div>
        <div className="stat">
          <div className="v">{pct(cov.P1)}</div>
          <div className="l">P1 demand covered</div>
        </div>
        <div className="stat">
          <div className="v">{(a.transfers || []).length}</div>
          <div className="l">transfers</div>
        </div>
      </div>
      {a.summary && (
        <p className="small" style={{ margin: 0 }}>
          <Cited text={a.summary} onCite={onCite} />
        </p>
      )}
      <table className="t">
        <thead>
          <tr>
            <th>Ward</th>
            <th>Pri.</th>
            <th style={{ textAlign: "right" }}>Daily</th>
            <th style={{ textAlign: "right" }}>Allocated</th>
            <th>Days covered</th>
            <th style={{ textAlign: "right" }}>Unmet</th>
          </tr>
        </thead>
        <tbody>
          {a.allocations.map((w: any) => {
            const frac = w.daily_demand ? Math.min(1, (w.days_covered || 0) / a.horizon_days) : 0;
            return (
              <tr key={w.ward_id}>
                <td>
                  {w.ward}
                  <div className="muted small">
                    {w.site_id} · {w.ward_id}
                  </div>
                </td>
                <td>
                  <span className={`pill ${w.priority === "P1" ? "bad" : w.priority === "P2" ? "warn" : ""}`}>{w.priority}</span>
                </td>
                <td className="num">{w.daily_demand}</td>
                <td className="num">{w.allocated}</td>
                <td>
                  <div className="row">
                    <div className={`bar ${frac < 1 ? "short" : w.priority === "P2" ? "p2" : w.priority === "P3" ? "p3" : ""}`} style={{ flex: 1 }}>
                      <span style={{ width: `${frac * 100}%` }} />
                    </div>
                    <span className="small mono">{w.days_covered ?? "-"}</span>
                  </div>
                </td>
                <td className="num" style={{ color: w.unmet >= 1 ? "var(--bad)" : undefined }}>
                  {w.unmet}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {(a.transfers || []).length > 0 && (
        <div>
          <div className="small" style={{ fontWeight: 600, marginBottom: 4 }}>
            Transfers
          </div>
          {a.transfers.map((t: any, i: number) => (
            <div key={i} className="row small" style={{ marginBottom: 2 }}>
              <span className="pill brand">
                {t.from} → {t.to}
              </span>
              <span>
                {t.units} units, lead time {t.lead_time_hours} h{t.cold_chain ? ", cold chain" : ""}
              </span>
            </div>
          ))}
        </div>
      )}
      <div className="row small" style={{ flexWrap: "wrap" }}>
        {Object.entries(unmet).map(([g, v]) =>
          (v as number) > 0 ? (
            <span key={g} className={`pill ${g === "P1" ? "bad" : "warn"}`}>
              unmet {g}: {String(v)}
            </span>
          ) : null,
        )}
      </div>
      {(a.escalations || []).map((e: string, i: number) => (
        <div key={i} className="callout veto small">
          {e}
        </div>
      ))}
    </div>
  );
}

export function AlternativesView({ c, onCite }: { c: CaseView; onCite: (id: string) => void }) {
  const cands = c.candidates || [];
  if (!cands.length) return <div className="empty">Alternatives appear here once the evidence agent has run.</div>;
  const order = ["approved", "recommended", "proposed", "rejected", "vetoed"];
  return (
    <div>
      {c.shortage_summary && (
        <div className="card" style={{ marginBottom: 12 }}>
          <div className="card-h">
            <h3>Shortage</h3>
            {c.shortage?.tier && <span className="pill warn">{c.shortage.tier}</span>}
          </div>
          <div className="card-b small">
            <Cited text={c.shortage_summary} onCite={onCite} />
          </div>
        </div>
      )}
      {[...cands]
        .sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status))
        .map((x) => (
          <CandidateCard key={x.drug} c={x} onCite={onCite} />
        ))}
      {(c.conflicts || []).length > 0 && (
        <div className="card" style={{ marginTop: 12 }}>
          <div className="card-h">
            <h3>Conflicts between sources</h3>
          </div>
          <div className="card-b stack">
            {c.conflicts!.map((x, i) => (
              <div key={i} className="small">
                <Cited text={x.summary} onCite={onCite} /> <CiteList ids={x.citations} onCite={onCite} />
                {x.resolution && <div className="muted">Decision: {x.resolution}</div>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function SourcesView({ c, onCite }: { c: CaseView; onCite: (id: string) => void }) {
  const s = Object.entries(c.sources_used || {});
  if (!s.length) return <div className="empty">Sources retrieved by the agents are listed here.</div>;
  const groups: Record<string, [string, any][]> = {};
  for (const e of s) (groups[e[1].source || "other"] ||= []).push(e);
  const names: Record<string, string> = {
    fda_label: "FDA product labels (openFDA)",
    fda_shortage: "FDA drug shortages database",
    policy: "Khor Health Network policies (synthetic)",
    who_eml: "WHO Model List of Essential Medicines 2025",
    who_aware: "WHO AWaRe Antibiotic Book",
  };
  const ver = c.verification || {};
  return (
    <div className="stack">
      {Object.keys(ver).length > 0 && (
        <div className="card">
          <div className="card-h">
            <h3>Source checks</h3>
          </div>
          <div className="card-b small">
            {Object.entries(ver).map(([k, r]: any) => (
              <div key={k}>
                <strong>{k === "verify_evidence" ? "Alternatives" : "Protocol and messages"}</strong>: {r.totals.claims} cited claims, {r.totals.flagged} failed the
                deterministic check (uncited dose, number not in source, unknown id), {r.totals.llm_unsupported} judged unsupported by the verifier model.
              </div>
            ))}
          </div>
        </div>
      )}
      {Object.entries(groups).map(([g, items]) => (
        <div key={g} className="card">
          <div className="card-h">
            <h3>{names[g] || g}</h3>
            <span className="pill">{items.length}</span>
          </div>
          <div className="card-b">
            {items.map(([id, m]) => (
              <div key={id} className="row small" style={{ marginBottom: 4 }}>
                <button className={citeClass(id)} onClick={() => onCite(id)}>
                  {shortId(id)}
                </button>
                <span className="muted" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {m.title}
                </span>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

export function OutboxView({ c, onCite }: { c: CaseView; onCite: (id: string) => void }) {
  const drafts = Object.values(c.drafts || {});
  const doc = c.document;
  return (
    <div className="stack">
      {doc && (
        <div className="card">
          <div className="card-h">
            <h3>Substitution protocol</h3>
            <a className="btn sm" href={doc.path}>
              Download .docx
            </a>
          </div>
          <div className="card-b md small" style={{ whiteSpace: "pre-wrap", maxHeight: 320, overflow: "auto" }}>
            <Cited text={doc.preview_markdown} onCite={onCite} />
          </div>
        </div>
      )}
      {drafts.length === 0 && !doc && <div className="empty">Documents and messages appear here once drafted.</div>}
      {drafts.map((m: any) => (
        <div key={m.id} className="cand">
          <div className="cand-h">
            <span className="pill">{m.audience.replace("_", " ")}</span>
            <span style={{ fontWeight: 600 }}>{m.subject}</span>
            <span className="grow" />
            <span className={`pill ${m.status === "sent" ? "ok" : m.status === "rejected" ? "bad" : m.status === "approved" ? "ok" : "human"}`}>
              {m.status.replace("_", " ")}
            </span>
          </div>
          <p style={{ whiteSpace: "pre-wrap" }}>
            <Cited text={m.body} onCite={onCite} />
          </p>
        </div>
      ))}
      {(c.outbox || []).length > 0 && (
        <div className="small muted">{c.outbox!.length} message(s) released to the in-app outbox. Nothing is sent outside Shortfall.</div>
      )}
    </div>
  );
}

export function CaseSpecView({ c }: { c: CaseView }) {
  const s = c.case_spec;
  if (!s) return <div className="empty">The intake agent has not run yet.</div>;
  const rows: [string, any][] = [
    ["Medicine", s.drug],
    ["Presentation", [s.strength, s.form, s.route].filter(Boolean).join(", ")],
    ["Products", (s.product_ids || []).join(", ")],
    ["Sites", (s.sites || []).join(", ") || "all"],
    ["Patient groups", (s.patient_groups || []).join(", ")],
    ["Allergies / exclusions", (s.allergies_or_exclusions || []).join(", ")],
    ["Expected duration", s.expected_duration_days ? `${s.expected_duration_days} days` : ""],
    ["Other shortages", (s.additional_shortages || []).join(", ")],
  ];
  return (
    <div className="card">
      <div className="card-h">
        <h3>Case</h3>
        {c.replans ? <span className="pill warn">{c.replans} re-plan(s)</span> : null}
      </div>
      <div className="card-b">
        <dl className="kv">
          {rows.map(([k, v]) => (
            <div key={k} style={{ display: "contents" }}>
              <dt>{k}</dt>
              <dd>{v || <span className="muted">-</span>}</dd>
            </div>
          ))}
        </dl>
      </div>
    </div>
  );
}
