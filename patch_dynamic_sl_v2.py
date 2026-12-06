#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_dynamic_sl_v2.py
──────────────────────
Patch script tailored for QTT v6.1 (PHASE3-SLICER-V1-APPLIED):
  1. Fixes `MAX_SL_FRAC` dataclass field annotation in `Config`.
  2. Adds `_dynamic_fallback_sl_frac(sigma_bar=None)` (replaces hardcoded 0.015).
  3. Fixes `compute_max_leverage_by_liq` to use worst-case `(1 + mmr)` so both
     BUY and SELL pass `LiqGate` consistently.
  4. Fixes `compute_adaptive_leverage`, `simulate_portfolio`, and `run_live`
     to pass actual SL fraction instead of `MAX_SL_FRAC = 1.0`.
  5. Fixes `_lad_sl_tp` clipping to use `CFG.MAX_SL_FRAC` instead of `0.015`.
  6. Upgrades all hardcoded `0.015` / `0.985` / `1.015` fallbacks (`_lv_adopt`,
     `reconcile_positions`, `reconcile_state_machine`, `_rev_advance_filling`,
     `_rev_finalize`, `_rev_marketable_px`, `_lad_sl_tp`,
     `_sweep_sliced_pending_once`) to dynamic TF/volatility-aware.
  7. Makes `STOP_LIMIT` buffer cap dynamic in both `_place_protective_orders`
     and `_place_split_protective_orders`.
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [DYNAMIC-SL-PARITY-PATCH-APPLIED] ═══"


def _apply_patch_step(
    src: str,
    name: str,
    old: str,
    new: str,
    expected_count: int = 1,
) -> Tuple[str, str]:
    if new in src and old not in src:
        return src, f"SKIP (already applied): {name}"

    cnt = src.count(old)
    if cnt != expected_count:
        raise RuntimeError(
            f"[ABORT] Anchor mismatch for '{name}': "
            f"expected {expected_count} occurrence(s), found {cnt}."
        )
    return src.replace(old, new, expected_count), f"OK: {name}"


