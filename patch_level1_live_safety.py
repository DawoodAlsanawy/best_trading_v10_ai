#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script — LEVEL 1 ONLY (Live Safety, Protection & Lifecycle Parity)
Applies cleanly onto the original `trading_published_pro_1h.py`.

Fixes included (Level 1 only):
  1. [FIX-C1/C3] Restrict restart peak/CI validation strictly to positions
     present at startup; scan only bars opened strictly after `entry_ts`;
     initialize `peak_price = entry`; filter 1m extremes strictly > `entry_ts`.
  2. Closed-bar exits (BEEsc, Apex, Topo-Div) require the closed bar to have
     opened strictly after `entry_ts`, live price in loss for BEEsc, and
     remove duplicate Topo-Div block.
  3. Protective order accuracy & TP sync:
       - _is_tp_protective checks info.type / info.origType / takeProfitPrice
       - _place_protective_orders snaps SL/TP/partial prices & qtys + tick-aware tol
       - _sync_protective_orders & _lv_ensure_protection check BOTH SL and TP changes
       - Always-on BEEsc signal trigger (even when maxcon is full) + label fix
       - Trailing SL respects TRAIL_MIN_STEP and skips invalid exchange SL sync
  4. Signal priority & safety:
       - Sort signals highest score first (replaces reversed(sigs))
       - Once-per-signal persistent ledger (prevents same-hour re-entry loops
         when --no-reentry-cooldown is active)
       - Market reduceOnly fallback for `Emergency SL` exits

