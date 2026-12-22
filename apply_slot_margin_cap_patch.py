#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #7: Fair Per-Slot Margin Cap (fixes single-asset margin hogging
when capital grows and dynamic leverage drops toward LEVERAGE_MIN).

Applies identically to BOTH Backtest (simulate_portfolio) and Live (run_live):
  1. Adds SLOT_MARGIN_CAP_ENABLED=True & SLOT_MARGIN_BUFFER_FRAC=0.98 to Config.
  2. Caps each trade's margin by:
       buffer * min(capital / MAX_CONCURRENT_ASSETS, free / slots_left)
     so all maxcon slots stay usable even at 5x leverage and tight 1h stops.
  3. Tracks real margin used by open positions in simulate_portfolio() for
     strict Backtest <-> Live parity, and updates sig.dynamic_risk to actual
     post-cap risk so PORTFOLIO_HEAT_MAX is not artificially wasted.
  4. Adds CLI flags --lev-min and --no-slot-margin-cap.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py"
PATCH_MARKER = "# ═══ [SLOT-MARGIN-CAP-PATCH-APPLIED] ═══"


@dataclass
class PatchOp:
    name: str
    old: str
    new: str


def build_patches() -> List[PatchOp]:
    return [
        PatchOp(
            name="1. Header patch marker",
            old="# ═══ [DYNAMIC-SL-PARITY-PATCH-APPLIED] ═══",
            new=(
                f"{PATCH_MARKER}\n"
                "# ═══ [DYNAMIC-SL-PARITY-PATCH-APPLIED] ═══"
            ),
        ),
        PatchOp(
            name="2. Config SLOT_MARGIN_CAP_ENABLED & SLOT_MARGIN_BUFFER_FRAC",
            old="    MAX_CONCURRENT_ASSETS: int   = 1   # [ABL6] 5 -> 3",
            new=(
                "    MAX_CONCURRENT_ASSETS: int   = 1   # [ABL6] 5 -> 3\n"
                "    SLOT_MARGIN_CAP_ENABLED: bool = True   # divide capital/free margin fairly across maxcon slots\n"
                "    SLOT_MARGIN_BUFFER_FRAC: float = 0.98  # 2% fee/rounding buffer on slot margin"
            ),
        ),
        PatchOp(
            name="3. simulate_portfolio apply per-slot margin cap & real free-margin parity",
            old=(
                "        max_notional = capital * dynamic_leverage\n"
                "        qty = min(qty, max_notional / opt_px)\n"
                "\n"
                "        # ══ [NOTIONAL CAP] ══\n"
                "        qty = cap_notional(qty, opt_px)\n"
                "\n"
                "        not_ = qty * opt_px\n"
                "\n"
                "        if not_ < CFG.MIN_NOTIONAL:\n"
                "            _rec_ok = False\n"
                "            if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= CFG.MIN_NOTIONAL * 1.02:\n"
                "                _min_not_bt = CFG.MIN_NOTIONAL * 1.02\n"
                "                _rec_qty = _min_not_bt / opt_px\n"
                "                _rec_risk = _rec_qty * delta\n"
                "                if _rec_risk <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):\n"
                "                    qty = _rec_qty\n"
                "                    not_ = _min_not_bt\n"
                "                    risk_frac = _rec_risk / max(equity_base, 1e-9)\n"
                "                    _rec_ok = True\n"
                "            if not _rec_ok:\n"
                "                continue\n"
                "\n"
                "        # Store risk_frac for heat accounting\n"
                "        sig.dynamic_risk = float(risk_frac)   # ← critical: heat tracking uses this"
            ),
            new=(
                "        if getattr(CFG, 'SLOT_MARGIN_CAP_ENABLED', True):\n"
                "            _bt_used_m = sum(float(getattr(p, '_margin_used', 0.0)) for p in open_pos.values())\n"
                "            _bt_free_m = max(0.0, capital - _bt_used_m)\n"
                "            _bt_pend_n = len(pending_bt_slots) if 'pending_bt_slots' in dir() else 0\n"
                "            _bt_slots_left = max(1, int(CFG.MAX_CONCURRENT_ASSETS) - len(open_pos) - _bt_pend_n)\n"
                "            _bt_buf_f = float(getattr(CFG, 'SLOT_MARGIN_BUFFER_FRAC', 0.98))\n"
                "            _bt_slot_m = _bt_buf_f * min(\n"
                "                capital / max(int(CFG.MAX_CONCURRENT_ASSETS), 1),\n"
                "                _bt_free_m / _bt_slots_left,\n"
                "            )\n"
                "            max_notional = _bt_slot_m * dynamic_leverage\n"
                "        else:\n"
                "            max_notional = capital * dynamic_leverage\n"
                "        qty = min(qty, max_notional / opt_px)\n"
                "\n"
                "        # ══ [NOTIONAL CAP] ══\n"
                "        qty = cap_notional(qty, opt_px)\n"
                "\n"
                "        not_ = qty * opt_px\n"
                "\n"
                "        if not_ < CFG.MIN_NOTIONAL:\n"
                "            _rec_ok = False\n"
                "            if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= CFG.MIN_NOTIONAL * 1.02:\n"
                "                _min_not_bt = CFG.MIN_NOTIONAL * 1.02\n"
                "                _rec_qty = _min_not_bt / opt_px\n"
                "                _rec_risk = _rec_qty * delta\n"
                "                if _rec_risk <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):\n"
                "                    qty = _rec_qty\n"
                "                    not_ = _min_not_bt\n"
                "                    risk_frac = _rec_risk / max(equity_base, 1e-9)\n"
                "                    _rec_ok = True\n"
                "            if not _rec_ok:\n"
                "                continue\n"
                "\n"
                "        # Store effective post-cap risk_frac for accurate heat accounting\n"
                "        if equity_base > 1e-9:\n"
                "            risk_frac = float(min(risk_frac, (qty * delta) / equity_base))\n"
                "        sig.dynamic_risk = float(risk_frac)   # ← critical: heat tracking uses this"
            ),
        ),
        PatchOp(
            name="4. simulate_portfolio record _margin_used on OpenPosition",
            old=(
                "        open_pos[sym] = OpenPosition(\n"
                "            symbol=sym, signal=sig,\n"
                "            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,\n"
                "            entry_cap=capital, entry_ci=opt_ci,\n"
                "            current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci),\n"
                "            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,\n"
                "            trail_dist_frac=trail_d,\n"
                "            trail_activate_frac=trail_a,\n"
                "            sl_dist_initial=float(abs(eff_px - sl_h)),\n"
                "            trail_peak_R=0.0,\n"
                "            entry_sub_idx=opt_sub_idx,\n"
                "            entry_is_taker=_is_mkt_entry,\n"
                "        )"
            ),
            new=(
                "        _pos_obj = OpenPosition(\n"
                "            symbol=sym, signal=sig,\n"
                "            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,\n"
                "            entry_cap=capital, entry_ci=opt_ci,\n"
                "            current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci),\n"
                "            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,\n"
                "            trail_dist_frac=trail_d,\n"
                "            trail_activate_frac=trail_a,\n"
                "            sl_dist_initial=float(abs(eff_px - sl_h)),\n"
                "            trail_peak_R=0.0,\n"
                "            entry_sub_idx=opt_sub_idx,\n"
                "            entry_is_taker=_is_mkt_entry,\n"
                "        )\n"
                "        _pos_obj._margin_used = float((qty * eff_px) / max(float(dynamic_leverage), 1.0))\n"
                "        open_pos[sym] = _pos_obj"
            ),
        ),
        PatchOp(
            name="5. run_live Phase 2 enforce fair per-slot margin cap & actual post-cap risk_frac",
            old=(
                "                            max_notional = min(cap_live, _virtual_free) * dynamic_leverage\n"
                "                            _eff_min_not, _ = _get_symbol_min_limits(exchange, sym, lmt)\n"
                "                            if max_notional < _eff_min_not:\n"
                "                                _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(max=${max_notional:.2f}<min=${_eff_min_not:.2f})')\n"
                "                                continue\n"
                "                            qty = cap_notional(min(qty_risk_based, max_notional / lmt), lmt)\n"
                "                            if qty * lmt < _eff_min_not:\n"
                "                                _rec_ok_lv = False\n"
                "                                if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= _eff_min_not:\n"
                "                                    _rec_q = _eff_min_not / lmt\n"
                "                                    _rec_risk_lv = _rec_q * delta\n"
                "                                    if _rec_risk_lv <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):\n"
                "                                        qty = _rec_q\n"
                "                                        risk_frac = _rec_risk_lv / max(equity_base, 1e-9)\n"
                "                                        _rec_ok_lv = True\n"
                "                                if not _rec_ok_lv:\n"
                "                                    _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(size=${qty*lmt:.2f}<min=${_eff_min_not:.2f})')\n"
                "                                    continue\n"
                "                            sig.dynamic_risk = float(risk_frac)"
            ),
            new=(
                "                            if getattr(CFG, 'SLOT_MARGIN_CAP_ENABLED', True):\n"
                "                                _rem_slots_p2 = max(1, _slots_left - len(_approved_batch))\n"
                "                                _lv_buf_f = float(getattr(CFG, 'SLOT_MARGIN_BUFFER_FRAC', 0.98))\n"
                "                                _slot_m_cap = _lv_buf_f * min(\n"
                "                                    cap_live / max(int(cfg.MAX_CONCURRENT_ASSETS), 1),\n"
                "                                    _virtual_free / _rem_slots_p2,\n"
                "                                )\n"
                "                                max_notional = _slot_m_cap * dynamic_leverage\n"
                "                            else:\n"
                "                                max_notional = min(cap_live, _virtual_free) * dynamic_leverage\n"
                "                            _eff_min_not, _ = _get_symbol_min_limits(exchange, sym, lmt)\n"
                "                            if max_notional < _eff_min_not:\n"
                "                                _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(max=${max_notional:.2f}<min=${_eff_min_not:.2f})')\n"
                "                                continue\n"
                "                            qty = cap_notional(min(qty_risk_based, max_notional / lmt), lmt)\n"
                "                            if qty * lmt < _eff_min_not:\n"
                "                                _rec_ok_lv = False\n"
                "                                if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= _eff_min_not:\n"
                "                                    _rec_q = _eff_min_not / lmt\n"
                "                                    _rec_risk_lv = _rec_q * delta\n"
                "                                    if _rec_risk_lv <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):\n"
                "                                        qty = _rec_q\n"
                "                                        risk_frac = _rec_risk_lv / max(equity_base, 1e-9)\n"
                "                                        _rec_ok_lv = True\n"
                "                                if not _rec_ok_lv:\n"
                "                                    _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(size=${qty*lmt:.2f}<min=${_eff_min_not:.2f})')\n"
                "                                    continue\n"
                "                            if equity_base > 1e-9:\n"
                "                                risk_frac = float(min(risk_frac, (qty * delta) / equity_base))\n"
                "                            sig.dynamic_risk = float(risk_frac)"
            ),
        ),
        PatchOp(
            name="6. run_live fallback path enforce fair per-slot margin cap",
            old=(
                "                        max_notional = min(cap_live, float(_LV_STATE.get('free', cap_live))) * dynamic_leverage\n"
                "                        qty = cap_notional(min(qty_risk_based, max_notional / lmt), lmt)"
            ),
            new=(
                "                        _fb_free = float(_LV_STATE.get('free', cap_live))\n"
                "                        if getattr(CFG, 'SLOT_MARGIN_CAP_ENABLED', True):\n"
                "                            _fb_slots = max(1, int(cfg.MAX_CONCURRENT_ASSETS) - len(open_pos_live) - len(_PENDING_ORDERS))\n"
                "                            _fb_buf = float(getattr(CFG, 'SLOT_MARGIN_BUFFER_FRAC', 0.98))\n"
                "                            max_notional = _fb_buf * min(cap_live / max(int(cfg.MAX_CONCURRENT_ASSETS), 1), _fb_free / _fb_slots) * dynamic_leverage\n"
                "                        else:\n"
                "                            max_notional = min(cap_live, _fb_free) * dynamic_leverage\n"
                "                        qty = cap_notional(min(qty_risk_based, max_notional / lmt), lmt)"
            ),
        ),
        PatchOp(
            name="7. CLI flags --lev-min & --no-slot-margin-cap",
            old="    p.add_argument(\"--leverage\",    type=int,   default=None)",
            new=(
                "    p.add_argument(\"--leverage\",    type=int,   default=None)\n"
                "    p.add_argument(\"--lev-min\",     type=int,   default=None,\n"
                "                   help=\"Override LEVERAGE_MIN floor (default 5; e.g. 15 or 20 for large capital)\")\n"
                "    p.add_argument(\"--no-slot-margin-cap\", action=\"store_true\",\n"
                "                   help=\"Disable fair per-slot margin cap across maxcon\")"
            ),
        ),
        PatchOp(
            name="8. main() wiring for --lev-min & --no-slot-margin-cap",
            old="    if args.leverage  is not None: CFG.LEVERAGE  = args.leverage",
            new=(
                "    if args.leverage  is not None: CFG.LEVERAGE  = args.leverage\n"
                "    if getattr(args, \"lev_min\", None) is not None:\n"
                "        CFG.LEVERAGE_MIN = max(1, int(args.lev_min))\n"
                "        log.info(f\"[Leverage] LEVERAGE_MIN = {CFG.LEVERAGE_MIN}x\")\n"
                "    if getattr(args, \"no_slot_margin_cap\", False):\n"
                "        CFG.SLOT_MARGIN_CAP_ENABLED = False\n"
                "        log.warning(\"[MarginCap] SLOT_MARGIN_CAP_ENABLED DISABLED\")"
            ),
        ),
    ]


