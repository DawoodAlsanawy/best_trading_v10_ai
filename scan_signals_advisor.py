#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║   QTT Paper Signal Scanner & Community Advisory Generator (Read-Only)        ║
║   Links directly to the original QTT bot without placing any live orders.    ║
╚══════════════════════════════════════════════════════════════════════════════╝

Usage (one-shot scan):
  python scan_signals_advisor.py --bot-file trading_published_pro_1h.py --nassets 100 --timeframe 1h --history-days 185 --enable-sell --sell-gauge-pct 100 --sl-widen-mult 0.8 --partial-tp-r 3 --maxcon 4 --workers 4 --rule-filter --rule-min-score 3 --be-escape --be-escape-move-r 0.3 --be-escape-min-profit-r 0.1 --capital 2956 --heat-max 0.05

Continuous mode (auto-scan on every candle close):
  python scan_signals_advisor.py ... --watch
"""

import argparse
import importlib.util
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np


def _load_bot_module(bot_file: str):
    if not os.path.exists(bot_file):
        raise FileNotFoundError(f"Bot file not found: {bot_file}")
    abs_path = os.path.abspath(bot_file)
    bot_dir = os.path.dirname(abs_path)
    if bot_dir not in sys.path:
        sys.path.insert(0, bot_dir)
    mod_name = "qtt_bot_linked"
    spec = importlib.util.spec_from_file_location(mod_name, abs_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load spec from {bot_file}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _fmt_price(exchange, sym: str, px: float) -> str:
    try:
        p = float(exchange.price_to_precision(sym, float(px)))
        if p >= 100:
            return f"{p:,.2f}"
        if p >= 1:
            return f"{p:.4f}".rstrip("0").rstrip(".")
        return f"{p:.6f}".rstrip("0").rstrip(".")
    except Exception:
        return f"{px:.6g}"


def _fmt_usd(val: float) -> str:
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    if val >= 1e3:
        return f"${val / 1e3:.1f}K"
    return f"${val:.0f}"


def _configure_bot(bot, args) -> None:
    cfg = bot.CFG
    cfg.mode = "backtest"  # keep paper/read-only semantics
    if args.no_numba:
        cfg.NUMBA_ENABLED = False
    if args.nassets is not None:
        cfg.n_assets = int(args.nassets)
    if args.timeframe is not None:
        cfg.timeframe = str(args.timeframe)
    if args.capital is not None:
        cfg.INITIAL_CAPITAL = float(args.capital)
    if args.heat_max is not None:
        cfg.PORTFOLIO_HEAT_MAX = float(args.heat_max)
    if args.maxcon is not None:
        cfg.MAX_CONCURRENT_ASSETS = int(args.maxcon)
    if args.sl_widen_mult is not None:
        cfg.SL_WIDEN_MULT = float(args.sl_widen_mult)
    if args.tp_mult is not None:
        cfg.TP_MULT = float(args.tp_mult)
    if args.partial_tp_r is not None:
        cfg.PARTIAL_TP_R = float(args.partial_tp_r)
    if args.no_partial:
        cfg.PARTIAL_TP_ENABLED = False
    if args.enable_sell:
        cfg.GAUGE_DISABLE_SELL = False
        cfg.SELL_ENABLED = True
    if args.sell_gauge_pct is not None:
        cfg.SELL_GAUGE_PCT = float(args.sell_gauge_pct)
    if args.sell_min_score is not None:
        cfg.SELL_MIN_SCORE = int(args.sell_min_score)
    if args.rule_filter:
        cfg.RULE_FILTER_ENABLED = True
    if args.rule_min_score is not None:
        cfg.RULE_MIN_SCORE = int(args.rule_min_score)
    if args.ml_filter:
        cfg.ML_FILTER_ENABLED = True
        if args.ml_model:
            cfg.ML_FILTER_MODEL_PATH = args.ml_model
        if args.ml_threshold is not None:
            cfg.ML_FILTER_THRESHOLD = float(args.ml_threshold)
        bot._load_ml_filter()
    if args.be_escape:
        cfg.BREAKEVEN_ESCAPE_ENABLED = True
    if args.be_escape_move_r is not None:
        cfg.BREAKEVEN_ESCAPE_PRICE_MOVE_R = float(args.be_escape_move_r)
    if args.be_escape_min_profit_r is not None:
        cfg.BREAKEVEN_ESCAPE_MIN_PROFIT_R = float(args.be_escape_min_profit_r)
    if args.no_be_escape_ema:
        cfg.BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP = False
    if args.po_max_drift_bps is not None:
        cfg.PO_MAX_DRIFT_BPS = float(args.po_max_drift_bps)
    if args.no_fixed_price:
        cfg.PO_FIXED_PRICE = False


def _run_one_scan(bot, exchange, args) -> List[Dict]:
    cfg = bot.CFG
    bot._warmup_numba_kernels()

    cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = bot.compute_tf_scale(exchange, cfg.timeframe)
    _tf_h = max(float(cfg.TF_HOURS), 1e-6)
    _n_min = int(np.ceil(float(getattr(cfg, "N_HOURS", 24.0)) / _tf_h))
    _w_min = int(np.ceil(float(getattr(cfg, "W_HOURS", 20.0)) / _tf_h))
    _l_min = int(np.ceil(float(getattr(cfg, "L_HOURS", 10.0)) / _tf_h))
    if cfg.N < _n_min:
        cfg.N = _n_min
    if cfg.W < _w_min:
        cfg.W = _w_min
    if cfg.L < _l_min:
        cfg.L = _l_min
    cfg.ADV_BARS = max(1, int(round(float(getattr(cfg, "ADV_HOURS", 24.0)) / _tf_h)))

    _hd, _tb, _mb, _src, _qual = bot._resolve_data_params(
        cfg, "live", cfg.TF_HOURS, user_history_days=args.history_days
    )
    print(f"[Scan] TF={cfg.timeframe} | N={cfg.N} W={cfg.W} L={cfg.L} | "
          f"nassets={cfg.n_assets} | history={_hd}d ({_qual}) | workers={args.workers}")

    syms = bot.scan_top_assets(exchange, cfg.n_assets)
    print(f"[Scan] Fetching/updating {len(syms)} symbols (cache: market_data_cache/)...")
    raw = bot.fetch_all(syms, exchange, cfg.timeframe, days=_hd, workers=max(1, args.fetch_workers))
    if not raw:
        print("[WARN] No market data fetched.")
        return []

    try:
        bot.prefetch_all_leverage_tiers(exchange, list(raw.keys()))
    except Exception as e:
        print(f"[WARN] Leverage tiers prefetch skipped: {e}")

    # Process all assets in parallel (using ThreadPoolExecutor — Numba + KMeans release GIL)
    assets = {}
    n_w = max(1, int(args.workers))
    print(f"[Scan] Processing physics for {len(raw)} assets (workers={n_w})...")
    t_p = time.time()
    if n_w > 1 and len(raw) > 1:
        def _proc(s):
            return s, bot.process_asset(s, raw[s], current_capital=cfg.INITIAL_CAPITAL)
        with ThreadPoolExecutor(max_workers=min(n_w, len(raw))) as ex:
            futs = [ex.submit(_proc, s) for s in raw.keys()]
            for f in as_completed(futs):
                try:
                    s, ad = f.result()
                    if ad is not None:
                        assets[s] = ad
                except Exception:
                    pass
    else:
        for s, df in raw.items():
            try:
                ad = bot.process_asset(s, df, current_capital=cfg.INITIAL_CAPITAL)
                if ad is not None:
                    assets[s] = ad
            except Exception:
                pass
    print(f"[Scan] Processed {len(assets)}/{len(raw)} assets in {time.time() - t_p:.1f}s")

    if not assets:
        return []

    # Build signals
    lookback = max(1, int(args.lookback_bars))
    if lookback == 1:
        sigs = bot.build_signals(assets, mode="live")
    else:
        all_sigs = bot.build_signals(assets, mode="backtest")
        sigs = []
        for s in all_sigs:
            ad = assets.get(s.symbol)
            if ad is None:
                continue
            last_closed = len(ad.closes) - 2
            if (last_closed - lookback + 1) <= s.close_idx <= last_closed:
                sigs.append(s)

    sigs = bot.deduplicate_signals(sigs)

    if cfg.RULE_FILTER_ENABLED:
        bot.compute_rule_thresholds(assets)
        sigs = bot.filter_signals_rules(sigs, assets)

    if cfg.ML_FILTER_ENABLED:
        sigs = bot.filter_signals_ml(sigs, assets)

    if not sigs:
        return []

    # Sort highest score first (newest bar first if lookback > 1)
    sigs.sort(key=lambda s: (s.timestamp, s.score), reverse=True)

    # Fetch live tickers once for current market context
    try:
        live_tickers = exchange.fetch_tickers([s.symbol for s in sigs])
    except Exception:
        try:
            live_tickers = exchange.fetch_tickers()
        except Exception:
            live_tickers = {}

    corr_matrix = bot.precompute_correlations(assets)
    min_sl_frac = float(args.min_sl_pct or 0.0)
    if min_sl_frac > 0.10:
        min_sl_frac /= 100.0
    max_sl_frac = float(getattr(cfg, "MAX_SL_FRAC", 0.015)) * float(getattr(cfg, "SL_WIDEN_MULT", 1.0))

    cards: List[Dict] = []
    for sig in sigs:
        sym = sig.symbol
        ad = assets.get(sym)
        if ad is None:
            continue

        # Target & SL/TP geometry (identical to live + backtest)
        side = "buy" if sig.action == "BUY" else "sell"
        entry_target = float(bot._compute_entry_target(sig, ad, side, exchange=exchange, qty=1.0))
        if args.entry_at_market and sym in live_tickers:
            _lp = float((live_tickers[sym] or {}).get("last") or 0.0)
            if _lp > 0:
                entry_target = _lp

        orig_sl_dist = abs(float(sig.price) - float(sig.sl))
        orig_tp_dist = abs(float(sig.tp1) - float(sig.price))
        if orig_sl_dist <= 1e-12:
            continue
        rr_ratio = orig_tp_dist / orig_sl_dist
        if orig_sl_dist > entry_target * max_sl_frac:
            orig_sl_dist = entry_target * max_sl_frac
            orig_tp_dist = orig_sl_dist * rr_ratio

        sl_pct = orig_sl_dist / max(entry_target, 1e-12)
        if min_sl_frac > 0.0 and sl_pct < min_sl_frac:
            continue

        if sig.action == "BUY":
            sl_px = entry_target - orig_sl_dist
            tp2_px = entry_target + orig_tp_dist
            tp1_px = entry_target + orig_sl_dist * float(cfg.PARTIAL_TP_R)
        else:
            sl_px = entry_target + orig_sl_dist
            tp2_px = entry_target - orig_tp_dist
            tp1_px = entry_target - orig_sl_dist * float(cfg.PARTIAL_TP_R)

        # Live price comparison
        tk = live_tickers.get(sym) or {}
        live_px = float(tk.get("last") or ad.closes[-1])
        drift_bps = (live_px - entry_target) / max(entry_target, 1e-12) * 1e4
        max_drift_bps = float(getattr(cfg, "PO_MAX_DRIFT_BPS", 10.0)) * 4.0

        if sig.action == "BUY":
            if live_px <= entry_target:
                mkt_status = f"⏳ السعر عند/دون الدخول ({drift_bps:+.1f} bps)"
            elif abs(drift_bps) <= max_drift_bps:
                mkt_status = f"✅ قريب داخل النفق ({drift_bps:+.1f} bps <= {max_drift_bps:.0f})"
            else:
                mkt_status = f"⚠️ تحرك بعيداً نحو الهدف ({drift_bps:+.1f} bps > {max_drift_bps:.0f})"
        else:
            if live_px >= entry_target:
                mkt_status = f"⏳ السعر عند/فوق الدخول ({drift_bps:+.1f} bps)"
            elif abs(drift_bps) <= max_drift_bps:
                mkt_status = f"✅ قريب داخل النفق ({drift_bps:+.1f} bps)"
            else:
                mkt_status = f"⚠️ تحرك بعيداً نحو الهدف ({drift_bps:+.1f} bps)"

        # Leverage & Risk sizing (paper advisory)
        dyn_lev = bot.compute_dynamic_leverage(cfg.INITIAL_CAPITAL, cfg, symbol=sym)
        mmr = bot._get_mmr_for_symbol(exchange, sym)
        lev_cap = bot.compute_max_leverage_by_liq(
            sl_frac_max=max_sl_frac,
            mmr=mmr,
            safety_mult=float(getattr(cfg, "LIQ_SAFETY_MULT", 1.5)),
            symbol=sym,
        )
        safe_lev = max(int(cfg.LEVERAGE_MIN), min(int(dyn_lev), int(lev_cap)))
        risk_frac = bot.compute_portfolio_risk_frac(sig, cfg.INITIAL_CAPITAL, {}, cfg)
        if risk_frac <= 0:
            risk_frac = float(cfg.BASE_RISK)

        # Z-deviation & Physics details
        ci = int(sig.close_idx)
        fi = int(sig.feat_idx)
        win_z = ad.closes[max(0, ci - cfg.N):ci]
        z_dev = (ad.closes[ci] - float(np.mean(win_z))) / max(float(np.std(win_z)), 1e-12)
        sigma_bar = float(ad.E_therm[fi]) if 0 <= fi < len(ad.E_therm) else 0.0
        gauge_val = float(ad.gauge_force[fi]) if 0 <= fi < len(ad.gauge_force) else 0.0
        bars_ago = (len(ad.closes) - 2) - ci

        # Correlation warnings against previously accepted cards
        corr_warns = []
        for prev in cards:
            rho = abs(float(corr_matrix.get((sym, prev["symbol"]), 0.0)))
            if rho > float(cfg.CORRELATION_THRESHOLD):
                corr_warns.append(f"{prev['symbol']} (ρ={rho:.2f})")

        cards.append({
            "symbol": sym,
            "action": sig.action,
            "bar_time_utc": str(sig.timestamp),
            "bars_ago": int(bars_ago),
            "entry_target": float(entry_target),
            "entry_fmt": _fmt_price(exchange, sym, entry_target),
            "live_px": float(live_px),
            "live_fmt": _fmt_price(exchange, sym, live_px),
            "drift_bps": float(drift_bps),
            "mkt_status": mkt_status,
            "sl_px": float(sl_px),
            "sl_fmt": _fmt_price(exchange, sym, sl_px),
            "sl_pct": float(sl_pct * 100.0),
            "tp1_px": float(tp1_px),
            "tp1_fmt": _fmt_price(exchange, sym, tp1_px),
            "tp1_pct": float(abs(tp1_px - entry_target) / entry_target * 100.0),
            "tp1_r": float(cfg.PARTIAL_TP_R),
            "tp2_px": float(tp2_px),
            "tp2_fmt": _fmt_price(exchange, sym, tp2_px),
            "tp2_pct": float(abs(tp2_px - entry_target) / entry_target * 100.0),
            "tp2_r": float(rr_ratio),
            "partial_enabled": bool(cfg.PARTIAL_TP_ENABLED),
            "partial_pct": float(cfg.PARTIAL_TP_PCT * 100.0),
            "safe_lev": int(safe_lev),
            "mmr_pct": float(mmr * 100.0),
            "risk_pct": float(risk_frac * 100.0),
            "score": float(sig.score),
            "z_dev": float(z_dev),
            "gauge": float(gauge_val),
            "sigma_bar_pct": float(sigma_bar * 100.0),
            "atr_fmt": _fmt_price(exchange, sym, float(sig.atr)),
            "adv_usd": float(sig.adv_usd),
            "corr_warns": corr_warns,
        })

    return cards


def _format_cards_text(cards: List[Dict], cfg) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = (
        f"══════════════════════════════════════════════════════════\n"
        f"📡 مسح الفرص الورقية (QTT Paper Signals) | {now_str}\n"
        f"⏱️ الإطار: {cfg.timeframe} | العملات المفحوصة: {cfg.n_assets} | الفرص المكتشفة: {len(cards)}\n"
        f"══════════════════════════════════════════════════════════\n"
    )
    if not cards:
        return header + "\n⚠️ لا توجد فرص متاحة حالياً تستوفي جميع الفلاتر وشروط الأمان.\n"

    blocks = [header]
    be_line = ""
    if getattr(cfg, "BREAKEVEN_ESCAPE_ENABLED", False):
        be_line = (f"🛡️ إدارة الخروج المبكر (BEEsc): إذا عكس الإغلاق -{cfg.BREAKEVEN_ESCAPE_PRICE_MOVE_R:.2f}R "
                   f"يُنقل الهدف إلى +{cfg.BREAKEVEN_ESCAPE_MIN_PROFIT_R:.2f}R\n")

    for idx, c in enumerate(cards, 1):
        icon = "🟢" if c["action"] == "BUY" else "🔴"
        dir_ar = "شراء (LONG)" if c["action"] == "BUY" else "بيع (SHORT)"
        age_tag = "🔥 إشارة الساعة الحالية" if c["bars_ago"] == 0 else f"🕒 قبل {c['bars_ago']} شمعة"
        tp1_txt = (
            f"🎯 الهدف 1 (جني {c['partial_pct']:.0f}% — {c['tp1_r']:.1f}R): {c['tp1_fmt']}  (+{c['tp1_pct']:.2f}%)\n"
            if c["partial_enabled"] and c["tp1_r"] < c["tp2_r"] else ""
        )
        corr_txt = (
            f"⚠️ تنبيه ارتباط عالٍ مع: {', '.join(c['corr_warns'])}\n"
            if c["corr_warns"] else ""
        )
        card_txt = (
            f"\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{icon} توصية #{idx} | {c['symbol']} | {dir_ar}\n"
            f"{age_tag} ({c['bar_time_utc']})\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 سعر الدخول المقترح : {c['entry_fmt']}\n"
            f"💹 السعر الحالي الآن   : {c['live_fmt']}  [{c['mkt_status']}]\n"
            f"🛑 وقف الخسارة (SL)   : {c['sl_fmt']}  (-{c['sl_pct']:.2f}%)\n"
            f"{tp1_txt}"
            f"🏁 الهدف النهائي ({c['tp2_r']:.1f}R) : {c['tp2_fmt']}  (+{c['tp2_pct']:.2f}%)\n"
            f"⚖️ العائد للمخاطرة    : 1 : {c['tp2_r']:.2f}\n"
            f"⚡ الرافعة الآمنة (Isolated): {c['safe_lev']}x  |  المخاطرة: {c['risk_pct']:.2f}% من المحفظة\n"
            f"{be_line}"
            f"{corr_txt}"
            f"📊 المؤشرات: Score={c['score']:.2f} | Z-Dev={c['z_dev']:+.2f}σ | "
            f"Gauge={c['gauge']:.4f} | σ={c['sigma_bar_pct']:.2f}% | Vol24h={_fmt_usd(c['adv_usd'])}\n"
        )
        blocks.append(card_txt)

    blocks.append("\n⚠️ تنويه: هذه التوصيات ناتجة عن المسح الآلي للاستراتيجية وتُدار بالالتزام الصارم بوقف الخسارة وإدارة المخاطر.\n")
    return "".join(blocks)


def main():
    p = argparse.ArgumentParser(description="QTT Standalone Paper Market Scanner & Community Signal Advisor")
    p.add_argument("--bot-file", default="trading_published_pro_1h.py",
                   help="Path to the bot script to link with")
    p.add_argument("--nassets", type=int, default=100)
    p.add_argument("--timeframe", default="1h", choices=["1m", "5m", "15m", "30m", "1h", "4h", "1d"])
    p.add_argument("--history-days", type=int, default=185)
    p.add_argument("--lookback-bars", type=int, default=1,
                   help="1 = current just-closed bar only (live); >1 = last N closed bars")
    p.add_argument("--capital", type=float, default=20.06)
    p.add_argument("--heat-max", type=float, default=0.05)
    p.add_argument("--maxcon", type=int, default=4)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--fetch-workers", type=int, default=5)
    p.add_argument("--enable-sell", action="store_true")
    p.add_argument("--sell-gauge-pct", type=float, default=None)
    p.add_argument("--sell-min-score", type=int, default=None)
    p.add_argument("--sl-widen-mult", type=float, default=0.8)
    p.add_argument("--tp-mult", type=float, default=None)
    p.add_argument("--partial-tp-r", type=float, default=3.0)
    p.add_argument("--no-partial", action="store_true")
    p.add_argument("--min-sl-pct", type=float, default=0.0,
                   help="Optional min SL distance filter (e.g. 0.008 for 0.8%%)")
    p.add_argument("--rule-filter", action="store_true")
    p.add_argument("--rule-min-score", type=int, default=3)
    p.add_argument("--ml-filter", action="store_true")
    p.add_argument("--ml-model", type=str, default=None)
    p.add_argument("--ml-threshold", type=float, default=None)
    p.add_argument("--be-escape", action="store_true")
    p.add_argument("--be-escape-move-r", type=float, default=0.3)
    p.add_argument("--be-escape-min-profit-r", type=float, default=0.1)
    p.add_argument("--no-be-escape-ema", action="store_true")
    p.add_argument("--po-max-drift-bps", type=float, default=10.0)
    p.add_argument("--no-fixed-price", action="store_true")
    p.add_argument("--entry-at-market", action="store_true",
                   help="Anchor SL/TP around current live price instead of limit target")
    p.add_argument("--no-numba", action="store_true")
    p.add_argument("--out-txt", default=None, help="Output text file path")
    p.add_argument("--out-json", default=None, help="Output JSON file path")
    p.add_argument("--watch", action="store_true",
                   help="Continuously scan after every new candle close")
    args = p.parse_args()

    bot = _load_bot_module(args.bot_file)
    _configure_bot(bot, args)

    import ccxt
    exchange = ccxt.binance({
        "enableRateLimit": True,
        "options": {"defaultType": "future"},
    })
    exchange.load_markets()

    def _emit():
        cards = _run_one_scan(bot, exchange, args)
        text = _format_cards_text(cards, bot.CFG)
        print("\n" + text)
        txt_path = args.out_txt or f"signals_cards_{bot.CFG.timeframe}.txt"
        json_path = args.out_json or f"signals_cards_{bot.CFG.timeframe}.json"
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(cards, f, indent=2, ensure_ascii=False, default=str)
        print(f"[Saved] Text -> {txt_path} | JSON -> {json_path}")

    if not args.watch:
        _emit()
        return

    print("[Watch] Running continuous candle-close scanner (Ctrl+C to stop)...")
    _tf_s = int(bot.compute_tf_scale(exchange, bot.CFG.timeframe)[1])
    last_bar_scanned = 0
    while True:
        try:
            cur_open = (int(time.time()) // max(_tf_s, 1)) * max(_tf_s, 1)
            if cur_open > last_bar_scanned:
                _emit()
                last_bar_scanned = cur_open
            next_close = cur_open + _tf_s + 2.0
            sleep_s = max(1.0, min(30.0, next_close - time.time()))
            time.sleep(sleep_s)
        except KeyboardInterrupt:
            print("\n[Watch] Stopped by user.")
            break
        except Exception as e:
            print(f"[Watch] Error: {e}")
            time.sleep(10.0)


if __name__ == "__main__":
    main()

# أمر التشغيل

# python scan_signals_advisor.py   --bot-file trading_published_pro_1h.py   --nassets 100   --timeframe 1h   --history-days 185   --enable-sell   --sell-gauge-pct 100   --sl-widen-mult 0.8   --partial-tp-r 3   --maxcon 4   --workers 4   --rule-filter   --rule-min-score 3   --be-escape   --be-escape-move-r 0.3   --be-escape-min-profit-r 0.1   --no-be-escape-ema   --capital 2956   --heat-max 0.05
