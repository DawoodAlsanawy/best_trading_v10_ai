#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_parity.py
---------------
Applies full Backtest <-> Live parity fixes to:
  trading_published_pro_1h_fixed_LV_v4_Emarketable.py

Fixes applied:
  1. [Live] Single-pass per closed bar + staleness gate (PO_MAX_WAIT_S)
     + signal_still_valid() direction/drift check -> eliminates same-bar
     cascade into B/C/D at stale prices after early close of A.
  2. [Live] Respect PO_MAX_WAIT_S inside place_pending_entry() when
     UNIFIED_ENTRY_ENABLED=True, and support --entry-exec {marketable,maker}.
  3. [Backtest] Fix entry-candle immunity bug in simulate_portfolio/_advance
     (current_ci = opt_ci - 1 when sub-bars exist so sub-bars of entry_ci
     are actually evaluated for SL/TP/Trailing/Partial-TP).
  4. [Backtest] Fix BEEsc & BEEsc-Cancel look-ahead bias (move to end of
     bar cidx and evaluate physics/BEEsc only on cidx > pos.entry_ci).
  5. [Backtest] Entry execution & fee/slippage parity:
     - marketable mode: immediate entry at bar close with TAKER_FEE + slippage.
     - maker mode: sub-bar fill search bounded by PO_MAX_WAIT_S seconds.
     - _partial_tp uses real symbol adv_usd + taker slippage + entry fee rate.
  6. [Backtest] Remove future data leakage from Gauge Filter and Rule Filter
     by computing quantiles strictly on training data [:train_end].
  7. [Live] Fix compute_dynamic_leverage() C0 basis, held-symbol fetch days,
     and auto-enable TRAIL_USE_SUBBARS_ONLY under --no-dynamic-trail.
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3.py"
MARKER = "# ═══ [PARITY-PATCH-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def replace_between(src: str, start_anchor: str, end_anchor: str,
                    new_block: str, name: str) -> str:
    s_count = src.count(start_anchor)
    e_count = src.count(end_anchor)
    if s_count != 1 or e_count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Range '{name}' anchors non-unique "
            f"(start={s_count}, end={e_count})."
        )
    i0 = src.index(start_anchor)
    i1 = src.index(end_anchor)
    if i1 <= i0:
        raise RuntimeError(f"[PATCH ABORT] Range '{name}' end before start.")
    return src[:i0] + new_block + src[i1:]


