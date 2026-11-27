#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script #7: Fix BEEsc in Live mode.

Fixes:
  1. _sync_protective_orders & _lv_ensure_protection: check BOTH SL and TP
     changes so modifying pos['tp1'] (BEEsc / OppTP) actually cancels the old
     partial/full TPs on Binance and places TAKE_PROFIT_MARKET @ entry+0.1R.
  2. Move [BREAKEVEN ESCAPE — Signal Trigger — Live] outside the maxcon gate
     (always-on whenever open_pos_live is non-empty, just like OppTP) and add
     post-entry bar + live loss-zone + _signal_sl_above_beesc guards.
  3. Label exchange-side TP exits as 'BEEsc-breakeven' when _be_esc_done=True.

Usage:
  python patch_live_beesc_fix.py --dry-run
  python patch_live_beesc_fix.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [LIVE-BEESC-FIX-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_published_pro_1h_fixed_LV_v4.py",
        "trading_published_pro_1h_fixed.py",
        "trading_published_pro_1h.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_published_pro_1h_fixed_LV_v4.py"


def apply_patch(target_path: str, dry_run: bool = False) -> None:
    if not os.path.exists(target_path):
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[OK] Patch already applied ({PATCH_MARKER} found). Nothing to do.")
        return

    replacements = [
        (
            "patch marker 7",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),
        (
            "_sync_protective_orders check TP changes too",
            r'''        # Only resync if SL moved meaningfully
        step = float(getattr(CFG, 'PROTECTIVE_SYNC_MIN_STEP_FRAC', 0.001))
        if (new_sl > 0 and old_sl > 0
                and abs(new_sl - old_sl) / max(old_sl, 1e-12) < step):
            return True''',
            r'''        # Resync if EITHER SL or TP moved meaningfully (needed by BEEsc & OppTP)
        step = float(getattr(CFG, 'PROTECTIVE_SYNC_MIN_STEP_FRAC', 0.001))
        _sl_unchanged = (
            new_sl > 0 and old_sl > 0
            and abs(new_sl - old_sl) / max(old_sl, 1e-12) < step
        )
        _tp_unchanged = (
            new_tp > 0 and old_tp > 0
            and abs(new_tp - old_tp) / max(old_tp, 1e-12) < step
        )
        if _sl_unchanged and _tp_unchanged:
            return True''',
        ),
        (
            "_lv_ensure_protection check _prot_last_tp too",
            r'''    last = pos.get('_prot_last_sl')
    stale = (last is None) or abs(float(pos.get('sl') or 0.0) - float(last)) > 1e-9 * max(float(pos.get('sl') or 1.0), 1.0)''',
            r'''    last = pos.get('_prot_last_sl')
    last_tp = pos.get('_prot_last_tp')
    stale = (
        (last is None)
        or (last_tp is None)
        or abs(float(pos.get('sl') or 0.0) - float(last)) > 1e-9 * max(float(pos.get('sl') or 1.0), 1.0)
        or abs(float(pos.get('tp1') or 0.0) - float(last_tp)) > 1e-9 * max(float(pos.get('tp1') or 1.0), 1.0)
    )''',
        ),
        (
            "_lv_on_exchange_closed label BEEsc-breakeven",
            r'''        if tp > 0 and ((pos['action'] == 'BUY' and px >= tp * 0.999)
                       or (pos['action'] == 'SELL' and px <= tp * 1.001)):
            cls = "Hard TP"''',
            r'''        if tp > 0 and ((pos['action'] == 'BUY' and px >= tp * 0.999)
                       or (pos['action'] == 'SELL' and px <= tp * 1.001)):
            cls = "BEEsc-breakeven" if pos.get('_be_esc_done') else "Hard TP"''',
        ),
        (
            "run_live always-on BEEsc signal trigger",
            r'''            # ══ [OppTP] Always-on: adapt existing positions' TP ══
            # يُستدعى حتى لو كان open_pos_live ممتلئًا، لأن الهدف
            # هو إدارة المراكز القائمة لا فتح جديدة.
            if (getattr(CFG, 'OPP_TP_ENABLED', False)
                    and open_pos_live
                    and 'assets' in dir()
                    and assets):
                try:
                    _opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )
                    for _sig_o in _opp_sigs:
                        if _sig_o.symbol not in open_pos_live:
                            continue
                        _pos_o = open_pos_live[_sig_o.symbol]
                        if _pos_o.get('action') == _sig_o.action:
                            continue
                        _ad_o = assets.get(_sig_o.symbol)
                        if _ad_o is None:
                            continue
                        _maybe_adapt_tp_live(
                            _pos_o, _sig_o, _ad_o, exchange
                        )
                except Exception as _e:
                    log.debug(f"[OppTP] cycle hook error: {_e}")''',
            r'''            # ══ [OppTP] Always-on: adapt existing positions' TP ══
            # يُستدعى حتى لو كان open_pos_live ممتلئًا، لأن الهدف
            # هو إدارة المراكز القائمة لا فتح جديدة.
            if (getattr(CFG, 'OPP_TP_ENABLED', False)
                    and open_pos_live
                    and 'assets' in dir()
                    and assets):
                try:
                    _opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )
                    for _sig_o in _opp_sigs:
                        if _sig_o.symbol not in open_pos_live:
                            continue
                        _pos_o = open_pos_live[_sig_o.symbol]
                        if _pos_o.get('action') == _sig_o.action:
                            continue
                        _ad_o = assets.get(_sig_o.symbol)
                        if _ad_o is None:
                            continue
                        _maybe_adapt_tp_live(
                            _pos_o, _sig_o, _ad_o, exchange
                        )
                except Exception as _e:
                    log.debug(f"[OppTP] cycle hook error: {_e}")

            # ══ [BREAKEVEN ESCAPE — Always-On Signal Trigger — Live] ══
            if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                    and getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True)
                    and open_pos_live
                    and 'assets' in dir()
                    and assets):
                try:
                    _be_opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )
                    for _sig_be in _be_opp_sigs:
                        _be_sym = _sig_be.symbol
                        if _be_sym not in open_pos_live:
                            continue
                        _pos_be = open_pos_live[_be_sym]
                        if _pos_be.get('action') == _sig_be.action:
                            continue
                        if _pos_be.get('_be_esc_done') or _pos_be.get('_signal_sl_above_beesc'):
                            continue
                        _sl_d0_be = float(_pos_be.get('sl_dist_initial', 0) or 0)
                        if _sl_d0_be <= 0:
                            continue
                        _ad_be = assets.get(_be_sym)
                        if _ad_be is None or len(_ad_be.closes) < 2:
                            continue
                        _ci_be = len(_ad_be.closes) - 2
                        _ets_be = float(_pos_be.get('entry_ts', 0) or 0)
                        try:
                            _bts_be = pd.Timestamp(_ad_be.timestamps[_ci_be])
                            if _bts_be.tz is None:
                                _bts_be = _bts_be.tz_localize('UTC')
                            if _ets_be <= 0 or float(_bts_be.timestamp()) <= _ets_be:
                                continue
                        except Exception:
                            continue
                        try:
                            _tk_be = exchange.fetch_ticker(_be_sym)
                            _live_px_be = float(_tk_be.get('last') or 0)
                        except Exception:
                            _live_px_be = 0.0
                        if _live_px_be > 0:
                            if ((_pos_be['action'] == 'BUY' and _live_px_be >= float(_pos_be['entry']))
                                    or (_pos_be['action'] == 'SELL' and _live_px_be <= float(_pos_be['entry']))):
                                continue
                        _p_be = float(_ad_be.closes[_ci_be])
                        _be_trig, _be_rsn = _should_breakeven_escape(
                            _ad_be, _ci_be, _p_be,
                            _pos_be['action'], float(_pos_be['entry']),
                            _sl_d0_be, sig_opp=_sig_be,
                            pos=_pos_be,
                        )
                        if _be_trig:
                            _tp_new_be = _apply_breakeven_escape(
                                _pos_be['action'], float(_pos_be['entry']),
                                _sl_d0_be, float(_pos_be['tp1']),
                                bool(_pos_be.get('_partial_taken', False))
                            )
                            if _tp_new_be is not None:
                                _old_be = float(_pos_be['tp1'])
                                _pos_be['tp1'] = _tp_new_be
                                _pos_be['_be_esc_done'] = True
                                _pos_be['_be_orig_tp1'] = _old_be
                                if _pos_be['action'] == "BUY":
                                    _pos_be['_be_low'] = float(_p_be)
                                else:
                                    _pos_be['_be_high'] = float(_p_be)
                                log.info(
                                    f"[BEEsc-LV-Sig] {_be_sym} "
                                    f"{_pos_be['action']} "
                                    f"TP {_old_be:.6f} → {_tp_new_be:.6f} "
                                    f"({_be_rsn})"
                                )
                                try:
                                    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                        _sync_protective_orders(
                                            exchange, _be_sym, _pos_be)
                                except Exception:
                                    pass
                                try:
                                    _lv_save_state(state_file, open_pos_live)
                                except Exception:
                                    pass
                except Exception as _e:
                    log.debug(f"[BEEsc-LV-Sig] always-on hook error: {_e}")''',
        ),
        (
            "remove duplicate inner BEEsc signal trigger",
            r'''                # ══ [BREAKEVEN ESCAPE — Signal Trigger — Live] ══
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                        and open_pos_live):
                    for _sig_be in sigs:
                        if _sig_be.symbol not in open_pos_live:
                            continue
                        _pos_be = open_pos_live[_sig_be.symbol]
                        if _pos_be.get('action') == _sig_be.action:
                            continue
                        if _pos_be.get('_be_esc_done'):
                            continue
                        _sl_d0_be = float(_pos_be.get('sl_dist_initial', 0))
                        if _sl_d0_be <= 0:
                            continue
                        _ad_be = assets.get(_sig_be.symbol)
                        _ci_be = (max(0, len(_ad_be.closes) - 2)
                                  if _ad_be is not None
                                  else int(_sig_be.close_idx))
                        _p_be = (float(_ad_be.closes[_ci_be])
                                 if _ad_be is not None
                                 and 0 <= _ci_be < len(_ad_be.closes)
                                 else float(_sig_be.price))
                        _be_trig, _be_rsn = _should_breakeven_escape(
                            _ad_be, _ci_be, _p_be,
                            _pos_be['action'], float(_pos_be['entry']),
                            _sl_d0_be, sig_opp=_sig_be,
                            pos=_pos_be,   # ← MFE-guard
                        )
                        if _be_trig:
                            _tp_new_be = _apply_breakeven_escape(
                                _pos_be['action'], float(_pos_be['entry']),
                                _sl_d0_be, float(_pos_be['tp1']),
                                bool(_pos_be.get('_partial_taken', False))
                            )
                            if _tp_new_be is not None:
                                _old_be = float(_pos_be['tp1'])
                                _pos_be['tp1'] = _tp_new_be
                                _pos_be['_be_esc_done'] = True
                                _pos_be['_be_orig_tp1'] = _old_be
                                if _pos_be['action'] == "BUY":
                                    _pos_be['_be_low'] = float(_p_be)
                                else:
                                    _pos_be['_be_high'] = float(_p_be)
                                log.info(
                                    f"[BEEsc-LV-Sig] {_sig_be.symbol} "
                                    f"{_pos_be['action']} "
                                    f"TP {_old_be:.6f} → {_tp_new_be:.6f} "
                                    f"({_be_rsn})"
                                )
                                try:
                                    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                        _sync_protective_orders(
                                            exchange, _sig_be.symbol, _pos_be)
                                except Exception:
                                    pass
                                try:
                                    _lv_save_state(state_file, open_pos_live)
                                except Exception:
                                    pass''',
            "                # [BEEsc-LV-Sig] handled above (always-on)",
        ),
    ]

    for name, old, _ in replacements:
        cnt = src.count(old)
        if cnt != 1:
            print(
                f"[ERROR] Hunk '{name}' matched {cnt} times (expected 1). Aborting.",
                file=sys.stderr,
            )
            sys.exit(2)

    patched = src
    for name, old, new in replacements:
        patched = patched.replace(old, new, 1)
        print(f"[PATCH] Applied: {name}")

    if dry_run:
        print("[DRY-RUN] All hunks matched cleanly. No files were modified.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target_path}.bak_{ts}"
    shutil.copy2(target_path, backup_path)
    print(f"[BACKUP] Created: {backup_path}")

    tmp_path = f"{target_path}.patched.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(patched)
        py_compile.compile(tmp_path, doraise=True)
        os.replace(tmp_path, target_path)
        print(f"[SUCCESS] Patched & syntax-verified: {target_path}")
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        print(f"[ERROR] Verification failed, original file untouched: {e}", file=sys.stderr)
        sys.exit(3)


def main():
    parser = argparse.ArgumentParser(description="Fix BEEsc TP sync and always-on signal trigger in Live")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
