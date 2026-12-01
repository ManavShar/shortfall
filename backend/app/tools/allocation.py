"""Allocation optimiser for a scarce product across the network.

Implements the rules in KHN-PHA-022 exactly:
  - P1 demand is met before P2, P2 before P3 (lexicographic priority)
  - within a priority group stock is shared in proportion to expected demand
  - sites may transfer stock but keep a retention buffer of their own P1 demand
  - unmet P1/P2 demand is reported, never rounded away

For each priority group in turn, the largest common coverage fraction f in [0, 1]
is found by bisection on a feasibility test (total site deficits must be coverable
by the transferable surpluses). Feasibility is monotone in f, so bisection is exact
to the tolerance. Transfers are then planned greedily from the largest surplus to
the largest deficit, which keeps the number of courier runs small.
"""
from __future__ import annotations

import math

from app.tools.base import ToolContext, ToolError, tool
from app.tools.internal import _rows, stock_snapshot

PRIORITY_ORDER = ["P1", "P2", "P3"]
LEAD_TIME_HOURS = 4


def _tier(doh: float | None) -> str:
    if doh is None:
        return "unknown"
    if doh > 30:
        return "Tier 0 (monitor)"
    if doh >= 14:
        return "Tier 1 (conserve)"
    if doh >= 7:
        return "Tier 2 (restrict)"
    return "Tier 3 (critical)"


