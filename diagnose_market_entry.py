#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diagnose — find the actual state of place_pending_entry's GTX block
"""

import re
import sys
from pathlib import Path

TARGET = "trading_published_pro_1h_fixed_LV_v5.py"


def load_lines(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.readlines()


def find_function_bounds(lines, func_name):
    """Find the line range of a function definition."""
    pattern = re.compile(rf"^\s*def\s+{re.escape(func_name)}\s*\(")
    for i, line in enumerate(lines):
        if pattern.search(line):
            start = i
            base_indent = len(line) - len(line.lstrip())
            # Function ends when we hit a line with same indent (non-comment, non-empty)
            # or a line with less indent
            for j in range(i + 1, len(lines)):
                l = lines[j]
                if not l.strip():
                    continue
                if l.lstrip().startswith("#"):
                    continue
                curr_indent = len(l) - len(l.lstrip())
                if curr_indent <= base_indent:
                    return start, j
            return start, len(lines)
    return None, None


def print_range(lines, start, end, label="", max_lines=200):
    print(f"\n{'─' * 78}")
    print(f"  {label}")
    print(f"  lines {start + 1} to {end} ({end - start} lines)")
    print(f"{'─' * 78}")
    n = 0
    for i in range(start, min(end, start + max_lines)):
        num = i + 1
        print(f"  {num:>6}: {lines[i].rstrip()}")
        n += 1
    if n >= max_lines:
        print(f"  ... (truncated at {max_lines} lines) ...")


def find_all(lines, pattern, max_hits=20):
    rx = re.compile(pattern)
    hits = []
    for i, line in enumerate(lines):
        if rx.search(line):
            hits.append(i)
            if len(hits) >= max_hits:
                break
    return hits


def main():
    p = Path(TARGET)
    if not p.exists():
        print(f"ERROR: {TARGET} not found in {Path.cwd()}")
        print(f"Current directory: {Path.cwd()}")
        print(f"\nFiles matching pattern in cwd:")
        for f in Path.cwd().glob("trading_published_pro*.py"):
            print(f"  {f.name}")
        return 1

    lines = load_lines(p)
    print(f"\n{'═' * 78}")
    print(f"  FILE : {TARGET}")
    print(f"  LINES: {len(lines):,}")
    print(f"  CWD  : {Path.cwd()}")
    print(f"{'═' * 78}")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 1 — place_pending_entry function location
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 1: place_pending_entry function")
    print(f"{'═' * 78}")

    start, end = find_function_bounds(lines, "place_pending_entry")
    if start is None:
        print(f"  ❌ place_pending_entry NOT FOUND")
        return 1

    print(f"  ✓ Found at lines {start + 1} to {end}")
    print(f"  Length: {end - start} lines")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 2 — Search for GTX / create_order / exec_mode / وضع الأمر
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 2: Key markers inside place_pending_entry")
    print(f"{'═' * 78}")

    inner = lines[start:end]

    markers = {
        "GTX":           r"['\"]GTX['\"]",
        "create_order":  r"create_order\s*\(",
        "_exec_mode":    r"_exec_mode",
        "marketable":    r"marketable",
        "MARKET ENTRY":  r"MARKET[\s-]*ENTRY",
        "ROE":           r"ROE|roe",
        "وضع الأمر":     r"وضع الأمر",
        "timeInForce":   r"timeInForce",
        "ENTRY_MARKET":  r"ENTRY_MARKET",
    }

    for label, pat in markers.items():
        hits = find_all(inner, pat, max_hits=10)
        if hits:
            print(f"\n  [{label}] found {len(hits)} time(s):")
            for h in hits:
                abs_line = start + h + 1
                print(f"    line {abs_line}: {inner[h].rstrip()}")
        else:
            print(f"  [{label}] — not found")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 3 — Context around each create_order in the function
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 3: Context around create_order calls")
    print(f"{'═' * 78}")

    create_hits = find_all(inner, r"create_order\s*\(", max_hits=10)
    if not create_hits:
        print(f"  ❌ No create_order calls found in function")
    else:
        for idx, h in enumerate(create_hits, 1):
            abs_idx = start + h
            print(f"\n  ── create_order #{idx} at line {abs_idx + 1} ──")
            ctx_start = max(0, abs_idx - 8)
            ctx_end = min(len(lines), abs_idx + 12)
            for i in range(ctx_start, ctx_end):
                marker = ">>>" if i == abs_idx else "   "
                num = i + 1
                print(f"  {marker} {num:>6}: {lines[i].rstrip()}")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 4 — End of place_pending_entry (where rec is built + return)
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 4: End of place_pending_entry (rec construction + return)")
    print(f"{'═' * 78}")

    # find 'rec = {' inside function
    rec_hits = find_all(inner, r"rec\s*=\s*\{", max_hits=5)
    if rec_hits:
        for h in rec_hits[:1]:  # only first
            abs_idx = start + h
            print(f"\n  ── rec = {{ at line {abs_idx + 1} ──")
            ctx_end = min(len(lines), abs_idx + 60)
            for i in range(abs_idx, ctx_end):
                num = i + 1
                print(f"  {num:>6}: {lines[i].rstrip()}")
    else:
        print(f"  ❌ No 'rec = {{' found")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 5 — _exec_mode determination (before GTX)
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 5: _exec_mode assignment (the logic that decides GTX)")
    print(f"{'═' * 78}")

    exec_hits = find_all(inner, r"_exec_mode\s*=", max_hits=10)
    if exec_hits:
        for h in exec_hits:
            abs_idx = start + h
            print(f"\n  ── _exec_mode = at line {abs_idx + 1} ──")
            ctx_start = max(0, abs_idx - 3)
            ctx_end = min(len(lines), abs_idx + 10)
            for i in range(ctx_start, ctx_end):
                marker = ">>>" if i == abs_idx else "   "
                num = i + 1
                print(f"  {marker} {num:>6}: {lines[i].rstrip()}")
    else:
        print(f"  ❌ No _exec_mode assignment found")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 6 — Search for any previous patched markers in file
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 6: Existing patch markers in the file")
    print(f"{'═' * 78}")

    marker_patterns = [
        r"RESTORE-PHYSICS-APPLIED",
        r"ROE-LIKE-ENTRY-APPLIED",
        r"GTX-RETRY-APPLIED",
        r"SUBBAR-REJECTION-FILTER-APPLIED",
        r"MARKET-ENTRY-APPLIED",
        r"RASE-REMAINING-IMPROVEMENTS-APPLIED",
        r"DOTENV-APPLIED",
        r"REV-SUBBAR-ENTRY-APPLIED",
    ]

    for pat in marker_patterns:
        hits = find_all(lines, pat, max_hits=3)
        if hits:
            print(f"  ✓ {pat} at lines: {[h + 1 for h in hits]}")
        else:
            print(f"  ✗ {pat}")

    # ═══════════════════════════════════════════════════════════════
    # SECTION 7 — Compare the current GTX block with the patch's old anchor
    # ═══════════════════════════════════════════════════════════════
    print(f"\n{'═' * 78}")
    print(f"  SECTION 7: Expected P02 anchor vs actual")
    print(f"{'═' * 78}")

    expected_anchor = (
        "    # ══ وضع الأمر النهائي ══\n"
        "    if _exec_mode == \"gtx\":\n"
        "        try:\n"
        "            o = exchange.create_order(\n"
        "                sym, 'limit', side, qty, target,\n"
        "                params={'timeInForce': 'GTX'}\n"
        "            )\n"
        "        except Exception as e:\n"
        "            log.debug(f\"[Pending] {sym} GTX rejected @ {target:.6f}: {e}\")\n"
        "            return None\n"
    )

    # Search entire file for the exact anchor
    full_text = "".join(lines)
    if full_text.count(expected_anchor) == 1:
        print(f"  ✓ Anchor FOUND once in file")
    elif full_text.count(expected_anchor) > 1:
        print(f"  ⚠️  Anchor appears {full_text.count(expected_anchor)} times")
    else:
        print(f"  ❌ Anchor NOT FOUND — explaining why P02 fails")

        # Try to find the closest match
        print(f"\n  Trying partial matches:")

        partial_patterns = [
            ("# ══ وضع الأمر النهائي ══", r"#.*وضع الأمر النهائي"),
            ("if _exec_mode == \"gtx\":", r"if\s+_exec_mode\s*==\s*['\"]gtx['\"]"),
            ("[Pending] GTX rejected", r"\[Pending\].*GTX.*rejected"),
            ("timeInForce: GTX", r"timeInForce.*GTX"),
        ]

        for label, pat in partial_patterns:
            hits = find_all(lines, pat, max_hits=5)
            if hits:
                print(f"\n    ✓ '{label}' found at lines: {[h + 1 for h in hits]}")
                # print the line
                for h in hits[:2]:
                    print(f"      line {h + 1}: {lines[h].rstrip()}")
            else:
                print(f"\n    ✗ '{label}' NOT found")

    print(f"\n{'═' * 78}")
    print(f"  📋 انسخ المخرجات كاملة وأرسلها")
    print(f"{'═' * 78}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n  Interrupted.\n")
        sys.exit(130)
    except Exception as e:
        print(f"\n\n  FATAL: {type(e).__name__}: {e}\n")
        import traceback
        traceback.print_exc()
        sys.exit(1)
