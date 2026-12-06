#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_phase3_slicer.py
----------------------
Implements Live Quantum Order Slicer, Tiered Bracket MMR, Split
Protective Brackets, and Closed-Loop Anti-Liquidation Exit Escalation on:
  trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_2.py

Backtest engine is left 100% untouched.
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3.py"
REQ_MARKER = "# ═══ [PHASE2-HARDENED-V1-APPLIED] ═══"
MARKER = "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_phase3_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has PHASE3-SLICER-V1 applied.")
    if REQ_MARKER not in src:
        raise RuntimeError(
            "Expected PHASE2-HARDENED-V1-APPLIED in target file first."
        )

    # ── 0. Top marker ──
    src = replace_once(
        src,
        REQ_MARKER,
        f"{MARKER}\n{REQ_MARKER}",
        "top_marker",
    )

    # ── 1. Config: Slicer & Escalation parameters ──
    src = replace_once(
        src,
        "    AUDIT_JSON_MAX_RECORDS: int = 2000          # Rolling cap inside audit_state_<mode>.json\n\nCFG = Config()",
        """    AUDIT_JSON_MAX_RECORDS: int = 2000          # Rolling cap inside audit_state_<mode>.json
    # ══ [PHASE-3 LIVE ORDER SLICER & ANTI-LIQ EXIT ESCALATION] ══
    SLICER_ENABLED: bool = True
    SLICER_MAX_CHUNK_USD: float = 25000.0       # Dollar cap per slice (also capped by exchange maxQty & book)
    SLICER_BOOK_DEPTH_FRAC: float = 0.40        # Max slice size = 40% of top-5 book liquidity
    SLICER_MIN_BOOK_CHUNK_USD: float = 250.0    # Floor for book-based cap (exchange maxQty always enforced)
    SLICER_PACING_MS: int = 80                  # Micro-burst interval between Marketable slices (ms)
    SLICER_ENTRY_MAX_CHASE_BPS: float = 80.0    # Abort remaining entry slices if mid drifts > 80 bps
    SLICER_LIMIT_STACK_TICKS: int = 1           # Tick step for stacked Limit slices (0=same price, 1=tight stack)
    SLICER_LIMIT_BATCH_WORKERS: int = 5         # Parallel submission threads for stacked Limit slices
    SLICER_EXIT_ESCALATION_LIQ_PCT: float = 0.50  # Force Panic Market Sweep if LiqProgress >= 50%

CFG = Config()""",
        "config_phase3_fields",
    )

    # ── 2. Inject Phase-3 Slicer Engine right above Phase-2 helpers ──
    slicer_engine = """# ════════════════════════════════════════════════════════════════
# § 18.980  PHASE-3: QUANTUM ORDER SLICER & CLOSED-LOOP EXIT ENGINE
# ════════════════════════════════════════════════════════════════

_SYMBOL_CAPS_CACHE: Dict[str, Dict] = {}
_SYMBOL_TIERS_FULL: Dict[str, List[Dict]] = {}


def _get_symbol_order_caps(exchange, sym: str, price: float,
                           is_market_like: bool = True) -> Dict:
    \"\"\"
    Reads real Binance LOT_SIZE / MARKET_LOT_SIZE / cost limits.
    Returns {'max_qty', 'min_qty', 'min_notional'}.
    \"\"\"
    eff_min, amt_min = _get_symbol_min_limits(exchange, sym, price)
    max_qty_lim = 1e12
    max_qty_mkt = 1e12

    caps = _SYMBOL_CAPS_CACHE.get(sym)
    if caps is None and exchange is not None:
        try:
            mkt = exchange.market(sym)
            lims = mkt.get('limits') or {}
            qmax = (lims.get('amount') or {}).get('max')
            if qmax is not None and float(qmax) > 0:
                max_qty_lim = float(qmax)
            info = mkt.get('info') or {}
            for flt in (info.get('filters') or []):
                if not isinstance(flt, dict):
                    continue
                ft = flt.get('filterType')
                if ft == 'LOT_SIZE' and flt.get('maxQty'):
                    v = float(flt['maxQty'])
                    if v > 0:
                        max_qty_lim = min(max_qty_lim, v)
                elif ft == 'MARKET_LOT_SIZE' and flt.get('maxQty'):
                    v = float(flt['maxQty'])
                    if v > 0:
                        max_qty_mkt = min(max_qty_mkt, v)
            caps = {'max_lim': max_qty_lim, 'max_mkt': max_qty_mkt}
            _SYMBOL_CAPS_CACHE[sym] = caps
        except Exception:
            caps = {'max_lim': 1e12, 'max_mkt': 1e12}
    elif caps is not None:
        max_qty_lim = caps['max_lim']
        max_qty_mkt = caps['max_mkt']

    raw_max = min(max_qty_lim, max_qty_mkt) if is_market_like else max_qty_lim
    safe_max = raw_max * 0.90 if raw_max < 1e11 else 1e12
    return {
        'max_qty': float(safe_max),
        'min_qty': float(amt_min),
        'min_notional': float(eff_min),
    }


def _get_tiered_mmr_for_notional(exchange, sym: str,
                                 target_notional: float) -> Tuple[float, Optional[int]]:
    \"\"\"
    Looks up the true maintenanceMarginRate and maxLeverage for the exact
    Binance leverage bracket matching `target_notional`.
    \"\"\"
    fb_mmr = _get_mmr_for_symbol(exchange, sym) if exchange else float(getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02))
    tiers = _SYMBOL_TIERS_FULL.get(sym)
    if tiers is None and exchange is not None:
        try:
            raw = _safe_api_call(exchange, 'fetch_leverage_tiers', [sym], weight=2.0, retries=1)
            entry = _extract_tier_entry(raw, sym)
            tlist = (entry or {}).get('tiers') or []
            parsed = []
            for t in tlist:
                try:
                    parsed.append({
                        'min': float(t.get('minNotional') or 0.0),
                        'max': float(t.get('maxNotional') or 1e18),
                        'mmr': float(t.get('maintenanceMarginRate') or fb_mmr),
                        'max_lev': int(t.get('maxLeverage') or CFG.LEVERAGE_MAX),
                    })
                except Exception:
                    continue
            if parsed:
                parsed.sort(key=lambda x: x['min'])
                _SYMBOL_TIERS_FULL[sym] = parsed
                tiers = parsed
        except Exception:
            tiers = None

    if not tiers:
        return fb_mmr, None

    nt = max(float(target_notional or 0.0), 0.0)
    chosen = tiers[0]
    for br in tiers:
        if br['min'] <= nt <= br['max']:
            chosen = br
            break
        if nt > br['max']:
            chosen = br
    return float(chosen['mmr']), int(chosen['max_lev'])


def _plan_order_chunks(exchange, sym: str, total_qty: float, price: float,
                       is_market_like: bool = True, ob: Optional[Dict] = None,
                       side: str = 'buy') -> List[float]:
    \"\"\"
    Splits `total_qty` into valid precision-snapped chunks respecting:
      1) exchange LOT_SIZE / MARKET_LOT_SIZE maxQty
      2) top-5 order book liquidity cap (when ob is provided)
      3) SLICER_MAX_CHUNK_USD cap
      4) Anti-dust merging (no chunk below exchange min_notional)
    \"\"\"
    if total_qty <= 0 or price <= 0:
        return []
    q_tot = _snap_qty(exchange, sym, float(total_qty))
    if q_tot <= 0:
        return []
    if not getattr(CFG, 'SLICER_ENABLED', True):
        return [q_tot]

    caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=is_market_like)
    exch_max = caps['max_qty']
    min_not = caps['min_notional']
    min_qty_by_not = min_not / max(price, 1e-12)

    # Book liquidity cap
    book_cap_qty = 1e12
    if ob is not None:
        try:
            levels = (ob.get('asks') if side == 'buy' else ob.get('bids')) or []
            top5_q = sum(float(x[1]) for x in levels[:5])
            if top5_q > 0:
                frac = float(getattr(CFG, 'SLICER_BOOK_DEPTH_FRAC', 0.40))
                min_bk_q = float(getattr(CFG, 'SLICER_MIN_BOOK_CHUNK_USD', 250.0)) / price
                book_cap_qty = max(top5_q * frac, min_bk_q)
        except Exception:
            pass

    usd_cap_qty = float(getattr(CFG, 'SLICER_MAX_CHUNK_USD', 25000.0)) / price
    chunk_cap = min(exch_max, book_cap_qty, usd_cap_qty)
    chunk_cap = max(chunk_cap, min_qty_by_not * 1.05)
    # Never exceed exchange hard max
    if exch_max < 1e11:
        chunk_cap = min(chunk_cap, exch_max)

    if q_tot <= chunk_cap * 1.02:
        return [q_tot]

    n_chunks = max(2, int(np.ceil(q_tot / max(chunk_cap, 1e-12))))
    # Ensure each balanced slice is above min_notional
    while n_chunks > 1 and (q_tot / n_chunks) < min_qty_by_not * 1.05:
        n_chunks -= 1
    if n_chunks <= 1:
        return [q_tot]

    raw_each = q_tot / n_chunks
    q_each = _snap_qty(exchange, sym, raw_each)
    if q_each <= 0:
        return [q_tot]

    chunks = [q_each] * (n_chunks - 1)
    rem = _snap_qty(exchange, sym, max(0.0, q_tot - sum(chunks)))
    if rem > 0:
        if rem * price < min_not and len(chunks) > 0 and (chunks[-1] + rem) <= exch_max:
            chunks[-1] = _snap_qty(exchange, sym, chunks[-1] + rem)
        elif rem * price >= min_not:
            chunks.append(rem)
    return [c for c in chunks if c > 0]


def _place_split_protective_orders(exchange, sym: str, pos: Dict) -> bool:
    \"\"\"
    Places protective SL, Partial-TP, and Full-TP orders, splitting across
    multiple reduceOnly orders whenever total qty exceeds exchange maxQty.
    \"\"\"
    try:
        action = pos.get('action')
        sl = float(pos.get('sl') or 0)
        tp = float(pos.get('tp1') or 0)
        qty = _snap_qty(exchange, sym, float(pos.get('qty') or 0))
        if action not in ('BUY', 'SELL') or sl <= 0 or tp <= 0 or qty <= 0:
            return False

        close_side = 'sell' if action == 'BUY' else 'buy'
        wt = str(getattr(CFG, 'PROTECTIVE_WORKING_TYPE', 'MARK_PRICE'))
        _cancel_all_protective_orders(exchange, sym)
        time.sleep(0.25)

        def _snap_p(px_v):
            try:
                return float(exchange.price_to_precision(sym, float(px_v)))
            except Exception:
                return float(px_v)

        sl = _snap_p(sl)
        tp = _snap_p(tp)

        # 1. Split SL orders
        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))
        _sl_buf_base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))
        _sb_pos = float(pos.get('_sigma_bar') or 0.0)
        _sl_buf = min(0.015, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base
        sl_chunks = _plan_order_chunks(exchange, sym, qty, sl, is_market_like=(not _use_sl_limit), side=close_side)
        if not sl_chunks:
            sl_chunks = [qty]

        sl_ok_qty = 0.0
        _tick_s = _get_tick_size(exchange, sym) or (sl * 1e-5)
        for _i, _cq in enumerate(sl_chunks):
            _trig_s = _snap_p(sl - _i * _tick_s) if close_side == 'sell' else _snap_p(sl + _i * _tick_s)
            if _use_sl_limit:
                _lim_p = _snap_p(_trig_s * (1.0 - _sl_buf) if close_side == 'sell' else _trig_s * (1.0 + _sl_buf))
                try:
                    _safe_api_call(
                        exchange, 'create_order', sym, 'STOP', close_side, _cq, _lim_p,
                        allow_retry=False, weight=1.0,
                        params={'stopPrice': _trig_s, 'reduceOnly': True, 'workingType': wt, 'timeInForce': 'GTC'},
                    )
                    sl_ok_qty += _cq
                    continue
                except Exception:
                    pass
            try:
                _safe_api_call(
                    exchange, 'create_order', sym, 'STOP_MARKET', close_side, _cq, None,
                    allow_retry=False, weight=1.0,
                    params={'stopPrice': _trig_s, 'reduceOnly': True, 'workingType': wt},
                )
                sl_ok_qty += _cq
            except Exception as _e:
                log.warning(f"[SplitProt] {sym} SL slice #{_i} failed: {_e}")

        # 2. Partial TP + Full TP (split by MARKET_LOT_SIZE)
        _partial_pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.0))
        _partial_enabled = (
            bool(getattr(CFG, 'PARTIAL_TP_ENABLED', False))
            and 0.0 < _partial_pct < 1.0
            and not pos.get('_partial_taken', False)
        )
        _sl_d0 = float(pos.get('sl_dist_initial') or 0.0)
        _entry_p = float(pos.get('entry') or 0.0)
        _p_price = 0.0
        if _partial_enabled and _sl_d0 > 0 and _entry_p > 0:
            _pr = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))
            _p_price = _snap_p(_entry_p + _sl_d0 * _pr if action == 'BUY' else _entry_p - _sl_d0 * _pr)
            if (action == 'BUY' and _p_price >= tp) or (action == 'SELL' and _p_price <= tp) or _p_price <= 0:
                _partial_enabled = False

        _p_qty = _snap_qty(exchange, sym, qty * _partial_pct) if _partial_enabled else 0.0
        _f_qty = _snap_qty(exchange, sym, max(0.0, qty - _p_qty)) if _partial_enabled else qty
        if _partial_enabled and (_p_qty <= 0 or _f_qty <= 0):
            _partial_enabled = False
            _p_qty, _f_qty = 0.0, qty

        tp_ok_qty = 0.0
        if _partial_enabled and _p_qty > 0:
            for _i, _cq in enumerate(_plan_order_chunks(exchange, sym, _p_qty, _p_price, is_market_like=True, side=close_side)):
                try:
                    _safe_api_call(
                        exchange, 'create_order', sym, 'TAKE_PROFIT_MARKET', close_side, _cq, None,
                        allow_retry=False, weight=1.0,
                        params={'stopPrice': _p_price, 'reduceOnly': True, 'workingType': wt},
                    )
                    tp_ok_qty += _cq
                except Exception as _e:
                    log.debug(f"[SplitProt] {sym} partial-TP slice #{_i} failed: {_e}")
        pos['_broker_partial'] = bool(_partial_enabled and tp_ok_qty > 0)

        for _i, _cq in enumerate(_plan_order_chunks(exchange, sym, _f_qty, tp, is_market_like=True, side=close_side)):
            try:
                _safe_api_call(
                    exchange, 'create_order', sym, 'TAKE_PROFIT_MARKET', close_side, _cq, None,
                    allow_retry=False, weight=1.0,
                    params={'stopPrice': tp, 'reduceOnly': True, 'workingType': wt},
                )
                tp_ok_qty += _cq
            except Exception as _e:
                log.warning(f"[SplitProt] {sym} full-TP slice #{_i} failed: {_e}")

        pos['_split_prot'] = True
        _ok = (sl_ok_qty >= qty * 0.90) and (tp_ok_qty >= qty * 0.90)
        log.info(
            f"[SplitProt] {sym} placed SL({len(sl_chunks)} slices, qty={sl_ok_qty}/{qty}) "
            f"& TP(qty={tp_ok_qty}/{qty}) -> ok={_ok}"
        )
        _audit_emit_order(
            f"{pos.get('order_uid', sym)}_SPLIT_PROT", pos.get('opp_id', ''), sym,
            'PROTECTIVE_SL', ('OPEN' if _ok else 'PARTIAL'),
            side=close_side, requested_qty=qty, filled_qty=sl_ok_qty,
            stop_price=sl, note=f"slices={len(sl_chunks)}",
        )
        return _ok
    except Exception as e:
        log.warning(f"[SplitProt] {sym} failed: {e}")
        return False


def _execute_sliced_marketable_entry(exchange, sym: str, side: str, total_qty: float,
                                     chunks: List[float], sig, ad, leverage: int,
                                     timeout_s: float, audit_uid: str, audit_opp_id: str,
                                     t_start: float) -> Optional[Dict]:
    \"\"\"
    Micro-burst Marketable entry for large orders:
      - Paces slices every SLICER_PACING_MS (80ms) to allow top-of-book refill
      - Checks max-chase guard against initial mid
      - Immediately places interim protective SL if filled > 0
      - Returns a closed pending record so monitor_pending_orders promotes VWAP cleanly
    \"\"\"
    pacing_s = max(0.02, float(getattr(CFG, 'SLICER_PACING_MS', 80)) / 1000.0)
    buf_bps = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0))
    max_chase_bps = float(getattr(CFG, 'SLICER_ENTRY_MAX_CHASE_BPS', 80.0))

    init_mid = 0.0
    total_filled = 0.0
    total_cost = 0.0
    last_oid = ""
    last_bid = 0.0
    last_ask = 0.0

    log.info(
        f"⚡ [Slicer-Mkt-Entry] {sig.action} {sym} splitting {total_qty:.6f} "
        f"into {len(chunks)} chunks ({[round(c, 6) for c in chunks[:5]]}...)"
    )

    for idx, cq in enumerate(chunks):
        try:
            ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)
            bb = float(ob['bids'][0][0])
            ba = float(ob['asks'][0][0])
            last_bid, last_ask = bb, ba
            mid = 0.5 * (bb + ba)
            if init_mid <= 0.0:
                init_mid = mid
            # Max-chase check on slices after first
            if idx > 0 and init_mid > 0:
                drift = ((mid - init_mid) / init_mid * 1e4) if side == 'buy' else ((init_mid - mid) / init_mid * 1e4)
                if drift > max_chase_bps:
                    log.warning(
                        f"[Slicer-Mkt-Entry] {sym} slice #{idx+1} aborted: "
                        f"chased +{drift:.1f}bps > {max_chase_bps:.1f}bps"
                    )
                    break

            px_lim = (ba * (1.0 + buf_bps * 1e-4)) if side == 'buy' else (bb * (1.0 - buf_bps * 1e-4))
            try:
                px_lim = float(exchange.price_to_precision(sym, px_lim))
            except Exception:
                pass

            # Use IOC so unfilled part never stays dangling as resting limit
            o = _safe_api_call(
                exchange, 'create_order', sym, 'limit', side, cq, px_lim,
                allow_retry=False, weight=1.0, params={'timeInForce': 'IOC'},
            )
            oid = str(o.get('id') or '')
            last_oid = oid
            fq = float(o.get('filled') or 0.0)
            fp = float(o.get('average') or o.get('price') or (ba if side == 'buy' else bb))
            if fq <= 0.0 and oid:
                v = verify_fill(exchange, oid, sym, timeout_s=1.0)
                if v and v.get('filled'):
                    fq = float(v.get('qty') or 0.0)
                    fp = float(v.get('avg_price') or fp)

            if fq > 0.0:
                total_filled += fq
                total_cost += fq * fp
                _audit_emit_order(
                    f"{audit_uid}_C{idx}", audit_opp_id, sym, 'ENTRY', 'FILLED',
                    exchange_order_id=oid, side=side, order_type='limit_ioc',
                    exec_mode='sliced_marketable', requested_qty=cq, requested_price=px_lim,
                    filled_qty=fq, avg_fill_price=fp,
                    note=f"chunk {idx+1}/{len(chunks)}",
                )
            else:
                _audit_emit_order(
                    f"{audit_uid}_C{idx}", audit_opp_id, sym, 'ENTRY', 'EXPIRED',
                    exchange_order_id=oid, side=side, order_type='limit_ioc',
                    exec_mode='sliced_marketable', requested_qty=cq, requested_price=px_lim,
                    note=f"chunk {idx+1}/{len(chunks)} ioc_no_fill",
                )
        except Exception as e:
            log.warning(f"[Slicer-Mkt-Entry] {sym} chunk #{idx+1} failed: {e}")
            _audit_emit_order(
                f"{audit_uid}_C{idx}", audit_opp_id, sym, 'ENTRY', 'REJECTED',
                side=side, exec_mode='sliced_marketable', requested_qty=cq, error=str(e)[:120],
            )
            if idx == 0:
                return None
            break

        if idx < len(chunks) - 1:
            time.sleep(pacing_s)

    if total_filled <= 0.0:
        return None

    vwap = total_cost / total_filled
    orig_sl_dist = float(abs(sig.price - sig.sl))
    orig_tp_dist = float(abs(sig.tp1 - sig.price))

    # Immediate interim protection on exchange before returning to main loop
    try:
        _interim_sl = (vwap - orig_sl_dist) if sig.action == 'BUY' else (vwap + orig_sl_dist)
        _interim_tp = (vwap + orig_tp_dist) if sig.action == 'BUY' else (vwap - orig_tp_dist)
        _interim_pos = {
            'action': sig.action, 'entry': vwap, 'qty': total_filled,
            'sl': _interim_sl, 'tp1': _interim_tp,
            'sl_dist_initial': orig_sl_dist, 'order_uid': audit_uid, 'opp_id': audit_opp_id,
        }
        _place_protective_orders(exchange, sym, _interim_pos)
    except Exception as _pe:
        log.debug(f"[Slicer-Mkt-Entry] interim protection note {sym}: {_pe}")

    entry_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1)) if ad is not None else 0
    rec = {
        'order_id': last_oid,
        'sym': sym, 'side': side, 'action': sig.action,
        'qty': float(total_qty), 'price': float(vwap),
        'orig_sl_dist': orig_sl_dist, 'orig_tp_dist': orig_tp_dist,
        'T_info': float(sig.T_info_val), 'dyn_risk': float(sig.dynamic_risk),
        'leverage': int(leverage), 'entry_fi': int(entry_fi),
        'placed_at': time.time(), 'timeout_s': float(timeout_s),
        'status': 'closed', 'filled': float(total_filled), 'avg_price': float(vwap),
        'signal_ref': sig, '_orig_score': float(getattr(sig, 'score', 0.0)),
        'score_ref': float(sig.score), 'capital_at_placement': 0.0,
        'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),
        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),
        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),
        'decay_stage': 0, 'ad_ref': ad,
        'execution_mode': 'sliced_marketable',
        'marketable_px': float(vwap),
        'order_uid': audit_uid, 'opp_id': audit_opp_id,
        'is_sliced': True, 'is_marketable_burst': True,
        'child_orders': [],
    }
    _PENDING_ORDERS[sym] = rec
    _lat_ms = round((time.time() - t_start) * 1000.0, 1)
    _audit_emit_order(
        audit_uid, audit_opp_id, sym, 'ENTRY', 'FILLED',
        exchange_order_id=last_oid, side=side, exec_mode='sliced_marketable',
        requested_qty=float(total_qty), filled_qty=float(total_filled),
        avg_fill_price=float(vwap), latency_ms=_lat_ms,
        note=f"chunks={len(chunks)} fill={total_filled/total_qty*100:.1f}%",
    )
    log.info(
        f"✅ [Slicer-Mkt-Entry] {sig.action} {sym} filled {total_filled:.6f}/{total_qty:.6f} "
        f"@ VWAP={vwap:.6f} in {_lat_ms:.0f}ms"
    )
    return rec


def _execute_sliced_limit_entry(exchange, sym: str, side: str, total_qty: float,
                                chunks: List[float], base_target: float, sig, ad,
                                leverage: int, timeout_s: float, audit_uid: str,
                                audit_opp_id: str, t_start: float) -> Optional[Dict]:
    \"\"\"
    Fast parallel stacked GTX Limit entry for large orders:
      - Places slices stacked tightly (0, 1, 2 ticks) safely inside best bid/ask
      - Submits concurrently via ThreadPoolExecutor for simultaneous queue priority
    \"\"\"
    try:
        ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)
        bb, ba = float(ob['bids'][0][0]), float(ob['asks'][0][0])
    except Exception:
        bb, ba = 0.0, 0.0

    tick = _get_tick_size(exchange, sym) or (base_target * 1e-5)
    stack_ticks = int(getattr(CFG, 'SLICER_LIMIT_STACK_TICKS', 1))
    max_clamp_bps = float(getattr(CFG, 'LIVE_MAKER_CLAMP_MAX_BPS', 15.0))

    anchor_px = float(base_target)
    if bb > 0 and ba > 0:
        if side == 'buy' and anchor_px >= ba:
            anchor_px = min(bb, ba - tick)
        elif side == 'sell' and anchor_px <= bb:
            anchor_px = max(ba, bb + tick)
        if abs(base_target - anchor_px) / max(base_target, 1e-12) * 1e4 > max_clamp_bps:
            log.info(f"[Slicer-GTX] {sym} crossed beyond clamp cap — skip")
            return None

    # Build stacked prices
    tasks = []
    for idx, cq in enumerate(chunks):
        off_t = idx * stack_ticks * tick
        px_i = (anchor_px - off_t) if side == 'buy' else (anchor_px + off_t)
        try:
            px_i = float(exchange.price_to_precision(sym, px_i))
        except Exception:
            pass
        tasks.append((idx, cq, px_i))

    def _submit_one(item):
        _idx, _cq, _px = item
        _cuid = f"{audit_uid}_L{_idx}"
        try:
            o = exchange.create_order(sym, 'limit', side, _cq, _px, params={'timeInForce': 'GTX'})
            _oid = str(o.get('id') or '')
            _audit_emit_order(
                _cuid, audit_opp_id, sym, 'ENTRY', 'OPEN',
                exchange_order_id=_oid, side=side, order_type='limit',
                exec_mode='sliced_gtx', requested_qty=_cq, requested_price=_px,
                note=f"stack #{_idx+1}/{len(chunks)}",
            )
            return {'idx': _idx, 'order_id': _oid, 'qty': float(_cq), 'price': float(_px),
                    'filled': 0.0, 'avg_price': 0.0, 'status': 'open', 'order_uid': _cuid}
        except Exception as _e:
            _audit_emit_order(
                _cuid, audit_opp_id, sym, 'ENTRY', 'REJECTED',
                side=side, exec_mode='sliced_gtx', requested_qty=_cq, requested_price=_px,
                error=str(_e)[:120],
            )
            return None

    workers = min(len(tasks), int(getattr(CFG, 'SLICER_LIMIT_BATCH_WORKERS', 5)))
    children = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for res in ex.map(_submit_one, tasks):
            if res is not None:
                children.append(res)

    if not children:
        return None

    entry_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1)) if ad is not None else 0
    rec = {
        'order_id': children[0]['order_id'],
        'sym': sym, 'side': side, 'action': sig.action,
        'qty': float(sum(c['qty'] for c in children)), 'price': float(anchor_px),
        'orig_sl_dist': float(abs(sig.price - sig.sl)),
        'orig_tp_dist': float(abs(sig.tp1 - sig.price)),
        'T_info': float(sig.T_info_val), 'dyn_risk': float(sig.dynamic_risk),
        'leverage': int(leverage), 'entry_fi': int(entry_fi),
        'placed_at': time.time(), 'timeout_s': float(timeout_s),
        'status': 'open', 'filled': 0.0, 'avg_price': 0.0,
        'signal_ref': sig, '_orig_score': float(getattr(sig, 'score', 0.0)),
        'score_ref': float(sig.score), 'capital_at_placement': 0.0,
        'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),
        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),
        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),
        'decay_stage': 0, 'ad_ref': ad,
        'execution_mode': 'sliced_gtx', 'marketable_px': 0.0,
        'order_uid': audit_uid, 'opp_id': audit_opp_id,
        'is_sliced': True, 'is_marketable_burst': False,
        'child_orders': children,
    }
    _PENDING_ORDERS[sym] = rec
    log.info(
        f"📚 [Slicer-GTX-Entry] {sig.action} {sym} stacked {len(children)}/{len(chunks)} "
        f"slices @ ~{anchor_px:.6f} in {(time.time()-t_start)*1000:.0f}ms"
    )
    return rec


def _sweep_sliced_pending_once(exchange, sym: str, rec: Dict) -> Dict:
    \"\"\"Aggregates fills & VWAP across all child orders of a sliced Limit entry.\"\"\"
    if rec.get('is_marketable_burst'):
        return rec
    children = rec.get('child_orders') or []
    if not children:
        rec['status'] = 'canceled'
        return rec

    open_map = {}
    try:
        for o in (_safe_api_call(exchange, 'fetch_open_orders', sym, weight=1.0, retries=1) or []):
            open_map[str(o.get('id'))] = o
    except Exception:
        pass

    tot_f = 0.0
    tot_c = 0.0
    any_open = False
    for ch in children:
        oid = str(ch.get('order_id') or '')
        if not oid:
            continue
        prev_st = str(ch.get('status') or 'open')
        prev_f = float(ch.get('filled') or 0.0)
        o_obj = open_map.get(oid)
        if o_obj is None and prev_st in ('open', 'new', 'partially_filled'):
            try:
                o_obj = _safe_api_call(exchange, 'fetch_order', oid, sym, weight=1.0, retries=1)
            except Exception:
                o_obj = None
        if o_obj is not None:
            st = str(o_obj.get('status') or prev_st)
            fq = float(o_obj.get('filled') or prev_f)
            fp = float(o_obj.get('average') or o_obj.get('price') or ch.get('price') or 0.0)
            ch['status'] = st
            ch['filled'] = fq
            ch['avg_price'] = fp
            if st != prev_st or abs(fq - prev_f) > 1e-12:
                _audit_emit_order(
                    ch.get('order_uid', oid), rec.get('opp_id', ''), sym, 'ENTRY',
                    ('FILLED' if st == 'closed' and fq > 0 else st.upper()),
                    exchange_order_id=oid, side=rec.get('side', ''), exec_mode='sliced_gtx',
                    requested_qty=ch.get('qty'), filled_qty=fq, avg_fill_price=fp,
                )
        if ch.get('status') in ('open', 'new', 'partially_filled'):
            any_open = True
        fq_c = float(ch.get('filled') or 0.0)
        fp_c = float(ch.get('avg_price') or ch.get('price') or 0.0)
        if fq_c > 0 and fp_c > 0:
            tot_f += fq_c
            tot_c += fq_c * fp_c

    rec['filled'] = tot_f
    rec['avg_price'] = (tot_c / tot_f) if tot_f > 0 else 0.0
    rec['updated_ts'] = time.time()

    # Interim protection as soon as partial slices fill while others rest
    if tot_f > 0 and any_open and not rec.get('_interim_prot_qty') or (
        tot_f > float(rec.get('_interim_prot_qty') or 0.0) * 1.15 and any_open
    ):
        try:
            _vwap_i = rec['avg_price']
            _sd_i = float(rec.get('orig_sl_dist') or _vwap_i * 0.015)
            _sl_i = (_vwap_i - _sd_i) if rec['action'] == 'BUY' else (_vwap_i + _sd_i)
            _safe_api_call(
                exchange, 'create_order', sym, 'STOP_MARKET',
                ('sell' if rec['action'] == 'BUY' else 'buy'),
                _snap_qty(exchange, sym, tot_f), None,
                allow_retry=False, weight=1.0,
                params={'stopPrice': float(exchange.price_to_precision(sym, _sl_i)), 'reduceOnly': True},
            )
            rec['_interim_prot_qty'] = tot_f
        except Exception:
            pass

    if not any_open:
        rec['status'] = 'closed' if tot_f > 0 else 'canceled'
    elif tot_f > 0:
        ts_p = rec.setdefault('_partial_seen_ts', time.time())
        if time.time() - float(ts_p) >= float(_lv_cfg('LIVE_PARTIAL_WAIT_S', 20.0)):
            for ch in children:
                if ch.get('status') in ('open', 'new', 'partially_filled'):
                    try:
                        _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)
                    except Exception:
                        pass
            rec['status'] = 'closed'
    return rec


def _cancel_sliced_pending(exchange, sym: str, rec: Dict) -> None:
    for ch in (rec.get('child_orders') or []):
        if ch.get('status') in ('open', 'new', 'partially_filled') and ch.get('order_id'):
            try:
                _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)
            except Exception:
                pass


def _execute_sliced_exit(exchange, sym: str, side: str, total_qty: float,
                         pos: Dict, exit_rsn: str, allow_market_fallback: bool,
                         cross_spread: bool, max_wait_s: int) -> Dict:
    \"\"\"
    Closed-loop anti-liquidation sliced exit engine:
      - Verifies real exchange positionAmt
      - Checks distance to liquidation (jumps straight to Panic Market Sweep if >= 50%)
      - Runs Wave-1 Marketable (25bps) -> Wave-2 Wider Marketable (75bps) -> Wave-3 Market Sweep
    \"\"\"
    t0 = time.time()
    pacing_s = max(0.03, float(getattr(CFG, 'SLICER_PACING_MS', 80)) / 1000.0)
    audit_uid = _AUDIT.new_order_uid(sym, 'SLICED_EXIT')
    opp_id = str(pos.get('opp_id') or '')

    # Refresh real exchange qty
    rem_qty = float(total_qty)
    ex_map = _lv_fetch_positions(exchange, [sym])
    if ex_map is not None:
        if sym not in ex_map:
            return {'filled_qty': 0.0, 'avg_price': 0.0, 'fill_ratio': 0.0, 'reason': 'already_flat'}
        rem_qty = float(ex_map[sym]['qty'])

    # Check liquidation proximity
    _force_panic = ('Emergency LiqProximity' in exit_rsn) or ('SL-Gap-Escalation' in exit_rsn)
    try:
        _tk_e = _safe_api_call(exchange, 'fetch_ticker', sym, weight=2.0, retries=1)
        _px_now = float(_tk_e.get('last') or 0.0)
        _liq_p = float(pos.get('liq_price_estimated') or 0.0)
        _ent_p = float(pos.get('entry') or 0.0)
        if _px_now > 0 and _liq_p > 0 and _ent_p > 0:
            _g_l = abs(_ent_p - _liq_p)
            _prog_l = ((_ent_p - _px_now) / _g_l) if pos['action'] == 'BUY' else ((_px_now - _ent_p) / _g_l)
            if _prog_l >= float(getattr(CFG, 'SLICER_EXIT_ESCALATION_LIQ_PCT', 0.50)):
                _force_panic = True
                log.warning(f"🚨 [Slicer-Exit] {sym} LiqProgress={_prog_l*100:.0f}% — Panic Market Sweep!")
    except Exception:
        _px_now = float(pos.get('entry') or 0.0)

    total_filled = 0.0
    total_cost = 0.0
    orig_rem = rem_qty

    def _run_burst(qty_left: float, mode_tag: str, buf_bps: float, use_market: bool) -> float:
        nonlocal total_filled, total_cost
        try:
            ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)
        except Exception:
            ob = None
        _ref_p = _px_now if _px_now > 0 else float(pos.get('entry') or 1.0)
        chunks = _plan_order_chunks(exchange, sym, qty_left, _ref_p, is_market_like=True, ob=ob, side=side)
        if not chunks:
            return qty_left
        for _ci, _cq in enumerate(chunks):
            try:
                if use_market:
                    o = _safe_api_call(
                        exchange, 'create_order', sym, 'market', side, _cq, None,
                        allow_retry=False, weight=1.0, params={'reduceOnly': True},
                    )
                    _px_req = _ref_p
                else:
                    _ob_c = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)
                    _bb = float(_ob_c['bids'][0][0])
                    _ba = float(_ob_c['asks'][0][0])
                    _px_req = (_ba * (1.0 + buf_bps * 1e-4)) if side == 'buy' else (_bb * (1.0 - buf_bps * 1e-4))
                    try:
                        _px_req = float(exchange.price_to_precision(sym, _px_req))
                    except Exception:
                        pass
                    o = _safe_api_call(
                        exchange, 'create_order', sym, 'limit', side, _cq, _px_req,
                        allow_retry=False, weight=1.0, params={'timeInForce': 'IOC', 'reduceOnly': True},
                    )
                oid = str(o.get('id') or '')
                fq = float(o.get('filled') or 0.0)
                fp = float(o.get('average') or o.get('price') or _px_req)
                if fq <= 0.0 and oid:
                    v = verify_fill(exchange, oid, sym, timeout_s=1.0)
                    if v and v.get('filled'):
                        fq = float(v.get('qty') or 0.0)
                        fp = float(v.get('avg_price') or fp)
                if fq > 0:
                    total_filled += fq
                    total_cost += fq * fp
                    qty_left = max(0.0, qty_left - fq)
                    _audit_emit_order(
                        f"{audit_uid}_{mode_tag}_{_ci}", opp_id, sym, 'EXIT', 'FILLED',
                        exchange_order_id=oid, side=side, exec_mode=mode_tag,
                        requested_qty=_cq, filled_qty=fq, avg_fill_price=fp,
                        note=exit_rsn[:60],
                    )
            except Exception as _e:
                log.warning(f"[Slicer-Exit] {sym} {mode_tag} #{_ci} failed: {_e}")
                _audit_emit_order(
                    f"{audit_uid}_{mode_tag}_{_ci}", opp_id, sym, 'EXIT', 'REJECTED',
                    side=side, exec_mode=mode_tag, requested_qty=_cq, error=str(_e)[:120],
                )
            if _ci < len(chunks) - 1:
                time.sleep(pacing_s)
        return qty_left

    # Execute escalation waves
    if _force_panic:
        rem_qty = _run_burst(rem_qty, 'panic_market', 0.0, use_market=True)
    else:
        _b1 = float(getattr(CFG, 'PO_EXIT_CROSS_BUFFER_BPS', 25.0))
        rem_qty = _run_burst(rem_qty, 'sliced_mkt_w1', _b1, use_market=False)
        if rem_qty > _lv_min_amount(exchange, sym) and rem_qty > orig_rem * 0.02:
            rem_qty = _run_burst(rem_qty, 'sliced_mkt_w2', max(75.0, _b1 * 3.0), use_market=False)
        if (rem_qty > _lv_min_amount(exchange, sym) and rem_qty > orig_rem * 0.02
                and (allow_market_fallback or (time.time() - t0) >= max_wait_s)):
            rem_qty = _run_burst(rem_qty, 'sliced_market_fb', 0.0, use_market=True)

    if total_filled <= 0.0:
        return {'filled_qty': 0.0, 'avg_price': 0.0, 'fill_ratio': 0.0, 'reason': 'no_fill'}

    vwap = total_cost / total_filled
    return {
        'filled_qty': float(total_filled),
        'avg_price': float(vwap),
        'fill_ratio': float(total_filled / max(orig_rem, 1e-12)),
        'reason': ('panic_market' if _force_panic else 'sliced_marketable'),
    }


# ════════════════════════════════════════════════════════════════
# § 18.985  PHASE-2: SAFE API WRAPPER, FUNDING GUARD & ASYNC AUDIT"""

    src = replace_once(
        src,
        "# ════════════════════════════════════════════════════════════════\n# § 18.985  PHASE-2: SAFE API WRAPPER, FUNDING GUARD & ASYNC AUDIT",
        slicer_engine,
        "inject_phase3_slicer_engine",
    )

    # ── 3. Protective orders: split if total qty > exchange maxQty ──
    src = replace_once(
        src,
        """    if not getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        return False
    try:
        action = pos.get('action')
        sl = float(pos.get('sl') or 0)
        tp = float(pos.get('tp1') or 0)
        qty = float(pos.get('qty') or 0)""",
        """    if not getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        return False
    try:
        action = pos.get('action')
        sl = float(pos.get('sl') or 0)
        tp = float(pos.get('tp1') or 0)
        qty = float(pos.get('qty') or 0)
        if getattr(CFG, 'SLICER_ENABLED', True) and qty > 0 and sl > 0:
            _caps_p = _get_symbol_order_caps(exchange, sym, sl, is_market_like=True)
            if qty > _caps_p['max_qty']:
                return _place_split_protective_orders(exchange, sym, pos)""",
        "prot_split_dispatch",
    )

    src = replace_once(
        src,
        "            has_sl = any(not _is_tp_protective(o) for o in prot_orders)",
        """            if pos.get('_split_prot'):
                _sl_qty_sum = sum(float(o.get('amount') or 0.0) for o in prot_orders if not _is_tp_protective(o))
                has_sl = (_sl_qty_sum >= float(pos.get('qty') or 0.0) * 0.90)
            else:
                has_sl = any(not _is_tp_protective(o) for o in prot_orders)""",
        "lv_ensure_prot_split_verify",
    )

    # ── 4. _sweep_pending_once & monitor_pending_orders: support sliced pending orders ──
    src = replace_once(
        src,
        """    rec = _PENDING_ORDERS.get(sym)
    if rec is None:
        return None
    oid = rec.get('order_id')""",
        """    rec = _PENDING_ORDERS.get(sym)
    if rec is None:
        return None
    if rec.get('is_sliced'):
        return _sweep_sliced_pending_once(exchange, sym, rec)
    oid = rec.get('order_id')""",
        "sweep_sliced_dispatch",
    )

    src = replace_once(
        src,
        """            # ── Cancel + drop (السلوك الأصلي) ──
            oid = rec.get('order_id')
            if oid:""",
        """            # ── Cancel + drop ──
            if rec.get('is_sliced'):
                _cancel_sliced_pending(exchange, sym, rec)
                time.sleep(0.2)
                _sweep_pending_once(exchange, sym)
                rec2 = _PENDING_ORDERS.get(sym)
                if rec2 and str(rec2.get('status')) == 'closed' and float(rec2.get('filled') or 0.0) > 0.0:
                    _promote_pending_to_position(exchange, sym, rec2, open_pos_live)
                _PENDING_ORDERS.pop(sym, None)
                continue
            oid = rec.get('order_id')
            if oid:""",
        "monitor_sliced_timeout_cancel",
    )

    # ── 5. place_pending_entry: route multi-chunk entries through Quantum Slicer ──
    src = replace_once(
        src,
        """    # ══ وضع الأمر النهائي ══
    if _exec_mode == "gtx":""",
        """    # ══ [PHASE-3] Multi-Chunk Quantum Slicer Dispatch ══
    if getattr(CFG, 'SLICER_ENABLED', True):
        _use_mkt_sl = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))
        _is_mkt_sl = (_exec_mode != "gtx") or _use_mkt_sl
        _ob_sl = None
        try:
            _ob_sl = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)
        except Exception:
            pass
        _ref_px_sl = float((_ob_sl['asks'][0][0] if (_ob_sl and side == 'buy') else _ob_sl['bids'][0][0])
                           if (_ob_sl and _ob_sl.get('bids') and _ob_sl.get('asks')) else target)
        _chunks_sl = _plan_order_chunks(
            exchange, sym, qty, _ref_px_sl,
            is_market_like=_is_mkt_sl, ob=_ob_sl, side=side,
        )
        if len(_chunks_sl) > 1:
            if _is_mkt_sl:
                return _execute_sliced_marketable_entry(
                    exchange, sym, side, qty, _chunks_sl, sig, ad, leverage,
                    timeout_s, _audit_uid, _audit_opp_id, _t_place_start,
                )
            return _execute_sliced_limit_entry(
                exchange, sym, side, qty, _chunks_sl, target, sig, ad, leverage,
                timeout_s, _audit_uid, _audit_opp_id, _t_place_start,
            )

    # ══ وضع الأمر النهائي ══
    if _exec_mode == "gtx":""",
        "place_pending_slicer_dispatch",
    )

    # ── 6. run_live: Tiered MMR/Leverage + Sliced Exits ──
    src = replace_once(
        src,
        """                    # ══ [LIQ-CAP] Cap leverage so SL is safely inside Liq ══
                    _mmr_sig = None
                    if getattr(CFG, 'LIQ_ENABLED', True):
                        _mmr_sig = _get_mmr_for_symbol(exchange, sym)""",
        """                    # ══ [LIQ-CAP] Cap leverage using true bracket MMR for target notional ══
                    _mmr_sig = None
                    if getattr(CFG, 'LIQ_ENABLED', True):
                        _est_not_lv = min(qty_risk_based * lmt, cap_live * dynamic_leverage)
                        _mmr_sig, _br_max_lev = _get_tiered_mmr_for_notional(exchange, sym, _est_not_lv)
                        if _br_max_lev is not None and dynamic_leverage > int(_br_max_lev):
                            log.info(
                                f"[TierCap] {sym} bracket maxLev={_br_max_lev}x at "
                                f"${_est_not_lv:,.0f} (MMR={_mmr_sig*100:.3f}%)"
                            )
                            dynamic_leverage = max(int(cfg.LEVERAGE_MIN), int(_br_max_lev))""",
        "run_live_tiered_mmr_cap",
    )

    old_live_exit_exec = """                    if 'Emergency LiqProximity' in rsn:
                        # Absolute last resort — market (Liq is imminent)
                        try:
                            # reduceOnly ensures no reverse-position risk
                            o = exchange.create_order(
                                sym, 'market', s, pos['qty'], None,
                                params={'reduceOnly': True},
                            )
                            v = verify_fill(exchange, o['id'], sym, timeout_s=1.5)
                            exec_price = v['avg_price'] if v and v['filled'] else price
                            exit_reason = f"{rsn} (market)"
                            _exit_ok = True
                        except Exception as e:
                            log.error(f"[Exit] market failed {sym}: {e}")
                    else:
                        _cross = bool(_urgent and
                                      getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))
                        _wait = (
                            int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4))
                            if _urgent
                            else int(CFG.PO_EXIT_MAX_WAIT_S)
                        )
                        # [APEX + MAXHOLD + SL SAFETY] Market fallback for urgent marketable exits
                        _apex_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_APEX_MARKET_FALLBACK', True))
                            and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        )
                        _maxhold_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_MAXHOLD_MARKET_FALLBACK', True))
                            and ('MaxHold' in rsn)
                        )
                        _sl_fallback = (
                            bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True))
                            and ('Emergency' in rsn)
                        )
                        result = execute_post_only(
                            exchange, sym, s, pos['qty'],
                            max_wait_s=_wait,
                            fallback_market=(_apex_fallback or _maxhold_fallback or _sl_fallback),
                            cross_spread=_cross,
                            reduce_only=True,
                        )"""

    new_live_exit_exec = """                    _exit_caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=True)
                    _exit_need_slice = bool(
                        getattr(CFG, 'SLICER_ENABLED', True)
                        and (float(pos.get('qty') or 0.0) > _exit_caps['max_qty']
                             or float(pos.get('qty') or 0.0) * price > float(getattr(CFG, 'SLICER_MAX_CHUNK_USD', 25000.0)))
                    )
                    if _exit_need_slice:
                        _apex_fb_s = bool(getattr(CFG, 'PO_EXIT_APEX_MARKET_FALLBACK', True)) and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        _mh_fb_s = bool(getattr(CFG, 'PO_EXIT_MAXHOLD_MARKET_FALLBACK', True)) and ('MaxHold' in rsn)
                        _sl_fb_s = bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True)) and ('Emergency' in rsn)
                        _cross_s = bool(_urgent and getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))
                        _wait_s = int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4)) if _urgent else int(CFG.PO_EXIT_MAX_WAIT_S)
                        result = _execute_sliced_exit(
                            exchange, sym, s, float(pos['qty']), pos, rsn,
                            allow_market_fallback=(_apex_fb_s or _mh_fb_s or _sl_fb_s or ('LiqProximity' in rsn)),
                            cross_spread=_cross_s, max_wait_s=_wait_s,
                        )
                        if result.get('filled_qty') and result['filled_qty'] > 0:
                            exec_price = float(result['avg_price'])
                            exit_reason = f"{rsn} ({result['reason']})"
                            _exit_ok = True
                        else:
                            log.warning(f"⚠️ [Slicer-Exit] {sym} no fill ({result.get('reason')}) — staying open")
                            continue
                    elif 'Emergency LiqProximity' in rsn:
                        # Absolute last resort — market (Liq is imminent)
                        try:
                            o = exchange.create_order(
                                sym, 'market', s, pos['qty'], None,
                                params={'reduceOnly': True},
                            )
                            v = verify_fill(exchange, o['id'], sym, timeout_s=1.5)
                            exec_price = v['avg_price'] if v and v['filled'] else price
                            exit_reason = f"{rsn} (market)"
                            _exit_ok = True
                        except Exception as e:
                            log.error(f"[Exit] market failed {sym}: {e}")
                    else:
                        _cross = bool(_urgent and
                                      getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))
                        _wait = (
                            int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4))
                            if _urgent
                            else int(CFG.PO_EXIT_MAX_WAIT_S)
                        )
                        _apex_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_APEX_MARKET_FALLBACK', True))
                            and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        )
                        _maxhold_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_MAXHOLD_MARKET_FALLBACK', True))
                            and ('MaxHold' in rsn)
                        )
                        _sl_fallback = (
                            bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True))
                            and ('Emergency' in rsn)
                        )
                        result = execute_post_only(
                            exchange, sym, s, pos['qty'],
                            max_wait_s=_wait,
                            fallback_market=(_apex_fallback or _maxhold_fallback or _sl_fallback),
                            cross_spread=_cross,
                            reduce_only=True,
                        )"""

    src = replace_once(src, old_live_exit_exec, new_live_exit_exec, "run_live_sliced_exit")

    # ── 7. main(): Phase-3 CLI options ──
    src = replace_once(
        src,
        """    p.add_argument("--no-audit", action="store_true",
                   help="[Phase-2] Disable async opportunity/order JSON & log audit")
    args = p.parse_args()""",
        """    p.add_argument("--no-audit", action="store_true",
                   help="[Phase-2] Disable async opportunity/order JSON & log audit")
    p.add_argument("--no-slicer", action="store_true",
                   help="[Phase-3] Disable live multi-chunk Quantum Order Slicer")
    p.add_argument("--slicer-max-chunk-usd", type=float, default=None,
                   help="[Phase-3] Max USD per order slice (default: 25000)")
    p.add_argument("--slicer-pacing-ms", type=int, default=None,
                   help="[Phase-3] Pacing ms between Marketable slices (default: 80)")
    p.add_argument("--slicer-book-frac", type=float, default=None,
                   help="[Phase-3] Max fraction of top-5 book liquidity per slice (default: 0.40)")
    args = p.parse_args()""",
        "main_cli_phase3",
    )

    src = replace_once(
        src,
        """    if getattr(args, "no_audit", False):
        CFG.AUDIT_ENABLED = False""",
        """    if getattr(args, "no_audit", False):
        CFG.AUDIT_ENABLED = False
    if getattr(args, "no_slicer", False):
        CFG.SLICER_ENABLED = False
    if getattr(args, "slicer_max_chunk_usd", None) is not None:
        CFG.SLICER_MAX_CHUNK_USD = float(args.slicer_max_chunk_usd)
    if getattr(args, "slicer_pacing_ms", None) is not None:
        CFG.SLICER_PACING_MS = int(args.slicer_pacing_ms)
    if getattr(args, "slicer_book_frac", None) is not None:
        CFG.SLICER_BOOK_DEPTH_FRAC = float(args.slicer_book_frac)
    if CFG.SLICER_ENABLED and CFG.mode in ('live', 'testnet'):
        log.info(
            f"[Slicer] ENABLED | max_chunk=${CFG.SLICER_MAX_CHUNK_USD:,.0f} "
            f"book_frac={CFG.SLICER_BOOK_DEPTH_FRAC*100:.0f}% "
            f"pacing={CFG.SLICER_PACING_MS}ms "
            f"panic_liq={CFG.SLICER_EXIT_ESCALATION_LIQ_PCT*100:.0f}%"
        )""",
        "main_wire_phase3",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Apply Phase-3 Order Slicer & Anti-Liq Exit Engine to v3_2"
    )
    parser.add_argument("--target", default=TARGET_DEFAULT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.target):
        print(f"ERROR: Target not found: {args.target}", file=sys.stderr)
        sys.exit(1)

    if args.restore:
        d = os.path.dirname(os.path.abspath(args.target)) or "."
        b = os.path.basename(args.target) + ".bak_before_phase3_"
        baks = sorted(f for f in os.listdir(d) if f.startswith(b))
        if not baks:
            print("ERROR: No Phase-3 backup found.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(d, baks[-1])
        shutil.copy2(latest, args.target)
        print(f"Restored {args.target} from {latest}")
        return

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_phase3_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Phase-3 Slicer anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_before_phase3_{ts}"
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
