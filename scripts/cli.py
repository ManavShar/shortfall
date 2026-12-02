"""Run one case from the terminal and print the agent trace.

Usage:
  python scripts/cli.py "Cisplatin vials are short ..."          (auto-approves every gate)
  python scripts/cli.py --scenario S3_allergy_change              (scripted scenario from eval/scenarios.yaml)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "eval"))

from app.graph import build as B  # noqa: E402
from app import config  # noqa: E402,F401
from app.graph.runner import CaseManager  # noqa: E402
from harness import run_scenario  # noqa: E402


def printer(ev: dict) -> None:
    k, a = ev["kind"], ev["agent"]
    if k == "tool_call":
        print(f"    {a:>14} -> {ev['tool']}({json.dumps(ev.get('args'))[:150]})")
    elif k == "tool_result":
        status = "ok" if ev.get("ok") else f"FAILED: {ev.get('error')}"
        print(f"    {a:>14} <- {ev['tool']} {status} ({ev.get('latency_ms')} ms)")
    elif k in ("plan",):
        print(f"  PLAN: {ev['text']}")
        for t in ev.get("plan", []):
            mark = "*" if t["id"] in ev.get("changed", []) else " "
            print(f"     {mark} {t['id']:<22} {t['status']:<10} <- {', '.join(t['depends_on'])}")
    elif k in ("agent_start", "agent_end", "route", "decision", "veto", "change", "human", "refusal", "done", "error", "verification", "gate", "note"):
        print(f"  {k.upper():<12} {a}: {ev.get('text', '')[:220]}")
    elif k == "submit":
        print(f"    {a:>14} submitted: {json.dumps(ev.get('output'))[:300]}")
    elif k == "thought":
        print(f"    {a:>14} thinks: {ev['text'][:200]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("request", nargs="?")
    ap.add_argument("--scenario")
    args = ap.parse_args()
    mgr = CaseManager()
    if args.scenario:
        scen = next(s for s in yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8")) if s["id"] == args.scenario)
    else:
        scen = {"id": "cli", "request": args.request}
    orig = mgr._emit

    def emit(cid, ev):
        orig(cid, ev)
        try:
            printer(ev)
        except Exception as exc:  # printing must never break a case
            print("  (could not print event:", exc, ")")

    mgr._emit = emit
    res = run_scenario(mgr, scen)
    v = res["view"]
    print("\nSTATUS:", v.get("status"), "| gates:", res["gates"], "|", res["seconds"], "s")
    print("SUMMARY:", v.get("final_summary"))
    for c in v.get("candidates", []):
        print(f"  - {c['drug']}: {c['status']}  {c.get('veto_reason') or ''}"[:200])


if __name__ == "__main__":
    main()
