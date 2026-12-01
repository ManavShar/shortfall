"""Runs cases in background threads, streams their events, and resumes them at gates."""
from __future__ import annotations

import queue
import threading
import time
import uuid
from typing import Any

from langgraph.types import Command

from app.graph import build as B
from app.graph.state import event


class CaseManager:
    def __init__(self, graph=None):
        self.graph = graph or B.build_graph()
        self.events: dict[str, list[dict]] = {}
        self.subscribers: dict[str, list[queue.Queue]] = {}
        self.busy: dict[str, bool] = {}
        self.titles: dict[str, dict] = {}
        self.lock = threading.Lock()
        self._restore()

    def _restore(self) -> None:
        """Re-list cases saved by earlier runs of the server (state lives in the SQLite checkpointer)."""
        try:
            conn = self.graph.checkpointer.conn
            for (tid,) in conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall():
                vals = self.graph.get_state(self.config(tid)).values or {}
                if vals.get("request"):
                    ts = (vals.get("events") or [{}])[0].get("ts", 0) if vals.get("events") else 0
                    self.titles[tid] = {"request": vals["request"], "created": ts, "faults": vals.get("faults", [])}
                    self.events[tid] = [dict(e, seq=i) for i, e in enumerate(vals.get("events") or [])]
        except Exception as exc:  # a fresh database has no table yet
            print("case restore skipped:", exc)

    # ------------------------------------------------------------ events
    def _emit(self, case_id: str, ev: dict) -> None:
        with self.lock:
            ev = {**ev, "seq": len(self.events.setdefault(case_id, []))}
            self.events[case_id].append(ev)
            subs = list(self.subscribers.get(case_id, []))
        for q in subs:
            q.put(ev)

    def subscribe(self, case_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.lock:
            self.subscribers.setdefault(case_id, []).append(q)
        return q

    def unsubscribe(self, case_id: str, q: queue.Queue) -> None:
        with self.lock:
            if q in self.subscribers.get(case_id, []):
                self.subscribers[case_id].remove(q)

    # ------------------------------------------------------------ lifecycle
    def config(self, case_id: str) -> dict:
        return {"configurable": {"thread_id": case_id}, "recursion_limit": 120}

    def start(self, request: str, faults: list[str] | None = None, case_id: str | None = None, wait: bool = False) -> str:
        case_id = case_id or f"case-{uuid.uuid4().hex[:8]}"
        B.set_emitter(case_id, lambda ev: self._emit(case_id, ev))
        self.titles[case_id] = {"request": request, "created": time.time(), "faults": faults or []}
        init = {"case_id": case_id, "request": request, "faults": faults or [], "status": "running", "plan": [],
                "candidates": [], "conflicts": [], "drafts": {}, "outbox": [], "approved_messages": [], "replans": 0}
        self._emit(case_id, event("request", "pharmacist", request, faults=faults or []))
        self._run(case_id, init, wait)
        return case_id

    def resume(self, case_id: str, answer: dict, wait: bool = False) -> None:
        if self.busy.get(case_id):
            raise RuntimeError("case is still running")
        B.set_emitter(case_id, lambda ev: self._emit(case_id, ev))
        self._run(case_id, Command(resume=answer), wait)

    def change(self, case_id: str, text: str, wait: bool = False) -> str:
        """New information from the pharmacist. Queued if the case is running; resumes it if paused at a gate."""
        if self.busy.get(case_id):
            B.push_change(case_id, {"text": text})
            self._emit(case_id, event("note", "supervisor", "Change queued; it will be applied after the current step."))
            return "queued"
        snap = self.graph.get_state(self.config(case_id))
        if snap.interrupts:
            self.resume(case_id, {"action": "change", "text": text}, wait)
            return "applied"
        if snap.values.get("status") in ("done",):
            # A finished case can be reopened by new information.
            B.push_change(case_id, {"text": text})
            self.graph.update_state(self.config(case_id), {"status": "running"})
            self._run(case_id, None, wait)
            return "reopened"
        B.push_change(case_id, {"text": text})
        return "queued"

    def set_faults(self, case_id: str, faults: list[str]) -> None:
        self.graph.update_state(self.config(case_id), {"faults": faults})
        self._emit(case_id, event("note", "system", f"Fault injection set: {', '.join(faults) or 'none'}", faults=faults))

    def _run(self, case_id: str, payload: Any, wait: bool) -> None:
        def work():
            self.busy[case_id] = True
            try:
                self.graph.invoke(payload, self.config(case_id))
            except Exception as exc:  # surface to the UI rather than dying silently
                self._emit(case_id, event("error", "system", f"{type(exc).__name__}: {str(exc)[:500]}"))
                try:
                    self.graph.update_state(self.config(case_id), {"status": "error"})
                except Exception:
                    pass
            finally:
                self.busy[case_id] = False
                snap = self.graph.get_state(self.config(case_id))
                if snap.interrupts:
                    self._emit(case_id, event("gate", "supervisor", "Waiting for pharmacist", payload=snap.interrupts[0].value))
                else:
                    self._emit(case_id, event("status", "system", snap.values.get("status", ""), status=snap.values.get("status")))

        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ views
    def view(self, case_id: str) -> dict:
        snap = self.graph.get_state(self.config(case_id))
        v = dict(snap.values or {})
        v.pop("events", None)
        v.pop("runtime_evidence", None)
        v["busy"] = self.busy.get(case_id, False)
        v["gate"] = snap.interrupts[0].value if snap.interrupts else None
        if v["gate"] and not v["busy"]:
            v["status"] = "awaiting_human"
        return v

    def list_cases(self) -> list[dict]:
        out = []
        for cid, meta in sorted(self.titles.items(), key=lambda kv: -kv[1]["created"]):
            try:
                st = self.view(cid)
                out.append({"case_id": cid, "request": meta["request"][:140], "created": meta["created"], "status": st.get("status"),
                            "drug": (st.get("case_spec") or {}).get("drug")})
            except Exception:
                continue
        return out
