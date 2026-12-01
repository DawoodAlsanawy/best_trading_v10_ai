#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only diagnostic inspector for `trading_2_published_pro_1h_v1_Emarket_v2.py`.
Extracts exact line-numbered slices of Config, imports, patches, entry/exit
hooks, Micro-Physics & Guardian wiring, and CLI overrides (without secrets).

Usage:
  python inspect_bot_code.py
  python inspect_bot_code.py --target trading_2_published_pro_1h_v1_Emarket_v2.py > audit_dump.txt
"""

import argparse
import json
import os
import py_compile
import re
import sys


def _extract_def(lines, func_name, max_lines=160):
    pat = re.compile(rf"^def {re.escape(func_name)}\(")
    for i, ln in enumerate(lines):
        if pat.match(ln):
            out = []
            for j in range(i, min(len(lines), i + max_lines)):
                if j > i and (lines[j].startswith("def ") or lines[j].startswith("class ") or lines[j].startswith("# ════")):
                    if not lines[j].startswith("# ════") or j - i > 15:
                        break
                out.append(f"{j+1:5d}: {lines[j].rstrip()}")
            return "\n".join(out)
    return f"[NOT FOUND: def {func_name}]"


def _extract_snippet(lines, anchor, before=2, after=35):
    hits = [i for i, ln in enumerate(lines) if anchor in ln]
    if not hits:
        return f"[NOT FOUND: {anchor}]"
    parts = []
    for idx, i in enumerate(hits):
        lo = max(0, i - before)
        hi = min(len(lines), i + after)
        header = f"--- match #{idx+1} @ line {i+1} ---"
        body = "\n".join(f"{j+1:5d}: {lines[j].rstrip()}" for j in range(lo, hi))
        parts.append(f"{header}\n{body}")
    return "\n".join(parts)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--target", default="trading_2_published_pro_1h_v1_Emarket_v2.py")
    args = p.parse_args()

    fp = args.target
    if not os.path.exists(fp):
        print(f"[ERROR] File not found: {fp}", file=sys.stderr)
        sys.exit(1)

    with open(fp, "r", encoding="utf-8") as f:
        src = f.read()
    lines = src.splitlines(keepends=True)

    print("=" * 78)
    print(f"FILE: {fp}  |  Total lines: {len(lines)}")
    try:
        py_compile.compile(fp, doraise=True)
        print("SYNTAX CHECK: PASS")
    except Exception as e:
        print(f"SYNTAX CHECK: FAIL -> {e}")

    # Environment dependencies
    for mod in ("websocket", "numba", "ccxt", "sklearn", "pandas", "numpy"):
        try:
            m = __import__(mod)
            print(f"DEP {mod:10s}: OK (v={getattr(m, '__version__', '?')})")
        except Exception as e:
            print(f"DEP {mod:10s}: MISSING ({e})")

    # Markers
    print("\n=== [1] APPLIED MARKERS ===")
    for i, ln in enumerate(lines):
        if "APPLIED]" in ln or "[LIVE-PARITY-FIXES]" in ln:
            print(f"{i+1:5d}: {ln.rstrip()}")

    # Top imports
    print("\n=== [2] TOP IMPORTS (lines 1..60) ===")
    for i in range(min(60, len(lines))):
        if "import " in lines[i] or "threading" in lines[i] or "websocket" in lines[i]:
            print(f"{i+1:5d}: {lines[i].rstrip()}")

    # Config critical fields (masking any secrets)
    print("\n=== [3] CONFIG SETTINGS ===")
    cfg_keys = (
        "PO_", "PENDING_", "LIVE_", "MP_", "REENTRY_", "BREAKEVEN_",
        "PARTIAL_TP_", "TP_MULT", "MAX_SL_FRAC", "SL_WIDEN_MULT",
        "PROTECTIVE_", "TRAIL_", "MAX_CONCURRENT_ASSETS", "PORTFOLIO_HEAT_MAX",
        "UNIFIED_", "GAUGE_", "SELL_", "RULE_", "INITIAL_CAPITAL", "K_MIN", "K_MAX",
    )
    in_cfg = False
    for i, ln in enumerate(lines):
        if ln.startswith("class Config"):
            in_cfg = True
        elif in_cfg and ln.startswith("CFG = Config()"):
            break
        if in_cfg:
            s = ln.strip()
            if any(k in s for k in cfg_keys) and not any(sec in s.lower() for sec in ("api_key", "api_secret", "kill_switch_secret")):
                print(f"{i+1:5d}: {ln.rstrip()}")

    print("\n=== [4] place_pending_entry ===")
    print(_extract_def(lines, "place_pending_entry", max_lines=210))

    print("\n=== [5] _sweep_pending_once & _lv_sweep_pending_once ===")
    print(_extract_def(lines, "_sweep_pending_once", max_lines=45))
    print("-" * 40)
    print(_extract_def(lines, "_lv_sweep_pending_once", max_lines=50))

    print("\n=== [6] _lv_promote_pending_to_position ===")
    print(_extract_def(lines, "_lv_promote_pending_to_position", max_lines=35))

    print("\n=== [7] _is_tp_protective & _sync_protective_orders & _lv_ensure_protection ===")
    print(_extract_def(lines, "_is_tp_protective", max_lines=30))
    print("-" * 40)
    print(_extract_def(lines, "_sync_protective_orders", max_lines=40))
    print("-" * 40)
    print(_extract_def(lines, "_lv_ensure_protection", max_lines=55))

    print("\n=== [8] run_live HOOKS (Startup / C1 / BEEsc / Apex / Trailing / Exit / Entry Loop) ===")
    anchors = [
        ("Startup C1 & MicroWS", "open_pos_live = reconcile_state_machine", 1, 16),
        ("Start MicroWS", "_mp_ws_start(", 3, 8),
        ("FIX-C1/C3 Block", "[FIX-C1/C3] Post-restart", 1, 46),
        ("LivePrice + BEEsc Price", "_bar_post_entry = False", 18, 45),
        ("Apex & Topo-Div", "Physics-based exits", 1, 24),
        ("Trailing SL", "if not ex and getattr(CFG, 'TRAIL_ENABLED'", 1, 62),
        ("Exit Fallback", "_apex_fallback =", 2, 22),
        ("Always-On BEEsc Sig", "Always-On Signal Trigger", 1, 82),
        ("Signal Loop & MicroPhys Gate", "_ordered_sigs = sorted(", 4, 65),
    ]
    for title, anc, bf, af in anchors:
        print(f"\n--- {title} ---")
        print(_extract_snippet(lines, anc, before=bf, after=af))

    print("\n=== [9] _mp_pre_entry_gate & _mp_spawn_guardian (head) ===")
    print(_extract_def(lines, "_mp_pre_entry_gate", max_lines=60))
    print("-" * 40)
    print(_extract_def(lines, "_mp_spawn_guardian", max_lines=95))

    print("\n=== [10] STATE FILES ON DISK (summary only, no secrets) ===")
    for sf in (
        "pending_orders_testnet.json",
        "live_state_testnet.json",
        "live_consumed_signals_testnet.json",
        "symbol_meta_testnet.json",
    ):
        if os.path.exists(sf):
            try:
                with open(sf, "r", encoding="utf-8") as f:
                    d = json.load(f)
                keys = list(d.keys())[:15] if isinstance(d, dict) else []
                print(f"{sf}: exists | count={len(d)} | sample_keys={keys}")
            except Exception as e:
                print(f"{sf}: exists | read_err={e}")
        else:
            print(f"{sf}: NOT FOUND")


if __name__ == "__main__":
    main()
