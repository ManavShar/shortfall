"""Deterministic grounding checks used by the Verifier agent.

Two rules are enforced without an LLM:
  1. Every sentence that makes a clinical claim must cite at least one known chunk id.
  2. Every dose-like number in a sentence (a number attached to a unit) must appear
     in the text of at least one chunk that the sentence cites.
An LLM support check runs on top of this in the Verifier agent.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CITE = re.compile(r"\[([A-Za-z0-9_.:§/-]+(?:\s*,\s*[A-Za-z0-9_.:§/-]+)*)\]")
UNITS = r"(?:mg/kg|mg/m2|mg/m²|mcg/kg|mg|mcg|µg|g|kg|mL/min|mL|L|units?|IU|mEq|mmol|%|hours?|hrs?|days?|weeks?|AUC)"
DOSE = re.compile(rf"(?<![\w.])(\d{{1,3}}(?:,\d{{3}})+|\d+(?:\.\d+)?)\s*(?:-|to|–)?\s*(?:\d+(?:\.\d+)?)?\s*{UNITS}\b", re.I)
NUMBER = re.compile(r"\d+(?:\.\d+)?")
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[])")

CLAIM_HINTS = re.compile(
    r"\b(dose|dosing|mg|contraindicat|interact|renal|hepatic|pregnan|pediatric|paediatric|allerg|"
    r"cross-?sensitiv|warning|monitor|indicated|equivalent|substitut|adjust|clearance|shortage|"
    r"discontinu|availability|toxicity|avoid)\w*",
    re.I,
)


@dataclass
class SentenceCheck:
    sentence: str
    citations: list[str]
    unknown_citations: list[str] = field(default_factory=list)
    unsupported_numbers: list[str] = field(default_factory=list)
    needs_citation: bool = False
    attributed: bool = False  # citations taken from the field-level list, not written inline

    @property
    def ok(self) -> bool:
        return not (self.unknown_citations or self.unsupported_numbers or self.needs_citation)

    def to_dict(self) -> dict:
        return {
            "sentence": self.sentence,
            "citations": self.citations,
            "unknown_citations": self.unknown_citations,
            "unsupported_numbers": self.unsupported_numbers,
            "needs_citation": self.needs_citation,
            "attributed": self.attributed,
            "ok": self.ok,
        }


def extract_citations(text: str) -> list[str]:
    ids: list[str] = []
    for m in CITE.finditer(text):
        for part in m.group(1).split(","):
            part = part.strip()
            if part and part not in ids:
                ids.append(part)
    return ids


def _norm_numbers(text: str) -> set[str]:
    text = re.sub(r"(\d),(\d{3})", r"\1\2", text)
    out = set()
    for n in NUMBER.findall(text):
        out.add(n)
        if "." in n:
            out.add(n.rstrip("0").rstrip("."))
    return out


def split_sentences(text: str) -> list[str]:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out = []
    for line in lines:
        out.extend(s.strip() for s in SENTENCE.split(line) if s.strip())
    return out


def is_claim(body: str) -> bool:
    return bool(DOSE.search(body)) or (bool(CLAIM_HINTS.search(body)) and len(body.split()) > 6 and not body.rstrip().endswith("?"))


def _tokens(s: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", s.lower()) if len(t) > 2}


def best_passages(sentence: str, ids: list[str], lookup, n: int = 3) -> list[str]:
    """Rank candidate passages by word overlap with the sentence."""
    st = _tokens(sentence)
    scored = []
    for cid in ids:
        ch = lookup(cid)
        if ch:
            scored.append((len(st & _tokens(ch["text"])), cid))
    scored.sort(reverse=True)
    return [cid for _, cid in scored[:n]]


def check_text(text: str, lookup, fallback_citations: list[str] | None = None, context_text: str = "") -> list[SentenceCheck]:
    """lookup(chunk_id) -> chunk dict or None.

    Sentences without an inline [id] that make a clinical claim are attributed to the
    field-level citation list when one is given (the model listed its sources separately)."""
    results = []
    for sent in split_sentences(text):
        cites = extract_citations(sent)
        body = CITE.sub("", sent)
        attributed = False
        if not cites and fallback_citations and is_claim(body):
            cites = best_passages(body, fallback_citations, lookup) or list(fallback_citations[:3])
            attributed = True
        chk = SentenceCheck(sentence=sent, citations=cites, attributed=attributed)
        known_text = ""
        for cid in cites:
            chunk = lookup(cid)
            if chunk is None:
                chk.unknown_citations.append(cid)
            else:
                known_text += " " + chunk["text"]
        doses = [m.group(0) for m in DOSE.finditer(body)]
        if doses:
            if not cites:
                chk.needs_citation = True
            else:
                # Numbers may come from the cited passages or from trusted case facts
                # (inventory product strengths, stock figures, optimiser output).
                available = _norm_numbers(known_text) | _norm_numbers(context_text)
                for d in doses:
                    nums = _norm_numbers(d)
                    if not nums & available:
                        chk.unsupported_numbers.append(d.strip())
        elif not cites and CLAIM_HINTS.search(body) and len(body.split()) > 6 and not body.rstrip().endswith("?"):
            chk.needs_citation = True
        results.append(chk)
    return results


def summarise(checks: list[SentenceCheck]) -> dict:
    claims = [c for c in checks if c.citations or c.needs_citation]
    bad = [c for c in checks if not c.ok]
    return {
        "sentences": len(checks),
        "claim_sentences": len(claims),
        "flagged": len(bad),
        "unsupported_rate": round(len(bad) / len(claims), 3) if claims else 0.0,
        "issues": [c.to_dict() for c in bad],
    }