Usage:
  python patch_level1_live_safety.py --target trading_published_pro_1h.py --dry-run
  python patch_level1_live_safety.py --target trading_published_pro_1h.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [LEVEL1-LIVE-SAFETY-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_2_published_pro_1h_v1.py",
#        "trading_published_pro_1h_LV.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_published_pro_1h.py"


def apply_patch(target_path: str, dry_run: bool = False) -> None:
    if not os.path.exists(target_path):
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[OK] Level 1 patch already applied ({PATCH_MARKER} found). Nothing to do.")
        return

    replacements = [
        # ── 1. Marker ───────────────────────────────────────────────────
        (
            "level1 patch marker",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),

        # ── 2. Once-per-signal ledger globals & helpers ─────────────────
        (
            "once-per-signal ledger & helpers",
            '_LIVE_ASSET_CACHE: Dict[Tuple[str, str, int], "AssetData"] = {}',
            r'''_LIVE_ASSET_CACHE: Dict[Tuple[str, str, int], "AssetData"] = {}
_LIVE_CONSUMED_SIGNALS: Dict[str, float] = {}
_LIVE_CONSUMED_PATH: str = ""
_LIVE_SIG_FAIL_COUNTS: Dict[str, int] = {}


def _live_sig_key(sym: str, sig) -> str:
    try:
        _ts = pd.Timestamp(sig.timestamp)
        if _ts.tz is None:
            _ts = _ts.tz_localize('UTC')
        return f"{sym}|{int(_ts.timestamp())}|{sig.action}"
    except Exception:
        return f"{sym}|{int(getattr(sig, 'close_idx', 0))}|{getattr(sig, 'action', '?')}"


def _load_live_consumed_signals(mode: str) -> None:
    global _LIVE_CONSUMED_SIGNALS, _LIVE_CONSUMED_PATH
    _LIVE_CONSUMED_PATH = f"live_consumed_signals_{mode}.json"
    _LIVE_CONSUMED_SIGNALS = {}
    if os.path.exists(_LIVE_CONSUMED_PATH):
        try:
            with open(_LIVE_CONSUMED_PATH, "r", encoding="utf-8") as _f:
                raw = json.load(_f)
            now = time.time()
            _LIVE_CONSUMED_SIGNALS = {
                str(k): float(v)
                for k, v in raw.items()
                if now - float(v) < 172800.0
            }
            log.info(f"[LiveSig] Restored {len(_LIVE_CONSUMED_SIGNALS)} consumed signal keys")
        except Exception as _e:
            log.warning(f"[LiveSig] load failed: {_e}")
            _LIVE_CONSUMED_SIGNALS = {}


def _save_live_consumed_signals() -> None:
    if not _LIVE_CONSUMED_PATH:
        return
    try:
        now = time.time()
        for _k in [k for k, v in _LIVE_CONSUMED_SIGNALS.items() if now - float(v) >= 172800.0]:
            _LIVE_CONSUMED_SIGNALS.pop(_k, None)
        _json_write_if_changed(_LIVE_CONSUMED_PATH, _LIVE_CONSUMED_SIGNALS, indent=1)
    except Exception as _e:
        log.debug(f"[LiveSig] save failed: {_e}")


def _is_live_signal_consumed(sym: str, sig) -> bool:
    return _live_sig_key(sym, sig) in _LIVE_CONSUMED_SIGNALS


def _mark_live_signal_consumed(sym: str, sig) -> None:
    _k = _live_sig_key(sym, sig)
    _LIVE_CONSUMED_SIGNALS[_k] = time.time()
    _LIVE_SIG_FAIL_COUNTS.pop(_k, None)''',
        ),

        # ── 3. Fix _is_tp_protective ────────────────────────────────────
        (
            "_is_tp_protective classifier",
            r'''def _is_tp_protective(o: Dict) -> bool:
    """
    [NEW] True if the protective order is a TAKE_PROFIT (vs SL).
    Uses raw info.orderType first.
    """
    try:
        info = o.get('info') or {}
        raw_t = str(info.get('orderType') or '').lower()
        if 'take_profit' in raw_t:
            return True
        if 'stop_market' in raw_t or raw_t == 'stop':
            return False
        # Fallback to unified type
        t = str(o.get('type') or '').lower()
        return 'take_profit' in t
    except Exception:
        return False''',
            r'''def _is_tp_protective(o: Dict) -> bool:
    """
    [FIXED] True if the protective order is a TAKE_PROFIT (vs SL).
    Checks unified trigger fields and raw Binance info fields
    (orderType / type / origType) before falling back to unified type.
    """
    try:
        if o.get('takeProfitPrice'):
            return True
        if o.get('stopLossPrice'):
            return False
        info = o.get('info') or {}
        raw_t = str(
            info.get('orderType')
            or info.get('type')
            or info.get('origType')
            or ''
        ).lower()
        if 'take_profit' in raw_t:
            return True
        if 'stop_market' in raw_t or raw_t == 'stop':
            return False
        # Fallback to unified type
        t = str(o.get('type') or '').lower()
        return 'take_profit' in t
    except Exception:
        return False''',
        ),

        # ── 4. Fix _lv_check_protective_on_exchange triggerPrice ────────
        (
            "_lv_check_protective_on_exchange triggerPrice",
            r'''    for o in orders:
        sp = float(
            o.get('stopPrice')
            or o.get('triggerPrice')
            or (o.get('info') or {}).get('stopPrice')
            or 0
        )''',
            r'''    for o in orders:
        _info = o.get('info') or {}
        sp = float(
            o.get('stopPrice')
            or o.get('triggerPrice')
            or _info.get('stopPrice')
            or _info.get('triggerPrice')
            or 0
        )''',
        ),

        # ── 5. Fix _place_protective_orders precision & tick-aware tol ──
        (
            "_place_protective_orders precision & tick-aware tolerance",
            r'''        # ── Compute partial-TP target price (needed for stale detection) ──
        _partial_pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.0))
        _partial_enabled = (
            bool(getattr(CFG, 'PARTIAL_TP_ENABLED', False))
            and 0.0 < _partial_pct < 1.0
        )
        _sl_dist0 = float(pos.get('sl_dist_initial') or 0.0)
        _entry_px = float(pos.get('entry') or 0.0)
        _partial_price = 0.0
        if _partial_enabled and _sl_dist0 > 0 and _entry_px > 0:
            _partial_r = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))
            if action == 'BUY':
                _partial_price = _entry_px + _sl_dist0 * _partial_r
            else:
                _partial_price = _entry_px - _sl_dist0 * _partial_r
            if action == 'BUY' and _partial_price >= tp:
                _partial_enabled = False
            elif action == 'SELL' and _partial_price <= tp:
                _partial_enabled = False
        if _partial_enabled and _partial_price <= 0:
            _partial_enabled = False
        if pos.get('_partial_taken'):
            _partial_enabled = False

        # ── Fetch existing protective orders ──
        try:
            _existing = _lv_open_orders_all(exchange, sym)
        except Exception as _e:
            log.debug(f"[Prot] {sym} fetch orders failed: {_e}")
            _existing = []
        _prot = [o for o in _existing if _is_protective_order(o)]

        def _px(o):
            return float(
                o.get('stopPrice')
                or o.get('triggerPrice')
                or (o.get('info') or {}).get('stopPrice')
                or 0
            )

        def _is_tp(o):
            # [CLASSIFIER-FIX] delegate to global helper
            return _is_tp_protective(o)

        tol = 1e-4
        _ex_sl = None
        _ex_tp_full = None
        _ex_tp_partial = None
        _stale_ids = []

        for o in _prot:
            p = _px(o)
            if p <= 0:
                continue
            if _is_tp(o):
                if (_partial_enabled
                        and abs(p - _partial_price) /
                            max(abs(_partial_price), 1e-9) < tol):
                    _ex_tp_partial = p
                elif abs(p - tp) / max(abs(tp), 1e-9) < tol:
                    _ex_tp_full = p
                else:
                    _stale_ids.append(o['id'])
            else:
                if abs(p - sl) / max(abs(sl), 1e-9) < tol:
                    _ex_sl = p
                else:
                    _stale_ids.append(o['id'])''',
            r'''        def _snap_p(px_val):
            try:
                return float(exchange.price_to_precision(sym, float(px_val)))
            except Exception:
                return float(px_val)

        def _snap_q(q_val):
            try:
                return float(exchange.amount_to_precision(sym, float(q_val)))
            except Exception:
                return float(q_val)

        sl = _snap_p(sl)
        tp = _snap_p(tp)
        qty = _snap_q(qty)
        if sl <= 0 or tp <= 0 or qty <= 0:
            return False

        # ── Compute partial-TP target price (needed for stale detection) ──
        _partial_pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.0))
        _partial_enabled = (
            bool(getattr(CFG, 'PARTIAL_TP_ENABLED', False))
            and 0.0 < _partial_pct < 1.0
        )
        _sl_dist0 = float(pos.get('sl_dist_initial') or 0.0)
        _entry_px = float(pos.get('entry') or 0.0)
        _partial_price = 0.0
        if _partial_enabled and _sl_dist0 > 0 and _entry_px > 0:
            _partial_r = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))
            if action == 'BUY':
                _partial_price = _snap_p(_entry_px + _sl_dist0 * _partial_r)
            else:
                _partial_price = _snap_p(_entry_px - _sl_dist0 * _partial_r)
            if action == 'BUY' and _partial_price >= tp:
                _partial_enabled = False
            elif action == 'SELL' and _partial_price <= tp:
                _partial_enabled = False
        if _partial_enabled and _partial_price <= 0:
            _partial_enabled = False
        if pos.get('_partial_taken'):
            _partial_enabled = False

        # ── Fetch existing protective orders ──
        try:
            _existing = _lv_open_orders_all(exchange, sym)
        except Exception as _e:
            log.debug(f"[Prot] {sym} fetch orders failed: {_e}")
            _existing = []
        _prot = [o for o in _existing if _is_protective_order(o)]

        def _px(o):
            _info = o.get('info') or {}
            return float(
                o.get('stopPrice')
                or o.get('triggerPrice')
                or _info.get('stopPrice')
                or _info.get('triggerPrice')
                or 0
            )

        def _is_tp(o):
            # [CLASSIFIER-FIX] delegate to global helper
            return _is_tp_protective(o)

        _tick_sz = _get_tick_size(exchange, sym) or 0.0

        def _same_px(a, b):
            if b <= 0:
                return False
            _t_tol = max(1e-4, (_tick_sz / max(abs(b), 1e-9)) * 0.6)
            return abs(a - b) / max(abs(b), 1e-9) < _t_tol

        _ex_sl = None
        _ex_tp_full = None
        _ex_tp_partial = None
        _stale_ids = []

        for o in _prot:
            p = _px(o)
            if p <= 0:
                continue
            if _is_tp(o):
                if _partial_enabled and _same_px(p, _partial_price):
                    _ex_tp_partial = p
                elif _same_px(p, tp):
                    _ex_tp_full = p
                else:
                    _stale_ids.append(o['id'])
            else:
                if _same_px(p, sl):
                    _ex_sl = p
                else:
                    _stale_ids.append(o['id'])''',
        ),
        (
            "_place_protective_orders partial & full qty precision",
            r'''        # ══════════════════════════════════════════════════════════════
        # Partial TP — place only if enabled and missing
        # ══════════════════════════════════════════════════════════════
        _partial_qty = qty * _partial_pct if _partial_enabled else 0.0
        _full_qty = (qty * (1.0 - _partial_pct)
                     if _partial_enabled else qty)''',
            r'''        # ══════════════════════════════════════════════════════════════
        # Partial TP — place only if enabled and missing
        # ══════════════════════════════════════════════════════════════
        _partial_qty = _snap_q(qty * _partial_pct) if _partial_enabled else 0.0
        _full_qty = (_snap_q(max(0.0, qty - _partial_qty))
                     if _partial_enabled else qty)
        if _partial_enabled and (_partial_qty <= 0 or _full_qty <= 0):
            _partial_enabled = False
            _partial_qty = 0.0
            _full_qty = qty''',
        ),

        # ── 6. _sync_protective_orders checks BOTH SL and TP ────────────
        (
            "_sync_protective_orders check both SL and TP movement",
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

        # ── 7. _lv_on_exchange_closed label BEEsc-breakeven ─────────────
        (
            "_lv_on_exchange_closed label BEEsc-breakeven",
            r'''        if tp > 0 and ((pos['action'] == 'BUY' and px >= tp * 0.999)
                       or (pos['action'] == 'SELL' and px <= tp * 1.001)):
            cls = "Hard TP"''',
            r'''        if tp > 0 and ((pos['action'] == 'BUY' and px >= tp * 0.999)
                       or (pos['action'] == 'SELL' and px <= tp * 1.001)):
            cls = "BEEsc-breakeven" if pos.get('_be_esc_done') else "Hard TP"''',
        ),

        # ── 8. _lv_finalize_position default peak_price ─────────────────
        (
            "_lv_finalize_position peak_price default",
            r'''        if entry > 0:
            pos.setdefault('_hi', entry)
            pos.setdefault('_lo', entry)
            pos.setdefault('_last_sub_ts', 0)''',
            r'''        if entry > 0:
            pos.setdefault('peak_price', entry)
            pos.setdefault('_hi', entry)
            pos.setdefault('_lo', entry)
            pos.setdefault('_last_sub_ts', 0)''',
        ),

        # ── 9. _lv_update_extremes strictly post-entry 1m candles ───────
        (
            "_lv_update_extremes post-entry 1m candles",
            r'''                t0 = float(pos.get('entry_ts') or now) // 60 * 60 * 1000
                for c in exchange.fetch_ohlcv(sym, '1m', limit=3) or []:
                    if float(c[0]) >= t0:
                        hi = max(hi, float(c[2]))
                        lo = min(lo, float(c[3]))''',
            r'''                t0 = float(pos.get('entry_ts') or now) * 1000.0
                for c in exchange.fetch_ohlcv(sym, '1m', limit=3) or []:
                    if float(c[0]) > t0:
                        hi = max(hi, float(c[2]))
                        lo = min(lo, float(c[3]))''',
        ),

        # ── 10. _lv_ensure_protection check _prot_last_tp too ───────────
        (
            "_lv_ensure_protection check _prot_last_tp",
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

        # ── 11. run_live startup: load consumed signals + C1 tagging ────
        (
            "run_live load consumed signals",
            "    load_pending_orders(cfg.mode)",
            "    load_pending_orders(cfg.mode)\n    _load_live_consumed_signals(cfg.mode)",
        ),
        (
            "run_live startup C1 tagging",
            r'''    # ══ [State] Initial reconciliation with exchange ══
    # [LV02] symbols=None -> full scan: positions on ANY symbol are found, adopted and protected
    open_pos_live = reconcile_state_machine(exchange, open_pos_live, None)
    log.info(f"  [State] After initial sync: {len(open_pos_live)} positions")''',
            r'''    # ══ [State] Initial reconciliation with exchange ══
    # [LV02] symbols=None -> full scan: positions on ANY symbol are found, adopted and protected
    open_pos_live = reconcile_state_machine(exchange, open_pos_live, None)
    for _pos_init in open_pos_live.values():
        _pos_init['_needs_restart_c1'] = True
    _LV_STATE['_post_restart_validated'] = (len(open_pos_live) == 0)
    log.info(f"  [State] After initial sync: {len(open_pos_live)} positions")''',
        ),

        # ── 12. run_live [FIX-C1/C3] safe post-entry reconstruction ─────
        (
            "run_live FIX-C1/C3 safe post-entry reconstruction",
            r'''            # [FIX-C1/C3] Post-restart validation (runs once per process)
            if not _LV_STATE.get('_post_restart_validated', False) and open_pos_live:
                _LV_STATE['_post_restart_validated'] = True
                for _sym_v, _pos_v in list(open_pos_live.items()):
                    _ad_v = assets.get(_sym_v)
                    if _ad_v is None:
                        continue
                    try:
                        _ci_old = int(_pos_v.get('_entry_ci', -1))
                        if _ci_old < 0 or _ci_old >= len(_ad_v.closes):
                            _ts_v = float(_pos_v.get('entry_ts', 0))
                            if _ts_v > 0:
                                _new_ci = int(np.searchsorted(
                                    _ad_v.timestamps.asi8,
                                    int(_ts_v * 1e9), side='right') - 1)
                                _new_ci = max(0, min(_new_ci, len(_ad_v.closes) - 1))
                            else:
                                _new_ci = max(0, len(_ad_v.closes) - 100)
                            _pos_v['_entry_ci'] = _new_ci
                            log.warning(f"[FIX-C3] {_sym_v} _entry_ci {_ci_old} -> {_new_ci}")
                            _ci_old = _new_ci
                        if _ci_old >= 0 and _ci_old < len(_ad_v.closes):
                            _action_v = str(_pos_v.get('action', 'BUY'))
                            _entry_v = float(_pos_v.get('entry', 0))
                            if _entry_v > 0:
                                if _action_v == 'BUY':
                                    _hi_r = float(np.max(_ad_v.highs[_ci_old:]))
                                    _lo_r = float(np.min(_ad_v.lows[_ci_old:]))
                                    _old_pk = float(_pos_v.get('peak_price', 0))
                                    _new_pk = max(_old_pk, _hi_r)
                                    if _new_pk > _old_pk:
                                        log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                        _pos_v['peak_price'] = _new_pk
                                    _pos_v['_hi'] = max(float(_pos_v.get('_hi', 0)), _hi_r)
                                    _pos_v['_lo'] = min(float(_pos_v.get('_lo', _entry_v)), _lo_r)
                                else:
                                    _lo_r = float(np.min(_ad_v.lows[_ci_old:]))
                                    _hi_r = float(np.max(_ad_v.highs[_ci_old:]))
                                    _old_pk = float(_pos_v.get('peak_price', 1e18))
                                    _new_pk = min(_old_pk, _lo_r)
                                    if _new_pk < _old_pk:
                                        log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                        _pos_v['peak_price'] = _new_pk
                                    _pos_v['_lo'] = min(float(_pos_v.get('_lo', 1e18)), _lo_r)
                                    _pos_v['_hi'] = max(float(_pos_v.get('_hi', _entry_v)), _hi_r)
                    except Exception as _e_v:
                        log.debug(f"[FIX-C1] {_sym_v} reconstruct failed: {_e_v}")''',
            r'''            # [FIX-C1/C3] Post-restart validation (ONLY for startup-restored positions)
            for _sym_v, _pos_v in list(open_pos_live.items()):
                if not _pos_v.get('_needs_restart_c1', False):
                    continue
                _ad_v = assets.get(_sym_v)
                if _ad_v is None:
                    continue
                _pos_v.pop('_needs_restart_c1', None)
                try:
                    _ts_v = float(_pos_v.get('entry_ts', 0) or 0)
                    _entry_v = float(_pos_v.get('entry', 0) or 0)
                    if _ts_v <= 0 or _entry_v <= 0:
                        continue
                    _tidx_v = pd.DatetimeIndex(_ad_v.timestamps)
                    _t_entry_v = pd.Timestamp(_ts_v, unit='s', tz='UTC')
                    if _tidx_v.tz is None:
                        _t_entry_v = _t_entry_v.tz_localize(None)
                    _post_ci = int(_tidx_v.searchsorted(_t_entry_v, side='right'))
                    _ci_old = int(_pos_v.get('_entry_ci', -1))
                    _entry_bar_ci = max(0, min(_post_ci - 1, len(_ad_v.closes) - 1))
                    if _ci_old < 0 or _ci_old >= len(_ad_v.closes):
                        _pos_v['_entry_ci'] = _entry_bar_ci
                        log.warning(f"[FIX-C3] {_sym_v} _entry_ci {_ci_old} -> {_entry_bar_ci}")
                    if _post_ci < len(_ad_v.closes):
                        _action_v = str(_pos_v.get('action', 'BUY'))
                        _hi_r = float(np.max(_ad_v.highs[_post_ci:]))
                        _lo_r = float(np.min(_ad_v.lows[_post_ci:]))
                        if _action_v == 'BUY':
                            _old_pk = float(_pos_v.get('peak_price') or _entry_v)
                            _new_pk = max(_old_pk, _hi_r)
                            if _new_pk > _old_pk:
                                log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                _pos_v['peak_price'] = _new_pk
                            _pos_v['_hi'] = max(float(_pos_v.get('_hi') or _entry_v), _hi_r)
                            _pos_v['_lo'] = min(float(_pos_v.get('_lo') or _entry_v), _lo_r)
                        else:
                            _old_pk = float(_pos_v.get('peak_price') or _entry_v)
                            _new_pk = min(_old_pk, _lo_r)
                            if _new_pk < _old_pk:
                                log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                _pos_v['peak_price'] = _new_pk
                            _pos_v['_lo'] = min(float(_pos_v.get('_lo') or _entry_v), _lo_r)
                            _pos_v['_hi'] = max(float(_pos_v.get('_hi') or _entry_v), _hi_r)
                except Exception as _e_v:
                    log.debug(f"[FIX-C1] {_sym_v} reconstruct failed: {_e_v}")''',
        ),

        # ── 13. run_live BEEsc post-entry bar + live loss-zone guard ────
        (
            "run_live BEEsc post-entry & live loss-zone guard",
            r'''                # ══ [BREAKEVEN ESCAPE — Price Trigger — Live] ══
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                        and not pos.get('_be_esc_done', False)
                        and float(pos.get('sl_dist_initial', 0)) > 0):
                    _sl_d0_be = float(pos['sl_dist_initial'])
                    _ci_now_be = (max(0, len(ad.closes) - 2)
                                  if ad is not None else 0)
                    # [PARITY] use last CLOSED bar close to match backtest.
                    # Ticker would trigger BEEsc more often than backtest.
                    _be_price = (float(ad.closes[_ci_now_be])
                                 if ad is not None
                                 and 0 <= _ci_now_be < len(ad.closes)
                                 else float(price))
                    _be_trig, _be_rsn = _should_breakeven_escape(
                        ad, _ci_now_be, _be_price,
                        pos['action'], float(pos['entry']),
                        _sl_d0_be, sig_opp=None,
                        pos=pos,   # ← يُمكّن MFE-guard من _hi/_lo
                    )''',
            r'''                # Helper: closed bar opened strictly after position entry_ts
                _bar_post_entry = False
                if ad is not None and entry_ts > 0 and 0 <= (len(ad.closes) - 2) < len(ad.timestamps):
                    try:
                        _bts = pd.Timestamp(ad.timestamps[len(ad.closes) - 2])
                        if _bts.tz is None:
                            _bts = _bts.tz_localize('UTC')
                        _bar_post_entry = (float(_bts.timestamp()) > float(entry_ts))
                    except Exception:
                        _bar_post_entry = False

                # ══ [BREAKEVEN ESCAPE — Price Trigger — Live] ══
                _be_live_in_loss = (
                    (pos['action'] == 'BUY' and float(price) < float(pos['entry']))
                    or (pos['action'] == 'SELL' and float(price) > float(pos['entry']))
                )
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                        and _bar_post_entry
                        and _be_live_in_loss
                        and not pos.get('_be_esc_done', False)
                        and not pos.get('_signal_sl_above_beesc', False)
                        and float(pos.get('sl_dist_initial', 0)) > 0):
                    _sl_d0_be = float(pos['sl_dist_initial'])
                    _ci_now_be = max(0, len(ad.closes) - 2)
                    _be_price = float(ad.closes[_ci_now_be])
                    _be_trig, _be_rsn = _should_breakeven_escape(
                        ad, _ci_now_be, _be_price,
                        pos['action'], float(pos['entry']),
                        _sl_d0_be, sig_opp=None,
                        pos=pos,
                    )''',
        ),

        # ── 14. run_live Apex & Topo-Div post-entry guard + dedup ───────
        (
            "run_live Apex & Topo-Div post-entry guard",
            r'''                # ── Physics-based exits (require ad) ──
                # [APEX-PARITY] Physics checks use the CLOSED bar's price
                # to match the backtest exactly. SL/TP/Liq still use the
                # live ticker (price) — only Apex/TopoDiv need parity.
                if ad is not None:
                    _apex_ci = fi + ad.feat_start
                    _apex_price = (float(ad.closes[_apex_ci])
                                   if 0 <= _apex_ci < len(ad.closes)
                                   else float(price))
                    # Apex
                    is_apex, apex_rsn = False, ""
                    if getattr(CFG, 'APEX_ENABLED', True):
                        is_apex, apex_rsn = check_thermodynamic_apex(
                            pos['action'], pos['entry'], _apex_price, ad, fi
                        )
                    if is_apex:
                        ex = True; rsn = apex_rsn

                    # Topo-Div
                    if not ex and fi > 0:
                        div_t = (ad.V[fi] - ad.V[fi-1]) / (ad.V[fi-1] + 1e-12)
                        if div_t > cfg.TOPO_DIV_THRESHOLD and ad.dH[fi] > 0:
                            ex = True; rsn = f"Topo-Div({div_t:.3f})"

                # ── Topo-Div ──
                if not ex and ad is not None and fi > 0:
                    div_t = (ad.V[fi] - ad.V[fi-1]) / (ad.V[fi-1] + 1e-12)
                    if div_t > cfg.TOPO_DIV_THRESHOLD and ad.dH[fi] > 0:
                        ex = True; rsn = f"Topo-Div({div_t:.3f})"''',
            r'''                # ── Physics-based exits (require ad & strictly post-entry closed bar) ──
                # [APEX-PARITY] Physics checks use the CLOSED bar's price
                # to match the backtest exactly. SL/TP/Liq still use the
                # live ticker (price) — only Apex/TopoDiv need parity.
                if ad is not None and _bar_post_entry:
                    _apex_ci = fi + ad.feat_start
                    _apex_price = (float(ad.closes[_apex_ci])
                                   if 0 <= _apex_ci < len(ad.closes)
                                   else float(price))
                    # Apex
                    is_apex, apex_rsn = False, ""
                    if getattr(CFG, 'APEX_ENABLED', True):
                        is_apex, apex_rsn = check_thermodynamic_apex(
                            pos['action'], pos['entry'], _apex_price, ad, fi
                        )
                    if is_apex:
                        ex = True; rsn = apex_rsn

                    # Topo-Div (single check, post-entry bar only)
                    if not ex and fi > 0:
                        div_t = (ad.V[fi] - ad.V[fi-1]) / (ad.V[fi-1] + 1e-12)
                        if div_t > cfg.TOPO_DIV_THRESHOLD and ad.dH[fi] > 0:
                            ex = True; rsn = f"Topo-Div({div_t:.3f})"''',
        ),

        # ── 15. run_live Trailing SL min-step & valid-side sync guard ───
        (
            "run_live Trailing SL min-step + safe sync",
            r'''                        if _mfe >= _ta:
                            if pos['action'] == "BUY":
                                new_sl = cur_peak * (1.0 - _td)
                                if new_sl > pos['sl']:
                                    pos['sl'] = new_sl
                            else:
                                new_sl = cur_peak * (1.0 + _td)
                                if new_sl < pos['sl']:
                                    pos['sl'] = new_sl
                        
                        if (getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True)
                                and abs(float(pos['sl']) - _sl_before) > 1e-12):
                            try:
                                _sync_protective_orders(exchange, sym, pos)
                            except Exception as _e:
                                log.debug(f"[Prot] {sym} sync error: {_e}")''',
            r'''                        if _mfe >= _ta:
                            if pos['action'] == "BUY":
                                new_sl = cur_peak * (1.0 - _td)
                                if new_sl > pos['sl'] * (1.0 + CFG.TRAIL_MIN_STEP):
                                    pos['sl'] = new_sl
                            else:
                                new_sl = cur_peak * (1.0 + _td)
                                if new_sl < pos['sl'] * (1.0 - CFG.TRAIL_MIN_STEP):
                                    pos['sl'] = new_sl

                        _sl_valid_for_exch = (
                            (pos['action'] == "BUY" and float(pos['sl']) < float(price))
                            or (pos['action'] == "SELL" and float(pos['sl']) > float(price))
                        )
                        if (getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True)
                                and _sl_valid_for_exch
                                and abs(float(pos['sl']) - _sl_before) > 1e-12):
                            try:
                                _sync_protective_orders(exchange, sym, pos)
                            except Exception as _e:
                                log.debug(f"[Prot] {sym} sync error: {_e}")''',
        ),

        # ── 16. run_live Emergency SL market fallback ───────────────────
        (
            "run_live Emergency SL market fallback",
            r'''                        # [APEX-PARITY] Market fallback for Apex/Topo-Div
                        _apex_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_APEX_MARKET_FALLBACK', True))
                            and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        )
                        result = execute_post_only(
                            exchange, sym, s, pos['qty'],
                            max_wait_s=_wait,
                            fallback_market=_apex_fallback,
                            cross_spread=_cross,
                            reduce_only=True,
                        )''',
            r'''                        # [APEX-PARITY + SL-SAFETY] Market fallback for Apex/Topo-Div & Emergency SL
                        _apex_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_APEX_MARKET_FALLBACK', True))
                            and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        )
                        _sl_fallback = (
                            bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True))
                            and ('Emergency' in rsn)
                        )
                        result = execute_post_only(
                            exchange, sym, s, pos['qty'],
                            max_wait_s=_wait,
                            fallback_market=(_apex_fallback or _sl_fallback),
                            cross_spread=_cross,
                            reduce_only=True,
                        )''',
        ),

        # ── 17. run_live always-on BEEsc signal trigger ─────────────────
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

        # ── 18. run_live signal priority + once-per-signal guard ────────
        (
            "run_live signal priority & once-per-signal check",
            r'''                for sig in reversed(sigs):
                    sym = sig.symbol
                    if sym in open_pos_live: continue''',
            r'''                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue''',
        ),
        (
            "run_live mark signal consumed on placement",
            r'''                            rec = place_pending_entry(
                                exchange, sym, sd, qty, sig,
                                timeout_s=_timeout_s,
                                leverage=int(dynamic_leverage),
                                ad=assets[sym],
                            )
                            if rec is None:
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue''',
            r'''                            rec = place_pending_entry(
                                exchange, sym, sd, qty, sig,
                                timeout_s=_timeout_s,
                                leverage=int(dynamic_leverage),
                                ad=assets[sym],
                            )
                            if rec is None:
                                _sk = _live_sig_key(sym, sig)
                                _LIVE_SIG_FAIL_COUNTS[_sk] = _LIVE_SIG_FAIL_COUNTS.get(_sk, 0) + 1
                                if _LIVE_SIG_FAIL_COUNTS[_sk] >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue''',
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
        print("[DRY-RUN] All Level 1 hunks matched cleanly. No files were modified.")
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
    parser = argparse.ArgumentParser(description="Apply Level 1 Live safety fixes onto original trading_published_pro_1h.py")
    parser.add_argument("--target", default=_default_target(), help="Path to original bot script")
    parser.add_argument("--dry-run", action="store_true", help="Verify all hunks without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
