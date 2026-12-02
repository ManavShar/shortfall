"""Local tools: knowledge search, clinical calculators, inventory database."""
from __future__ import annotations

import ast
import math
import operator
import sqlite3
from pathlib import Path

from app.rag.index import get_index
from app.tools.base import ToolContext, ToolError, tool

DB = Path(__file__).resolve().parents[1] / "data" / "inventory.sqlite"


# ---------------------------------------------------------------- knowledge search
@tool(
    "knowledge_search",
    "Search the knowledge base (FDA labels, FDA shortage records, WHO Essential Medicines List, WHO AWaRe antibiotic "
    "book, and Khor Health Network policies) and return ranked passages with citation ids. Cite passages as [id].",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Natural-language query"},
            "drug": {"type": "string", "description": "Optional: restrict to passages about this drug"},
            "sources": {
                "type": "array",
                "items": {"type": "string", "enum": ["fda_label", "fda_shortage", "who_eml", "who_aware", "policy"]},
            },
            "k": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["query"],
    },
)
def knowledge_search(ctx: ToolContext, query: str, drug: str | None = None, sources: list[str] | None = None, k: int = 5) -> dict:
    ctx.check_fault("knowledge")
    hits = get_index().search(query, k=min(int(k or 5), 10), drug=drug, sources=sources)
    if not hits and drug:
        hits = get_index().search(f"{drug} {query}", k=min(int(k or 5), 10), sources=sources)
    return {"query": query, "passages": [{"id": h.id, "title": h.title, "text": h.text[:700], "url": h.url, "score": round(h.score, 3)} for h in hits]}


# ---------------------------------------------------------------- calculators
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
}
_FUNCS = {"min": min, "max": max, "round": round, "sqrt": math.sqrt, "ceil": math.ceil, "floor": math.floor}


def safe_eval(expr: str) -> float:
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise ToolError(f"unsupported expression element: {ast.dump(node)[:60]}")

    if len(expr) > 200:
        raise ToolError("expression too long")
    return ev(ast.parse(expr, mode="eval"))


@tool(
    "clinical_calculator",
    "Deterministic clinical and supply arithmetic. Operations: "
    "'crcl' (Cockcroft-Gault creatinine clearance; needs age, weight_kg, serum_creatinine_mg_dl, sex), "
    "'calvert' (carboplatin dose in mg = target_auc x (gfr + 25), gfr capped at 125 mL/min), "
    "'weight_dose' (dose_per_kg x weight_kg, optional max_dose), "
    "'equivalent_dose' (convert a dose using a ratio that must come from a cited source), "
    "'days_of_supply' (on_hand / daily_use), "
    "'expression' (plain arithmetic in 'expression').",
    {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["crcl", "calvert", "weight_dose", "equivalent_dose", "days_of_supply", "expression"]},
            "age": {"type": "number"},
            "weight_kg": {"type": "number"},
            "serum_creatinine_mg_dl": {"type": "number"},
            "sex": {"type": "string", "enum": ["male", "female"]},
            "target_auc": {"type": "number"},
            "gfr": {"type": "number"},
            "dose_per_kg": {"type": "number"},
            "max_dose": {"type": "number"},
            "dose": {"type": "number"},
            "ratio": {"type": "number", "description": "target units per source unit"},
            "on_hand": {"type": "number"},
            "daily_use": {"type": "number"},
            "expression": {"type": "string"},
        },
        "required": ["operation"],
    },
)
def clinical_calculator(ctx: ToolContext, operation: str, **p) -> dict:
    def need(*keys):
        missing = [k for k in keys if p.get(k) is None]
        if missing:
            raise ToolError(f"{operation} needs: {', '.join(missing)}")

    if operation == "crcl":
        need("age", "weight_kg", "serum_creatinine_mg_dl", "sex")
        val = (140 - p["age"]) * p["weight_kg"] / (72 * p["serum_creatinine_mg_dl"])
        if p["sex"] == "female":
            val *= 0.85
        return {"operation": "crcl", "value": round(val, 1), "unit": "mL/min", "formula": "Cockcroft-Gault: (140-age) x weight / (72 x SCr) [x 0.85 if female]"}
    if operation == "calvert":
        need("target_auc", "gfr")
        gfr = min(p["gfr"], 125)
        return {"operation": "calvert", "value": round(p["target_auc"] * (gfr + 25), 0), "unit": "mg", "gfr_used": gfr,
                "formula": "Calvert: dose (mg) = target AUC x (GFR + 25), GFR capped at 125 mL/min"}
    if operation == "weight_dose":
        need("dose_per_kg", "weight_kg")
        val = p["dose_per_kg"] * p["weight_kg"]
        capped = p.get("max_dose") is not None and val > p["max_dose"]
        return {"operation": "weight_dose", "value": round(min(val, p["max_dose"]) if capped else val, 2), "capped": capped}
    if operation == "equivalent_dose":
        need("dose", "ratio")
        return {"operation": "equivalent_dose", "value": round(p["dose"] * p["ratio"], 3), "note": "ratio must be cited from a label or adopted guideline"}
    if operation == "days_of_supply":
        need("on_hand", "daily_use")
        if p["daily_use"] <= 0:
            raise ToolError("daily_use must be positive")
        return {"operation": "days_of_supply", "value": round(p["on_hand"] / p["daily_use"], 1), "unit": "days"}
    if operation == "expression":
        need("expression")
        return {"operation": "expression", "expression": p["expression"], "value": safe_eval(p["expression"])}
    raise ToolError(f"unknown operation {operation}")