def apply_patches(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target file is already patched with PARITY-PATCH-V1.")

    # ── 0. Marker at top ──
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
    # ══ [PARITY-PATCH v1] Backtest ↔ Live strict alignment ══
    LIVE_ENTRY_MARKETABLE: bool = True      # True=Marketable Taker, False=Pure GTX Maker
    LIVE_SINGLE_PASS_PER_BAR: bool = True   # Prevent cascading into B/C/D after A closes
    LIVE_SIGNAL_MAX_AGE_S: float = 0.0      # 0 = auto (PO_MAX_WAIT_S or 300s)
    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage

CFG = Config()""",
        "config_fields",
    )

    # ── 2. OpenPosition dataclass field ──
    src = replace_once(
        src,
        """    partial_taken: bool = False      # [FIX 4]
    partial_pnl: float = 0.0         # [FIX 4] accumulated partial profit
    _signal_sl_above_beesc: bool = False   # [Signal-SL] BEEsc disabled flag""",
        """    partial_taken: bool = False      # [FIX 4]
    partial_pnl: float = 0.0         # [FIX 4] accumulated partial profit
    _signal_sl_above_beesc: bool = False   # [Signal-SL] BEEsc disabled flag
    entry_is_taker: bool = False     # [PARITY-PATCH v1]""",
        "open_position_field",
    )

    # ── 3. Gauge filter: no future test-set leakage ──
    src = replace_once(
        src,
        """                # استخدام جزء الاختبار فقط (لا تدريب)
                _valid = gf[_ad.train_end:]
                _valid = _valid[_valid > 0]""",
        """                # [PARITY-PATCH v1] Train-slice only (no future test leakage)
                _valid = (gf[:_ad.train_end]
                          if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                          else gf[_ad.train_end:])
                _valid = _valid[_valid > 0]""",
        "gauge_filter_leakage",
    )

    # ── 4. Dynamic leverage C0 parity ──
    src = replace_once(
        src,
        """    # [FIX-C6] Live leverage basis: use --live-capital or wallet
    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()
    if _mode_c6 in ('live', 'testnet'):
        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))
        if _fixed_c6 > 0:
            C0 = _fixed_c6
        else:
            C0 = max(float(capital), 1.0)
    else:
        C0 = cfg.INITIAL_CAPITAL""",
        """    # [FIX-C6 / PARITY-PATCH v1] Keep C0 anchored to INITIAL_CAPITAL when live_capital=0
    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()
    if _mode_c6 in ('live', 'testnet'):
        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))
        if _fixed_c6 > 0:
            C0 = _fixed_c6
        elif float(getattr(cfg, 'INITIAL_CAPITAL', 0.0)) > 0:
            C0 = float(cfg.INITIAL_CAPITAL)
        else:
            C0 = max(float(capital), 1.0)
    else:
        C0 = cfg.INITIAL_CAPITAL""",
        "dynamic_leverage_c0",
    )

    # ── 5. precompute_entry_fills: Marketable & sub-bar Maker timeout parity ──
    old_stage1_block = """            # ── Stage 1 ──
            # [PARITY-FIX] Fill criterion now matches live exactly:
            #   Live places the order at `base × (1 ∓ pen)` and the exchange
            #   fills it when the market reaches that price.
            #   Backtest previously required an EXTRA penetration
            #   (need_low = target × (1 - pen)) → ~half the fills of live.
            #   Now: fill when market simply touches the target.
            stage1_fill = None
            for bar in range(first_bar, stage1_last):
                if (time_decay_enabled and ref_px > 0 and base_dip > 0):
                    bars_elapsed = bar - sig.close_idx
                    if bars_elapsed > int(time_decay_bars[2]):
                        mult = float(time_decay_mults[2])
                    elif bars_elapsed > int(time_decay_bars[1]):
                        mult = float(time_decay_mults[1])
                    elif bars_elapsed > int(time_decay_bars[0]):
                        mult = float(time_decay_mults[0])
                    else:
                        mult = 1.0
                    eff_dip = base_dip * mult
                    eff_target = (ref_px - eff_dip) if sig.action == "BUY" \\
                                 else (ref_px + eff_dip)
                else:
                    eff_target = target0

                if sig.action == "BUY":
                    # Live semantics: order sits AT eff_target; fills when
                    # market price reaches it (low ≤ eff_target).
                    if ad.lows[bar] <= eff_target:
                        fill_px = eff_target if use_time_decay_price \\
                                  else target0
                        stage1_fill = (bar, fill_px)
                        break
                else:
                    # Live semantics: order sits AT eff_target; fills when
                    # market price reaches it (high ≥ eff_target).
                    if ad.highs[bar] >= eff_target:
                        fill_px = eff_target if use_time_decay_price \\
                                  else target0
                        stage1_fill = (bar, fill_px)
                        break"""

    new_stage1_block = """            # ══ [PARITY-PATCH v1] Marketable entry at bar-close ══
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)):
                if first_bar < n_bars:
                    _mk_px = float(ad.closes[sig.close_idx])
                    if _mk_px > 0:
                        result[sig_i] = ('S1', int(first_bar), float(_mk_px))
                        continue
                result[sig_i] = None
                continue

            # ── Stage 1 ──
            stage1_fill = None
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0) > 0.0
                    and ad.sub_lows is not None and ad.sub_highs is not None
                    and ad.sub_per_main >= 2 and first_bar < n_bars):
                _tf_s_b = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                _sub_s_b = max(1, int(_tf_s_b // max(int(ad.sub_per_main), 1)))
                _n_sub_w = max(1, int(np.ceil(float(CFG.PO_MAX_WAIT_S) / _sub_s_b)))
                _sub_cnt = 0
                for bar in range(first_bar, stage1_last):
                    for _j in range(ad.sub_per_main):
                        if _sub_cnt >= _n_sub_w:
                            break
                        _sub_cnt += 1
                        _sh = ad.sub_highs[bar, _j]
                        _sl = ad.sub_lows[bar, _j]
                        if not (np.isfinite(_sh) and np.isfinite(_sl)):
                            continue
                        if sig.action == "BUY" and _sl <= target0:
                            stage1_fill = (bar, target0)
                            break
                        if sig.action == "SELL" and _sh >= target0:
                            stage1_fill = (bar, target0)
                            break
                    if stage1_fill is not None or _sub_cnt >= _n_sub_w:
                        break
            else:
                for bar in range(first_bar, stage1_last):
                    if (time_decay_enabled and ref_px > 0 and base_dip > 0):
                        bars_elapsed = bar - sig.close_idx
                        if bars_elapsed > int(time_decay_bars[2]):
                            mult = float(time_decay_mults[2])
                        elif bars_elapsed > int(time_decay_bars[1]):
                            mult = float(time_decay_mults[1])
                        elif bars_elapsed > int(time_decay_bars[0]):
                            mult = float(time_decay_mults[0])
                        else:
                            mult = 1.0
                        eff_dip = base_dip * mult
                        eff_target = (ref_px - eff_dip) if sig.action == "BUY" \\
                                     else (ref_px + eff_dip)
                    else:
                        eff_target = target0

                    if sig.action == "BUY":
                        if ad.lows[bar] <= eff_target:
                            fill_px = eff_target if use_time_decay_price \\
                                      else target0
                            stage1_fill = (bar, fill_px)
                            break
                    else:
                        if ad.highs[bar] >= eff_target:
                            fill_px = eff_target if use_time_decay_price \\
                                      else target0
                            stage1_fill = (bar, fill_px)
                            break"""

    src = replace_once(src, old_stage1_block, new_stage1_block, "precompute_entry_fills_stage1")

    # ── 6. _advance: move BEEsc / BEEsc-Cancel after sub-bars & gate close-based exits on cidx > entry_ci ──
    beesc_start = "        # ══ [BEEsc-FIX] Price Trigger — يجمع sig_opp من نفس الشمعة ══"
    beesc_end = "        # ── Determine sub-bar iteration range for this bar ──"
    i_bs = src.index(beesc_start)
    i_be = src.index(beesc_end)
    beesc_raw = src[i_bs:i_be]

    # Remove BEEsc block from top of `for cidx` loop when strict parity is on
    beesc_guarded_top = (
        "        if not getattr(CFG, 'PARITY_STRICT_BACKTEST', True):\n"
        + "\n".join("    " + ln if ln else "" for ln in beesc_raw.splitlines())
        + "\n"
    )
    src = replace_between(
        src,
        beesc_start,
        beesc_end,
        beesc_guarded_top,
        "advance_guard_top_beesc",
    )

    # Inject BEEsc at bottom of bar (after sub-bar loop) + gate physics on cidx > pos.entry_ci
    physics_anchor = "        # ── Physics-based exits (close-only, per main bar) ──"
    beesc_post_block = (
        "        # ══ [PARITY-PATCH v1] Close-based checks ONLY on strictly post-entry bars ══\n"
        "        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True) and cidx <= pos.entry_ci:\n"
        "            continue\n\n"
        "        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True):\n"
        + "\n".join("    " + ln if ln else "" for ln in beesc_raw.splitlines())
        + "\n"
        + physics_anchor
    )
    src = replace_once(src, physics_anchor, beesc_post_block, "advance_post_beesc_and_physics_gate")

    # ── 7. simulate_portfolio: _close entry fee, _partial_tp slippage/fee, entry taker & current_ci ──
    src = replace_once(
        src,
        """        # ══ [FEES] entry is maker (GTX); exit is maker or taker ══
        entry_fee = pos.pos_size * pos.entry_px * CFG.MAKER_FEE""",
        """        # ══ [FEES / PARITY-PATCH v1] entry fee matches maker vs marketable taker ══
        _entry_fee_rate = (CFG.TAKER_FEE
                           if getattr(pos, 'entry_is_taker', False)
                           else CFG.MAKER_FEE)
        entry_fee = pos.pos_size * pos.entry_px * _entry_fee_rate""",
        "simulate_close_entry_fee",
    )

    src = replace_once(
        src,
        """        adv_here = ad_here = pos.entry_cap  # placeholder — see below
        # Compute gross PnL for the partial close
        if sig.action == "BUY":
            _gross = (px - pos.entry_px) * _close_qty
        else:
            _gross = (pos.entry_px - px) * _close_qty
        _entry_fee = _close_qty * pos.entry_px * CFG.MAKER_FEE
        _exit_fee  = _close_qty * px * CFG.TAKER_FEE""",
        """        _ad_p = assets.get(sig.symbol)
        adv_here = (float(_ad_p.adv_usd[min(ci, len(_ad_p.adv_usd) - 1)])
                    if _ad_p is not None and len(_ad_p.adv_usd) > 0
                    else 1e8)
        _exit_act_p = "SELL" if sig.action == "BUY" else "BUY"
        _px_p = (apply_slippage(px, _close_qty, adv_here, _exit_act_p,
                                mode, is_taker=True)
                 if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                 else px)
        # Compute gross PnL for the partial close
        if sig.action == "BUY":
            _gross = (_px_p - pos.entry_px) * _close_qty
        else:
            _gross = (pos.entry_px - _px_p) * _close_qty
        _entry_fee_rate_p = (CFG.TAKER_FEE
                             if getattr(pos, 'entry_is_taker', False)
                             else CFG.MAKER_FEE)
        _entry_fee = _close_qty * pos.entry_px * _entry_fee_rate_p
        _exit_fee  = _close_qty * _px_p * CFG.TAKER_FEE""",
        "simulate_partial_tp_parity",
    )

    src = replace_once(
        src,
        """        opt_sub_idx = 0
        if (ad.sub_highs is not None and ad.sub_lows is not None
                and ad.sub_per_main >= 2
                and 0 <= opt_ci < ad.sub_highs.shape[0]):""",
        """        _is_mkt_entry = bool(
            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)
        )
        opt_sub_idx = -1 if _is_mkt_entry else 0
        if (not _is_mkt_entry
                and ad.sub_highs is not None and ad.sub_lows is not None
                and ad.sub_per_main >= 2
                and 0 <= opt_ci < ad.sub_highs.shape[0]):""",
        "simulate_entry_sub_idx",
    )

    src = replace_once(
        src,
        """        # تنفيذ الانزلاق (مساوي لصفر لأننا صانعي سيولة Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action, mode)""",
        """        # تنفيذ الانزلاق (Taker عند Marketable، و 0 عند Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action,
                                   mode, is_taker=_is_mkt_entry)""",
        "simulate_entry_slippage",
    )

    src = replace_once(
        src,
        """        open_pos[sym] = OpenPosition(
            symbol=sym, signal=sig,
            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,
            entry_cap=capital, entry_ci=opt_ci, current_ci=opt_ci,
            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
        )""",
        """        _has_sub_bt = (
            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
            and ad.sub_highs is not None and ad.sub_lows is not None
            and ad.sub_per_main >= 2
        )
        open_pos[sym] = OpenPosition(
            symbol=sym, signal=sig,
            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,
            entry_cap=capital, entry_ci=opt_ci,
            current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci),
            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_mkt_entry,
        )""",
        "simulate_open_position_init",
    )

    # ── 8. compute_rule_thresholds: no future test leakage ──
    src = replace_once(
        src,
        """            # sample every 10th bar for speed
            for ci in range(100, n, 10):""",
        """            # [PARITY-PATCH v1] sample strictly from training window (no future leakage)
            _end_ci_rt = n
            if getattr(CFG, 'PARITY_STRICT_BACKTEST', True):
                _t_lim = int(getattr(ad, 'feat_start', 0)) + int(getattr(ad, 'train_end', n))
                if _t_lim >= 120:
                    _end_ci_rt = min(n, _t_lim)
            for ci in range(100, _end_ci_rt, 10):""",
        "rule_filter_leakage",
    )

    # ── 9. place_pending_entry: support LIVE_ENTRY_MARKETABLE toggle + honor PO_MAX_WAIT_S ──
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
        _use_mkt = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))
        if not _use_mkt:
            # Pure GTX Post-Only Maker path (matches --entry-exec maker)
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
        """    # ══ [UNIFIED / PARITY-PATCH v1] Respect PO_MAX_WAIT_S cap ══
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

    # ── 10. run_live: held-symbol fetch days, bar-lock, staleness gate, signal_still_valid ──
    src = replace_once(
        src,
        "        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=60, workers=3)",
        "        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=_live_history_days, workers=3)",
        "run_live_held_days",
    )

    old_live_entry_gate = """            if (len(open_pos_live) < effective_max
                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):"""
    new_live_entry_gate = """            # ══ [PARITY-PATCH v1] Track latest closed bar across assets ══
            _latest_bar_key = None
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

            # If slots are ALREADY full when a closed bar arrives, lock that bar
            # so later early exits don't re-enter stale signals mid-candle.
            if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                    and _latest_bar_key is not None
                    and len(open_pos_live) >= effective_max
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                if _latest_bar_key not in _LIVE_CONSUMED_SIGNALS:
                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                    _save_live_consumed_signals()

            if (len(open_pos_live) < effective_max
                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):"""

    src = replace_once(src, old_live_entry_gate, new_live_entry_gate, "run_live_bar_lock_header")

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
                _bar_already_done = (
                    getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                    and _latest_bar_key is not None
                    and _latest_bar_key in _LIVE_CONSUMED_SIGNALS
                )
                if _bar_already_done:
                    _ordered_sigs = []

                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    # ══ [PARITY-PATCH v1] Bar-close staleness gate ══
                    try:
                        _tf_sec_sg = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _sig_ts_u = pd.Timestamp(sig.timestamp)
                        if _sig_ts_u.tz is None:
                            _sig_ts_u = _sig_ts_u.tz_localize('UTC')
                        _bar_close_ep = float(_sig_ts_u.timestamp()) + float(_tf_sec_sg)
                        _max_age_s = float(getattr(CFG, 'LIVE_SIGNAL_MAX_AGE_S', 0.0) or 0.0)
                        if _max_age_s <= 0.0:
                            _po_w_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
                            if _po_w_s > 0.0:
                                _max_age_s = _po_w_s
                            elif getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True):
                                _max_age_s = 300.0
                            else:
                                _max_age_s = float(_tf_sec_sg)
                        _sig_age_s = time.time() - _bar_close_ep
                        if _sig_age_s > _max_age_s:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} stale "
                                     f"({_sig_age_s:.0f}s > {_max_age_s:.0f}s) — skipped")
                            continue
                    except Exception:
                        pass

                    # ══ [EARLY-SKIP] قبل أي حساب فيزيائي ══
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

    # Add signal_still_valid check right after `ad = assets[sym]` in run_live
    src = replace_once(
        src,
        """                    ad = assets[sym]
                    
                    _lv_clip_sl(sig, sym)""",
        """                    ad = assets[sym]

                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and len(ad.closes) >= 2):
                        _sv_ok, _sv_rsn = signal_still_valid(
                            ad, sig, len(ad.closes) - 1, max_age_bars=2
                        )
                        if not _sv_ok:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} drifted: {_sv_rsn}")
                            continue

                    _lv_clip_sl(sig, sym)""",
        "run_live_signal_still_valid",
    )

    # Lock the bar after completing the single pass of _ordered_sigs
    src = replace_once(
        src,
        """                    except Exception as e:
                        log.error(f"[Entry] {sym} exception: {e}")

            # ══ Periodic reconcile ══""",
        """                    except Exception as e:
                        log.error(f"[Entry] {sym} exception: {e}")

                # ══ [PARITY-PATCH v1] Mark bar completed after single evaluation pass ══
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

    # ── 11. main(): uncomment TRAIL_USE_SUBBARS_ONLY & add CLI flags ──
    src = replace_once(
        src,
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    args = p.parse_args()""",
        """    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    p.add_argument("--entry-exec", choices=["marketable", "maker"], default=None,
                   help="[Parity] Entry execution mode for BOTH backtest & live "
                        "(default: marketable)")
    p.add_argument("--no-strict-parity", action="store_true",
                   help="[Parity] Disable strict backtest/live parity fixes")
    p.add_argument("--allow-bar-cascade", action="store_true",
                   help="[Parity] Allow live to cascade into next signals of same bar")
    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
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
        """    if getattr(args, "no_strict_parity", False):
        CFG.PARITY_STRICT_BACKTEST = False
        log.warning("[Parity] PARITY_STRICT_BACKTEST DISABLED")
    if getattr(args, "allow_bar_cascade", False):
        CFG.LIVE_SINGLE_PASS_PER_BAR = False
        log.warning("[Parity] LIVE_SINGLE_PASS_PER_BAR DISABLED (cascade allowed)")
    if getattr(args, "entry_exec", None) is not None:
        CFG.LIVE_ENTRY_MARKETABLE = (args.entry_exec == "marketable")
    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)
    log.info(f"[Parity] strict={CFG.PARITY_STRICT_BACKTEST} "
             f"entry_exec={'marketable' if CFG.LIVE_ENTRY_MARKETABLE else 'maker'} "
             f"single_pass_bar={CFG.LIVE_SINGLE_PASS_PER_BAR}")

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

    # Validate Python syntax before returning
    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(description="Apply Backtest<->Live parity patch")
    parser.add_argument("--target", default=TARGET_DEFAULT,
                        help=f"Target script path (default: {TARGET_DEFAULT})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Verify anchors and syntax without writing target")
    parser.add_argument("--restore", action="store_true",
                        help="Restore the most recent .bak backup")
    args = parser.parse_args()

    target = args.target
    if not os.path.exists(target):
        print(f"ERROR: Target file not found: {target}", file=sys.stderr)
        sys.exit(1)

    if args.restore:
        baks = sorted(
            f for f in os.listdir(os.path.dirname(os.path.abspath(target)) or ".")
            if f.startswith(os.path.basename(target) + ".bak_")
        )
        if not baks:
            print("ERROR: No backup found to restore.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(os.path.dirname(os.path.abspath(target)), baks[-1])
        shutil.copy2(latest, target)
        print(f"Restored {target} from {latest}")
        return

    with open(target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_patches(original)

    if args.dry_run:
        print("DRY-RUN OK: All 11 patch anchors matched and AST parsed cleanly.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak_path = f"{target}.bak_{ts}"
    shutil.copy2(target, bak_path)

    tmp_path = f"{target}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(patched)
    os.replace(tmp_path, target)

    print(f"SUCCESS: Patched {target}")
    print(f"BACKUP : {bak_path}")
    print("AST    : Valid Python syntax verified.")


if __name__ == "__main__":
    main()
