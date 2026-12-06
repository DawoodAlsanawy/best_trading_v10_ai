#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_phase1_hardening.py
-------------------------
Implements Phase-1 Live Hardening on:
  trading_published_pro_1h_fixed_LV_v4_Emarketable_v3.py

Includes:
  1. Per-symbol exchange MIN_NOTIONAL / min_qty + safe Recovery Floor
     (prevents $9 account lockup at 15% drawdown).
  2. GTX-Maker -5022 protection (clamps target inside best_bid/best_ask
     with bounded bps + fast single retry on race -5022).
  3. Off-close background refresher for KMeans, RuleFilter, and corr_cache
     + LIVE_KM_CACHE_HOURS=12.0 (keeps 300s entry window completely free).
  4. Dynamic STOP_LIMIT buffer + unfilled-SL market escalation + fast
     5s position sync near Partial-TP trigger.
  5. Single-instance OS file lock (flock), capital-aware live_peak reset,
     --reset-state, and --preflight diagnostic check.
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_1.py"
REQ_MARKER = "# ═══ [PARITY-PATCH-V1-APPLIED] ═══"
MARKER = "# ═══ [PHASE1-HARDENED-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_phase1_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has PHASE1-HARDENED-V1 applied.")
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

    # ── 1. Config: LIVE_KM_CACHE_HOURS=12.0 + Phase-1 hardening fields ──
    src = replace_once(
        src,
        "    LIVE_KM_CACHE_HOURS: float = 1.0      # reuse KMeans model unless K changes",
        "    LIVE_KM_CACHE_HOURS: float = 12.0     # reuse KMeans model; refreshed off-close in background",
        "config_km_cache_hours",
    )

    src = replace_once(
        src,
        "    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage\n\nCFG = Config()",
        """    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage
    # ══ [PHASE-1 LIVE HARDENING] ══
    LIVE_RECOVERY_FLOOR_ENABLED: bool = True    # Prevent small-account starvation on DD
    LIVE_RECOVERY_MAX_RISK_FRAC: float = 0.08   # Hard SL risk ceiling (8%) when bumping to min_notional
    LIVE_MAKER_CLAMP_MAX_BPS: float = 15.0      # Max bps clamp to best_bid/ask on GTX -5022 prevention
    LIVE_POS_SYNC_NEAR_PARTIAL_S: float = 5.0   # Fast sync interval when price nears partial TP
    LIVE_RULE_REFRESH_HOURS: float = 12.0       # Refresh rule-filter quantiles periodically
    LIVE_BG_REFRESH_ENABLED: bool = True        # Mid-candle background KMeans/Rule/Corr refresh

CFG = Config()""",
        "config_phase1_fields",
    )

    # ── 2. simulate_portfolio: recovery floor parity ──
    src = replace_once(
        src,
        """        not_ = qty * opt_px

        if not_ < CFG.MIN_NOTIONAL:
            continue""",
        """        not_ = qty * opt_px

        if not_ < CFG.MIN_NOTIONAL:
            _rec_ok = False
            if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= CFG.MIN_NOTIONAL * 1.02:
                _min_not_bt = CFG.MIN_NOTIONAL * 1.02
                _rec_qty = _min_not_bt / opt_px
                _rec_risk = _rec_qty * delta
                if _rec_risk <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):
                    qty = _rec_qty
                    not_ = _min_not_bt
                    risk_frac = _rec_risk / max(equity_base, 1e-9)
                    _rec_ok = True
            if not _rec_ok:
                continue""",
        "sim_recovery_floor_1",
    )

    src = replace_once(
        src,
        """        not_ = qty * eff_px

        if not_ < CFG.MIN_NOTIONAL: continue""",
        """        not_ = qty * eff_px

        if not_ < CFG.MIN_NOTIONAL:
            _rec_ok2 = False
            if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= CFG.MIN_NOTIONAL * 1.02:
                _min_not_bt2 = CFG.MIN_NOTIONAL * 1.02
                _rec_qty2 = _min_not_bt2 / eff_px
                if (_rec_qty2 * delta) <= equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08)):
                    qty = _rec_qty2
                    not_ = _min_not_bt2
                    _rec_ok2 = True
            if not _rec_ok2:
                continue""",
        "sim_recovery_floor_2",
    )

    # ── 3. _place_protective_orders: dynamic volatility-scaled STOP_LIMIT buffer ──
    src = replace_once(
        src,
        """        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))
        _sl_buf = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))""",
        """        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))
        _sl_buf_base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))
        _sb_pos = float(pos.get('_sigma_bar') or 0.0)
        _sl_buf = min(0.015, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base""",
        "prot_dynamic_sl_limit_buf",
    )

    # ── 4. place_pending_entry: GTX-Maker -5022 clamping + single race retry ──
    old_gtx_place = """        if not _use_mkt:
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
                return None"""

    new_gtx_place = """        if not _use_mkt:
            # Pure GTX Post-Only Maker path with -5022 anti-cross clamp + fast retry
            _gtx_target = float(target)
            _max_clamp_bps = float(getattr(CFG, 'LIVE_MAKER_CLAMP_MAX_BPS', 15.0))
            if _ob_bid <= 0.0 or _ob_ask <= 0.0:
                try:
                    _ob_g = exchange.fetch_order_book(sym, limit=5)
                    _ob_bid = float(_ob_g['bids'][0][0])
                    _ob_ask = float(_ob_g['asks'][0][0])
                except Exception:
                    pass
            _tick_g = _get_tick_size(exchange, sym) or (_gtx_target * 1e-5)

            def _clamp_gtx(_tgt, _bb, _ba):
                if _bb <= 0 or _ba <= 0:
                    return _tgt, True
                _c = _tgt
                if side == 'buy' and _tgt >= _ba:
                    _c = min(_bb, _ba - _tick_g)
                elif side == 'sell' and _tgt <= _bb:
                    _c = max(_ba, _bb + _tick_g)
                _drift_c = abs(_tgt - _c) / max(_tgt, 1e-12) * 1e4
                if _drift_c > _max_clamp_bps:
                    return _c, False
                return _c, True

            _gtx_target, _clamp_ok = _clamp_gtx(_gtx_target, _ob_bid, _ob_ask)
            if not _clamp_ok:
                log.info(
                    f"[Pending] {sym} GTX-Maker skip: price crossed beyond "
                    f"clamp cap ({_max_clamp_bps:.1f}bps)"
                )
                return None

            _o_ok = False
            for _gtx_try in range(2):
                try:
                    _t_snap = float(exchange.price_to_precision(sym, _gtx_target))
                    o = exchange.create_order(
                        sym, 'limit', side, qty, _t_snap,
                        params={'timeInForce': 'GTX'}
                    )
                    target = _t_snap
                    _o_ok = True
                    log.info(
                        f"[Pending] {sym} {sig.action} GTX-Maker "
                        f"@ {target:.6f} qty={qty:.6f}"
                    )
                    break
                except Exception as e:
                    _emsg_g = str(e)
                    if (_gtx_try == 0) and ("-5022" in _emsg_g or "post only" in _emsg_g.lower()):
                        try:
                            _ob_r = exchange.fetch_order_book(sym, limit=5)
                            _bb2 = float(_ob_r['bids'][0][0])
                            _ba2 = float(_ob_r['asks'][0][0])
                            _gtx_target, _ok2 = _clamp_gtx(_gtx_target, _bb2, _ba2)
                            if _ok2:
                                continue
                        except Exception:
                            pass
                    log.info(f"[Pending] {sym} GTX-Maker rejected @ {_gtx_target:.6f}: {e}")
                    return None
            if not _o_ok:
                return None"""

    src = replace_once(src, old_gtx_place, new_gtx_place, "place_pending_gtx_clamp")

    # ── 5. _lv_promote_pending_to_position: store _sigma_bar on position ──
    src = replace_once(
        src,
        """    # σ-scaled trailing params at entry
    trail_d, trail_a = (0.003, 0.004)
    try:
        ad = rec.get('ad_ref')
        entry_fi = int(rec.get('entry_fi') or 0)
        if ad is not None:
            trail_d, trail_a = compute_trail_params(ad, entry_fi)
    except Exception:
        pass""",
        """    # σ-scaled trailing params + volatility snapshot at entry
    trail_d, trail_a = (0.003, 0.004)
    _sigma_bar_pos = 0.01
    try:
        ad = rec.get('ad_ref')
        entry_fi = int(rec.get('entry_fi') or 0)
        if ad is not None:
            trail_d, trail_a = compute_trail_params(ad, entry_fi)
            if 0 <= entry_fi < len(ad.E_therm) and np.isfinite(ad.E_therm[entry_fi]):
                _sigma_bar_pos = float(ad.E_therm[entry_fi])
    except Exception:
        pass""",
        "promote_capture_sigma_bar",
    )

    src = replace_once(
        src,
        "        'trail_activate_frac': float(trail_a),",
        "        'trail_activate_frac': float(trail_a),\n        '_sigma_bar': float(_sigma_bar_pos),",
        "promote_store_sigma_bar",
    )

    # ── 6. _lv_manage_position: fast sync near Partial-TP trigger ──
    src = replace_once(
        src,
        """def _lv_manage_position(exchange, sym, pos, price, ad, state_file, open_pos_live, last_exit_time) -> str:
    now = time.time()
    try:
        if now - float(pos.get('_sync_ts', 0.0)) >= float(_lv_cfg('LIVE_POS_SYNC_S', 60.0)):""",
        """def _lv_manage_position(exchange, sym, pos, price, ad, state_file, open_pos_live, last_exit_time) -> str:
    now = time.time()
    try:
        _sync_iv = float(_lv_cfg('LIVE_POS_SYNC_S', 60.0))
        if pos.get('_broker_partial') and not pos.get('_partial_taken'):
            _e_px_s = float(pos.get('entry') or 0.0)
            _sd0_s = float(pos.get('sl_dist_initial') or 0.0)
            if _e_px_s > 0 and _sd0_s > 0:
                _pr_s = float(_lv_cfg('PARTIAL_TP_R', 1.5))
                _p_tgt_s = (_e_px_s + _sd0_s * _pr_s) if pos.get('action') == 'BUY' else (_e_px_s - _sd0_s * _pr_s)
                if abs(float(price) - _p_tgt_s) / max(_e_px_s, 1e-12) <= 0.006 or (
                    (pos.get('action') == 'BUY' and float(price) >= _p_tgt_s)
                    or (pos.get('action') == 'SELL' and float(price) <= _p_tgt_s)
                ):
                    _sync_iv = float(_lv_cfg('LIVE_POS_SYNC_NEAR_PARTIAL_S', 5.0))
        if now - float(pos.get('_sync_ts', 0.0)) >= _sync_iv:""",
        "lv_manage_fast_partial_sync",
    )

    # ── 7. Capital-aware live_peak load/save ──
    src = replace_once(
        src,
        """def _lv_load_peak(mode) -> float:
    try:
        with open(_lv_peak_path(mode)) as f:
            return float(json.load(f).get('peak') or 0.0)
    except Exception:
        return 0.0


def _lv_save_peak(mode, peak) -> None:
    _lv_save_state(_lv_peak_path(mode), {'peak': float(peak), 'ts': time.time()})""",
        """def _lv_load_peak(mode) -> float:
    try:
        with open(_lv_peak_path(mode)) as f:
            d = json.load(f)
        _saved_cap0 = d.get('initial_capital')
        _cur_cap0 = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or CFG.INITIAL_CAPITAL)
        if _saved_cap0 is not None and float(_saved_cap0) > 0 and _cur_cap0 > 0:
            if abs(float(_saved_cap0) - _cur_cap0) / max(_cur_cap0, 1e-9) > 0.25:
                log.warning(
                    f"[Peak] Capital changed (${float(_saved_cap0):.2f} -> ${_cur_cap0:.2f}) "
                    f"— resetting stale peak"
                )
                return 0.0
        return float(d.get('peak') or 0.0)
    except Exception:
        return 0.0


def _lv_save_peak(mode, peak) -> None:
    _cur_cap0 = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0) or CFG.INITIAL_CAPITAL)
    _lv_save_state(_lv_peak_path(mode), {
        'peak': float(peak),
        'initial_capital': _cur_cap0,
        'ts': time.time(),
    })""",
        "lv_peak_capital_aware",
    )

    # ── 8. Phase-1 Helpers (MinNotional, Single-Instance Lock, Preflight, BackgroundRefresher) ──
    phase1_helpers = """# ════════════════════════════════════════════════════════════════
# § 18.99  PHASE-1 LIVE HARDENING HELPERS
# ════════════════════════════════════════════════════════════════

_SYMBOL_MIN_COST_CACHE: Dict[str, Tuple[float, float]] = {}
_INSTANCE_LOCK_FH = None


def _get_symbol_min_limits(exchange, symbol: str, price: float) -> Tuple[float, float]:
    \"\"\"
    Returns (effective_min_notional_usd, min_amount) from exchange market limits.
    Includes a 2% safety buffer so precision rounding never trips Binance -4164.
    \"\"\"
    cost_min = float(getattr(CFG, 'MIN_NOTIONAL', 5.0))
    amt_min = 0.0
    if symbol in _SYMBOL_MIN_COST_CACHE:
        cost_min, amt_min = _SYMBOL_MIN_COST_CACHE[symbol]
    elif exchange is not None:
        try:
            mkt = exchange.market(symbol)
            lims = mkt.get('limits') or {}
            c_min = (lims.get('cost') or {}).get('min')
            a_min = (lims.get('amount') or {}).get('min')
            if c_min is not None and float(c_min) > 0:
                cost_min = max(cost_min, float(c_min))
            if a_min is not None and float(a_min) > 0:
                amt_min = float(a_min)
            _SYMBOL_MIN_COST_CACHE[symbol] = (cost_min, amt_min)
        except Exception:
            pass
    eff_min = max(float(CFG.MIN_NOTIONAL), cost_min, amt_min * max(price, 0.0)) * 1.02
    return float(eff_min), float(amt_min)


def _acquire_instance_lock(mode: str) -> bool:
    \"\"\"Prevents launching two live/testnet instances for the same mode.\"\"\"
    global _INSTANCE_LOCK_FH
    lock_path = f"qtt6_{mode}.lock"
    try:
        import fcntl
        fh = open(lock_path, "w")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        fh.write(f"{os.getpid()}\\n")
        fh.flush()
        _INSTANCE_LOCK_FH = fh
        return True
    except ImportError:
        return True
    except Exception as e:
        log.warning(f"[Lock] lock setup warning: {e}")
        return True


def _run_preflight_check(exchange, cfg) -> bool:
    \"\"\"Fast pre-flight health check before live/testnet trading.\"\"\"
    print("\\n" + "═" * 68)
    print(f"  🛫 QTT Pre-Flight Health Check [{cfg.mode.upper()}]")
    print("═" * 68)
    ok_all = True

    # 1. Time sync
    ts_ok = _check_time_sync(exchange, warn_threshold_s=2.0)
    print(f"  1. Time Sync (<2s)     : {'✅ OK' if ts_ok else '⚠ DRIFT > 2s'}")
    if not ts_ok:
        ok_all = False

    # 2. Balance & API auth
    cap_avail = float(cfg.LIVE_TRADING_CAPITAL or cfg.INITIAL_CAPITAL)
    try:
        bal = exchange.fetch_balance()
        free_b = float((bal.get('USDT') or {}).get('free') or 0.0)
        tot_b = float((bal.get('USDT') or {}).get('total') or 0.0)
        wallet_b = _lv_wallet_usdt(bal, fallback=free_b)
        print(f"  2. Exchange Balance    : ✅ wallet=${wallet_b:.2f}, free=${free_b:.2f}, total=${tot_b:.2f}")
        if not cfg.LIVE_TRADING_CAPITAL or cfg.LIVE_TRADING_CAPITAL <= 0:
            cap_avail = wallet_b
    except Exception as e:
        print(f"  2. Exchange Balance    : ❌ FAILED ({e})")
        return False

    # 3. Markets & MinNotional feasibility for current capital
    try:
        exchange.load_markets()
        syms = scan_top_assets(exchange, min(25, int(cfg.n_assets)))
        tks = exchange.fetch_tickers(syms[:15])
        tradable = 0
        blocked = []
        est_max_not = cap_avail * float(cfg.LEVERAGE_MIN)
        for s in syms[:15]:
            px = float((tks.get(s) or {}).get('last') or 0.0)
            if px <= 0:
                continue
            eff_min, _ = _get_symbol_min_limits(exchange, s, px)
            if est_max_not >= eff_min:
                tradable += 1
            else:
                blocked.append(f"{s}(min=${eff_min:.1f})")
        print(f"  3. MinNotional Check   : {tradable}/{len(syms[:15])} top symbols tradable "
              f"at ${cap_avail:.2f} × {cfg.LEVERAGE_MIN}x = ${est_max_not:.2f}")
        if blocked:
            print(f"     Skipped (too large) : {', '.join(blocked[:5])}")
        if tradable == 0:
            print("  ❌ WARNING: No symbols tradable at this capital/leverage!")
            ok_all = False
    except Exception as e:
        print(f"  3. Markets Check       : ⚠ {e}")

    # 4. Leverage tiers
    try:
        prefetch_all_leverage_tiers(exchange, ["BTC/USDT", "SOL/USDT"])
        print("  4. Leverage Tiers API  : ✅ OK")
    except Exception as e:
        print(f"  4. Leverage Tiers API  : ⚠ {e}")

    # 5. Webhook alert config
    wh = os.environ.get("QTT_ALERT_WEBHOOK", "").strip()
    print(f"  5. Alert Webhook       : {'✅ SET' if wh else '⚠ NOT SET (local alerts_<mode>.log only)'}")
    print("═" * 68 + "\\n")
    return ok_all


class _BackgroundRefresher:
    \"\"\"
    Mid-candle background refresher for KMeans models, RuleFilter quantiles,
    and correlation matrix so candle-close entry windows stay unobstructed.
    \"\"\"
    def __init__(self):
        self.th = None
        self.res = None
        self.last_km_ts = time.time()
        self.last_rule_ts = time.time()

    def maybe_start(self, cfg, cached_data, assets, cap_live, tf_sec_local) -> None:
        if not getattr(CFG, 'LIVE_BG_REFRESH_ENABLED', True):
            return
        if self.th is not None and self.th.is_alive():
            return
        if not cached_data or not assets:
            return

        now = time.time()
        # Only run safely away from candle close (at least 5m after open and 5m before close)
        sec_into_bar = now % max(tf_sec_local, 60)
        if tf_sec_local >= 1800 and (sec_into_bar < 300 or sec_into_bar > tf_sec_local - 300):
            return

        km_due = (now - self.last_km_ts) >= float(getattr(CFG, 'LIVE_KM_CACHE_HOURS', 12.0)) * 1800.0
        rule_due = CFG.RULE_FILTER_ENABLED and (
            (now - self.last_rule_ts) >= float(getattr(CFG, 'LIVE_RULE_REFRESH_HOURS', 12.0)) * 3600.0
        )
        if not (km_due or rule_due):
            return

        snap_dfs = {s: df.copy() for s, df in cached_data.items() if df is not None and len(df) >= 200}
        snap_assets = dict(assets)
        cap_snap = float(cap_live)

        def _job():
            out = {'km': {}, 'rule': None, 'corr': None, 'km_done': False, 'rule_done': False}
            try:
                if km_due:
                    for _s, _df in snap_dfs.items():
                        try:
                            _ad = process_asset(_s, _df, current_capital=cap_snap)
                            if _ad is not None and getattr(_ad, 'km', None) is not None:
                                out['km'][_s] = {'km': _ad.km, 'k': int(_ad.dynamic_k), 'ts': time.time()}
                                snap_assets[_s] = _ad
                        except Exception:
                            pass
                    out['km_done'] = True
                if rule_due and snap_assets:
                    # Compute fresh rule quantiles locally without mutating global mid-run
                    rvol24_v, dh_v, tfs_v, rp_v = [], [], [], []
                    for _s, _ad in snap_assets.items():
                        try:
                            closes = _ad.closes
                            n = len(closes)
                            _end = min(n, int(getattr(_ad, 'feat_start', 0)) + int(getattr(_ad, 'train_end', n)))
                            for ci in range(100, _end, 10):
                                w = closes[ci-100: ci+1]
                                rvol24_v.append(float(np.std(np.diff(np.log(np.maximum(w, 1e-12))))))
                                h20 = float(np.max(_ad.highs[ci-20: ci+1]))
                                dh_v.append((float(closes[ci]) - h20) / float(closes[ci]))
                                sigs_20 = [np.sign(closes[ci-k] - closes[ci-k-60]) for k in range(20) if ci-k >= 60]
                                if len(sigs_20) >= 5:
                                    tfs_v.append(float(np.std(sigs_20)))
                                l20 = float(np.min(_ad.lows[ci-20: ci+1]))
                                rp_v.append((float(closes[ci]) - l20) / (h20 - l20 + 1e-12))
                        except Exception:
                            continue
                    if rvol24_v:
                        out['rule'] = {
                            'rvol24': (float(np.quantile(rvol24_v, CFG.RULE_REJECT_RVOL24_PCT)), None),
                            'dist_high': (None, float(np.quantile(dh_v, CFG.RULE_REJECT_DIST_HIGH_PCT))),
                            'tf_std': (None, float(np.quantile(tfs_v, CFG.RULE_REJECT_TF_STD_PCT))) if tfs_v else (None, 0.0),
                            'range_pos': (None, float(np.quantile(rp_v, CFG.RULE_REJECT_RANGE_POS_PCT))),
                        }
                        out['rule_done'] = True
                if km_due and snap_assets:
                    out['corr'] = precompute_correlations(snap_assets)
                self.res = out
            except Exception as e:
                log.debug(f"[BG-Refresh] job failed: {e}")

        self.th = _th2.Thread(target=_job, daemon=True, name="bg-km-rule-refresh")
        self.th.start()
        log.info("🔄 [BG-Refresh] Mid-candle KMeans/Rule refresh started in background")

    def poll(self, corr_cache: Dict) -> None:
        if self.th is None or self.th.is_alive():
            return
        self.th = None
        out = self.res
        self.res = None
        if not out:
            return
        if out.get('km_done') and out.get('km'):
            _LIVE_KM_CACHE.update(out['km'])
            self.last_km_ts = time.time()
            log.info(f"[BG-Refresh] Updated KMeans models for {len(out['km'])} symbols")
        if out.get('rule_done') and out.get('rule'):
            _RULE_THRESHOLDS.update(out['rule'])
            self.last_rule_ts = time.time()
            log.info("[BG-Refresh] Refreshed RuleFilter thresholds")
        if out.get('corr'):
            corr_cache.clear()
            corr_cache.update(out['corr'])


_BG_REFRESH = _BackgroundRefresher()


def run_live(cfg, exchange):"""

    src = replace_once(src, "def run_live(cfg, exchange):", phase1_helpers, "inject_phase1_helpers")

    # ── 9. run_live: poll BackgroundRefresher + SL-Gap-Escalation + MinNotional/RecoveryFloor ──
    src = replace_once(
        src,
        """            # تحديث دوري لقائمة الأزواج لتجنب جمود السيولة""",
        """            # ══ [PHASE-1] Mid-candle background KMeans & RuleFilter refresh ══
            try:
                _BG_REFRESH.poll(corr_cache)
                if 'assets' in dir() and assets:
                    _BG_REFRESH.maybe_start(
                        cfg, cached_data, assets,
                        cap_live if 'cap_live' in dir() else cfg.INITIAL_CAPITAL,
                        CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600,
                    )
            except Exception as _bge:
                log.debug(f"[BG-Refresh] poll failed: {_bge}")

            # تحديث دوري لقائمة الأزواج لتجنب جمود السيولة""",
        "run_live_bg_refresh_hook",
    )

    src = replace_once(
        src,
        """                        if not result['filled_qty'] or result['filled_qty'] <= 0:
                            log.warning(
                                f"⚠️ [Exit] {sym} no fill "
                                f"({result['reason']}) — position stays, "
                                f"protective orders INTACT on exchange"
                            )
                            # NO cancel. NO restore. Orders were never touched.
                            continue""",
        """                        if not result['filled_qty'] or result['filled_qty'] <= 0:
                            if 'Emergency SL' in rsn:
                                pos['_sl_unfilled_cnt'] = int(pos.get('_sl_unfilled_cnt', 0)) + 1
                                if pos['_sl_unfilled_cnt'] >= 2:
                                    log.critical(
                                        f"🚨 [SL-Gap-Escalation] {sym} unfilled twice — "
                                        f"forcing market close"
                                    )
                                    try:
                                        _o_em = exchange.create_order(
                                            sym, 'market', s, pos['qty'], None,
                                            params={'reduceOnly': True},
                                        )
                                        _v_em = verify_fill(exchange, _o_em['id'], sym, timeout_s=2.0)
                                        exec_price = _v_em['avg_price'] if _v_em and _v_em['filled'] else price
                                        exit_reason = f"{rsn} (gap_market_escalation)"
                                        _exit_ok = True
                                    except Exception as _em_e:
                                        log.error(f"[SL-Gap-Escalation] {sym} failed: {_em_e}")
                            if not _exit_ok:
                                log.warning(
                                    f"⚠️ [Exit] {sym} no fill "
                                    f"({result['reason']}) — position stays, "
                                    f"protective orders INTACT on exchange"
                                )
                                continue""",
        "run_live_sl_gap_escalation",
    )

    old_live_sizing = """                    max_notional = min(cap_live, float(_LV_STATE.get('free', cap_live))) * dynamic_leverage
                    qty_leverage_based = max_notional / lmt

                    qty = min(qty_risk_based, qty_leverage_based)

                    # ══ [NOTIONAL CAP] ══
                    qty = cap_notional(qty, lmt)

                    if qty * lmt < cfg.MIN_NOTIONAL:
                        continue"""

    new_live_sizing = """                    max_notional = min(cap_live, float(_LV_STATE.get('free', cap_live))) * dynamic_leverage
                    _eff_min_not, _ = _get_symbol_min_limits(exchange, sym, lmt)
                    if max_notional < _eff_min_not:
                        log.info(
                            f"[MinNotional] {sym} skip: max_notional=${max_notional:.2f} "
                            f"< exchange_min=${_eff_min_not:.2f}"
                        )
                        continue

                    qty_leverage_based = max_notional / lmt
                    qty = min(qty_risk_based, qty_leverage_based)

                    # ══ [NOTIONAL CAP] ══
                    qty = cap_notional(qty, lmt)

                    if qty * lmt < _eff_min_not:
                        _rec_ok_lv = False
                        if getattr(CFG, 'LIVE_RECOVERY_FLOOR_ENABLED', True) and max_notional >= _eff_min_not:
                            _rec_q = _eff_min_not / lmt
                            _rec_risk_lv = _rec_q * delta
                            _max_rec_risk = equity_base * float(getattr(CFG, 'LIVE_RECOVERY_MAX_RISK_FRAC', 0.08))
                            if _rec_risk_lv <= _max_rec_risk:
                                qty = _rec_q
                                risk_frac = _rec_risk_lv / max(equity_base, 1e-9)
                                _rec_ok_lv = True
                                log.info(
                                    f"[RecoverySize] {sym} bumped notional to ${_eff_min_not:.2f} "
                                    f"(risk={risk_frac*100:.2f}% <= {CFG.LIVE_RECOVERY_MAX_RISK_FRAC*100:.1f}%)"
                                )
                        if not _rec_ok_lv:
                            log.info(
                                f"[MinNotional] {sym} skip: notional=${qty*lmt:.2f} < "
                                f"min=${_eff_min_not:.2f}"
                            )
                            continue"""

    src = replace_once(src, old_live_sizing, new_live_sizing, "run_live_min_notional_recovery")

    # ── 10. main(): CLI flags (--preflight, --reset-state, --km-cache-hours, --no-recovery-floor) + flock ──
    src = replace_once(
        src,
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    args = p.parse_args()""",
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    p.add_argument("--preflight", action="store_true",
                   help="[Phase-1] Run pre-flight API/balance/MinNotional diagnostics and exit")
    p.add_argument("--reset-state", action="store_true",
                   help="[Phase-1] Reset peak/consumed/meta state files for current mode")
    p.add_argument("--km-cache-hours", type=float, default=None,
                   help="[Phase-1] KMeans model reuse hours in live (default: 12.0)")
    p.add_argument("--maker-clamp-bps", type=float, default=None,
                   help="[Phase-1] Max bps clamp to best_bid/ask for GTX -5022 guard (default: 15.0)")
    p.add_argument("--no-recovery-floor", action="store_true",
                   help="[Phase-1] Disable small-account recovery min-notional floor")
    args = p.parse_args()""",
        "main_cli_phase1",
    )

    src = replace_once(
        src,
        """    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)""",
        """    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)
    if getattr(args, "km_cache_hours", None) is not None:
        CFG.LIVE_KM_CACHE_HOURS = float(args.km_cache_hours)
    if getattr(args, "maker_clamp_bps", None) is not None:
        CFG.LIVE_MAKER_CLAMP_MAX_BPS = float(args.maker_clamp_bps)
    if getattr(args, "no_recovery_floor", False):
        CFG.LIVE_RECOVERY_FLOOR_ENABLED = False
    if getattr(args, "reset_state", False):
        for _sf in (
            f"live_peak_{CFG.mode}.json",
            f"live_consumed_signals_{CFG.mode}.json",
            f"pending_orders_{CFG.mode}.json",
            f"symbol_meta_{CFG.mode}.json",
        ):
            if os.path.exists(_sf):
                try:
                    os.remove(_sf)
                    log.info(f"[ResetState] removed {_sf}")
                except Exception as _re:
                    log.warning(f"[ResetState] failed {_sf}: {_re}")""",
        "main_wire_phase1_opts",
    )

    src = replace_once(
        src,
        """    if CFG.mode == "testnet":
        # تم تحديث الدالة لتدعم خوادم Demo Trading الجديدة الخاصة بـ Binance
        exchange.enable_demo_trading(True) 

    run_live(CFG, exchange)""",
        """    if CFG.mode == "testnet":
        # تم تحديث الدالة لتدعم خوادم Demo Trading الجديدة الخاصة بـ Binance
        exchange.enable_demo_trading(True)

    if getattr(args, "preflight", False):
        _run_preflight_check(exchange, CFG)
        return

    if not _acquire_instance_lock(CFG.mode):
        log.error(f"[Lock] Another QTT instance is already running in mode={CFG.mode}! Exiting.")
        return

    run_live(CFG, exchange)""",
        "main_preflight_and_lock",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Apply Phase-1 Live Hardening to v3"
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
        b = os.path.basename(args.target) + ".bak_before_phase1_"
        baks = sorted(f for f in os.listdir(d) if f.startswith(b))
        if not baks:
            print("ERROR: No Phase-1 backup found.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(d, baks[-1])
        shutil.copy2(latest, args.target)
        print(f"Restored {args.target} from {latest}")
        return

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_phase1_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Phase-1 anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_before_phase1_{ts}"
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
