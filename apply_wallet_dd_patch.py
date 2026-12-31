#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py

Fixes live drawdown & peak calculation so it is strictly based on REALIZED
wallet balance (walletBalance), NEVER on unrealized PnL (marginBalance /
CCXT USDT['total']).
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
PATCH_MARKER = "# ═══ [WALLET-ONLY-DD-PATCH-APPLIED] ═══"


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
            name="2. Harden _lv_wallet_usdt to strictly exclude unrealized PnL",
            old=(
                "def _lv_wallet_usdt(bal, fallback=0.0) -> float:\n"
                "    # realized wallet balance (excludes unrealized PnL) ≙ backtest `capital` (realized equity)\n"
                "    try:\n"
                "        info = bal.get('info') or {}\n"
                "        for a in info.get('assets') or []:\n"
                "            if str(a.get('asset')) == 'USDT':\n"
                "                v = float(a.get('walletBalance') or 0.0)\n"
                "                if v > 0:\n"
                "                    return v\n"
                "        v = float(info.get('totalWalletBalance') or 0.0)\n"
                "        if v > 0:\n"
                "            return v\n"
                "        v = float((bal.get('USDT') or {}).get('total') or 0.0)\n"
                "        if v > 0:\n"
                "            return v\n"
                "    except Exception:\n"
                "        pass\n"
                "    return float(fallback)"
            ),
            new=(
                "def _lv_wallet_usdt(bal, fallback=0.0) -> float:\n"
                "    # Strictly realized wallet balance (excludes unrealized PnL) ≙ backtest `capital`\n"
                "    try:\n"
                "        info = bal.get('info')\n"
                "        if isinstance(info, list):\n"
                "            for a in info:\n"
                "                if isinstance(a, dict) and str(a.get('asset')) == 'USDT':\n"
                "                    for k in ('walletBalance', 'balance', 'crossWalletBalance'):\n"
                "                        if a.get(k) is not None:\n"
                "                            v = float(a.get(k) or 0.0)\n"
                "                            if v > 0:\n"
                "                                return v\n"
                "        elif isinstance(info, dict):\n"
                "            for a in info.get('assets') or []:\n"
                "                if isinstance(a, dict) and str(a.get('asset')) == 'USDT':\n"
                "                    if a.get('walletBalance') is not None:\n"
                "                        v = float(a.get('walletBalance') or 0.0)\n"
                "                        if v > 0:\n"
                "                            return v\n"
                "                    if a.get('marginBalance') is not None and a.get('unrealizedProfit') is not None:\n"
                "                        v = float(a['marginBalance']) - float(a['unrealizedProfit'])\n"
                "                        if v > 0:\n"
                "                            return v\n"
                "            v = float(info.get('totalWalletBalance') or 0.0)\n"
                "            if v > 0:\n"
                "                return v\n"
                "            if info.get('totalMarginBalance') is not None and info.get('totalUnrealizedProfit') is not None:\n"
                "                v = float(info['totalMarginBalance']) - float(info['totalUnrealizedProfit'])\n"
                "                if v > 0:\n"
                "                    return v\n"
                "        # Last-resort: subtract unrealized profit from CCXT total if available\n"
                "        tot = float((bal.get('USDT') or {}).get('total') or 0.0)\n"
                "        if tot > 0:\n"
                "            upnl = 0.0\n"
                "            if isinstance(info, dict) and info.get('totalUnrealizedProfit') is not None:\n"
                "                upnl = float(info.get('totalUnrealizedProfit') or 0.0)\n"
                "            return max(0.0, tot - upnl)\n"
                "    except Exception:\n"
                "        pass\n"
                "    return float(fallback)"
            ),
        ),
        PatchOp(
            name="3. run_live startup prefer realized walletBalance (_w0) over _tot0",
            old=(
                "            _LV_STATE['free'] = _free0\n"
                "            _LV_STATE['bal_ok'] = True\n"
                "            _init_wallet = _tot0 if _tot0 > 0 else (_w0 if _w0 > 0 else _free0)\n"
                "            if _init_fixed_cap <= 0:\n"
                "                _init_cap = _free0 if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free' else _w0"
            ),
            new=(
                "            _LV_STATE['free'] = _free0\n"
                "            _LV_STATE['bal_ok'] = True\n"
                "            _init_wallet = _w0 if _w0 > 0 else (_tot0 if _tot0 > 0 else _free0)\n"
                "            _LV_STATE['_wallet_now'] = _init_wallet\n"
                "            if _init_fixed_cap <= 0:\n"
                "                _init_cap = _free0 if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free' else _w0"
            ),
        ),
        PatchOp(
            name="4. run_live _kill_switch_check_auto use realized wallet balance",
            old=(
                "                # Automatic triggers (drawdown etc.)\n"
                "                _auto_kill, _auto_reason = _kill_switch_check_auto(\n"
                "                    cap_live=cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                    cap_peak=peak_cap_live,"
            ),
            new=(
                "                # Automatic triggers (drawdown etc.) — strictly realized wallet balance\n"
                "                _ks_wallet = float(_LV_STATE.get('_wallet_now') or (cap_live if 'cap_live' in dir() else _last_known_cap))\n"
                "                _auto_kill, _auto_reason = _kill_switch_check_auto(\n"
                "                    cap_live=_ks_wallet,\n"
                "                    cap_peak=peak_cap_live,"
            ),
        ),
        PatchOp(
            name="5. run_live main loop compute _wallet_now from realized walletBalance (not _bal_total)",
            old=(
                "                # ══ [LIVE-CAPITAL] استخدم LIVE_TRADING_CAPITAL إن كان مضبوطاً.\n"
                "                _bal_free = float(bal['USDT'].get('free') or 0)\n"
                "                _bal_total = float(bal['USDT'].get('total') or 0)\n"
                "                _fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0))\n"
                "                if _fixed_cap > 0:\n"
                "                    cap_live = _fixed_cap\n"
                "                else:\n"
                "                    # [LV03] backtest capital = realized equity. free margin shrinks with every\n"
                "                    # open position and faked a drawdown (and a smaller size) in live.\n"
                "                    if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free':\n"
                "                        cap_live = _bal_free\n"
                "                    else:\n"
                "                        cap_live = _lv_wallet_usdt(bal, fallback=_bal_free)\n"
                "                _LV_STATE['free'] = _bal_free\n"
                "                _LV_STATE['bal_ok'] = True\n"
                "                _last_known_cap = cap_live\n"
                "                # [FIX-C5] Track wallet separately for peak\n"
                "                _wallet_now = _bal_total if _bal_total > 0 else _bal_free\n"
                "                _LV_STATE['_wallet_now'] = _wallet_now\n"
                "                # [FIX-C5] Warn if --live-capital > wallet\n"
                "                if _fixed_cap > 0 and _bal_total > 0 and _fixed_cap > _bal_total * 1.1:\n"
                "                    log.warning(f\"[FIX-C5] --live-capital (${_fixed_cap:.2f}) > wallet (${_bal_total:.2f}) x1.1 — over-risk!\")"
            ),
            new=(
                "                # ══ [LIVE-CAPITAL] استخدم LIVE_TRADING_CAPITAL إن كان مضبوطاً.\n"
                "                _bal_free = float((bal.get('USDT') or {}).get('free') or 0)\n"
                "                _bal_wallet = _lv_wallet_usdt(bal, fallback=_bal_free)\n"
                "                _fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0))\n"
                "                if _fixed_cap > 0:\n"
                "                    cap_live = _fixed_cap\n"
                "                else:\n"
                "                    # [LV03] backtest capital = realized equity. free margin shrinks with every\n"
                "                    # open position and faked a drawdown (and a smaller size) in live.\n"
                "                    if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free':\n"
                "                        cap_live = _bal_free\n"
                "                    else:\n"
                "                        cap_live = _bal_wallet\n"
                "                _LV_STATE['free'] = _bal_free\n"
                "                _LV_STATE['bal_ok'] = True\n"
                "                _last_known_cap = cap_live\n"
                "                # [WALLET-DD] Strictly use realized walletBalance (excludes unrealized PnL) for peak & DD\n"
                "                _wallet_now = _bal_wallet if _bal_wallet > 0 else _bal_free\n"
                "                _LV_STATE['_wallet_now'] = _wallet_now\n"
                "                # [FIX-C5] Warn if --live-capital > wallet\n"
                "                if _fixed_cap > 0 and _wallet_now > 0 and _fixed_cap > _wallet_now * 1.1:\n"
                "                    log.warning(f\"[FIX-C5] --live-capital (${_fixed_cap:.2f}) > wallet (${_wallet_now:.2f}) x1.1 — over-risk!\")"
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

    spec = importlib.util.spec_from_file_location("qtt_wallet_dd_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_wallet_dd_mod"] = mod
    spec.loader.exec_module(mod)

    # 1. Unrealized loss (-$30) must NOT reduce _lv_wallet_usdt
    bal_loss = {
        "USDT": {"free": 50.0, "total": 70.0},  # marginBalance = 70
        "info": {
            "totalWalletBalance": "100.0",
            "totalMarginBalance": "70.0",
            "totalUnrealizedProfit": "-30.0",
            "assets": [{"asset": "USDT", "walletBalance": "100.0", "unrealizedProfit": "-30.0", "marginBalance": "70.0"}],
        },
    }
    assert abs(mod._lv_wallet_usdt(bal_loss) - 100.0) < 1e-9

    # 2. Unrealized profit (+$50) must NOT inflate _lv_wallet_usdt or peak_cap_live
    bal_gain = {
        "USDT": {"free": 120.0, "total": 150.0},
        "info": {
            "totalWalletBalance": "100.0",
            "totalMarginBalance": "150.0",
            "totalUnrealizedProfit": "50.0",
            "assets": [{"asset": "USDT", "walletBalance": "100.0", "unrealizedProfit": "50.0", "marginBalance": "150.0"}],
        },
    }
    assert abs(mod._lv_wallet_usdt(bal_gain) - 100.0) < 1e-9

    # 3. List-shaped info (/fapi/v2/balance)
    bal_list = {
        "USDT": {"free": 50.0, "total": 75.0},
        "info": [{"asset": "USDT", "balance": "100.0", "crossWalletBalance": "100.0", "crossUnPnl": "-25.0"}],
    }
    assert abs(mod._lv_wallet_usdt(bal_list) - 100.0) < 1e-9

    # 4. Fallback totalMarginBalance - totalUnrealizedProfit when walletBalance missing
    bal_fb = {
        "USDT": {"free": 50.0, "total": 70.0},
        "info": {"totalMarginBalance": "70.0", "totalUnrealizedProfit": "-30.0"},
    }
    assert abs(mod._lv_wallet_usdt(bal_fb) - 100.0) < 1e-9

    print("[TEST] _lv_wallet_usdt strictly returns realized walletBalance across all Binance shapes!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Make live peak & drawdown strictly use realized walletBalance (no unrealized PnL)."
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
