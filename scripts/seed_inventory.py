"""Seed the synthetic inventory database for the fictional Khor Health Network.

Product presentations are real (NDC product codes are taken from the openFDA
labels in the corpus where available). Stock levels, ward usage and orders are
synthetic and chosen so the evaluation scenarios have realistic pressure.

Usage:  python scripts/seed_inventory.py
"""
from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "backend" / "app" / "data"
DB = DATA / "inventory.sqlite"

SITES = [
    ("KGH", "Khor General Hospital", "Al Jaddaf"),
    ("KCW", "Khor Children's and Women's Hospital", "Al Barsha South"),
    ("KOC", "Khor Oncology and Day Surgery Centre", "Dubai Silicon Oasis"),
]

# ward_id, site, name, specialty, priority, beds
WARDS = [
    ("KGH-ED", "KGH", "Emergency Department", "emergency", "P1", 40),
    ("KGH-ICU", "KGH", "Adult ICU", "critical care", "P1", 24),
    ("KGH-CCU", "KGH", "Coronary Care Unit", "cardiology", "P1", 12),
    ("KGH-ETH", "KGH", "Emergency Theatres", "anaesthesia", "P1", 4),
    ("KGH-4A", "KGH", "Medical Ward 4A", "general medicine", "P2", 36),
    ("KGH-5B", "KGH", "Surgical Ward 5B", "general surgery", "P2", 32),
    ("KGH-REN", "KGH", "Renal Unit", "nephrology", "P2", 18),
    ("KGH-ELT", "KGH", "Elective Theatres", "anaesthesia", "P3", 6),
    ("KGH-OPD", "KGH", "Adult Outpatient Clinics", "outpatient", "P3", 0),
    ("KCW-PED", "KCW", "Paediatric Emergency", "paediatric emergency", "P1", 20),
    ("KCW-NICU", "KCW", "Neonatal ICU", "neonatology", "P1", 28),
    ("KCW-PICU", "KCW", "Paediatric ICU", "paediatric critical care", "P1", 10),
    ("KCW-PW", "KCW", "Paediatric Ward", "paediatrics", "P2", 40),
    ("KCW-MAT", "KCW", "Maternity Ward", "obstetrics", "P2", 44),
    ("KCW-OPD", "KCW", "Paediatric Outpatients", "outpatient", "P3", 0),
    ("KOC-CUR", "KOC", "Infusion Suite, curative-intent", "oncology", "P1", 18),
    ("KOC-PAL", "KOC", "Infusion Suite, palliative-intent", "oncology", "P2", 12),
    ("KOC-HAE", "KOC", "Haematology Day Unit", "haematology", "P2", 10),
    ("KOC-DS", "KOC", "Day Surgery", "anaesthesia", "P3", 8),
    ("KOC-OPD", "KOC", "Oncology Outpatient Clinics", "outpatient", "P3", 0),
]

