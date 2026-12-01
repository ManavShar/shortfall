export type Task = {
  id: string;
  kind?: string;
  title: string;
  agent: string;
  depends_on: string[];
  status: string;
  note?: string;
  result?: string;
};

export type TraceEvent = {
  seq: number;
  ts: number;
  kind: string;
  agent: string;
  text?: string;
  tool?: string;
  args?: Record<string, unknown>;
  ok?: boolean;
  error?: string;
  latency_ms?: number;
  result?: any;
  output?: any;
  plan?: Task[];
  changed?: string[];
  payload?: any;
  approval_required?: boolean;
  [k: string]: any;
};

export type Candidate = {
  drug: string;
  status: string;
  rationale?: string;
  applies_to?: string;
  dosing_note?: string;
  cautions?: string;
  citations?: string[];
  product_id?: string | null;
  veto_reason?: string;
  reason?: string;
  safety?: { verdict: string; reasons: string; conditions?: string };
  grounding_issues?: any[];
};

export type CaseView = {
  case_id: string;
  request: string;
  status: string;
  busy: boolean;
  gate: any;
  plan?: Task[];
  case_spec?: Record<string, any>;
  shortage?: Record<string, any>;
  shortage_summary?: string;
  candidates?: Candidate[];
  conflicts?: { summary: string; citations?: string[]; resolution?: string }[];
  allocation?: any;
  document?: { file: string; path: string; preview_markdown: string };
  drafts?: Record<string, any>;
  outbox?: any[];
  approved_messages?: string[];
  verification?: Record<string, any>;
  sources_used?: Record<string, { title: string; url: string; source: string }>;
  final_summary?: string;
  faults?: string[];
  replans?: number;
  metrics?: Record<string, any>;
};

export type Scenario = { id: string; title: string; request: string; faults?: string[]; changes?: any[]; tests?: string[] };

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `${res.status}`;
    try {
      const b = await res.json();
      msg = b.detail || msg;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  health: () => fetch("/api/health").then((r) => j<any>(r)),
  scenarios: () => fetch("/api/scenarios").then((r) => j<Scenario[]>(r)),
  cases: () => fetch("/api/cases").then((r) => j<any[]>(r)),
  getCase: (id: string) => fetch(`/api/cases/${id}`).then((r) => j<CaseView>(r)),
  newCase: (request: string, faults: string[]) =>
    fetch("/api/cases", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request, faults }) }).then((r) =>
      j<{ case_id: string }>(r),
    ),
  resume: (id: string, answer: any) =>
    fetch(`/api/cases/${id}/resume`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ answer }) }).then((r) => j<any>(r)),
  change: (id: string, text: string) =>
    fetch(`/api/cases/${id}/change`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) }).then((r) => j<any>(r)),
  faults: (id: string, faults: string[]) =>
    fetch(`/api/cases/${id}/faults`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ faults }) }).then((r) => j<any>(r)),
  source: (id: string, caseId?: string) =>
    fetch(`/api/sources/${encodeURIComponent(id)}${caseId ? `?case_id=${caseId}` : ""}`).then((r) => j<any>(r)),
  setPrimary: (base_url: string, api_key: string, model: string, token: string) =>
    fetch("/api/llm/primary", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(token ? { "X-Admin-Token": token } : {}) },
      body: JSON.stringify({ base_url, api_key, model: model || null }),
    }).then((r) => j<any>(r)),
};

export function streamEvents(id: string, onEvent: (e: TraceEvent) => void): () => void {
  const es = new EventSource(`/api/cases/${id}/events`);
  es.addEventListener("trace", (m) => onEvent(JSON.parse((m as MessageEvent).data)));
  return () => es.close();
}
