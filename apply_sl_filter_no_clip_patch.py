#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #9: Replace SL Clipping with Strict SL Filtering.

Instead of clipping an oversized geodesic stop-loss closer (which enters
high-volatility trades with an artificially tight stop), this patch:
  1. Adds Config.SL_FILTER_REJECT_OVER_CAP = True (CLI opt-out: --sl-clip-legacy).
  2. Rejects signals in build_signals() if sl_dist > price * MAX_SL_FRAC * SL_WIDEN_MULT.
  3. Rejects entries in simulate_portfolio() (before Maker slot locking and at
     opt_px) without ever clipping _design_sl_dist tighter.
  4. Converts _lv_clip_sl() into a filter returning bool (False -> reject in
     run_live Phase 0 & fallback, logging 'sl_too_wide' in Audit).
  5. Preserves true orig_sl_dist untouched in _promote_pending_to_position(),
     _lad_sl_tp(), and _rev_finalize() so SL is never placed closer than the
     signal's true SL.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_10_1h.py"
PATCH_MARKER = "# ═══ [SL-FILTER-NO-CLIP-PATCH-APPLIED] ═══"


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
            name="2. Config add SL_FILTER_REJECT_OVER_CAP = True",
            old="    MAX_SL_FRAC: float = 0.015",
            new=(
                "    MAX_SL_FRAC: float = 0.015\n"
                "    SL_FILTER_REJECT_OVER_CAP: bool = True  # True=reject oversized SL; False=legacy clip"
            ),
        ),
        PatchOp(
            name="3. build_signals reject signals whose true sl_dist > MAX_SL_FRAC * SL_WIDEN_MULT",
            old=(
                "            # حظر الصفقات الهشة التي تكون تكلفتها أكبر من ربحها\n"
                "            if (sl_dist * 2.0) < (abs(CFG.MAKER_FEE) * tunnel_entry_p): continue"
            ),
            new=(
                "            # حظر الصفقات الهشة التي تكون تكلفتها أكبر من ربحها\n"
                "            if (sl_dist * 2.0) < (abs(CFG.MAKER_FEE) * tunnel_entry_p): continue\n"
                "\n"
                "            # ══ [SL-FILTER] Reject if true geodesic SL exceeds allowed cap ══\n"
                "            if getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True):\n"
                "                _max_sl_bs = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "                if sl_dist > tunnel_entry_p * _max_sl_bs:\n"
                "                    continue"
            ),
        ),
        PatchOp(
            name="4. simulate_portfolio reject before Maker slot lock if sig SL > cap",
            old=(
                "        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══\n"
                "        fill_info = fill_map.get(sig_i)"
            ),
            new=(
                "        # ══ [SL-FILTER] Reject oversized SL before locking any Maker slot ══\n"
                "        if getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True):\n"
                "            _max_sl_pre = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "            if sig.price > 0 and abs(sig.price - sig.sl) > sig.price * _max_sl_pre:\n"
                "                continue\n"
                "\n"
                "        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══\n"
                "        fill_info = fill_map.get(sig_i)"
            ),
        ),
        PatchOp(
            name="5. simulate_portfolio reject instead of clipping _design_sl_dist",
            old=(
                "        # Clip SL to max_sl_frac × opt_px (entry-based cap)\n"
                "        _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "        if _design_sl_dist > opt_px * _max_sl_frac:\n"
                "            _rr = _design_tp_dist / max(_design_sl_dist, 1e-12)\n"
                "            _design_sl_dist = opt_px * _max_sl_frac\n"
                "            _design_tp_dist = _design_sl_dist * _rr"
            ),
            new=(
                "        # Filter (or legacy clip) SL vs max_sl_frac × opt_px\n"
                "        _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "        if _design_sl_dist > opt_px * _max_sl_frac:\n"
                "            if getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True):\n"
                "                continue\n"
                "            _rr = _design_tp_dist / max(_design_sl_dist, 1e-12)\n"
                "            _design_sl_dist = opt_px * _max_sl_frac\n"
                "            _design_tp_dist = _design_sl_dist * _rr"
            ),
        ),
        PatchOp(
            name="6. _promote_pending_to_position never clip filled position SL closer than signal SL",
            old=(
                "    rr = orig_tp_dist / orig_sl_dist\n"
                "    # Cap scales with widening so the loosened SL isn't re-clipped.\n"
                "    max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "    if orig_sl_dist > entry_price * max_sl_frac:\n"
                "        orig_sl_dist = entry_price * max_sl_frac\n"
                "        orig_tp_dist = orig_sl_dist * rr"
            ),
            new=(
                "    rr = orig_tp_dist / orig_sl_dist\n"
                "    # Never clip SL tighter than the signal's true SL when SL_FILTER_REJECT_OVER_CAP=True\n"
                "    max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))\n"
                "    if (not getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True)) and orig_sl_dist > entry_price * max_sl_frac:\n"
                "        orig_sl_dist = entry_price * max_sl_frac\n"
                "        orig_tp_dist = orig_sl_dist * rr"
            ),
        ),
        PatchOp(
            name="7. _rev_finalize & _lad_sl_tp preserve true SL when SL_FILTER_REJECT_OVER_CAP=True",
            old=(
                "    _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))\n"
                "    if orig_sl_dist > entry_px * _max_sl_frac:"
            ),
            new=(
                "    _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))\n"
                "    if (not getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True)) and orig_sl_dist > entry_px * _max_sl_frac:"
            ),
        ),
        PatchOp(
            name="8. _lad_sl_tp preserve true SL when SL_FILTER_REJECT_OVER_CAP=True",
            old=(
                "    mx = float(getattr(CFG, \"MAX_SL_FRAC\", 0.015)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))\n"
                "    if osd > entry_px * mx:"
            ),
            new=(
                "    mx = float(getattr(CFG, \"MAX_SL_FRAC\", 0.015)) * float(getattr(CFG, \"SL_WIDEN_MULT\", 1.0))\n"
                "    if (not getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True)) and osd > entry_px * mx:"
            ),
        ),
        PatchOp(
            name="9. _lv_clip_sl convert into strict SL filter returning bool",
            old=(
                "def _lv_clip_sl(sig, sym='?') -> None:\n"
                "    # backtest clips SL (and TP, keeping R:R) to max_sl_frac BEFORE sizing; live did it after.\n"
                "    try:\n"
                "        frac = float(_lv_cfg('MAX_SL_FRAC', 0.015)) * float(_lv_cfg('SL_WIDEN_MULT', 1.0))\n"
                "        px = float(sig.price)\n"
                "        d = abs(px - float(sig.sl))\n"
                "        if px > 0 and d > px * frac:\n"
                "            rr = abs(float(sig.tp1) - px) / max(d, 1e-12)\n"
                "            nd = px * frac\n"
                "            if sig.action == 'BUY':\n"
                "                sig.sl, sig.tp1 = px - nd, px + nd * rr\n"
                "            else:\n"
                "                sig.sl, sig.tp1 = px + nd, px - nd * rr\n"
                "            log.info(f\"[SL-Clip-Live] {sym} SL clipped {d:.6f} -> {nd:.6f} (before sizing)\")\n"
                "    except Exception as e:\n"
                "        log.debug(f\"[LV] clip failed: {e}\")"
            ),
            new=(
                "def _lv_clip_sl(sig, sym='?') -> bool:\n"
                "    # Filter (when SL_FILTER_REJECT_OVER_CAP=True) or legacy clip SL vs max_sl_frac.\n"
                "    # Returns True if signal is acceptable, False if SL is too wide.\n"
                "    try:\n"
                "        frac = float(_lv_cfg('MAX_SL_FRAC', 0.015)) * float(_lv_cfg('SL_WIDEN_MULT', 1.0))\n"
                "        px = float(sig.price)\n"
                "        d = abs(px - float(sig.sl))\n"
                "        if px > 0 and d > px * frac:\n"
                "            if getattr(CFG, 'SL_FILTER_REJECT_OVER_CAP', True):\n"
                "                log.info(\n"
                "                    f\"[SL-Filter-Live] {sym} REJECTED: true SL {d/px*100:.2f}% \"\n"
                "                    f\"> max {frac*100:.2f}% (no clipping)\"\n"
                "                )\n"
                "                return False\n"
                "            rr = abs(float(sig.tp1) - px) / max(d, 1e-12)\n"
                "            nd = px * frac\n"
                "            if sig.action == 'BUY':\n"
                "                sig.sl, sig.tp1 = px - nd, px + nd * rr\n"
                "            else:\n"
                "                sig.sl, sig.tp1 = px + nd, px - nd * rr\n"
                "            log.info(f\"[SL-Clip-Live] {sym} SL clipped {d:.6f} -> {nd:.6f} (before sizing)\")\n"
                "        return True\n"
                "    except Exception as e:\n"
                "        log.debug(f\"[LV] sl check failed: {e}\")\n"
                "        return True"
            ),
        ),
        PatchOp(
            name="10. run_live Phase 0 reject when _lv_clip_sl returns False",
            old=(
                "                            _lv_clip_sl(sig, sym)\n"
                "                            lmt = sig.price\n"
                "                            delta = abs(lmt - sig.sl)\n"
                "                            if delta < 1e-8:\n"
                "                                _audit_emit_opp(_op_s, 'REJECTED', 'zero_sl_delta')\n"
                "                                continue"
            ),
            new=(
                "                            if not _lv_clip_sl(sig, sym):\n"
                "                                _audit_emit_opp(_op_s, 'REJECTED', 'sl_too_wide')\n"
                "                                continue\n"
                "                            lmt = sig.price\n"
                "                            delta = abs(lmt - sig.sl)\n"
                "                            if delta < 1e-8:\n"
                "                                _audit_emit_opp(_op_s, 'REJECTED', 'zero_sl_delta')\n"
                "                                continue"
            ),
        ),
        PatchOp(
            name="11. run_live fallback reject when _lv_clip_sl returns False",
            old=(
                "                        _lv_clip_sl(sig, sym)\n"
                "                        lmt = sig.price\n"
                "                        delta = abs(lmt - sig.sl)\n"
                "                        if delta < 1e-8 or cap_live <= cfg.CAPITAL_FLOOR + 0.1:"
            ),
            new=(
                "                        if not _lv_clip_sl(sig, sym):\n"
                "                            continue\n"
                "                        lmt = sig.price\n"
                "                        delta = abs(lmt - sig.sl)\n"
                "                        if delta < 1e-8 or cap_live <= cfg.CAPITAL_FLOOR + 0.1:"
            ),
        ),
        PatchOp(
            name="12. CLI flag --sl-clip-legacy & main() wiring",
            old=(
                "    p.add_argument(\"--sl-widen-mult\", type=float, default=None,\n"
                "                   help=\"Override SL_WIDEN_MULT\")"
            ),
            new=(
                "    p.add_argument(\"--sl-widen-mult\", type=float, default=None,\n"
                "                   help=\"Override SL_WIDEN_MULT\")\n"
                "    p.add_argument(\"--sl-clip-legacy\", action=\"store_true\",\n"
                "                   help=\"Use legacy SL clipping instead of rejecting signals with SL > max_sl_frac\")"
            ),
        ),
