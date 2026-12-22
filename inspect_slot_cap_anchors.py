#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import re

DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8.py"

p = argparse.ArgumentParser()
p.add_argument("--target", default=DEFAULT_TARGET)
args = p.parse_args()

with open(args.target, "r", encoding="utf-8") as f:
    lines = f.readlines()

def show_match(title, pat, before=2, after=25):
    print("\n" + "=" * 72)
    print(f"SECTION: {title}")
    print("=" * 72)
    found = False
    for i, ln in enumerate(lines):
        if re.search(pat, ln):
            found = True
            print(f"--- match at L{i+1} ---")
            lo = max(0, i - before)
            hi = min(len(lines), i + after)
            for j in range(lo, hi):
                print(f"L{j+1:05d}: {lines[j]}", end="")
            print()
    if not found:
        print("  (NO MATCH)")

show_match("Config MAX_CONCURRENT_ASSETS", r"MAX_CONCURRENT_ASSETS\s*:", before=3, after=10)
show_match("simulate_portfolio sizing & OpenPosition", r"max_notional\s*=\s*capital\s*\*\s*dynamic_leverage", before=3, after=55)
show_match("run_live Phase 2 / fallback max_notional", r"max_notional\s*=", before=2, after=28)
show_match("main() --leverage arg & wiring", r"--leverage|args\.leverage", before=2, after=6)
