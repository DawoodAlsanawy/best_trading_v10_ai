#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import re

TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7.py"

with open(TARGET, "r", encoding="utf-8") as f:
    lines = f.readlines()

def show_block(title, start_pat, count=30):
    print("\n" + "=" * 72)
    print(f"SECTION: {title}")
    print("=" * 72)
    for i, line in enumerate(lines):
        if re.search(start_pat, line):
            print(f"--- match at L{i+1} ---")
            for j in range(i, min(len(lines), i + count)):
                print(f"L{j+1:04d}: {lines[j]}", end="")
            print()

# 1. All INITIAL_CAPITAL occurrences with +/-2 context lines
print("=" * 72)
print("ALL OCCURRENCES OF INITIAL_CAPITAL")
print("=" * 72)
for i, line in enumerate(lines):
    if "INITIAL_CAPITAL" in line:
        lo = max(0, i - 2)
        hi = min(len(lines), i + 3)
        print(f"--- L{i+1} ---")
        for j in range(lo, hi):
            print(f"L{j+1:04d}: {lines[j]}", end="")

# 2. Functions needed for --capital patch & po-wait-s patch
show_block("compute_dynamic_leverage", r"^def compute_dynamic_leverage\(", 35)
show_block("_lv_load_peak & _lv_save_peak", r"^def _lv_load_peak\(", 40)
show_block("_run_preflight_check", r"^def _run_preflight_check\(", 35)
show_block("run_live startup cap", r"last_scan_time\s*=\s*time\.time\(\)", 15)
show_block("main() --capital", r"args\.capital", 6)
show_block("main() banner", r"رأس المال", 5)
show_block("load_pending_orders", r"^def load_pending_orders\(", 40)
show_block("monitor_pending_orders", r"^def monitor_pending_orders\(", 30)
show_block("_lv_monitor_pending_orders", r"^def _lv_monitor_pending_orders\(", 15)
show_block("_lv_pending_drop_stale", r"^def _lv_pending_drop_stale\(", 25)
show_block("run_live pre-discovery (_process_deferred_signals)", r"_process_deferred_signals\(", 25)
