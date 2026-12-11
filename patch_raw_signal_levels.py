#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_raw_signal_levels.py
──────────────────────────
Patches signal_recommender_bot.py to preserve raw, unclipped physics SL
(no MAX_SL_FRAC / SL_WIDEN_MULT clipping) and compute the original geodesic
TP via compute_geodesic_target (no forced TP_MULT widening).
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

    # 1. Remove forced defaults on --tp-mult / --sl-widen-mult / --partial-tp-r and add --use-tp-mult
    patched = _replace_once(
        patched,
        "Make tp-mult/sl-widen-mult/partial-tp-r optional & add --use-tp-mult",
        '    ap.add_argument("--tp-mult", type=float, default=7.0)\n'
        '    ap.add_argument("--sl-widen-mult", type=float, default=1.3)\n'
        '    ap.add_argument("--partial-tp-r", type=float, default=3.0)',
        '    ap.add_argument("--tp-mult", type=float, default=None)\n'
        '    ap.add_argument("--sl-widen-mult", type=float, default=None)\n'
        '    ap.add_argument("--partial-tp-r", type=float, default=None)\n'
        '    ap.add_argument("--use-tp-mult", action="store_true",\n'
        '                    help="Use CFG.TP_MULT instead of raw compute_geodesic_target")',
    )

    # 2. Disable SL clipping & apply raw physics config
    patched = _replace_once(
        patched,
        "Disable SL clipping & keep raw signal levels",
        "    cfg.TP_MULT = float(args.tp_mult)\n"
        "    cfg.SL_WIDEN_MULT = float(args.sl_widen_mult)\n"
        "    cfg.PARTIAL_TP_R = float(args.partial_tp_r)",
        "    cfg.MAX_SL_FRAC = 1e9\n"
        "    cfg.SL_WIDEN_MULT = float(args.sl_widen_mult) if args.sl_widen_mult is not None else 1.0\n"
        "    if args.tp_mult is not None:\n"
        "        cfg.TP_MULT = float(args.tp_mult)\n"
        "    if args.partial_tp_r is not None:\n"
        "        cfg.PARTIAL_TP_R = float(args.partial_tp_r)",
    )

    # 3. Replace TP with raw physics compute_geodesic_target (unless --use-tp-mult)
    patched = _replace_once(
        patched,
        "Use raw compute_geodesic_target & unclipped SL in recommendation card",
        "                    rec_counter += 1\n"
        "                    card, payload = _build_recommendation_card(\n"
        "                        bot, exchange, sig, ad, live_px, rec_counter, cfg.INITIAL_CAPITAL\n"
        "                    )",
        "                    if not args.use_tp_mult:\n"
        "                        try:\n"
        "                            _fi_r = int(getattr(sig, 'feat_idx', -1))\n"
        "                            if 0 <= _fi_r < len(ad.geodesic_accel):\n"
        "                                _tgt_move = float(bot.compute_geodesic_target(\n"
        "                                    float(sig.price), float(ad.geodesic_accel[_fi_r]),\n"
        "                                    float(ad.friction[_fi_r]), float(ad.delta_gap[_fi_r]), cfg,\n"
        "                                ))\n"
        "                                if _tgt_move > 0 and np.isfinite(_tgt_move):\n"
        "                                    sig.tp1 = (float(sig.price) + _tgt_move) if sig.action == 'BUY' else max(1e-9, float(sig.price) - _tgt_move)\n"
        "                        except Exception:\n"
        "                            pass\n"
        "                    rec_counter += 1\n"
        "                    card, payload = _build_recommendation_card(\n"
        "                        bot, exchange, sig, ad, live_px, rec_counter, cfg.INITIAL_CAPITAL\n"
        "                    )",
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
