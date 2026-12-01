"""HTTP API and static frontend."""
from __future__ import annotations

import asyncio
import json
import os
import queue
from pathlib import Path

import yaml
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from app import config  # noqa: F401  (loads .env)
from app.graph.runner import CaseManager
from app.llm import client as llm
from app.rag.index import get_index
from app.tools.actions import OUTPUTS

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = Path(os.getenv("FRONTEND_DIST", ROOT / "frontend" / "dist"))
SCENARIOS = Path(os.getenv("SCENARIOS_FILE", ROOT / "eval" / "scenarios.yaml"))
MAX_ACTIVE = int(os.getenv("MAX_ACTIVE_CASES", "3"))
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

app = FastAPI(title="Shortfall", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","), allow_methods=["*"], allow_headers=["*"])

_mgr: CaseManager | None = None


def mgr() -> CaseManager:
    global _mgr
    if _mgr is None:
        _mgr = CaseManager()
    return _mgr


@app.on_event("startup")
def warm() -> None:
    # Load the index and encoders in the background so the first search is fast.
    import threading

    def go():
        try:
            idx = get_index()
            idx.search("warm up", k=1)
        except Exception as exc:  # pragma: no cover
            print("index warm-up failed:", exc)

    threading.Thread(target=go, daemon=True).start()


# ------------------------------------------------------------------ models
class NewCase(BaseModel):
    request: str = Field(min_length=3, max_length=4000)
    faults: list[str] = Field(default_factory=list)


class Resume(BaseModel):
    answer: dict


class Change(BaseModel):
    text: str = Field(min_length=2, max_length=2000)


class Faults(BaseModel):
    faults: list[str]


class Primary(BaseModel):
    base_url: str
    api_key: str
    model: str | None = None


# ------------------------------------------------------------------ system
@app.get("/api/health")
def health():
    try:
        h = llm.health()
        for p in h.get("providers", []):  # do not publish tunnel addresses
            p.pop("base_url", None)
    except Exception as exc:
        h = {"error": str(exc)}
    return {"ok": True, "llm": h, "index_chunks": len(get_index().chunks)}


@app.post("/api/llm/primary")
def set_primary(p: Primary, x_admin_token: str | None = Header(default=None)):
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(403, "admin token required")
    llm.set_primary(p.base_url.rstrip("/"), p.api_key, p.model)
    h = llm.health(probe=True)
    for pr in h.get("providers", []):
        pr.pop("base_url", None)
    return h


@app.get("/api/scenarios")
def scenarios():
    if not SCENARIOS.exists():
        return []
    data = yaml.safe_load(SCENARIOS.read_text(encoding="utf-8"))
    return [{k: s.get(k) for k in ("id", "title", "request", "faults", "changes", "tests")} for s in data]


@app.get("/api/sources/{chunk_id:path}")
def source(chunk_id: str, case_id: str | None = None):
    c = get_index().get(chunk_id)
    if c is None and case_id:
        snap = mgr().graph.get_state(mgr().config(case_id))
        c = (snap.values.get("runtime_evidence") or {}).get(chunk_id)
    if c is None:
        raise HTTPException(404, "unknown source id")
    return c


# ------------------------------------------------------------------ cases
@app.get("/api/cases")
def list_cases():
    return mgr().list_cases()


@app.post("/api/cases")
def new_case(body: NewCase):
    active = sum(1 for v in mgr().busy.values() if v)
    if active >= MAX_ACTIVE:
        raise HTTPException(429, "Too many cases running; try again in a minute.")
    allowed = {"openfda", "rxnav", "knowledge", "inventory"}
    cid = mgr().start(body.request.strip(), faults=[f for f in body.faults if f in allowed])
    return {"case_id": cid}


@app.get("/api/cases/{case_id}")
def get_case(case_id: str):
    if case_id not in mgr().titles and case_id not in mgr().events:
        raise HTTPException(404, "unknown case")
    return JSONResponse(json.loads(json.dumps(mgr().view(case_id), default=str)))


@app.post("/api/cases/{case_id}/resume")
def resume(case_id: str, body: Resume):
    try:
        mgr().resume(case_id, body.answer)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True}


@app.post("/api/cases/{case_id}/change")
def change(case_id: str, body: Change):
    return {"result": mgr().change(case_id, body.text.strip())}


@app.post("/api/cases/{case_id}/faults")
def faults(case_id: str, body: Faults):
    if mgr().busy.get(case_id):
        raise HTTPException(409, "case is running; set faults while it waits at a gate")
    mgr().set_faults(case_id, body.faults)
    return {"ok": True}


@app.get("/api/cases/{case_id}/events")
async def events(case_id: str, request: Request, since: int = 0):
    m = mgr()
    q = m.subscribe(case_id)
    backlog = [e for e in m.events.get(case_id, []) if e.get("seq", 0) >= since]

    async def gen():
        try:
            sent = set()
            for e in backlog:
                sent.add(e["seq"])
                yield {"event": "trace", "data": json.dumps(e, default=str)}
            while True:
                if await request.is_disconnected():
                    break
                try:
                    e = await asyncio.to_thread(q.get, True, 15)
                except queue.Empty:
                    yield {"event": "ping", "data": "{}"}
                    continue
                if e.get("seq") in sent:
                    continue
                yield {"event": "trace", "data": json.dumps(e, default=str)}
        finally:
            m.unsubscribe(case_id, q)

    return EventSourceResponse(gen())


@app.get("/api/cases/{case_id}/files/{name}")
def download(case_id: str, name: str):
    path = (OUTPUTS / case_id / name).resolve()
    if OUTPUTS.resolve() not in path.parents or not path.exists():
        raise HTTPException(404, "file not found")
    media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document" if name.endswith(".docx") else "text/markdown"
    return FileResponse(path, media_type=media, filename=name)


# ------------------------------------------------------------------ frontend
if FRONTEND.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        f = FRONTEND / full_path
        if full_path and f.is_file():
            return FileResponse(f)
        return FileResponse(FRONTEND / "index.html")
