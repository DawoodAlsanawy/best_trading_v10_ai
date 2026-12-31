#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py

Adds Config.DD_RISK_CONTROL_ENABLED (default False) + CLI flags (--dd-risk /
--no-dd-risk) to disable drawdown-based risk & concurrency scaling across:
  1. _get_risk_multiplier() (Backtest simulate_portfolio & Live run_live)
  2. run_live() _soft_cap / effective_max concurrency reduction
  3. _mfal_portfolio_factor() R_dd term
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
PATCH_MARKER = "# ═══ [NO-DD-RISK-PATCH-APPLIED] ═══"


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
            name="2. Config add DD_RISK_CONTROL_ENABLED = False",
            old=(
                "    MAX_DRAWDOWN_HALT: float   = 1.00\n"
                "    REDUCED_RISK_MULT: float   = 0.25\n"
                "    REDUCED_RISK_MULT_50: float= 0.10\n"
                "    REDUCED_RISK_MULT_70: float= 0.05\n"
                "    DRAWDOWN_REDUCE_AT:  float = 0.15   # [ABL3c] 0.30 -> 0.15\n"
                "    DRAWDOWN_REDUCE_AT_50: float=0.30   # [ABL3c] 0.50 -> 0.30\n"
                "    DRAWDOWN_REDUCE_AT_70: float=0.50   # [ABL3c] 0.70 -> 0.50"
            ),
            new=(
                "    MAX_DRAWDOWN_HALT: float   = 1.00\n"
                "    REDUCED_RISK_MULT: float   = 0.25\n"
                "    REDUCED_RISK_MULT_50: float= 0.10\n"
                "    REDUCED_RISK_MULT_70: float= 0.05\n"
                "    DRAWDOWN_REDUCE_AT:  float = 0.15   # [ABL3c] 0.30 -> 0.15\n"
                "    DRAWDOWN_REDUCE_AT_50: float=0.30   # [ABL3c] 0.50 -> 0.30\n"
                "    DRAWDOWN_REDUCE_AT_70: float=0.50   # [ABL3c] 0.70 -> 0.50\n"
                "    DD_RISK_CONTROL_ENABLED: bool = False  # False = disable DD-based risk & soft-cap reduction"
            ),
        ),
        PatchOp(
            name="3. _get_risk_multiplier return 1.0 when DD_RISK_CONTROL_ENABLED=False",
            old=(
                "def _get_risk_multiplier(drawdown):\n"
                "    \"\"\"دائرة الحماية المتدرجة (من v5)\"\"\"\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_70: return CFG.REDUCED_RISK_MULT_70\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_50: return CFG.REDUCED_RISK_MULT_50\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT:    return CFG.REDUCED_RISK_MULT\n"
                "    return 1.0"
            ),
            new=(
                "def _get_risk_multiplier(drawdown):\n"
                "    \"\"\"دائرة الحماية المتدرجة (من v5)\"\"\"\n"
                "    if not getattr(CFG, 'DD_RISK_CONTROL_ENABLED', True):\n"
                "        return 1.0\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_70: return CFG.REDUCED_RISK_MULT_70\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_50: return CFG.REDUCED_RISK_MULT_50\n"
                "    if drawdown >= CFG.DRAWDOWN_REDUCE_AT:    return CFG.REDUCED_RISK_MULT\n"
                "    return 1.0"
            ),
        ),
        PatchOp(
            name="4. _mfal_portfolio_factor bypass R_dd when DD_RISK_CONTROL_ENABLED=False",
            old=(
                "        dd = (max(0.0, (peak_capital - capital) / peak_capital)\n"
                "              if peak_capital > 1e-9 else 0.0)\n"
                "        R_dd = float(np.exp(-3.0 * dd))"
            ),
            new=(
                "        if getattr(CFG, 'DD_RISK_CONTROL_ENABLED', True):\n"
                "            dd = (max(0.0, (peak_capital - capital) / peak_capital)\n"
                "                  if peak_capital > 1e-9 else 0.0)\n"
                "            R_dd = float(np.exp(-3.0 * dd))\n"
                "        else:\n"
                "            R_dd = 1.0"
            ),
        ),
        PatchOp(
            name="5. run_live bypass _soft_cap concurrency reduction when DD_RISK_CONTROL_ENABLED=False",
            old=(
                "            # منحنى متصل: 1.0 عند dd≤5% → 0.20 عند dd≥50%\n"
                "            if dd_live <= 0.05:\n"
                "                _soft_scale = 1.0\n"
                "            else:\n"
                "                _soft_scale = 1.0 - (dd_live - 0.05) * (0.80 / 0.45)\n"
                "                _soft_scale = max(0.20, min(1.0, _soft_scale))\n"
                "\n"
                "            _soft_cap = int(cfg.MAX_CONCURRENT_ASSETS * _soft_scale + 0.5)\n"
                "            _soft_cap = max(2, _soft_cap)   # أدنى ناعم: مقعدان\n"
                "\n"
                "            # ══ ضمان فتحة تعافٍ واحدة على الأقل ══\n"
                "            # إذا كان n_open < MAX، يبقى دائماً مقعد واحد متاح على الأقل،\n"
                "            # بغض النظر عن شدة الـ drawdown.\n"
                "            effective_max = min(\n"
                "                cfg.MAX_CONCURRENT_ASSETS,\n"
                "                max(_soft_cap, _n_open + 1)\n"
                "            )"
            ),
            new=(
                "            if not getattr(CFG, 'DD_RISK_CONTROL_ENABLED', True):\n"
                "                _soft_scale = 1.0\n"
                "                _soft_cap = int(cfg.MAX_CONCURRENT_ASSETS)\n"
                "                effective_max = int(cfg.MAX_CONCURRENT_ASSETS)\n"
                "            else:\n"
                "                # منحنى متصل: 1.0 عند dd≤5% → 0.20 عند dd≥50%\n"
                "                if dd_live <= 0.05:\n"
                "                    _soft_scale = 1.0\n"
                "                else:\n"
                "                    _soft_scale = 1.0 - (dd_live - 0.05) * (0.80 / 0.45)\n"
                "                    _soft_scale = max(0.20, min(1.0, _soft_scale))\n"
                "\n"
                "                _soft_cap = int(cfg.MAX_CONCURRENT_ASSETS * _soft_scale + 0.5)\n"
                "                _soft_cap = max(2, _soft_cap)   # أدنى ناعم: مقعدان\n"
                "\n"
                "                # ══ ضمان فتحة تعافٍ واحدة على الأقل ══\n"
                "                effective_max = min(\n"
                "                    cfg.MAX_CONCURRENT_ASSETS,\n"
                "                    max(_soft_cap, _n_open + 1)\n"
                "                )"
            ),
        ),
        PatchOp(
            name="6. run_live pre-discovery effective_max refresh respect DD_RISK_CONTROL_ENABLED",
            old=(
                "            # Refresh effective_max in case pending orders promoted/expired above\n"
                "            _n_open = len(open_pos_live)\n"
                "            if not (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
                "                    and getattr(CFG, 'REV_PARITY_NO_SOFTCAP', True)):\n"
                "                effective_max = min(cfg.MAX_CONCURRENT_ASSETS, max(_soft_cap, _n_open + 1))"
            ),
            new=(
                "            # Refresh effective_max in case pending orders promoted/expired above\n"
                "            _n_open = len(open_pos_live)\n"
                "            if not getattr(CFG, 'DD_RISK_CONTROL_ENABLED', True):\n"
                "                effective_max = int(cfg.MAX_CONCURRENT_ASSETS)\n"
                "            elif not (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
                "                      and getattr(CFG, 'REV_PARITY_NO_SOFTCAP', True)):\n"
                "                effective_max = min(cfg.MAX_CONCURRENT_ASSETS, max(_soft_cap, _n_open + 1))"
            ),
        ),
        PatchOp(
            name="7. CLI flags --no-dd-risk & --dd-risk",
            old=(
                "    p.add_argument(\"--no-budget\", action=\"store_true\",\n"
                "                   help=\"Disable portfolio risk budget (legacy per-trade sizing)\")"
            ),
            new=(
                "    p.add_argument(\"--no-budget\", action=\"store_true\",\n"
                "                   help=\"Disable portfolio risk budget (legacy per-trade sizing)\")\n"
                "    p.add_argument(\"--no-dd-risk\", action=\"store_true\",\n"
                "                   help=\"Disable DD-based risk & concurrency reduction (default: disabled)\")\n"
                "    p.add_argument(\"--dd-risk\", action=\"store_true\",\n"
                "                   help=\"Re-enable legacy DD-based risk & concurrency reduction\")"
            ),
        ),
        PatchOp(
            name="8. main() wire --dd-risk / --no-dd-risk",
            old="    if args.no_budget: CFG.BUDGET_ENABLED = False",
            new=(
                "    if args.no_budget: CFG.BUDGET_ENABLED = False\n"
                "    if getattr(args, \"dd_risk\", False):\n"
                "        CFG.DD_RISK_CONTROL_ENABLED = True\n"
                "        log.info(\"[DD-Risk] Legacy drawdown risk reduction ENABLED (--dd-risk)\")\n"
                "    elif getattr(args, \"no_dd_risk\", False) or not getattr(CFG, \"DD_RISK_CONTROL_ENABLED\", True):\n"
                "        CFG.DD_RISK_CONTROL_ENABLED = False\n"
                "        log.info(\"[DD-Risk] Drawdown risk & soft-cap reduction DISABLED (fixed 1.0x sizing)\")"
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

    spec = importlib.util.spec_from_file_location("qtt_no_dd_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_no_dd_mod"] = mod
    spec.loader.exec_module(mod)

    # 1. Verify default is disabled & _get_risk_multiplier returns 1.0 at all DDs
    assert mod.CFG.DD_RISK_CONTROL_ENABLED is False
    for dd in (0.0, 0.20, 0.40, 0.70):
        assert mod._get_risk_multiplier(dd) == 1.0

    # Verify toggling back on works
    mod.CFG.DD_RISK_CONTROL_ENABLED = True
    assert mod._get_risk_multiplier(0.20) == mod.CFG.REDUCED_RISK_MULT
    assert mod._get_risk_multiplier(0.40) == mod.CFG.REDUCED_RISK_MULT_50
    assert mod._get_risk_multiplier(0.70) == mod.CFG.REDUCED_RISK_MULT_70
    mod.CFG.DD_RISK_CONTROL_ENABLED = False

    # 2. Verify simulate_portfolio maintains full sizing even after a >25% drawdown
    mod.CFG.mode = "backtest"
    mod.CFG.INITIAL_CAPITAL = 100.0
    mod.CFG.CAPITAL_FLOOR = 0.15
    mod.CFG.MAX_CONCURRENT_ASSETS = 1
    mod.CFG.PORTFOLIO_HEAT_MAX = 0.025
    mod.CFG.MIN_RISK_PER_TRADE = 0.005
    mod.CFG.MAX_RISK_PER_TRADE = 0.030
    mod.CFG.BUDGET_ENABLED = True
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = True
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = False
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    mod.CFG.LIQ_ENABLED = False
    mod.CFG.SLOT_MARGIN_CAP_ENABLED = False
    mod.CFG.TF_SCALE = 1.0
    mod.CFG.TF_SECONDS = 3600
    mod.CFG.TF_HOURS = 1.0

    n_bars = 40
    idx = pd.date_range("2026-10-01", periods=n_bars, freq="1h", tz="UTC")
    closes = np.full(n_bars, 100.0)
    highs = np.full(n_bars, 100.1)
    lows = np.full(n_bars, 99.9)
    # Bar 22 hits SL deeply so equity drops ~30%+ (simulating >15% DD if big loss)
    lows[22] = 98.0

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
    )

    def _mk_sig(ci):
        return mod.Signal(
            timestamp=idx[ci], symbol="TEST/USDT", price=100.0, score=2.0,
            action="BUY", sl=99.0, tp1=107.0, tp2=0.0, tp3=0.0, atr=0.5, lam=0.0,
            close_idx=ci, feat_idx=ci, adv_usd=1e10, tri_val=0.0,
            dynamic_risk=0.025, T_info_val=5.0,
        )

    # First big trade loses ~25% (override heat for test), second trade is at >15% DD
    mod.CFG.PORTFOLIO_HEAT_MAX = 0.25
    mod.CFG.MAX_RISK_PER_TRADE = 0.25
    tr_off, _ = mod.simulate_portfolio([_mk_sig(20), _mk_sig(25)], {"TEST/USDT": ad}, {})
    assert len(tr_off) == 2
    assert abs(tr_off[1].dynamic_risk_used - tr_off[0].dynamic_risk_used) < 1e-4, (
        f"Expected unreduced risk after DD when disabled, got {tr_off[0].dynamic_risk_used} vs {tr_off[1].dynamic_risk_used}"
    )

    mod.CFG.DD_RISK_CONTROL_ENABLED = True
    tr_on, _ = mod.simulate_portfolio([_mk_sig(20), _mk_sig(25)], {"TEST/USDT": ad}, {})
    assert len(tr_on) == 2
    assert tr_on[1].dynamic_risk_used < tr_on[0].dynamic_risk_used * 0.5, (
        f"Expected reduced risk after DD when --dd-risk enabled, got {tr_on[0].dynamic_risk_used} vs {tr_on[1].dynamic_risk_used}"
    )

    print("[TEST] DD risk control disabled by default (1.0x sizing) & --dd-risk toggle verified!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply patch to disable DD-based risk & concurrency reduction (with --dd-risk toggle)."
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