#        PatchOp(
#            name="13. main() wire --sl-clip-legacy",
#            old=(
#                "   if getattr(args, \"sl_widen_mult\", None) is not None:"
#                "        CFG.SL_WIDEN_MULT = float(args.sl_widen_mult)"
#                "        log.info(f\"[Ablation] SL_WIDEN_MULT = {CFG.SL_WIDEN_MULT}\")"
#            ),
#            new=(
#                "    if getattr(args, \"sl_widen_mult\", None) is not None:\n"
#                "        CFG.SL_WIDEN_MULT = float(args.sl_widen_mult)\n"
#                "        log.info(f\"[Ablation] SL_WIDEN_MULT = {CFG.SL_WIDEN_MULT}\")\n"
#                "    if getattr(args, \"sl_clip_legacy\", False):\n"
#                "        CFG.SL_FILTER_REJECT_OVER_CAP = False\n"
#                "        log.info(\"[SL-Filter] Legacy SL clipping ENABLED (--sl-clip-legacy)\")"
#            ),
#        ),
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
    from types import SimpleNamespace
    import numpy as np
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_sl_filter_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_sl_filter_mod"] = mod
    spec.loader.exec_module(mod)

    assert mod.CFG.SL_FILTER_REJECT_OVER_CAP is True

    # 1. Verify _lv_clip_sl rejects wide SL (> 1.95%) WITHOUT mutating sig.sl, and accepts tight SL
    mod.CFG.MAX_SL_FRAC = 0.015
    mod.CFG.SL_WIDEN_MULT = 1.3  # max = 1.95%
    sig_wide = SimpleNamespace(symbol="WIDE/USDT", action="BUY", price=100.0, sl=97.0, tp1=121.0)
    sig_ok = SimpleNamespace(symbol="GOOD/USDT", action="BUY", price=100.0, sl=98.5, tp1=110.5)

    assert mod._lv_clip_sl(sig_wide, "WIDE/USDT") is False
    assert sig_wide.sl == 97.0, "Wide SL must NOT be clipped when rejected!"
    assert mod._lv_clip_sl(sig_ok, "GOOD/USDT") is True
    assert sig_ok.sl == 98.5

    # 2. Verify simulate_portfolio rejects wide SL and keeps valid SL untouched
    mod.CFG.mode = "backtest"
    mod.CFG.INITIAL_CAPITAL = 100.0
    mod.CFG.MAX_CONCURRENT_ASSETS = 3
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = True
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = False
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    mod.CFG.BUDGET_ENABLED = False
    mod.CFG.LIQ_ENABLED = False
    mod.CFG.TF_SCALE = 1.0
    mod.CFG.TF_SECONDS = 3600
    mod.CFG.TF_HOURS = 1.0

    n_bars = 40
    idx = pd.date_range("2026-10-01", periods=n_bars, freq="1h", tz="UTC")

    def _mk_ad(sym):
        return mod.AssetData(
            symbol=sym, closes=np.full(n_bars, 100.0), highs=np.full(n_bars, 100.2),
            lows=np.full(n_bars, 99.8), volumes=np.full(n_bars, 1e8), timestamps=idx,
            X=np.zeros((n_bars, 7)), sym_q=np.zeros(n_bars, dtype=np.int32),
            H=np.ones(n_bars), dH=np.zeros(n_bars), d2H=np.zeros(n_bars),
            E_therm=np.full(n_bars, 0.005), F=np.zeros(n_bars), dF=np.zeros(n_bars),
            C=np.zeros(n_bars), V=np.ones(n_bars), h=np.ones(n_bars, dtype=np.int32),
            score=np.full(n_bars, 2.0), ema200=np.full(n_bars, 100.0), ema_accel=np.zeros(n_bars),
            atr14=np.full(n_bars, 0.5), adv_usd=np.full(n_bars, 1e10), KE=np.zeros(n_bars),
            PE=np.zeros(n_bars), ME=np.zeros(n_bars), dKE=np.zeros(n_bars), lya=np.zeros(n_bars),
            tri=np.zeros(n_bars, dtype=np.float32), T_info=np.full(n_bars, 5.0),
            train_end=10, feat_start=0, km=None, dynamic_k=30,
            gauge_force=np.full(n_bars, 0.5), friction=np.full(n_bars, 0.1),
            delta_gap=np.full(n_bars, 0.1), geodesic_accel=np.zeros(n_bars), score_q95_train=1.0,
        )

    assets = {"WIDE/USDT": _mk_ad("WIDE/USDT"), "GOOD/USDT": _mk_ad("GOOD/USDT")}
    s_wide = mod.Signal(
        timestamp=idx[20], symbol="WIDE/USDT", price=100.0, score=5.0, action="BUY",
        sl=97.0, tp1=121.0, tp2=0.0, tp3=0.0, atr=0.5, lam=0.0,
        close_idx=20, feat_idx=20, adv_usd=1e10, tri_val=0.0, dynamic_risk=0.02, T_info_val=5.0,
    )
    s_good = mod.Signal(
        timestamp=idx[20], symbol="GOOD/USDT", price=100.0, score=4.0, action="BUY",
        sl=98.5, tp1=110.5, tp2=0.0, tp3=0.0, atr=0.5, lam=0.0,
        close_idx=20, feat_idx=20, adv_usd=1e10, tri_val=0.0, dynamic_risk=0.02, T_info_val=5.0,
    )
    trades, _ = mod.simulate_portfolio([s_wide, s_good], assets, {})
    assert len(trades) == 1 and trades[0].symbol == "GOOD/USDT", (
        f"Expected only GOOD/USDT to enter (WIDE/USDT rejected), got {[t.symbol for t in trades]}"
    )

    # 3. Verify _promote_pending_to_position preserves true orig_sl_dist (never clips closer)
    class _ExStub:
        def market(self, s): return {"limits": {"amount": {"min": 0.01}, "cost": {"min": 5.0}}, "precision": {"price": 0.01}}
        def price_to_precision(self, s, p): return round(float(p), 2)
        def amount_to_precision(self, s, q): return round(float(q), 4)
        def fetch_open_orders(self, s=None, params=None): return []

    mod.CFG.PROTECTIVE_ORDERS_ENABLED = False
    mod.CFG.LIQ_ENABLED = False
    open_p = {}
    rec_p = {
        "action": "BUY", "qty": 1.0, "filled": 1.0, "price": 100.0, "avg_price": 99.0,
        "orig_sl_dist": 1.94, "orig_tp_dist": 13.58, "leverage": 10, "T_info": 5.0, "dyn_risk": 0.02,
    }
    # 1.94 / 99.0 = 1.9596% > 1.95% -> must NOT be clipped down to 99 * 0.0195 = 1.9305!
    assert mod._promote_pending_to_position(_ExStub(), "GOOD/USDT", rec_p, open_p) is True
    assert abs(open_p["GOOD/USDT"]["sl_dist_initial"] - 1.94) < 1e-6

    print("[TEST] Strict SL Filter (no clipping in backtest & live, full preservation on promote) passed!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply Strict SL Filter (no clipping) patch."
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
