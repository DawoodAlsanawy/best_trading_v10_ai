#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fixes 4 critical live bugs revealed in the Testnet log:
  1. execute_post_only partial top-up was missing `params={'reduceOnly': True}`
     (which allowed an exit order to flip a closed SELL into a new BUY!).
  2. place_pending_entry logged create_order exceptions at DEBUG instead of WARNING,
     hiding Binance's exact error (-2027, -4005, -2019).
  3. _mp_spawn_guardian Plan-B now runs _lv_exit_precheck before exiting AND on
     -2022 ReduceOnly rejection (stops immediately if SL/TP already closed it).
  4. _lv_ensure_protection syncs position existence when STOP is not found,
     and run_live clamps qty to exchange market's `limits.amount.max`.

Usage:
  python patch_fix_reduceonly_and_guardian.py --dry-run
  python patch_fix_reduceonly_and_guardian.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [FIX-REDUCEONLY-GUARDIAN-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_2_published_pro_1h_v1_Emarket_v2.py",
        "trading_2_published_pro_1h_v1_Emarket.py",
        "trading_2_published_pro_1h_v1.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_2_published_pro_1h_v1_Emarket.py"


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
            "marker",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),

        # ── 1. CRITICAL: add reduceOnly to execute_post_only partial top-up ─
        (
            "execute_post_only partial top-up reduceOnly",
            r'''        # Optional market top-up for remainder
        if fill_ratio < 0.98 and fallback_market and remaining > 0:
            try:
                mp = last_ask if side == 'buy' else last_bid
                o = exchange.create_order(symbol, 'market', side, remaining)''',
            r'''        # Optional market top-up for remainder (MUST honor reduceOnly!)
        if fill_ratio < 0.98 and fallback_market and remaining > 0:
            try:
                mp = last_ask if side == 'buy' else last_bid
                _top_p = {'reduceOnly': True} if reduce_only else {}
                o = exchange.create_order(symbol, 'market', side, remaining, None, params=_top_p)''',
        ),

        # ── 2. Log exact Binance rejection reason in place_pending_entry ─
        (
            "place_pending_entry log rejection at WARNING",
            r'''        except Exception as e:
            log.debug(f"[Pending] {sym} GTX rejected @ {target:.6f}: {e}")
            return None''',
            r'''        except Exception as e:
            log.warning(f"[Pending] {sym} entry order rejected @ {target:.6f}: {e}")
            return None''',
        ),

        # ── 3. _lv_ensure_protection verifies position still exists when STOP missing ─
        (
            "_lv_ensure_protection check exchange position before re-place",
            r'''            if not has_sl:
                log.critical(
                    f"[Prot] {sym} STOP order NOT FOUND on exchange "
                    f"-- re-placing"
                )
                stale = True''',
            r'''            if not has_sl:
                _st_chk = _lv_sync_with_exchange(exchange, sym, pos)
                pos['_sync_ts'] = now
                if _st_chk == 'closed':
                    log.info(f"[Prot] {sym} STOP triggered & position closed on exchange")
                    return
                log.critical(
                    f"[Prot] {sym} STOP order NOT FOUND on exchange "
                    f"-- re-placing"
                )
                stale = True''',
        ),

        # ── 4. Guardian Plan-B pre-checks exchange & stops on already-closed ─
        (
            "Guardian Plan-B precheck + -2022 already-closed guard + log text",
            r'''        log.info(f"[Guardian:{sym}] Started isolated 5m micro-physics watch (reserve={plan.get('qty_reserve', 0):.6g})")''',
            r'''        log.info(f"[Guardian:{sym}] Started isolated {min_dur:.0f}s micro-physics watch (reserve={plan.get('qty_reserve', 0):.6g})")''',
        ),
        (
            "Guardian Plan-B precheck & -2022 exit guard",
            r'''                    # ── Plan B (Alternative): Fast Early Adverse Exit ──
                    with lk:
                        p_live = open_pos_live.get(sym)
                        if p_live is None or p_live.get("_mp_exiting"):
                            break
                        p_live["_mp_exiting"] = True
                        q_exit = float(p_live.get("qty") or 0.0)
                        act_exit = str(p_live.get("action", "BUY"))

                    exit_side = "sell" if act_exit == "BUY" else "buy"
                    exec_px = mid
                    closed_ok = False
                    try:
                        _res_ex = execute_post_only(
                            exchange, sym, exit_side, q_exit,
                            max_wait_s=3, fallback_market=True,
                            cross_spread=True, reduce_only=True,
                        )
                        if (_res_ex.get("filled_qty") or 0) > 0:
                            exec_px = float(_res_ex["avg_price"] or mid)
                            closed_ok = True
                    except Exception as _ex_e:
                        log.warning(f"[Guardian:{sym}] Plan-B exit error: {_ex_e}")

                    if not closed_ok:
                        try:
                            _mo = exchange.create_order(sym, "market", exit_side, q_exit, None, params={"reduceOnly": True})
                            _vf = verify_fill(exchange, _mo["id"], sym, timeout_s=3.0)
                            if _vf and _vf.get("filled"):
                                exec_px = float(_vf["avg_price"] or mid)
                                closed_ok = True
                        except Exception as _me:
                            log.error(f"[Guardian:{sym}] Plan-B market fallback failed: {_me}")''',
            r'''                    # ── Plan B (Alternative): Fast Early Adverse Exit ──
                    with lk:
                        p_live = open_pos_live.get(sym)
                        if p_live is None or p_live.get("_mp_exiting"):
                            break
                        _snap_p = dict(p_live)
                        p_live["_mp_exiting"] = True
                        q_exit = float(p_live.get("qty") or 0.0)
                        act_exit = str(p_live.get("action", "BUY"))

                    # Check if Binance SL/TP already closed this position before sending exit
                    if _lv_exit_precheck(exchange, sym, _snap_p) == 'closed':
                        try:
                            _cancel_all_protective_orders(exchange, sym)
                        except Exception:
                            pass
                        with lk:
                            p_fin = open_pos_live.pop(sym, None)
                            if p_fin is not None:
                                _lv_on_exchange_closed(exchange, sym, p_fin, "ExchangeClosed")
                                _LV_LAST_EXIT[sym] = time.time()
                                _lv_save_state(state_file, open_pos_live)
                        log.info(f"[Guardian:{sym}] Position already closed on exchange — exiting watch")
                        break

                    with lk:
                        if sym in open_pos_live:
                            q_exit = float(open_pos_live[sym].get("qty") or q_exit)

                    exit_side = "sell" if act_exit == "BUY" else "buy"
                    exec_px = mid
                    closed_ok = False
                    try:
                        _res_ex = execute_post_only(
                            exchange, sym, exit_side, q_exit,
                            max_wait_s=3, fallback_market=True,
                            cross_spread=True, reduce_only=True,
                        )
                        if (_res_ex.get("filled_qty") or 0) > 0:
                            exec_px = float(_res_ex["avg_price"] or mid)
                            closed_ok = True
                    except Exception as _ex_e:
                        log.warning(f"[Guardian:{sym}] Plan-B exit error: {_ex_e}")

                    if not closed_ok:
                        if _lv_exit_precheck(exchange, sym, _snap_p) == 'closed':
                            try:
                                _cancel_all_protective_orders(exchange, sym)
                            except Exception:
                                pass
                            with lk:
                                p_fin = open_pos_live.pop(sym, None)
                                if p_fin is not None:
                                    _lv_on_exchange_closed(exchange, sym, p_fin, "ExchangeClosed")
                                    _LV_LAST_EXIT[sym] = time.time()
                                    _lv_save_state(state_file, open_pos_live)
                            break
                        try:
                            _mo = exchange.create_order(sym, "market", exit_side, q_exit, None, params={"reduceOnly": True})
                            _vf = verify_fill(exchange, _mo["id"], sym, timeout_s=3.0)
                            if _vf and _vf.get("filled"):
                                exec_px = float(_vf["avg_price"] or mid)
                                closed_ok = True
                        except Exception as _me:
                            if "-2022" in str(_me) and _lv_exit_precheck(exchange, sym, _snap_p) == 'closed':
                                with lk:
                                    p_fin = open_pos_live.pop(sym, None)
                                    if p_fin is not None:
                                        _lv_on_exchange_closed(exchange, sym, p_fin, "ExchangeClosed")
                                        _LV_LAST_EXIT[sym] = time.time()
                                        _lv_save_state(state_file, open_pos_live)
                                break
                            log.error(f"[Guardian:{sym}] Plan-B market fallback failed: {_me}")''',
        ),

        # ── 5. Clamp qty to exchange max amount limit before entry ──────
        (
            "run_live clamp qty to market limits.amount.max",
            r'''                    # ══ [NOTIONAL CAP] ══
                    qty = cap_notional(qty, lmt)''',
            r'''                    # ══ [NOTIONAL CAP + EXCHANGE MAX QTY CAP] ══
                    qty = cap_notional(qty, lmt)
                    try:
                        _max_q_lim = ((exchange.market(sym).get('limits') or {}).get('amount') or {}).get('max')
                        if _max_q_lim and float(_max_q_lim) > 0:
                            qty = min(qty, float(_max_q_lim))
                    except Exception:
                        pass''',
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
    parser = argparse.ArgumentParser(description="Fix reduceOnly top-up bug, Guardian precheck, and entry error logging")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
