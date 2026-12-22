#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Standalone A/B Benchmark:
  Price-Context (_z_dev) + Apex Exhaustion Confirmation for Entry Direction
============================================================================
Does NOT modify the bot file or pollute trades_log_backtest.jsonl.

Supports passing --bot-file to point at your 1h modified copy (or default).
"""

import argparse
import importlib.util
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import as_completed, ProcessPoolExecutor
from typing import Dict, List

import numpy as np


DEFAULT_BOT_FILE = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7.py"


def load_bot_module(path: str):
    if not os.path.exists(path):
        raise FileNotFoundError(f"Bot file not found: {path}")
    spec = importlib.util.spec_from_file_location("qtt_apex_dir_mod", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_apex_dir_mod"] = mod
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

    if args.n_hours is not None:
        cfg.N_HOURS = float(args.n_hours)
    if args.w_hours is not None:
        cfg.W_HOURS = float(args.w_hours)
    if args.l_hours is not None:
        cfg.L_HOURS = float(args.l_hours)

    if args.no_dynamic_trail:
        cfg.TRAIL_DYNAMIC = False
    if args.no_trailing:
        cfg.TRAIL_ENABLED = False
    if args.no_partial:
        cfg.PARTIAL_TP_ENABLED = False
    if args.no_apex_exit:
        cfg.APEX_ENABLED = False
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

    # Timeframe & window scaling (identical to main())
    try:
        import ccxt
        probe = ccxt.binance()
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(probe, cfg.timeframe)
    except Exception:
        cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = mod.compute_tf_scale(None, cfg.timeframe)

    tf_h = max(float(cfg.TF_HOURS), 1e-6)
    cfg.N = max(cfg.N, int(np.ceil(float(getattr(cfg, "N_HOURS", 24.0)) / tf_h)))
    cfg.W = max(cfg.W, int(np.ceil(float(getattr(cfg, "W_HOURS", 20.0)) / tf_h)))
    cfg.L = max(cfg.L, int(np.ceil(float(getattr(cfg, "L_HOURS", 10.0)) / tf_h)))
    cfg.ADV_BARS = max(1, int(round(float(getattr(cfg, "ADV_HOURS", 24.0)) / tf_h)))

    hd, _, _, _, _ = mod._resolve_data_params(
        cfg, "backtest", cfg.TF_HOURS, user_history_days=int(args.history_days)
    )
    cfg.history_days = int(hd)


def _norm_pct(val: float) -> float:
    v = float(val)
    if 1.0 < v <= 100.0:
        v /= 100.0
    return float(np.clip(v, 0.0, 1.0))


def build_signals_apex_variant(
    mod,
    assets: Dict,
    z_min: float = 2.0,
    use_apex_entry: bool = False,
    apex_mode: str = "standard",
    kappa_e: float = 0.5,
    kappa_a: float = 0.3,
):
    """
    Mirrors mod.build_signals() completely (Gauge, Regime, MIN_SCORE, SELL gates,
    dip/SL/TP geometry, SR filter, Trade filter), adding Method-1 Apex Exhaustion
    confirmation when `use_apex_entry=True`:
      - Candidate BUY  (_z_dev <= -z_min): downward move exhausted
      - Candidate SELL (_z_dev >= +z_min): upward move exhausted
    """
    cfg = mod.CFG
    sigs = []

    gauge_thr_buy = 0.0
    gauge_thr_sell = 0.0
    gauge_thr_sell_rnd = 0.0
    if getattr(cfg, "GAUGE_FILTER_ENABLED", False):
        pct_buy = _norm_pct(cfg.GAUGE_PERCENTILE_BUY)
        pct_sell = _norm_pct(cfg.GAUGE_PERCENTILE_SELL)
        pct_sell_rnd = _norm_pct(getattr(cfg, "SELL_GAUGE_PCT", 0.95))
        pool = []
        for _ad in assets.values():
            gf = getattr(_ad, "gauge_force", None)
            if gf is None or len(gf) == 0:
                continue
            valid = gf[: _ad.train_end] if getattr(cfg, "PARITY_STRICT_BACKTEST", True) else gf[_ad.train_end :]
            valid = valid[valid > 0]
            if len(valid) > 0:
                pool.extend(valid.tolist())
        if len(pool) >= int(cfg.GAUGE_MIN_SAMPLES):
            arr = np.array(pool)
            gauge_thr_buy = float(np.percentile(arr, pct_buy * 100.0))
            gauge_thr_sell = float(np.percentile(arr, pct_sell * 100.0))
            gauge_thr_sell_rnd = float(np.percentile(arr, pct_sell_rnd * 100.0))

    mod._filter_reset_stats()

    for sym, ad in assets.items():
        n = len(ad.score)
        for fi in range(ad.train_end + 1, n):
            ci = ad.feat_start + fi
            if ci >= len(ad.closes) - 1:
                continue
            p = float(ad.closes[ci])
            if p <= 0:
                continue

            _z_win = ad.closes[max(0, ci - cfg.N) : ci]
            if len(_z_win) < 2:
                continue
            _z_mu = float(np.mean(_z_win))
            _z_sd = float(np.std(_z_win))
            if _z_sd <= 1e-12:
                continue
            _z_dev = (p - _z_mu) / _z_sd
            if _z_dev == 0.0:
                continue

            if _z_dev > 0:
                if getattr(cfg, "BUY_ONLY", False):
                    continue
            else:
                if getattr(cfg, "SELL_ONLY", False):
                    continue

            if abs(_z_dev) < z_min:
                continue
            action = "BUY" if _z_dev < 0 else "SELL"

            # ══ Method 1: Price-context (_z_dev) + Apex Exhaustion Confirmation ══
            if use_apex_entry:
                if fi < 3 or fi >= len(ad.dF):
                    continue
                sigma = float(ad.E_therm[fi]) if fi < len(ad.E_therm) else 0.01
                if not np.isfinite(sigma) or sigma <= 1e-6:
                    sigma = 0.01

                sum_dF = float(np.sum(ad.dF[fi - 2 : fi + 1]))
                accel_mean = float(np.mean(ad.geodesic_accel[fi - 2 : fi + 1]))
                e_thr = kappa_e * sigma
                a_thr = kappa_a * sigma

                if sum_dF <= e_thr:
                    continue

                if apex_mode == "standard":
                    # BUY enters on downward-exhaustion (SELL-exit Apex condition)
                    # SELL enters on upward-exhaustion (BUY-exit Apex condition)
                    if action == "BUY" and not (accel_mean > -a_thr):
                        continue
                    if action == "SELL" and not (accel_mean < a_thr):
                        continue
                elif apex_mode == "turning":
                    # Strict directional turn (removes [-a_thr, +a_thr] overlap ambiguity)
                    a_now = float(ad.geodesic_accel[fi])
                    a_prev = float(ad.geodesic_accel[fi - 1])
                    if action == "BUY":
                        if not ((accel_mean > 0.0) or (a_now > a_prev and accel_mean > -a_thr)):
                            continue
                    else:
                        if not ((accel_mean < 0.0) or (a_now < a_prev and accel_mean < a_thr)):
                            continue

            # Independent SELL gate
            if action == "SELL":
                if not getattr(cfg, "SELL_ENABLED", False):
                    continue
                if ad.score[fi] < float(getattr(cfg, "SELL_MIN_SCORE", 3)):
                    continue
                if abs(_z_dev) < float(getattr(cfg, "SELL_MIN_ZDEV", 1.5)):
                    continue
                if getattr(cfg, "SELL_REQUIRE_EMA_DOWN", False) and ci >= 50:
                    if (ad.ema200[ci] - ad.ema200[ci - 50]) / 50.0 >= 0:
                        continue
                if getattr(cfg, "SELL_MAJOR_ONLY", False) and sym not in getattr(
                    cfg, "SELL_MAJOR_PAIRS", ("BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT")
                ):
                    continue
                _atr_fs = float(ad.atr14[ci]) / max(p, 1e-12) if ci < len(ad.atr14) else 0.0
                if _atr_fs < float(getattr(cfg, "SELL_MIN_ATR_FRAC", 0.0)):
                    continue

            # Gauge filter
            if getattr(cfg, "GAUGE_FILTER_ENABLED", False):
                if action == "SELL" and not getattr(cfg, "SELL_ENABLED", False):
                    if getattr(cfg, "GAUGE_DISABLE_SELL", False):
                        continue
                _gf = float(ad.gauge_force[fi])
                if action == "BUY" and _gf < gauge_thr_buy:
                    continue
                if action == "SELL":
                    _thr_s = gauge_thr_sell_rnd if getattr(cfg, "SELL_ENABLED", False) else gauge_thr_sell
                    if _gf < _thr_s:
                        continue

            # Regime filter
            if getattr(cfg, "REGIME_FILTER_ENABLED", False):
                _lb = int(getattr(cfg, "REGIME_EMA_LOOKBACK", 50))
                if ci - _lb >= 0 and ci < len(ad.ema200):
                    _slope = (ad.ema200[ci] - ad.ema200[ci - _lb]) / max(_lb, 1)
                    _atr_now = float(ad.atr14[ci]) if ci < len(ad.atr14) else 0.0
                    if _atr_now > 0 and (abs(_slope) * _lb / _atr_now) > float(getattr(cfg, "REGIME_SLOPE_ATR_MAX", 2.0)):
                        continue

            _min_sc = float(getattr(ad, "score_q95_train", cfg.MIN_SCORE)) if getattr(cfg, "DYNAMIC_MIN_SCORE_ENABLED", False) else float(cfg.MIN_SCORE)
            if ad.score[fi] < _min_sc:
                continue

            _sf = float(ad.E_therm[fi]) if fi < len(ad.E_therm) else 0.01
            if not np.isfinite(_sf) or _sf <= 1e-6:
                _sf = 0.01
            _fd = float(getattr(cfg, "FRICTION_DIP_KAPPA", 4.0)) * _sf * p
            _ad_dip = mod._compute_entry_dip(ad, fi, ci, action, p)
            _entry_dip = max(_fd, 0.5 * _ad_dip)
            if _entry_dip <= 0.0:
                _entry_dip = p * 0.001

            tunnel_entry_p = (p - _entry_dip) if action == "BUY" else (p + _entry_dip)
            sl_dist = mod.compute_geodesic_stop(tunnel_entry_p, ad, fi, cfg)
            sl = tunnel_entry_p - sl_dist if action == "BUY" else tunnel_entry_p + sl_dist
            _tp_mult = float(getattr(cfg, "TP_MULT", 1.5))
            tp1 = tunnel_entry_p + (sl_dist * _tp_mult) if action == "BUY" else tunnel_entry_p - (sl_dist * _tp_mult)
            if (sl_dist * 2.0) < (abs(cfg.MAKER_FEE) * tunnel_entry_p):
                continue

            geo_accel = float(ad.geodesic_accel[fi])
            fric_val = float(ad.friction[fi]) + 1e-6
            T_info = float(ad.T_info[fi])
            P_act = float(np.exp(-fric_val / ((abs(geo_accel) + 1e-9) * T_info)))
            dyn_risk = mod.compute_geodesic_kelly(ad, fi, cfg)

            sig = mod.Signal(
                timestamp=ad.timestamps[ci],
                symbol=sym,
                price=tunnel_entry_p,
                score=float(ad.score[fi]),
                action=action,
                sl=sl,
                tp1=tp1,
                tp2=0.0,
                tp3=0.0,
                atr=float(ad.atr14[ci]),
                lam=0.0,
                close_idx=ci,
                feat_idx=fi,
                adv_usd=float(ad.adv_usd[ci]),
                tri_val=float(ad.tri[fi]),
                dynamic_risk=dyn_risk,
                T_info_val=T_info,
                dyn_sl_factor=sl_dist / tunnel_entry_p,
                entry_ref_price=float(p),
                entry_base_dip=float(_entry_dip),
                mfal_p_act=P_act,
            )

            sr_ok, _ = mod._sr_filter_check(sig, ad, ci)
            if not sr_ok:
                continue

            rej, _ = mod._trade_filter_check(sig, ad, fi, ci)
            if rej:
                continue

            sigs.append(sig)

    sigs.sort(key=lambda s: (s.timestamp, -s.score))
    sigs = mod.deduplicate_signals(sigs)
    if cfg.RULE_FILTER_ENABLED:
        sigs = mod.filter_signals_rules(sigs, assets)
    return sigs


def load_assets_parallel(mod, raw, raw_sub):
    cfg = mod.CFG
    assets = {}
    cfg_dict = {k: v for k, v in cfg.__dict__.items()}

    if cfg.PARALLEL_PROCESSING and len(raw) > 1:
        n_workers = cfg.PARALLEL_WORKERS or min(os.cpu_count() or 4, len(raw))
        tasks = [
            (sym, df, cfg.INITIAL_CAPITAL, cfg.timeframe, cfg_dict, raw_sub.get(sym) if raw_sub else None)
            for sym, df in raw.items()
        ]
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(
            max_workers=n_workers, mp_context=ctx, initializer=mod._worker_init, initargs=(cfg_dict,)
        ) as ex:
            futs = [ex.submit(mod._process_asset_worker, t) for t in tasks]
            for fut in as_completed(futs):
                sym, ad, err, _ = fut.result()
                if not err and ad is not None:
                    assets[sym] = ad
    else:
        for sym, df in raw.items():
            ad = mod._load_asset_cache(sym, cfg.timeframe, df, cfg)
            if ad is None:
                ad = mod.process_asset(sym, df, current_capital=cfg.INITIAL_CAPITAL, sub_df=raw_sub.get(sym) if raw_sub else None)
                if ad is not None:
                    mod._save_asset_cache(sym, cfg.timeframe, df, ad, cfg)
            if ad is not None:
                assets[sym] = ad
    return assets


def main() -> None:
    p = argparse.ArgumentParser(description="Standalone A/B Test: _z_dev + Apex Exhaustion Entry Direction")
    p.add_argument("--bot-file", default=DEFAULT_BOT_FILE)
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--nassets", type=int, default=100)
    p.add_argument("--history-days", type=int, default=730)
    p.add_argument("--end-date", type=str, default=None)
    p.add_argument("--capital", type=float, default=20.0)
    p.add_argument("--maxcon", type=int, default=8)
    p.add_argument("--heat-max", type=float, default=0.20)
    p.add_argument("--sl-widen-mult", type=float, default=1.3)
    p.add_argument("--partial-tp-r", type=float, default=3.0)
    p.add_argument("--tp-mult", type=float, default=7.0)
    p.add_argument("--max-hold", type=int, default=200)
    p.add_argument("--po-wait-s", type=int, default=300)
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
    p.add_argument("--no-apex-exit", action="store_true")
    p.add_argument("--rule-filter", action="store_true")
    p.add_argument("--n-hours", type=float, default=None)
    p.add_argument("--w-hours", type=float, default=None)
    p.add_argument("--l-hours", type=float, default=None)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-parallel", action="store_true")
    args = p.parse_args()

    mod = load_bot_module(args.bot_file)
    apply_cli_to_cfg(mod, args)
    mod._warmup_numba_kernels()

    import ccxt
    exchange = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "future"}})

    print(
        f"[1/3] Loading {mod.CFG.n_assets} assets on {mod.CFG.timeframe} "
        f"({mod.CFG.history_days}d | N={mod.CFG.N}, W={mod.CFG.W}, L={mod.CFG.L})..."
    )
    syms = mod.scan_top_assets(exchange, mod.CFG.n_assets)
    raw, raw_sub = mod.fetch_all_with_subbars(syms, exchange, mod.CFG.timeframe, mod.CFG.history_days, workers=5)
    if not raw:
        print("ERROR: No market data.")
        return

    try:
        mod.prefetch_all_leverage_tiers(exchange, list(raw.keys()))
    except Exception:
        pass

    print(f"[2/3] Processing {len(raw)} assets...")
    t0 = time.time()
    assets = load_assets_parallel(mod, raw, raw_sub)
    corr_matrix = mod.precompute_correlations(assets)
    if mod.CFG.RULE_FILTER_ENABLED:
        mod.compute_rule_thresholds(assets)
    print(f"      Ready: {len(assets)} assets in {time.time() - t0:.1f}s")

    # (label, z_min, use_apex_entry, apex_mode, kappa_e, kappa_a, exit_kappa_pnl_override)
    variants = [
        ("1. Baseline (z>=2.0, no Apex)",     2.0, False, "standard", 0.50, 0.30, None),
        ("2. z>=2.0 + Apex(e=0.50,a=0.30)",   2.0, True,  "standard", 0.50, 0.30, None),
        ("3. z>=1.5 + Apex(e=0.50,a=0.30)",   1.5, True,  "standard", 0.50, 0.30, None),
        ("4. z>=1.0 + Apex(e=0.50,a=0.30)",   1.0, True,  "standard", 0.50, 0.30, None),
        ("5. z>=1.5 + Apex(e=0.25,a=0.30)",   1.5, True,  "standard", 0.25, 0.30, None),
        ("6. z>=1.5 + ApexTurn(e=0.50)",      1.5, True,  "turning",  0.50, 0.30, None),
        ("7. z>=2.0 + ApexTurn(e=0.25)",      2.0, True,  "turning",  0.25, 0.30, None),
        ("8. z>=1.5 + Apex [ExitPNL=1.0σ]",   1.5, True,  "standard", 0.50, 0.30, 1.0),
    ]

    print(f"\n[3/3] Benchmarking {len(variants)} Method-1 Apex entry variants...\n")
    hdr = (
        f"{'Variant':32s} | {'Sigs':>6s} | {'Trades':>6s} | {'B/S':>9s} | "
        f"{'Win%':>6s} | {'PF':>5s} | {'Sharpe':>6s} | {'E[ln]':>9s} | "
        f"{'Final$':>11s} | {'MaxDD%':>7s}"
    )
    print("═" * len(hdr))
    print(hdr)
    print("─" * len(hdr))

    orig_exit_kpnl = float(getattr(mod.CFG, "APEX_KAPPA_PNL", 0.0))
    for label, zmin, use_ax, ax_mode, ke, ka, exit_kpnl in variants:
        sigs = build_signals_apex_variant(
            mod, assets, z_min=zmin, use_apex_entry=use_ax,
            apex_mode=ax_mode, kappa_e=ke, kappa_a=ka,
        )
        try:
            if exit_kpnl is not None:
                mod.CFG.APEX_KAPPA_PNL = float(exit_kpnl)
            trades, equity = mod.simulate_portfolio(sigs, assets, corr_matrix, "backtest")
        finally:
            mod.CFG.APEX_KAPPA_PNL = orig_exit_kpnl

        m = mod.compute_metrics(trades, equity, mod.CFG.INITIAL_CAPITAL)
        if not m.get("n_trades"):
            print(f"{label:32s} | {len(sigs):6d} | {'0':>6s} | (no trades)")
            continue
        bs_str = f"{m['buy_count']}/{m['sell_count']}"
        print(
            f"{label:32s} | {len(sigs):6d} | {m['n_trades']:6d} | {bs_str:>9s} | "
            f"{m['win_rate']*100:5.1f}% | {m['profit_factor']:5.2f} | "
            f"{m['sharpe_ratio']:6.2f} | {m['mean_log_return']:+9.5f} | "
            f"${m['final_capital']:10,.2f} | {m['max_drawdown_pct']:6.1f}%"
        )

    print("═" * len(hdr))


if __name__ == "__main__":
    main()
