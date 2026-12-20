#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #3: Strictly isolate --capital (CFG.INITIAL_CAPITAL) to backtest.

Verified against exact lines of trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py:
  - L1209 (_trade_log_init)
  - L4192..L4203 (compute_dynamic_leverage)
  - L17619..L17643 (_lv_load_peak / _lv_save_peak)
  - L21731..L21740 (_run_preflight_check)
  - L22277..L22280 (run_live startup cap & C0)
  - L22311..L22314 (_kill_switch_check_auto)
  - L22376..L22380 (_BG_REFRESH.maybe_start)
  - L23742..L23746 (_process_deferred_signals)
  - L24835 (main() args.capital)
  - L25573 (main() startup banner)
"""

import argparse
import os
import py_compile
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7.py"
PATCH_MARKER = "# ═══ [CAPITAL-ISOLATED-TO-BACKTEST-PATCH-APPLIED] ═══"


@dataclass
class PatchOp:
    name: str
    old: str
    new: str
    is_regex: bool = False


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
            name="2. _trade_log_init avoid logging backtest --capital in live/testnet",
            old=(
                "                'N': CFG.N, 'W': CFG.W, 'L': CFG.L,\n"
                "                'K_MAX': CFG.K_MAX, 'K_MIN': CFG.K_MIN,\n"
                "                'INITIAL_CAPITAL': CFG.INITIAL_CAPITAL,\n"
                "                'LEVERAGE_BASE': CFG.LEVERAGE_BASE,"
            ),
            new=(
                "                'N': CFG.N, 'W': CFG.W, 'L': CFG.L,\n"
                "                'K_MAX': CFG.K_MAX, 'K_MIN': CFG.K_MIN,\n"
                "                'INITIAL_CAPITAL': (CFG.INITIAL_CAPITAL if mode == 'backtest' else (CFG.LIVE_TRADING_CAPITAL if CFG.LIVE_TRADING_CAPITAL > 0 else 'exchange_balance')),\n"
                "                'LEVERAGE_BASE': CFG.LEVERAGE_BASE,"
            ),
        ),
        PatchOp(
            name="3. compute_dynamic_leverage isolate live C0 from --capital",
            old=(
                "    # [FIX-C6 / PARITY-PATCH v1] Keep C0 anchored to INITIAL_CAPITAL when live_capital=0\n"
                "    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()\n"
                "    if _mode_c6 in ('live', 'testnet'):\n"
                "        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))\n"
                "        if _fixed_c6 > 0:\n"
                "            C0 = _fixed_c6\n"
                "        elif float(getattr(cfg, 'INITIAL_CAPITAL', 0.0)) > 0:\n"
                "            C0 = float(cfg.INITIAL_CAPITAL)\n"
                "        else:\n"
                "            C0 = max(float(capital), 1.0)\n"
                "    else:\n"
                "        C0 = cfg.INITIAL_CAPITAL"
            ),
            new=(
                "    # [LIVE-CAP-ISOLATION] Live/Testnet C0 uses --live-capital or persisted\n"
                "    # real initial exchange balance (_LV_STATE['live_c0']), NEVER --capital.\n"
                "    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()\n"
                "    if _mode_c6 in ('live', 'testnet'):\n"
                "        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))\n"
                "        _lv_st = globals().get('_LV_STATE') or {}\n"
                "        _live_c0 = float(_lv_st.get('live_c0') or 0.0)\n"
                "        if _fixed_c6 > 0:\n"
                "            C0 = _fixed_c6\n"
                "        elif _live_c0 > 0:\n"
                "            C0 = _live_c0\n"
                "        else:\n"
                "            C0 = max(float(capital), 1.0)\n"
                "    else:\n"
                "        C0 = cfg.INITIAL_CAPITAL"
            ),
        ),
        PatchOp(
            name="4. _lv_load_peak & _lv_save_peak never depend on CFG.INITIAL_CAPITAL",
            old=(
                "def _lv_load_peak(mode) -> float:\n"
                "    try:\n"
                "        with open(_lv_peak_path(mode)) as f:\n"
                "            d = json.load(f)\n"
                "        _saved_cap0 = d.get('initial_capital')\n"
                "        _cur_cap0 = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or CFG.INITIAL_CAPITAL)\n"
                "        if _saved_cap0 is not None and float(_saved_cap0) > 0 and _cur_cap0 > 0:\n"
                "            if abs(float(_saved_cap0) - _cur_cap0) / max(_cur_cap0, 1e-9) > 0.25:\n"
                "                log.warning(\n"
                "                    f\"[Peak] Capital changed (${float(_saved_cap0):.2f} -> ${_cur_cap0:.2f}) \"\n"
                "                    f\"— resetting stale peak\"\n"
                "                )\n"
                "                return 0.0\n"
                "        return float(d.get('peak') or 0.0)\n"
                "    except Exception:\n"
                "        return 0.0\n"
                "\n"
                "\n"
                "def _lv_save_peak(mode, peak) -> None:\n"
                "    _cur_cap0 = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or CFG.INITIAL_CAPITAL)\n"
                "    _lv_save_state(_lv_peak_path(mode), {\n"
                "        'peak': float(peak),\n"
                "        'initial_capital': _cur_cap0,\n"
                "        'ts': time.time(),\n"
                "    })"
            ),
            new=(
                "def _lv_load_peak(mode) -> float:\n"
                "    try:\n"
                "        with open(_lv_peak_path(mode)) as f:\n"
                "            d = json.load(f)\n"
                "        _fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or 0.0)\n"
                "        _saved_c0 = d.get('live_c0') or d.get('initial_capital')\n"
                "        if _fixed_cap > 0:\n"
                "            _LV_STATE['live_c0'] = _fixed_cap\n"
                "            _saved_fixed = d.get('live_trading_capital')\n"
                "            if _saved_fixed is not None and float(_saved_fixed) > 0:\n"
                "                if abs(float(_saved_fixed) - _fixed_cap) / max(_fixed_cap, 1e-9) > 0.25:\n"
                "                    log.warning(\n"
                "                        f\"[Peak] --live-capital changed (${float(_saved_fixed):.2f} -> ${_fixed_cap:.2f}) \"\n"
                "                        f\"— resetting stale peak\"\n"
                "                    )\n"
                "                    return 0.0\n"
                "        elif _saved_c0 is not None and float(_saved_c0) > 0:\n"
                "            if float(_LV_STATE.get('live_c0') or 0.0) <= 0.0:\n"
                "                _LV_STATE['live_c0'] = float(_saved_c0)\n"
                "        return float(d.get('peak') or 0.0)\n"
                "    except Exception:\n"
                "        return 0.0\n"
                "\n"
                "\n"
                "def _lv_save_peak(mode, peak) -> None:\n"
                "    _fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or 0.0)\n"
                "    _c0 = float(_LV_STATE.get('live_c0') or (_fixed_cap if _fixed_cap > 0 else peak))\n"
                "    _lv_save_state(_lv_peak_path(mode), {\n"
                "        'peak': float(peak),\n"
                "        'live_c0': _c0,\n"
                "        'live_trading_capital': _fixed_cap,\n"
                "        'ts': time.time(),\n"
                "    })"
            ),
        ),
        PatchOp(
            name="5. _run_preflight_check use exchange balance instead of --capital",
            old=(
                "    # 2. Balance & API auth\n"
                "    cap_avail = float(cfg.LIVE_TRADING_CAPITAL or cfg.INITIAL_CAPITAL)\n"
                "    try:\n"
                "        bal = exchange.fetch_balance()\n"
                "        free_b = float((bal.get('USDT') or {}).get('free') or 0.0)\n"
                "        tot_b = float((bal.get('USDT') or {}).get('total') or 0.0)\n"
                "        wallet_b = _lv_wallet_usdt(bal, fallback=free_b)\n"
                "        print(f\"  2. Exchange Balance    : ✅ wallet=${wallet_b:.2f}, free=${free_b:.2f}, total=${tot_b:.2f}\")\n"
                "        if not cfg.LIVE_TRADING_CAPITAL or cfg.LIVE_TRADING_CAPITAL <= 0:\n"
                "            cap_avail = wallet_b"
            ),
            new=(
                "    # 2. Balance & API auth\n"
                "    cap_avail = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0) or 0.0)\n"
                "    try:\n"
                "        bal = exchange.fetch_balance()\n"
                "        free_b = float((bal.get('USDT') or {}).get('free') or 0.0)\n"
                "        tot_b = float((bal.get('USDT') or {}).get('total') or 0.0)\n"
                "        wallet_b = _lv_wallet_usdt(bal, fallback=free_b)\n"
                "        print(f\"  2. Exchange Balance    : ✅ wallet=${wallet_b:.2f}, free=${free_b:.2f}, total=${tot_b:.2f}\")\n"
                "        if cap_avail <= 0:\n"
                "            cap_avail = wallet_b"
            ),
        ),
        PatchOp(
            name="6. run_live initialize capital, peak, and C0 strictly from exchange balance",
            old=(
                r"    last_scan_time = time\.time\(\)[ \t]*\r?\n"
                r"    peak_cap_live = cfg\.INITIAL_CAPITAL[ \t]*\r?\n"
                r"    # ══ \[Cap persistence\] last known good cap_live ══[ \t]*\r?\n"
                r"    _last_known_cap = float\(cfg\.INITIAL_CAPITAL\)"
            ),
            new=(
                "    last_scan_time = time.time()\n"
                "    _init_fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or 0.0)\n"
                "    _init_cap = _init_fixed_cap\n"
                "    _init_wallet = _init_fixed_cap\n"
                "    _saved_pk0 = _lv_load_peak(cfg.mode)\n"
                "    for _b_try in range(3):\n"
                "        try:\n"
                "            _bal0 = _safe_api_call(exchange, 'fetch_balance', weight=5.0)\n"
                "            _free0 = float((_bal0.get('USDT') or {}).get('free') or 0.0)\n"
                "            _tot0 = float((_bal0.get('USDT') or {}).get('total') or 0.0)\n"
                "            _w0 = _lv_wallet_usdt(_bal0, fallback=_free0)\n"
                "            _LV_STATE['free'] = _free0\n"
                "            _LV_STATE['bal_ok'] = True\n"
                "            _init_wallet = _tot0 if _tot0 > 0 else (_w0 if _w0 > 0 else _free0)\n"
                "            if _init_fixed_cap <= 0:\n"
                "                _init_cap = _free0 if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free' else _w0\n"
                "            break\n"
                "        except Exception as _be0:\n"
                "            log.warning(f\"[LiveCap] startup balance fetch attempt {_b_try+1}/3 failed: {_be0}\")\n"
                "            time.sleep(1.0)\n"
                "    if _init_cap <= 0:\n"
                "        _init_cap = max(_init_wallet, _saved_pk0, 1.0)\n"
                "    if float(_LV_STATE.get('live_c0') or 0.0) <= 0.0:\n"
                "        _LV_STATE['live_c0'] = float(_init_fixed_cap if _init_fixed_cap > 0 else (_init_wallet if _init_wallet > 0 else _init_cap))\n"
                "    peak_cap_live = max(_saved_pk0, _init_wallet if _init_wallet > 0 else _init_cap)\n"
                "    _LV_STATE['peak_init'] = True\n"
                "    _lv_save_peak(cfg.mode, peak_cap_live)\n"
                "    cap_live = float(_init_cap)\n"
                "    _last_known_cap = float(_init_cap)\n"
                "    log.info(\n"
                "        f\"[LiveCap] Exchange-initialized: cap=${cap_live:.2f} | \"\n"
                "        f\"C0=${_LV_STATE['live_c0']:.2f} | peak=${peak_cap_live:.2f} \"\n"
                "        f\"(--capital ignored in {cfg.mode})\"\n"
                "    )"
            ),
            is_regex=True,
        ),
        PatchOp(
            name="7. run_live _kill_switch_check_auto fallback use _last_known_cap",
            old=(
                "                # Automatic triggers (drawdown etc.)\n"
                "                _auto_kill, _auto_reason = _kill_switch_check_auto(\n"
                "                    cap_live=cap_live if 'cap_live' in dir() else cfg.INITIAL_CAPITAL,\n"
                "                    cap_peak=peak_cap_live,"
            ),
            new=(
                "                # Automatic triggers (drawdown etc.)\n"
                "                _auto_kill, _auto_reason = _kill_switch_check_auto(\n"
                "                    cap_live=cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                    cap_peak=peak_cap_live,"
            ),
        ),
        PatchOp(
            name="8. run_live _BG_REFRESH fallback use _last_known_cap",
            old=(
                "                    _BG_REFRESH.maybe_start(\n"
                "                        cfg, cached_data, assets,\n"
                "                        cap_live if 'cap_live' in dir() else cfg.INITIAL_CAPITAL,\n"
                "                        CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600,\n"
                "                    )"
            ),
            new=(
                "                    _BG_REFRESH.maybe_start(\n"
                "                        cfg, cached_data, assets,\n"
                "                        cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                        CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600,\n"
                "                    )"
            ),
        ),
        PatchOp(
            name="9. run_live _process_deferred_signals fallback use _last_known_cap",
            old=(
                "            try:\n"
                "                _process_deferred_signals(\n"
                "                    exchange, open_pos_live, assets,\n"
                "                    cap_live if 'cap_live' in dir() else cfg.INITIAL_CAPITAL,\n"
                "                    peak_cap_live, corr_cache,\n"
                "                )"
            ),
            new=(
                "            try:\n"
                "                _process_deferred_signals(\n"
                "                    exchange, open_pos_live, assets,\n"
                "                    cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                    peak_cap_live, corr_cache,\n"
                "                )"
            ),
        ),
        PatchOp(
            name="10. main() apply --capital ONLY in backtest mode",
            old="    if args.capital   is not None: CFG.INITIAL_CAPITAL = args.capital",
            new=(
                "    if args.capital is not None:\n"
                "        if CFG.mode == \"backtest\":\n"
                "            CFG.INITIAL_CAPITAL = args.capital\n"
                "        else:\n"
                "            log.info(\n"
                "                f\"[Capital] --capital={args.capital} ignored in {CFG.mode} mode \"\n"
                "                f\"(backtest only; live uses exchange balance or --live-capital)\"\n"
                "            )"
            ),
        ),
        PatchOp(
            name="11. main() startup banner show Exchange Balance in live/testnet",
            old=(
                "    print(f\"║  الوضع: {CFG.mode.upper():10s}  |  رأس المال: ${CFG.INITIAL_CAPITAL:.2f}              ║\")"
            ),
            new=(
                "    _cap_banner = (\n"
                "        f\"${CFG.INITIAL_CAPITAL:.2f}\" if CFG.mode == \"backtest\"\n"
                "        else (f\"LiveCap=${CFG.LIVE_TRADING_CAPITAL:.2f}\" if CFG.LIVE_TRADING_CAPITAL > 0 else \"Exchange Balance (Auto)\")\n"
                "    )\n"
                "    print(f\"║  الوضع: {CFG.mode.upper():10s}  |  رأس المال: {_cap_banner:22s} ║\")"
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
        if op.is_regex:
            matches = list(re.finditer(op.old, src))
            cnt = len(matches)
        else:
            cnt = src.count(op.old)
        if cnt != 1:
            raise RuntimeError(
                f"Anchor mismatch in '{op.name}': expected 1 occurrence, found {cnt}."
            )

    patched = src
    for op in patches:
        if op.is_regex:
            patched = re.sub(op.old, lambda _m, _n=op.new: _n, patched, count=1)
        else:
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
    import tempfile

    spec = importlib.util.spec_from_file_location("qtt_cap_iso_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_cap_iso_mod"] = mod
    spec.loader.exec_module(mod)

    # 1. compute_dynamic_leverage ignores INITIAL_CAPITAL in live/testnet
    mod.CFG.mode = "live"
    mod.CFG.LIVE_TRADING_CAPITAL = 0.0
    mod.CFG.LEVERAGE_BASE = 50.0
    mod.CFG.LEVERAGE_MIN = 5
    mod.CFG.LEVERAGE_MAX = 50
    mod._LV_STATE["live_c0"] = 400.0

    mod.CFG.INITIAL_CAPITAL = 10.0
    lev_a = mod.compute_dynamic_leverage(400.0, mod.CFG)
    mod.CFG.INITIAL_CAPITAL = 50000.0
    lev_b = mod.compute_dynamic_leverage(400.0, mod.CFG)
    assert lev_a == 50 and lev_b == 50, f"Expected lev=50 independent of --capital, got {lev_a}, {lev_b}"

    # 2. Backtest mode STILL uses INITIAL_CAPITAL
    mod.CFG.mode = "backtest"
    mod.CFG.INITIAL_CAPITAL = 20.0
    lev_bt = mod.compute_dynamic_leverage(2000.0, mod.CFG)
    assert lev_bt == 5, f"Expected backtest lev=5 at 100x growth, got {lev_bt}"

    # 3. _lv_load_peak / _lv_save_peak never reset due to --capital changes
    mod.CFG.mode = "live"
    with tempfile.TemporaryDirectory() as tmpd:
        old_cwd = os.getcwd()
        os.chdir(tmpd)
        try:
            mod._LV_STATE["live_c0"] = 350.0
            mod._lv_save_peak("live", 420.0)
            mod.CFG.INITIAL_CAPITAL = 1.0
            assert abs(mod._lv_load_peak("live") - 420.0) < 1e-9
            mod.CFG.INITIAL_CAPITAL = 999999.0
            assert abs(mod._lv_load_peak("live") - 420.0) < 1e-9
            mod._LV_STATE["live_c0"] = 0.0
            mod._lv_load_peak("live")
            assert abs(mod._lv_STATE["live_c0"] - 350.0) < 1e-9
        finally:
            os.chdir(old_cwd)

    print("[TEST] --capital strictly isolated to backtest; live C0 & peak completely immune!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply focused --capital isolation patch (backtest-only)."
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