def plan_allocation(
    product_id: str,
    horizon_days: float | None = None,
    include_confirmed_orders: bool = True,
    priority_overrides: dict[str, str] | None = None,
    demand_overrides: dict[str, float] | None = None,
    excluded_wards: list[str] | None = None,
    retention_buffer_days: float = 2.0,
) -> dict:
    snap = stock_snapshot(product_id)
    if not snap["usage_by_ward"]:
        raise ToolError(f"no ward usage recorded for {product_id}")
    product = _rows("SELECT * FROM products WHERE product_id=?", (product_id,))[0]
    priority_overrides = priority_overrides or {}
    demand_overrides = demand_overrides or {}
    excluded = set(excluded_wards or [])

    confirmed = [o for o in snap["orders"] if o["status"] == "confirmed"]
    if horizon_days is None:
        horizon_days = min([o["eta_days"] for o in confirmed], default=14)
    H = float(horizon_days)

    sites = {s["site_id"]: float(s["on_hand"]) for s in snap["by_site"]}
    arriving = {}
    if include_confirmed_orders:
        for o in confirmed:
            if o["eta_days"] < H:  # an order arriving on the last day cannot cover the horizon
                arriving[o["site_id"]] = arriving.get(o["site_id"], 0) + o["qty"]
    wards = []
    for u in snap["usage_by_ward"]:
        sites.setdefault(u["site_id"], 0.0)
        if u["ward_id"] in excluded:
            continue
        daily = float(demand_overrides.get(u["ward_id"], u["avg_daily"]))
        wards.append({
            "ward_id": u["ward_id"], "site_id": u["site_id"], "name": u["name"],
            "priority": priority_overrides.get(u["ward_id"], u["priority"]),
            "daily": daily, "demand": daily * H,
        })
    for w in demand_overrides:
        if w not in {x["ward_id"] for x in wards} and w not in excluded:
            info = _rows("SELECT ward_id, site_id, name, priority FROM wards WHERE ward_id=?", (w,))
            if info:
                i = info[0]
                sites.setdefault(i["site_id"], 0.0)
                d = float(demand_overrides[w])
                wards.append({"ward_id": w, "site_id": i["site_id"], "name": i["name"],
                              "priority": priority_overrides.get(w, i["priority"]), "daily": d, "demand": d * H})

    supply = {s: sites[s] + arriving.get(s, 0) for s in sites}
    p1_daily = {s: sum(w["daily"] for w in wards if w["site_id"] == s and w["priority"] == "P1") for s in sites}
    retain = {s: min(supply[s], retention_buffer_days * p1_daily[s]) for s in sites}

    def need_by_site(fracs: dict[str, float]) -> dict[str, float]:
        need = {s: 0.0 for s in sites}
        for w in wards:
            need[w["site_id"]] += fracs.get(w["priority"], 0.0) * w["demand"]
        return need

    def feasible(fracs: dict[str, float]) -> bool:
        need = need_by_site(fracs)
        deficit = sum(max(0.0, need[s] - supply[s]) for s in sites)
        surplus = sum(max(0.0, min(supply[s] - need[s], supply[s] - retain[s])) for s in sites if need[s] < supply[s])
        return deficit <= surplus + 1e-6

    fracs: dict[str, float] = {}
    for g in PRIORITY_ORDER:
        if not any(w["priority"] == g for w in wards):
            continue
        lo, hi = 0.0, 1.0
        if feasible({**fracs, g: 1.0}):
            lo = 1.0
        else:
            for _ in range(50):
                mid = (lo + hi) / 2
                if feasible({**fracs, g: mid}):
                    lo = mid
                else:
                    hi = mid
        fracs[g] = lo
        if lo < 1.0:  # lower groups get nothing once a group is short
            for rest in PRIORITY_ORDER[PRIORITY_ORDER.index(g) + 1 :]:
                fracs[rest] = 0.0
            break

    alloc_rows = []
    for w in wards:
        units = math.floor(fracs.get(w["priority"], 0.0) * w["demand"] + 1e-9)
        alloc_rows.append({
            "ward_id": w["ward_id"], "site_id": w["site_id"], "ward": w["name"], "priority": w["priority"],
            "daily_demand": round(w["daily"], 2), "horizon_demand": round(w["demand"], 1), "allocated": units,
            "days_covered": round(units / w["daily"], 1) if w["daily"] else None,
            "unmet": round(max(0.0, w["demand"] - units), 1),
        })

    need = {s: sum(a["allocated"] for a in alloc_rows if a["site_id"] == s) for s in sites}
    deficits = {s: need[s] - supply[s] for s in sites if need[s] > supply[s]}
    surpluses = {s: min(supply[s] - need[s], supply[s] - retain[s]) for s in sites if need[s] < supply[s]}
    transfers = []
    for to_site, d in sorted(deficits.items(), key=lambda kv: -kv[1]):
        remaining = math.ceil(d - 1e-9)
        for from_site in sorted(surpluses, key=lambda s: -surpluses[s]):
            if remaining <= 0:
                break
            give = min(remaining, math.floor(surpluses[from_site] + 1e-9))
            if give <= 0:
                continue
            transfers.append({"from": from_site, "to": to_site, "units": give, "lead_time_hours": LEAD_TIME_HOURS,
                              "cold_chain": bool(product["cold_chain"])})
            surpluses[from_site] -= give
            remaining -= give

    unmet = {g: round(sum(a["unmet"] for a in alloc_rows if a["priority"] == g), 1) for g in PRIORITY_ORDER}
    total_supply = sum(supply.values())
    daily_total = sum(w["daily"] for w in wards)
    doh = round(snap["network_on_hand"] / snap["network_daily_use"], 1) if snap["network_daily_use"] else None
    escalate = []
    if unmet["P1"] >= 1:
        escalate.append("Unmet P1 demand: escalate to the Medical Director today (KHN-PHA-022 s2.2).")
    if unmet["P2"] >= 1:
        escalate.append("Unmet P2 demand: record on the plan and review daily (KHN-PHA-022 s5.2).")

    return {
        "product_id": product_id,
        "product": f"{product['name']} {product['strength']}",
        "horizon_days": H,
        "network_on_hand": snap["network_on_hand"],
        "confirmed_arrivals_in_horizon": arriving,
        "network_daily_use_baseline": snap["network_daily_use"],
        "network_daily_use_planned": round(daily_total, 1),
        "network_days_on_hand": doh,
        "tier": _tier(doh),
        "coverage_by_priority": {g: round(f, 3) for g, f in fracs.items()},
        "unmet_by_priority": unmet,
        "allocations": alloc_rows,
        "transfers": transfers,
        "retention_buffer_units": {s: round(v, 1) for s, v in retain.items()},
        "supply_used": round(sum(a["allocated"] for a in alloc_rows), 1),
        "supply_available": round(total_supply, 1),
        "escalations": escalate,
        "assumptions": {
            "retention_buffer_days": retention_buffer_days,
            "excluded_wards": sorted(excluded),
            "priority_overrides": priority_overrides,
            "demand_overrides": demand_overrides,
            "orders_counted": "confirmed orders arriving within the horizon" if include_confirmed_orders else "none",
        },
    }


@tool(
    "allocation_optimizer",
    "Plan how to allocate a scarce product across the three sites and their wards for a planning horizon, following "
    "network policy KHN-PHA-022 (P1 before P2 before P3, proportional sharing within a group, inter-site transfers with "
    "retention buffers). Returns per-ward allocations, transfers, unmet demand and the shortage tier. Use demand_overrides "
    "for wards whose use changes (e.g. after a substitution moves patients to an alternative, or census rises) and "
    "excluded_wards for uses that are suspended.",
    {
        "type": "object",
        "properties": {
            "product_id": {"type": "string"},
            "horizon_days": {"type": "number", "description": "Default: days to the next confirmed delivery, else 14"},
            "include_confirmed_orders": {"type": "boolean"},
            "priority_overrides": {"type": "object", "additionalProperties": {"type": "string", "enum": ["P1", "P2", "P3"]}},
            "demand_overrides": {"type": "object", "additionalProperties": {"type": "number"}, "description": "ward_id -> units/day"},
            "excluded_wards": {"type": "array", "items": {"type": "string"}},
            "retention_buffer_days": {"type": "number"},
        },
        "required": ["product_id"],
    },
)
def allocation_optimizer(ctx: ToolContext, product_id: str, **kwargs) -> dict:
    ctx.check_fault("inventory")
    return plan_allocation(product_id, **kwargs)
