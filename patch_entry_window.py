#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_entry_window.py
---------------------
Applies Entry Candle Open Window Filter to the ORIGINAL file:
  trading_published_pro_1h_fixed_LV_v4_Emarketable.py

Blocks any trade entry once more than ENTRY_CANDLE_MAX_OPEN_AGE_S
(default: 3600s = 1 hour) has elapsed since the current candle opened.
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_E1h.py"
MARKER = "# ═══ [ENTRY-CANDLE-WINDOW-V1-APPLIED] ═══"
OLD_MARKERS = (
    "# ═══ [PARITY-PATCH-V1-APPLIED] ═══",
    "# ═══ [REV-BETTER-PRICE-V1-APPLIED] ═══",
    "# ═══ [LIVE-ONLY-PARITY-V1-APPLIED] ═══",
)


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_entry_window_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has ENTRY-CANDLE-WINDOW-V1 applied.")
    for om in OLD_MARKERS:
        if om in src:
            raise RuntimeError(
                f"Target has previous patch ({om}). "
                f"Please restore the ORIGINAL file first."
            )

    # ── 0. Top marker ──
    src = replace_once(
        src,
        "# ═══ [REV-SUBBAR-ENTRY-APPLIED] ═══",
        f"{MARKER}\n# ═══ [REV-SUBBAR-ENTRY-APPLIED] ═══",
        "top_marker",
    )

    # ── 1. Config fields ──
    src = replace_once(
        src,
        "    ENTRY_MARKETABLE_BUFFER_BPS: float = 150.0\n\nCFG = Config()",
        """    ENTRY_MARKETABLE_BUFFER_BPS: float = 150.0
    # ══ [ENTRY-CANDLE-WINDOW FILTER] ══
    ENTRY_CANDLE_FILTER_ENABLED: bool = True
    ENTRY_CANDLE_MAX_OPEN_AGE_S: float = 3600.0   # 1 hour from candle open
    ENTRY_CANDLE_FILTER_BACKTEST: bool = True     # Also bound backtest sub-bar fills

CFG = Config()""",
        "config_fields",
    )

    # ── 2. Helper functions right above precompute_entry_fills ──
    src = replace_once(
        src,
        "def precompute_entry_fills(assets, signals, max_wait_bars, pen_bps,",
        """def _entry_candle_open_epoch(sig, ad=None) -> float:
    \"\"\"UTC epoch seconds when the current (entry) candle opened.\"\"\"
    try:
        _ts = pd.Timestamp(getattr(sig, 'timestamp', None))
        if _ts is None or pd.isna(_ts):
            return 0.0
        if _ts.tz is None:
            _ts = _ts.tz_localize('UTC')
        _sig_open = float(_ts.timestamp())
    except Exception:
        return 0.0
    _tf_sec = float(CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600)
    _expected_open = _sig_open + _tf_sec
    if ad is not None and len(getattr(ad, 'timestamps', [])) >= 1:
        try:
            _last_ts = pd.Timestamp(ad.timestamps[-1])
            if _last_ts.tz is None:
                _last_ts = _last_ts.tz_localize('UTC')
            _last_ep = float(_last_ts.timestamp())
            if _last_ep >= _expected_open - 1.0:
                return _last_ep
        except Exception:
            pass
    return _expected_open


def _entry_candle_window_check(sig, ad=None, now_ts=None) -> Tuple[bool, float, float]:
    \"\"\"Return (allowed, elapsed_s, remaining_s) since current candle opened.\"\"\"
    if not getattr(CFG, 'ENTRY_CANDLE_FILTER_ENABLED', True):
        return True, 0.0, 1e9
    _max_s = float(getattr(CFG, 'ENTRY_CANDLE_MAX_OPEN_AGE_S', 3600.0) or 0.0)
    if _max_s <= 0.0:
        return True, 0.0, 1e9
    _open_ep = _entry_candle_open_epoch(sig, ad)
    if _open_ep <= 0.0:
        return True, 0.0, _max_s
    _now = float(now_ts if now_ts is not None else time.time())
    _elapsed = max(0.0, _now - _open_ep)
    _remaining = _max_s - _elapsed
    return (_elapsed <= _max_s), _elapsed, _remaining


def precompute_entry_fills(assets, signals, max_wait_bars, pen_bps,""",
        "add_entry_window_helpers",
    )

    # ── 3. Backtest: enforce window on sub-bars in precompute_entry_fills ──
    old_bt_stage1 = """            stage1_fill = None
            for bar in range(first_bar, stage1_last):"""
    new_bt_stage1 = """            stage1_fill = None
            _ec_bt_active = (
                getattr(CFG, 'ENTRY_CANDLE_FILTER_ENABLED', True)
                and getattr(CFG, 'ENTRY_CANDLE_FILTER_BACKTEST', True)
                and float(getattr(CFG, 'ENTRY_CANDLE_MAX_OPEN_AGE_S', 3600.0) or 0.0) > 0.0
                and ad.sub_lows is not None and ad.sub_highs is not None
                and ad.sub_per_main >= 2
                and first_bar < n_bars
            )
            _ec_sub_capped = False
            if _ec_bt_active:
                _tf_s_ec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                _sub_s_ec = max(1, int(_tf_s_ec // max(int(ad.sub_per_main), 1)))
                _max_sub_ec = max(
                    1,
                    int(np.floor(float(CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S) / _sub_s_ec)),
                )
                if _max_sub_ec < (stage1_last - first_bar) * int(ad.sub_per_main):
                    _ec_sub_capped = True
                    _sub_seen_ec = 0
                    for bar in range(first_bar, stage1_last):
                        for _j_ec in range(int(ad.sub_per_main)):
                            if _sub_seen_ec >= _max_sub_ec:
                                break
                            _sub_seen_ec += 1
                            _sh_ec = ad.sub_highs[bar, _j_ec]
                            _sl_ec = ad.sub_lows[bar, _j_ec]
                            if not (np.isfinite(_sh_ec) and np.isfinite(_sl_ec)):
                                continue
                            if sig.action == "BUY" and _sl_ec <= target0:
                                stage1_fill = (bar, target0)
                                break
                            if sig.action == "SELL" and _sh_ec >= target0:
                                stage1_fill = (bar, target0)
                                break
                        if stage1_fill is not None or _sub_seen_ec >= _max_sub_ec:
                            break
                    if stage1_fill is None:
                        result[sig_i] = None
                        continue

            for bar in (range(0, 0) if _ec_sub_capped else range(first_bar, stage1_last)):"""

    src = replace_once(src, old_bt_stage1, new_bt_stage1, "backtest_entry_window_subbars")

    # ── 4. place_pending_entry: hard block past window + cap timeout_s ──
    src = replace_once(
        src,
        """def place_pending_entry(exchange, sym: str, side: str, qty: float,
                        sig, timeout_s: float, leverage: int,
                        ad=None,
                        explicit_target: Optional[float] = None
                        ) -> Optional[Dict]:
    \"\"\"
    Place a single Post-Only order and register it as pending (non-blocking).
    Returns the pending record or None on failure.
    \"\"\"""",
        """def place_pending_entry(exchange, sym: str, side: str, qty: float,
                        sig, timeout_s: float, leverage: int,
                        ad=None,
                        explicit_target: Optional[float] = None
                        ) -> Optional[Dict]:
    \"\"\"
    Place a single Post-Only order and register it as pending (non-blocking).
    Returns the pending record or None on failure.
    \"\"\"
    _ec_ok, _ec_elapsed, _ec_rem = _entry_candle_window_check(sig, ad)
    if not _ec_ok:
        log.info(
            f"[EntryWindow] {sym} {sig.action} blocked in place_pending_entry: "
            f"{_ec_elapsed:.0f}s elapsed since candle open "
            f"(> {CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S:.0f}s)"
        )
        return None""",
        "place_pending_entry_guard",
    )

    src = replace_once(
        src,
        """    # ══ [UNIFIED] اضبط المهلة على Stage 1 إن كان المنطق مفعّلاً ══
    if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
        _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars_u = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        timeout_s = float(_stage1_bars_u * _tf_sec_u)""",
        """    # ══ [UNIFIED] اضبط المهلة على Stage 1 إن كان المنطق مفعّلاً ══
    if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
        _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars_u = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        timeout_s = float(_stage1_bars_u * _tf_sec_u)

    if getattr(CFG, 'ENTRY_CANDLE_FILTER_ENABLED', True) and _ec_rem < timeout_s:
        timeout_s = max(1.0, float(_ec_rem))""",
        "place_pending_entry_cap_timeout",
    )

    # ── 5. run_live: block & consume any signal past window from candle open ──
    src = replace_once(
        src,
        """                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue""",
        """                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    _ec_ok, _ec_elapsed, _ec_rem = _entry_candle_window_check(
                        sig, assets.get(sym)
                    )
                    if not _ec_ok:
                        _mark_live_signal_consumed(sym, sig)
                        _save_live_consumed_signals()
                        log.info(
                            f"[EntryWindow] {sym} {sig.action} blocked "
                            f"({_ec_elapsed:.0f}s > {CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S:.0f}s "
                            f"since candle open)"
                        )
                        continue""",
        "run_live_entry_window_filter",
    )

    # ── 6. main(): CLI options for duration ──
    src = replace_once(
        src,
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    args = p.parse_args()""",
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    p.add_argument("--entry-window-mins", type=float, default=None,
                   help="Max minutes after candle open allowed for entry (default: 60)")
    p.add_argument("--entry-window-secs", type=float, default=None,
                   help="Max seconds after candle open allowed for entry (overrides mins)")
    p.add_argument("--no-entry-window", action="store_true",
                   help="Disable entry-candle-open time window filter")
    p.add_argument("--no-entry-window-backtest", action="store_true",
                   help="Apply entry-candle-open window filter to Live only")
    args = p.parse_args()""",
        "main_cli_entry_window",
    )

    src = replace_once(
        src,
        """    CFG.mode = args.mode
    CFG.api_key = args.api_key
    CFG.api_secret = args.api_secret""",
        """    CFG.mode = args.mode
    CFG.api_key = args.api_key
    CFG.api_secret = args.api_secret
    if getattr(args, "no_entry_window", False):
        CFG.ENTRY_CANDLE_FILTER_ENABLED = False
        log.info("[EntryWindow] DISABLED")
    else:
        if getattr(args, "entry_window_mins", None) is not None:
            CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S = float(args.entry_window_mins) * 60.0
        if getattr(args, "entry_window_secs", None) is not None:
            CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S = float(args.entry_window_secs)
        if getattr(args, "no_entry_window_backtest", False):
            CFG.ENTRY_CANDLE_FILTER_BACKTEST = False
        log.info(
            f"[EntryWindow] ENABLED max_age={CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S:.0f}s "
            f"({CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S/60:.1f}m) | "
            f"backtest={CFG.ENTRY_CANDLE_FILTER_BACKTEST}"
        )""",
        "main_wire_entry_window",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Patch original script with Entry Candle Window Filter"
    )
    parser.add_argument("--target", default=TARGET_DEFAULT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.target):
        print(f"ERROR: Target not found: {args.target}", file=sys.stderr)
        sys.exit(1)

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_entry_window_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Entry-Window anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_orig_before_ew_{ts}"
    shutil.copy2(args.target, bak)
    tmp = f"{args.target}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(patched)
    os.replace(tmp, args.target)

    print(f"SUCCESS: Patched {args.target}")
    print(f"BACKUP : {bak}")
    print("AST    : Valid Python syntax verified.")


if __name__ == "__main__":
    main()
