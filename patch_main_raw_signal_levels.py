#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_main_raw_signal_levels.py
───────────────────────────────
Applies unclipped SL (MAX_SL_FRAC=1e9, SL_WIDEN_MULT=1.0) and raw physics
geodesic TP (compute_geodesic_target) to the main QTT v6.1 bot across
both Backtest and Live, while keeping LiqCap safely anchored to actual SL.
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [MAIN-RAW-SIGNAL-LEVELS-APPLIED] ═══"


def _apply_step(
    src: str,
    name: str,
    old: str,
    new: str,
    expected_count: int = 1,
    optional_if_missing: bool = False,
) -> Tuple[str, str]:
    if new in src and old not in src:
        return src, f"SKIP (already applied): {name}"
    cnt = src.count(old)
    if cnt == 0 and optional_if_missing:
        return src, f"SKIP (not needed / already updated): {name}"
    if cnt != expected_count:
        raise RuntimeError(
            f"[ABORT] Anchor mismatch for '{name}': "
            f"expected {expected_count} occurrence(s), found {cnt}."
        )
    return src.replace(old, new, expected_count), f"OK: {name}"


def build_patches() -> List[Tuple[str, str, str, int, bool]]:
    return [
        # 0. Header marker
        (
            "Add MAIN-RAW-SIGNAL-LEVELS header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
            False,
        ),
        # 1A. Config defaults (if MAX_SL_FRAC still unannotated)
        (
            "Config raw SL/TP defaults (unannotated MAX_SL_FRAC)",
            "    SL_WIDEN_MULT: float = 1.5\n"
            "    MAX_SL_FRAC = 1.0",
            "    SL_WIDEN_MULT: float = 1.0\n"
            "    MAX_SL_FRAC: float = 1e9\n"
            "    USE_GEODESIC_TARGET: bool = True",
            1,
            True,
        ),
        # 1B. Config defaults (if MAX_SL_FRAC already annotated by V2)
        (
            "Config raw SL/TP defaults (annotated MAX_SL_FRAC)",
            "    SL_WIDEN_MULT: float = 1.5\n"
            "    MAX_SL_FRAC: float = 1.0",
            "    SL_WIDEN_MULT: float = 1.0\n"
            "    MAX_SL_FRAC: float = 1e9\n"
            "    USE_GEODESIC_TARGET: bool = True",
            1,
            True,
        ),
        # 2. build_signals: use compute_geodesic_target when USE_GEODESIC_TARGET=True
        (
            "build_signals raw geodesic target",
            "            # حساب الوقف والهدف بناءً على سعر النفق (Limit Entry)\n"
            "            sl_dist = compute_geodesic_stop(tunnel_entry_p, ad, fi, CFG)\n"
            "            sl = tunnel_entry_p - sl_dist if action == \"BUY\" else tunnel_entry_p + sl_dist\n"
            "            _tp_mult = float(getattr(CFG, 'TP_MULT', 1.5))\n"
            "            tp1 = tunnel_entry_p + (sl_dist * _tp_mult) if action == \"BUY\" else tunnel_entry_p - (sl_dist * _tp_mult)",
            "            # حساب الوقف والهدف الفيزيائي الأصلي بناءً على سعر النفق\n"
            "            sl_dist = compute_geodesic_stop(tunnel_entry_p, ad, fi, CFG)\n"
            "            sl = tunnel_entry_p - sl_dist if action == \"BUY\" else tunnel_entry_p + sl_dist\n"
            "            if getattr(CFG, 'USE_GEODESIC_TARGET', True):\n"
            "                _geo_tp = compute_geodesic_target(\n"
            "                    tunnel_entry_p, ad.geodesic_accel[fi], ad.friction[fi], ad.delta_gap[fi], CFG\n"
            "                )\n"
            "                if _geo_tp > 0 and np.isfinite(_geo_tp):\n"
            "                    tp1 = (tunnel_entry_p + _geo_tp) if action == \"BUY\" else max(1e-9, tunnel_entry_p - _geo_tp)\n"
            "                else:\n"
            "                    _tp_mult = float(getattr(CFG, 'TP_MULT', 1.5))\n"
            "                    tp1 = (tunnel_entry_p + sl_dist * _tp_mult) if action == \"BUY\" else max(1e-9, tunnel_entry_p - sl_dist * _tp_mult)\n"
            "            else:\n"
            "                _tp_mult = float(getattr(CFG, 'TP_MULT', 1.5))\n"
            "                tp1 = (tunnel_entry_p + sl_dist * _tp_mult) if action == \"BUY\" else max(1e-9, tunnel_entry_p - sl_dist * _tp_mult)",
            1,
            False,
        ),
        # 3. _recompute_entry_geometry_at_market: use compute_geodesic_target when USE_GEODESIC_TARGET=True
        (
            "_recompute_entry_geometry_at_market raw geodesic target",
            "        if sig.action == \"BUY\":\n"
            "            sl_new = S_new - sl_dist_new\n"
            "            tp_new = S_new + (sl_dist_new * 2.0)\n"
            "        else:\n"
            "            sl_new = S_new + sl_dist_new\n"
            "            tp_new = S_new - (sl_dist_new * 2.0)",
            "        if sig.action == \"BUY\":\n"
            "            sl_new = S_new - sl_dist_new\n"
            "        else:\n"
            "            sl_new = S_new + sl_dist_new\n"
            "        if getattr(cfg, 'USE_GEODESIC_TARGET', True):\n"
            "            _geo_tp2 = compute_geodesic_target(\n"
            "                S_new, ad.geodesic_accel[entry_fi], ad.friction[entry_fi], ad.delta_gap[entry_fi], cfg\n"
            "            )\n"
            "            if _geo_tp2 > 0 and np.isfinite(_geo_tp2):\n"
            "                tp_new = (S_new + _geo_tp2) if sig.action == \"BUY\" else max(1e-9, S_new - _geo_tp2)\n"
            "            else:\n"
            "                tp_new = (S_new + sl_dist_new * 2.0) if sig.action == \"BUY\" else max(1e-9, S_new - sl_dist_new * 2.0)\n"
            "        else:\n"
            "            _tp_m2 = float(getattr(cfg, 'TP_MULT', 2.0))\n"
            "            tp_new = (S_new + sl_dist_new * _tp_m2) if sig.action == \"BUY\" else max(1e-9, S_new - sl_dist_new * _tp_m2)",
            1,
            False,
        ),
        # 4. Ensure LiqCap uses actual SL fraction (safe when MAX_SL_FRAC=1e9)
        (
            "compute_adaptive_leverage use actual SL fraction for LiqCap",
            "    try:\n"
            "        _mmr = _get_mmr_for_symbol(exchange, symbol) if exchange else 0.02\n"
            "        _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(cfg, \"SL_WIDEN_MULT\", 1.0))\n"
            "        L_liq = int(compute_max_leverage_by_liq(\n"
            "            sl_frac_max=_sl_frac_max,\n"
            "            mmr=_mmr,\n"
            "            safety_mult=float(getattr(cfg, \"LIQ_SAFETY_MULT\", 1.5)),\n"
            "            symbol=symbol,\n"
            "        ))\n"
            "    except Exception:\n"
            "        L_liq = int(cfg.LEVERAGE_MAX)",
            "    try:\n"
            "        _mmr = _get_mmr_for_symbol(exchange, symbol) if exchange else 0.02\n"
            "        _sig_px = float(getattr(sig, 'price', 0.0) or 0.0) if sig is not None else 0.0\n"
            "        _sig_sl = float(getattr(sig, 'sl', 0.0) or 0.0) if sig is not None else 0.0\n"
            "        if _sig_px > 0 and _sig_sl > 0:\n"
            "            _sl_frac_max = abs(_sig_px - _sig_sl) / _sig_px\n"
            "        else:\n"
            "            _dyn_sf = float(getattr(sig, 'dyn_sl_factor', 0.0) or 0.0) if sig is not None else 0.0\n"
            "            _sl_frac_max = _dyn_sf if _dyn_sf > 0 else 0.02\n"
            "        L_liq = int(compute_max_leverage_by_liq(\n"
            "            sl_frac_max=_sl_frac_max,\n"
            "            mmr=_mmr,\n"
            "            safety_mult=float(getattr(cfg, \"LIQ_SAFETY_MULT\", 1.5)),\n"
            "            symbol=symbol,\n"
            "        ))\n"
            "    except Exception:\n"
            "        L_liq = int(cfg.LEVERAGE_MAX)",
            1,
            True,
        ),
        (
            "simulate_portfolio use actual SL fraction for LiqCap",
            "        if _sim_live and getattr(CFG, 'LIQ_ENABLED', True):\n"
            "            _mmr = float(CFG.LIQ_FALLBACK_MMR)\n"
            "            _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
            "            _lev_by_liq = compute_max_leverage_by_liq(",
            "        if _sim_live and getattr(CFG, 'LIQ_ENABLED', True):\n"
            "            _mmr = float(CFG.LIQ_FALLBACK_MMR)\n"
            "            _sl_frac_max = delta / max(opt_px, 1e-12)\n"
            "            _lev_by_liq = compute_max_leverage_by_liq(",
            1,
            True,
        ),
        (
            "run_live use actual SL fraction for LiqCap",
            "                        # Keep this in sync with SL_WIDEN_MULT so LevCap\n"
            "                        # accounts for the wider actual SL.\n"
            "                        _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(\n"
            "                            getattr(CFG, 'SL_WIDEN_MULT', 1.0)\n"
            "                        )",
            "                        _sl_frac_max = delta / max(float(lmt), 1e-12)",
            1,
            True,
        ),
        (
            "_lad_sl_tp remove 0.015 clipping",
            "    mx = 0.015 * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))",
            "    mx = float(getattr(CFG, \"MAX_SL_FRAC\", 1e9)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))",
            1,
            True,
        ),
        # 5. CLI flag --use-tp-mult & wiring in main()
        (
            "Add --use-tp-mult CLI flag in main()",
            "    p.add_argument(\"--tp-mult\", type=float, default=None,\n"
            "                   help=\"Override TP_MULT\")",
            "    p.add_argument(\"--tp-mult\", type=float, default=None,\n"
            "                   help=\"Override TP_MULT (disables raw geodesic target)\")\n"
            "    p.add_argument(\"--use-tp-mult\", action=\"store_true\",\n"
            "                   help=\"Use fixed TP_MULT instead of raw compute_geodesic_target\")",
            1,
            False,
        ),
        (
            "Wire --use-tp-mult & --tp-mult in main()",
            "    if getattr(args, \"tp_mult\", None) is not None:\n"
            "        CFG.TP_MULT = float(args.tp_mult)\n"
            "        log.info(f\"[Ablation] TP_MULT = {CFG.TP_MULT}\")",
            "    if getattr(args, \"use_tp_mult\", False):\n"
            "        CFG.USE_GEODESIC_TARGET = False\n"
            "    if getattr(args, \"tp_mult\", None) is not None:\n"
            "        CFG.TP_MULT = float(args.tp_mult)\n"
            "        CFG.USE_GEODESIC_TARGET = False\n"
            "        log.info(f\"[Ablation] TP_MULT = {CFG.TP_MULT} (raw geodesic target disabled)\")\n"
            "    log.info(f\"[RawLevels] MAX_SL_FRAC={CFG.MAX_SL_FRAC} SL_WIDEN_MULT={CFG.SL_WIDEN_MULT} USE_GEODESIC_TARGET={CFG.USE_GEODESIC_TARGET}\")",
            2,
            False,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch main QTT bot to preserve unclipped raw SL & geodesic TP."
    )
    parser.add_argument(
        "--file",
        default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_5_1h.py",
        help="Path to the main bot Python file",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    target = os.path.abspath(args.file)
    if not os.path.exists(target):
        print(f"[ERROR] File not found: {target}", file=sys.stderr)
        return 1

    with open(target, "r", encoding="utf-8") as f:
        original_src = f.read()

    if PATCH_MARKER in original_src:
        print(f"[INFO] {PATCH_MARKER} already present in {target}. Verifying steps...")

    patched_src = original_src
    for name, old, new, count, opt in build_patches():
        patched_src, msg = _apply_step(patched_src, name, old, new, count, opt)
        print(" ", msg)

    if args.dry_run:
        print("\n[DRY-RUN] Validation succeeded.")
        return 0
    if patched_src == original_src:
        print("\n[INFO] Nothing to update; file is already up to date.")
        return 0

    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target}.{ts}.bak"
    shutil.copy2(target, backup_path)
    print(f"\n[BACKUP] Saved to {backup_path}")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(patched_src)
        py_compile.compile(target, doraise=True)
        print(f"[SUCCESS] Patched and syntax-verified: {target}")
        return 0
    except Exception as exc:
        shutil.copy2(backup_path, target)
        print(f"[ERROR] Verification failed ({exc}). Restored backup.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
