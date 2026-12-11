#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_recommender_maxcon.py
───────────────────────────
Adds --maxcon to signal_recommender_bot.py so it ranks discovered signals
by (timestamp, score) and emits only the top N (or top 1) per candle.
"""

import argparse
import os
import py_compile
import shutil
import sys
import time


def _replace_once(src: str, name: str, old: str, new: str) -> str:
    if new in src and old not in src:
        print(f"  SKIP (already applied): {name}")
        return src
    if src.count(old) != 1:
        raise RuntimeError(f"[ABORT] Anchor mismatch for '{name}' (found {src.count(old)})")
    print(f"  OK: {name}")
    return src.replace(old, new, 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="signal_recommender_bot.py")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    target = os.path.abspath(args.file)
    if not os.path.exists(target):
        print(f"[ERROR] File not found: {target}", file=sys.stderr)
        return 1

    with open(target, "r", encoding="utf-8") as f:
        src = f.read()

    patched = src

    # 1. Add --maxcon CLI argument
    patched = _replace_once(
        patched,
        "Add --maxcon CLI option",
        '    ap.add_argument("--max-age-s", type=float, default=900.0,\n'
        '                    help="Max seconds after bar close to still publish a signal (default: 900s)")',
        '    ap.add_argument("--max-age-s", type=float, default=900.0,\n'
        '                    help="Max seconds after bar close to still publish a signal (default: 900s)")\n'
        '    ap.add_argument("--maxcon", type=int, default=0,\n'
        '                    help="Max top opportunities to publish per bar/cycle (0 = unlimited, 1 = best only)")',
    )

    # 2. Rank & cap signals by --maxcon before publishing cards
    patched = _replace_once(
        patched,
        "Rank candidates by score & enforce --maxcon",
        "                for sig in sigs:\n"
        "                    sym = str(sig.symbol)\n"
        "                    ad = assets.get(sym)\n"
        "                    if ad is None:\n"
        "                        continue\n"
        "                    ts_u = pd.Timestamp(sig.timestamp)\n"
        "                    if ts_u.tz is None:\n"
        "                        ts_u = ts_u.tz_localize(\"UTC\")\n"
        "                    key = f\"{sym}|{int(ts_u.timestamp())}|{sig.action}\"\n"
        "                    if key in seen:\n"
        "                        continue\n"
        "\n"
        "                    bar_close_ep = float(ts_u.timestamp()) + float(tf_sec)\n"
        "                    age_s = time.time() - bar_close_ep\n"
        "                    if age_s > float(args.max_age_s):\n"
        "                        seen[key] = time.time()\n"
        "                        continue",
        "                candidates = []\n"
        "                for sig in sigs:\n"
        "                    sym = str(sig.symbol)\n"
        "                    ad = assets.get(sym)\n"
        "                    if ad is None:\n"
        "                        continue\n"
        "                    ts_u = pd.Timestamp(sig.timestamp)\n"
        "                    if ts_u.tz is None:\n"
        "                        ts_u = ts_u.tz_localize(\"UTC\")\n"
        "                    key = f\"{sym}|{int(ts_u.timestamp())}|{sig.action}\"\n"
        "                    if key in seen:\n"
        "                        continue\n"
        "                    bar_close_ep = float(ts_u.timestamp()) + float(tf_sec)\n"
        "                    age_s = time.time() - bar_close_ep\n"
        "                    if age_s > float(args.max_age_s):\n"
        "                        seen[key] = time.time()\n"
        "                        continue\n"
        "                    candidates.append((int(ts_u.timestamp()), float(sig.score), sig, sym, ad, key))\n"
        "\n"
        "                candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)\n"
        "                if int(args.maxcon) > 0 and len(candidates) > int(args.maxcon):\n"
        "                    _total_c = len(candidates)\n"
        "                    for _, _, _, _, _, _sk_key in candidates[int(args.maxcon):]:\n"
        "                        seen[_sk_key] = time.time()\n"
        "                    _save_seen(args.seen_file, seen)\n"
        "                    candidates = candidates[:int(args.maxcon)]\n"
        "                    print(f\"[MaxCon] Selected top {len(candidates)}/{_total_c} opportunity(ies) by score.\")\n"
        "\n"
        "                for _, _, sig, sym, ad, key in candidates:",
    )

    if args.dry_run:
        print("[DRY-RUN] Validation succeeded.")
        return 0

    bak = f"{target}.{time.strftime('%Y%m%d_%H%M%S')}.bak"
    shutil.copy2(target, bak)
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(patched)
        py_compile.compile(target, doraise=True)
        print(f"[SUCCESS] Patched and syntax-verified: {target} (backup: {bak})")
        return 0
    except Exception as exc:
        shutil.copy2(bak, target)
        print(f"[ERROR] {exc} — restored backup.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