# product_id, catalogue drug, display name, strength, form, route, pack unit, cold chain
PRODUCTS = [
    ("cisplatin-50", "cisplatin", "Cisplatin injection", "50 mg/50 mL", "vial", "intravenous", "vial", 0),
    ("carboplatin-450", "carboplatin", "Carboplatin injection", "450 mg/45 mL", "vial", "intravenous", "vial", 0),
    ("oxaliplatin-100", "oxaliplatin", "Oxaliplatin injection", "100 mg/20 mL", "vial", "intravenous", "vial", 0),
    ("methotrexate-1g", "methotrexate", "Methotrexate injection", "1 g/40 mL", "vial", "intravenous", "vial", 0),
    ("amox-susp-250", "amoxicillin", "Amoxicillin for oral suspension", "250 mg/5 mL, 100 mL", "bottle", "oral", "bottle", 0),
    ("amox-cap-500", "amoxicillin", "Amoxicillin capsules", "500 mg", "capsule", "oral", "capsule", 0),
    ("coamox-susp-400", "amoxicillin and clavulanate potassium", "Amoxicillin and clavulanate for oral suspension", "400 mg/57 mg per 5 mL, 100 mL", "bottle", "oral", "bottle", 0),
    ("cefalexin-susp-250", "cephalexin", "Cephalexin for oral suspension", "250 mg/5 mL, 100 mL", "bottle", "oral", "bottle", 0),
    ("cefuroxime-susp-250", "cefuroxime axetil", "Cefuroxime axetil for oral suspension", "250 mg/5 mL, 100 mL", "bottle", "oral", "bottle", 0),
    ("azithro-susp-200", "azithromycin", "Azithromycin for oral suspension", "200 mg/5 mL, 30 mL", "bottle", "oral", "bottle", 0),
    ("penvk-tab-250", "penicillin v potassium", "Penicillin V potassium tablets", "250 mg", "tablet", "oral", "tablet", 0),
    ("bicillin-2.4", "penicillin g benzathine", "Penicillin G benzathine injectable suspension", "2.4 million units/4 mL", "syringe", "intramuscular", "syringe", 1),
    ("cefazolin-1g", "cefazolin", "Cefazolin for injection", "1 g", "vial", "intravenous", "vial", 0),
    ("ceftriaxone-1g", "ceftriaxone", "Ceftriaxone for injection", "1 g", "vial", "intravenous", "vial", 0),
    ("vanco-1g", "vancomycin hydrochloride", "Vancomycin hydrochloride for injection", "1 g", "vial", "intravenous", "vial", 0),
    ("heparin-5000", "heparin sodium", "Heparin sodium injection", "5,000 units/mL, 1 mL", "vial", "subcutaneous/intravenous", "vial", 0),
    ("enox-40", "enoxaparin sodium", "Enoxaparin sodium injection", "40 mg/0.4 mL", "syringe", "subcutaneous", "syringe", 0),
    ("fonda-2.5", "fondaparinux sodium", "Fondaparinux sodium injection", "2.5 mg/0.5 mL", "syringe", "subcutaneous", "syringe", 0),
    ("lido-1pct", "lidocaine hydrochloride", "Lidocaine hydrochloride injection 1%", "10 mg/mL, 10 mL", "vial", "infiltration", "vial", 0),
    ("bupi-0.5pct", "bupivacaine hydrochloride", "Bupivacaine hydrochloride injection 0.5%", "5 mg/mL, 30 mL", "vial", "infiltration", "vial", 0),
    ("epi-pfs-1mg", "epinephrine", "Epinephrine injection prefilled syringe", "1 mg/10 mL", "syringe", "intravenous", "syringe", 0),
    ("epi-amp-1mg", "epinephrine", "Epinephrine injection ampoule", "1 mg/mL", "ampoule", "intravenous/intramuscular", "ampoule", 0),
    ("norepi-4mg", "norepinephrine bitartrate", "Norepinephrine bitartrate injection", "4 mg/4 mL", "vial", "intravenous", "vial", 0),
    ("bicarb-8.4", "sodium bicarbonate", "Sodium bicarbonate injection 8.4%", "50 mEq/50 mL", "syringe", "intravenous", "syringe", 0),
    ("dexmed-200", "dexmedetomidine hydrochloride", "Dexmedetomidine injection", "200 mcg/2 mL", "vial", "intravenous", "vial", 0),
    ("propofol-1pct", "propofol", "Propofol injectable emulsion 1%", "10 mg/mL, 50 mL", "vial", "intravenous", "vial", 0),
    ("midaz-5", "midazolam", "Midazolam injection", "5 mg/mL, 10 mL", "vial", "intravenous", "vial", 0),
    ("mph-er-36", "methylphenidate hydrochloride", "Methylphenidate hydrochloride extended-release tablets", "36 mg", "tablet", "oral", "tablet", 0),
    ("ldx-30", "lisdexamfetamine dimesylate", "Lisdexamfetamine dimesylate capsules", "30 mg", "capsule", "oral", "capsule", 0),
    ("atomox-40", "atomoxetine", "Atomoxetine capsules", "40 mg", "capsule", "oral", "capsule", 0),
    ("sema-1mg", "semaglutide", "Semaglutide injection pen", "1 mg dose pen", "pen", "subcutaneous", "pen", 1),
    ("lira-18", "liraglutide", "Liraglutide injection pen", "18 mg/3 mL", "pen", "subcutaneous", "pen", 1),
    ("dula-1.5", "dulaglutide", "Dulaglutide injection pen", "1.5 mg/0.5 mL", "pen", "subcutaneous", "pen", 1),
    ("salb-mdi", "albuterol sulfate", "Albuterol sulfate inhalation aerosol", "90 mcg/actuation, 200 doses", "inhaler", "inhalation", "inhaler", 0),
    ("salb-neb-2.5", "albuterol sulfate", "Albuterol sulfate inhalation solution", "2.5 mg/3 mL", "nebule", "inhalation", "nebule", 0),
    ("furo-20", "furosemide", "Furosemide injection", "20 mg/2 mL", "vial", "intravenous", "vial", 0),
    ("bumet-1", "bumetanide", "Bumetanide injection", "0.25 mg/mL, 4 mL", "vial", "intravenous", "vial", 0),
    ("ns-1000", "sodium chloride", "Sodium chloride 0.9% injection", "1000 mL", "bag", "intravenous", "bag", 0),
    ("lr-1000", "lactated ringer's", "Lactated Ringer's injection", "1000 mL", "bag", "intravenous", "bag", 0),
    ("ondan-4", "ondansetron", "Ondansetron injection", "4 mg/2 mL", "vial", "intravenous", "vial", 0),
]

