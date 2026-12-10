#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_expand_and_stabilize_v4.py
────────────────────────────────
Expands high-quality trade opportunities & stabilizes LowVol periods (e.g. W08)
across both Backtest and Live with full parity:
  1. SL_MIN_FRAC_FLOOR (default 1.0%) inside compute_geodesic_stop.
  2. ADAPTIVE_LOWVOL_LOCK: earlier Partial-TP / Trail / Breakeven in LowVol.
  3. ADAPTIVE_ZDEV_ENABLED: relaxes |z_dev| from 2.0 to 1.55 on HighGauge / high-score.
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [EXPAND-STABILIZE-V4-APPLIED] ═══"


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
            "Add V4 header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
        ),
        # 1. Config fields
        (
            "Config fields for SL floor, Adaptive LowVol Lock & Adaptive Z-Dev",
            "    SL_MAX_SIGMA: float = 5.0 # 8.0     # كان 5.0",
            "    SL_MAX_SIGMA: float = 5.0 # 8.0     # كان 5.0\n"
            "    SL_MIN_FRAC_FLOOR: float = 0.010\n"
            "    ADAPTIVE_LOWVOL_LOCK: bool = True\n"
            "    ADAPTIVE_LOWVOL_SIGMA_THR: float = 0.012\n"
            "    ADAPTIVE_LOWVOL_PARTIAL_R: float = 1.1\n"
            "    ADAPTIVE_LOWVOL_TRAIL_R: float = 0.9\n"
            "    ADAPTIVE_LOWVOL_BE_R: float = 0.8\n"
            "    ADAPTIVE_ZDEV_ENABLED: bool = True\n"
            "    ZDEV_MIN_BASE: float = 2.0\n"
            "    ZDEV_MIN_HIGH_GAUGE: float = 1.55",
            1,
        ),
        # 2. Cost-safe minimum SL floor inside compute_geodesic_stop
        (
            "compute_geodesic_stop SL_MIN_FRAC_FLOOR",
            "    sl_sigma = float(np.clip(sl_sigma, _min_s, _max_s))\n"
            "\n"
            "    return float(sl_sigma * sigma_price)",
            "    sl_sigma = float(np.clip(sl_sigma, _min_s, _max_s))\n"
            "    sl_dist = float(sl_sigma * sigma_price)\n"
            "    _floor_frac = float(getattr(cfg, 'SL_MIN_FRAC_FLOOR', 0.010))\n"
            "    if _floor_frac > 0.0 and entry_price > 0:\n"
            "        sl_dist = max(sl_dist, float(entry_price) * _floor_frac)\n"
            "    return float(sl_dist)",
            1,
        ),
        # 3. Helper _effective_partial_and_be_r before build_signals
        (
            "Add _effective_partial_and_be_r helper",
            "def build_signals(assets, mode=\"backtest\"):",
            "def _effective_partial_and_be_r(\n"
            "    ad, entry_ci: int,\n"
            "    default_partial_r: float,\n"
            "    default_trail_r: float,\n"
            "    default_be_r: float,\n"
            ") -> Tuple[float, float, float]:\n"
            "    \"\"\"Causal volatility-adaptive profit locking (tighter in LowVol).\"\"\"\n"
            "    if not getattr(CFG, 'ADAPTIVE_LOWVOL_LOCK', True) or ad is None:\n"
            "        return float(default_partial_r), float(default_trail_r), float(default_be_r)\n"
            "    try:\n"
            "        fi = int(entry_ci) - int(ad.feat_start)\n"
            "        if 0 <= fi < len(ad.E_therm):\n"
            "            sig_now = float(ad.E_therm[fi])\n"
            "            if np.isfinite(sig_now) and sig_now > 1e-6:\n"
            "                win = ad.E_therm[max(0, fi - 200): fi + 1]\n"
            "                win_v = win[np.isfinite(win) & (win > 1e-6)]\n"
            "                thr_abs = float(getattr(CFG, 'ADAPTIVE_LOWVOL_SIGMA_THR', 0.012))\n"
            "                is_low = (sig_now < thr_abs) or (\n"
            "                    len(win_v) >= 30 and sig_now < 0.85 * float(np.median(win_v))\n"
            "                )\n"
            "                if is_low:\n"
            "                    return (\n"
            "                        min(float(default_partial_r), float(getattr(CFG, 'ADAPTIVE_LOWVOL_PARTIAL_R', 1.1))),\n"
            "                        min(float(default_trail_r), float(getattr(CFG, 'ADAPTIVE_LOWVOL_TRAIL_R', 0.9))),\n"
            "                        min(float(default_be_r), float(getattr(CFG, 'ADAPTIVE_LOWVOL_BE_R', 0.8))),\n"
            "                    )\n"
            "    except Exception:\n"
            "        pass\n"
            "    return float(default_partial_r), float(default_trail_r), float(default_be_r)\n"
            "\n\n"
            "def build_signals(assets, mode=\"backtest\"):",
            1,
        ),
        # 4. build_signals: compute _gauge_thr_high & apply adaptive z_dev
        (
            "build_signals compute _gauge_thr_high",
            "    _gauge_thr_buy = 0.0\n"
            "    _gauge_thr_sell = 0.0",
            "    _gauge_thr_buy = 0.0\n"
            "    _gauge_thr_sell = 0.0\n"
            "    _gauge_thr_high = 0.0",
            1,
        ),
        (
            "build_signals populate _gauge_thr_high",
            "            _gauge_thr_sell = float(np.percentile(\n"
            "                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100\n"
            "            ))",
            "            _gauge_thr_sell = float(np.percentile(\n"
            "                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100\n"
            "            ))\n"
            "            _gauge_thr_high = float(np.percentile(_gauge_arr, 75.0))",
            1,
        ),
        (
            "build_signals adaptive z_dev gate",
            "            # [ABLATION-2c] softer deviation gate\n"
            "            if abs(_z_dev) < 2.0:\n"
            "                continue",
            "            _z_min = float(getattr(CFG, 'ZDEV_MIN_BASE', 2.0))\n"
            "            if getattr(CFG, 'ADAPTIVE_ZDEV_ENABLED', True):\n"
            "                _gf_z = float(ad.gauge_force[fi]) if fi < len(ad.gauge_force) else 0.0\n"
            "                if ((_gauge_thr_high > 0.0 and _gf_z >= _gauge_thr_high)\n"
            "                        or float(ad.score[fi]) >= max(float(CFG.MIN_SCORE) + 4.0, 5.0)):\n"
            "                    _z_min = float(getattr(CFG, 'ZDEV_MIN_HIGH_GAUGE', 1.55))\n"
            "            if abs(_z_dev) < _z_min:\n"
            "                continue",
            1,
        ),
        # 5. OpenPosition dataclass fields
        (
            "OpenPosition adaptive R fields",
            "    entry_is_taker: bool = False     # [PARITY-PATCH v1]",
            "    entry_is_taker: bool = False     # [PARITY-PATCH v1]\n"
            "    eff_partial_tp_r: float = 0.0\n"
            "    eff_trail_act_r: float = 0.0\n"
            "    eff_be_at_r: float = 0.0",
            1,
        ),
        # 6. _advance use per-position adaptive R thresholds
        (
            "_advance use eff_be_at_r",
            "                    _be_trigger_r = float(getattr(CFG, 'BREAKEVEN_AT_R', 1.0))",
            "                    _be_trigger_r = float(getattr(pos, 'eff_be_at_r', 0.0) or getattr(CFG, 'BREAKEVEN_AT_R', 1.0))",
            1,
        ),
        (
            "_advance use eff_trail_act_r (sub-bar)",
            "                _act_at_r = float(getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            "                _act_at_r = float(getattr(pos, 'eff_trail_act_r', 0.0) or getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            1,
        ),
        (
            "_advance use eff_trail_act_r (main-bar)",
            "            _act_at_r = float(getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            "            _act_at_r = float(getattr(pos, 'eff_trail_act_r', 0.0) or getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            1,
        ),
        (
            "_advance use eff_partial_tp_r",
            "                    _ptr = float(getattr(CFG, 'PARTIAL_TP_R', 1.0))",
            "                    _ptr = float(getattr(pos, 'eff_partial_tp_r', 0.0) or getattr(CFG, 'PARTIAL_TP_R', 1.0))",
            1,
        ),
        # 7. simulate_portfolio compute & store adaptive R on OpenPosition
        (
            "simulate_portfolio assign adaptive R on OpenPosition",
            "        open_pos[sym] = OpenPosition(\n"
            "            symbol=sym, signal=sig,",
            "        _ep_r, _et_r, _eb_r = _effective_partial_and_be_r(\n"
            "            ad, opt_ci, float(CFG.PARTIAL_TP_R),\n"
            "            float(CFG.TRAIL_ACTIVATE_AT_R), float(CFG.BREAKEVEN_AT_R),\n"
            "        )\n"
            "        open_pos[sym] = OpenPosition(\n"
            "            symbol=sym, signal=sig,",
            1,
        ),
        (
            "simulate_portfolio pass adaptive R fields to OpenPosition",
            "            entry_is_taker=_is_mkt_entry,\n"
            "        )",
            "            entry_is_taker=_is_mkt_entry,\n"
            "            eff_partial_tp_r=_ep_r,\n"
            "            eff_trail_act_r=_et_r,\n"
            "            eff_be_at_r=_eb_r,\n"
            "        )",
            1,
        ),
        # 8. Live parity: _place_protective_orders & _place_split_protective_orders
        (
            "_place_protective_orders use per-pos _eff_partial_tp_r",
            "            _partial_r = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))",
            "            _partial_r = float(pos.get('_eff_partial_tp_r') or getattr(CFG, 'PARTIAL_TP_R', 1.5))",
            1,
        ),
        (
            "_place_split_protective_orders use per-pos _eff_partial_tp_r",
            "            _pr = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))",
            "            _pr = float(pos.get('_eff_partial_tp_r') or getattr(CFG, 'PARTIAL_TP_R', 1.5))",
            1,
        ),
        # 9. Live parity: _lv_breakeven, _lv_manage_position, _lv_finalize_position, run_live
        (
            "_lv_breakeven use per-pos _eff_be_at_r",
            "    r = float(_lv_cfg('BREAKEVEN_AT_R', 1.0))",
            "    r = float(pos.get('_eff_be_at_r') or _lv_cfg('BREAKEVEN_AT_R', 1.0))",
            1,
        ),
        (
            "_lv_manage_position use per-pos _eff_partial_tp_r",
            "                _pr_s = float(_lv_cfg('PARTIAL_TP_R', 1.5))",
            "                _pr_s = float(pos.get('_eff_partial_tp_r') or _lv_cfg('PARTIAL_TP_R', 1.5))",
            1,
        ),
        (
            "_lv_finalize_position populate adaptive R fields",
            "        if ad is not None:\n"
            "            if not pos.get('_entry_ci'):",
            "        if ad is not None:\n"
            "            if not pos.get('_eff_partial_tp_r'):\n"
            "                _ep_r, _et_r, _eb_r = _effective_partial_and_be_r(\n"
            "                    ad, int(pos.get('_entry_ci') or max(0, len(ad.closes) - 2)),\n"
            "                    float(CFG.PARTIAL_TP_R), float(CFG.TRAIL_ACTIVATE_AT_R), float(CFG.BREAKEVEN_AT_R),\n"
            "                )\n"
            "                pos['_eff_partial_tp_r'] = _ep_r\n"
            "                pos['_eff_trail_act_r'] = _et_r\n"
            "                pos['_eff_be_at_r'] = _eb_r\n"
            "            if not pos.get('_entry_ci'):",
            1,
        ),
        (
            "run_live trailing & partial-TP use per-pos adaptive R",
            "                        _act_at_r = float(getattr(\n"
            "                            CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            "                        _act_at_r = float(pos.get('_eff_trail_act_r') or getattr(\n"
            "                            CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))",
            1,
        ),
        (
            "run_live partial-TP loop use per-pos _eff_partial_tp_r",
            "                        _ptr = float(getattr(CFG, 'PARTIAL_TP_R', 1.0))",
            "                        _ptr = float(pos.get('_eff_partial_tp_r') or getattr(CFG, 'PARTIAL_TP_R', 1.0))",
            1,
        ),
        # 10. CLI flags in main()
        (
            "Add CLI flags for V4 expansion & LowVol lock",
            "    p.add_argument(\"--sl-factor\",   type=float, default=None)",
            "    p.add_argument(\"--sl-factor\",   type=float, default=None)\n"
            "    p.add_argument(\"--sl-min-floor\", type=float, default=None,\n"
            "                   help=\"[V4] Cost-safe minimum SL fraction floor (default: 0.010 = 1.0%%)\")\n"
            "    p.add_argument(\"--no-adaptive-lock\", action=\"store_true\",\n"
            "                   help=\"[V4] Disable LowVol adaptive Partial-TP/BE/Trail locking\")\n"
            "    p.add_argument(\"--no-adaptive-zdev\", action=\"store_true\",\n"
            "                   help=\"[V4] Disable HighGauge adaptive z_dev relaxation\")\n"
            "    p.add_argument(\"--zdev-high-gauge\", type=float, default=None,\n"
            "                   help=\"[V4] Minimum |z_dev| on HighGauge/high-score signals (default: 1.55)\")",
            1,
        ),
        (
            "Wire V4 CLI flags in main()",
            "    if args.sl_factor is not None: CFG.SL_FACTOR = args.sl_factor",
            "    if args.sl_factor is not None: CFG.SL_FACTOR = args.sl_factor\n"
            "    if getattr(args, \"sl_min_floor\", None) is not None:\n"
            "        CFG.SL_MIN_FRAC_FLOOR = float(args.sl_min_floor)\n"
            "    if getattr(args, \"no_adaptive_lock\", False):\n"
            "        CFG.ADAPTIVE_LOWVOL_LOCK = False\n"
            "    if getattr(args, \"no_adaptive_zdev\", False):\n"
            "        CFG.ADAPTIVE_ZDEV_ENABLED = False\n"
            "    if getattr(args, \"zdev_high_gauge\", None) is not None:\n"
            "        CFG.ZDEV_MIN_HIGH_GAUGE = float(args.zdev_high_gauge)",
            1,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch QTT v6.1 with V4 opportunity expansion & LowVol stabilization."
    )
    parser.add_argument(
        "--file",
        default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_3.py",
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
