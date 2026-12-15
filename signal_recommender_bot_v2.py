#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
signal_recommender_bot.py
─────────────────────────
24/7 Paper Signal Recommender powered by the QTT v6.1 physics & signal engine.
Imports core logic directly from the main bot, stays awake on candle closes,
and formats complete, copy-paste-ready trading recommendations for friends.
No real orders are ever placed.
"""

import argparse
import importlib.util
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


def _load_bot_module(bot_path: str):
    abs_path = os.path.abspath(bot_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Main bot file not found: {abs_path}")
    spec = importlib.util.spec_from_file_location("qtt_main_bot", abs_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {abs_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_main_bot"] = mod
    spec.loader.exec_module(mod)
    return mod


def _send_telegram(token: str, chat_id: str, text: str) -> None:
    if not token or not chat_id:
        return
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception as e:
        print(f"[Telegram] send failed: {e}", file=sys.stderr)


def _format_price(px: float) -> str:
    if px <= 0:
        return "0"
    if px >= 1000:
        return f"{px:,.2f}"
    if px >= 1:
        return f"{px:.4f}"
    if px >= 0.01:
        return f"{px:.5f}"
    return f"{px:.6f}"


def _build_recommendation_card(
    bot, exchange, sig, ad, live_px: float, rec_num: int, capital_ref: float
) -> Tuple_ret:
    sym = str(sig.symbol)
    action = str(sig.action)
    cfg = bot.CFG
    entry_px = float(sig.price)
    sl_px = float(sig.sl)
    tp_full = float(sig.tp1)
    sl_dist = abs(entry_px - sl_px)
    tp_dist = abs(tp_full - entry_px)

    sl_pct = (sl_dist / max(entry_px, 1e-12)) * 100.0
    tp_pct = (tp_dist / max(entry_px, 1e-12)) * 100.0
    rr_ratio = tp_dist / max(sl_dist, 1e-12)

    # Partial TP & Breakeven levels
    partial_enabled = bool(getattr(cfg, "PARTIAL_TP_ENABLED", True))
    partial_r = float(getattr(cfg, "PARTIAL_TP_R", 1.5))
    partial_pct = float(getattr(cfg, "PARTIAL_TP_PCT", 0.60)) * 100.0
    be_r = float(getattr(cfg, "BREAKEVEN_AT_R", 1.0))

    if action == "BUY":
        tp_partial = entry_px + sl_dist * partial_r
        be_trigger = entry_px + sl_dist * be_r
        dir_label = "🟢 شراء (BUY / LONG)"
    else:
        tp_partial = entry_px - sl_dist * partial_r
        be_trigger = entry_px - sl_dist * be_r
        dir_label = "🔴 بيع (SELL / SHORT)"

    # Leverage & Risk recommendation
    try:
        lev = int(bot.compute_dynamic_leverage(capital_ref, cfg, symbol=sym))
    except Exception:
        lev = int(getattr(cfg, "LEVERAGE_MIN", 5))
    try:
        mmr = float(getattr(cfg, "LIQ_FALLBACK_MMR", 0.02))
        sl_frac_max = sl_dist / max(entry_px, 1e-12)
        lev_liq = int(bot.compute_max_leverage_by_liq(
            sl_frac_max=sl_frac_max,
            mmr=mmr,
            safety_mult=float(getattr(cfg, "LIQ_SAFETY_MULT", 1.5)),
            symbol=sym,
        ))
        lev = max(int(getattr(cfg, "LEVERAGE_MIN", 5)), min(lev, lev_liq))
    except Exception:
        pass

    # Extract physics metrics safely
    fi = int(getattr(sig, "feat_idx", -1))
    ci = int(getattr(sig, "close_idx", -1))
    z_dev = 0.0
    gauge = 0.0
    sigma_bar = 0.01
    p_act = float(getattr(sig, "mfal_p_act", 0.0) or 0.0)
    if ad is not None:
        if 0 <= ci < len(ad.closes):
            zw = ad.closes[max(0, ci - cfg.N): ci]
            if len(zw) >= 2 and np.std(zw) > 1e-12:
                z_dev = float((ad.closes[ci] - np.mean(zw)) / np.std(zw))
        if 0 <= fi < len(ad.gauge_force):
            gauge = float(ad.gauge_force[fi])
        if 0 <= fi < len(ad.E_therm) and np.isfinite(ad.E_therm[fi]):
            sigma_bar = float(ad.E_therm[fi])

    sl_sigma = sl_dist / max(sigma_bar * entry_px, 1e-12)
    adv_m = float(getattr(sig, "adv_usd", 0.0) or 0.0) / 1e6
    risk_pct = float(getattr(sig, "dynamic_risk", 0.02)) * 100.0

    # Time formatting (UTC and Local UTC+3)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc + timedelta(hours=3)
    bar_ts = str(sig.timestamp)[:19]
    diff_bps = ((live_px - entry_px) / max(entry_px, 1e-12)) * 1e4 if live_px > 0 else 0.0

    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📢 توصية تداول رقم #{rec_num}  |  {dir_label}",
        f"🪙 العملة   : {sym}",
        f"⏱ الفريم   : {cfg.timeframe}   |   توقيت الإشارة: {bar_ts} UTC",
        f"🕒 وقت النشر: {now_local.strftime('%Y-%m-%d %H:%M:%S')} (UTC+3)",
        "────────────────────────────────────────",
        f"🎯 سعر الدخول المقترح : {_format_price(entry_px)}",
        f"💹 السعر الحالي بالسوق: {_format_price(live_px)} (فرق {diff_bps:+.1f} bps)",
        f"🛑 وقف الخسارة (SL)   : {_format_price(sl_px)}  (-{sl_pct:.2f}% | {sl_sigma:.2f}σ)",
    ]
    if partial_enabled and ((action == "BUY" and tp_partial < tp_full) or (action == "SELL" and tp_partial > tp_full)):
        ptp_pct = (abs(tp_partial - entry_px) / max(entry_px, 1e-12)) * 100.0
        lines.append(
            f"💰 هدف جزئي (TP1)    : {_format_price(tp_partial)}  (+{ptp_pct:.2f}% | {partial_r:.1f}R — إغلاق {partial_pct:.0f}%)"
        )
    lines.extend([
        f"🏆 الهدف النهائي (TP) : {_format_price(tp_full)}  (+{tp_pct:.2f}% | 1:{rr_ratio:.1f} R:R)",
        f"🛡️ نقل الوقف للتعادل  : عند وصول السعر إلى {_format_price(be_trigger)} (+{be_r:.1f}R)",
        "────────────────────────────────────────",
        f"⚙️ إدارة المخاطرة المقترحة:",
        f"   • الرافعة الموصى بها : {lev}x (Isolated)",
        f"   • نسبة المخاطرة       : {risk_pct:.2f}% من رأس المال عند SL",
        "────────────────────────────────────────",
        f"🔬 المؤشرات الفيزيائية للفرصة:",
        f"   • Score={float(sig.score):.2f} | Z-Dev={z_dev:+.2f}σ | Gauge={gauge:.4f}",
        f"   • T_info={float(sig.T_info_val):.2f} | P_act={p_act*100:.1f}% | Vol(σ)={sigma_bar*100:.2f}%",
        f"   • السيولة (24h ADV)  : ${adv_m:,.1f}M",
        "────────────────────────────────────────",
        "⚠️ تنبيه: هذه توصية آلية مبنية على التحليل الكمي وليست نصيحة مالية ملزمة؛ التزم بوقف الخسارة وإدارة رأس المال.",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ])
    card_text = "\n".join(lines)

    payload = {
        "rec_num": rec_num,
        "published_utc": now_utc.isoformat(),
        "symbol": sym,
        "action": action,
        "timeframe": cfg.timeframe,
        "bar_ts": bar_ts,
        "entry": entry_px,
        "live_price": live_px,
        "sl": sl_px,
        "sl_pct": round(sl_pct, 3),
        "tp_partial": tp_partial if partial_enabled else None,
        "tp_full": tp_full,
        "tp_pct": round(tp_pct, 3),
        "rr_ratio": round(rr_ratio, 2),
        "be_trigger": be_trigger,
        "suggested_leverage": lev,
        "suggested_risk_pct": round(risk_pct, 3),
        "score": round(float(sig.score), 3),
        "z_dev": round(z_dev, 3),
        "gauge": round(gauge, 5),
        "sigma_bar": round(sigma_bar, 5),
    }
    return card_text, payload


def _load_seen(path: str) -> Dict[str, float]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        now = time.time()
        return {str(k): float(v) for k, v in raw.items() if now - float(v) < 7 * 86400}
    except Exception:
        return {}


def _save_seen(path: str, seen: Dict[str, float]) -> None:
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(seen, f, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="24/7 Copy-Paste Paper Signal Recommender (uses main QTT bot engine)")
    ap.add_argument("--bot-file", default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4_1h.py",
                    help="Path to the main QTT bot file")
    ap.add_argument("--timeframe", default="1h", choices=["5m", "15m", "30m", "1h", "4h", "1d"])
    ap.add_argument("--nassets", type=int, default=50)
    ap.add_argument("--use-default-assets", action="store_true",
                    help="Scan only _default_assets() instead of dynamic market scan")
    ap.add_argument("--history-days", type=int, default=None)
    ap.add_argument("--capital", type=float, default=20.0,
                    help="Reference capital for suggested leverage/sizing (default: 20.0)")
    ap.add_argument("--enable-sell", action="store_true")
    ap.add_argument("--sell-gauge-pct", type=float, default=0.85)
    ap.add_argument("--sell-require-ema-down", action="store_true")
    ap.add_argument("--tp-mult", type=float, default=None)
    ap.add_argument("--sl-widen-mult", type=float, default=None)
    ap.add_argument("--partial-tp-r", type=float, default=None)
    ap.add_argument("--use-tp-mult", action="store_true",
                    help="Use CFG.TP_MULT instead of raw compute_geodesic_target")
    ap.add_argument("--rule-filter", action="store_true")
    ap.add_argument("--rule-min-score", type=int, default=None)
    ap.add_argument("--max-age-s", type=float, default=900.0,
                    help="Max seconds after bar close to still publish a signal (default: 900s)")
    ap.add_argument("--maxcon", type=int, default=0,
                    help="Max top opportunities to publish per bar/cycle (0 = unlimited, 1 = best only)")
    ap.add_argument("--poll-secs", type=int, default=10)
    ap.add_argument("--cards-file", default="recommendations_cards.txt")
    ap.add_argument("--jsonl-file", default="recommendations_log.jsonl")
    ap.add_argument("--seen-file", default="recommendations_seen.json")
    ap.add_argument("--tg-token", default=os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    ap.add_argument("--tg-chat-id", default=os.environ.get("TELEGRAM_CHAT_ID", ""))
    args = ap.parse_args()

    bot = _load_bot_module(args.bot_file)
    bot._load_dotenv()
    cfg = bot.CFG
    cfg.mode = "paper"
    cfg.timeframe = args.timeframe
    cfg.n_assets = args.nassets
    cfg.INITIAL_CAPITAL = float(args.capital)
    cfg.MAX_SL_FRAC = 1e9
    cfg.SL_WIDEN_MULT = float(args.sl_widen_mult) if args.sl_widen_mult is not None else 1.0
    if args.tp_mult is not None:
        cfg.TP_MULT = float(args.tp_mult)
    if args.partial_tp_r is not None:
        cfg.PARTIAL_TP_R = float(args.partial_tp_r)

    if args.enable_sell:
        cfg.GAUGE_DISABLE_SELL = False
        cfg.SELL_ENABLED = True
        cfg.SELL_GAUGE_PCT = float(args.sell_gauge_pct)
        if args.sell_require_ema_down:
            cfg.SELL_REQUIRE_EMA_DOWN = True
    if args.rule_filter:
        cfg.RULE_FILTER_ENABLED = True
        if args.rule_min_score is not None:
            if hasattr(cfg, "RULE_MIN_SCORE"):
                cfg.RULE_MIN_SCORE = int(args.rule_min_score)
            if hasattr(cfg, "RULE_MIN_SCORE_BUY"):
                cfg.RULE_MIN_SCORE_BUY = int(args.rule_min_score)
            if hasattr(cfg, "RULE_MIN_SCORE_SELL"):
                cfg.RULE_MIN_SCORE_SELL = int(args.rule_min_score)

    try:
        import ccxt
    except ImportError:
        print("pip install ccxt", file=sys.stderr)
        return 1

    exchange = ccxt.binance({
        "enableRateLimit": True,
        "options": {"defaultType": "future", "adjustForTimeDifference": True, "recvWindow": 20000},
    })
    exchange.load_markets()

    cfg.TF_SCALE, cfg.TF_SECONDS, cfg.TF_HOURS = bot.compute_tf_scale(exchange, cfg.timeframe)
    _tf_h = max(float(cfg.TF_HOURS), 1e-6)
    _n_min = int(np.ceil(float(getattr(cfg, "N_HOURS", 24.0)) / _tf_h))
    _w_min = int(np.ceil(float(getattr(cfg, "W_HOURS", 20.0)) / _tf_h))
    _l_min = int(np.ceil(float(getattr(cfg, "L_HOURS", 10.0)) / _tf_h))
    cfg.N = max(cfg.N, _n_min)
    cfg.W = max(cfg.W, _w_min)
    cfg.L = max(cfg.L, _l_min)
    cfg.ADV_BARS = max(1, int(round(float(getattr(cfg, "ADV_HOURS", 24.0)) / _tf_h)))

    hd, tb, mb, src, qual = bot._resolve_data_params(cfg, "live", cfg.TF_HOURS, args.history_days)
    cfg.LIVE_HISTORY_DAYS = int(hd)
    cfg.LIVE_TAIL_BARS = int(tb)
    cfg.LIVE_MIN_BARS_FOR_PROCESS = int(mb)

    print("=" * 72)
    print(f"  📡 QTT Paper Signal Recommender | TF={cfg.timeframe} | Assets={cfg.n_assets}")
    print(f"  History={hd}d ({tb} bars/sym, min={mb}) | Quality={qual} | Sell={cfg.SELL_ENABLED}")
    print(f"  Saving cards -> {args.cards_file} | Telegram={'ON' if (args.tg_token and args.tg_chat_id) else 'OFF'}")
    print("=" * 72)

    if args.use_default_assets:
        syms = bot._default_assets()[:cfg.n_assets]
    else:
        syms = bot.scan_top_assets(exchange, cfg.n_assets)

    print("⏳ جاري تحميل التاريخ الأولي للأصول...")
    cached_data = bot.fetch_all(syms, exchange, cfg.timeframe, days=cfg.LIVE_HISTORY_DAYS, workers=6)
    if not cached_data:
        print("[ERROR] Failed to fetch initial OHLCV data.", file=sys.stderr)
        return 1

    seen = _load_seen(args.seen_file)
    rec_counter = len(seen)
    km_cache: Dict[str, Dict] = {}
    asset_cache: Dict[str, object] = {}
    tf_sec = cfg.TF_SECONDS if cfg.TF_SECONDS > 0 else 3600
    last_univ_refresh = time.time()

    print(f"✅ تم تحميل {len(cached_data)} عملة. البوت متيقظ الآن بانتظار إغلاق الشموع...\n")

    while True:
        t0 = time.time()
        try:
            # Refresh universe once every 24h if dynamic scan is enabled
            if not args.use_default_assets and (time.time() - last_univ_refresh >= 86400.0):
                syms = bot.scan_top_assets(exchange, cfg.n_assets)
                cached_data = bot.fetch_all(syms, exchange, cfg.timeframe, days=cfg.LIVE_HISTORY_DAYS, workers=6)
                last_univ_refresh = time.time()

            # 1. Identify symbols needing OHLCV refresh
            need_fetch = [s for s in syms if s in cached_data and bot._needs_ohlcv_refresh(cached_data[s], tf_sec)]
            if need_fetch:
                def _fetch_one(s):
                    try:
                        return s, bot._live_fetch_candles(exchange, s, cfg.timeframe, cached_data[s], tf_sec)
                    except Exception:
                        return s, None

                with ThreadPoolExecutor(max_workers=min(8, len(need_fetch))) as ex:
                    for s, nc in ex.map(_fetch_one, need_fetch):
                        if not nc:
                            continue
                        df_new = pd.DataFrame(nc, columns=["ts", "Open", "High", "Low", "Close", "Volume"])
                        df_new["ts"] = pd.to_datetime(df_new["ts"], unit="ms", utc=True)
                        df_new = df_new.set_index("ts").astype(float)
                        comb = pd.concat([cached_data[s], df_new])
                        cached_data[s] = comb[~comb.index.duplicated(keep="last")].sort_index().tail(cfg.LIVE_TAIL_BARS)
                        cached_data[s] = bot._live_heal_gaps(exchange, s, cfg.timeframe, cached_data[s], tf_sec)

            # 2. Process assets whose latest closed bar changed
            assets = {}
            to_retrain = []
            for s in syms:
                df_s = cached_data.get(s)
                if df_s is None or len(df_s) < cfg.LIVE_MIN_BARS_FOR_PROCESS:
                    continue
                lc_ts = bot._last_closed_bar_ts(df_s, tf_sec)
                cached_ad = asset_cache.get(s)
                if cached_ad is not None and getattr(cached_ad, "_rec_lc_ts", 0) == lc_ts:
                    assets[s] = cached_ad
                else:
                    to_retrain.append((s, lc_ts))

            if to_retrain:
                def _proc_one(item):
                    _s, _lc = item
                    _ke = km_cache.get(_s)
                    _km = _ke["km"] if (_ke and (time.time() - _ke["ts"]) < 12 * 3600) else None
                    _ad = bot.process_asset(_s, cached_data[_s], km_ext=_km, current_capital=cfg.INITIAL_CAPITAL)
                    if _ad is None and _km is not None:
                        _ad = bot.process_asset(_s, cached_data[_s], current_capital=cfg.INITIAL_CAPITAL)
                    return _s, _lc, _ad, (_km is not None)

                with ThreadPoolExecutor(max_workers=min(4, len(to_retrain))) as px:
                    for _s, _lc, _ad, _used_km in px.map(_proc_one, to_retrain):
                        if _ad is not None:
                            _ad._rec_lc_ts = _lc
                            asset_cache[_s] = _ad
                            assets[_s] = _ad
                            if not _used_km and getattr(_ad, "km", None) is not None:
                                km_cache[_s] = {"km": _ad.km, "ts": time.time()}

            # 3. Generate & filter signals on the newly closed bar
            if assets:
                sigs = bot.deduplicate_signals(bot.build_signals(assets, mode="live"))
                if cfg.RULE_FILTER_ENABLED and sigs:
                    if not bot._RULE_THRESHOLDS:
                        bot.compute_rule_thresholds(assets)
                    sigs = bot.filter_signals_rules(sigs, assets)

                candidates = []
                for sig in sigs:
                    sym = str(sig.symbol)
                    ad = assets.get(sym)
                    if ad is None:
                        continue
                    ts_u = pd.Timestamp(sig.timestamp)
                    if ts_u.tz is None:
                        ts_u = ts_u.tz_localize("UTC")
                    key = f"{sym}|{int(ts_u.timestamp())}|{sig.action}"
                    if key in seen:
                        continue
                    bar_close_ep = float(ts_u.timestamp()) + float(tf_sec)
                    age_s = time.time() - bar_close_ep
                    if age_s > float(args.max_age_s):
                        seen[key] = time.time()
                        continue
                    candidates.append((int(ts_u.timestamp()), float(sig.score), sig, sym, ad, key))

                candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
                if int(args.maxcon) > 0 and len(candidates) > int(args.maxcon):
                    _total_c = len(candidates)
                    for _, _, _, _, _, _sk_key in candidates[int(args.maxcon):]:
                        seen[_sk_key] = time.time()
                    _save_seen(args.seen_file, seen)
                    candidates = candidates[:int(args.maxcon)]
                    print(f"[MaxCon] Selected top {len(candidates)}/{_total_c} opportunity(ies) by score.")

                for _, _, sig, sym, ad, key in candidates:

                    # Fetch live ticker price for the recommendation card
                    live_px = float(sig.price)
                    try:
                        tk = exchange.fetch_ticker(sym)
                        if float(tk.get("last") or 0) > 0:
                            live_px = float(tk["last"])
                    except Exception:
                        pass

                    if not args.use_tp_mult:
                        try:
                            _fi_r = int(getattr(sig, 'feat_idx', -1))
                            if 0 <= _fi_r < len(ad.geodesic_accel):
                                _tgt_move = float(bot.compute_geodesic_target(
                                    float(sig.price), float(ad.geodesic_accel[_fi_r]),
                                    float(ad.friction[_fi_r]), float(ad.delta_gap[_fi_r]), cfg,
                                ))
                                if _tgt_move > 0 and np.isfinite(_tgt_move):
                                    sig.tp1 = (float(sig.price) + _tgt_move) if sig.action == 'BUY' else max(1e-9, float(sig.price) - _tgt_move)
                        except Exception:
                            pass
                    rec_counter += 1
                    card, payload = _build_recommendation_card(
                        bot, exchange, sig, ad, live_px, rec_counter, cfg.INITIAL_CAPITAL
                    )
                    print("\n" + card + "\n")

                    try:
                        with open(args.cards_file, "a", encoding="utf-8") as cf:
                            cf.write(card + "\n\n")
                        with open(args.jsonl_file, "a", encoding="utf-8") as jf:
                            jf.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    except Exception as fe:
                        print(f"[Warn] save card failed: {fe}", file=sys.stderr)

                    if args.tg_token and args.tg_chat_id:
                        _send_telegram(args.tg_token, args.tg_chat_id, card)

                    seen[key] = time.time()
                    _save_seen(args.seen_file, seen)

        except KeyboardInterrupt:
            print("\n🛑 تم إيقاف بوت التوصيات يدوياً.")
            break
        except Exception as e:
            print(f"[Warn] cycle error: {e}", file=sys.stderr)
            time.sleep(5.0)

        # Wake right at next candle close (+0.5s) or poll interval
        now_w = time.time()
        next_close = ((int(now_w) // tf_sec) + 1) * tf_sec + 0.5
        wait_s = min(float(args.poll_secs), max(0.5, next_close - now_w))
        if (next_close - now_w) > float(args.poll_secs):
            wait_s = float(args.poll_secs)
        else:
            wait_s = max(0.2, next_close - now_w)
        time.sleep(max(0.1, wait_s - (time.time() - t0) if wait_s == float(args.poll_secs) else wait_s))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
