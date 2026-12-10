#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""inspect_patch_anchor.py — Diagnoses anchor mismatches for patch_exhaustion_entry_v5.py"""

import argparse
import os
import re
import sys

import patch_exhaustion_entry_v5 as v5


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="trading_published_pro_1h_fixed_LV_v4.py")
    args = ap.parse_args()

    path = os.path.abspath(args.file)
    if not os.path.exists(path):
        print(f"[ERROR] File not found: {path}")
        return 1

    with open(path, "r", encoding="utf-8") as f:
        src = f.read()

    print(f"Target file: {path} ({len(src):,} chars)")
    markers = re.findall(r"^# ═══ \[.*?\] ═══$", src, flags=re.MULTILINE)
    print("Header markers:", markers)
    print("-" * 72)

    for i, (name, old, new, exp) in enumerate(v5.build_patches()):
        cnt_old = src.count(old)
        cnt_new = src.count(new)
        status = "OK" if cnt_old == exp else ("APPLIED" if cnt_new >= 1 and cnt_old == 0 else f"MISMATCH(found={cnt_old}, exp={exp})")
        print(f"  [{i:02d}] {status:24s} | {name}")

    print("-" * 72)
    idx = src.find("[SMART EXECUTION v2]")
    if idx != -1:
        snippet = src[max(0, idx - 120): idx + 550]
        print("Current code around [SMART EXECUTION v2]:\n")
        print(snippet)
    else:
        print("[SMART EXECUTION v2] not found; searching inside _rev_advance_filling:")
        idx2 = src.find("def _rev_advance_filling(")
        if idx2 != -1:
            print(src[idx2: idx2 + 1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
