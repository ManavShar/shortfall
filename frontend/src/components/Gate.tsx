import { useEffect, useState } from "react";
import type { Candidate } from "../api";
import { Cited, CiteList } from "./Cited";
import { AllocationView } from "./Views";

type Props = { gate: any; onSubmit: (answer: any) => Promise<void>; onCite: (id: string) => void; busy: boolean };

const SPEC_FIELDS: [string, string][] = [
  ["drug", "Medicine"],
  ["strength", "Strength"],
  ["form", "Form"],
  ["route", "Route"],
  ["product_ids", "Inventory products"],
  ["sites", "Sites"],
  ["patient_groups", "Patient groups"],
  ["allergies_or_exclusions", "Allergies / exclusions"],
  ["renal_or_hepatic_notes", "Renal / hepatic"],
  ["expected_duration_days", "Expected duration (days)"],
  ["additional_shortages", "Other shortages"],
];

function asText(v: any) {
  if (Array.isArray(v)) return v.join(", ");
  return v === null || v === undefined ? "" : String(v);
}

export function GatePanel({ gate, onSubmit, onCite, busy }: Props) {
  const kind = gate.gate as string;
  const [feedback, setFeedback] = useState("");
  const [sending, setSending] = useState(false);
  const send = async (answer: any) => {
    setSending(true);
    try {
      await onSubmit({ ...answer, ...(feedback ? { feedback } : {}) });
      setFeedback("");
    } finally {
      setSending(false);
    }
  };
  const disabled = busy || sending;

  const head: Record<string, [string, string]> = {
    clarify: ["Follow-up questions", "Some details would change the plan"],
    confirm_spec: ["Confirm the case", "Check what the agents understood before they plan"],
    shortlist: ["Approve alternatives", "Review each alternative, its evidence and the safety verdict"],
    allocation: ["Approve allocation", "Stock allocation across sites and wards for the planning horizon"],
    messages: ["Approve outgoing messages", "Nothing leaves Shortfall until you approve it"],
  };
  const [title, sub] = head[kind] || ["Decision needed", ""];

  return (
    <div className="gate">
      <div className="gate-h">
        <div className="k">Pharmacist decision</div>
        <h3>{title}</h3>
        <div className="small muted">{sub}</div>
      </div>
      {kind === "clarify" && <Clarify gate={gate} disabled={disabled} onSend={send} />}
      {kind === "confirm_spec" && <ConfirmSpec gate={gate} disabled={disabled} onSend={send} />}
      {kind === "shortlist" && <Shortlist gate={gate} disabled={disabled} onSend={send} onCite={onCite} />}
      {kind === "allocation" && <Allocation gate={gate} disabled={disabled} onSend={send} onCite={onCite} />}
      {kind === "messages" && <Messages gate={gate} disabled={disabled} onSend={send} onCite={onCite} />}
      {kind !== "clarify" && (
        <div style={{ padding: "0 14px 14px" }}>
          <textarea
            className="textarea"
            style={{ minHeight: 54 }}
            placeholder="Optional feedback for the agents (it is passed to the next steps)"
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
          />
        </div>
      )}
    </div>
  );
}

function Clarify({ gate, disabled, onSend }: { gate: any; disabled: boolean; onSend: (a: any) => void }) {
  const qs: any[] = gate.questions || [];
  const [ans, setAns] = useState<Record<string, string>>({});
  return (
    <>
      <div className="gate-b stack">
        {gate.understanding && <div className="small muted">{gate.understanding}</div>}
        {qs.map((q) => (
          <div key={q.field}>
            <div style={{ fontWeight: 500, marginBottom: 4 }}>{q.question}</div>
            {q.options?.length ? (
              <div className="row" style={{ flexWrap: "wrap", marginBottom: 6 }}>
                {q.options.map((o: string) => (
                  <button key={o} className={`btn sm ${ans[q.field] === o ? "primary" : ""}`} onClick={() => setAns({ ...ans, [q.field]: o })}>
                    {o}
                  </button>
                ))}
              </div>
            ) : null}
            <input className="input" placeholder="Answer" value={ans[q.field] || ""} onChange={(e) => setAns({ ...ans, [q.field]: e.target.value })} />
          </div>
        ))}
      </div>
      <div className="gate-f">
        <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "answer", answers: ans })}>
          Send answers
        </button>
      </div>
    </>
  );
}

