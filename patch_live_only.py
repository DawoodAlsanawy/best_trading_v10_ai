#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_live_only.py
------------------
Patches ONLY the Live/Testnet execution path in:
  trading_published_pro_1h_fixed_LV_v4_Emarketable.py

Leaves the Backtest engine 100% untouched.
Live changes:
  1. Single-pass per closed bar + staleness gate (PO_MAX_WAIT_S) +
     signal_still_valid() -> stops mid-bar cascade into B/C/D at 8:40 PM.
  2. Default to pure GTX Post-Only Maker entries in Live (instead of 150bps
     Marketable Taker) to match the original backtest's Maker execution.
  3. Respect PO_MAX_WAIT_S timeout inside place_pending_entry().
  4. Enable TRAIL_USE_SUBBARS_ONLY under --no-dynamic-trail.
  5. Fix C0 leverage basis and held-symbol history days in run_live().
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v4.py"
MARKER = "# ═══ [LIVE-ONLY-PARITY-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_live_patches(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has LIVE-ONLY-PARITY-V1.")
    if "# ═══ [PARITY-PATCH-V1-APPLIED] ═══" in src:
        raise RuntimeError(
            "Target currently has PARITY-PATCH-V1. Run `patch_parity.py --restore` first."
        )

    src = replace_once(
        src,
        "# ═══ [REV-SUBBAR-ENTRY-APPLIED] ═══",
        f"{MARKER}\n# ═══ [REV-SUBBAR-ENTRY-APPLIED] ═══",
        "top_marker",
    )

    src = replace_once(
        src,
        "    ENTRY_MARKETABLE_BUFFER_BPS: float = 150.0\n\nCFG = Config()",
        """    ENTRY_MARKETABLE_BUFFER_BPS: float = 150.0
    # ══ [LIVE-ONLY PARITY] ══
    LIVE_ENTRY_MARKETABLE: bool = False     # False = GTX Maker (matches original backtest)
    LIVE_SINGLE_PASS_PER_BAR: bool = True   # Prevent cascading into B/C/D after A closes
    LIVE_SIGNAL_MAX_AGE_S: float = 0.0      # 0 = auto (PO_MAX_WAIT_S or 300s)

CFG = Config()""",
        "config_fields",
    )

    src = replace_once(
        src,
        """    # [FIX-C6] Live leverage basis: use --live-capital or wallet
    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()
    if _mode_c6 in ('live', 'testnet'):
        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))
        if _fixed_c6 > 0:
            C0 = _fixed_c6
        else:
            C0 = max(float(capital), 1.0)""",
        """    # [FIX-C6] Keep C0 anchored to INITIAL_CAPITAL when live_capital=0
    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()
    if _mode_c6 in ('live', 'testnet'):
        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))
        if _fixed_c6 > 0:
            C0 = _fixed_c6
        elif float(getattr(cfg, 'INITIAL_CAPITAL', 0.0)) > 0:
            C0 = float(cfg.INITIAL_CAPITAL)
        else:
            C0 = max(float(capital), 1.0)""",
        "dynamic_leverage_c0",
    )

    old_place_gtx = """    # ══ وضع الأمر النهائي ══
    if _exec_mode == "gtx":
        _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))
        _already_crossed = _allow_crossed and (
            (side == 'buy' and _ob_ask > 0 and target >= _ob_ask)
            or (side == 'sell' and _ob_bid > 0 and target <= _ob_bid)
        )
        if _already_crossed:
            try:
                o = exchange.create_order(
                    sym, 'limit', side, qty, target, params={}
                )
                _exec_mode = "limit_capped"
                log.info(
                    f"[Pending] {sym} market already at target "
                    f"(bid={_ob_bid:.6f}, ask={_ob_ask:.6f}) -> "
                    f"Limit @ {target:.6f}"
                )
            except Exception as e:
                log.debug(f"[Pending] {sym} capped limit failed @ {target:.6f}: {e}")
                return None
        else:
            try:
                # ══ [MARKETABLE LIMIT ENTRY] ══
                # نضع Limit فوق best_ask (BUY) أو تحت best_bid (SELL)
                # مع buffer → يضمن التنفيذ كـ taker مع سقف أقصى للانزلاق
                # يحمي من flash crashes / cyber flashes
                # fallback إلى Market إذا فشل جلب دفتر الطلبات
                _mkt_buf_bps = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0))
                _mkt_px = None
                _best_bid = 0.0
                _best_ask = 0.0
                try:
                    _ob_entry = exchange.fetch_order_book(sym, limit=5)
                    if _ob_entry and _ob_entry.get('bids') and _ob_entry.get('asks'):
                        _best_bid = float(_ob_entry['bids'][0][0])
                        _best_ask = float(_ob_entry['asks'][0][0])
                        if side == 'buy':
                            _mkt_px = _best_ask * (1.0 + _mkt_buf_bps * 1e-4)
                        else:
                            _mkt_px = _best_bid * (1.0 - _mkt_buf_bps * 1e-4)
                        try:
                            _mkt_px = float(exchange.price_to_precision(sym, _mkt_px))
                        except Exception:
                            pass
                except Exception as _ob_err:
                    log.debug(f"[Pending] {sym} orderbook fetch failed: {_ob_err}")
                    _mkt_px = None

                if _mkt_px is not None and _mkt_px > 0:
                    # المسار الأساسي: Marketable Limit
                    o = exchange.create_order(
                        sym, 'limit', side, qty, _mkt_px, params={}
                    )
                    _exec_mode = "marketable"
                    log.info(
                        f"[Pending] {sym} {sig.action} Marketable-Limit "
                        f"@ {_mkt_px:.6f} (buf={_mkt_buf_bps:.0f}bps, "
                        f"bid={_best_bid:.6f}, ask={_best_ask:.6f}, "
                        f"qty={qty:.6f})"
                    )
                else:
                    # Fallback: Market خالص (تعذّر جلب دفتر الطلبات)
                    o = exchange.create_order(sym, 'market', side, qty)
                    _exec_mode = "market"
                    log.info(
                        f"[Pending] {sym} {sig.action} Market-Fallback "
                        f"(no book) qty={qty:.6f}"
                    )

            except Exception as e:
                _emsg = str(e)
                log.debug(f"[Pending] {sym} marketable-limit failed: {_emsg}")
                # المحاولة الأخيرة: Market خالص
                try:
                    o = exchange.create_order(sym, 'market', side, qty)
                    _exec_mode = "market"
                    log.info(
                        f"[Pending] {sym} {sig.action} Market-Fallback "
                        f"(marketable failed: {_emsg[:60]}) qty={qty:.6f}"
                    )
                except Exception as e2:
                    log.warning(
                        f"[Pending] {sym} market fallback ALSO failed: {e2}"
                    )
                    return None
                else:
                    #log.debug(f"[Pending] {sym} GTX rejected @ {target:.6f}: {e}")
                    log.warning(f"[Pending] {sym} entry order rejected @ {target:.6f}: {e}")
                    return None"""

    new_place_gtx = """    # ══ وضع الأمر النهائي ══
    if _exec_mode == "gtx":
        _use_mkt = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', False))
        if not _use_mkt:
            try:
                _t_snap = float(exchange.price_to_precision(sym, target))
                o = exchange.create_order(
                    sym, 'limit', side, qty, _t_snap,
                    params={'timeInForce': 'GTX'}
                )
                target = _t_snap
                log.info(
                    f"[Pending] {sym} {sig.action} GTX-Maker "
                    f"@ {target:.6f} qty={qty:.6f}"
                )
            except Exception as e:
                log.info(f"[Pending] {sym} GTX-Maker rejected @ {target:.6f}: {e}")
                return None
        else:
            _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))
            _already_crossed = _allow_crossed and (
                (side == 'buy' and _ob_ask > 0 and target >= _ob_ask)
                or (side == 'sell' and _ob_bid > 0 and target <= _ob_bid)
            )
            if _already_crossed:
                try:
                    o = exchange.create_order(
                        sym, 'limit', side, qty, target, params={}
                    )
                    _exec_mode = "limit_capped"
                    log.info(
                        f"[Pending] {sym} market already at target "
                        f"(bid={_ob_bid:.6f}, ask={_ob_ask:.6f}) -> "
                        f"Limit @ {target:.6f}"
                    )
                except Exception as e:
                    log.debug(f"[Pending] {sym} capped limit failed @ {target:.6f}: {e}")
                    return None
            else:
                try:
                    _mkt_buf_bps = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0))
                    _mkt_px = None
                    _best_bid = 0.0
                    _best_ask = 0.0
                    try:
                        _ob_entry = exchange.fetch_order_book(sym, limit=5)
                        if _ob_entry and _ob_entry.get('bids') and _ob_entry.get('asks'):
                            _best_bid = float(_ob_entry['bids'][0][0])
                            _best_ask = float(_ob_entry['asks'][0][0])
                            if side == 'buy':
                                _mkt_px = _best_ask * (1.0 + _mkt_buf_bps * 1e-4)
                            else:
                                _mkt_px = _best_bid * (1.0 - _mkt_buf_bps * 1e-4)
                            try:
                                _mkt_px = float(exchange.price_to_precision(sym, _mkt_px))
                            except Exception:
                                pass
                    except Exception as _ob_err:
                        log.debug(f"[Pending] {sym} orderbook fetch failed: {_ob_err}")
                        _mkt_px = None

                    if _mkt_px is not None and _mkt_px > 0:
                        o = exchange.create_order(
                            sym, 'limit', side, qty, _mkt_px, params={}
                        )
                        _exec_mode = "marketable"
                        log.info(
                            f"[Pending] {sym} {sig.action} Marketable-Limit "
                            f"@ {_mkt_px:.6f} (buf={_mkt_buf_bps:.0f}bps, "
                            f"bid={_best_bid:.6f}, ask={_best_ask:.6f}, "
                            f"qty={qty:.6f})"
                        )
                    else:
                        o = exchange.create_order(sym, 'market', side, qty)
                        _exec_mode = "market"
                        log.info(
                            f"[Pending] {sym} {sig.action} Market-Fallback "
                            f"(no book) qty={qty:.6f}"
                        )
                except Exception as e:
                    _emsg = str(e)
                    log.debug(f"[Pending] {sym} marketable-limit failed: {_emsg}")
                    try:
                        o = exchange.create_order(sym, 'market', side, qty)
                        _exec_mode = "market"
                        log.info(
                            f"[Pending] {sym} {sig.action} Market-Fallback "
                            f"(marketable failed: {_emsg[:60]}) qty={qty:.6f}"
                        )
                    except Exception as e2:
                        log.warning(
                            f"[Pending] {sym} market fallback ALSO failed: {e2}"
                        )
                        return None"""

    src = replace_once(src, old_place_gtx, new_place_gtx, "place_pending_entry_exec_mode")

    src = replace_once(
        src,
        """    # ══ [UNIFIED] اضبط المهلة على Stage 1 إن كان المنطق مفعّلاً ══
    if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
        _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars_u = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        timeout_s = float(_stage1_bars_u * _tf_sec_u)""",
        """    # ══ [UNIFIED] Respect PO_MAX_WAIT_S cap ══
    if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
        _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars_u = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        _unified_t = float(_stage1_bars_u * _tf_sec_u)
        _cap_t = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
        timeout_s = min(_unified_t, _cap_t) if _cap_t > 0.0 else _unified_t""",
        "place_pending_entry_timeout",
    )

    src = replace_once(
        src,
        "        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=60, workers=3)",
        "        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=_live_history_days, workers=3)",
        "run_live_held_days",
    )

    src = replace_once(
        src,
        """            if (len(open_pos_live) < effective_max
                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):""",
        """            _latest_bar_key = None
            try:
                _max_bar_ep = 0
                for _ad_ep in assets.values():
                    if _ad_ep is not None and len(_ad_ep.timestamps) >= 2:
                        _ts_ep = pd.Timestamp(_ad_ep.timestamps[-2])
                        if _ts_ep.tz is None:
                            _ts_ep = _ts_ep.tz_localize('UTC')
                        _ep_i = int(_ts_ep.timestamp())
                        if _ep_i > _max_bar_ep:
                            _max_bar_ep = _ep_i
                if _max_bar_ep > 0:
                    _latest_bar_key = f"__BAR__|{_max_bar_ep}"
            except Exception:
                _latest_bar_key = None

            if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                    and _latest_bar_key is not None
                    and len(open_pos_live) >= effective_max
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                if _latest_bar_key not in _LIVE_CONSUMED_SIGNALS:
                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                    _save_live_consumed_signals()

            if (len(open_pos_live) < effective_max
                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):""",
        "run_live_bar_lock_header",
    )

    old_ordered_loop = """                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    # ══ [EARLY-SKIP] قبل أي حساب فيزيائي ══
                    # هذا الفحص يمنع تكرار LevCap / SL-Clip / setup في كل دورة.
                    # بعد الدورة الأولى، الرمز يكون في إحدى هذه الحالات
                    # فنتخطاه فوراً بدون أي API call.
                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue
                    if sym in _PENDING_ORDERS:
                        log.debug(f"[Pending] {sym} already has active "
                                  f"pending — skip signal")
                        continue

                    # احتساب التعرّض الإجمالي (مراكز + معلّقات + مُراقَبة)
                    _total_exposure = (len(open_pos_live)
                                       + len(_PENDING_ORDERS)
                                       + len(_WATCHED_SIGNALS))
                    if (_total_exposure >= int(cfg.MAX_CONCURRENT_ASSETS)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                        log.debug(f"[Watch] exposure cap reached "
                                  f"({_total_exposure}≥"
                                  f"{cfg.MAX_CONCURRENT_ASSETS}) — "
                                  f"stopping scan")
                        break"""

    new_ordered_loop = """                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                        and _latest_bar_key is not None
                        and _latest_bar_key in _LIVE_CONSUMED_SIGNALS):
                    _ordered_sigs = []

                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    try:
                        _tf_sec_sg = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _sig_ts_u = pd.Timestamp(sig.timestamp)
                        if _sig_ts_u.tz is None:
                            _sig_ts_u = _sig_ts_u.tz_localize('UTC')
                        _bar_close_ep = float(_sig_ts_u.timestamp()) + float(_tf_sec_sg)
                        _max_age_s = float(getattr(CFG, 'LIVE_SIGNAL_MAX_AGE_S', 0.0) or 0.0)
                        if _max_age_s <= 0.0:
                            _po_w_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
                            _max_age_s = _po_w_s if _po_w_s > 0.0 else 300.0
                        _sig_age_s = time.time() - _bar_close_ep
                        if _sig_age_s > _max_age_s:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[LiveParity] {sym} {sig.action} stale "
                                     f"({_sig_age_s:.0f}s > {_max_age_s:.0f}s) — skipped")
                            continue
                    except Exception:
                        pass

                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue
                    if sym in _PENDING_ORDERS:
                        log.debug(f"[Pending] {sym} already has active "
                                  f"pending — skip signal")
                        continue

                    _total_exposure = (len(open_pos_live)
                                       + len(_PENDING_ORDERS)
                                       + len(_WATCHED_SIGNALS))
                    if (_total_exposure >= int(cfg.MAX_CONCURRENT_ASSETS)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                        if getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True):
                            for _rem_sig in _ordered_sigs:
                                if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                                    _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                            if _latest_bar_key is not None:
                                _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                            _save_live_consumed_signals()
                        log.debug(f"[Watch] exposure cap reached "
                                  f"({_total_exposure}≥"
                                  f"{cfg.MAX_CONCURRENT_ASSETS}) — "
                                  f"consumed bar & stopping scan")
                        break"""

    src = replace_once(src, old_ordered_loop, new_ordered_loop, "run_live_ordered_sigs_loop")

    src = replace_once(
        src,
        """                    ad = assets[sym]
                    
                    _lv_clip_sl(sig, sym)""",
        """                    ad = assets[sym]

                    if len(ad.closes) >= 2:
                        _sv_ok, _sv_rsn = signal_still_valid(
                            ad, sig, len(ad.closes) - 1, max_age_bars=2
                        )
                        if not _sv_ok:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[LiveParity] {sym} {sig.action} drifted: {_sv_rsn}")
                            continue

                    _lv_clip_sl(sig, sym)""",
        "run_live_signal_still_valid",
    )

    src = replace_once(
        src,
        """                    except Exception as e:
                        log.error(f"[Entry] {sym} exception: {e}")

            # ══ Periodic reconcile ══""",
        """                    except Exception as e:
                        log.error(f"[Entry] {sym} exception: {e}")

                if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                        and _ordered_sigs
                        and _latest_bar_key is not None
                        and _latest_bar_key not in _LIVE_CONSUMED_SIGNALS):
                    for _rem_sig in _ordered_sigs:
                        if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                            _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                    _save_live_consumed_signals()

            # ══ Periodic reconcile ══""",
        "run_live_mark_bar_done_end",
    )

    src = replace_once(
        src,
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    args = p.parse_args()""",
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    p.add_argument("--entry-exec", choices=["marketable", "maker"], default=None,
                   help="[LiveParity] Entry execution mode in live/testnet (default: maker)")
    p.add_argument("--allow-bar-cascade", action="store_true",
                   help="[LiveParity] Allow live to cascade into next signals of same bar")
    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[LiveParity] Max age in seconds after bar close to accept live signal")
    args = p.parse_args()""",
        "cli_args_add",
    )

    src = replace_once(
        src,
        """    if args.no_dynamic_trail:
        CFG.TRAIL_DYNAMIC = False
        # [SUB-BAR-GATE] Auto-enable sub-bar-only trailing in live/testnet
        # so live matches backtest (SL updates once per sub-bar close).
        if CFG.mode in ('live', 'testnet') and not CFG.TRAIL_USE_SUBBARS_ONLY:
            #CFG.TRAIL_USE_SUBBARS_ONLY = True
            log.info(""",
        """    if getattr(args, "allow_bar_cascade", False):
        CFG.LIVE_SINGLE_PASS_PER_BAR = False
    if getattr(args, "entry_exec", None) is not None:
        CFG.LIVE_ENTRY_MARKETABLE = (args.entry_exec == "marketable")
    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)

    if args.no_dynamic_trail:
        CFG.TRAIL_DYNAMIC = False
        # [SUB-BAR-GATE] Auto-enable sub-bar-only trailing in live/testnet
        # so live matches backtest (SL updates once per sub-bar close).
        if CFG.mode in ('live', 'testnet') and not CFG.TRAIL_USE_SUBBARS_ONLY:
            CFG.TRAIL_USE_SUBBARS_ONLY = True
            CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC = min(
                float(CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC),
                float(CFG.TRAIL_MIN_STEP),
            )
            log.info(""",
        "main_wiring_and_subbar_trail",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(description="Patch ONLY Live/Testnet parity")
    parser.add_argument("--target", default=TARGET_DEFAULT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.target):
        print(f"ERROR: Target file not found: {args.target}", file=sys.stderr)
        sys.exit(1)

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_live_patches(original)
    if args.dry_run:
        print("DRY-RUN OK: All Live-only anchors matched and AST parsed cleanly.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_liveonly_{ts}"
    shutil.copy2(args.target, bak)
    tmp = f"{args.target}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(patched)
    os.replace(tmp, args.target)
    print(f"SUCCESS: Live-only patch applied to {args.target}")
    print(f"BACKUP : {bak}")


if __name__ == "__main__":
    main()
