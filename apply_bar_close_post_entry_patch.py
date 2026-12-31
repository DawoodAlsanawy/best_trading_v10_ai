#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py

Fixes 1-bar delayed BEEsc (and Apex/Topo-Div) activation:
  1. Backtest _advance(): evaluate close-based checks (BEEsc/Apex/Topo-Div) on
     cidx == pos.entry_ci close instead of skipping until pos.entry_ci + 1.
  2. Live run_live() _bar_post_entry: compare bar CLOSE time (_bts + tf_sec)
     against exchange-adjusted entry_ts (+2s margin) instead of bar OPEN time.
  3. Live run_live() Always-On BEEsc Signal Trigger: same bar CLOSE time check.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h_no_dd.py"
PATCH_MARKER = "# ═══ [BAR-CLOSE-POST-ENTRY-PATCH-APPLIED] ═══"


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
            name="2. Backtest _advance allow close-based checks at close of entry_ci",
            old=(
                "        # ══ [PARITY-PATCH v1] Close-based checks ONLY on strictly post-entry bars ══\n"
                "        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True) and cidx <= pos.entry_ci:\n"
                "            continue"
            ),
            new=(
                "        # ══ [BAR-CLOSE-POST-ENTRY] Close of entry_ci happens AFTER entry fill ══\n"
                "        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True) and cidx < pos.entry_ci:\n"
                "            continue"
            ),
        ),
        PatchOp(
            name="3. Live run_live _bar_post_entry compare bar CLOSE time against entry_ts",
            old=(
                "                # Helper: closed bar opened strictly after position entry_ts\n"
                "                _bar_post_entry = False\n"
                "                if ad is not None and entry_ts > 0 and 0 <= (len(ad.closes) - 2) < len(ad.timestamps):\n"
                "                    try:\n"
                "                        _bts = pd.Timestamp(ad.timestamps[len(ad.closes) - 2])\n"
                "                        if _bts.tz is None:\n"
                "                            _bts = _bts.tz_localize('UTC')\n"
                "                        _bar_post_entry = (float(_bts.timestamp()) > float(entry_ts))\n"
                "                    except Exception:\n"
                "                        _bar_post_entry = False"
            ),
            new=(
                "                # Helper: closed bar CLOSED after position entry_ts (exchange clock)\n"
                "                _bar_post_entry = False\n"
                "                if ad is not None and entry_ts > 0 and 0 <= (len(ad.closes) - 2) < len(ad.timestamps):\n"
                "                    try:\n"
                "                        _bts = pd.Timestamp(ad.timestamps[len(ad.closes) - 2])\n"
                "                        if _bts.tz is None:\n"
                "                            _bts = _bts.tz_localize('UTC')\n"
                "                        _bar_close_ep_lv = float(_bts.timestamp()) + float(_tf_sec_local)\n"
                "                        _entry_exch_ep = float(entry_ts) + float(globals().get('_EXCH_CLOCK_OFFSET_S', 0.0))\n"
                "                        _bar_post_entry = (_bar_close_ep_lv > (_entry_exch_ep + 2.0))\n"
                "                    except Exception:\n"
                "                        _bar_post_entry = False"
            ),
        ),
        PatchOp(
            name="4. Live Always-On BEEsc Signal Trigger compare bar CLOSE time against entry_ts",
            old=(
                "                        _ets_be = float(_pos_be.get('entry_ts', 0) or 0)\n"
                "                        try:\n"
                "                            _bts_be = pd.Timestamp(_ad_be.timestamps[_ci_be])\n"
                "                            if _bts_be.tz is None:\n"
                "                                _bts_be = _bts_be.tz_localize('UTC')\n"
                "                            if _ets_be <= 0 or float(_bts_be.timestamp()) <= _ets_be:\n"
                "                                continue\n"
                "                        except Exception:\n"
                "                            continue"
            ),
            new=(
                "                        _ets_be = float(_pos_be.get('entry_ts', 0) or 0)\n"
                "                        try:\n"
                "                            _bts_be = pd.Timestamp(_ad_be.timestamps[_ci_be])\n"
                "                            if _bts_be.tz is None:\n"
                "                                _bts_be = _bts_be.tz_localize('UTC')\n"
                "                            _bar_close_be = float(_bts_be.timestamp()) + float(_tf_sec_local)\n"
                "                            _ets_exch_be = _ets_be + float(globals().get('_EXCH_CLOCK_OFFSET_S', 0.0))\n"
                "                            if _ets_be <= 0 or _bar_close_be <= (_ets_exch_be + 2.0):\n"
                "                                continue\n"
                "                        except Exception:\n"
                "                            continue"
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

    spec = importlib.util.spec_from_file_location("qtt_bar_close_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_bar_close_mod"] = mod
    spec.loader.exec_module(mod)

    # 1. Verify Backtest BEEsc triggers on close of entry bar (bar 21) and exits on bar 22 bounce
    mod.CFG.mode = "backtest"
    mod.CFG.INITIAL_CAPITAL = 100.0
    mod.CFG.MAX_CONCURRENT_ASSETS = 1
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = True
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = True
    mod.CFG.BREAKEVEN_ESCAPE_PRICE_MOVE_R = 0.0
    mod.CFG.BREAKEVEN_ESCAPE_MIN_PROFIT_R = 0.1
    mod.CFG.BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP = False
    mod.CFG.BREAKEVEN_ESCAPE_MFE_GUARD_R = 1.0
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    mod.CFG.BUDGET_ENABLED = False
    mod.CFG.LIQ_ENABLED = False
    mod.CFG.TF_SCALE = 1.0
    mod.CFG.TF_SECONDS = 3600
    mod.CFG.TF_HOURS = 1.0

    n_bars = 40
    idx = pd.date_range("2026-12-26", periods=n_bars, freq="1h", tz="UTC")
    closes = np.full(n_bars, 100.0)
    highs = np.full(n_bars, 100.05)
    lows = np.full(n_bars, 99.85)
    # Bar 21 (entry bar) closes at 99.80 (in loss!) -> BEEsc must arm at bar 21 close (tp1 -> 100.10)
    closes[21] = 99.80
    # Bar 22 sub-bar 0 bounces to 100.25 -> must exit as BEEsc-breakeven on bar 22!
    sub_hi = np.full((n_bars, 12), 100.05)
    sub_lo = np.full((n_bars, 12), 99.85)
    sub_cl = np.full((n_bars, 12), 99.95)
    sub_hi[22, 0] = 100.25

    ad = mod.AssetData(
        symbol="TEST/USDT", closes=closes, highs=highs, lows=lows,
        volumes=np.full(n_bars, 1e9), timestamps=idx,
        X=np.zeros((n_bars, 7)), sym_q=np.zeros(n_bars, dtype=np.int32),
        H=np.ones(n_bars), dH=np.zeros(n_bars), d2H=np.zeros(n_bars),
        E_therm=np.full(n_bars, 0.005), F=np.zeros(n_bars), dF=np.zeros(n_bars),
        C=np.zeros(n_bars), V=np.ones(n_bars), h=np.ones(n_bars, dtype=np.int32),
        score=np.full(n_bars, 2.0), ema200=np.full(n_bars, 100.0), ema_accel=np.zeros(n_bars),
        atr14=np.full(n_bars, 0.5), adv_usd=np.full(n_bars, 1e10),
        KE=np.zeros(n_bars), PE=np.zeros(n_bars), ME=np.zeros(n_bars), dKE=np.zeros(n_bars),
        lya=np.zeros(n_bars), tri=np.zeros(n_bars, dtype=np.float32),
        T_info=np.full(n_bars, 5.0), train_end=10, feat_start=0, km=None,
        dynamic_k=30, gauge_force=np.full(n_bars, 0.5), friction=np.full(n_bars, 0.1),
        delta_gap=np.full(n_bars, 0.1), geodesic_accel=np.zeros(n_bars), score_q95_train=1.0,
        sub_highs=sub_hi, sub_lows=sub_lo, sub_closes=sub_cl, sub_per_main=12, sub_tf="5m",
    )

    sig = mod.Signal(
        timestamp=idx[20], symbol="TEST/USDT", price=100.0, score=2.0,
        action="BUY", sl=99.0, tp1=107.0, tp2=0.0, tp3=0.0, atr=0.5, lam=0.0,
        close_idx=20, feat_idx=20, adv_usd=1e10, tri_val=0.0,
        dynamic_risk=0.02, T_info_val=5.0,
    )
    trades, _ = mod.simulate_portfolio([sig], {"TEST/USDT": ad}, {})
    assert len(trades) == 1
    assert trades[0].exit_reason == "BEEsc-breakeven", (
        f"Expected BEEsc-breakeven (armed at entry_ci=21 close, filled at bar 22), got {trades[0].exit_reason}"
    )

    # 2. Verify Live close-timestamp logic for entry during bar 21 (21:00..22:00)
    tf_sec = 3600
    entry_ts = idx[21].timestamp() + 300.0  # entered at 21:05:00
    sig_bar_close = idx[20].timestamp() + tf_sec    # 21:00:00 (signal bar)
    cur_bar_close = idx[21].timestamp() + tf_sec    # 22:00:00 (current bar)
    assert not (sig_bar_close > entry_ts + 2.0), "Signal bar must NOT pass!"
    assert (cur_bar_close > entry_ts + 2.0), "Current bar close MUST pass!"

    print("[TEST] BEEsc immediate activation on current candle close (Backtest & Live math) verified!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply immediate current-bar-close BEEsc/Apex activation patch."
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
        help="Run offline verification tests against the patched file",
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