function ConfirmSpec({ gate, disabled, onSend }: { gate: any; disabled: boolean; onSend: (a: any) => void }) {
  const spec = gate.spec || {};
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [editing, setEditing] = useState(false);
  const build = () => {
    const out: Record<string, any> = {};
    for (const [k, v] of Object.entries(edits)) {
      out[k] = Array.isArray(spec[k]) ? v.split(",").map((s) => s.trim()).filter(Boolean) : k === "expected_duration_days" ? Number(v) || null : v;
    }
    return out;
  };
  return (
    <>
      <div className="gate-b">
        {gate.understanding && <p style={{ marginTop: 0 }}>{gate.understanding}</p>}
        <dl className="kv">
          {SPEC_FIELDS.map(([k, label]) => (
            <div key={k} style={{ display: "contents" }}>
              <dt>{label}</dt>
              <dd>
                {editing ? (
                  <input className="input" defaultValue={asText(spec[k])} onChange={(e) => setEdits({ ...edits, [k]: e.target.value })} />
                ) : (
                  asText(spec[k]) || <span className="muted">not given</span>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </div>
      <div className="gate-f">
        <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "approve", spec_edits: build() })}>
          {editing ? "Save and continue" : "Correct, continue"}
        </button>
        {!editing && (
          <button className="btn" onClick={() => setEditing(true)}>
            Edit
          </button>
        )}
      </div>
    </>
  );
}

export function CandidateCard({
  c,
  onCite,
  decision,
  setDecision,
}: {
  c: Candidate;
  onCite: (id: string) => void;
  decision?: string;
  setDecision?: (d: string) => void;
}) {
  const verdict = c.safety?.verdict;
  const statusPill =
    c.status === "vetoed" ? (
      <span className="pill bad">vetoed by safety</span>
    ) : c.status === "rejected" ? (
      <span className="pill bad">rejected</span>
    ) : c.status === "approved" ? (
      <span className="pill ok">approved</span>
    ) : verdict === "caution" ? (
      <span className="pill warn">safe with conditions</span>
    ) : verdict === "safe" ? (
      <span className="pill ok">safety: no concerns</span>
    ) : (
      <span className="pill">{c.status}</span>
    );
  return (
    <div className={`cand ${c.status}`}>
      <div className="cand-h">
        <span className="n">{c.drug}</span>
        {statusPill}
        {c.grounding_issues && c.grounding_issues.length > 0 && <span className="pill warn">{c.grounding_issues.length} source check issue(s)</span>}
        <span className="grow" />
        {setDecision && (c.status === "recommended" || c.status === "proposed") && (
          <div className="seg">
            <button className={decision === "approve" ? "on-ok" : ""} onClick={() => setDecision("approve")}>
              Approve
            </button>
            <button className={decision === "reject" ? "on-bad" : ""} onClick={() => setDecision("reject")}>
              Reject
            </button>
          </div>
        )}
      </div>
      {c.applies_to && <div className="small muted">For: {c.applies_to}</div>}
      {c.status === "vetoed" ? (
        <p>
          <Cited text={c.veto_reason} onCite={onCite} />
        </p>
      ) : (
        <>
          <p>
            <Cited text={c.rationale} onCite={onCite} />
          </p>
          {c.dosing_note && (
            <>
              <div className="lbl">Dose / equivalence (from source)</div>
              <p>
                <Cited text={c.dosing_note} onCite={onCite} />
              </p>
            </>
          )}
          {c.cautions && (
            <>
              <div className="lbl">Cautions</div>
              <p>
                <Cited text={c.cautions} onCite={onCite} />
              </p>
            </>
          )}
          {c.safety?.reasons && (
            <>
              <div className="lbl">Safety review</div>
              <p>
                <Cited text={c.safety.reasons} onCite={onCite} />
              </p>
            </>
          )}
          {c.grounding_issues && c.grounding_issues.length > 0 && (
            <>
              <div className="lbl" style={{ color: "var(--warn)" }}>
                Source check
              </div>
              {c.grounding_issues.slice(0, 3).map((g, i) => (
                <p key={i} className="small" style={{ color: "var(--warn)" }}>
                  {g.unsupported_numbers?.length ? `Numbers not found in cited source: ${g.unsupported_numbers.join(", ")}. ` : ""}
                  {g.needs_citation ? "Statement has no citation. " : ""}
                  {g.unknown_citations?.length ? `Unknown source id: ${g.unknown_citations.join(", ")}. ` : ""}
                  {g.verdict === "no" ? `Verifier: not supported. ${g.note || ""}` : ""}
                </p>
              ))}
            </>
          )}
        </>
      )}
      <div style={{ marginTop: 6 }}>
        <CiteList ids={c.citations} onCite={onCite} />
      </div>
    </div>
  );
}

function Shortlist({ gate, disabled, onSend, onCite }: { gate: any; disabled: boolean; onSend: (a: any) => void; onCite: (id: string) => void }) {
  const cands: Candidate[] = gate.candidates || [];
  const conflicts: any[] = gate.conflicts || [];
  const [dec, setDec] = useState<Record<string, string>>({});
  const [res, setRes] = useState<Record<string, string>>({});
  useEffect(() => {
    const d: Record<string, string> = {};
    cands.forEach((c) => {
      if (c.status === "recommended") d[c.drug] = "approve";
      if (c.status === "proposed") d[c.drug] = "reject";
    });
    setDec(d);
  }, [gate]);
  const live = cands.filter((c) => c.status === "recommended" || c.status === "proposed");
  const out = cands.filter((c) => c.status === "vetoed" || c.status === "rejected");
  return (
    <>
      <div className="gate-b">
        {gate.shortage_summary && (
          <p className="small" style={{ marginTop: 0 }}>
            <Cited text={gate.shortage_summary} onCite={onCite} />
          </p>
        )}
        {live.length === 0 && <div className="callout veto">No usable alternative was found. You can ask for another search or continue to rationing.</div>}
        {live.map((c) => (
          <CandidateCard key={c.drug} c={c} onCite={onCite} decision={dec[c.drug]} setDecision={(d) => setDec({ ...dec, [c.drug]: d })} />
        ))}
        {conflicts.length > 0 && (
          <div style={{ marginTop: 14 }}>
            <div className="lbl small muted" style={{ fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>
              Conflicts between sources
            </div>
            {conflicts.map((c, i) => (
              <div key={i} className="callout plan" style={{ marginTop: 6 }}>
                <Cited text={c.summary} onCite={onCite} /> <CiteList ids={c.citations} onCite={onCite} />
                <input
                  className="input"
                  style={{ marginTop: 6 }}
                  placeholder="Your decision, e.g. follow the current label"
                  value={res[String(i)] || ""}
                  onChange={(e) => setRes({ ...res, [String(i)]: e.target.value })}
                />
              </div>
            ))}
          </div>
        )}
        {out.length > 0 && (
          <details style={{ marginTop: 12 }}>
            <summary className="small muted">Excluded alternatives ({out.length})</summary>
            <div style={{ marginTop: 8 }}>
              {out.map((c) => (
                <CandidateCard key={c.drug} c={c} onCite={onCite} />
              ))}
            </div>
          </details>
        )}
      </div>
      <div className="gate-f">
        <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "approve", decisions: dec, conflict_resolutions: res })}>
          Approve selection
        </button>
        <button className="btn" disabled={disabled} onClick={() => onSend({ action: "search_again", decisions: dec })}>
          Look for other options
        </button>
        {live.length === 0 && (
          <button className="btn" disabled={disabled} onClick={() => onSend({ action: "proceed_without_alternative" })}>
            Continue without alternative
          </button>
        )}
      </div>
    </>
  );
}

function Allocation({ gate, disabled, onSend, onCite }: { gate: any; disabled: boolean; onSend: (a: any) => void; onCite: (id: string) => void }) {
  const a = gate.allocation || {};
  const [adjust, setAdjust] = useState(false);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [horizon, setHorizon] = useState<string>("");
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const params = () => {
    const p: any = {};
    if (excluded.length) p.excluded_wards = excluded;
    if (horizon) p.horizon_days = Number(horizon);
    const d: Record<string, number> = {};
    for (const [k, v] of Object.entries(overrides)) if (v !== "" && !isNaN(Number(v))) d[k] = Number(v);
    if (Object.keys(d).length) p.demand_overrides = d;
    return p;
  };
  return (
    <>
      <div className="gate-b">
        <AllocationView a={a} onCite={onCite} />
        {adjust && (
          <div className="card" style={{ marginTop: 12 }}>
            <div className="card-h">
              <h3>Adjust and re-plan</h3>
            </div>
            <div className="card-b stack">
              <div className="row">
                <span className="small muted" style={{ width: 140 }}>
                  Horizon (days)
                </span>
                <input className="input" style={{ width: 100 }} value={horizon} placeholder={String(a.horizon_days ?? "")} onChange={(e) => setHorizon(e.target.value)} />
              </div>
              <table className="t">
                <thead>
                  <tr>
                    <th>Ward</th>
                    <th>Suspend use</th>
                    <th>Daily use override</th>
                  </tr>
                </thead>
                <tbody>
                  {(a.allocations || []).map((w: any) => (
                    <tr key={w.ward_id}>
                      <td>
                        {w.ward} <span className="muted small">{w.ward_id}</span>
                      </td>
                      <td>
                        <input
                          type="checkbox"
                          checked={excluded.includes(w.ward_id)}
                          onChange={(e) => setExcluded(e.target.checked ? [...excluded, w.ward_id] : excluded.filter((x) => x !== w.ward_id))}
                        />
                      </td>
                      <td>
                        <input
                          className="input"
                          style={{ width: 90, padding: "3px 6px" }}
                          placeholder={String(w.daily_demand)}
                          value={overrides[w.ward_id] || ""}
                          onChange={(e) => setOverrides({ ...overrides, [w.ward_id]: e.target.value })}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
      <div className="gate-f">
        {!adjust ? (
          <>
            <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "approve" })}>
              Approve allocation
            </button>
            <button className="btn" onClick={() => setAdjust(true)}>
              Adjust
            </button>
          </>
        ) : (
          <>
            <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "adjust", params: params() })}>
              Re-plan with changes
            </button>
            <button className="btn ghost" onClick={() => setAdjust(false)}>
              Cancel
            </button>
          </>
        )}
      </div>
    </>
  );
}

