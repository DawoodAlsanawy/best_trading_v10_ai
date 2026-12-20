#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Standalone A/B Benchmark: Main-Bar (4h) Apex vs Rolling-Virtual-4h Sub-Bar Apex
================================================================================
Does NOT modify the main bot file or write to live/backtest trade logs.

Compares on the exact same assets, signals, fees, slippage, and 5m SL/TP grid:
  1) Apex OFF
  2) Main-Bar Apex (4h close, current behavior)
  3) Sub-Bar Rolling Virtual 4h Apex (at --apex-every-min 15/30/5) across
     multiple APEX_KAPPA_PNL / min_R thresholds.
"""

import argparse
import copy
import importlib.util
import os
import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


DEFAULT_BOT_FILE = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py"


def load_bot_module(path: str):
    if not os.path.exists(path):
        raise FileNotFoundError(f"Bot file not found: {path}")
    spec = importlib.util.spec_from_file_location("qtt_bot_ref", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_bot_ref"] = mod
    spec.loader.exec_module(mod)
    return mod


def apply_cli_to_cfg(mod, args) -> None:
    cfg = mod.CFG
    cfg.mode = "backtest"
    cfg.INITIAL_CAPITAL = float(args.capital)
    cfg.n_assets = int(args.nassets)
    cfg.MAX_CONCURRENT_ASSETS = int(args.maxcon)
    cfg.PORTFOLIO_HEAT_MAX = float(args.heat_max)
    cfg.timeframe = str(args.timeframe)
    cfg.MAX_HOLD_BARS = int(args.max_hold)
    cfg.SL_WIDEN_MULT = float(args.sl_widen_mult)
    cfg.PARTIAL_TP_R = float(args.partial_tp_r)
    cfg.TP_MULT = float(args.tp_mult)
    cfg.PO_MAX_WAIT_S = int(args.po_wait_s)
    cfg.LIVE_ENTRY_MARKETABLE = (args.entry_exec == "marketable")
    cfg.PARALLEL_PROCESSING = (not args.no_parallel)
    cfg.PARALLEL_WORKERS = int(args.workers)

    if args.no_dynamic_trail:
        cfg.TRAIL_DYNAMIC = False
    if args.no_trailing:
        cfg.TRAIL_ENABLED = False
    if args.no_partial:
        cfg.PARTIAL_TP_ENABLED = False
    if args.be_escape:
        cfg.BREAKEVEN_ESCAPE_ENABLED = True
        cfg.BREAKEVEN_ESCAPE_PRICE_MOVE_R = float(args.be_escape_move_r)
        cfg.BREAKEVEN_ESCAPE_MIN_PROFIT_R = float(args.be_escape_min_profit_r)
        if args.no_be_escape_ema:
            cfg.BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP = False
    if args.enable_sell:
        cfg.GAUGE_DISABLE_SELL = False
        cfg.SELL_ENABLED = True
        sgp = float(args.sell_gauge_pct)
        cfg.SELL_GAUGE_PCT = (sgp / 100.0) if (1.0 < sgp <= 100.0) else sgp
    if args.rule_filter:
        cfg.RULE_FILTER_ENABLED = True
    if args.end_date:
        cfg.BACKTEST_END_DATE = str(args.end_date)

    # Timeframe scale & window scaling (identical to main())
    try:
        import ccxt
        probe = ccxt.binance()
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(probe, cfg.timeframe)
    except Exception:
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(None, cfg.timeframe)

    tf_h = max(float(cfg.TF_HOURS), 1e-6)
    n_min = int(np.ceil(float(getattr(cfg, "N_HOURS", 24.0)) / tf_h))
    w_min = int(np.ceil(float(getattr(cfg, "W_HOURS", 20.0)) / tf_h))
    l_min = int(np.ceil(float(getattr(cfg, "L_HOURS", 10.0)) / tf_h))
    cfg.N = max(cfg.N, n_min)
    cfg.W = max(cfg.W, w_min)
    cfg.L = max(cfg.L, l_min)
    cfg.ADV_BARS = max(1, int(round(float(getattr(cfg, "ADV_HOURS", 24.0)) / tf_h)))

    hd, _, _, _, _ = mod._resolve_data_params(
        cfg, "backtest", cfg.TF_HOURS, user_history_days=int(args.history_days)
    )
    cfg.history_days = int(hd)


def build_rolling_virtual_phases(
    mod,
    ad,
    sub_df: pd.DataFrame,
    phases: List[int],
) -> Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Build Rolling Virtual Main-TF (e.g. 4h) thermodynamic arrays at each
    sub-bar phase p in `phases` (0 <= p < sub_per_main).

    At phase p, index k corresponds to timestamp:
        ad.timestamps[k] + (p + 1) * sub_sec  (end of sub-bar p)
    using:
      - close_p[k]: sub-bar close at phase p
      - vol_p[k]  : rolling sum of the preceding `sub_per_main` sub-bar volumes
                    (true 4h-equivalent volume!)
      - ad.km     : frozen KMeans model trained on canonical 4h training data
                    (zero re-fit, zero lookahead)
    Returns {p: (E_therm_p, dF_p, geo_accel_p)}
    """
    out: Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    if sub_df is None or len(sub_df) == 0 or ad.sub_per_main < 2:
        return out

    M = int(ad.sub_per_main)
    tf_sec = int(mod.CFG.TF_SECONDS)
    sub_sec = max(1, tf_sec // M)
    n_main = len(ad.closes)
    N = int(mod.CFG.N)
    W = int(mod.CFG.W)

    # Regular sub-bar grid aligned to ad.timestamps[0] .. ad.timestamps[-1] + (M-1)*sub_sec
    t0 = ad.timestamps[0]
    t_end = ad.timestamps[-1] + pd.Timedelta(seconds=(M - 1) * sub_sec)
    freq_str = f"{sub_sec}s"
    grid_idx = pd.date_range(t0, t_end, freq=freq_str, tz="UTC")

    s_idx = sub_df.index
    if s_idx.tz is None:
        s_idx = s_idx.tz_localize("UTC")
    else:
        s_idx = s_idx.tz_convert("UTC")

    s_clean = pd.DataFrame(
        {
            "Close": sub_df["Close"].astype(float).values,
            "Volume": sub_df["Volume"].astype(float).values,
        },
        index=s_idx,
    )
    s_clean = s_clean[~s_clean.index.duplicated(keep="last")].sort_index()

    reidx = s_clean.reindex(grid_idx)
    grid_close = reidx["Close"].ffill().bfill().values.astype(np.float64)
    grid_vol_1sub = reidx["Volume"].fillna(0.0).values.astype(np.float64)
    # Rolling 4h-equivalent volume across M sub-bars
    grid_roll_vol = (
        pd.Series(grid_vol_1sub).rolling(M, min_periods=1).sum().values.astype(np.float64)
    )

    # Base grid positions corresponding to ad.timestamps[0..n_main-1]
    grid_ns = grid_idx.as_unit("ns").asi8 if hasattr(grid_idx, "as_unit") else grid_idx.asi8
    main_ns = (
        ad.timestamps.as_unit("ns").asi8
        if hasattr(ad.timestamps, "as_unit")
        else ad.timestamps.asi8
    )
    base_pos = np.searchsorted(grid_ns, main_ns, side="left")
    max_pos = len(grid_close) - 1

    for p in phases:
        pos_p = np.clip(base_pos + int(p), 0, max_pos)
        close_p = np.maximum(grid_close[pos_p], 1e-12)
        vol_p = np.maximum(grid_roll_vol[pos_p], 0.0)

        X_p = mod.compute_features(close_p, vol_p, N)
        n_feat = len(X_p)
        if n_feat < W + 10:
            continue

        sym_q_p = mod.assign(X_p, ad.km)
        H_p = mod.entropy_series(sym_q_p, k=ad.dynamic_k)
        dH_p = np.diff(H_p, prepend=H_p[0])

        lr_p = np.diff(np.log(close_p))
        E_therm_p = np.zeros(n_feat, dtype=np.float64)
        for i in range(n_feat):
            ci = ad.feat_start + i
            if ci >= N:
                w = lr_p[ci - N : ci]
                E_therm_p[i] = float(np.std(w, ddof=1)) if len(w) >= 2 else 0.0

        F_p = E_therm_p - H_p
        dF_p = np.diff(F_p, prepend=F_p[0])
        gauge_p, _ = mod.compute_gauge_force_and_gap(sym_q_p, ad.dynamic_k, W)
        fric_p = mod.compute_entropy_friction(H_p, ad.dynamic_k)
        geo_p = (
            -dF_p
            + mod.CFG.LORENTZ_CHARGE_Q * gauge_p * dH_p
            - fric_p * dH_p
        ).astype(np.float64)

        out[int(p)] = (E_therm_p, dF_p, geo_p)

    return out


def check_apex_from_arrays(
    mod,
    pos_action: str,
    entry_price: float,
    current_price: float,
    sl_dist_init: float,
    E_therm_arr: np.ndarray,
    dF_arr: np.ndarray,
    geo_arr: np.ndarray,
    fi: int,
    kappa_pnl: float,
    min_r: float = 0.0,
) -> Tuple[bool, str]:
    if fi < 3 or fi >= len(E_therm_arr):
        return False, ""

    sigma = float(E_therm_arr[fi])
    if not np.isfinite(sigma) or sigma <= 1e-6:
        sigma = 0.01

    kappa_e = float(getattr(mod.CFG, "APEX_KAPPA_ENERGY", 0.5))
    kappa_a = float(getattr(mod.CFG, "APEX_KAPPA_ACCEL", 0.3))
    min_pnl = kappa_pnl * sigma
    energy_thr = kappa_e * sigma
    accel_thr = kappa_a * sigma

    pnl = (
        (current_price - entry_price) / entry_price
        if pos_action == "BUY"
        else (entry_price - current_price) / entry_price
    )
    if pnl < min_pnl:
        return False, ""

    if min_r > 0.0 and sl_dist_init > 0.0 and entry_price > 0.0:
        sl_frac0 = sl_dist_init / entry_price
        if sl_frac0 > 0 and (pnl / sl_frac0) < min_r:
            return False, ""

    sum_dF = float(np.sum(dF_arr[fi - 2 : fi + 1]))
    accel_mean = float(np.mean(geo_arr[fi - 2 : fi + 1]))

    if sum_dF <= energy_thr:
        return False, ""

    if pos_action == "BUY" and accel_mean < accel_thr:
        return True, "Apex: Action Integral Exhaustion"
    if pos_action == "SELL" and accel_mean > -accel_thr:
        return True, "Apex: Action Integral Exhaustion"
    return False, ""


def simulate_variant(
    mod,
    signals_in,
    assets,
    corr_matrix,
    fill_map,
    phase_map: Dict[str, Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray]]],
    apex_mode: str,
    kappa_pnl: float,
    min_r: float = 0.0,
):
    """
    Isolated portfolio simulation identical to mod.simulate_portfolio(),
    parameterized by:
      apex_mode: 'off' | 'main' | 'subbar'
      kappa_pnl: min pnl threshold in sigma_bar units
      min_r    : optional extra min pnl threshold in R units
    """
    signals = copy.deepcopy(signals_in)
    cfg = mod.CFG
    capital = cfg.INITIAL_CAPITAL
    peak_cap = capital
    equity = [capital]
    trades_out = []
    open_pos = {}
    last_exit_ci = {}

    opp_by_sym_ci = defaultdict(list)
    for _s in signals:
        opp_by_sym_ci[(_s.symbol, int(_s.close_idx))].append(_s)

    def _close(pos, ad, exit_px, exit_rsn, exit_ci):
        nonlocal capital, peak_cap
        sig = pos.signal
        exit_act = "SELL" if sig.action == "BUY" else "BUY"
        adv_here = ad.adv_usd[min(exit_ci, len(ad.adv_usd) - 1)]
        is_taker = mod._exit_is_taker(exit_rsn)
        exit_eff = mod.apply_slippage(
            exit_px, pos.pos_size, adv_here, exit_act, "backtest", is_taker=is_taker
        )
        slip_x = abs(exit_eff - exit_px) * pos.pos_size

        if sig.action == "BUY":
            gross = (exit_eff - pos.entry_px) * pos.pos_size
        else:
            gross = (pos.entry_px - exit_eff) * pos.pos_size

        entry_fee_r = cfg.TAKER_FEE if getattr(pos, "entry_is_taker", False) else cfg.MAKER_FEE
        exit_fee_r = cfg.TAKER_FEE if is_taker else cfg.MAKER_FEE
        fee = pos.pos_size * pos.entry_px * entry_fee_r + pos.pos_size * exit_eff * exit_fee_r

        hold_bars = exit_ci - pos.entry_ci
        funding_payments = max(0, hold_bars) // cfg.FUNDING_INTERVAL_BARS
        funding_cost = pos.pos_size * pos.entry_px * cfg.FUNDING_RATE_COST * funding_payments

        partial = float(getattr(pos, "partial_pnl", 0.0))
        net = gross - fee - funding_cost + partial
        cap0 = pos.entry_cap
        capital = max(capital + (net - partial), 0.0)
        peak_cap = max(peak_cap, capital)
        equity.append(capital)

        lr = float(np.log((cap0 + net) / cap0)) if cap0 > 0 else 0.0
        lw = (pos.pos_size * pos.entry_px) > (adv_here * 24 * cfg.MAX_ADV_FRACTION)

        trades_out.append(
            mod.Trade(
                symbol=sig.symbol,
                action=sig.action,
                entry_price=pos.entry_px,
                exit_price=exit_eff,
                pos_size=pos.pos_size,
                gross_pnl=gross,
                fee=fee + slip_x,
                net_pnl=net,
                capital_after=capital,
                log_return=lr,
                entry_time=sig.timestamp,
                exit_reason=exit_rsn,
                score=sig.score,
                lam=sig.lam,
                liq_warn=lw,
                slippage_paid=pos.slip_paid + slip_x,
                entry_optimized=pos.opt_entry,
                tri_at_entry=pos.tri_entry,
                dynamic_risk_used=sig.dynamic_risk,
                T_info_at_entry=sig.T_info_val,
                mfe_frac=pos.mfe_frac,
            )
        )

    def _partial_tp(pos, px, ci):
        nonlocal capital, peak_cap
        sig = pos.signal
        pct = float(getattr(cfg, "PARTIAL_TP_PCT", 0.5))
        close_qty = pos.pos_size * pct
        if close_qty <= 0:
            return
        ad_p = assets.get(sig.symbol)
        adv_here = (
            float(ad_p.adv_usd[min(ci, len(ad_p.adv_usd) - 1)])
            if ad_p is not None and len(ad_p.adv_usd) > 0
            else 1e8
        )
        exit_act_p = "SELL" if sig.action == "BUY" else "BUY"
        px_p = mod.apply_slippage(px, close_qty, adv_here, exit_act_p, "backtest", is_taker=True)
        gross = (px_p - pos.entry_px) * close_qty if sig.action == "BUY" else (pos.entry_px - px_p) * close_qty
        entry_fr = cfg.TAKER_FEE if getattr(pos, "entry_is_taker", False) else cfg.MAKER_FEE
        fee = close_qty * pos.entry_px * entry_fr + close_qty * px_p * cfg.TAKER_FEE
        net = gross - fee
        capital += net
        peak_cap = max(peak_cap, capital)
        equity.append(capital)
        pos.partial_pnl = pos.partial_pnl + net
        pos.pos_size -= close_qty

    def _advance_var(pos, ad, to_ci):
        sig = pos.signal
        trail_sl = pos.trail_sl
        start = pos.current_ci + 1
        end = min(to_ci, len(ad.closes) - 1)
        if start > end:
            return 0.0, "", -1

        pen_frac = cfg.FILL_PENETRATION_BPS * 1e-4 if cfg.FILL_APPLY_TO_EXITS else 0.0
        use_sub = ad.sub_highs is not None and ad.sub_lows is not None and ad.sub_per_main >= 2
        sym_phases = phase_map.get(sig.symbol, {})

        def _check_sl_tp(high, low):
            if sig.action == "BUY":
                sl_hit = low <= trail_sl * (1.0 - pen_frac)
                tp_hit = high >= sig.tp1 * (1.0 + pen_frac)
            else:
                sl_hit = high >= trail_sl * (1.0 + pen_frac)
                tp_hit = low <= sig.tp1 * (1.0 - pen_frac)
            if sl_hit and tp_hit:
                return "SL", trail_sl
            if sl_hit:
                return "SL", trail_sl
            if tp_hit:
                return "TP", sig.tp1
            return None, 0.0

        for cidx in range(start, end + 1):
            p = ad.closes[cidx]
            fi = cidx - ad.feat_start

            if use_sub:
                j_start = int(pos.entry_sub_idx) + 1 if cidx == pos.entry_ci else 0
                j_end = ad.sub_per_main
                for j in range(j_start, j_end):
                    s_high = ad.sub_highs[cidx, j]
                    s_low = ad.sub_lows[cidx, j]
                    if not np.isfinite(s_high) or not np.isfinite(s_low):
                        continue

                    mfe_cand = (
                        (s_high - pos.entry_px) / pos.entry_px
                        if sig.action == "BUY"
                        else (pos.entry_px - s_low) / pos.entry_px
                    )
                    if mfe_cand > pos.mfe_frac:
                        pos.mfe_frac = mfe_cand

                    if not getattr(cfg, "TRAIL_ENABLED", True) and getattr(cfg, "BREAKEVEN_ENABLED", True):
                        sl_f0 = pos.sl_dist_initial / pos.entry_px if pos.entry_px > 0 and pos.sl_dist_initial > 0 else 0.01
                        if pos.mfe_frac >= sl_f0 * float(getattr(cfg, "BREAKEVEN_AT_R", 1.0)):
                            if sig.action == "BUY" and pos.entry_px > trail_sl:
                                trail_sl = pos.entry_px
                            elif sig.action == "SELL" and pos.entry_px < trail_sl:
                                trail_sl = pos.entry_px

                    _td = pos.trail_dist_frac if pos.trail_dist_frac > 0 else cfg.TRAIL_DISTANCE
                    _sl_f0 = pos.sl_dist_initial / pos.entry_px if pos.entry_px > 0 and pos.sl_dist_initial > 0 else 0.01
                    _ta_eff = _sl_f0 * float(getattr(cfg, "TRAIL_ACTIVATE_AT_R", 1.5))
                    if cfg.TRAIL_ENABLED and pos.mfe_frac >= _ta_eff:
                        if sig.action == "BUY":
                            peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                            if s_high > peak:
                                peak = s_high
                                pos.peak_price = peak
                            new_sl = peak * (1.0 - _td)
                            if new_sl > trail_sl * (1.0 + cfg.TRAIL_MIN_STEP):
                                trail_sl = new_sl
                        else:
                            peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                            if s_low < peak or peak == 0:
                                peak = s_low
                                pos.peak_price = peak
                            new_sl = peak * (1.0 + _td)
                            if new_sl < trail_sl * (1.0 - cfg.TRAIL_MIN_STEP):
                                trail_sl = new_sl

                    if (
                        getattr(cfg, "PARTIAL_TP_ENABLED", False)
                        and not getattr(pos, "partial_taken", False)
                        and pos.sl_dist_initial > 0
                    ):
                        _ptr = float(getattr(cfg, "PARTIAL_TP_R", 1.5))
                        if sig.action == "BUY":
                            _trig = pos.entry_px + pos.sl_dist_initial * _ptr
                            if s_high >= _trig:
                                pos.partial_taken = True
                                _partial_tp(pos, _trig, cidx)
                        else:
                            _trig = pos.entry_px - pos.sl_dist_initial * _ptr
                            if s_low <= _trig:
                                pos.partial_taken = True
                                _partial_tp(pos, _trig, cidx)

                    res, px = _check_sl_tp(s_high, s_low)
                    if res == "SL":
                        pos.trail_sl = trail_sl
                        pos.current_ci = cidx
                        return px, "Emergency SL", cidx
                    if res == "TP":
                        pos.trail_sl = trail_sl
                        pos.current_ci = cidx
                        return px, ("BEEsc-breakeven" if getattr(pos, "_be_esc_done", False) else "Hard TP"), cidx

                    # ═══ Sub-Bar Rolling Virtual 4h Apex ═══
                    if apex_mode == "subbar" and j in sym_phases and ad.sub_closes is not None:
                        s_close = ad.sub_closes[cidx, j]
                        if np.isfinite(s_close) and s_close > 0:
                            eth_p, df_p, geo_p = sym_phases[j]
                            is_ax, ax_rsn = check_apex_from_arrays(
                                mod,
                                sig.action,
                                pos.entry_px,
                                float(s_close),
                                pos.sl_dist_initial,
                                eth_p,
                                df_p,
                                geo_p,
                                fi,
                                kappa_pnl=kappa_pnl,
                                min_r=min_r,
                            )
                            if is_ax:
                                pos.trail_sl = trail_sl
                                pos.current_ci = cidx
                                return float(s_close), ax_rsn, cidx

            if cidx <= pos.entry_ci:
                continue

            # BEEsc (closed bar)
            if (
                getattr(cfg, "BREAKEVEN_ESCAPE_ENABLED", False)
                and not getattr(pos, "_be_esc_done", False)
                and pos.sl_dist_initial > 0
            ):
                sig_opp_here = None
                if getattr(cfg, "BREAKEVEN_ESCAPE_SIGNAL_ENABLED", True):
                    for c_opp in opp_by_sym_ci.get((sig.symbol, cidx), []):
                        if c_opp.action != sig.action:
                            sig_opp_here = c_opp
                            break
                be_trig, _ = mod._should_breakeven_escape(
                    ad, cidx, float(p), sig.action, pos.entry_px, pos.sl_dist_initial,
                    sig_opp=sig_opp_here, pos=pos,
                )
                if be_trig:
                    tp_new_be = mod._apply_breakeven_escape(
                        sig.action, pos.entry_px, pos.sl_dist_initial, float(sig.tp1),
                        bool(getattr(pos, "partial_taken", False)),
                    )
                    if tp_new_be is not None:
                        pos._be_orig_tp1 = float(sig.tp1)
                        sig.tp1 = tp_new_be
                        pos._be_esc_done = True

            # Main-bar Apex (canonical behavior)
            if apex_mode == "main":
                is_ax, ax_rsn = check_apex_from_arrays(
                    mod, sig.action, pos.entry_px, float(p), pos.sl_dist_initial,
                    ad.E_therm, ad.dF, ad.geodesic_accel, fi,
                    kappa_pnl=kappa_pnl, min_r=min_r,
                )
                if is_ax:
                    pos.trail_sl = trail_sl
                    pos.current_ci = cidx
                    return float(p), ax_rsn, cidx

            # Topo-Div
            if 0 < fi < len(ad.V) and cidx > 0:
                div_t = (ad.V[fi] - ad.V[fi - 1]) / (ad.V[fi - 1] + 1e-12)
                if div_t > cfg.TOPO_DIV_THRESHOLD and ad.dH[fi] > 0:
                    pos.trail_sl = trail_sl
                    pos.current_ci = cidx
                    return float(p), f"Topo-Div({div_t:.3f})", cidx

            # MaxHold
            if cidx - pos.entry_ci > mod.effective_bars(cfg.MAX_HOLD_BARS):
                pos.trail_sl = trail_sl
                pos.current_ci = cidx
                return float(p), "MaxHold", cidx

        pos.trail_sl = trail_sl
        pos.current_ci = max(end, pos.current_ci)
        return 0.0, "", -1

    for sig_i, sig in enumerate(signals):
        if capital <= cfg.CAPITAL_FLOOR + 0.1:
            break

        to_close = []
        for sym, pos in open_pos.items():
            ad = assets[sym]
            toci = mod._ts_to_ci(ad, sig.timestamp)
            ep, er, ec = _advance_var(pos, ad, toci)
            if ep > 0:
                _close(pos, ad, ep, er, ec)
                to_close.append(sym)
                last_exit_ci[sym] = int(ec)
        for sym in to_close:
            del open_pos[sym]

        sym = sig.symbol
        if sym in open_pos or capital <= 0:
            continue
        if cfg.REENTRY_COOLDOWN_ENABLED:
            if (sig.close_idx - last_exit_ci.get(sym, -10**9)) < cfg.REENTRY_COOLDOWN_BARS:
                continue

        drawdown = (peak_cap - capital) / (peak_cap + 1e-12)
        dd_mult = mod._get_risk_multiplier(drawdown)
        if len(open_pos) >= cfg.MAX_CONCURRENT_ASSETS:
            continue
        if any(abs(corr_matrix.get((sym, s), 0.0)) > cfg.CORRELATION_THRESHOLD for s in open_pos):
            continue

        ad = assets[sym]
        fill_info = fill_map.get(sig_i)
        if fill_info is None:
            continue
        opt_ci = int(fill_info[1])
        opt_px = float(fill_info[2])
        if fill_info[0] == "S2":
            sig.sl = float(fill_info[3])
            sig.tp1 = float(fill_info[4])

        is_mkt_entry = bool(
            getattr(cfg, "PARITY_STRICT_BACKTEST", True)
            and getattr(cfg, "LIVE_ENTRY_MARKETABLE", True)
            and not getattr(cfg, "REVERSAL_CONFIRM_ENABLED", False)
            and not getattr(cfg, "CONFIRM_ENTRY_ENABLED", False)
        )
        opt_sub_idx = -1 if is_mkt_entry else 0

        design_sl_dist = abs(sig.price - sig.sl)
        design_tp_dist = abs(sig.tp1 - sig.price)
        if design_sl_dist <= 1e-12:
            continue
        max_sl_frac = float(getattr(cfg, "MAX_SL_FRAC", 0.015)) * float(getattr(cfg, "SL_WIDEN_MULT", 1.0))
        if design_sl_dist > opt_px * max_sl_frac:
            rr = design_tp_dist / max(design_sl_dist, 1e-12)
            design_sl_dist = opt_px * max_sl_frac
            design_tp_dist = design_sl_dist * rr

        if sig.action == "BUY":
            sig.sl = opt_px - design_sl_dist
            sig.tp1 = opt_px + design_tp_dist
        else:
            sig.sl = opt_px + design_sl_dist
            sig.tp1 = opt_px - design_tp_dist

        sl_h = sig.sl
        delta = abs(opt_px - sl_h)
        if delta < 1e-8:
            continue

        free_ratio = max(0.0, (capital - cfg.CAPITAL_FLOOR) / capital)
        power_law_scale = np.sqrt(free_ratio)
        risk_frac = mod.compute_portfolio_risk_frac(sig, capital, open_pos, cfg)
        if risk_frac <= 0.0:
            continue
        risk_frac *= dd_mult * power_law_scale
        risk_frac = float(
            np.clip(
                risk_frac,
                cfg.MIN_RISK_PER_TRADE if cfg.BUDGET_ENABLED else cfg.MIN_RISK,
                cfg.MAX_RISK_PER_TRADE if cfg.BUDGET_ENABLED else cfg.MAX_RISK,
            )
        )

        equity_base = max(capital - cfg.CAPITAL_FLOOR, 0.0)
        risk_amt = equity_base * risk_frac
        qty = risk_amt / delta

        dyn_lev = mod.compute_adaptive_leverage(
            symbol=sym, sig=sig, open_pos_live=open_pos,
            capital=capital, peak_capital=peak_cap,
            corr_cache=corr_matrix, exchange=None, cfg=cfg,
        )
        if getattr(cfg, "SIMULATE_LIVE_FAITHFULLY", True) and getattr(cfg, "LIQ_ENABLED", True):
            mmr = float(cfg.LIQ_FALLBACK_MMR)
            lev_liq = mod.compute_max_leverage_by_liq(
                sl_frac_max=delta / max(opt_px, 1e-12),
                mmr=mmr, safety_mult=float(cfg.LIQ_SAFETY_MULT), symbol=sym,
            )
            dyn_lev = max(int(cfg.LEVERAGE_MIN), min(dyn_lev, lev_liq))
            liq_px = mod.compute_liquidation_price(opt_px, sig.action, dyn_lev, mmr)
            if abs(opt_px - liq_px) <= 1e-12 or delta * float(cfg.LIQ_SAFETY_MULT) > abs(opt_px - liq_px):
                continue

        max_notional = capital * dyn_lev
        qty = mod.cap_notional(min(qty, max_notional / opt_px), opt_px)
        if qty * opt_px < cfg.MIN_NOTIONAL:
            if getattr(cfg, "LIVE_RECOVERY_FLOOR_ENABLED", True) and max_notional >= cfg.MIN_NOTIONAL * 1.02:
                rec_q = (cfg.MIN_NOTIONAL * 1.02) / opt_px
                if rec_q * delta <= equity_base * float(getattr(cfg, "LIVE_RECOVERY_MAX_RISK_FRAC", 0.08)):
                    qty = rec_q
                    risk_frac = (rec_q * delta) / max(equity_base, 1e-9)
                else:
                    continue
            else:
                continue

        sig.dynamic_risk = float(risk_frac)
        eff_px = mod.apply_slippage(opt_px, qty, sig.adv_usd, sig.action, "backtest", is_taker=is_mkt_entry)
        slip_paid = abs(eff_px - opt_px) * qty
        sl_h = eff_px - design_sl_dist if sig.action == "BUY" else eff_px + design_sl_dist
        delta = abs(eff_px - sl_h)
        if delta < 1e-8:
            continue
        qty = mod.cap_notional(min(risk_amt / delta, max_notional / eff_px), eff_px)
        if qty * eff_px < cfg.MIN_NOTIONAL:
            continue

        entry_fi = max(0, min(opt_ci - ad.feat_start, len(ad.E_therm) - 1))
        trail_d, trail_a = mod.compute_trail_params(ad, entry_fi)
        has_sub_bt = ad.sub_highs is not None and ad.sub_lows is not None and ad.sub_per_main >= 2

        open_pos[sym] = mod.OpenPosition(
            symbol=sym,
            signal=sig,
            entry_px=eff_px,
            pos_size=qty,
            trail_sl=sl_h,
            entry_cap=capital,
            entry_ci=opt_ci,
            current_ci=(opt_ci - 1 if has_sub_bt else opt_ci),
            slip_paid=slip_paid,
            opt_entry=False,
            tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
            entry_is_taker=is_mkt_entry,
        )

    for sym, pos in list(open_pos.items()):
        ad = assets[sym]
        _advance_var(pos, ad, len(ad.closes) - 1)
        _close(pos, ad, ad.closes[-1], "EndOfData", len(ad.closes) - 1)

    m = mod.compute_metrics(trades_out, equity, cfg.INITIAL_CAPITAL)
    return trades_out, equity, m


