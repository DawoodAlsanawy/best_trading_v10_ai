#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import re

DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_9.py"

p = argparse.ArgumentParser()
p.add_argument("--target", default=DEFAULT_TARGET)
args = p.parse_args()

with open(args.target, "r", encoding="utf-8") as f:
    lines = f.readlines()

def show_block(title, pat, before=1, after=45):
    print("\n" + "=" * 72)
    print(f"SECTION: {title}")
    print("=" * 72)
    for i, ln in enumerate(lines):
        if re.search(pat, ln):
            print(f"--- match at L{i+1} ---")
            for j in range(max(0, i - before), min(len(lines), i + after)):
                print(f"L{j+1:05d}: {lines[j]}", end="")
            print()

show_block("Config SLICER_ORDER_RATE", r"SLICER_ORDER_RATE_MAX_PER_10S", before=1, after=8)
show_block("_sweep_pending_once", r"^def _sweep_pending_once\(", before=0, after=18)
show_block("monitor_pending_orders loop", r"for sym in list\(_PENDING_ORDERS\.keys\(\)\):", before=1, after=18)
show_block("place_pending_entry def & slicer", r"^def place_pending_entry\(|def _is_favorable_cross\(", before=0, after=48)
show_block("_execute_sliced_limit_entry", r"^def _execute_sliced_limit_entry\(", before=0, after=115)
show_block("_sweep_sliced_pending_once & _cancel", r"def _cancel_sliced_pending\(", before=22, after=12)
show_block("main() --maker-clamp-bps", r"--maker-clamp-bps|args, \"maker_clamp_bps\"", before=1, after=5)
