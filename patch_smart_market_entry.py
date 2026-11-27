#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script #8: Smart Directional Market Entry (TP-side 20bps Tunnel + 1m Velocity).

Behavior when --market-entry is enabled:
  - Enters immediately (Marketable Limit capped within 20 bps of target) ONLY when:
      1) Market price is on the TP side of target within (0 .. 20 bps], AND
      2) Live 1m candle + book micro-price confirm movement TOWARD TP (not SL).
  - In ALL other cases (price moving toward SL, crossed target toward SL, or
    moved > 20 bps away from target):
      - NEVER enters at market / never crosses book as taker.
      - Uses passive Post-Only (GTX) ONLY (at target, or at best_bid/best_ask
        when already on the SL side of target without exceeding 50% of sl_dist).
  - Also turns off unconditional LIVE_ALLOW_CROSSED_LIMIT so crossed targets
    on the SL side never trigger blind immediate taker fills.

Safe even if a prior manual --market-entry flag/block already exists in the file.

Usage:
  python patch_smart_market_entry.py --dry-run
  python patch_smart_market_entry.py
"""

import argparse
import os
import py_compile
import re
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [SMART-MARKET-ENTRY-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_published_pro_1h_fixed_LV_v5_no_kmeans.py",
        "trading_published_pro_1h_fixed.py",
        "trading_published_pro_1h.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_published_pro_1h_fixed_LV.py"


_HELPER_AND_CONFIG_BLOCK = r'''
def _live_smart_market_entry_check(exchange, sym: str, side: str, target: float,
                                   ob: Optional[Dict] = None,
                                   ob_bid: float = 0.0,
                                   ob_ask: float = 0.0) -> Tuple[bool, str, float, float, float]:
    """
    Returns (allow_market, reason, best_bid, best_ask, marketable_px).
    allow_market is True ONLY when:
      1) Best executable price is strictly on the TP side of `target`
         within (0 .. MARKET_ENTRY_MAX_BPS] (default 20 bps), AND
      2) Current 1m trajectory + book micro-price move TOWARD TP (not SL).
    """
    try:
        if ob is None or ob_bid <= 0 or ob_ask <= 0:
            ob = exchange.fetch_order_book(sym, limit=5)
            _rate_record(2.0)
            ob_bid = float(ob['bids'][0][0])
            ob_ask = float(ob['asks'][0][0])
    except Exception as _e:
        return False, f"ob_err:{_e}", ob_bid, ob_ask, 0.0

    if ob_bid <= 0 or ob_ask <= 0 or target <= 0:
        return False, "invalid_px", ob_bid, ob_ask, 0.0

    max_bps = float(getattr(CFG, 'MARKET_ENTRY_MAX_BPS', 20.0))
    pen_bps = float(getattr(CFG, 'MARKET_ENTRY_PEN_BPS', 3.0))

    # ── 1) Tunnel position check: MUST be on TP side within (0, max_bps] ──
    if side == 'buy':
        if ob_ask <= target:
            return False, "sl_side_of_target", ob_bid, ob_ask, 0.0
        dist_bps = (ob_ask - target) / target * 1e4
        if dist_bps > max_bps:
            return False, f"beyond_tunnel({dist_bps:.1f}bps>{max_bps:.1f})", ob_bid, ob_ask, 0.0
    else:
        if ob_bid >= target:
            return False, "sl_side_of_target", ob_bid, ob_ask, 0.0
        dist_bps = (target - ob_bid) / target * 1e4
        if dist_bps > max_bps:
            return False, f"beyond_tunnel({dist_bps:.1f}bps>{max_bps:.1f})", ob_bid, ob_ask, 0.0

    # ── 2) Book micro-price check (avoid firing into an opposing wall) ──
    try:
        bsz = float(ob['bids'][0][1])
        asz = float(ob['asks'][0][1])
        mid = (ob_bid + ob_ask) / 2.0
        micro = (ob_bid * asz + ob_ask * bsz) / max(bsz + asz, 1e-12)
        if side == 'buy' and micro < mid * 0.9998:
            return False, "ob_bearish_pressure", ob_bid, ob_ask, 0.0
        if side == 'sell' and micro > mid * 1.0002:
            return False, "ob_bullish_pressure", ob_bid, ob_ask, 0.0
    except Exception:
        pass

    # ── 3) Live 1m trajectory check (must be moving TOWARD TP, not toward SL) ──
    if getattr(CFG, 'MARKET_ENTRY_CHECK_MICRO_VEL', True):
        try:
            _c1m = exchange.fetch_ohlcv(sym, '1m', limit=2)
            _rate_record(1.0)
            if not _c1m or len(_c1m) < 2:
                return False, "no_1m_data", ob_bid, ob_ask, 0.0
            prev_c = float(_c1m[-2][4])
            curr_o = float(_c1m[-1][1])
            curr_c = float(_c1m[-1][4])
            if side == 'buy':
                if not (curr_c > curr_o and curr_c >= prev_c):
                    return False, "1m_not_rising", ob_bid, ob_ask, 0.0
            else:
                if not (curr_c < curr_o and curr_c <= prev_c):
                    return False, "1m_not_falling", ob_bid, ob_ask, 0.0
        except Exception as _e:
            return False, f"1m_err:{_e}", ob_bid, ob_ask, 0.0

    # ── 4) Compute capped marketable limit price inside the 20 bps tunnel ──
    pen_frac = pen_bps * 1e-4
    cap_frac = max_bps * 1e-4
    if side == 'buy':
        mk_px = min(ob_ask * (1.0 + pen_frac), target * (1.0 + cap_frac))
    else:
        mk_px = max(ob_bid * (1.0 - pen_frac), target * (1.0 - cap_frac))
    mk_px = _rev_snap_price(exchange, sym, mk_px, side)
    return True, f"tp_tunnel({dist_bps:.1f}bps)", ob_bid, ob_ask, float(mk_px)
'''


def apply_patch(target_path: str, dry_run: bool = False) -> None:
    if not os.path.exists(target_path):
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[OK] Patch already applied ({PATCH_MARKER} found). Nothing to do.")
        return

    patched = src

    # ── 1. Marker ───────────────────────────────────────────────────────
    anchor_m = "# [LIVE-PARITY-FIXES] applied"
    if patched.count(anchor_m) != 1:
        print(f"[ERROR] Anchor '{anchor_m}' matched {patched.count(anchor_m)} times.", file=sys.stderr)
        sys.exit(2)
    patched = patched.replace(anchor_m, anchor_m + "\n" + PATCH_MARKER, 1)
    print("[PATCH] Applied: marker")

    # ── 2. Config knobs + disable blind LIVE_ALLOW_CROSSED_LIMIT ────────
    if "LIVE_ALLOW_CROSSED_LIMIT: bool = True" in patched:
        patched = patched.replace(
            "LIVE_ALLOW_CROSSED_LIMIT: bool = True",
            "LIVE_ALLOW_CROSSED_LIMIT: bool = False  # disabled: never cross book toward SL",
            1,
        )
        print("[PATCH] Applied: disabled unconditional LIVE_ALLOW_CROSSED_LIMIT")

    cfg_anchor = "    SIMULATE_LIVE_FAITHFULLY: bool = True"
    if patched.count(cfg_anchor) != 1:
        print(f"[ERROR] Config anchor matched {patched.count(cfg_anchor)} times.", file=sys.stderr)
        sys.exit(2)
    if "MARKET_ENTRY_ENABLED:" not in patched:
        patched = patched.replace(
            cfg_anchor,
            cfg_anchor + "\n"
            "    # ══ [SMART-MARKET-ENTRY] TP-direction <=20bps tunnel only ══\n"
            "    MARKET_ENTRY_ENABLED: bool = False\n"
            "    MARKET_ENTRY_MAX_BPS: float = 20.0\n"
            "    MARKET_ENTRY_PEN_BPS: float = 3.0\n"
            "    MARKET_ENTRY_CHECK_MICRO_VEL: bool = True\n"
            "    MARKET_ENTRY_PROMOTE_PENDING_S: float = 180.0",
            1,
        )
        print("[PATCH] Applied: Config SMART_MARKET_ENTRY fields")

    # ── 3. Inject helper _live_smart_market_entry_check before place_pending_entry ─
    ppe_anchor = "def place_pending_entry("
    if patched.count(ppe_anchor) != 1:
        print(f"[ERROR] '{ppe_anchor}' matched {patched.count(ppe_anchor)} times.", file=sys.stderr)
        sys.exit(2)
    patched = patched.replace(ppe_anchor, _HELPER_AND_CONFIG_BLOCK + "\n\n" + ppe_anchor, 1)
    print("[PATCH] Applied: _live_smart_market_entry_check helper")

    # ── 4. Capture full `ob` in place_pending_entry sanity block ────────
    ob_old = r'''        _ob_bid = 0.0
        _ob_ask = 0.0
        try:
            ob = exchange.fetch_order_book(sym, limit=5)'''
    if ob_old in patched:
        patched = patched.replace(
            ob_old,
            r'''        _ob_bid = 0.0
        _ob_ask = 0.0
        _ob_snap = None
        try:
            ob = exchange.fetch_order_book(sym, limit=5)
            _ob_snap = ob''',
            1,
        )
        print("[PATCH] Applied: place_pending_entry reuse orderbook snapshot")
    else:
        # Ensure _ob_snap/_ob_bid/_ob_ask exist even if user had a custom block
        target_sig_anchor = "    # ══ Log القرار ══"
        if target_sig_anchor in patched and "_ob_snap" not in patched:
            patched = patched.replace(
                target_sig_anchor,
                "    _ob_snap = locals().get('ob', None)\n"
                "    _ob_bid = locals().get('_ob_bid', 0.0)\n"
                "    _ob_ask = locals().get('_ob_ask', 0.0)\n"
                + target_sig_anchor,
                1,
            )
            print("[PATCH] Applied: place_pending_entry safe _ob_snap fallback")

    # ── 5. Replace final order placement block in place_pending_entry ───
    # Uses regex from `# ══ وضع الأمر النهائي ══` up to `    entry_fi = 0`
    # so it works cleanly whether or not user had modified --market-entry there.
    pat_final = re.compile(
        r"    # ══ وضع الأمر النهائي ══\n.*?\n    entry_fi = 0",
        re.DOTALL,
    )
    matches = pat_final.findall(patched)
    if len(matches) != 1:
        print(
            f"[ERROR] Final order block in place_pending_entry matched {len(matches)} times (expected 1).",
            file=sys.stderr,
        )
        sys.exit(2)

    new_final_block = r'''    # ══ وضع الأمر النهائي (Smart Market vs Passive GTX) ══
    _smart_mkt_on = bool(
        getattr(CFG, 'MARKET_ENTRY_ENABLED', False)
        or getattr(CFG, 'MARKET_ENTRY', False)
    )
    if _exec_mode == "gtx":
        _did_smart_mkt = False
        if _smart_mkt_on:
            _mkt_ok, _mkt_rsn, _ob_bid, _ob_ask, _mk_px = _live_smart_market_entry_check(
                exchange, sym, side, target,
                ob=_ob_snap, ob_bid=_ob_bid, ob_ask=_ob_ask,
            )
            if _mkt_ok and _mk_px > 0:
                try:
                    o = exchange.create_order(
                        sym, 'limit', side, qty, _mk_px, params={}
                    )
                    _exec_mode = "smart_marketable"
                    _marketable_px = float(_mk_px)
                    target = float(_mk_px)
                    _did_smart_mkt = True
                    log.info(
                        f"[SmartMarket] {sym} {sig.action} {_mkt_rsn} -> "
                        f"Marketable Limit @ {_mk_px:.6f}"
                    )
                except Exception as _me:
                    log.warning(f"[SmartMarket] {sym} failed ({_me}) -> staying passive GTX")
            else:
                log.debug(f"[SmartMarket] {sym} staying passive GTX ({_mkt_rsn})")

        if not _did_smart_mkt:
            # Ensure passive Post-Only ONLY when price is on the SL side of target
            _gtx_px = float(target)
            if _ob_bid <= 0 or _ob_ask <= 0:
                try:
                    _ob2 = exchange.fetch_order_book(sym, limit=5)
                    _rate_record(2.0)
                    _ob_bid = float(_ob2['bids'][0][0])
                    _ob_ask = float(_ob2['asks'][0][0])
                except Exception:
                    pass

            _sl_dist_chk = float(abs(float(sig.price) - float(sig.sl)))
            if side == 'buy' and _ob_ask > 0 and _gtx_px >= _ob_ask:
                # Price already moved below target toward SL -> NEVER cross book!
                if _ob_bid > 0:
                    if _sl_dist_chk > 0 and (target - _ob_bid) > 0.50 * _sl_dist_chk:
                        log.info(f"[Pending] {sym} BUY already >50% toward SL ({_ob_bid:.6f}) — skip")
                        return None
                    _gtx_px = _rev_snap_price(exchange, sym, min(_gtx_px, _ob_bid), 'buy')
                else:
                    return None
            elif side == 'sell' and _ob_bid > 0 and _gtx_px <= _ob_bid:
                # Price already moved above target toward SL -> NEVER cross book!
                if _ob_ask > 0:
                    if _sl_dist_chk > 0 and (_ob_ask - target) > 0.50 * _sl_dist_chk:
                        log.info(f"[Pending] {sym} SELL already >50% toward SL ({_ob_ask:.6f}) — skip")
                        return None
                    _gtx_px = _rev_snap_price(exchange, sym, max(_gtx_px, _ob_ask), 'sell')
                else:
                    return None

            try:
                o = exchange.create_order(
                    sym, 'limit', side, qty, _gtx_px,
                    params={'timeInForce': 'GTX'}
                )
                target = float(_gtx_px)
            except Exception as e:
                log.debug(f"[Pending] {sym} GTX rejected @ {_gtx_px:.6f}: {e}")
                return None

    entry_fi = 0'''

    patched = pat_final.sub(lambda _m: new_final_block, patched, count=1)
    print("[PATCH] Applied: place_pending_entry Smart Market + passive SL-side GTX")

    # ── 6. Conditional upgrade of resting GTX in monitor_pending_orders ─
    mon_anchor = "        # ══ [SING-TIMING Layer 1 + Layer 2] فحص حالة الرنين الحالية ══"
    if patched.count(mon_anchor) != 1:
        print(f"[ERROR] monitor_pending_orders anchor matched {patched.count(mon_anchor)} times.", file=sys.stderr)
        sys.exit(2)

    mon_upgrade_block = r'''        # ══ [SMART-MARKET-ENTRY] Upgrade resting GTX if launching toward TP inside 20bps ══
        if (bool(getattr(CFG, 'MARKET_ENTRY_ENABLED', False) or getattr(CFG, 'MARKET_ENTRY', False))
                and str(rec.get('execution_mode', 'gtx')) == 'gtx'
                and status == 'open'
                and float(rec.get('filled') or 0.0) <= 0.0
                and (now - float(rec.get('placed_at') or now)) <= float(getattr(CFG, 'MARKET_ENTRY_PROMOTE_PENDING_S', 180.0))
                and (now - float(rec.get('_smart_mkt_chk_ts') or 0.0)) >= 5.0):
            rec['_smart_mkt_chk_ts'] = now
            try:
                _tgt_m = float(rec.get('price') or 0.0)
                _side_m = str(rec.get('side', 'buy'))
                _ok_u, _rsn_u, _ub, _ua, _mk_u = _live_smart_market_entry_check(
                    exchange, sym, _side_m, _tgt_m
                )
                if _ok_u and _mk_u > 0:
                    _oid_u = rec.get('order_id')
                    if _oid_u:
                        try:
                            exchange.cancel_order(_oid_u, sym)
                        except Exception:
                            pass
                        time.sleep(0.15)
                        _sweep_pending_once(exchange, sym)
                        _chk_u = _PENDING_ORDERS.get(sym)
                        if _chk_u is None:
                            continue
                        if float(_chk_u.get('filled') or 0.0) > 0.0:
                            status = str(_chk_u.get('status') or 'open')
                        else:
                            _qty_u = float(rec.get('qty') or 0.0)
                            try:
                                _o_u = exchange.create_order(
                                    sym, 'limit', _side_m, _qty_u, _mk_u, params={}
                                )
                                rec['order_id'] = str(_o_u['id'])
                                rec['price'] = float(_mk_u)
                                rec['execution_mode'] = 'smart_marketable'
                                rec['marketable_px'] = float(_mk_u)
                                log.info(
                                    f"[SmartMarket-Upgrade] {sym} GTX -> Marketable "
                                    f"@ {_mk_u:.6f} ({_rsn_u})"
                                )
                            except Exception as _eu:
                                log.warning(
                                    f"[SmartMarket-Upgrade] {sym} failed ({_eu}) — re-placing GTX"
                                )
                                try:
                                    _o_bk = exchange.create_order(
                                        sym, 'limit', _side_m, _qty_u, _tgt_m,
                                        params={'timeInForce': 'GTX'}
                                    )
                                    rec['order_id'] = str(_o_bk['id'])
                                except Exception:
                                    _PENDING_ORDERS.pop(sym, None)
                                    continue
            except Exception as _e_u:
                log.debug(f"[SmartMarket-Upgrade] {sym} err: {_e_u}")

''' + mon_anchor

    patched = patched.replace(mon_anchor, mon_upgrade_block, 1)
    print("[PATCH] Applied: monitor_pending_orders conditional SmartMarket upgrade")

    # ── 7. Wire --market-entry CLI argument cleanly (if not present) ────
    if "--market-entry" not in patched:
        cli_anchor = '    p.add_argument("--no-fixed-price", action="store_true",'
        if patched.count(cli_anchor) != 1:
            print("[ERROR] CLI anchor '--no-fixed-price' not found uniquely.", file=sys.stderr)
            sys.exit(2)
        patched = patched.replace(
            cli_anchor,
            '    p.add_argument("--market-entry", action="store_true",\n'
            '                   help="Enter via capped marketable limit ONLY when price moves toward TP within 20bps; passive GTX otherwise")\n'
            + cli_anchor,
            1,
        )
        wire_anchor = "    if args.no_fixed_price:"
        if patched.count(wire_anchor) != 1:
            print("[ERROR] CLI wiring anchor 'if args.no_fixed_price:' not found uniquely.", file=sys.stderr)
            sys.exit(2)
        patched = patched.replace(
            wire_anchor,
            '    if getattr(args, "market_entry", False):\n'
            '        CFG.MARKET_ENTRY_ENABLED = True\n'
            '        log.info(f"[SmartMarket] ENABLED (TP-side <= {CFG.MARKET_ENTRY_MAX_BPS:.0f}bps tunnel + 1m direction; GTX on SL side)")\n'
            + wire_anchor,
            1,
        )
        print("[PATCH] Applied: CLI --market-entry arg & wiring")
    else:
        # Ensure MARKET_ENTRY_ENABLED mirrors args.market_entry even if user had a custom flag
        wire_parse = "    args = p.parse_args()"
        if patched.count(wire_parse) == 1:
            patched = patched.replace(
                wire_parse,
                wire_parse + "\n"
                '    if getattr(args, "market_entry", False):\n'
                '        CFG.MARKET_ENTRY_ENABLED = True\n'
                '        log.info(f"[SmartMarket] ENABLED (TP-side <= {CFG.MARKET_ENTRY_MAX_BPS:.0f}bps tunnel + 1m direction; GTX on SL side)")',
                1,
            )
            print("[PATCH] Applied: linked existing --market-entry flag to CFG.MARKET_ENTRY_ENABLED")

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
    parser = argparse.ArgumentParser(description="Patch Live mode with Smart Directional Market Entry")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
