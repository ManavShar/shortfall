"""Fetch the real-world part of the Shortfall knowledge base.

Sources (all public):
  - openFDA drug labels (Structured Product Labeling), public domain
  - openFDA drug shortages feed, public domain
  - NLM RxNav / RxClass (RxNorm identifiers, ATC and EPC classes)
  - WHO Model List of Essential Medicines, 24th list (2025), CC BY-NC-SA 3.0 IGO
  - WHO AWaRe Antibiotic Book (2022), CC BY-NC-SA 3.0 IGO

Usage:  python scripts/build_corpus.py [--skip-who]
Writes to backend/app/data/corpus/.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.data.catalog import ALL_DRUGS, DRUG_TO_GROUP, LABEL_SECTIONS  # noqa: E402

DATA = ROOT / "backend" / "app" / "data"
CORPUS = DATA / "corpus"
RAW = DATA / "raw"

OPENFDA = "https://api.fda.gov/drug"
RXNAV = "https://rxnav.nlm.nih.gov/REST"
WHO_PDFS = {
    "who_eml_2025": "https://iris.who.int/server/api/core/bitstreams/17642505-ecd3-4940-a691-4f1dfa0d835a/content",
    "who_aware_book_2022": "https://iris.who.int/server/api/core/bitstreams/61517f8b-3a34-413c-ae36-67a059ebe485/content",
}

# Drugs whose label generic name differs from the common name used in the catalogue.
SEARCH_OVERRIDES = {
    "lactated ringer's": 'openfda.brand_name:"lactated ringers"',
    "dextrose": 'openfda.generic_name:"dextrose monohydrate"',
    "sodium chloride": 'openfda.generic_name:"sodium chloride" AND openfda.route:"INTRAVENOUS"',
    "potassium chloride": 'openfda.generic_name:"potassium chloride" AND openfda.route:"ORAL"',
}

client = httpx.Client(timeout=40, headers={"User-Agent": "shortfall-corpus-builder/1.0"})


def get_json(url: str, params: dict | None = None, tries: int = 4) -> dict | None:
    for attempt in range(tries):
        try:
            r = client.get(url, params=params)
            if r.status_code == 404:
                return None
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            if attempt == tries - 1:
                print(f"  ! {url} failed: {exc}")
                return None
            time.sleep(2 * (attempt + 1))
    return None


def _text(value) -> str:
    if isinstance(value, list):
        return "\n".join(str(v) for v in value)
    return str(value or "")


def fetch_labels(drug: str, keep: int = 2) -> list[dict]:
    queries = [SEARCH_OVERRIDES[drug]] if drug in SEARCH_OVERRIDES else []
    queries += [
        f'openfda.generic_name:"{drug}"',
        f'openfda.substance_name:"{drug}"',
        f'openfda.brand_name:"{drug}"',
    ]
    results: list[dict] = []
    for q in queries:
        data = get_json(f"{OPENFDA}/label.json", {"search": q, "limit": 25})
        if data and data.get("results"):
            results = data["results"]
            break
    if not results:
        return []

    def score(lbl: dict) -> tuple:
        ofda = lbl.get("openfda", {})
        rx = "HUMAN PRESCRIPTION DRUG" in ofda.get("product_type", [])
        has_dose = "dosage_and_administration" in lbl
        return (rx, has_dose, lbl.get("effective_time", ""))

    results.sort(key=score, reverse=True)
    chosen, seen_routes = [], set()
    for lbl in results:
        routes = tuple(sorted(lbl.get("openfda", {}).get("route", []))) or ("UNKNOWN",)
        if routes in seen_routes:
            continue
        seen_routes.add(routes)
        chosen.append(lbl)
        if len(chosen) >= keep:
            break

    out = []
    for lbl in chosen:
        ofda = lbl.get("openfda", {})
        sections = {k: _text(lbl[k]) for k in LABEL_SECTIONS if k in lbl}
        out.append(
            {
                "drug": drug,
                "group": DRUG_TO_GROUP[drug],
                "set_id": lbl.get("set_id"),
                "label_id": lbl.get("id"),
                "effective_time": lbl.get("effective_time"),
                "brand_name": ofda.get("brand_name", []),
                "generic_name": ofda.get("generic_name", []),
                "manufacturer": ofda.get("manufacturer_name", []),
                "route": ofda.get("route", []),
                "product_type": ofda.get("product_type", []),
                "product_ndc": ofda.get("product_ndc", []),
                "rxcui": ofda.get("rxcui", []),
                "pharm_class_epc": ofda.get("pharm_class_epc", []),
                "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={lbl.get('set_id')}",
                "sections": sections,
            }
        )
    return out


def fetch_shortages() -> list[dict]:
    rows, skip = [], 0
    while True:
        data = get_json(f"{OPENFDA}/shortages.json", {"limit": 1000, "skip": skip})
        if not data or not data.get("results"):
            break
        rows.extend(data["results"])
        skip += 1000
        if skip >= data["meta"]["results"]["total"]:
            break
    return rows


def fetch_rxnav(drug: str) -> dict:
    base = drug.split(",")[0].split(" and ")[0]
    ids = get_json(f"{RXNAV}/rxcui.json", {"name": drug, "search": 2}) or {}
    rxcuis = ids.get("idGroup", {}).get("rxnormId", [])
    if not rxcuis and base != drug:
        ids = get_json(f"{RXNAV}/rxcui.json", {"name": base, "search": 2}) or {}
        rxcuis = ids.get("idGroup", {}).get("rxnormId", [])
    classes = []
    for source in ("ATC", "FDASPL"):
        data = get_json(f"{RXNAV}/rxclass/class/byDrugName.json", {"drugName": base, "relaSource": source}) or {}
        for item in data.get("rxclassDrugInfoList", {}).get("rxclassDrugInfo", []):
            c = item["rxclassMinConceptItem"]
            entry = {"class_id": c["classId"], "class_name": c["className"], "class_type": c["classType"], "rela": item.get("rela", "")}
            if entry not in classes:
                classes.append(entry)
    return {"drug": drug, "rxcui": rxcuis, "classes": classes}


def fetch_class_members(class_id: str, rela_source: str, rela: str = "") -> list[str]:
    params = {"classId": class_id, "relaSource": rela_source, "ttys": "IN"}
    if rela:
        params["rela"] = rela
    data = get_json(f"{RXNAV}/rxclass/classMembers.json", params) or {}
    members = data.get("drugMemberGroup", {}).get("drugMember", [])
    return sorted({m["minConcept"]["name"] for m in members})


def extract_pdf(name: str, url: str) -> list[dict]:
    from pypdf import PdfReader

    RAW.mkdir(parents=True, exist_ok=True)
    path = RAW / f"{name}.pdf"
    if not path.exists():
        print(f"  downloading {name}")
        with client.stream("GET", url, follow_redirects=True, timeout=300) as r:
            r.raise_for_status()
            with open(path, "wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)
    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if len(text) > 80:
            pages.append({"source": name, "page": i, "text": text})
    return pages


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-who", action="store_true")
    args = ap.parse_args()
    CORPUS.mkdir(parents=True, exist_ok=True)

    print(f"Labels for {len(ALL_DRUGS)} drugs")
    labels, missing = [], []
    for drug in ALL_DRUGS:
        got = fetch_labels(drug)
        if not got:
            missing.append(drug)
        labels.extend(got)
        print(f"  {drug}: {len(got)}")
        time.sleep(0.3)
    with open(CORPUS / "labels.jsonl", "w", encoding="utf-8") as fh:
        for lbl in labels:
            fh.write(json.dumps(lbl) + "\n")
    print(f"  {len(labels)} labels, missing: {missing}")

    print("Shortage feed")
    shortages = fetch_shortages()
    (CORPUS / "shortages.json").write_text(json.dumps(shortages), encoding="utf-8")
    print(f"  {len(shortages)} shortage records")

    print("RxNav classes")
    rx = {}
    for drug in ALL_DRUGS:
        rx[drug] = fetch_rxnav(drug)
        time.sleep(0.1)
    members = {}
    for info in rx.values():
        for c in info["classes"]:
            key = f"{c['class_type']}|{c['class_id']}"
            if key in members:
                continue
            if c["class_type"] == "ATC1-4":
                members[key] = fetch_class_members(c["class_id"], "ATC")
            elif c["class_type"] == "EPC":
                members[key] = fetch_class_members(c["class_id"], "FDASPL", "has_EPC")
    (CORPUS / "rxnav.json").write_text(json.dumps({"drugs": rx, "class_members": members}, indent=1), encoding="utf-8")
    print(f"  {len(members)} classes")

    if not args.skip_who:
        for name, url in WHO_PDFS.items():
            pages = extract_pdf(name, url)
            with open(CORPUS / f"{name}.jsonl", "w", encoding="utf-8") as fh:
                for p in pages:
                    fh.write(json.dumps(p) + "\n")
            print(f"  {name}: {len(pages)} pages")


if __name__ == "__main__":
    main()