# ---------------------------------------------------------------- inventory
def _db() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    with _db() as con:
        return [dict(r) for r in con.execute(sql, args).fetchall()]


def resolve_products(drug: str) -> list[dict]:
    d = f"%{drug.lower()}%"
    return _rows("SELECT * FROM products WHERE lower(drug) LIKE ? OR lower(name) LIKE ? OR product_id LIKE ?", (d, d, d))


def stock_snapshot(product_id: str) -> dict:
    stock = _rows("SELECT site_id, on_hand, expiring_30d FROM stock WHERE product_id=?", (product_id,))
    usage = _rows(
        "SELECT u.ward_id, w.site_id, w.name, w.priority, u.avg_daily FROM usage u JOIN wards w USING(ward_id) WHERE u.product_id=? ORDER BY w.priority, u.avg_daily DESC",
        (product_id,),
    )
    orders = _rows("SELECT site_id, qty, eta_days, status FROM orders WHERE product_id=? ORDER BY eta_days", (product_id,))
    daily = sum(u["avg_daily"] for u in usage)
    on_hand = sum(s["on_hand"] for s in stock)
    doh = round(on_hand / daily, 1) if daily else None
    return {"product_id": product_id, "network_on_hand": on_hand, "network_daily_use": round(daily, 1), "network_days_on_hand": doh,
            "by_site": stock, "usage_by_ward": usage, "orders": orders}


@tool(
    "inventory_query",
    "Read-only queries against the network pharmacy inventory database. query_type: "
    "'products' (presentations stocked for a drug), 'stock' (on-hand by site, ward usage, network days on hand, pending "
    "orders for a product_id), 'wards' (ward list with priority groups), 'formulary_alternatives_stock' (stock summary for "
    "several drugs at once, given in 'drugs').",
    {
        "type": "object",
        "properties": {
            "query_type": {"type": "string", "enum": ["products", "stock", "wards", "formulary_alternatives_stock"]},
            "drug": {"type": "string"},
            "product_id": {"type": "string"},
            "drugs": {"type": "array", "items": {"type": "string"}},
            "site_id": {"type": "string", "enum": ["KGH", "KCW", "KOC"]},
        },
        "required": ["query_type"],
    },
)
def inventory_query(ctx: ToolContext, query_type: str, drug: str | None = None, product_id: str | None = None,
                    drugs: list[str] | None = None, site_id: str | None = None) -> dict:
    ctx.check_fault("inventory")
    if query_type == "products":
        if not drug:
            raise ToolError("products query needs 'drug'")
        return {"drug": drug, "products": resolve_products(drug)}
    if query_type == "stock":
        if not product_id:
            if not drug:
                raise ToolError("stock query needs 'product_id' or 'drug'")
            prods = resolve_products(drug)
            if not prods:
                return {"drug": drug, "products": [], "note": "not stocked in the network"}
            return {"drug": drug, "snapshots": [stock_snapshot(p["product_id"]) | {"name": p["name"], "strength": p["strength"]} for p in prods]}
        snap = stock_snapshot(product_id)
        if site_id:
            snap["by_site"] = [s for s in snap["by_site"] if s["site_id"] == site_id]
            snap["usage_by_ward"] = [u for u in snap["usage_by_ward"] if u["site_id"] == site_id]
        return snap
    if query_type == "wards":
        sql, args = "SELECT * FROM wards", ()
        if site_id:
            sql, args = sql + " WHERE site_id=?", (site_id,)
        return {"wards": _rows(sql, args)}
    if query_type == "formulary_alternatives_stock":
        out = []
        for d in drugs or []:
            for p in resolve_products(d):
                s = stock_snapshot(p["product_id"])
                out.append({"drug": d, "product_id": p["product_id"], "name": p["name"], "strength": p["strength"],
                            "network_on_hand": s["network_on_hand"], "network_days_on_hand": s["network_days_on_hand"]})
            if not resolve_products(d):
                out.append({"drug": d, "product_id": None, "note": "not stocked in the network"})
        return {"alternatives": out}
    raise ToolError(f"unknown query_type {query_type}")
