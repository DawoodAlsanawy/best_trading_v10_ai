#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_strided_4h.py
-------------------
Implements 4-Phase Strided 4h Streams on 1h OHLCV data (4x opportunity
frequency with identical 4h physics, SL/TP, and live/backtest parity) on:
  trading_published_pro_1h_fixed_LV_v4_Emarketable_v4.py
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v4.py"
REQ_MARKER = "# ═══ [PARITY-PATCH-V1-APPLIED] ═══"
MARKER = "# ═══ [STRIDED-4H-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_strided_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has STRIDED-4H-V1 applied.")
    if REQ_MARKER not in src:
        raise RuntimeError(
            "Expected PARITY-PATCH-V1-APPLIED in target file first."
        )

    # ── 0. Top marker ──
    src = replace_once(
        src,
        REQ_MARKER,
        f"{MARKER}\n{REQ_MARKER}",
        "top_marker",
    )

    # ── 1. Config fields ──
    src = replace_once(
        src,
        "    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage\n\nCFG = Config()",
        """    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage
    # ══ [STRIDED-4H] 4-Phase Strided 4h Streams on 1h Data ══
    STRIDED_4H_ENABLED: bool = True         # Active when --timeframe 4h
    STRIDED_4H_COOLDOWN_HOURS: float = 4.0  # Cross-phase symbol re-entry cooldown (hours)

CFG = Config()""",
        "config_fields",
    )

    # ── 2. Signal & OpenPosition phase fields ──
    src = replace_once(
        src,
        """    mfal_x: Optional[np.ndarray] = None
    mfal_p_act: float = 0.0""",
        """    mfal_x: Optional[np.ndarray] = None
    mfal_p_act: float = 0.0
    phase: int = 0""",
        "signal_phase_field",
    )

    src = replace_once(
        src,
        "    entry_is_taker: bool = False     # [PARITY-PATCH v1]",
        """    entry_is_taker: bool = False     # [PARITY-PATCH v1]
    phase: int = 0                   # [STRIDED-4H]
    sub_cursor: int = 0              # [STRIDED-4H] sub-bar cursor inside current_ci+1""",
        "open_pos_phase_fields",
    )

    # ── 3. Strided 4h Helpers & _advance_until_ts right above simulate_portfolio ──
    strided_helpers = '''def _ts_to_ns(ts) -> int:
    """Version-safe conversion of pandas Timestamp to UTC epoch nanoseconds."""
    _t = pd.Timestamp(ts)
    if _t.tz is None:
        _t = _t.tz_localize('UTC')
    else:
        _t = _t.tz_convert('UTC')
    return int(_t.as_unit('ns').value)


def _resample_1h_to_strided_4h(df_1h: pd.DataFrame, phase: int,
                                 is_live: bool = False,
                                 now_ts: Optional[float] = None) -> Optional[pd.DataFrame]:
    """
    Aggregates 1h OHLCV into true 4h candles for phase in {0, 1, 2, 3}.
      phase 0: 00, 04, 08, 12, 16, 20 UTC
      phase 1: 01, 05, 09, 13, 17, 21 UTC
      phase 2: 02, 06, 10, 14, 18, 22 UTC
      phase 3: 03, 07, 11, 15, 19, 23 UTC
    """
    if df_1h is None or len(df_1h) < 40:
        return None
    d = df_1h
    if d.index.tz is None:
        d = d.copy()
        d.index = d.index.tz_localize('UTC')
    p = int(phase) % 4
    r = d.resample('4h', origin='epoch', offset=f'{p}h',
                   label='left', closed='left')
    agg = r.agg({
        'Open': 'first',
        'High': 'max',
        'Low': 'min',
        'Close': 'last',
        'Volume': 'sum',
    })
    cnt = d['Close'].resample('4h', origin='epoch', offset=f'{p}h',
                              label='left', closed='left').count()
    agg = agg.dropna(subset=['Open', 'High', 'Low', 'Close'])
    if len(agg) == 0:
        return None
    cnt = cnt.reindex(agg.index).fillna(0)

    if not is_live:
        agg = agg[cnt == 4]
        return agg if len(agg) > 0 else None

    # Live: keep all complete historical 4h bars (cnt == 4) plus the forming bar
    _now = float(now_ts if now_ts is not None else time.time())
    _last_open = float(pd.Timestamp(agg.index[-1]).timestamp())
    _last_is_closed = (_last_open + 14400.0 <= _now + 1.0) and (int(cnt.iloc[-1]) == 4)
    if _last_is_closed:
        # Ensure iloc[-2] is the just-closed bar and iloc[-1] is a forming placeholder
        _valid_mask = (cnt == 4)
        agg = agg[_valid_mask]
        if len(agg) == 0:
            return None
        _next_ts = pd.Timestamp(agg.index[-1]) + pd.Timedelta(hours=4)
        _last_c = float(agg['Close'].iloc[-1])
        _ph = pd.DataFrame(
            {'Open': [_last_c], 'High': [_last_c], 'Low': [_last_c],
             'Close': [_last_c], 'Volume': [0.0]},
            index=pd.DatetimeIndex([_next_ts], tz='UTC'),
        )
        agg = pd.concat([agg, _ph])
    else:
        _keep_mask = (cnt == 4)
        _keep_mask.iloc[-1] = True
        agg = agg[_keep_mask]
    return agg if len(agg) >= 2 else None


def _strided_active_phase(cached_1h: Dict[str, pd.DataFrame],
                          now_ts: Optional[float] = None) -> int:
    """Returns which 4h phase (0..3) closed most recently."""
    _now = float(now_ts if now_ts is not None else time.time())
    cur_h_open = (int(_now) // 3600) * 3600
    last_closed_h = None
    for df in (cached_1h or {}).values():
        if df is not None and len(df) >= 2:
            try:
                _t = int(pd.Timestamp(df.index[-2]).timestamp())
                if _t < cur_h_open:
                    if last_closed_h is None or _t > last_closed_h:
                        last_closed_h = _t
            except Exception:
                pass
    if last_closed_h is None:
        last_closed_h = cur_h_open - 3600
    hour_utc = int(datetime.fromtimestamp(last_closed_h, timezone.utc).hour)
    return (hour_utc + 1) % 4


def _advance_until_ts(pos, ad, up_to_ns: int, partial_cb=None,
                      opp_by_sym_ci=None):
    """
    Chronological sub-bar-exact advancement up to UTC nanosecond `up_to_ns`.
    Returns (exit_px, exit_rsn, exit_ci, exit_ns). Zero look-ahead across phases.
    """
    sig = pos.signal
    trail_sl = pos.trail_sl
    start = pos.current_ci + 1
    end = len(ad.closes) - 1
    if start > end:
        return 0., "", -1, 0

    pen_frac = CFG.FILL_PENETRATION_BPS * 1e-4 if CFG.FILL_APPLY_TO_EXITS else 0.0
    _use_sub = (ad.sub_highs is not None
                and ad.sub_lows is not None
                and ad.sub_per_main >= 2)
    tf_ns = int(CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 14400) * 1_000_000_000
    sub_pm = int(ad.sub_per_main) if _use_sub else 1
    sub_ns = max(1, tf_ns // max(sub_pm, 1))

    def _check_sl_tp(high, low):
        if sig.action == "BUY":
            sl_trig = trail_sl * (1.0 - pen_frac)
            tp_trig = sig.tp1 * (1.0 + pen_frac)
            sl_hit = low <= sl_trig
            tp_hit = high >= tp_trig
        else:
            sl_trig = trail_sl * (1.0 + pen_frac)
            tp_trig = sig.tp1 * (1.0 - pen_frac)
            sl_hit = high >= sl_trig
            tp_hit = low <= tp_trig
        if sl_hit and tp_hit:
            return "SL", trail_sl
        if sl_hit:
            return "SL", trail_sl
        if tp_hit:
            return "TP", sig.tp1
        return None, 0.0

    for cidx in range(start, end + 1):
        bar_open_ns = _ts_to_ns(ad.timestamps[cidx])
        if bar_open_ns >= up_to_ns:
            break

        p = ad.closes[cidx]
        fi = cidx - ad.feat_start

        if _use_sub:
            j_start = int(getattr(pos, 'sub_cursor', 0)) if cidx == start else 0
            if cidx == pos.entry_ci and j_start <= int(pos.entry_sub_idx):
                j_start = int(pos.entry_sub_idx) + 1

            bar_finished = True
            for j in range(j_start, sub_pm):
                sub_end_ns = bar_open_ns + (j + 1) * sub_ns
                if sub_end_ns > up_to_ns:
                    pos.trail_sl = trail_sl
                    pos.current_ci = cidx - 1
                    pos.sub_cursor = j
                    bar_finished = False
                    break

                s_high = ad.sub_highs[cidx, j]
                s_low = ad.sub_lows[cidx, j]
                if not np.isfinite(s_high) or not np.isfinite(s_low):
                    continue

                if sig.action == "BUY":
                    mfe_cand = (s_high - pos.entry_px) / pos.entry_px
                else:
                    mfe_cand = (pos.entry_px - s_low) / pos.entry_px
                if mfe_cand > pos.mfe_frac:
                    pos.mfe_frac = mfe_cand

                if not getattr(CFG, 'TRAIL_ENABLED', True) and getattr(CFG, 'BREAKEVEN_ENABLED', True):
                    _sl_f = (pos.sl_dist_initial / pos.entry_px
                             if pos.entry_px > 0 and pos.sl_dist_initial > 0 else 0.01)
                    if pos.mfe_frac >= _sl_f * float(getattr(CFG, 'BREAKEVEN_AT_R', 1.0)):
                        if sig.action == "BUY" and pos.entry_px > trail_sl:
                            trail_sl = pos.entry_px
                        elif sig.action == "SELL" and pos.entry_px < trail_sl:
                            trail_sl = pos.entry_px

                _td = pos.trail_dist_frac if pos.trail_dist_frac > 0 else CFG.TRAIL_DISTANCE
                _sl_f = (pos.sl_dist_initial / pos.entry_px
                         if pos.entry_px > 0 and pos.sl_dist_initial > 0 else 0.01)
                _ta_eff = _sl_f * float(getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))
                if CFG.TRAIL_ENABLED and pos.mfe_frac >= _ta_eff:
                    if sig.action == "BUY":
                        peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                        if s_high > peak:
                            peak = s_high; pos.peak_price = peak
                        new_sl = peak * (1.0 - _td)
                        if new_sl > trail_sl * (1.0 + CFG.TRAIL_MIN_STEP):
                            trail_sl = new_sl
                    else:
                        peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                        if s_low < peak or peak == 0:
                            peak = s_low; pos.peak_price = peak
                        new_sl = peak * (1.0 + _td)
                        if new_sl < trail_sl * (1.0 - CFG.TRAIL_MIN_STEP):
                            trail_sl = new_sl

                if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                        and not getattr(pos, 'partial_taken', False)
                        and partial_cb is not None and pos.sl_dist_initial > 0):
                    _ptr = float(getattr(CFG, 'PARTIAL_TP_R', 1.0))
                    if sig.action == "BUY":
                        _trig = pos.entry_px + pos.sl_dist_initial * _ptr
                        if s_high >= _trig:
                            pos.partial_taken = True
                            partial_cb(pos, _trig, cidx)
                    else:
                        _trig = pos.entry_px - pos.sl_dist_initial * _ptr
                        if s_low <= _trig:
                            pos.partial_taken = True
                            partial_cb(pos, _trig, cidx)

                res, px = _check_sl_tp(s_high, s_low)
                if res == "SL":
                    pos.trail_sl = trail_sl; pos.current_ci = cidx; pos.sub_cursor = j + 1
                    return px, "Emergency SL", cidx, sub_end_ns
                if res == "TP":
                    pos.trail_sl = trail_sl; pos.current_ci = cidx; pos.sub_cursor = j + 1
                    _tp_lbl = "BEEsc-breakeven" if getattr(pos, '_be_esc_done', False) else "Hard TP"
                    return px, _tp_lbl, cidx, sub_end_ns

            if not bar_finished:
                return 0., "", -1, 0
            pos.sub_cursor = 0

        bar_close_ns = bar_open_ns + tf_ns
        if bar_close_ns > up_to_ns:
            pos.trail_sl = trail_sl
            pos.current_ci = cidx - 1
            pos.sub_cursor = sub_pm
            return 0., "", -1, 0

        # Close-only checks ONLY on strictly post-entry bars
        if cidx <= pos.entry_ci:
            pos.current_ci = cidx
            continue

        if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                and not getattr(pos, '_be_esc_done', False)
                and not getattr(pos, '_signal_sl_above_beesc', False)
                and pos.sl_dist_initial > 0):
            _sig_opp_here = None
            if getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True) and opp_by_sym_ci is not None:
                try:
                    for _c_opp in opp_by_sym_ci.get((sig.symbol, cidx), []):
                        if _c_opp.action != sig.action:
                            _sig_opp_here = _c_opp
                            break
                except Exception:
                    pass
            _be_trig, _be_rsn = _should_breakeven_escape(
                ad, cidx, float(p), sig.action,
                pos.entry_px, pos.sl_dist_initial,
                sig_opp=_sig_opp_here, pos=pos,
            )
            if _be_trig:
                _tp_new_be = _apply_breakeven_escape(
                    sig.action, pos.entry_px, pos.sl_dist_initial,
                    float(sig.tp1), bool(getattr(pos, 'partial_taken', False))
                )
                if _tp_new_be is not None:
                    _tp_old_be = float(sig.tp1)
                    sig.tp1 = _tp_new_be
                    pos._be_esc_done = True
                    pos._be_orig_tp1 = _tp_old_be
                    if sig.action == "BUY":
                        pos._be_low = float(p)
                    else:
                        pos._be_high = float(p)

        if (getattr(pos, '_be_esc_done', False)
                and not getattr(pos, '_be_cancelled', False)
                and float(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_KAPPA', 0.0)) > 0
                and hasattr(pos, '_be_orig_tp1')):
            try:
                _be_use_close = bool(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY', False))
                _be_sr_check = bool(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_CHECK', False))
                _use_high_for_bounce = bool(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_USE_HIGH', True))
                _be_sr_ok = True
                if _be_sr_check:
                    _be_lb = int(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK', 60))
                    _be_swing = _find_recent_swing(ad, max(0, cidx - _be_lb), cidx, sig.action)
                    if _be_swing is not None:
                        _be_cn = float(ad.closes[cidx])
                        if (sig.action == 'BUY' and _be_cn < _be_swing) or (sig.action == 'SELL' and _be_cn > _be_swing):
                            _be_sr_ok = False
                if _be_sr_ok:
                    _sigma_c = float(ad.E_therm[fi]) if 0 <= fi < len(ad.E_therm) else 0.01
                    if not np.isfinite(_sigma_c) or _sigma_c <= 1e-9:
                        _sigma_c = 0.01
                    _thr_c = float(CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA) * _sigma_c * pos.entry_px
                    if sig.action == "BUY":
                        _low_c = min(float(getattr(pos, '_be_low', pos.entry_px)),
                                     float(ad.closes[cidx]) if _be_use_close else float(ad.lows[cidx]))
                        pos._be_low = _low_c
                        _b_src = float(ad.closes[cidx]) if _be_use_close else (float(ad.highs[cidx]) if _use_high_for_bounce else float(p))
                        if (_b_src - _low_c) >= _thr_c:
                            sig.tp1 = float(pos._be_orig_tp1)
                            pos._be_cancelled = True
                    else:
                        _high_c = max(float(getattr(pos, '_be_high', pos.entry_px)),
                                      float(ad.closes[cidx]) if _be_use_close else float(ad.highs[cidx]))
                        pos._be_high = _high_c
                        _b_src = float(ad.closes[cidx]) if _be_use_close else (float(ad.lows[cidx]) if _use_high_for_bounce else float(p))
                        if (_high_c - _b_src) >= _thr_c:
                            sig.tp1 = float(pos._be_orig_tp1)
                            pos._be_cancelled = True
            except Exception:
                pass

        is_apex, apex_rsn = (False, "")
        if getattr(CFG, 'APEX_ENABLED', True):
            is_apex, apex_rsn = check_thermodynamic_apex(sig.action, pos.entry_px, p, ad, fi)
        if is_apex:
            pos.trail_sl = trail_sl; pos.current_ci = cidx
            return p, apex_rsn, cidx, bar_close_ns

        if getattr(CFG, 'RESCUE_EXIT_ENABLED', False):
            try:
                _re_ex, _re_rsn, _ = _rescue_check(
                    {'entry': float(pos.entry_px), 'sl': float(trail_sl),
                     'action': str(sig.action), 'tp1': float(sig.tp1)},
                    ad, cidx, fi, cidx - pos.entry_ci, bool(getattr(pos, '_be_esc_done', False)), CFG
                )
                if _re_ex:
                    pos.trail_sl = trail_sl; pos.current_ci = cidx
                    return p, _re_rsn, cidx, bar_close_ns
            except Exception:
                pass

        if 0 < fi < len(ad.V) and cidx > 0:
            V_curr = ad.V[fi]
            V_prev = ad.V[fi - 1]
            div_t = (V_curr - V_prev) / (V_prev + 1e-12)
            dH_curr = ad.dH[fi] if fi < len(ad.dH) else 0.
            if div_t > CFG.TOPO_DIV_THRESHOLD and dH_curr > 0:
                pos.trail_sl = trail_sl; pos.current_ci = cidx
                return p, f"Topo-Div({div_t:.3f})", cidx, bar_close_ns

        if cidx - pos.entry_ci > effective_bars(CFG.MAX_HOLD_BARS):
            pos.trail_sl = trail_sl; pos.current_ci = cidx
            return p, "MaxHold", cidx, bar_close_ns

        if getattr(CFG, 'TIME_KILL_ENABLED', False):
            _tk_bars = effective_bars(int(getattr(CFG, 'TIME_KILL_BARS', 10)))
            if (cidx - pos.entry_ci) >= _tk_bars and pos.sl_dist_initial > 0:
                _pnl_f = ((p - pos.entry_px) / pos.entry_px) if sig.action == "BUY" else ((pos.entry_px - p) / pos.entry_px)
                _sl_f0 = pos.sl_dist_initial / pos.entry_px
                _r_now = _pnl_f / _sl_f0 if _sl_f0 > 0 else 0.0
                if _r_now < float(getattr(CFG, 'TIME_KILL_MIN_R', 0.5)):
                    pos.trail_sl = trail_sl; pos.current_ci = cidx
                    return p, f"TimeKill({_r_now:.2f}R)", cidx, bar_close_ns

        pos.current_ci = cidx

    pos.trail_sl = trail_sl
    return 0., "", -1, 0


def simulate_portfolio(signals, assets, corr_matrix, mode="backtest", assets_by_phase=None):'''

    src = replace_once(
        src,
        'def simulate_portfolio(signals, assets, corr_matrix, mode="backtest"):',
        strided_helpers,
        "add_strided_helpers_and_sig",
    )

    # ── 4. simulate_portfolio: per-phase fill_map + _advance_until_ts + cross-phase cooldown ──
    src = replace_once(
        src,
        "    # ══ [RE-ENTRY COOLDOWN] Track last exit bar per symbol ══\n    last_exit_ci: Dict[str, int] = {}",
        """    # ══ [RE-ENTRY COOLDOWN] Track last exit bar & timestamp per symbol ══
    last_exit_ci: Dict[str, int] = {}
    last_exit_ns: Dict[str, int] = {}""",
        "sim_last_exit_ns",
    )

    old_fill_map = """    if (not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False):
        fill_map = _precompute_watch_fills(assets, signals)
        log.info("  [Backtest Watch] using watch-then-trigger parity "
                 "logic (proximity + structure + dynamic offset)")
    else:
        fill_map = precompute_entry_fills(
            assets, signals,
            max_wait_bars=_effective_wait_bars,
            pen_bps=CFG.FILL_PENETRATION_BPS,
            time_decay_enabled=_td_enabled,
            time_decay_bars=(CFG.ENTRY_TIME_DECAY_BARS_1,
                             CFG.ENTRY_TIME_DECAY_BARS_2,
                             CFG.ENTRY_TIME_DECAY_BARS_3),
            time_decay_mults=(CFG.ENTRY_TIME_DECAY_MULT_1,
                              CFG.ENTRY_TIME_DECAY_MULT_2,
                              CFG.ENTRY_TIME_DECAY_MULT_3),
            use_time_decay_price=_td_enabled,
        )"""

    new_fill_map = """    if assets_by_phase is not None:
        fill_map = {}
        _by_ph = defaultdict(list)
        for _si, _sg in enumerate(signals):
            _by_ph[int(getattr(_sg, 'phase', 0))].append((_si, _sg))
        for _ph, _lst in _by_ph.items():
            _ph_sigs = [_sg for _, _sg in _lst]
            _ph_fm = precompute_entry_fills(
                assets_by_phase[_ph], _ph_sigs,
                max_wait_bars=_effective_wait_bars,
                pen_bps=CFG.FILL_PENETRATION_BPS,
                time_decay_enabled=_td_enabled,
                time_decay_bars=(CFG.ENTRY_TIME_DECAY_BARS_1,
                                 CFG.ENTRY_TIME_DECAY_BARS_2,
                                 CFG.ENTRY_TIME_DECAY_BARS_3),
                time_decay_mults=(CFG.ENTRY_TIME_DECAY_MULT_1,
                                  CFG.ENTRY_TIME_DECAY_MULT_2,
                                  CFG.ENTRY_TIME_DECAY_MULT_3),
                use_time_decay_price=_td_enabled,
            )
            for _li, (_orig_si, _) in enumerate(_lst):
                fill_map[_orig_si] = _ph_fm.get(_li)
    elif (not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False):
        fill_map = _precompute_watch_fills(assets, signals)
        log.info("  [Backtest Watch] using watch-then-trigger parity "
                 "logic (proximity + structure + dynamic offset)")
    else:
        fill_map = precompute_entry_fills(
            assets, signals,
            max_wait_bars=_effective_wait_bars,
            pen_bps=CFG.FILL_PENETRATION_BPS,
            time_decay_enabled=_td_enabled,
            time_decay_bars=(CFG.ENTRY_TIME_DECAY_BARS_1,
                             CFG.ENTRY_TIME_DECAY_BARS_2,
                             CFG.ENTRY_TIME_DECAY_BARS_3),
            time_decay_mults=(CFG.ENTRY_TIME_DECAY_MULT_1,
                              CFG.ENTRY_TIME_DECAY_MULT_2,
                              CFG.ENTRY_TIME_DECAY_MULT_3),
            use_time_decay_price=_td_enabled,
        )"""

    src = replace_once(src, old_fill_map, new_fill_map, "sim_per_phase_fill_map")

    src = replace_once(
        src,
        """        to_close = []
        for sym, pos in open_pos.items():
            ad   = assets[sym]
            toci = _ts_to_ci(ad, sig.timestamp)
            ep, er, ec = _advance(pos, ad, toci, partial_cb=_partial_tp,
                                   opp_by_sym_ci=_opp_by_sym_ci)
            if ep > 0:
                _close(pos, ad, ep, er, ec)
                to_close.append(sym)
                # ══ [RE-ENTRY COOLDOWN] Record exit bar ══
                last_exit_ci[sym] = int(ec)
        for sym in to_close:
            del open_pos[sym]""",
        """        to_close = []
        _sig_entry_ns = _ts_to_ns(sig.timestamp) + int(CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 14400) * 1_000_000_000
        for sym, pos in open_pos.items():
            if assets_by_phase is not None:
                _pos_ph = int(getattr(pos, 'phase', 0))
                ad = assets_by_phase[_pos_ph][sym]
                ep, er, ec, ex_ns = _advance_until_ts(
                    pos, ad, _sig_entry_ns, partial_cb=_partial_tp,
                    opp_by_sym_ci=_opp_by_sym_ci
                )
            else:
                ad = assets[sym]
                toci = _ts_to_ci(ad, sig.timestamp)
                ep, er, ec = _advance(pos, ad, toci, partial_cb=_partial_tp,
                                       opp_by_sym_ci=_opp_by_sym_ci)
                ex_ns = _ts_to_ns(ad.timestamps[min(max(ec, 0), len(ad.timestamps) - 1)]) if ep > 0 else 0
            if ep > 0:
                _close(pos, ad, ep, er, ec)
                to_close.append(sym)
                last_exit_ci[sym] = int(ec)
                last_exit_ns[sym] = int(ex_ns)
        for sym in to_close:
            del open_pos[sym]""",
        "sim_advance_until_ts_loop",
    )

    src = replace_once(
        src,
        """        # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
        if CFG.REENTRY_COOLDOWN_ENABLED:
            _last = last_exit_ci.get(sym, -10**9)
            if (sig.close_idx - _last) < CFG.REENTRY_COOLDOWN_BARS:
                log.debug(f"[Cooldown] {sym} blocked "
                          f"(exit@{_last}, sig@{sig.close_idx}, "
                          f"need≥{CFG.REENTRY_COOLDOWN_BARS})")
                continue""",
        """        # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
        if CFG.REENTRY_COOLDOWN_ENABLED:
            if assets_by_phase is not None and float(getattr(CFG, 'STRIDED_4H_COOLDOWN_HOURS', 0.0) or 0.0) > 0.0:
                _cd_ns = int(float(CFG.STRIDED_4H_COOLDOWN_HOURS) * 3600.0 * 1_000_000_000)
                if (_sig_entry_ns - last_exit_ns.get(sym, -10**19)) < _cd_ns:
                    continue
            else:
                _last = last_exit_ci.get(sym, -10**9)
                if (sig.close_idx - _last) < CFG.REENTRY_COOLDOWN_BARS:
                    log.debug(f"[Cooldown] {sym} blocked "
                              f"(exit@{_last}, sig@{sig.close_idx}, "
                              f"need≥{CFG.REENTRY_COOLDOWN_BARS})")
                    continue""",
        "sim_cross_phase_cooldown",
    )

    src = replace_once(
        src,
        """        ad = assets[sym]

        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══""",
        """        _sig_phase = int(getattr(sig, 'phase', 0))
        ad = assets_by_phase[_sig_phase][sym] if assets_by_phase is not None else assets[sym]

        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══""",
        "sim_ad_by_phase",
    )

    src = replace_once(
        src,
        """            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_mkt_entry,
        )""",
        """            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_mkt_entry,
            phase=_sig_phase,
            sub_cursor=(opt_sub_idx + 1 if opt_sub_idx >= 0 else 0),
        )""",
        "sim_open_pos_phase",
    )

    src = replace_once(
        src,
        """    for sym, pos in list(open_pos.items()):
        ad = assets[sym]
        # [N6-FIX] simulate SL/TP/MaxHold on remaining bars before
        # closing at the final price. Matches live broker behaviour.
        _advance(pos, ad, len(ad.closes) - 1, partial_cb=_partial_tp,
                 opp_by_sym_ci=_opp_by_sym_ci)
        ep = ad.closes[-1]
        _close(pos, ad, ep, "EndOfData", len(ad.closes)-1)""",
        """    for sym, pos in list(open_pos.items()):
        if assets_by_phase is not None:
            ad = assets_by_phase[int(getattr(pos, 'phase', 0))][sym]
            _ep_f, _er_f, _ec_f, _ = _advance_until_ts(
                pos, ad, 10**19, partial_cb=_partial_tp,
                opp_by_sym_ci=_opp_by_sym_ci
            )
        else:
            ad = assets[sym]
            _ep_f, _er_f, _ec_f = _advance(
                pos, ad, len(ad.closes) - 1, partial_cb=_partial_tp,
                opp_by_sym_ci=_opp_by_sym_ci
            )
        if _ep_f > 0:
            _close(pos, ad, _ep_f, _er_f, _ec_f)
        else:
            ep = ad.closes[-1]
            _close(pos, ad, ep, "EndOfData", len(ad.closes) - 1)""",
        "sim_end_of_data_by_phase",
    )

    # ── 5. run_backtest: fetch 1h + 5m, build 4 phases, build signals & simulate ──
    old_bt_data_and_proc = """    log.info("§2  جلب البيانات (متوازٍ)...")
    # ══ [SUB-BARS] Fetch main + sub together ══
    raw, raw_sub = fetch_all_with_subbars(
        syms, exchange, cfg.timeframe, cfg.history_days, workers=5
    )
    if not raw: log.error("لا بيانات."); return"""

    new_bt_data_and_proc = """    log.info("§2  جلب البيانات (متوازٍ)...")
    _use_strided = bool(getattr(CFG, 'STRIDED_4H_ENABLED', True) and cfg.timeframe == "4h")
    raw_by_phase = None
    if _use_strided:
        log.info("  [Strided-4H] Fetching 1h bars + 5m sub-bars for 4-phase 4h streams...")
        raw_1h = fetch_all(syms, exchange, "1h", cfg.history_days, workers=5)
        if not raw_1h: log.error("لا بيانات."); return
        raw_sub = {}
        _sub_tf_st = _get_subbars_tf(cfg.timeframe)
        if _sub_tf_st and getattr(CFG, 'SUBBARS_ENABLED', True):
            with ThreadPoolExecutor(max_workers=5) as _ex_s:
                _fs = {_ex_s.submit(_load_cached_sub, _s, exchange, _sub_tf_st, cfg.history_days): _s
                       for _s in raw_1h.keys()}
                for _f in as_completed(_fs):
                    _sym_s = _fs[_f]
                    try:
                        _df_s = _f.result()
                        if _df_s is not None and len(_df_s) > 0:
                            raw_sub[_sym_s] = _df_s
                    except Exception:
                        pass
        raw_by_phase = {0: {}, 1: {}, 2: {}, 3: {}}
        for _ph in (0, 1, 2, 3):
            for _sym_r, _df_r in raw_1h.items():
                _df_ph = _resample_1h_to_strided_4h(_df_r, _ph, is_live=False)
                if _df_ph is not None and len(_df_ph) >= CFG.N + CFG.W + 100:
                    raw_by_phase[_ph][_sym_r] = _df_ph
        raw = raw_by_phase[0]
        if not raw: log.error("لا بيانات بعد التجميع."); return
    else:
        raw, raw_sub = fetch_all_with_subbars(
            syms, exchange, cfg.timeframe, cfg.history_days, workers=5
        )
        if not raw: log.error("لا بيانات."); return"""

    src = replace_once(src, old_bt_data_and_proc, new_bt_data_and_proc, "bt_fetch_strided")

    old_bt_process_tail = """        elapsed = time.time() - t_start
        log.info(f"  [Serial] done in {elapsed:.1f}s")

    log.info("§4  مصفوفة الارتباط...")"""

    new_bt_process_tail = """        elapsed = time.time() - t_start
        log.info(f"  [Serial] done in {elapsed:.1f}s")

    assets_by_phase = None
    if raw_by_phase is not None:
        assets_by_phase = {0: assets, 1: {}, 2: {}, 3: {}}
        for _ph in (1, 2, 3):
            log.info(f"  [Strided-4H] Processing Phase {_ph} ({len(raw_by_phase[_ph])} symbols)...")
            if cfg.PARALLEL_PROCESSING and len(raw_by_phase[_ph]) > 1:
                _n_w_p = cfg.PARALLEL_WORKERS or min(os.cpu_count() or 4, len(raw_by_phase[_ph]))
                _tasks_p = [
                    (_s, _dfp, cfg.INITIAL_CAPITAL, cfg.timeframe, cfg_dict,
                     raw_sub.get(_s) if raw_sub else None)
                    for _s, _dfp in raw_by_phase[_ph].items()
                ]
                import multiprocessing as mp
                _mp_ctx_p = mp.get_context('spawn')
                with ProcessPoolExecutor(max_workers=_n_w_p, mp_context=_mp_ctx_p,
                                         initializer=_worker_init, initargs=(cfg_dict,)) as _ex_p:
                    for _fut in as_completed([_ex_p.submit(_process_asset_worker, t) for t in _tasks_p]):
                        try:
                            _s, _ad, _err, _ = _fut.result()
                            if not _err and _ad is not None:
                                assets_by_phase[_ph][_s] = _ad
                        except Exception:
                            pass
            else:
                for _s, _dfp in raw_by_phase[_ph].items():
                    _ad = _load_asset_cache(_s, cfg.timeframe, _dfp, cfg)
                    if _ad is None:
                        _ad = process_asset(_s, _dfp, current_capital=cfg.INITIAL_CAPITAL,
                                            sub_df=(raw_sub.get(_s) if raw_sub else None))
                        if _ad is not None:
                            _save_asset_cache(_s, cfg.timeframe, _dfp, _ad, cfg)
                    if _ad is not None:
                        assets_by_phase[_ph][_s] = _ad
            log.info(f"  [Strided-4H] Phase {_ph} ready: {len(assets_by_phase[_ph])} assets")

    log.info("§4  مصفوفة الارتباط...")"""

    src = replace_once(src, old_bt_process_tail, new_bt_process_tail, "bt_process_phases_123")

    old_bt_signals = """    log.info("§5  بناء الإشارات (①②④⑤ مُفعَّلة)...")
    # ══ [FILTER] إعادة تعيين العدّاد قبل البناء ══
    _filter_reset_stats()
    sigs = build_signals(assets)
    sigs = deduplicate_signals(sigs)


    # ══ [SING-TIMING] تقرير حالة الرنين على الإشارات ══
    if getattr(CFG, 'SING_TIMING_ENABLED', False):
        _sng_stats = {"DORMANT": 0, "EMERGING": 0, "ACTIVE": 0,
                       "DECAYING": 0, "INVALID": 0}
        for _s in sigs:
            _ad_s = assets.get(_s.symbol)
            if _ad_s is None:
                continue
            try:
                _st, _ = _resonance_state_for_direction(
                    _ad_s, int(_s.feat_idx), _s.action, CFG
                )
                _sng_stats[_st] = _sng_stats.get(_st, 0) + 1
            except Exception:
                pass
        _tot = sum(_sng_stats.values()) or 1
        log.info(f"  [Sing-Timing] Distribution on signals:")
        for _st_name, _cnt in _sng_stats.items():
            log.info(f"    {_st_name:10s}: {_cnt:5d} "
                     f"({_cnt/_tot*100:.1f}%)")

    # ══ [Rule Filter] ══
    if CFG.RULE_FILTER_ENABLED:
        compute_rule_thresholds(assets)
        sigs = filter_signals_rules(sigs, assets)

    if CFG.ML_FILTER_ENABLED:
        sigs = filter_signals_ml(sigs, assets)"""

    new_bt_signals = """    log.info("§5  بناء الإشارات (①②④⑤ مُفعَّلة)...")
    _filter_reset_stats()
    if assets_by_phase is not None:
        if CFG.RULE_FILTER_ENABLED:
            compute_rule_thresholds(assets_by_phase[0])
        sigs = []
        for _ph in (0, 1, 2, 3):
            _ph_assets = assets_by_phase[_ph]
            if not _ph_assets:
                continue
            _sp = deduplicate_signals(build_signals(_ph_assets))
            for _sg in _sp:
                _sg.phase = _ph
            if CFG.RULE_FILTER_ENABLED:
                _sp = filter_signals_rules(_sp, _ph_assets)
            if CFG.ML_FILTER_ENABLED:
                _sp = filter_signals_ml(_sp, _ph_assets)
            log.info(f"  [Strided-4H] Phase {_ph}: {len(_sp):,} signals")
            sigs.extend(_sp)
        sigs.sort(key=lambda s: (s.timestamp, -s.score))
    else:
        sigs = build_signals(assets)
        sigs = deduplicate_signals(sigs)

        if getattr(CFG, 'SING_TIMING_ENABLED', False):
            _sng_stats = {"DORMANT": 0, "EMERGING": 0, "ACTIVE": 0,
                           "DECAYING": 0, "INVALID": 0}
            for _s in sigs:
                _ad_s = assets.get(_s.symbol)
                if _ad_s is None:
                    continue
                try:
                    _st, _ = _resonance_state_for_direction(
                        _ad_s, int(_s.feat_idx), _s.action, CFG
                    )
                    _sng_stats[_st] = _sng_stats.get(_st, 0) + 1
                except Exception:
                    pass
            _tot = sum(_sng_stats.values()) or 1
            log.info(f"  [Sing-Timing] Distribution on signals:")
            for _st_name, _cnt in _sng_stats.items():
                log.info(f"    {_st_name:10s}: {_cnt:5d} "
                         f"({_cnt/_tot*100:.1f}%)")

        if CFG.RULE_FILTER_ENABLED:
            compute_rule_thresholds(assets)
            sigs = filter_signals_rules(sigs, assets)

        if CFG.ML_FILTER_ENABLED:
            sigs = filter_signals_ml(sigs, assets)"""

    src = replace_once(src, old_bt_signals, new_bt_signals, "bt_build_signals_strided")

    src = replace_once(
        src,
        '    trades, equity = simulate_portfolio(sigs, assets, corr_matrix, "backtest")',
        '    trades, equity = simulate_portfolio(sigs, assets, corr_matrix, "backtest", assets_by_phase=assets_by_phase)',
        "bt_simulate_pass_phases",
    )

    # ── 6. Live phase tracking in pending -> position & _LV_ASSETS_BY_PHASE ──
    src = replace_once(
        src,
        "_LV_ASSETS: Dict = {}                    # last built assets (set every cycle by run_live)",
        """_LV_ASSETS: Dict = {}                    # last built assets (set every cycle by run_live)
_LV_ASSETS_BY_PHASE: Dict[int, Dict] = {0: {}, 1: {}, 2: {}, 3: {}}""",
        "lv_assets_by_phase_global",
    )

    src = replace_once(
        src,
        "            rec['sig_ts'] = int(pd.Timestamp(sig.timestamp).value)",
        """            rec['sig_ts'] = int(pd.Timestamp(sig.timestamp).value)
            rec['phase'] = int(getattr(sig, 'phase', 0) or 0)""",
        "lv_pending_store_phase",
    )

    src = replace_once(
        src,
        """        if rec.get('close_idx'):
            p['_entry_ci'] = int(rec['close_idx'])""",
        """        if rec.get('close_idx'):
            p['_entry_ci'] = int(rec['close_idx'])
        p['_phase'] = int(rec.get('phase', 0) or 0)""",
        "lv_promote_store_phase",
    )

    src = replace_once(
        src,
        """    for sym, rec in list(_PENDING_ORDERS.items()):
        ad = (assets or {}).get(sym)""",
        """    for sym, rec in list(_PENDING_ORDERS.items()):
        _ph_p = int(rec.get('phase', 0) or 0)
        ad = (_LV_ASSETS_BY_PHASE.get(_ph_p, {}).get(sym)
              or (assets or {}).get(sym))""",
        "lv_refresh_pending_phase",
    )

    # ── 7. _UniverseRefresher: use 1h and 4x tail bars when strided 4h active ──
    src = replace_once(
        src,
        """        days = int(_cfg2("LIVE_HISTORY_DAYS", 365))
        tf = cfg.timeframe""",
        """        days = int(_cfg2("LIVE_HISTORY_DAYS", 365))
        _is_strided_u = bool(getattr(cfg, 'STRIDED_4H_ENABLED', True) and cfg.timeframe == "4h")
        tf = "1h" if _is_strided_u else cfg.timeframe""",
        "univ_refresher_tf",
    )

    src = replace_once(
        src,
        '        before = len(df)\n        keep = int(_cfg2("LIVE_TAIL_BARS", 8000))',
        """        before = len(df)
        _keep_base_g = int(_cfg2("LIVE_TAIL_BARS", 8000))
        _days_g = int(_cfg2("LIVE_HISTORY_DAYS", 365))
        keep = max(_keep_base_g * 4, _days_g * 24 + 48) if (getattr(CFG, 'STRIDED_4H_ENABLED', True) and CFG.timeframe == "4h") else _keep_base_g""",
        "gap_heal_keep",
    )

    src = replace_once(
        src,
        '        syms, data = res\n        keep = int(_cfg2("LIVE_TAIL_BARS", 8000))',
        """        syms, data = res
        _keep_base = int(_cfg2("LIVE_TAIL_BARS", 8000))
        _days_u = int(_cfg2("LIVE_HISTORY_DAYS", 365))
        keep = max(_keep_base * 4, _days_u * 24 + 48) if (getattr(CFG, 'STRIDED_4H_ENABLED', True) and CFG.timeframe == "4h") else _keep_base""",
        "univ_refresher_keep",
    )

    # ── 8. run_live: 1h fetching, 4-phase resampling, hourly active phase & cross-phase cooldown ──
    src = replace_once(
        src,
        """    _live_history_days = int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365))
    cached_data = fetch_all(top_syms, exchange, cfg.timeframe,
                        days=int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365)),
                        workers=5)""",
        """    _live_history_days = int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365))
    _strided_live = bool(getattr(CFG, 'STRIDED_4H_ENABLED', True) and cfg.timeframe == "4h")
    _fetch_tf_live = "1h" if _strided_live else cfg.timeframe
    if _strided_live:
        log.info("🔀 [Strided-4H] Live running 4-phase 4h streams on 1h candles (hourly scan!)")
    cached_data = fetch_all(top_syms, exchange, _fetch_tf_live,
                        days=_live_history_days,
                        workers=5)""",
        "live_startup_fetch_1h",
    )

    src = replace_once(
        src,
        "        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=_live_history_days, workers=3)",
        "        _extra_data = fetch_all(_missing, exchange, _fetch_tf_live, days=_live_history_days, workers=3)",
        "live_held_fetch_1h",
    )

    old_live_phase12 = """            _tf_sec_local = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            _smart = getattr(CFG, 'SMART_OHLCV_ENABLED', True)
            _ohlcv_fetched = 0
            _ohlcv_skipped = 0

            # ══ [PERF-FIX] Two-phase: serial OHLCV + parallel process_asset ══
            # Phase 1 (serial): rate-limited OHLCV fetch + cache lookups.
            #   The exchange throttles, so parallelizing this adds no value.
            #   Fast: ~200ms per symbol even on cache miss.
            # Phase 2 (parallel): process_asset for all cache misses.
            #   This is 95% of the block (KMeans + kernels). sklearn KMeans
            #   releases the GIL → 3-4x speedup with 4 workers.
            _to_retrain = []
            _need_fetch_syms = []
            for sym in top_syms:
                if sym not in cached_data: continue
                if _smart and not _needs_ohlcv_refresh(cached_data[sym], _tf_sec_local):
                    _ohlcv_skipped += 1
                    _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)
                    _current_last_closed[sym] = _lc_ts
                    ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)
                    if ad is not None:
                        assets[sym] = ad
                        continue
                    if _degenerate_get(sym, cfg.timeframe, _lc_ts):
                        continue
                    if _degenerate_banned(sym):
                        continue
                    _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
                    if len(cached_data[sym]) < _min_bars:
                        log.debug(f"[Warmup] {sym} has "
                                  f"{len(cached_data[sym])} bars "
                                  f"(< {_min_bars}) — skip")
                        continue
                    _to_retrain.append((sym, _lc_ts))
                else:
                    _need_fetch_syms.append(sym)

            # ══ [PHASE 1] Parallel OHLCV fetch on candle-close cycles ══
            if _need_fetch_syms:
                _t_oh = time.time()
                _fetched_map = {}
                _par_ohlcv = bool(getattr(CFG, 'LIVE_PARALLEL_OHLCV', True))
                _oh_workers = min(
                    max(1, int(getattr(CFG, 'LIVE_OHLCV_WORKERS', 8))),
                    len(_need_fetch_syms),
                ) if _par_ohlcv else 1

                def _fetch_sym_ohlcv(_s):
                    try:
                        _nc = _live_fetch_candles(
                            exchange, _s, cfg.timeframe, cached_data[_s], _tf_sec_local
                        )
                        return (_s, _nc, None)
                    except Exception as _fe:
                        return (_s, None, _fe)

                if _oh_workers > 1:
                    with ThreadPoolExecutor(max_workers=_oh_workers) as _ox:
                        for _res in _ox.map(_fetch_sym_ohlcv, _need_fetch_syms):
                            _fetched_map[_res[0]] = (_res[1], _res[2])
                else:
                    for _s in _need_fetch_syms:
                        _r = _fetch_sym_ohlcv(_s)
                        _fetched_map[_r[0]] = (_r[1], _r[2])

                _defer_heal = (len(_need_fetch_syms) > 10)
                _keep = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))
                _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
                for sym in _need_fetch_syms:
                    new_candles, _ferr = _fetched_map.get(sym, (None, None))
                    if _ferr is not None or not new_candles:
                        if _ferr is not None:
                            log.warning(f"فشل التحديث اللحظي لـ {sym}: {_ferr}")
                        continue
                    try:
                        _ohlcv_fetched += 1
                        df_new = pd.DataFrame(new_candles, columns=['ts','Open','High','Low','Close','Volume'])
                        df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)
                        df_new = df_new.set_index('ts').astype(float)
                        df_combined = pd.concat([cached_data[sym], df_new])
                        cached_data[sym] = (df_combined[
                            ~df_combined.index.duplicated(keep='last')
                        ].sort_index().tail(_keep))
                        if not _defer_heal:
                            cached_data[sym] = _live_heal_gaps(
                                exchange, sym, cfg.timeframe, cached_data[sym], _tf_sec_local)

                        _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)
                        _current_last_closed[sym] = _lc_ts

                        ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)
                        if ad is not None:
                            assets[sym] = ad
                            continue
                        if _degenerate_get(sym, cfg.timeframe, _lc_ts):
                            continue
                        if _degenerate_banned(sym):
                            log.debug(f"[Degenerate-Ban] {sym} skipped "
                                      f"(streak={_DEGENERATE_STREAK.get(sym, 0)})")
                            continue
                        if len(cached_data[sym]) < _min_bars:
                            log.debug(f"[Warmup] {sym} has "
                                      f"{len(cached_data[sym])} bars "
                                      f"(< {_min_bars}) — skip")
                            continue
                        _to_retrain.append((sym, _lc_ts))
                    except Exception as e:
                        log.warning(f"فشل التحديث اللحظي لـ {sym}: {e}")
                if len(_need_fetch_syms) > 5:
                    log.info(f"[ParallelOHLCV] {_ohlcv_fetched}/{len(_need_fetch_syms)} "
                             f"fetched in {time.time()-_t_oh:.2f}s (workers={_oh_workers})")

            # ══ [PHASE 2] Parallel retrain with KMeans model reuse ══
            if _to_retrain:
                _use_par = bool(getattr(CFG, 'LIVE_PARALLEL_RETRAIN', True))
                _cpu_n = os.cpu_count() or 4
                _max_w = max(
                    int(getattr(CFG, 'LIVE_PARALLEL_WORKERS', 4)),
                    min(12, _cpu_n),
                )
                _n_w = min(_max_w, len(_to_retrain)) if _use_par else 1
                _km_ttl = float(getattr(CFG, 'LIVE_KM_CACHE_HOURS', 12.0)) * 3600.0
                _now_km = time.time()
                _km_snap = {}
                for _s, _ in _to_retrain:
                    _ke = _LIVE_KM_CACHE.get(_s)
                    if _ke is not None and (_now_km - float(_ke.get('ts', 0.0))) < _km_ttl:
                        _km_snap[_s] = _ke.get('km')

                def _run_retrain_one(_sym, _df_s, _km_cached):
                    _used_cached = False
                    if _km_cached is not None:
                        _ad = process_asset(
                            _sym, _df_s,
                            km_ext=_km_cached,
                            current_capital=cap_live,
                        )
                        if _ad is not None:
                            _used_cached = True
                            return _ad, _used_cached
                    _ad = process_asset(
                        _sym, _df_s,
                        current_capital=cap_live,
                    )
                    return _ad, False

                if _n_w > 1:
                    _t_rt = time.time()
                    _cache_snap = {s: cached_data[s] for s, _ in _to_retrain}

                    def _do_retrain(_sym, _lc_ts):
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, _cache_snap[_sym], _km_snap.get(_sym)
                            )
                            return (_sym, _lc_ts, _ad, _used_c, None)
                        except Exception as _e:
                            return (_sym, _lc_ts, None, False, str(_e))

                    log.info(f"[ParallelRetrain] {len(_to_retrain)} "
                             f"symbols, {_n_w} workers (km_cached={len(_km_snap)})")
                    with ThreadPoolExecutor(max_workers=_n_w) as _ex:
                        _futs = [_ex.submit(_do_retrain, s, lc)
                                 for s, lc in _to_retrain]
                        for _f in as_completed(_futs):
                            _live_keepalive(exchange, open_pos_live, assets,
                                            cap_live, corr_cache)
                            try:
                                _sym, _lc_ts, _ad, _used_c, _err = _f.result()
                            except Exception as _e:
                                log.warning(
                                    f"[ParallelRetrain] future failed: {_e}")
                                continue
                            if _err:
                                log.warning(
                                    f"[ParallelRetrain] {_sym}: {_err}")
                                continue
                            if _ad is not None:
                                _live_cache_put(_sym, cfg.timeframe,
                                                _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[_sym] = {
                                        'km': _ad.km,
                                        'k': int(_ad.dynamic_k),
                                        'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, cfg.timeframe, _lc_ts)
                    _el = time.time() - _t_rt
                    log.info(f"[ParallelRetrain] done in {_el:.1f}s "
                             f"({_el/max(len(_to_retrain),1):.2f}s/sym)")
                else:
                    for _sym, _lc_ts in _to_retrain:
                        _live_keepalive(exchange, open_pos_live, assets,
                                        cap_live, corr_cache)
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, cached_data[_sym], _km_snap.get(_sym)
                            )
                            if _ad is not None:
                                _live_cache_put(_sym, cfg.timeframe,
                                                _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[_sym] = {
                                        'km': _ad.km,
                                        'k': int(_ad.dynamic_k),
                                        'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, cfg.timeframe, _lc_ts)
                        except Exception as _e:
                            log.warning(f"فشل retrain {_sym}: {_e}")"""

    new_live_phase12 = """            _tf_sec_local = 3600 if _strided_live else (CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600)
            _smart = getattr(CFG, 'SMART_OHLCV_ENABLED', True)
            _ohlcv_fetched = 0
            _ohlcv_skipped = 0

            # ══ [PHASE 1] Fetch 1h (or main TF) candles when a new bar opens ══
            _need_fetch_syms = []
            for sym in top_syms:
                if sym not in cached_data: continue
                if _smart and not _needs_ohlcv_refresh(cached_data[sym], _tf_sec_local):
                    _ohlcv_skipped += 1
                else:
                    _need_fetch_syms.append(sym)

            if _need_fetch_syms:
                _t_oh = time.time()
                _fetched_map = {}
                _par_ohlcv = bool(getattr(CFG, 'LIVE_PARALLEL_OHLCV', True))
                _oh_workers = min(
                    max(1, int(getattr(CFG, 'LIVE_OHLCV_WORKERS', 8))),
                    len(_need_fetch_syms),
                ) if _par_ohlcv else 1

                def _fetch_sym_ohlcv(_s):
                    try:
                        _nc = _live_fetch_candles(
                            exchange, _s, _fetch_tf_live, cached_data[_s], _tf_sec_local
                        )
                        return (_s, _nc, None)
                    except Exception as _fe:
                        return (_s, None, _fe)

                if _oh_workers > 1:
                    with ThreadPoolExecutor(max_workers=_oh_workers) as _ox:
                        for _res in _ox.map(_fetch_sym_ohlcv, _need_fetch_syms):
                            _fetched_map[_res[0]] = (_res[1], _res[2])
                else:
                    for _s in _need_fetch_syms:
                        _r = _fetch_sym_ohlcv(_s)
                        _fetched_map[_r[0]] = (_r[1], _r[2])

                _defer_heal = (len(_need_fetch_syms) > 10)
                _keep_base = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))
                _keep = max(_keep_base * 4, _live_history_days * 24 + 48) if _strided_live else _keep_base
                for sym in _need_fetch_syms:
                    new_candles, _ferr = _fetched_map.get(sym, (None, None))
                    if _ferr is not None or not new_candles:
                        if _ferr is not None:
                            log.warning(f"فشل التحديث اللحظي لـ {sym}: {_ferr}")
                        continue
                    try:
                        _ohlcv_fetched += 1
                        df_new = pd.DataFrame(new_candles, columns=['ts','Open','High','Low','Close','Volume'])
                        df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)
                        df_new = df_new.set_index('ts').astype(float)
                        df_combined = pd.concat([cached_data[sym], df_new])
                        cached_data[sym] = (df_combined[
                            ~df_combined.index.duplicated(keep='last')
                        ].sort_index().tail(_keep))
                        if not _defer_heal:
                            cached_data[sym] = _live_heal_gaps(
                                exchange, sym, _fetch_tf_live, cached_data[sym], _tf_sec_local)
                    except Exception as e:
                        log.warning(f"فشل التحديث اللحظي لـ {sym}: {e}")
                if len(_need_fetch_syms) > 5:
                    log.info(f"[ParallelOHLCV] {_ohlcv_fetched}/{len(_need_fetch_syms)} "
                             f"fetched in {time.time()-_t_oh:.2f}s (workers={_oh_workers})")

            # ══ [STRIDED-4H] Determine active phase & phases needed by open positions ══
            if _strided_live:
                _active_phase = _strided_active_phase(cached_data)
                _phases_needed = [_active_phase]
                if loop_iter == 1:
                    _phases_needed = [0, 1, 2, 3]
                else:
                    for _p_op in open_pos_live.values():
                        _oph = int(_p_op.get('_phase', 0) or 0)
                        if _oph not in _phases_needed:
                            _phases_needed.append(_oph)
            else:
                _active_phase = 0
                _phases_needed = [0]

            _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
            _to_retrain = []
            _df_retrain_map = {}

            for _ph in _phases_needed:
                _tf_key = f"4h_p{_ph}" if _strided_live else cfg.timeframe
                for sym in top_syms:
                    if sym not in cached_data:
                        continue
                    _df_src = (
                        _resample_1h_to_strided_4h(cached_data[sym], _ph, is_live=True)
                        if _strided_live else cached_data[sym]
                    )
                    if _df_src is None or len(_df_src) < _min_bars:
                        continue
                    _lc_ts = _last_closed_bar_ts(_df_src, 14400 if _strided_live else _tf_sec_local)
                    if _ph == _active_phase:
                        _current_last_closed[sym] = _lc_ts
                    ad = _live_cache_get(sym, _tf_key, _lc_ts)
                    if ad is not None:
                        _LV_ASSETS_BY_PHASE[_ph][sym] = ad
                        if _ph == _active_phase:
                            assets[sym] = ad
                        continue
                    if _degenerate_get(sym, _tf_key, _lc_ts) or _degenerate_banned(sym):
                        continue
                    _to_retrain.append((sym, _ph, _tf_key, _lc_ts))
                    _df_retrain_map[(sym, _ph)] = _df_src

            # ══ [PHASE 2] Parallel retrain with KMeans model reuse ══
            if _to_retrain:
                _use_par = bool(getattr(CFG, 'LIVE_PARALLEL_RETRAIN', True))
                _cpu_n = os.cpu_count() or 4
                _max_w = max(
                    int(getattr(CFG, 'LIVE_PARALLEL_WORKERS', 4)),
                    min(12, _cpu_n),
                )
                _n_w = min(_max_w, len(_to_retrain)) if _use_par else 1
                _km_ttl = float(getattr(CFG, 'LIVE_KM_CACHE_HOURS', 12.0)) * 3600.0
                _now_km = time.time()
                _km_snap = {}
                for _s, _ph, _, _ in _to_retrain:
                    _ke = _LIVE_KM_CACHE.get((_s, _ph))
                    if _ke is not None and (_now_km - float(_ke.get('ts', 0.0))) < _km_ttl:
                        _km_snap[(_s, _ph)] = _ke.get('km')

                def _run_retrain_one(_sym, _df_s, _km_cached):
                    if _km_cached is not None:
                        _ad = process_asset(_sym, _df_s, km_ext=_km_cached, current_capital=cap_live)
                        if _ad is not None:
                            return _ad, True
                    _ad = process_asset(_sym, _df_s, current_capital=cap_live)
                    return _ad, False

                if _n_w > 1:
                    _t_rt = time.time()
                    def _do_retrain(_sym, _ph, _tf_k, _lc_ts):
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, _df_retrain_map[(_sym, _ph)], _km_snap.get((_sym, _ph))
                            )
                            return (_sym, _ph, _tf_k, _lc_ts, _ad, _used_c, None)
                        except Exception as _e:
                            return (_sym, _ph, _tf_k, _lc_ts, None, False, str(_e))

                    log.info(f"[ParallelRetrain] {len(_to_retrain)} jobs "
                             f"(phase={_active_phase}), {_n_w} workers (km_cached={len(_km_snap)})")
                    with ThreadPoolExecutor(max_workers=_n_w) as _ex:
                        _futs = [_ex.submit(_do_retrain, s, ph, tk, lc)
                                 for s, ph, tk, lc in _to_retrain]
                        for _f in as_completed(_futs):
                            _live_keepalive(exchange, open_pos_live, assets, cap_live, corr_cache)
                            try:
                                _sym, _ph, _tf_k, _lc_ts, _ad, _used_c, _err = _f.result()
                            except Exception as _e:
                                log.warning(f"[ParallelRetrain] future failed: {_e}")
                                continue
                            if _err:
                                log.warning(f"[ParallelRetrain] {_sym} p{_ph}: {_err}")
                                continue
                            if _ad is not None:
                                _live_cache_put(_sym, _tf_k, _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[(_sym, _ph)] = {
                                        'km': _ad.km, 'k': int(_ad.dynamic_k), 'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                _LV_ASSETS_BY_PHASE[_ph][_sym] = _ad
                                if _ph == _active_phase:
                                    assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, _tf_k, _lc_ts)
                    _el = time.time() - _t_rt
                    log.info(f"[ParallelRetrain] done in {_el:.1f}s")
                else:
                    for _sym, _ph, _tf_k, _lc_ts in _to_retrain:
                        _live_keepalive(exchange, open_pos_live, assets, cap_live, corr_cache)
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, _df_retrain_map[(_sym, _ph)], _km_snap.get((_sym, _ph))
                            )
                            if _ad is not None:
                                _live_cache_put(_sym, _tf_k, _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[(_sym, _ph)] = {
                                        'km': _ad.km, 'k': int(_ad.dynamic_k), 'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                _LV_ASSETS_BY_PHASE[_ph][_sym] = _ad
                                if _ph == _active_phase:
                                    assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, _tf_k, _lc_ts)
                        except Exception as _e:
                            log.warning(f"فشل retrain {_sym} p{_ph}: {_e}")"""

    src = replace_once(src, old_live_phase12, new_live_phase12, "live_strided_phase12")

    # Prune only non-strided stale keys (strided uses unique "4h_p{ph}" keys)
    src = replace_once(
        src,
        """            if _current_last_closed:
                _removed = _live_cache_prune_stale(_current_last_closed)""",
        """            if _current_last_closed and not _strided_live:
                _removed = _live_cache_prune_stale(_current_last_closed)""",
        "live_prune_guard_strided",
    )

    # Open position monitoring: look up position's own phase AssetData
    src = replace_once(
        src,
        "                ad = assets.get(sym)",
        """                _pos_ph_l = int(pos.get('_phase', 0) or 0)
                ad = (_LV_ASSETS_BY_PHASE.get(_pos_ph_l, {}).get(sym)
                      if _strided_live else assets.get(sym)) or assets.get(sym)""",
        "live_pos_monitor_phase_ad",
    )

    # Always-on OppTP & BEEsc-LV-Sig: check open position's own phase
    src = replace_once(
        src,
        """                try:
                    _opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )""",
        """                try:
                    _opp_sigs = []
                    _opp_phs = ({int(p.get('_phase', 0) or 0) for p in open_pos_live.values()}
                                if _strided_live else {0})
                    for _oph in _opp_phs:
                        _oa = _LV_ASSETS_BY_PHASE.get(_oph, {}) if _strided_live else assets
                        if _oa:
                            _opp_sigs.extend(deduplicate_signals(build_signals(_oa, mode=cfg.mode)))""",
        "live_opptp_per_phase",
    )

    src = replace_once(
        src,
        """                try:
                    _be_opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )""",
        """                try:
                    _be_opp_sigs = []
                    _be_phs = ({int(p.get('_phase', 0) or 0) for p in open_pos_live.values()}
                               if _strided_live else {0})
                    for _bph in _be_phs:
                        _ba = _LV_ASSETS_BY_PHASE.get(_bph, {}) if _strided_live else assets
                        if _ba:
                            _be_opp_sigs.extend(deduplicate_signals(build_signals(_ba, mode=cfg.mode)))""",
        "live_beesc_per_phase",
    )

    # Tag generated signals with _active_phase + distinct bar lock per phase
    src = replace_once(
        src,
        """                if _max_bar_ep > 0:
                    _latest_bar_key = f"__BAR__|{_max_bar_ep}" """,
        """                if _max_bar_ep > 0:
                    _latest_bar_key = (f"__BAR__|p{_active_phase}|{_max_bar_ep}"
                                       if _strided_live else f"__BAR__|{_max_bar_ep}")""",
        "live_bar_key_with_phase_space",
    ) if "f\"__BAR__|{_max_bar_ep}\" " in src else replace_once(
        src,
        """                if _max_bar_ep > 0:
                    _latest_bar_key = f"__BAR__|{_max_bar_ep}\"""",
        """                if _max_bar_ep > 0:
                    _latest_bar_key = (f"__BAR__|p{_active_phase}|{_max_bar_ep}"
                                       if _strided_live else f"__BAR__|{_max_bar_ep}")""",
        "live_bar_key_with_phase",
    )

    src = replace_once(
        src,
        """                _filter_reset_stats()
                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))""",
        """                _filter_reset_stats()
                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))
                for _sg_ph in sigs:
                    _sg_ph.phase = int(_active_phase)""",
        "live_tag_signals_phase",
    )

    # Live cross-phase cooldown
    src = replace_once(
        src,
        """                    # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
                    if CFG.REENTRY_COOLDOWN_ENABLED:
                        _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
                        _tf_sec_cd = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _cd_secs = CFG.REENTRY_COOLDOWN_BARS * _tf_sec_cd
                        _elapsed = time.time() - _last_t
                        if _elapsed < _cd_secs:""",
        """                    # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
                    if CFG.REENTRY_COOLDOWN_ENABLED:
                        _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
                        _tf_sec_cd = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        if _strided_live and float(getattr(CFG, 'STRIDED_4H_COOLDOWN_HOURS', 0.0) or 0.0) > 0.0:
                            _cd_secs = float(CFG.STRIDED_4H_COOLDOWN_HOURS) * 3600.0
                        else:
                            _cd_secs = CFG.REENTRY_COOLDOWN_BARS * _tf_sec_cd
                        _elapsed = time.time() - _last_t
                        if _elapsed < _cd_secs:""",
        "live_cross_phase_cooldown",
    )

    # ── 9. main(): CLI flags & cache sizing ──
    src = replace_once(
        src,
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    args = p.parse_args()""",
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    p.add_argument("--no-strided-4h", action="store_true",
                   help="[Strided-4H] Disable 4-phase 4h streams (use standard 4h)")
    p.add_argument("--strided-cooldown-hours", type=float, default=None,
                   help="[Strided-4H] Cross-phase re-entry cooldown in hours (default 4.0)")
    args = p.parse_args()""",
        "main_cli_strided",
    )

    src = replace_once(
        src,
        """    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)
    log.info(f"[Parity] strict={CFG.PARITY_STRICT_BACKTEST} "
             f"entry_exec={'marketable' if CFG.LIVE_ENTRY_MARKETABLE else 'maker'} "
             f"single_pass_bar={CFG.LIVE_SINGLE_PASS_PER_BAR}")""",
        """    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)
    if getattr(args, "no_strided_4h", False):
        CFG.STRIDED_4H_ENABLED = False
        log.info("[Strided-4H] DISABLED via --no-strided-4h")
    if getattr(args, "strided_cooldown_hours", None) is not None:
        CFG.STRIDED_4H_COOLDOWN_HOURS = float(args.strided_cooldown_hours)
    if CFG.STRIDED_4H_ENABLED and CFG.timeframe == "4h":
        _need_cache = max(200, int(CFG.n_assets * 5))
        if CFG.LIVE_ASSET_CACHE_MAX < _need_cache:
            CFG.LIVE_ASSET_CACHE_MAX = _need_cache
        log.info(
            f"[Strided-4H] ENABLED | 4 phases (00/01/02/03 UTC) on 1h data | "
            f"cooldown={CFG.STRIDED_4H_COOLDOWN_HOURS:.1f}h | "
            f"live_cache_max={CFG.LIVE_ASSET_CACHE_MAX}"
        )
    log.info(f"[Parity] strict={CFG.PARITY_STRICT_BACKTEST} "
             f"entry_exec={'marketable' if CFG.LIVE_ENTRY_MARKETABLE else 'maker'} "
             f"single_pass_bar={CFG.LIVE_SINGLE_PASS_PER_BAR}")""",
        "main_wire_strided",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Patch v3 with 4-Phase Strided 4h Streams"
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
        b = os.path.basename(args.target) + ".bak_before_strided_"
        baks = sorted(f for f in os.listdir(d) if f.startswith(b))
        if not baks:
            print("ERROR: No Strided-4H backup found.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(d, baks[-1])
        shutil.copy2(latest, args.target)
        print(f"Restored {args.target} from {latest}")
        return

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_strided_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Strided-4H anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_before_strided_{ts}"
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