def build_patches() -> List[Tuple[str, str, str, int]]:
    return [
        # 0. Header marker
        (
            "Add patch header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
        ),
        # 1. Config.MAX_SL_FRAC dataclass field annotation
        (
            "Config.MAX_SL_FRAC type annotation",
            "    SL_WIDEN_MULT: float = 1.5\n    MAX_SL_FRAC = 1.0",
            "    SL_WIDEN_MULT: float = 1.5\n    MAX_SL_FRAC: float = 1.0",
            1,
        ),
        # 2. Add _dynamic_fallback_sl_frac helper right after compute_geodesic_stop
        (
            "Add _dynamic_fallback_sl_frac helper",
            "    return float(sl_sigma * sigma_price)\n",
            "    return float(sl_sigma * sigma_price)\n\n\n"
            "def _dynamic_fallback_sl_frac(sigma_bar=None) -> float:\n"
            '    """Timeframe- and volatility-aware fallback SL fraction."""\n'
            "    if sigma_bar is not None:\n"
            "        try:\n"
            "            _sb = float(sigma_bar)\n"
            "            if np.isfinite(_sb) and _sb > 1e-6:\n"
            "                _kappa = float(getattr(CFG, 'SL_REF_KAPPA', 1.5))\n"
            "                _min_s = float(getattr(CFG, 'SL_MIN_SIGMA', 1.0))\n"
            "                _max_s = float(getattr(CFG, 'SL_MAX_SIGMA', 5.0))\n"
            "                return float(np.clip(_kappa * _sb, _min_s * _sb, _max_s * _sb))\n"
            "        except Exception:\n"
            "            pass\n"
            "    _tf_scale = max(float(getattr(CFG, 'TF_SCALE', 1.0)), 1e-6)\n"
            "    return float(0.015 / np.sqrt(_tf_scale))\n",
            1,
        ),
        # 3. compute_max_leverage_by_liq: worst-case (1 + m) for BUY/SELL parity
        (
            "compute_max_leverage_by_liq BUY/SELL parity",
            "    s = max(sl_frac_max * safety_mult, 1e-6)\n"
            "    m = max(float(mmr), 0.0)\n"
            "    denom = 1.0 - (1.0 - m) * (1.0 - s)\n"
            "    if denom <= 1e-9:\n"
            "        return 1\n"
            "    _raw = int(np.floor(1.0 / denom))",
            "    s = max(sl_frac_max * safety_mult, 1e-6)\n"
            "    m = max(float(mmr), 0.0)\n"
            "    denom = m + s * (1.0 + m)\n"
            "    if denom <= 1e-9:\n"
            "        return 1\n"
            "    _raw = int(np.floor(1.0 / denom))",
            1,
        ),
        # 4. compute_adaptive_leverage: use actual signal SL fraction
        (
            "compute_adaptive_leverage dynamic SL cap",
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
            "            _sl_frac_max = _dyn_sf if _dyn_sf > 0 else _dynamic_fallback_sl_frac()\n"
            "        _sl_cap = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(cfg, \"SL_WIDEN_MULT\", 1.0))\n"
            "        _sl_frac_max = min(float(_sl_frac_max), _sl_cap)\n"
            "        L_liq = int(compute_max_leverage_by_liq(\n"
            "            sl_frac_max=_sl_frac_max,\n"
            "            mmr=_mmr,\n"
            "            safety_mult=float(getattr(cfg, \"LIQ_SAFETY_MULT\", 1.5)),\n"
            "            symbol=symbol,\n"
            "        ))\n"
            "    except Exception:\n"
            "        L_liq = int(cfg.LEVERAGE_MAX)",
            1,
        ),
        # 5. simulate_portfolio: pass actual SL fraction to compute_max_leverage_by_liq
        (
            "simulate_portfolio dynamic SL for LiqCap",
            "        if _sim_live and getattr(CFG, 'LIQ_ENABLED', True):\n"
            "            _mmr = float(CFG.LIQ_FALLBACK_MMR)\n"
            "            _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
            "            _lev_by_liq = compute_max_leverage_by_liq(",
            "        if _sim_live and getattr(CFG, 'LIQ_ENABLED', True):\n"
            "            _mmr = float(CFG.LIQ_FALLBACK_MMR)\n"
            "            _sl_frac_max = delta / max(opt_px, 1e-12)\n"
            "            _lev_by_liq = compute_max_leverage_by_liq(",
            1,
        ),
        # 6. run_live: pass actual SL fraction to compute_max_leverage_by_liq
        (
            "run_live dynamic SL for LiqCap",
            "                        # Keep this in sync with SL_WIDEN_MULT so LevCap\n"
            "                        # accounts for the wider actual SL.\n"
            "                        _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(\n"
            "                            getattr(CFG, 'SL_WIDEN_MULT', 1.0)\n"
            "                        )",
            "                        _sl_frac_max = delta / max(float(lmt), 1e-12)",
            1,
        ),
        # 7. _place_protective_orders & _place_split_protective_orders: dynamic STOP_LIMIT buffer
        (
            "Protective orders dynamic STOP_LIMIT buffer (both single & split)",
            "        _sl_buf = min(0.015, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base",
            "        _sl_buf_cap = max(_dynamic_fallback_sl_frac(_sb_pos if _sb_pos > 0 else None), 1.5 * _sb_pos)\n"
            "        _sl_buf_cap = min(0.05, max(0.015, _sl_buf_cap))\n"
            "        _sl_buf = min(_sl_buf_cap, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base",
            2,
        ),
        # 8. reconcile_positions fallback SL/TP
        (
            "reconcile_positions dynamic fallback SL/TP",
            "                'sl': ex_pos['entry'] * (0.985 if ex_pos['action'] == 'BUY' else 1.015),\n"
            "                'tp1': ex_pos['entry'] * (1.03 if ex_pos['action'] == 'BUY' else 0.97),",
            "                'sl': ex_pos['entry'] * ((1.0 - _dynamic_fallback_sl_frac()) if ex_pos['action'] == 'BUY' else (1.0 + _dynamic_fallback_sl_frac())),\n"
            "                'tp1': ex_pos['entry'] * ((1.0 + _dynamic_fallback_sl_frac() * float(getattr(CFG, 'TP_MULT', 1.5))) if ex_pos['action'] == 'BUY' else (1.0 - _dynamic_fallback_sl_frac() * float(getattr(CFG, 'TP_MULT', 1.5)))),",
            1,
        ),
        # 9. reconcile_state_machine fallback SL/TP
        (
            "reconcile_state_machine dynamic fallback SL/TP",
            "                    'sl': ex['entry'] * (0.985 if ex['side'] == 'BUY' else 1.015),\n"
            "                    'tp1': ex['entry'] * (1.03 if ex['side'] == 'BUY' else 0.97),",
            "                    'sl': ex['entry'] * ((1.0 - _dynamic_fallback_sl_frac()) if ex['side'] == 'BUY' else (1.0 + _dynamic_fallback_sl_frac())),\n"
            "                    'tp1': ex['entry'] * ((1.0 + _dynamic_fallback_sl_frac() * float(getattr(CFG, 'TP_MULT', 1.5))) if ex['side'] == 'BUY' else (1.0 - _dynamic_fallback_sl_frac() * float(getattr(CFG, 'TP_MULT', 1.5)))),",
            1,
        ),
        # 10. _lv_adopt fallback SL
        (
            "_lv_adopt dynamic fallback SL",
            "    if sl_dist <= 0 or not np.isfinite(sl_dist):\n"
            "        sl_dist = entry * 0.015\n"
            "        tp_dist = sl_dist * tp_mult\n"
            "        src = 'fallback'",
            "    if sl_dist <= 0 or not np.isfinite(sl_dist):\n"
            "        sl_dist = entry * _dynamic_fallback_sl_frac()\n"
            "        tp_dist = sl_dist * tp_mult\n"
            "        src = 'fallback'",
            1,
        ),
        # 11. _rev_advance_filling fallback SL
        (
            "_rev_advance_filling dynamic fallback SL",
            "    orig_sl_dist = float(w.get(\"orig_sl_dist\", ref_px * 0.015))\n"
            "    max_slip_allowed = orig_sl_dist * 0.15 ",
            "    _fb_sl_r = ref_px * _dynamic_fallback_sl_frac(w.get(\"sigma_bar\"))\n"
            "    orig_sl_dist = float(w.get(\"orig_sl_dist\") or _fb_sl_r)\n"
            "    if orig_sl_dist <= 1e-12:\n"
            "        orig_sl_dist = _fb_sl_r\n"
            "    max_slip_allowed = orig_sl_dist * 0.15 ",
            1,
        ),
        # 12. _rev_finalize fallback SL
        (
            "_rev_finalize dynamic fallback SL",
            "    if orig_sl_dist <= 1e-12:\n"
            "        orig_sl_dist = entry_px * 0.015\n"
            "        orig_tp_dist = orig_sl_dist * float(getattr(CFG, \"TP_MULT\", 2.0))",
            "    if orig_sl_dist <= 1e-12:\n"
            "        orig_sl_dist = entry_px * _dynamic_fallback_sl_frac(w.get(\"sigma_bar\"))\n"
            "        orig_tp_dist = orig_sl_dist * float(getattr(CFG, \"TP_MULT\", 2.0))",
            1,
        ),
        # 13. _rev_marketable_px fallback SL
        (
            "_rev_marketable_px dynamic fallback SL",
            "    sl_d = float(w.get(\"orig_sl_dist\", ref_px * 0.015))",
            "    _fb_sl_m = ref_px * _dynamic_fallback_sl_frac(w.get(\"sigma_bar\"))\n"
            "    sl_d = float(w.get(\"orig_sl_dist\") or _fb_sl_m)\n"
            "    if sl_d <= 1e-12:\n"
            "        sl_d = _fb_sl_m",
            1,
        ),
        # 14. _lad_sl_tp fallback + MAX_SL_FRAC clipping
        (
            "_lad_sl_tp dynamic fallback + MAX_SL_FRAC clipping",
            "    if osd <= 1e-12:\n"
            "        osd = entry_px * 0.015\n"
            "        otd = osd * float(getattr(CFG, \"TP_MULT\", 2.0))\n"
            "    mx = 0.015 * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))",
            "    if osd <= 1e-12:\n"
            "        osd = entry_px * _dynamic_fallback_sl_frac(w.get(\"sigma_bar\"))\n"
            "        otd = osd * float(getattr(CFG, \"TP_MULT\", 2.0))\n"
            "    mx = float(getattr(CFG, \"MAX_SL_FRAC\", 0.015)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))",
            1,
        ),
        # 15. _sweep_sliced_pending_once interim protection fallback SL
        (
            "_sweep_sliced_pending_once dynamic interim SL",
            "            _sd_i = float(rec.get('orig_sl_dist') or _vwap_i * 0.015)",
            "            _ad_sw = rec.get('ad_ref')\n"
            "            _fi_sw = int(rec.get('entry_fi') or 0)\n"
            "            _sb_sw = (float(_ad_sw.E_therm[_fi_sw])\n"
            "                      if (_ad_sw is not None and 0 <= _fi_sw < len(_ad_sw.E_therm))\n"
            "                      else None)\n"
            "            _sd_i = float(rec.get('orig_sl_dist') or _vwap_i * _dynamic_fallback_sl_frac(_sb_sw))",
            1,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch QTT v6.1 (PHASE3-SLICER) to fix hardcoded 0.015 SL/leverage defects."
    )
    parser.add_argument(
        "--file",
        default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_1.py",
        help="Path to the bot Python file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate all patches without writing changes",
    )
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
    logs: List[str] = []
    for name, old, new, count in build_patches():
        patched_src, msg = _apply_patch_step(patched_src, name, old, new, count)
        logs.append(msg)

    for line in logs:
        print(" ", line)

    if args.dry_run:
        print("\n[DRY-RUN] Validation succeeded. No files were modified.")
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
        print(f"[ERROR] Verification failed ({exc}). Restoring backup...", file=sys.stderr)
        shutil.copy2(backup_path, target)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