# (product_id, ward_id, avg_daily_units). Wards not listed do not use the product.
USAGE = {
    "cisplatin-50": [("KOC-CUR", 9.0), ("KOC-PAL", 3.0), ("KGH-4A", 0.5)],
    "carboplatin-450": [("KOC-CUR", 4.0), ("KOC-PAL", 4.5)],
    "oxaliplatin-100": [("KOC-CUR", 2.0), ("KOC-PAL", 1.5)],
    "methotrexate-1g": [("KOC-HAE", 1.0), ("KCW-PW", 0.5)],
    "amox-susp-250": [("KCW-PED", 14.0), ("KCW-PW", 9.0), ("KCW-OPD", 22.0), ("KGH-ED", 2.0)],
    "amox-cap-500": [("KGH-ED", 30.0), ("KGH-4A", 20.0), ("KGH-OPD", 40.0), ("KCW-MAT", 12.0)],
    "coamox-susp-400": [("KCW-PED", 5.0), ("KCW-PW", 4.0), ("KCW-OPD", 6.0)],
    "cefalexin-susp-250": [("KCW-PW", 2.0), ("KCW-OPD", 3.0)],
    "cefuroxime-susp-250": [("KCW-PW", 1.0), ("KCW-OPD", 1.5)],
    "azithro-susp-200": [("KCW-PED", 2.0), ("KCW-PW", 2.0), ("KCW-OPD", 3.0)],
    "penvk-tab-250": [("KGH-OPD", 6.0), ("KCW-OPD", 2.0)],
    "bicillin-2.4": [("KCW-MAT", 0.6), ("KGH-OPD", 0.8)],
    "cefazolin-1g": [("KGH-ETH", 18.0), ("KGH-ELT", 30.0), ("KOC-DS", 14.0), ("KCW-MAT", 8.0)],
    "ceftriaxone-1g": [("KGH-ED", 25.0), ("KGH-4A", 20.0), ("KCW-PED", 6.0), ("KCW-PW", 8.0)],
    "vanco-1g": [("KGH-ICU", 10.0), ("KGH-4A", 6.0), ("KCW-PICU", 2.0)],
    "heparin-5000": [("KGH-4A", 40.0), ("KGH-5B", 34.0), ("KGH-ICU", 22.0), ("KGH-REN", 18.0), ("KGH-CCU", 12.0), ("KCW-MAT", 6.0)],
    "enox-40": [("KGH-4A", 20.0), ("KGH-5B", 26.0), ("KCW-MAT", 10.0), ("KOC-DS", 4.0)],
    "fonda-2.5": [("KGH-4A", 1.0), ("KGH-ICU", 0.5)],
    "lido-1pct": [("KGH-ED", 20.0), ("KGH-ETH", 8.0), ("KGH-ELT", 16.0), ("KOC-DS", 12.0), ("KCW-PED", 6.0)],
    "bupi-0.5pct": [("KGH-ETH", 4.0), ("KGH-ELT", 8.0), ("KCW-MAT", 6.0), ("KOC-DS", 3.0)],
    "epi-pfs-1mg": [("KGH-ED", 6.0), ("KGH-ICU", 5.0), ("KGH-CCU", 3.0), ("KCW-PED", 2.0), ("KCW-PICU", 1.5), ("KCW-NICU", 1.0)],
    "epi-amp-1mg": [("KGH-ED", 4.0), ("KGH-ICU", 6.0), ("KCW-PED", 2.0)],
    "norepi-4mg": [("KGH-ICU", 14.0), ("KGH-CCU", 4.0), ("KCW-PICU", 1.5)],
    "bicarb-8.4": [("KGH-ED", 3.0), ("KGH-ICU", 4.0), ("KGH-REN", 2.0), ("KCW-NICU", 1.0)],
    "dexmed-200": [("KGH-ICU", 16.0), ("KCW-PICU", 3.0)],
    "propofol-1pct": [("KGH-ICU", 20.0), ("KGH-ETH", 10.0), ("KGH-ELT", 18.0), ("KOC-DS", 8.0)],
    "midaz-5": [("KGH-ICU", 8.0), ("KGH-ED", 3.0), ("KCW-PICU", 2.0)],
    "mph-er-36": [("KCW-OPD", 25.0)],
    "ldx-30": [("KCW-OPD", 6.0)],
    "atomox-40": [("KCW-OPD", 4.0)],
    "sema-1mg": [("KGH-OPD", 5.0)],
    "lira-18": [("KGH-OPD", 1.0)],
    "dula-1.5": [("KGH-OPD", 1.5)],
    "salb-mdi": [("KGH-ED", 8.0), ("KGH-4A", 6.0), ("KCW-PED", 10.0), ("KCW-PW", 8.0)],
    "salb-neb-2.5": [("KGH-ED", 20.0), ("KGH-ICU", 10.0), ("KCW-PED", 24.0), ("KCW-PW", 18.0)],
    "furo-20": [("KGH-CCU", 14.0), ("KGH-4A", 18.0), ("KGH-REN", 10.0), ("KGH-ICU", 12.0)],
    "bumet-1": [("KGH-CCU", 1.0), ("KGH-REN", 1.0)],
    "ns-1000": [("KGH-ED", 60.0), ("KGH-ICU", 40.0), ("KGH-4A", 35.0), ("KGH-5B", 35.0), ("KCW-PED", 15.0), ("KCW-PW", 12.0), ("KOC-CUR", 20.0), ("KOC-DS", 10.0)],
    "lr-1000": [("KGH-ETH", 20.0), ("KGH-ELT", 30.0), ("KCW-MAT", 25.0), ("KOC-DS", 12.0)],
    "ondan-4": [("KOC-CUR", 20.0), ("KOC-PAL", 12.0), ("KGH-5B", 15.0), ("KCW-PW", 6.0)],
}

