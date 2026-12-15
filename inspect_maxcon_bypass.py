#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""inspect_maxcon_bypass.py — Pinpoints why --maxcon 1 allowed 38 concurrent trades."""

import re

BOT_FILE = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py"

with open(BOT_FILE, "r", encoding="utf-8") as f:
    lines = f.readlines()

print(f"Total lines: {len(lines)}")
print("=" * 74)
print("1) All occurrences of MAX_CONCURRENT_ASSETS / maxcon / BUDGET_ENABLED:")
print("=" * 74)
for idx, ln in enumerate(lines, 1):
    if any(k in ln for k in ("MAX_CONCURRENT_ASSETS", "args.maxcon", "\"--maxcon\"", "BUDGET_ENABLED", "PORTFOLIO_HEAT_MAX")):
        print(f"  L{idx:5d}: {ln.rstrip()}")

print("\n" + "=" * 74)
print("2) Body of simulate_portfolio around open_pos / maxcon / heat:")
print("=" * 74)
for idx, ln in enumerate(lines, 1):
    if "def simulate_portfolio(" in ln:
        start = idx
        break
else:
    start = 1

for idx in range(start, min(len(lines) + 1, start + 300)):
    ln = lines[idx - 1]
    if any(k in ln for k in ("to_close", "MAX_CONCURRENT_ASSETS", "too_corr", "compute_portfolio_risk_frac", "open_pos[sym] =")):
        for j in range(max(1, idx - 3), min(len(lines) + 1, idx + 6)):
            print(f"  L{j:5d}: {lines[j - 1].rstrip()}")
        print("  " + "-" * 40)