function Messages({ gate, disabled, onSend, onCite }: { gate: any; disabled: boolean; onSend: (a: any) => void; onCite: (id: string) => void }) {
  const drafts: Record<string, any> = gate.drafts || {};
  const [appr, setAppr] = useState<Record<string, string>>({});
  const [edits, setEdits] = useState<Record<string, { subject?: string; body?: string }>>({});
  const [editing, setEditing] = useState<string | null>(null);
  useEffect(() => {
    setAppr(Object.fromEntries(Object.keys(drafts).map((k) => [k, "approve"])));
  }, [gate]);
  const ver = gate.verification?.totals;
  return (
    <>
      <div className="gate-b">
        {gate.document && (
          <div className="row" style={{ marginBottom: 10 }}>
            <span className="pill brand">Protocol</span>
            <a href={gate.document.path}>{gate.document.file}</a>
          </div>
        )}
        {ver && (
          <div className="small muted" style={{ marginBottom: 10 }}>
            Source check: {ver.claims} cited claim(s), {ver.flagged + ver.llm_unsupported} issue(s).
          </div>
        )}
        {Object.values(drafts).map((m: any) => (
          <div key={m.id} className="cand">
            <div className="cand-h">
              <span className="pill">{m.audience.replace("_", " ")}</span>
              <span style={{ fontWeight: 600 }}>{edits[m.id]?.subject ?? m.subject}</span>
              <span className="grow" />
              <div className="seg">
                <button className={appr[m.id] === "approve" ? "on-ok" : ""} onClick={() => setAppr({ ...appr, [m.id]: "approve" })}>
                  Approve
                </button>
                <button className={appr[m.id] === "reject" ? "on-bad" : ""} onClick={() => setAppr({ ...appr, [m.id]: "reject" })}>
                  Hold
                </button>
              </div>
            </div>
            {m.recipients?.length > 0 && <div className="small muted">To: {m.recipients.join(", ")}</div>}
            {editing === m.id ? (
              <textarea
                className="textarea"
                style={{ marginTop: 6, minHeight: 120 }}
                defaultValue={edits[m.id]?.body ?? m.body}
                onChange={(e) => setEdits({ ...edits, [m.id]: { ...(edits[m.id] || {}), body: e.target.value } })}
              />
            ) : (
              <p style={{ whiteSpace: "pre-wrap" }}>
                <Cited text={edits[m.id]?.body ?? m.body} onCite={onCite} />
              </p>
            )}
            <button className="expander" onClick={() => setEditing(editing === m.id ? null : m.id)}>
              {editing === m.id ? "done editing" : "edit text"}
            </button>
          </div>
        ))}
      </div>
      <div className="gate-f">
        <button className="btn primary" disabled={disabled} onClick={() => onSend({ action: "approve", approvals: appr, edits })}>
          Release approved messages
        </button>
      </div>
    </>
  );
}