# Days of network supply to seed per product. Low values create the shortage scenarios.
TARGET_DOH = {
    "cisplatin-50": 4.5,
    "amox-susp-250": 5.0,
    "heparin-5000": 9.0,
    "cefazolin-1g": 11.0,
    "epi-pfs-1mg": 6.0,
    "dexmed-200": 8.0,
    "mph-er-36": 3.0,
    "sema-1mg": 2.0,
    "furo-20": 12.0,
    "bicillin-2.4": 3.0,
    "ns-1000": 13.0,
}

# Uneven stock spread per product: share of network stock held at each site.
SITE_SKEW = {
    "cisplatin-50": {"KGH": 0.55, "KCW": 0.0, "KOC": 0.45},
    "amox-susp-250": {"KGH": 0.7, "KCW": 0.3, "KOC": 0.0},
    "heparin-5000": {"KGH": 0.55, "KCW": 0.15, "KOC": 0.3},
    "epi-pfs-1mg": {"KGH": 0.45, "KCW": 0.2, "KOC": 0.35},
}

ORDERS = [
    ("cisplatin-50", "KOC", 60, 9, "confirmed"),
    ("cisplatin-50", "KGH", 40, 16, "unconfirmed"),
    ("amox-susp-250", "KCW", 200, 12, "unconfirmed"),
    ("heparin-5000", "KGH", 900, 6, "confirmed"),
    ("cefazolin-1g", "KGH", 400, 5, "confirmed"),
    ("epi-pfs-1mg", "KGH", 50, 10, "unconfirmed"),
    ("mph-er-36", "KCW", 300, 21, "unconfirmed"),
    ("sema-1mg", "KGH", 20, 30, "unconfirmed"),
]

