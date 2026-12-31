#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Standalone A/B Benchmark for Drawdown Protection & Fast Recovery
Compatible with: trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py

Does NOT modify the bot file or write to trades_log_backtest.jsonl / analytics/.
"""

import argparse
import copy
import importlib.util
import multiprocessing as mp
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Dict, Optional

import numpy as np
import pandas as pd


DEFAULT_BOT_FILE = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py"
_CHILD_MOD = None


def load_bot_module(path: str, mod_name: Optional[str] = None):
    abs_path = os.path.abspath(path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Bot file not found: {abs_path}")
    if mod_name is None:
        base = os.path.splitext(os.path.basename(abs_path))[0]
        mod_name = base if base.isidentifier() else "qtt_bot_dd_ref"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    bot_dir = os.path.dirname(abs_path)
    if bot_dir not in sys.path:
        sys.path.insert(0, bot_dir)
    spec = importlib.util.spec_from_file_location(mod_name, abs_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _dd_worker_init(bot_path: str, mod_name: str, cfg_dict: Dict) -> None:
    global _CHILD_MOD
    mod = load_bot_module(bot_path, mod_name=mod_name)
    mod._worker_init(cfg_dict)
    _CHILD_MOD = mod
    main_mod = sys.modules.get("__main__")
    if main_mod is not None and not hasattr(main_mod, "AssetData"):
        setattr(main_mod, "AssetData", mod.AssetData)


def _dd_worker_run(task):
    return _CHILD_MOD._process_asset_worker(task)


def apply_cli_to_cfg(mod, args) -> None:
    cfg = mod.CFG
    cfg.mode = "backtest"
    cfg.ANALYTICS_ENABLED = False
    mod._TRADE_LOG_PATH = None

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
    if args.no_apex:
        cfg.APEX_ENABLED = False
    if args.be_escape:
        cfg.BREAKEVEN_ESCAPE_ENABLED = True
    if args.be_escape_move_r is not None:
        cfg.BREAKEVEN_ESCAPE_PRICE_MOVE_R = float(args.be_escape_move_r)
    if args.be_escape_min_profit_r is not None:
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

    # Identical TF & N/W/L scaling to main()
    try:
        import ccxt
        probe = ccxt.binance()
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(probe, cfg.timeframe)
    except Exception:
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(None, cfg.timeframe)

    tf_h = max(float(cfg.TF_HOURS), 1e-6)
    cfg.N = max(cfg.N, int(np.ceil(float(getattr(cfg, "N_HOURS", 96.0)) / tf_h)))
    cfg.W = max(cfg.W, int(np.ceil(float(getattr(cfg, "W_HOURS", 80.0)) / tf_h)))
    cfg.L = max(cfg.L, int(np.ceil(float(getattr(cfg, "L_HOURS", 40.0)) / tf_h)))
    cfg.ADV_BARS = max(1, int(round(float(getattr(cfg, "ADV_HOURS", 24.0)) / tf_h)))

    hd, _, _, _, qual = mod._resolve_data_params(
        cfg, "backtest", cfg.TF_HOURS, user_history_days=int(args.history_days)
    )
    cfg.history_days = int(hd)
    print(f"      TF={cfg.timeframe} | N={cfg.N} W={cfg.W} L={cfg.L} | history={hd}d ({qual})")


def load_assets_parallel(mod, bot_path: str, raw, raw_sub):
    cfg = mod.CFG
    assets = {}
    cfg_dict = {k: v for k, v in cfg.__dict__.items()}

    main_mod = sys.modules.get("__main__")
    if main_mod is not None and not hasattr(main_mod, "AssetData"):
        setattr(main_mod, "AssetData", mod.AssetData)

    if cfg.PARALLEL_PROCESSING and len(raw) > 1:
        n_workers = cfg.PARALLEL_WORKERS or min(os.cpu_count() or 4, len(raw))
        tasks = [
            (sym, df, cfg.INITIAL_CAPITAL, cfg.timeframe, cfg_dict, raw_sub.get(sym) if raw_sub else None)
            for sym, df in raw.items()
        ]
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(
            max_workers=n_workers,
            mp_context=ctx,
            initializer=_dd_worker_init,
            initargs=(os.path.abspath(bot_path), mod.__name__, cfg_dict),
        ) as ex:
            futs = [ex.submit(_dd_worker_run, t) for t in tasks]
            for fut in as_completed(futs):
                sym, ad, err, _ = fut.result()
                if not err and ad is not None:
                    assets[sym] = ad
    else:
        for sym, df in raw.items():
            ad = mod._load_asset_cache(sym, cfg.timeframe, df, cfg)
            if ad is None:
                ad = mod.process_asset(
                    sym, df, current_capital=cfg.INITIAL_CAPITAL, sub_df=raw_sub.get(sym) if raw_sub else None
                )
                if ad is not None:
                    mod._save_asset_cache(sym, cfg.timeframe, df, ad, cfg)
            if ad is not None:
                assets[sym] = ad
    return assets


def compute_dd_mult_policy(
    mod,
    policy: Dict,
    drawdown: float,
    capital: float,
    eq_ema: float,
) -> float:
    mode = policy["dd_mode"]
    if mode == "baseline":
        return float(mod._get_risk_multiplier(drawdown))

    if mode == "soft_floor":
        floor_m = float(policy.get("floor", 0.45))
        if drawdown <= 0.05:
            return 1.0
        t = min(1.0, (drawdown - 0.05) / 0.30)
        return float(1.0 - t * (1.0 - floor_m))

    if mode == "equity_ema":
        floor_m = float(policy.get("floor", 0.40))
        if drawdown <= 0.05:
            base_m = 1.0
        else:
            t = min(1.0, (drawdown - 0.05) / 0.30)
            base_m = 1.0 - t * (1.0 - floor_m)
        if capital >= eq_ema * 1.002:
            rec_m = float(policy.get("recovery_mult", 0.95))
            return float(max(base_m, rec_m))
        return float(base_m)

    if mode == "quality_gate":
        if drawdown < float(policy.get("dd_gate", 0.10)):
            return 1.0
        return float(policy.get("gate_mult", 0.75))

    return 1.0


def simulate_dd_variant(
    mod,
    signals_in,
    assets,
    corr_matrix,
    fill_map,
    gauge_p75_thr: float,
    score_p50_thr: float,
    policy: Dict,
):
    cfg = mod.CFG
    signals = copy.deepcopy(signals_in)

    capital = float(cfg.INITIAL_CAPITAL)
    peak_cap = capital
    eq_ema = capital
    ema_alpha = 2.0 / (float(policy.get("ema_span", 10)) + 1.0)

    equity = [capital]
    trades_out = []
    open_pos = {}
    last_exit_ci = {}
    pending_bt_slots = {}

    consec_losses = 0
    cooldown_until_ep = -1e18
    entries_by_bar_ts = defaultdict(int)

    _tf_sec = cfg.TF_SECONDS if cfg.TF_SECONDS > 0 else 3600
    _sim_live = bool(getattr(cfg, "SIMULATE_LIVE_FAITHFULLY", True))
    _lock_maker_slots = bool(
        getattr(cfg, "PARITY_STRICT_BACKTEST", True)
        and getattr(cfg, "MAKER_BACKTEST_LOCK_SLOTS", True)
        and not getattr(cfg, "LIVE_ENTRY_MARKETABLE", True)
        and float(getattr(cfg, "PO_MAX_WAIT_S", 0.0) or 0.0) > 0.0
    )

    opp_by_sym_ci = defaultdict(list)
    for _s in signals:
        opp_by_sym_ci[(_s.symbol, int(_s.close_idx))].append(_s)

    def _close(pos, ad, exit_px, exit_rsn, exit_ci):
        nonlocal capital, peak_cap, eq_ema, consec_losses, cooldown_until_ep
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

        entry_fr = cfg.TAKER_FEE if getattr(pos, "entry_is_taker", False) else cfg.MAKER_FEE
        exit_fr = cfg.TAKER_FEE if is_taker else cfg.MAKER_FEE
        fee = pos.pos_size * pos.entry_px * entry_fr + pos.pos_size * exit_eff * exit_fr

        hold_bars = exit_ci - pos.entry_ci
        f_iv = max(1, mod.effective_bars(cfg.FUNDING_INTERVAL_BARS))
        funding_cost = pos.pos_size * pos.entry_px * cfg.FUNDING_RATE_COST * (max(0, hold_bars) // f_iv)

        partial = float(getattr(pos, "partial_pnl", 0.0))
        net = gross - fee - funding_cost + partial
        cap0 = pos.entry_cap
        capital = max(capital + (net - partial), 0.0)
        peak_cap = max(peak_cap, capital)
        eq_ema = eq_ema + ema_alpha * (capital - eq_ema)
        equity.append(capital)

        if net <= 0:
            consec_losses += 1
        else:
            consec_losses = 0

        streak_lim = int(policy.get("streak_limit", 0))
        if streak_lim > 0 and consec_losses >= streak_lim:
            try:
                _ex_ts = pd.Timestamp(ad.timestamps[min(exit_ci, len(ad.timestamps) - 1)])
                if _ex_ts.tz is None:
                    _ex_ts = _ex_ts.tz_localize("UTC")
                _ex_ep = float(_ex_ts.timestamp()) + float(_tf_sec)
                cooldown_until_ep = max(
                    cooldown_until_ep,
                    _ex_ep + float(policy.get("cooldown_hours", 4.0)) * 3600.0,
                )
            except Exception:
                pass
            consec_losses = 0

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
        nonlocal capital, peak_cap, eq_ema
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
        px_p = (
            mod.apply_slippage(px, close_qty, adv_here, exit_act_p, "backtest", is_taker=True)
            if getattr(cfg, "PARITY_STRICT_BACKTEST", True)
            else px
        )
        gross = (px_p - pos.entry_px) * close_qty if sig.action == "BUY" else (pos.entry_px - px_p) * close_qty
        entry_fr = cfg.TAKER_FEE if getattr(pos, "entry_is_taker", False) else cfg.MAKER_FEE
        fee = close_qty * pos.entry_px * entry_fr + close_qty * px_p * cfg.TAKER_FEE
        net = gross - fee
        capital += net
        peak_cap = max(peak_cap, capital)
        eq_ema = eq_ema + ema_alpha * (capital - eq_ema)
        equity.append(capital)
        pos.partial_pnl = pos.partial_pnl + net
        pos.pos_size -= close_qty

    corr_thr = float(policy.get("corr_thr", cfg.CORRELATION_THRESHOLD))
    max_per_bar = int(policy.get("max_per_bar", 0))
    dd_quality_gate = float(policy.get("dd_quality_gate", 0.0))

    for sig_i, sig in enumerate(signals):
        if capital <= cfg.CAPITAL_FLOOR + 0.1:
            break

        to_close = []
        for sym, pos in open_pos.items():
            ad = assets[sym]
            toci = mod._ts_to_ci(ad, sig.timestamp)
            ep, er, ec = mod._advance(pos, ad, toci, partial_cb=_partial_tp, opp_by_sym_ci=opp_by_sym_ci)
            if ep > 0:
                _close(pos, ad, ep, er, ec)
                to_close.append(sym)
                last_exit_ci[sym] = int(ec)
        for sym in to_close:
            del open_pos[sym]

        if getattr(cfg, "OPP_TP_ENABLED", False) and sig.symbol in open_pos:
            mod._maybe_adapt_tp_backtest(open_pos[sig.symbol], sig, assets[sig.symbol], int(sig.close_idx))

        if getattr(cfg, "BREAKEVEN_ESCAPE_ENABLED", False) and sig.symbol in open_pos:
            be_pos = open_pos[sig.symbol]
            if (not getattr(be_pos, "_be_esc_done", False)) and be_pos.signal.action != sig.action and be_pos.sl_dist_initial > 0:
                be_ad = assets.get(sig.symbol)
                be_ci = int(sig.close_idx)
                be_px = float(be_ad.closes[be_ci]) if be_ad is not None and 0 <= be_ci < len(be_ad.closes) else float(sig.price)
                be_trig, _ = mod._should_breakeven_escape(
                    be_ad, be_ci, be_px, be_pos.signal.action, be_pos.entry_px, be_pos.sl_dist_initial, sig_opp=sig
                )
                if be_trig:
                    tp_new_be = mod._apply_breakeven_escape(
                        be_pos.signal.action, be_pos.entry_px, be_pos.sl_dist_initial,
                        float(be_pos.signal.tp1), bool(getattr(be_pos, "partial_taken", False)),
                    )
                    if tp_new_be is not None:
                        be_pos._be_orig_tp1 = float(be_pos.signal.tp1)
                        be_pos.signal.tp1 = tp_new_be
                        be_pos._be_esc_done = True

        sym = sig.symbol
        _ts_ev = pd.Timestamp(sig.timestamp)
        if _ts_ev.tz is None:
            _ts_ev = _ts_ev.tz_localize("UTC")
        _sig_eval_ep = float(_ts_ev.timestamp()) + float(_tf_sec)

        if _lock_maker_slots:
            for _psym in [k for k, rel_ep in pending_bt_slots.items() if rel_ep <= _sig_eval_ep or k in open_pos]:
                pending_bt_slots.pop(_psym, None)

        if sym in open_pos or sym in pending_bt_slots or capital <= 0:
            continue

        if cfg.REENTRY_COOLDOWN_ENABLED:
            if (sig.close_idx - last_exit_ci.get(sym, -10**9)) < cfg.REENTRY_COOLDOWN_BARS:
                continue

        if policy.get("streak_limit", 0) > 0 and _sig_eval_ep < cooldown_until_ep:
            continue

        bar_key = int(_ts_ev.timestamp())
        if max_per_bar > 0 and entries_by_bar_ts[bar_key] >= max_per_bar:
            continue

        drawdown = (peak_cap - capital) / (peak_cap + 1e-12)
        dd_mult = compute_dd_mult_policy(mod, policy, drawdown, capital, eq_ema)

        if dd_quality_gate > 0.0 and drawdown >= dd_quality_gate:
            ad_q = assets[sym]
            gf_val = float(ad_q.gauge_force[sig.feat_idx]) if 0 <= sig.feat_idx < len(ad_q.gauge_force) else 0.0
            if gf_val < gauge_p75_thr and float(sig.score) < score_p50_thr:
                continue

        if (len(open_pos) + len(pending_bt_slots)) >= cfg.MAX_CONCURRENT_ASSETS:
            continue

        if any(abs(corr_matrix.get((sym, s), 0.0)) > corr_thr for s in open_pos):
            continue

        ad = assets[sym]
        fill_info = fill_map.get(sig_i)
        if fill_info is None:
            if _lock_maker_slots and _sig_eval_ep > 0.0:
                pending_bt_slots[sym] = _sig_eval_ep + float(cfg.PO_MAX_WAIT_S)
            continue

        _is_stage2 = False
        _is_s1_mkt = False
        _stage2_sl = _stage2_tp = _stage2_sl_dist = None
        if len(fill_info) >= 2 and isinstance(fill_info[0], str):
            if fill_info[0] in ("S1", "S1_MKT"):
                _, opt_ci, opt_px = fill_info
                _is_s1_mkt = (fill_info[0] == "S1_MKT")
            elif fill_info[0] == "S2":
                _, opt_ci, opt_px, _stage2_sl, _stage2_tp, _stage2_sl_dist = fill_info
                _is_stage2 = True
            else:
                continue
        else:
            opt_ci, opt_px = fill_info

        opt_ci = int(opt_ci)
        opt_px = float(opt_px)
        if _is_stage2:
            sig.sl = float(_stage2_sl)
            sig.tp1 = float(_stage2_tp)

        _is_mkt_entry = bool(
            _is_s1_mkt
            or (
                getattr(cfg, "PARITY_STRICT_BACKTEST", True)
                and getattr(cfg, "LIVE_ENTRY_MARKETABLE", True)
                and not getattr(cfg, "REVERSAL_CONFIRM_ENABLED", False)
                and not getattr(cfg, "CONFIRM_ENTRY_ENABLED", False)
            )
        )
        opt_sub_idx = -1 if _is_mkt_entry else 0
        if (
            not _is_mkt_entry
            and ad.sub_highs is not None
            and ad.sub_lows is not None
            and ad.sub_per_main >= 2
            and 0 <= opt_ci < ad.sub_highs.shape[0]
        ):
            _pen_frac_sb = cfg.FILL_PENETRATION_BPS * 1e-4
            _row = ad.sub_lows[opt_ci] if sig.action == "BUY" else ad.sub_highs[opt_ci]
            _thr_sb = opt_px * (1.0 - _pen_frac_sb) if sig.action == "BUY" else opt_px * (1.0 + _pen_frac_sb)
            _idx = np.where((_row <= _thr_sb) if sig.action == "BUY" else (_row >= _thr_sb))[0]
            if len(_idx) > 0:
                opt_sub_idx = int(_idx[0])

        _design_sl_dist = abs(sig.price - sig.sl)
        _design_tp_dist = abs(sig.tp1 - sig.price)
        if _design_sl_dist <= 1e-12:
            continue

        _max_sl_frac = float(getattr(cfg, "MAX_SL_FRAC", 0.015)) * float(getattr(cfg, "SL_WIDEN_MULT", 1.0))
        if _design_sl_dist > opt_px * _max_sl_frac:
            _rr = _design_tp_dist / max(_design_sl_dist, 1e-12)
            _design_sl_dist = opt_px * _max_sl_frac
            _design_tp_dist = _design_sl_dist * _rr

        if sig.action == "BUY":
            sig.sl = opt_px - _design_sl_dist
            sig.tp1 = opt_px + _design_tp_dist
        else:
            sig.sl = opt_px + _design_sl_dist
            sig.tp1 = opt_px - _design_tp_dist

        sl_distance = _design_sl_dist
        sl_h = opt_px - sl_distance if sig.action == "BUY" else opt_px + sl_distance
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

        dynamic_leverage = mod.compute_adaptive_leverage(
            symbol=sym, sig=sig, open_pos_live=open_pos,
            capital=capital, peak_capital=peak_cap,
            corr_cache=corr_matrix, exchange=None, cfg=cfg,
        )
        if _sim_live and getattr(cfg, "LIQ_ENABLED", True):
            _mmr = float(cfg.LIQ_FALLBACK_MMR)
            _lev_by_liq = mod.compute_max_leverage_by_liq(
                sl_frac_max=delta / max(opt_px, 1e-12),
                mmr=_mmr,
                safety_mult=float(cfg.LIQ_SAFETY_MULT),
                symbol=sym,
            )
            if dynamic_leverage > _lev_by_liq:
                dynamic_leverage = max(int(cfg.LEVERAGE_MIN), _lev_by_liq)
            if dynamic_leverage < int(cfg.LEVERAGE_MIN):
                continue
            _liq_px = mod.compute_liquidation_price(opt_px, sig.action, dynamic_leverage, _mmr)
            if abs(opt_px - _liq_px) <= 1e-12 or delta * float(cfg.LIQ_SAFETY_MULT) > abs(opt_px - _liq_px):
                continue

        if getattr(cfg, "SLOT_MARGIN_CAP_ENABLED", True):
            _bt_used_m = sum(float(getattr(p, "_margin_used", 0.0)) for p in open_pos.values())
            _bt_free_m = max(0.0, capital - _bt_used_m)
            _bt_slots_left = max(1, int(cfg.MAX_CONCURRENT_ASSETS) - len(open_pos) - len(pending_bt_slots))
            _bt_slot_m = float(getattr(cfg, "SLOT_MARGIN_BUFFER_FRAC", 0.98)) * min(
                capital / max(int(cfg.MAX_CONCURRENT_ASSETS), 1),
                _bt_free_m / _bt_slots_left,
            )
            max_notional = _bt_slot_m * dynamic_leverage
        else:
            max_notional = capital * dynamic_leverage

        qty = mod.cap_notional(min(qty, max_notional / opt_px), opt_px)
        not_ = qty * opt_px
        if not_ < cfg.MIN_NOTIONAL:
            _rec_ok = False
            if getattr(cfg, "LIVE_RECOVERY_FLOOR_ENABLED", True) and max_notional >= cfg.MIN_NOTIONAL * 1.02:
                _min_not_bt = cfg.MIN_NOTIONAL * 1.02
                _rec_qty = _min_not_bt / opt_px
                _rec_risk = _rec_qty * delta
                if _rec_risk <= equity_base * float(getattr(cfg, "LIVE_RECOVERY_MAX_RISK_FRAC", 0.08)):
                    qty = _rec_qty
                    risk_frac = _rec_risk / max(equity_base, 1e-9)
                    _rec_ok = True
            if not _rec_ok:
                continue

        if equity_base > 1e-9:
            risk_frac = float(min(risk_frac, (qty * delta) / equity_base))
        sig.dynamic_risk = float(risk_frac)

        eff_px = mod.apply_slippage(opt_px, qty, sig.adv_usd, sig.action, "backtest", is_taker=_is_mkt_entry)
        slip_paid = abs(eff_px - opt_px) * qty
        sl_h = eff_px - sl_distance if sig.action == "BUY" else eff_px + sl_distance
        delta = abs(eff_px - sl_h)
        if delta < 1e-8:
            continue

        qty = mod.cap_notional(min(risk_amt / delta, max_notional / eff_px), eff_px)
        if qty * eff_px < cfg.MIN_NOTIONAL:
            _rec_ok2 = False
            if getattr(cfg, "LIVE_RECOVERY_FLOOR_ENABLED", True) and max_notional >= cfg.MIN_NOTIONAL * 1.02:
                _min_not_bt2 = cfg.MIN_NOTIONAL * 1.02
                _rec_qty2 = _min_not_bt2 / eff_px
                if (_rec_qty2 * delta) <= equity_base * float(getattr(cfg, "LIVE_RECOVERY_MAX_RISK_FRAC", 0.08)):
                    qty = _rec_qty2
                    _rec_ok2 = True
            if not _rec_ok2:
                continue

        entry_fi = max(0, min(opt_ci - ad.feat_start, len(ad.E_therm) - 1))
        trail_d, trail_a = mod.compute_trail_params(ad, entry_fi)
        _has_sub_bt = (
            getattr(cfg, "PARITY_STRICT_BACKTEST", True)
            and ad.sub_highs is not None
            and ad.sub_lows is not None
            and ad.sub_per_main >= 2
        )
        pos_obj = mod.OpenPosition(
            symbol=sym,
            signal=sig,
            entry_px=eff_px,
            pos_size=qty,
            trail_sl=sl_h,
            entry_cap=capital,
            entry_ci=opt_ci,
            current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci),
            slip_paid=slip_paid,
            opt_entry=False,
            tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_mkt_entry,
        )
        pos_obj._margin_used = float((qty * eff_px) / max(float(dynamic_leverage), 1.0))
        open_pos[sym] = pos_obj
        entries_by_bar_ts[bar_key] += 1

    for sym, pos in list(open_pos.items()):
        ad = assets[sym]
        mod._advance(pos, ad, len(ad.closes) - 1, partial_cb=_partial_tp, opp_by_sym_ci=opp_by_sym_ci)
        _close(pos, ad, ad.closes[-1], "EndOfData", len(ad.closes) - 1)

    m = mod.compute_metrics(trades_out, equity, cfg.INITIAL_CAPITAL)
    eq = np.array(equity, dtype=np.float64)
    pk = np.maximum.accumulate(eq)
    dd_arr = (pk - eq) / (pk + 1e-12) * 100.0
    ulcer = float(np.sqrt(np.mean(dd_arr ** 2)))
    avg_dd = float(np.mean(dd_arr))

    max_uw = 0
    cur_uw = 0
    for i in range(len(eq)):
        if eq[i] < pk[i] - 1e-12:
            cur_uw += 1
            if cur_uw > max_uw:
                max_uw = cur_uw
        else:
            cur_uw = 0

    log_ret_tot = float(np.log(max(eq[-1], 1e-9) / max(cfg.INITIAL_CAPITAL, 1e-9)))
    calmar_log = log_ret_tot / max(m.get("max_drawdown_pct", 100.0) / 100.0, 1e-6)
    m["ulcer_idx"] = ulcer
    m["avg_dd_pct"] = avg_dd
    m["max_uw_steps"] = max_uw
    m["log_calmar"] = calmar_log
    return trades_out, equity, m


def main() -> None:
    p = argparse.ArgumentParser(description="Drawdown Protection & Recovery A/B Benchmark")
    p.add_argument("--bot-file", default=DEFAULT_BOT_FILE)
    p.add_argument("--nassets", type=int, default=100)
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--history-days", type=int, default=180)
    p.add_argument("--end-date", type=str, default=None)
    p.add_argument("--capital", type=float, default=10.3)
    p.add_argument("--maxcon", type=int, default=8)
    p.add_argument("--heat-max", type=float, default=0.20)
    p.add_argument("--sl-widen-mult", type=float, default=0.9)
    p.add_argument("--partial-tp-r", type=float, default=3.0)
    p.add_argument("--tp-mult", type=float, default=7.0)
    p.add_argument("--max-hold", type=int, default=3)
    p.add_argument("--po-wait-s", type=int, default=3600)
    p.add_argument("--entry-exec", choices=["marketable", "maker"], default="maker")
    p.add_argument("--enable-sell", action="store_true")
    p.add_argument("--sell-gauge-pct", type=float, default=0.0)
    p.add_argument("--be-escape", action="store_true")
    p.add_argument("--no-be-escape-ema", action="store_true")
    p.add_argument("--be-escape-move-r", type=float, default=None)
    p.add_argument("--be-escape-min-profit-r", type=float, default=None)
    p.add_argument("--no-dynamic-trail", action="store_true")
    p.add_argument("--no-trailing", action="store_true")
    p.add_argument("--no-partial", action="store_true")
    p.add_argument("--no-apex", action="store_true")
    p.add_argument("--rule-filter", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-parallel", action="store_true")
    args = p.parse_args()

    mod = load_bot_module(args.bot_file)
    print("[1/4] Applying CLI config & warming up Numba...")
    apply_cli_to_cfg(mod, args)
    mod._warmup_numba_kernels()

    import ccxt
    exchange = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "future"}})

    print(f"[2/4] Scanning top {mod.CFG.n_assets} assets & loading {mod.CFG.timeframe} + sub-bars...")
    syms = mod.scan_top_assets(exchange, mod.CFG.n_assets)
    raw, raw_sub = mod.fetch_all_with_subbars(syms, exchange, mod.CFG.timeframe, mod.CFG.history_days, workers=5)
    if not raw:
        print("ERROR: No market data.")
        return

    try:
        mod.prefetch_all_leverage_tiers(exchange, list(raw.keys()))
    except Exception:
        pass

    print(f"[3/4] Processing {len(raw)} assets & precomputing fills...")
    assets = load_assets_parallel(mod, args.bot_file, raw, raw_sub)
    corr_matrix = mod.precompute_correlations(assets)
    mod._filter_reset_stats()
    sigs = mod.deduplicate_signals(mod.build_signals(assets))
    if mod.CFG.RULE_FILTER_ENABLED:
        mod.compute_rule_thresholds(assets)
        sigs = mod.filter_signals_rules(sigs, assets)

    _tf_sec = mod.CFG.TF_SECONDS if mod.CFG.TF_SECONDS > 0 else 3600
    _sim_live = bool(getattr(mod.CFG, "SIMULATE_LIVE_FAITHFULLY", True))
    if _sim_live:
        _w_cap_s = float(getattr(mod.CFG, "PO_MAX_WAIT_S", 0) or 0)
        _eff_wait = min(
            mod.effective_bars(mod.CFG.FILL_ENTRY_MAX_WAIT_BARS),
            max(1, int(np.ceil(_w_cap_s / _tf_sec))) if _w_cap_s > 0 else mod.effective_bars(mod.CFG.FILL_ENTRY_MAX_WAIT_BARS),
        )
    else:
        _eff_wait = mod.effective_bars(mod.CFG.FILL_ENTRY_MAX_WAIT_BARS)

    fill_map = mod.precompute_entry_fills(
        assets, sigs, max_wait_bars=_eff_wait, pen_bps=mod.CFG.FILL_PENETRATION_BPS
    )

    gf_pool = []
    sc_pool = []
    for _ad in assets.values():
        if len(_ad.gauge_force) > 0:
            g_tr = _ad.gauge_force[: _ad.train_end]
            gf_pool.extend(g_tr[g_tr > 0].tolist())
        if len(_ad.score) > 0:
            sc_pool.extend(_ad.score[: _ad.train_end].tolist())
    gauge_p75 = float(np.percentile(gf_pool, 75)) if gf_pool else 0.0
    score_p50 = float(np.percentile(sc_pool, 50)) if sc_pool else 0.0

    print(f"      Assets={len(assets)}, Signals={len(sigs):,}, Filled={sum(1 for v in fill_map.values() if v is not None):,}")

    variants = [
        ("1. Baseline (Current Bot)",       {"dd_mode": "baseline"}),
        ("2. SoftFloor (min=0.45x)",        {"dd_mode": "soft_floor", "floor": 0.45}),
        ("3. EquityEMA(10) Fast-Rec",       {"dd_mode": "equity_ema", "floor": 0.40, "ema_span": 10, "recovery_mult": 0.95}),
        ("4. EqEMA + StreakCool(3->4h)",    {"dd_mode": "equity_ema", "floor": 0.40, "ema_span": 10, "recovery_mult": 0.95, "streak_limit": 3, "cooldown_hours": 4.0}),
        ("5. DD Quality-Gate (DD>=10%)",    {"dd_mode": "quality_gate", "dd_gate": 0.10, "dd_quality_gate": 0.10, "gate_mult": 0.75}),
        ("6. ShockGuard (C<=0.65,Bar<=2)",  {"dd_mode": "baseline", "corr_thr": 0.65, "max_per_bar": 2}),
        ("7. Hybrid (EqEMA+Cool+Shock)",    {"dd_mode": "equity_ema", "floor": 0.40, "ema_span": 10, "recovery_mult": 0.95, "streak_limit": 3, "cooldown_hours": 4.0, "corr_thr": 0.65, "max_per_bar": 2}),
        ("8. Hybrid-Lite (EqEMA+C0.7+B3)",  {"dd_mode": "equity_ema", "floor": 0.45, "ema_span": 8,  "recovery_mult": 1.00, "corr_thr": 0.70, "max_per_bar": 3}),
    ]

    print(f"\n[4/4] Benchmarking {len(variants)} Drawdown & Recovery variants...\n")
    hdr = (
        f"{'Variant':30s} | {'Trades':>6s} | {'Win%':>6s} | {'PF':>5s} | "
        f"{'Sharpe':>6s} | {'E[ln]':>9s} | {'Final$':>10s} | {'MaxDD%':>7s} | "
        f"{'AvgDD%':>6s} | {'Ulcer':>6s} | {'MaxUW':>5s} | {'LogCal':>6s}"
    )
    print("═" * len(hdr))
    print(hdr)
    print("─" * len(hdr))

    for label, pol in variants:
        tr, _, m = simulate_dd_variant(
            mod, sigs, assets, corr_matrix, fill_map, gauge_p75, score_p50, pol
        )
        if not tr:
            print(f"{label:30s} | {'0':>6s} | (no trades)")
            continue
        print(
            f"{label:30s} | {m['n_trades']:6d} | {m['win_rate']*100:5.1f}% | "
            f"{m['profit_factor']:5.2f} | {m['sharpe_ratio']:6.2f} | "
            f"{m['mean_log_return']:+9.5f} | ${m['final_capital']:9,.2f} | "
            f"{m['max_drawdown_pct']:6.1f}% | {m['avg_dd_pct']:5.1f}% | "
            f"{m['ulcer_idx']:6.2f} | {m['max_uw_steps']:5d} | {m['log_calmar']:6.2f}"
        )

    print("═" * len(hdr))
    print("Legend: Ulcer/AvgDD% = lower is faster recovery | MaxUW = max steps underwater | LogCal = ln(Final/Init)/MaxDD")


if __name__ == "__main__":
    main()
