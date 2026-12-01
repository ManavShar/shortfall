"""Turn the raw corpus into retrievable chunks with stable, citable ids."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.data.catalog import LABEL_SECTIONS

DATA = Path(__file__).resolve().parents[1] / "data"
CORPUS = DATA / "corpus"
POLICY = DATA / "policy"

MAX_CHARS = 1100
OVERLAP = 150

SECTION_CODES = {
    "boxed_warning": "boxed",
    "indications_and_usage": "indications",
    "dosage_and_administration": "dosage",
    "dosage_forms_and_strengths": "forms",
    "contraindications": "contraindications",
    "warnings_and_cautions": "warnings",
    "warnings": "warnings",
    "precautions": "precautions",
    "drug_interactions": "interactions",
    "use_in_specific_populations": "populations",
    "pediatric_use": "pediatric",
    "geriatric_use": "geriatric",
    "pregnancy": "pregnancy",
    "how_supplied": "supplied",
    "storage_and_handling": "storage",
}


@dataclass
class Chunk:
    id: str
    text: str
    source: str  # fda_label | fda_shortage | who_eml | who_aware | policy
    title: str
    url: str = ""
    drug: str = ""
    section: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40]


def split_text(text: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return [text] if text else []
    sentences = re.split(r"(?<=[.;:])\s+(?=[A-Z0-9(•])", text)
    parts, cur = [], ""
    for s in sentences:
        while len(s) > max_chars:  # very long sentence or table row run
            head, s = s[:max_chars], s[max_chars - overlap :]
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(head)
        if len(cur) + len(s) + 1 > max_chars and cur:
            parts.append(cur)
            cur = cur[-overlap:].split(" ", 1)[-1] + " " + s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return parts


def label_chunks() -> list[Chunk]:
    out: list[Chunk] = []
    path = CORPUS / "labels.jsonl"
    seen_ids: dict[str, int] = defaultdict(int)
    for line in path.read_text(encoding="utf-8").splitlines():
        lbl = json.loads(line)
        drug = lbl["drug"]
        dslug = slug(drug.split(",")[0])
        routes = "/".join(r.lower() for r in lbl.get("route", [])) or "unspecified route"
        brand = ", ".join(lbl.get("brand_name", [])[:2])
        manu = ", ".join(lbl.get("manufacturer", [])[:1])
        base = f"fda:{dslug}"
        seen_ids[base] += 1
        if seen_ids[base] > 1:
            base = f"{base}{seen_ids[base]}"
        for key, text in lbl["sections"].items():
            code = SECTION_CODES.get(key, key)
            pieces = split_text(text)
            for i, piece in enumerate(pieces, start=1):
                cid = f"{base}:{code}" + (f":{i}" if len(pieces) > 1 else "")
                out.append(
                    Chunk(
                        id=cid,
                        text=piece,
                        source="fda_label",
                        title=f"FDA label, {drug} ({routes}{', ' + brand if brand else ''}), {LABEL_SECTIONS.get(key, key)}",
                        url=lbl["url"],
                        drug=drug,
                        section=code,
                        meta={
                            "set_id": lbl["set_id"],
                            "effective_time": lbl.get("effective_time"),
                            "manufacturer": manu,
                            "route": lbl.get("route", []),
                        },
                    )
                )
    return out


def shortage_chunks() -> list[Chunk]:
    path = CORPUS / "shortages.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    by_name: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_name[r.get("generic_name", "unknown").strip()].append(r)
    out = []
    for name, recs in by_name.items():
        lines = []
        statuses = sorted({r.get("status", "") for r in recs})
        for r in recs[:12]:
            bits = [
                r.get("presentation") or r.get("dosage_form", ""),
                f"status: {r.get('status', '')}",
                f"availability: {r['availability']}" if r.get("availability") else "",
                f"company: {r.get('company_name', '')}",
                f"note: {r['related_info']}" if r.get("related_info") else "",
                f"reason: {r['shortage_reason']}" if r.get("shortage_reason") else "",
                f"updated {r.get('update_date', '')}",
            ]
            lines.append("; ".join(b for b in bits if b))
        cats = sorted({c for r in recs for c in r.get("therapeutic_category", [])})
        text = (
            f"FDA drug shortage record for {name}. Therapeutic category: {', '.join(cats) or 'not stated'}. "
            f"Statuses: {', '.join(statuses)}. Presentations listed: {len(recs)}. " + " | ".join(lines)
        )
        for i, piece in enumerate(split_text(text, 1400), start=1):
            out.append(
                Chunk(
                    id=f"fda-shortage:{slug(name)}" + (f":{i}" if i > 1 else ""),
                    text=piece,
                    source="fda_shortage",
                    title=f"FDA drug shortages database, {name}",
                    url="https://dps.fda.gov/drugshortages",
                    drug=name.lower(),
                    section="shortage",
                    meta={"statuses": statuses, "n_presentations": len(recs)},
                )
            )
    return out


def who_chunks(name: str, short: str, title: str, url: str) -> list[Chunk]:
    path = CORPUS / f"{name}.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        page = json.loads(line)
        pieces = split_text(page["text"], 1300)
        for i, piece in enumerate(pieces, start=1):
            out.append(
                Chunk(
                    id=f"{short}:p{page['page']}" + (f":{i}" if len(pieces) > 1 else ""),
                    text=piece,
                    source=short.replace("-", "_"),
                    title=f"{title}, page {page['page']}",
                    url=url,
                    section=f"p{page['page']}",
                    meta={"page": page["page"]},
                )
            )
    return out


def policy_chunks() -> list[Chunk]:
    out = []
    for path in sorted(POLICY.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        front, body = {}, raw
        if raw.startswith("---"):
            _, fm, body = raw.split("---", 2)
            for line in fm.strip().splitlines():
                k, _, v = line.partition(":")
                front[k.strip()] = v.strip()
        doc_id = front.get("doc_id", path.stem)
        title = front.get("title", path.stem)
        for block in re.split(r"\n(?=## )", body):
            block = block.strip()
            if not block.startswith("## "):
                continue
            heading, _, content = block.partition("\n")
            sec_num = re.match(r"## (\d+)\.", heading)
            sec = sec_num.group(1) if sec_num else slug(heading)
            text = f"{heading[3:].strip()}. {content.strip()}"
            for i, piece in enumerate(split_text(text, 1400), start=1):
                out.append(
                    Chunk(
                        id=f"{doc_id}:s{sec}" + (f":{i}" if i > 1 else ""),
                        text=piece,
                        source="policy",
                        title=f"{doc_id} {title} (v{front.get('version', '?')}, effective {front.get('effective', '?')}), section {sec}",
                        url=f"policy/{path.name}",
                        section=f"s{sec}",
                        meta={"doc_id": doc_id, "version": front.get("version"), "effective": front.get("effective"), "synthetic": True},
                    )
                )
    return out


def build_all() -> list[Chunk]:
    chunks = label_chunks() + shortage_chunks() + policy_chunks()
    chunks += who_chunks(
        "who_eml_2025", "who-eml", "WHO Model List of Essential Medicines, 24th list (2025)", "https://www.who.int/publications/i/item/B09474"
    )
    chunks += who_chunks(
        "who_aware_book_2022", "who-aware", "WHO AWaRe Antibiotic Book (2022)", "https://www.who.int/publications/i/item/9789240062382"
    )
    ids = [c.id for c in chunks]
    assert len(ids) == len(set(ids)), "duplicate chunk ids"
    return chunks