def apply_patch(target_path: str, dry_run: bool = False, backup: bool = True) -> None:
    if not os.path.exists(target_path):
        raise FileNotFoundError(f"Target file not found: {target_path}")

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[SKIP] Patch marker already present in {target_path}. Nothing to do.")
        return

    patches = build_patches()
    for op in patches:
        cnt = src.count(op.old)
        if cnt != 1:
            raise RuntimeError(
                f"Anchor mismatch in '{op.name}': expected 1 occurrence, found {cnt}."
            )

    patched = src
    for op in patches:
        patched = patched.replace(op.old, op.new, 1)
        print(f"[OK]   Applied: {op.name}")

    if dry_run:
        print(f"[DRY-RUN] All {len(patches)} anchors verified cleanly; file was NOT modified.")
        return

    if backup:
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak_path = f"{target_path}.{ts_str}.bak"
        shutil.copy2(target_path, bak_path)
        print(f"[BAK]  Backup created: {bak_path}")

    tmp_path = f"{target_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(patched)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target_path)

    py_compile.compile(target_path, doraise=True)
    print(f"[PASS] Syntax verified via py_compile: {target_path}")


def run_verification(target_path: str) -> None:
    import importlib.util
    import numpy as np
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_slot_cap_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_slot_cap_mod"] = mod
    spec.loader.exec_module(mod)

    assert mod.CFG.SLOT_MARGIN_CAP_ENABLED is True

    # Test large capital ($10,000 from $20 C0 -> dynamic_leverage = 5x) with maxcon=8, tight 0.5% SL
    mod.CFG.mode = "backtest"
    mod.CFG.INITIAL_CAPITAL = 10000.0
    mod.CFG.MAX_CONCURRENT_ASSETS = 8
    mod.CFG.PORTFOLIO_HEAT_MAX = 0.20
    mod.CFG.LEVERAGE_BASE = 50.0
    mod.CFG.LEVERAGE_MIN = 5
    mod.CFG.LEVERAGE_MAX = 50
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = True
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = False
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    mod.CFG.LIQ_ENABLED = False  # isolate margin-cap behavior
    mod.CFG.TF_SCALE = 1.0
    mod.CFG.TF_SECONDS = 3600
    mod.CFG.TF_HOURS = 1.0

    # Wait: compute_dynamic_leverage uses capital / INITIAL_CAPITAL in backtest.
    # Simulate capital having grown 500x (INITIAL_CAPITAL=20 -> capital=10000? Or test _slot_margin_cap directly + 8 trades!)
    # Here set INITIAL_CAPITAL=10000 & LEVERAGE_BASE=5 (5x lev) to test exact 5x large-capital regime.
    mod.CFG.LEVERAGE_BASE = 5.0

    n_bars = 40
    idx = pd.date_range("2026-10-01", periods=n_bars, freq="1h", tz="UTC")
    assets = {}
    sigs = []
    for i in range(8):
        sym = f"ASSET{i}/USDT"
        assets[sym] = mod.AssetData(
            symbol=sym,
            closes=np.full(n_bars, 100.0),
            highs=np.full(n_bars, 100.1),
            lows=np.full(n_bars, 99.9),
            volumes=np.full(n_bars, 1e8),
            timestamps=idx,
            X=np.zeros((n_bars, 7)),
            sym_q=np.zeros(n_bars, dtype=np.int32),
            H=np.ones(n_bars),
            dH=np.zeros(n_bars),
            d2H=np.zeros(n_bars),
            E_therm=np.full(n_bars, 0.005),
            F=np.zeros(n_bars),
            dF=np.zeros(n_bars),
            C=np.zeros(n_bars),
            V=np.ones(n_bars),
            h=np.ones(n_bars, dtype=np.int32),
            score=np.full(n_bars, 2.0),
            ema200=np.full(n_bars, 100.0),
            ema_accel=np.zeros(n_bars),
            atr14=np.full(n_bars, 0.5),
            adv_usd=np.full(n_bars, 1e10),
            KE=np.zeros(n_bars),
            PE=np.zeros(n_bars),
            ME=np.zeros(n_bars),
            dKE=np.zeros(n_bars),
            lya=np.zeros(n_bars),
            tri=np.zeros(n_bars, dtype=np.float32),
            T_info=np.full(n_bars, 5.0),
            train_end=10,
            feat_start=0,
            km=None,
            dynamic_k=30,
            gauge_force=np.full(n_bars, 0.5),
            friction=np.full(n_bars, 0.1),
            delta_gap=np.full(n_bars, 0.1),
            geodesic_accel=np.zeros(n_bars),
            score_q95_train=1.0,
        )
        sigs.append(
            mod.Signal(
                timestamp=idx[20],
                symbol=sym,
                price=100.0,
                score=5.0 - i * 0.01,
                action="BUY",
                sl=99.5,   # tight 0.5% SL -> without cap, 1 trade would eat $50k = 100% margin!
                tp1=110.0,
                tp2=0.0,
                tp3=0.0,
                atr=0.5,
                lam=0.0,
                close_idx=20,
                feat_idx=20,
                adv_usd=1e10,
                tri_val=0.0,
                dynamic_risk=0.025,
                T_info_val=5.0,
            )
        )

    trades, _ = mod.simulate_portfolio(sigs, assets, {})
    assert len(trades) == 8, f"Expected all 8 maxcon slots to open at 5x leverage, got {len(trades)}"
    notionals = [t.pos_size * t.entry_price for t in trades]
    total_margin = sum(notionals) / 5.0
    assert all(nt <= 6200.0 for nt in notionals), f"Single asset hogged margin: {notionals}"
    assert total_margin <= 10000.0, f"Total margin exceeded capital: {total_margin}"
    print(f"[TEST] All 8 maxcon slots filled evenly at 5x lev: ~${notionals[0]:,.0f} each, total_margin=${total_margin:,.0f}/$10,000")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply fair per-slot margin cap across maxcon slots."
    )
    parser.add_argument(
        "--target",
        default=DEFAULT_TARGET,
        help=f"Path to target python file (default: {DEFAULT_TARGET})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify patch anchors without modifying the target file",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip creating a .bak copy before patching",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run offline unit tests against the patched file",
    )
    args = parser.parse_args()

    apply_patch(
        target_path=args.target,
        dry_run=args.dry_run,
        backup=(not args.no_backup),
    )
    if args.verify and not args.dry_run:
        run_verification(args.target)


if __name__ == "__main__":
    main()