SCHEMA = """
CREATE TABLE sites (site_id TEXT PRIMARY KEY, name TEXT, district TEXT);
CREATE TABLE wards (ward_id TEXT PRIMARY KEY, site_id TEXT, name TEXT, specialty TEXT, priority TEXT, beds INTEGER);
CREATE TABLE products (product_id TEXT PRIMARY KEY, drug TEXT, name TEXT, strength TEXT, form TEXT, route TEXT,
                       unit TEXT, cold_chain INTEGER, ndc TEXT, label_set_id TEXT, manufacturer TEXT);
CREATE TABLE stock (site_id TEXT, product_id TEXT, on_hand INTEGER, expiring_30d INTEGER, updated TEXT,
                    PRIMARY KEY (site_id, product_id));
CREATE TABLE usage (ward_id TEXT, product_id TEXT, avg_daily REAL, PRIMARY KEY (ward_id, product_id));
CREATE TABLE orders (order_id INTEGER PRIMARY KEY, product_id TEXT, site_id TEXT, qty INTEGER, eta_days INTEGER, status TEXT);
"""


def label_lookup() -> dict[str, dict]:
    path = DATA / "corpus" / "labels.jsonl"
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        lbl = json.loads(line)
        out.setdefault(lbl["drug"], lbl)
    return out


def main() -> None:
    rng = random.Random(544)
    labels = label_lookup()
    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO sites VALUES (?,?,?)", SITES)
    con.executemany("INSERT INTO wards VALUES (?,?,?,?,?,?)", WARDS)
    for p in PRODUCTS:
        lbl = labels.get(p[1], {})
        ndc = (lbl.get("product_ndc") or [""])[0]
        manu = (lbl.get("manufacturer") or [""])[0]
        con.execute("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*p, ndc, lbl.get("set_id", ""), manu))

    ward_site = {w[0]: w[1] for w in WARDS}
    for pid, uses in USAGE.items():
        for ward, avg in uses:
            con.execute("INSERT INTO usage VALUES (?,?,?)", (ward, pid, avg))
        daily = sum(a for _, a in uses)
        doh = TARGET_DOH.get(pid, rng.uniform(35, 75))
        total = int(round(daily * doh))
        demand_by_site = {s[0]: 0.0 for s in SITES}
        for ward, avg in uses:
            demand_by_site[ward_site[ward]] += avg
        skew = SITE_SKEW.get(pid)
        if skew is None:
            weights = {s: d * rng.uniform(0.6, 1.4) for s, d in demand_by_site.items()}
            norm = sum(weights.values()) or 1
            skew = {s: w / norm for s, w in weights.items()}
        for site in demand_by_site:
            qty = int(round(total * skew.get(site, 0)))
            if qty == 0 and demand_by_site[site] == 0:
                continue
            expiring = int(qty * rng.uniform(0.0, 0.12))
            con.execute("INSERT INTO stock VALUES (?,?,?,?,?)", (site, pid, qty, expiring, "2026-12-01"))
    for o in ORDERS:
        con.execute("INSERT INTO orders (product_id, site_id, qty, eta_days, status) VALUES (?,?,?,?,?)", o)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM stock").fetchone()[0]
    print(f"Seeded {DB.name}: {len(PRODUCTS)} products, {len(WARDS)} wards, {n} stock rows")
    con.close()


if __name__ == "__main__":
    main()
