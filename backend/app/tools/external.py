"""Tools that call real public APIs (openFDA, NLM RxNav), with cache fallback."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.rag.chunking import SECTION_CODES, slug, split_text
from app.data.catalog import LABEL_SECTIONS
from app.tools.base import ToolContext, ToolError, http_get_json, tool

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"
OPENFDA = "https://api.fda.gov/drug"
RXNAV = "https://rxnav.nlm.nih.gov/REST"


@lru_cache(maxsize=1)
def _cached_labels() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    path = CORPUS / "labels.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            lbl = json.loads(line)
            out.setdefault(lbl["drug"], []).append(lbl)
    return out


@lru_cache(maxsize=1)
def _cached_shortages() -> list[dict]:
    path = CORPUS / "shortages.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


@lru_cache(maxsize=1)
def _cached_rxnav() -> dict:
    path = CORPUS / "rxnav.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"drugs": {}, "class_members": {}}


def _match_cached_label(drug: str) -> list[dict]:
    d = drug.lower().strip()
    labels = _cached_labels()
    if d in labels:
        return labels[d]
    for name, lbls in labels.items():
        if d in name or name.split(" ")[0] == d.split(" ")[0]:
            return lbls
    return []


def _label_to_sections(lbl: dict, wanted: list[str]) -> list[dict]:
    """Return citable chunks for the requested sections, using corpus ids where possible."""
    dslug = slug(lbl["drug"].split(",")[0])
    siblings = _cached_labels().get(lbl["drug"], [])
    pos = next((i for i, c in enumerate(siblings) if c["set_id"] == lbl.get("set_id")), 0)
    base = f"fda:{dslug}" + (str(pos + 1) if pos > 0 else "")
    out = []
    for key in LABEL_SECTIONS:
        code = SECTION_CODES.get(key, key)
        if wanted and code not in wanted and key not in wanted:
            continue
        text = lbl["sections"].get(key)
        if not text:
            continue
        pieces = split_text(text)
        for i, piece in enumerate(pieces[:3], start=1):
            cid = f"{base}:{code}" + (f":{i}" if len(pieces) > 1 else "")
            out.append({"id": cid, "section": code, "text": piece[:800]})
    return out


@tool(
    "openfda_label",
    "Fetch the current FDA product label for a drug from the openFDA API and return the requested sections as citable "
    "passages. Use for dosing, contraindications, interactions, specific populations and presentations. Falls back to the "
    "local label cache if the API is unreachable.",
    {
        "type": "object",
        "properties": {
            "drug": {"type": "string", "description": "Generic drug name, e.g. 'carboplatin'"},
            "sections": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["boxed", "indications", "dosage", "forms", "contraindications", "warnings", "precautions",
                             "interactions", "populations", "pediatric", "geriatric", "pregnancy", "supplied"],
                },
                "description": "Label sections to return",
            },
            "route": {"type": "string", "description": "Optional route filter, e.g. 'oral' or 'intravenous'"},
        },
        "required": ["drug", "sections"],
    },
    external=True,
)
def openfda_label(ctx: ToolContext, drug: str, sections: list[str], route: str | None = None) -> dict:
    cached = _match_cached_label(drug)
    if route:
        cached = [l for l in cached if any(route.lower() in r.lower() for r in l.get("route", []))] or cached
    lbl, live = (cached[0] if cached else None), None
    try:
        ctx.check_fault("openfda")
        if lbl is not None:
            # Confirm the cached label is still the current version.
            data = http_get_json(f"{OPENFDA}/label.json", {"search": f'set_id:"{lbl["set_id"]}"', "limit": 1})
            cur = ((data or {}).get("results") or [None])[0]
            if cur is None or cur.get("effective_time") == lbl.get("effective_time"):
                via = "live openFDA (label version confirmed current)"
            else:
                live, via = cur, "live openFDA (newer label version than cache)"
        else:
            q = f'openfda.generic_name:"{drug}"' + (f' AND openfda.route:"{route.upper()}"' if route else "")
            data = http_get_json(f"{OPENFDA}/label.json", {"search": q, "limit": 5})
            results = (data or {}).get("results", [])
            if not results:
                raise ToolError(f"no FDA label found for '{drug}'")
            live, via = results[0], "live openFDA"
    except ToolError as exc:
        if lbl is None:
            raise
        via = f"openFDA unreachable ({exc}); served from local label cache"

    if live is not None:  # label not in the corpus (or newer): register runtime evidence
        ofda = live.get("openfda", {})
        lbl = {
            "drug": drug.lower(),
            "set_id": live.get("set_id"),
            "effective_time": live.get("effective_time"),
            "route": ofda.get("route", []),
            "manufacturer": ofda.get("manufacturer_name", []),
            "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={live.get('set_id')}",
            "sections": {k: "\n".join(live[k]) if isinstance(live[k], list) else str(live[k]) for k in LABEL_SECTIONS if k in live},
        }
        passages = _label_to_sections(lbl, sections)
        for p in passages:
            p["id"] = p["id"].replace("fda:", "fda-live:", 1)
            ctx.register_evidence(
                {"id": p["id"], "text": p["text"], "title": f"FDA label (live), {drug}, {p['section']}", "source": "fda_label",
                 "url": lbl["url"], "drug": drug.lower(), "section": p["section"], "meta": {"set_id": lbl["set_id"]}}
            )
    else:
        passages = _label_to_sections(lbl, sections)

    return {
        "drug": drug,
        "label_set_id": lbl.get("set_id"),
        "effective_date": lbl.get("effective_time"),
        "route": lbl.get("route"),
        "manufacturer": (lbl.get("manufacturer") or [""])[0] if isinstance(lbl.get("manufacturer"), list) else lbl.get("manufacturer"),
        "url": lbl.get("url"),
        "retrieved_via": via,
        "passages": passages,
    }


@tool(
    "fda_shortage_status",
    "Look up a drug in the FDA drug shortages database (openFDA). Returns current status (e.g. Currently in Shortage, "
    "Resolved, To Be Discontinued), affected presentations, availability notes and reasons. Falls back to a cached copy.",
    {"type": "object", "properties": {"drug": {"type": "string"}}, "required": ["drug"]},
    external=True,
)
def fda_shortage_status(ctx: ToolContext, drug: str) -> dict:
    via = "live openFDA"
    try:
        ctx.check_fault("openfda")
        data = http_get_json(f"{OPENFDA}/shortages.json", {"search": f'generic_name:"{drug}"', "limit": 50})
        rows = (data or {}).get("results", [])
    except ToolError as exc:
        via = f"openFDA unreachable ({exc}); served from cached shortage feed"
        d = drug.lower()
        rows = [r for r in _cached_shortages() if d in r.get("generic_name", "").lower()]
    records = [
        {
            "generic_name": r.get("generic_name"),
            "presentation": r.get("presentation"),
            "status": r.get("status"),
            "availability": r.get("availability"),
            "related_info": r.get("related_info"),
            "shortage_reason": r.get("shortage_reason"),
            "company": r.get("company_name"),
            "updated": r.get("update_date"),
        }
        for r in rows[:25]
    ]
    names = sorted({(r["generic_name"] or "").strip() for r in records})
    ids = [f"fda-shortage:{slug(n)}" for n in names]
    statuses = sorted({r["status"] for r in records if r["status"]})
    return {
        "drug": drug,
        "found": bool(records),
        "statuses": statuses,
        "in_shortage": any("Current" in s for s in statuses),
        "records": records,
        "citation_ids": ids,
        "retrieved_via": via,
        "source_url": "https://dps.fda.gov/drugshortages",
    }


@tool(
    "rxnorm_lookup",
    "Resolve a drug name with NLM RxNav: RxNorm concept id and its pharmacologic classes (ATC and FDA established "
    "pharmacologic class). Use to understand what class a drug belongs to before looking for alternatives.",
    {"type": "object", "properties": {"drug": {"type": "string"}}, "required": ["drug"]},
    external=True,
)
def rxnorm_lookup(ctx: ToolContext, drug: str) -> dict:
    base = re.split(r",| and ", drug.lower())[0].strip()
    try:
        ctx.check_fault("rxnav")
        ids = http_get_json(f"{RXNAV}/rxcui.json", {"name": base, "search": 2}) or {}
        rxcui = ids.get("idGroup", {}).get("rxnormId", [])
        classes = []
        for src in ("ATC", "FDASPL"):
            data = http_get_json(f"{RXNAV}/rxclass/class/byDrugName.json", {"drugName": base, "relaSource": src}) or {}
            for item in data.get("rxclassDrugInfoList", {}).get("rxclassDrugInfo", []):
                c = item["rxclassMinConceptItem"]
                e = {"class_id": c["classId"], "class_name": c["className"], "class_type": c["classType"]}
                if e not in classes:
                    classes.append(e)
        via = "live RxNav"
    except ToolError as exc:
        cached = _cached_rxnav()["drugs"]
        hit = next((v for k, v in cached.items() if base in k), None)
        if not hit:
            raise
        rxcui, via = hit["rxcui"], f"RxNav unreachable ({exc}); served from cache"
        classes = [{k: c[k] for k in ("class_id", "class_name", "class_type")} for c in hit["classes"]]
    return {"drug": drug, "rxcui": rxcui, "classes": classes, "retrieved_via": via}


@tool(
    "rxclass_members",
    "List the ingredients that belong to a pharmacologic class (from rxnorm_lookup), e.g. ATC 'L01XA' platinum compounds. "
    "Use to generate candidate therapeutic alternatives. Membership alone does not make a drug a safe substitute.",
    {
        "type": "object",
        "properties": {
            "class_id": {"type": "string"},
            "class_type": {"type": "string", "enum": ["ATC1-4", "EPC"]},
        },
        "required": ["class_id", "class_type"],
    },
    external=True,
)
def rxclass_members(ctx: ToolContext, class_id: str, class_type: str) -> dict:
    key = f"{class_type}|{class_id}"
    try:
        ctx.check_fault("rxnav")
        params = {"classId": class_id, "relaSource": "ATC" if class_type.startswith("ATC") else "FDASPL", "ttys": "IN"}
        if class_type == "EPC":
            params["rela"] = "has_EPC"
        data = http_get_json(f"{RXNAV}/rxclass/classMembers.json", params) or {}
        members = sorted({m["minConcept"]["name"] for m in data.get("drugMemberGroup", {}).get("drugMember", [])})
        via = "live RxNav"
    except ToolError as exc:
        members = _cached_rxnav()["class_members"].get(key)
        if members is None:
            raise
        via = f"RxNav unreachable ({exc}); served from cache"
    return {"class_id": class_id, "class_type": class_type, "members": members[:60], "retrieved_via": via}