def main() -> None:
    p = argparse.ArgumentParser(description="Sub-Bar Rolling-4h Apex A/B Benchmark")
    p.add_argument("--bot-file", default=DEFAULT_BOT_FILE)
    p.add_argument("--nassets", type=int, default=100)
    p.add_argument("--timeframe", default="4h")
    p.add_argument("--history-days", type=int, default=730)
    p.add_argument("--end-date", type=str, default=None)
    p.add_argument("--capital", type=float, default=20.0)
    p.add_argument("--maxcon", type=int, default=8)
    p.add_argument("--heat-max", type=float, default=0.20)
    p.add_argument("--sl-widen-mult", type=float, default=1.3)
    p.add_argument("--partial-tp-r", type=float, default=3.0)
    p.add_argument("--tp-mult", type=float, default=7.0)
    p.add_argument("--max-hold", type=int, default=200)
    p.add_argument("--po-wait-s", type=int, default=14000)
    p.add_argument("--entry-exec", choices=["marketable", "maker"], default="marketable")
    p.add_argument("--enable-sell", action="store_true")
    p.add_argument("--sell-gauge-pct", type=float, default=0.0)
    p.add_argument("--be-escape", action="store_true")
    p.add_argument("--no-be-escape-ema", action="store_true")
    p.add_argument("--be-escape-move-r", type=float, default=0.3)
    p.add_argument("--be-escape-min-profit-r", type=float, default=0.0)
    p.add_argument("--no-dynamic-trail", action="store_true")
    p.add_argument("--no-trailing", action="store_true")
    p.add_argument("--no-partial", action="store_true")
    p.add_argument("--rule-filter", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-parallel", action="store_true")
    p.add_argument(
        "--apex-every-min",
        type=int,
        default=15,
        help="Evaluate Sub-Bar Apex every N minutes (must divide 5m/sub_tf; default 15)",
    )
    args = p.parse_args()

    mod = load_bot_module(args.bot_file)
    apply_cli_to_cfg(mod, args)
    mod._warmup_numba_kernels()

    import ccxt
    exchange = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "future"}})

    print(f"[1/4] Scanning top {mod.CFG.n_assets} assets & loading {mod.CFG.timeframe} + sub-bars...")
    syms = mod.scan_top_assets(exchange, mod.CFG.n_assets)
    raw, raw_sub = mod.fetch_all_with_subbars(
        syms, exchange, mod.CFG.timeframe, mod.CFG.history_days, workers=5
    )
    if not raw or not raw_sub:
        print("ERROR: Missing main or sub-bar data.")
        return

    try:
        mod.prefetch_all_leverage_tiers(exchange, list(raw.keys()))
    except Exception:
        pass

    print(f"[2/4] Processing {len(raw)} assets (with disk cache where valid)...")
    assets = {}
    for sym, df in raw.items():
        ad = mod._load_asset_cache(sym, mod.CFG.timeframe, df, mod.CFG)
        if ad is None:
            ad = mod.process_asset(
                sym, df, current_capital=mod.CFG.INITIAL_CAPITAL, sub_df=raw_sub.get(sym)
            )
            if ad is not None:
                mod._save_asset_cache(sym, mod.CFG.timeframe, df, ad, mod.CFG)
        if ad is not None:
            assets[sym] = ad

    corr_matrix = mod.precompute_correlations(assets)
    mod._filter_reset_stats()
    sigs = mod.deduplicate_signals(mod.build_signals(assets))
    if mod.CFG.RULE_FILTER_ENABLED:
        mod.compute_rule_thresholds(assets)
        sigs = mod.filter_signals_rules(sigs, assets)

    eff_wait = min(
        mod.effective_bars(mod.CFG.FILL_ENTRY_MAX_WAIT_BARS),
        max(1, int(np.ceil(mod.CFG.PO_MAX_WAIT_S / mod.CFG.TF_SECONDS)))
        if mod.CFG.PO_MAX_WAIT_S > 0
        else mod.effective_bars(mod.CFG.FILL_ENTRY_MAX_WAIT_BARS),
    )
    fill_map = mod.precompute_entry_fills(
        assets, sigs, max_wait_bars=eff_wait, pen_bps=mod.CFG.FILL_PENETRATION_BPS
    )
    print(f"      Assets={len(assets)}, Signals={len(sigs):,}, Filled={sum(1 for v in fill_map.values() if v is not None):,}")

    # Determine sub-bar stride (e.g. 15m inside 5m sub-bars -> stride 3 -> phases 2,5,8,...,47)
    sample_ad = next(iter(assets.values()))
    M = max(1, int(sample_ad.sub_per_main))
    sub_min = max(1, (int(mod.CFG.TF_SECONDS) // M) // 60)
    stride = max(1, int(round(args.apex_every_min / sub_min)))
    phases = [j for j in range(stride - 1, M, stride)]
    if (M - 1) not in phases:
        phases.append(M - 1)

    t_ph0 = time.time()
    print(f"[3/4] Building Rolling Virtual {mod.CFG.timeframe} phases (every {stride*sub_min}m -> {len(phases)} phases/bar)...")
    phase_map: Dict[str, Dict] = {}
    for sym, ad in assets.items():
        if sym in raw_sub:
            phase_map[sym] = build_rolling_virtual_phases(mod, ad, raw_sub[sym], phases)
    print(f"      Built phases for {len(phase_map)} assets in {time.time() - t_ph0:.1f}s")

    # ── Suite of Apex Variants ──
    variants = [
        ("1. Apex OFF (baseline)",      "off",    0.0, 0.0),
        ("2. Main-Bar 4h (kPNL=0.0)",   "main",   0.0, 0.0),
        ("3. Main-Bar 4h (kPNL=1.5)",   "main",   1.5, 0.0),
        (f"4. Sub-{stride*sub_min}m (kPNL=0.0)",   "subbar", 0.0, 0.0),
        (f"5. Sub-{stride*sub_min}m (kPNL=1.0)",   "subbar", 1.0, 0.0),
        (f"6. Sub-{stride*sub_min}m (kPNL=2.0)",   "subbar", 2.0, 0.0),
        (f"7. Sub-{stride*sub_min}m (kPNL=3.0)",   "subbar", 3.0, 0.0),
        (f"8. Sub-{stride*sub_min}m (minR=1.0)",   "subbar", 0.0, 1.0),
        (f"9. Sub-{stride*sub_min}m (minR=1.5)",   "subbar", 0.0, 1.5),
        (f"10.Sub-{stride*sub_min}m (minR=2.0)",   "subbar", 0.0, 2.0),
    ]

    print(f"\n[4/4] Running {len(variants)} Apex variants on identical signals...\n")
    hdr = (
        f"{'Variant':28s} | {'Trades':>6s} | {'Win%':>6s} | {'PF':>5s} | "
        f"{'Sharpe':>6s} | {'E[ln]':>9s} | {'Final$':>10s} | {'MaxDD%':>7s} | "
        f"{'Apex#':>5s} | {'ApexWin%':>8s} | {'ApexAvg$':>9s}"
    )
    print("═" * len(hdr))
    print(hdr)
    print("─" * len(hdr))

    for label, mode_v, kpnl, mr in variants:
        trades, _, m = simulate_variant(
            mod, sigs, assets, corr_matrix, fill_map, phase_map,
            apex_mode=mode_v, kappa_pnl=kpnl, min_r=mr,
        )
        if not trades:
            print(f"{label:28s} | {'0':>6s} | (no trades)")
            continue
        ax_tr = [t for t in trades if "Apex" in t.exit_reason]
        ax_wr = (sum(1 for t in ax_tr if t.net_pnl > 0) / len(ax_tr) * 100.0) if ax_tr else 0.0
        ax_avg = float(np.mean([t.net_pnl for t in ax_tr])) if ax_tr else 0.0
        print(
            f"{label:28s} | {m['n_trades']:6d} | {m['win_rate']*100:5.1f}% | "
            f"{m['profit_factor']:5.2f} | {m['sharpe_ratio']:6.2f} | "
            f"{m['mean_log_return']:+9.5f} | ${m['final_capital']:9,.2f} | "
            f"{m['max_drawdown_pct']:6.1f}% | {len(ax_tr):5d} | "
            f"{ax_wr:7.1f}% | ${ax_avg:+8.4f}"
        )

    print("═" * len(hdr))


if __name__ == "__main__":
    main()
