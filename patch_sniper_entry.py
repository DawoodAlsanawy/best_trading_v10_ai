#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_sniper_entry.py
---------------------
Applies the Quantum Sniper Execution Engine (Order Book Shield + 1m/5m
Sub-bar Timing + Backtest Volume-Rejection Proxy) cleanly on top of:
  trading_published_pro_1h_fixed_LV_v4_Emarketable.py
  (with ENTRY-CANDLE-WINDOW-V1-APPLIED)

Supports:
  python patch_sniper_entry.py --dry-run
  python patch_sniper_entry.py
  python patch_sniper_entry.py --restore
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_E1h_sniper.py"
REQ_MARKER = "# ═══ [ENTRY-CANDLE-WINDOW-V1-APPLIED] ═══"
MARKER = "# ═══ [SNIPER-ENTRY-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_sniper_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has SNIPER-ENTRY-V1 applied.")
    if REQ_MARKER not in src:
        raise RuntimeError(
            "Expected ENTRY-CANDLE-WINDOW-V1-APPLIED in target file first."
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
        "    ENTRY_CANDLE_FILTER_BACKTEST: bool = True     # Also bound backtest sub-bar fills\n\nCFG = Config()",
        """    ENTRY_CANDLE_FILTER_BACKTEST: bool = True     # Also bound backtest sub-bar fills
    # ══ [SNIPER ENTRY ENGINE — Order Book Shield + 1m/5m Sub-Bar Timing] ══
    SNIPER_ENTRY_ENABLED: bool = True
    SNIPER_BOOK_LIMIT: int = 500                  # Binance L2 depth levels (weight=10)
    SNIPER_MIN_SHIELD_RATIO: float = 1.25         # [SL,Entry] liquidity / [Entry,TP_dist]
    SNIPER_WALL_MULT: float = 2.2                 # Bin >= 2.2x median counts as wall
    SNIPER_MAGNET_MULT: float = 1.6               # Wall behind SL > 1.6x shield = magnet trap
    SNIPER_CEILING_MULT: float = 2.5              # Wall in front <= 0.35*SL_dist = ceiling trap
    SNIPER_PERSIST_POLLS: int = 2                 # Anti-spoofing: consecutive snapshots >= 2
    SNIPER_SPOOF_DROP_FRAC: float = 0.40          # >40% sudden shield drop resets persistence
    SNIPER_MIN_IMBALANCE: float = -0.10           # Near-touch imbalance floor for jumps
    SNIPER_OFI_BLOCK: float = 0.35                # Strong adverse OFI blocks BUY/SELL
    SNIPER_MAX_CHASE_SIGMA: float = 1.8           # Abort if price already chased > 1.8*sigma
    SNIPER_MAX_EVAL_PER_CYCLE: int = 4            # Rate-limit cap per 5s poll
    SNIPER_QUEUE_CAP: int = 20                    # Max simultaneous sniper candidates
    SNIPER_5M_LOOKBACK: int = 48                  # 4h of 5m sub-bars for structural shield
    SNIPER_1M_LOOKBACK: int = 15                  # 15m of 1m sub-bars for live trigger
    SNIPER_REQUIRE_STRICT_TRIGGER: bool = True    # If no shielded trigger in 1h, skip trade
    SNIPER_FETCH_TRADES: bool = True              # Fetch recent tape for intensity/aggression

CFG = Config()""",
        "config_fields",
    )

    # ── 2. _align_subbars_full helper (backwards-compatible) ──
    src = replace_once(
        src,
        """    except Exception as e:
        log.warning(f"[SubBars] align failed: {e}")
    return sub_highs, sub_lows, sub_closes""",
        """    except Exception as e:
        log.warning(f"[SubBars] align failed: {e}")
    return sub_highs, sub_lows, sub_closes


def _align_subbars_full(main_index, sub_df, sub_per_main, tf_sec):
    \"\"\"
    Extended sub-bar aligner returning (highs, lows, closes, opens, volumes).
    \"\"\"
    n = len(main_index)
    sh = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sl = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sc = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    so = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sv = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    if sub_df is None or len(sub_df) == 0 or sub_per_main <= 0:
        return sh, sl, sc, so, sv
    try:
        sub_ts_ns = sub_df.index.asi8
        v_h = sub_df['High'].values.astype(np.float64)
        v_l = sub_df['Low'].values.astype(np.float64)
        v_c = sub_df['Close'].values.astype(np.float64)
        v_o = sub_df['Open'].values.astype(np.float64)
        v_v = sub_df['Volume'].values.astype(np.float64)
        main_ns = main_index.asi8
        tf_ns = int(tf_sec * 1_000_000_000)
        _m = len(sub_ts_ns)
        _lo_arr = np.searchsorted(sub_ts_ns, main_ns, side='left')
        _hi_arr = np.searchsorted(sub_ts_ns, main_ns + tf_ns, side='left')
        _counts = np.minimum(_hi_arr - _lo_arr, sub_per_main)
        _max_k = int(min(int(_counts.max()), sub_per_main)) if len(_counts) > 0 else 0
        for _k in range(_max_k):
            _mask = _counts > _k
            if not _mask.any():
                continue
            _src_idx = _lo_arr[_mask] + _k
            _valid_2 = _src_idx < _m
            if not _valid_2.all():
                _mask_idx = np.where(_mask)[0][_valid_2]
                _src_idx = _src_idx[_valid_2]
            else:
                _mask_idx = np.where(_mask)[0]
            sh[_mask_idx, _k] = v_h[_src_idx]
            sl[_mask_idx, _k] = v_l[_src_idx]
            sc[_mask_idx, _k] = v_c[_src_idx]
            so[_mask_idx, _k] = v_o[_src_idx]
            sv[_mask_idx, _k] = v_v[_src_idx]
    except Exception as e:
        log.warning(f"[SubBarsFull] align failed: {e}")
    return sh, sl, sc, so, sv""",
        "align_subbars_full",
    )

    # ── 3. AssetData & OpenPosition fields + process_asset wiring ──
    src = replace_once(
        src,
        '''    sub_closes: Optional[np.ndarray] = None
    sub_per_main: int = 0
    sub_tf: str = ""''',
        '''    sub_closes: Optional[np.ndarray] = None
    sub_per_main: int = 0
    sub_tf: str = ""
    sub_opens:  Optional[np.ndarray] = None
    sub_volumes: Optional[np.ndarray] = None''',
        "asset_data_sub_fields",
    )

    src = replace_once(
        src,
        "    _signal_sl_above_beesc: bool = False   # [Signal-SL] BEEsc disabled flag",
        """    _signal_sl_above_beesc: bool = False   # [Signal-SL] BEEsc disabled flag
    entry_is_taker: bool = False           # [SNIPER-V1]""",
        "open_position_taker_field",
    )

    src = replace_once(
        src,
        """    _sub_h, _sub_l, _sub_c = None, None, None
    _sub_pm = 0
    _sub_tf_name = ""
    if (getattr(CFG, 'SUBBARS_ENABLED', True)
            and sub_df is not None and len(sub_df) > 0):
        _sub_tf_name = _get_subbars_tf(CFG.timeframe) or ""
        if _sub_tf_name:
            _sub_pm = _sub_per_main(CFG.timeframe, _sub_tf_name)
            if _sub_pm >= 2:
                _sub_h, _sub_l, _sub_c = _align_subbars(
                    ts, sub_df, _sub_pm, int(CFG.TF_SECONDS)
                )""",
        """    _sub_h, _sub_l, _sub_c, _sub_o, _sub_v = None, None, None, None, None
    _sub_pm = 0
    _sub_tf_name = ""
    if (getattr(CFG, 'SUBBARS_ENABLED', True)
            and sub_df is not None and len(sub_df) > 0):
        _sub_tf_name = _get_subbars_tf(CFG.timeframe) or ""
        if _sub_tf_name:
            _sub_pm = _sub_per_main(CFG.timeframe, _sub_tf_name)
            if _sub_pm >= 2:
                _sub_h, _sub_l, _sub_c, _sub_o, _sub_v = _align_subbars_full(
                    ts, sub_df, _sub_pm, int(CFG.TF_SECONDS)
                )""",
        "process_asset_align_call",
    )

    src = replace_once(
        src,
        """        sub_closes=_sub_c,
        sub_per_main=_sub_pm,
        sub_tf=_sub_tf_name,
    )""",
        """        sub_closes=_sub_c,
        sub_per_main=_sub_pm,
        sub_tf=_sub_tf_name,
        sub_opens=_sub_o,
        sub_volumes=_sub_v,
    )""",
        "process_asset_return_fields",
    )

    src = replace_once(
        src,
        """        f"LEVBASE={cfg.LEVERAGE_BASE}|LEVMIN={cfg.LEVERAGE_MIN}|"
        f"LEVMAX={cfg.LEVERAGE_MAX}"
    )""",
        """        f"LEVBASE={cfg.LEVERAGE_BASE}|LEVMIN={cfg.LEVERAGE_MIN}|"
        f"LEVMAX={cfg.LEVERAGE_MAX}|SUBV=2"
    )""",
        "asset_cache_key_bump",
    )

    # ── 4. Inject Sniper Engine Core (Backtest + Live) right before _REV_ENTRY_SUB ──
    sniper_engine_code = """# ════════════════════════════════════════════════════════════════
# § 14.48  QUANTUM SNIPER ENGINE (Order Book Shield + 1m/5m Sub-bars)
# ════════════════════════════════════════════════════════════════

_SNIPER_ENTRY_SUB: Dict[Tuple[str, int], int] = {}
_SNIPER_QUEUE: Dict[str, Dict] = {}
_SNIPER_QUEUE_PATH: str = ""
_SNIPER_MICRO: Dict[str, "MicroTracker"] = {}
_SNIPER_BOOK_HIST: Dict[str, Dict] = {}
_SNIPER_OHLCV_CACHE: Dict[Tuple[str, str], Dict] = {}


def _sniper_5m_shield_metrics(o_arr, h_arr, l_arr, c_arr, v_arr,
                              action: str, entry_px: float,
                              sl_dist: float) -> Dict:
    \"\"\"
    Structural liquidity/rejection shield inside [SL, Entry] using closed 5m bars.
    Works identically in Backtest (via sub_*) and Live (via cached 5m OHLCV).
    \"\"\"
    out = {
        'shield_ok': False,
        'magnet_trap': False,
        'ceiling_trap': False,
        'shield_score': 0.0,
        'magnet_score': 0.0,
        'ceiling_score': 0.0,
    }
    try:
        n = len(c_arr)
        if n < 12 or entry_px <= 0 or sl_dist <= 0:
            return out

        v_valid = v_arr[np.isfinite(v_arr) & (v_arr > 0)]
        med_v = float(np.median(v_valid)) if len(v_valid) >= 5 else 1.0
        if med_v <= 0:
            med_v = 1.0

        sl_px = (entry_px - sl_dist) if action == "BUY" else (entry_px + sl_dist)
        sh_lo = min(sl_px, entry_px) + 0.05 * sl_dist
        sh_hi = max(sl_px, entry_px) - 0.05 * sl_dist

        shield_score = 0.0
        magnet_score = 0.0
        ceiling_score = 0.0

        for i in range(1, n - 1):
            hi, lo, cl, op, vo = (
                float(h_arr[i]), float(l_arr[i]), float(c_arr[i]),
                float(o_arr[i]), float(v_arr[i])
            )
            if not (np.isfinite(hi) and np.isfinite(lo) and np.isfinite(cl) and np.isfinite(op)):
                continue
            rng = max(hi - lo, 1e-12)
            vol_r = min(vo / med_v, 5.0)
            age_decay = float(np.exp(-(n - 1 - i) / 32.0))

            if action == "BUY":
                l_wick = min(op, cl) - lo
                is_rej = (l_wick >= 0.35 * rng) or (lo < l_arr[i - 1] and lo < l_arr[i + 1])
                if is_rej:
                    strength = vol_r * (1.0 + l_wick / rng) * age_decay
                    if sh_lo <= lo <= sh_hi:
                        shield_score += strength
                    elif (sl_px - 0.55 * sl_dist) <= lo < sl_px:
                        magnet_score += strength
                # Resistance rejection above entry (ceiling)
                u_wick = hi - max(op, cl)
                if (u_wick >= 0.40 * rng or (hi > h_arr[i - 1] and hi > h_arr[i + 1])):
                    if entry_px < hi <= entry_px + 0.35 * sl_dist:
                        ceiling_score += vol_r * (1.0 + u_wick / rng) * age_decay
            else:
                u_wick = hi - max(op, cl)
                is_rej = (u_wick >= 0.35 * rng) or (hi > h_arr[i - 1] and hi > h_arr[i + 1])
                if is_rej:
                    strength = vol_r * (1.0 + u_wick / rng) * age_decay
                    if sh_lo <= hi <= sh_hi:
                        shield_score += strength
                    elif sl_px < hi <= (sl_px + 0.55 * sl_dist):
                        magnet_score += strength
                l_wick = min(op, cl) - lo
                if (l_wick >= 0.40 * rng or (lo < l_arr[i - 1] and lo < l_arr[i + 1])):
                    if (entry_px - 0.35 * sl_dist) <= lo < entry_px:
                        ceiling_score += vol_r * (1.0 + l_wick / rng) * age_decay

        out['shield_score'] = float(shield_score)
        out['magnet_score'] = float(magnet_score)
        out['ceiling_score'] = float(ceiling_score)
        out['magnet_trap'] = bool(magnet_score > 1.6 * max(shield_score, 0.5))
        out['ceiling_trap'] = bool(ceiling_score > 1.5 * max(shield_score, 0.8))
        out['shield_ok'] = bool(shield_score >= 0.8 and not out['magnet_trap'] and not out['ceiling_trap'])
    except Exception:
        pass
    return out


def _sniper_subbar_trigger(o_arr, h_arr, l_arr, c_arr, v_arr,
                           action: str) -> Tuple[bool, str, bool]:
    \"\"\"
    Returns (triggered, mode, still_sliding) on the latest closed short-TF bar.
      mode in {'jump', 'exhaust', ''}
    \"\"\"
    try:
        n = len(c_arr)
        if n < 4:
            return False, "", False
        o1, h1, l1, c1, v1 = (
            float(o_arr[-1]), float(h_arr[-1]), float(l_arr[-1]),
            float(c_arr[-1]), float(v_arr[-1])
        )
        o2, h2, l2, c2 = (
            float(o_arr[-2]), float(h_arr[-2]), float(l_arr[-2]), float(c_arr[-2])
        )
        if not all(np.isfinite(x) for x in (o1, h1, l1, c1, h2, l2, c2)):
            return False, "", False
        rng1 = max(h1 - l1, 1e-12)
        body1 = abs(c1 - o1)
        v_prev = v_arr[:-1]
        v_prev = v_prev[np.isfinite(v_prev) & (v_prev > 0)]
        med_v = float(np.median(v_prev)) if len(v_prev) >= 3 else max(v1, 1.0)
        vol_ratio = v1 / max(med_v, 1e-12)

        if action == "BUY":
            close_pos = (c1 - l1) / rng1
            l_wick = min(o1, c1) - l1
            still_sliding = (c1 < o1) and (close_pos < 0.35) and (c1 < l2)
            jump_bar = (c1 > o1) and (c1 > h2) and (close_pos >= 0.58)
            exhaust_bar = (
                ((l_wick >= 1.2 * max(body1, 0.15 * rng1)) and (close_pos >= 0.52) and (vol_ratio >= 1.05 or c1 > o1))
                or ((c2 < o2) and (c1 > o1) and (c1 >= (o2 + c2) * 0.5) and close_pos >= 0.55)
            )
        else:
            close_pos = (h1 - c1) / rng1
            u_wick = h1 - max(o1, c1)
            still_sliding = (c1 > o1) and (close_pos < 0.35) and (c1 > h2)
            jump_bar = (c1 < o1) and (c1 < l2) and (close_pos >= 0.58)
            exhaust_bar = (
                ((u_wick >= 1.2 * max(body1, 0.15 * rng1)) and (close_pos >= 0.52) and (vol_ratio >= 1.05 or c1 < o1))
                or ((c2 > o2) and (c1 < o1) and (c1 <= (o2 + c2) * 0.5) and close_pos >= 0.55)
            )

        if still_sliding:
            return False, "", True
        if jump_bar:
            return True, "jump", False
        if exhaust_bar:
            return True, "exhaust", False
        return False, "", False
    except Exception:
        return False, "", False


def _sniper_bt_find_fill(ad, sig, cfg):
    \"\"\"
    Backtest simulation of Quantum Sniper Entry on 5m sub-bars within
    ENTRY_CANDLE_MAX_OPEN_AGE_S. Zero look-ahead.
    \"\"\"
    n_bars = len(ad.closes)
    first_bar = int(sig.close_idx) + 1
    if first_bar >= n_bars:
        return None

    # Fallback to immediate bar-close taker if sub-bars unavailable
    if (ad.sub_highs is None or ad.sub_lows is None or ad.sub_closes is None
            or getattr(ad, 'sub_opens', None) is None
            or getattr(ad, 'sub_volumes', None) is None
            or ad.sub_per_main < 2):
        _px0 = float(ad.closes[sig.close_idx])
        return ('SNIPER', first_bar, _px0) if _px0 > 0 else None

    _tf_s = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
    _sub_pm = int(ad.sub_per_main)
    _sub_s = max(1, int(_tf_s // max(_sub_pm, 1)))
    _win_s = float(getattr(cfg, 'ENTRY_CANDLE_MAX_OPEN_AGE_S', 3600.0) or 0.0)
    if getattr(cfg, 'ENTRY_CANDLE_FILTER_ENABLED', True) and _win_s > 0.0:
        _max_sub = max(1, min(_sub_pm, int(np.floor(_win_s / _sub_s))))
    else:
        _max_sub = _sub_pm

    _lb_5m = int(getattr(cfg, 'SNIPER_5M_LOOKBACK', 48))
    _start_hist = max(0, first_bar - max(2, int(np.ceil(_lb_5m / _sub_pm)) + 1))

    # Flatten history up to first_bar - 1, plus first_bar's sub-bars
    h_pre = ad.sub_highs[_start_hist:first_bar].reshape(-1)
    l_pre = ad.sub_lows[_start_hist:first_bar].reshape(-1)
    c_pre = ad.sub_closes[_start_hist:first_bar].reshape(-1)
    o_pre = ad.sub_opens[_start_hist:first_bar].reshape(-1)
    v_pre = ad.sub_volumes[_start_hist:first_bar].reshape(-1)
    valid_pre = np.isfinite(c_pre) & np.isfinite(h_pre) & np.isfinite(l_pre)
    h_pre, l_pre, c_pre, o_pre, v_pre = (
        h_pre[valid_pre], l_pre[valid_pre], c_pre[valid_pre],
        o_pre[valid_pre], v_pre[valid_pre]
    )

    _orig_sl_dist = abs(float(sig.price) - float(sig.sl))
    _max_sl_frac = float(getattr(cfg, 'MAX_SL_FRAC', 0.015)) * float(getattr(cfg, 'SL_WIDEN_MULT', 1.0))
    _p_sig_close = float(ad.closes[int(sig.close_idx)])
    _fi = int(sig.feat_idx)
    _sigma = float(ad.E_therm[_fi]) if 0 <= _fi < len(ad.E_therm) else 0.01
    if not np.isfinite(_sigma) or _sigma <= 1e-6:
        _sigma = 0.01
    _max_chase = float(getattr(cfg, 'SNIPER_MAX_CHASE_SIGMA', 1.8)) * _sigma * _p_sig_close

    for j in range(_max_sub):
        ch = float(ad.sub_highs[first_bar, j])
        cl = float(ad.sub_lows[first_bar, j])
        cc = float(ad.sub_closes[first_bar, j])
        co = float(ad.sub_opens[first_bar, j])
        cv = float(ad.sub_volumes[first_bar, j])
        if not (np.isfinite(ch) and np.isfinite(cl) and np.isfinite(cc) and np.isfinite(co)):
            continue

        # Append closed sub-bar j strictly (no future look-ahead)
        h_cur = np.append(h_pre, ad.sub_highs[first_bar, :j + 1])
        l_cur = np.append(l_pre, ad.sub_lows[first_bar, :j + 1])
        c_cur = np.append(c_pre, ad.sub_closes[first_bar, :j + 1])
        o_cur = np.append(o_pre, ad.sub_opens[first_bar, :j + 1])
        v_cur = np.append(v_pre, ad.sub_volumes[first_bar, :j + 1])

        # Abort if broken or chased too far
        if sig.action == "BUY":
            if (cc - _p_sig_close) > _max_chase:
                return None
            if (_p_sig_close - cc) > 3.0 * _sigma * _p_sig_close:
                return None
        else:
            if (_p_sig_close - cc) > _max_chase:
                return None
            if (cc - _p_sig_close) > 3.0 * _sigma * _p_sig_close:
                return None

        _sl_d = min(_orig_sl_dist, cc * _max_sl_frac)
        if _sl_d <= 1e-12:
            continue

        _sh_m = _sniper_5m_shield_metrics(
            o_cur[-_lb_5m:], h_cur[-_lb_5m:], l_cur[-_lb_5m:],
            c_cur[-_lb_5m:], v_cur[-_lb_5m:],
            sig.action, cc, _sl_d
        )
        _trig, _tmode, _sliding = _sniper_subbar_trigger(
            o_cur[-10:], h_cur[-10:], l_cur[-10:], c_cur[-10:], v_cur[-10:],
            sig.action
        )
        if _sliding or not _trig:
            continue
        if _sh_m['magnet_trap'] or _sh_m['ceiling_trap']:
            continue
        if not _sh_m['shield_ok']:
            # Allow jump only if clean structural break and no traps
            if not (_tmode == 'jump' and _sh_m['shield_score'] >= 0.4):
                continue

        _SNIPER_ENTRY_SUB[(str(sig.symbol), int(sig.close_idx))] = int(j)
        return ('SNIPER', int(first_bar), float(cc))

    if not getattr(cfg, 'SNIPER_REQUIRE_STRICT_TRIGGER', True):
        _last_j = min(_max_sub - 1, _sub_pm - 1)
        _px_fb = float(ad.sub_closes[first_bar, _last_j])
        if np.isfinite(_px_fb) and _px_fb > 0:
            _SNIPER_ENTRY_SUB[(str(sig.symbol), int(sig.close_idx))] = int(_last_j)
            return ('SNIPER', int(first_bar), _px_fb)
    return None


def _sniper_analyze_orderbook(exchange, sym: str, action: str,
                              sl_dist: float) -> Optional[Dict]:
    \"\"\"
    Fetches L2 order book (+ optional tape), computes [SL, Entry] Shield,
    Anti-Magnet, Anti-Ceiling, OFI, and Anti-Spoofing persistence.
    \"\"\"
    limit = int(getattr(CFG, 'SNIPER_BOOK_LIMIT', 500))
    ob = None
    for _lim in (limit, 100):
        try:
            _rate_record(10.0 if _lim >= 500 else 5.0)
            ob = exchange.fetch_order_book(sym, limit=_lim)
            if ob and ob.get('bids') and ob.get('asks'):
                break
        except Exception as _e:
            log.debug(f"[SniperOB] {sym} depth limit={_lim} failed: {_e}")
            ob = None
    if not ob or not ob.get('bids') or not ob.get('asks'):
        return None

    bids = ob['bids']
    asks = ob['asks']
    bb, ba = float(bids[0][0]), float(asks[0][0])
    if bb <= 0 or ba <= 0 or ba < bb:
        return None
    mid = 0.5 * (bb + ba)
    entry_px = ba if action == "BUY" else bb

    tracker = _SNIPER_MICRO.get(sym)
    if tracker is None:
        tracker = MicroTracker(alpha_fair=CFG.FILL_KALMAN_ALPHA)
        _SNIPER_MICRO[sym] = tracker
    tracker.update_book(ob)

    if getattr(CFG, 'SNIPER_FETCH_TRADES', True):
        try:
            _rate_record(1.0)
            _trs = exchange.fetch_trades(sym, limit=30)
            if _trs:
                tracker.update_trades(_trs)
        except Exception:
            pass

    ms = tracker.state()
    ofi = float(ms.ofi) if ms else 0.0
    imb = float(ms.imbalance) if ms else 0.0
    total_top = (float(bids[0][1]) + float(asks[0][1]) + 1e-12)
    ofi_norm = float(np.tanh(ofi / total_top * 3.0))

    bid_edge = float(bids[-1][0])
    ask_edge = float(asks[-1][0])
    bid_cov = max(0.0, (entry_px - bid_edge) / max(sl_dist, 1e-12))
    ask_cov = max(0.0, (ask_edge - entry_px) / max(sl_dist, 1e-12))
    cov_own = bid_cov if action == "BUY" else ask_cov
    cov_opp = ask_cov if action == "BUY" else bid_cov
    full_cov = (cov_own >= 0.70)
    fair_span = min(cov_own, cov_opp, 1.0) * sl_dist

    sl_px = (entry_px - sl_dist) if action == "BUY" else (entry_px + sl_dist)
    n_bins = 10
    shield_bins = [0.0] * n_bins
    resist_bins = [0.0] * n_bins
    magnet_bins = [0.0] * 5

    if action == "BUY":
        for p_raw, q_raw in bids:
            p, q = float(p_raw), float(q_raw)
            if p >= sl_px and p <= entry_px:
                idx = min(n_bins - 1, max(0, int((entry_px - p) / max(sl_dist, 1e-12) * n_bins)))
                shield_bins[idx] += p * q
            elif p < sl_px and p >= (sl_px - 0.5 * sl_dist):
                idx = min(4, max(0, int((sl_px - p) / max(0.5 * sl_dist, 1e-12) * 5)))
                magnet_bins[idx] += p * q
        for p_raw, q_raw in asks:
            p, q = float(p_raw), float(q_raw)
            if p > entry_px and p <= (entry_px + sl_dist):
                idx = min(n_bins - 1, max(0, int((p - entry_px) / max(sl_dist, 1e-12) * n_bins)))
                resist_bins[idx] += p * q
        shield_fair = sum(p * q for p, q in ((float(x[0]), float(x[1])) for x in bids)
                          if (entry_px - fair_span) <= p <= entry_px)
        resist_fair = sum(p * q for p, q in ((float(x[0]), float(x[1])) for x in asks)
                          if entry_px < p <= (entry_px + fair_span))
    else:
        for p_raw, q_raw in asks:
            p, q = float(p_raw), float(q_raw)
            if p >= entry_px and p <= sl_px:
                idx = min(n_bins - 1, max(0, int((p - entry_px) / max(sl_dist, 1e-12) * n_bins)))
                shield_bins[idx] += p * q
            elif p > sl_px and p <= (sl_px + 0.5 * sl_dist):
                idx = min(4, max(0, int((p - sl_px) / max(0.5 * sl_dist, 1e-12) * 5)))
                magnet_bins[idx] += p * q
        for p_raw, q_raw in bids:
            p, q = float(p_raw), float(q_raw)
            if p < entry_px and p >= (entry_px - sl_dist):
                idx = min(n_bins - 1, max(0, int((entry_px - p) / max(sl_dist, 1e-12) * n_bins)))
                resist_bins[idx] += p * q
        shield_fair = sum(p * q for p, q in ((float(x[0]), float(x[1])) for x in asks)
                          if entry_px <= p <= (entry_px + fair_span))
        resist_fair = sum(p * q for p, q in ((float(x[0]), float(x[1])) for x in bids)
                          if (entry_px - fair_span) <= p < entry_px)

    shield_usd = sum(shield_bins)
    shield_ratio = shield_fair / max(resist_fair, 1.0)
    nz_bins = [b for b in (shield_bins + resist_bins) if b > 0]
    med_bin = float(np.median(nz_bins)) if nz_bins else 1.0
    max_shield_bin = max(shield_bins[1:9]) if len(shield_bins) >= 9 else max(shield_bins)
    wall_in_shield = (max_shield_bin >= float(CFG.SNIPER_WALL_MULT) * max(med_bin, 1.0))
    magnet_trap = bool(
        cov_own >= 1.10
        and max(magnet_bins) > float(CFG.SNIPER_MAGNET_MULT) * max(max(shield_bins), 1.0)
    )
    ceiling_trap = bool(
        cov_opp >= 0.35
        and max(resist_bins[:3]) >= float(CFG.SNIPER_CEILING_MULT) * max(med_bin, 1.0)
    )

    # Anti-spoofing persistence across polls
    now_t = time.time()
    prev_h = _SNIPER_BOOK_HIST.get(sym, {})
    persist = int(prev_h.get('persist', 0))
    prev_sh = float(prev_h.get('shield_usd', 0.0))
    spoof_pulled = (
        prev_sh > 0 and shield_usd < prev_sh * (1.0 - float(CFG.SNIPER_SPOOF_DROP_FRAC))
        and (now_t - float(prev_h.get('ts', 0.0))) < 30.0
    )
    ob_shield_raw = (
        (not magnet_trap) and (not ceiling_trap)
        and (shield_ratio >= float(CFG.SNIPER_MIN_SHIELD_RATIO) or wall_in_shield)
    )
    if spoof_pulled or not ob_shield_raw:
        persist = 0
    else:
        persist += 1
    _SNIPER_BOOK_HIST[sym] = {
        'ts': now_t,
        'shield_usd': shield_usd,
        'persist': persist,
    }

    return {
        'entry_px': entry_px,
        'mid': mid,
        'bb': bb,
        'ba': ba,
        'full_cov': full_cov,
        'cov_own': cov_own,
        'shield_usd': shield_usd,
        'shield_ratio': shield_ratio,
        'wall_in_shield': wall_in_shield,
        'magnet_trap': magnet_trap,
        'ceiling_trap': ceiling_trap,
        'spoof_pulled': spoof_pulled,
        'persist': persist,
        'ofi_norm': ofi_norm,
        'imbalance': imb,
    }


def _sniper_fetch_closed_ohlcv_cached(exchange, sym: str, tf: str,
                                      tf_sec: int, limit: int):
    \"\"\"Fetches & caches strictly CLOSED sub-bars by tf boundary.\"\"\"
    now = time.time()
    cur_bucket = int(now // max(tf_sec, 1))
    key = (sym, tf)
    cached = _SNIPER_OHLCV_CACHE.get(key)
    if cached is not None and cached.get('bucket') == cur_bucket:
        return cached.get('arrays')

    try:
        _rate_record(1.0)
        raw = exchange.fetch_ohlcv(sym, tf, limit=limit + 2)
    except Exception as e:
        log.debug(f"[SniperOHLCV] {sym} {tf} failed: {e}")
        return cached.get('arrays') if cached else None

    if not raw:
        return None
    now_ms = int(now * 1000)
    tf_ms = int(tf_sec * 1000)
    closed = [r for r in raw if int(r[0]) + tf_ms <= now_ms - 1000]
    if len(closed) < 4:
        return None
    closed = closed[-limit:]
    arr = np.asarray(closed, dtype=np.float64)
    arrays = (arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4], arr[:, 5])  # O, H, L, C, V
    _SNIPER_OHLCV_CACHE[key] = {'bucket': cur_bucket, 'arrays': arrays}
    if len(_SNIPER_OHLCV_CACHE) > 400:
        for _k in list(_SNIPER_OHLCV_CACHE.keys())[:100]:
            _SNIPER_OHLCV_CACHE.pop(_k, None)
    return arrays


def _sniper_load_queue(mode: str) -> None:
    global _SNIPER_QUEUE, _SNIPER_QUEUE_PATH
    _SNIPER_QUEUE_PATH = f"sniper_queue_{mode}.json"
    _SNIPER_QUEUE = {}
    if os.path.exists(_SNIPER_QUEUE_PATH):
        try:
            with open(_SNIPER_QUEUE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            now = time.time()
            _max_age = float(getattr(CFG, 'ENTRY_CANDLE_MAX_OPEN_AGE_S', 3600.0) or 3600.0)
            _tf_s = float(CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600)
            for s, rec in raw.items():
                if now - (float(rec.get('sig_epoch', 0.0)) + _tf_s) <= _max_age:
                    _SNIPER_QUEUE[s] = rec
            log.info(f"[Sniper] Restored {len(_SNIPER_QUEUE)} candidates")
        except Exception as e:
            log.warning(f"[Sniper] load failed: {e}")
            _SNIPER_QUEUE = {}


def _sniper_save_queue() -> None:
    if not _SNIPER_QUEUE_PATH:
        return
    try:
        _json_write_if_changed(_SNIPER_QUEUE_PATH, _SNIPER_QUEUE, indent=2)
    except Exception as e:
        log.debug(f"[Sniper] save failed: {e}")


def _sniper_enqueue(sym: str, sig, ad) -> bool:
    if sym in _SNIPER_QUEUE:
        return False
    if len(_SNIPER_QUEUE) >= int(getattr(CFG, 'SNIPER_QUEUE_CAP', 20)):
        return False
    try:
        _ts = pd.Timestamp(sig.timestamp)
        if _ts.tz is None:
            _ts = _ts.tz_localize('UTC')
        _sig_ep = float(_ts.timestamp())
    except Exception:
        return False
    _fi = int(sig.feat_idx)
    _sigma = float(ad.E_therm[_fi]) if (ad is not None and 0 <= _fi < len(ad.E_therm)) else 0.01
    if not np.isfinite(_sigma) or _sigma <= 1e-6:
        _sigma = 0.01
    _orig_close = (
        float(ad.closes[int(sig.close_idx)])
        if (ad is not None and 0 <= int(sig.close_idx) < len(ad.closes))
        else float(sig.price)
    )
    _SNIPER_QUEUE[sym] = {
        'sym': sym,
        'action': str(sig.action),
        'sig_epoch': _sig_ep,
        'sig_ts_str': str(sig.timestamp),
        'orig_sig_close': _orig_close,
        'sig_price': float(sig.price),
        'sig_sl': float(sig.sl),
        'sig_tp1': float(sig.tp1),
        'orig_sl_dist': float(abs(sig.price - sig.sl)),
        'orig_tp_dist': float(abs(sig.tp1 - sig.price)),
        'score': float(sig.score),
        'atr': float(getattr(sig, 'atr', 0.0) or 0.0),
        'adv_usd': float(getattr(sig, 'adv_usd', 1e8) or 1e8),
        'tri_val': float(getattr(sig, 'tri_val', 0.0) or 0.0),
        'dynamic_risk': float(sig.dynamic_risk),
        'T_info_val': float(sig.T_info_val),
        'close_idx': int(sig.close_idx),
        'feat_idx': _fi,
        'sigma_bar': _sigma,
        'enqueued_at': time.time(),
        'mfal_x': (sig.mfal_x.tolist() if getattr(sig, 'mfal_x', None) is not None else None),
        'mfal_p_act': float(getattr(sig, 'mfal_p_act', 0.0) or 0.0),
    }
    log.info(
        f"[Sniper] Queued {sig.action} {sym} | ref={_orig_close:.6f} "
        f"sl_dist={abs(sig.price - sig.sl):.6f} score={sig.score:.2f}"
    )
    return True


def _sniper_build_sig_ns(rec: Dict):
    from types import SimpleNamespace as _SNS
    _mx = np.asarray(rec['mfal_x'], dtype=np.float64) if rec.get('mfal_x') is not None else None
    return _SNS(
        symbol=rec['sym'],
        action=rec['action'],
        timestamp=pd.Timestamp(rec['sig_epoch'], unit='s', tz='UTC'),
        price=float(rec['sig_price']),
        sl=float(rec['sig_sl']),
        tp1=float(rec['sig_tp1']),
        tp2=0.0,
        tp3=0.0,
        score=float(rec['score']),
        atr=float(rec.get('atr', 0.0)),
        lam=0.0,
        close_idx=int(rec.get('close_idx', 0)),
        feat_idx=int(rec.get('feat_idx', 0)),
        adv_usd=float(rec.get('adv_usd', 1e8)),
        tri_val=float(rec.get('tri_val', 0.0)),
        dynamic_risk=float(rec.get('dynamic_risk', 0.01)),
        T_info_val=float(rec.get('T_info_val', 1.0)),
        dyn_sl_factor=float(rec['orig_sl_dist']) / max(float(rec['sig_price']), 1e-12),
        entry_ref_price=float(rec['orig_sig_close']),
        entry_base_dip=0.0,
        mfal_x=_mx,
        mfal_p_act=float(rec.get('mfal_p_act', 0.0)),
    )


def _sniper_monitor_and_fire(exchange, open_pos_live: Dict, assets: Dict,
                             cap_live: float, peak_cap_live: float,
                             corr_cache: Dict, free_bal: float,
                             last_exit_time: Dict) -> None:
    if not getattr(CFG, 'SNIPER_ENTRY_ENABLED', True) or not _SNIPER_QUEUE:
        return

    # 1. Purge expired or already-open candidates first
    for sym in list(_SNIPER_QUEUE.keys()):
        rec = _SNIPER_QUEUE[sym]
        sig_ns = _sniper_build_sig_ns(rec)
        ad = assets.get(sym)
        if sym in open_pos_live or sym in _PENDING_ORDERS:
            _SNIPER_QUEUE.pop(sym, None)
            continue
        _ec_ok, _ec_el, _ = _entry_candle_window_check(sig_ns, ad)
        if not _ec_ok:
            _mark_live_signal_consumed(sym, sig_ns)
            _save_live_consumed_signals()
            log.info(f"[Sniper] {sym} window expired ({_ec_el:.0f}s) — dropped")
            _SNIPER_QUEUE.pop(sym, None)

    if not _SNIPER_QUEUE:
        return

    # If slots are currently full, hold queue without burning API weight
    if (len(open_pos_live) + len(_PENDING_ORDERS)) >= int(CFG.MAX_CONCURRENT_ASSETS):
        return

    if not _rate_can_place():
        return

    # Evaluate top N candidates by score
    ordered = sorted(_SNIPER_QUEUE.values(), key=lambda r: -float(r.get('score', 0.0)))
    max_eval = int(getattr(CFG, 'SNIPER_MAX_EVAL_PER_CYCLE', 4))
    _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))

    for rec in ordered[:max_eval]:
        if (len(open_pos_live) + len(_PENDING_ORDERS)) >= int(CFG.MAX_CONCURRENT_ASSETS):
            break
        sym = rec['sym']
        ad = assets.get(sym)
        if ad is None:
            continue
        sig_ns = _sniper_build_sig_ns(rec)
        action = rec['action']
        _orig_close = float(rec['orig_sig_close'])
        _sigma = float(rec.get('sigma_bar', 0.01))
        _sl_d = min(float(rec['orig_sl_dist']), _orig_close * _max_sl_frac)
        if _sl_d <= 1e-12:
            _SNIPER_QUEUE.pop(sym, None)
            continue

        # ── Step A: Order Book Shield analysis ──
        ob_info = _sniper_analyze_orderbook(exchange, sym, action, _sl_d)
        if ob_info is None:
            continue
        entry_px = float(ob_info['entry_px'])
        _sl_d = min(float(rec['orig_sl_dist']), entry_px * _max_sl_frac)

        # Invalidation / max-chase check
        _max_chase = float(getattr(CFG, 'SNIPER_MAX_CHASE_SIGMA', 1.8)) * _sigma * _orig_close
        _chased = ((entry_px - _orig_close) > _max_chase) if action == "BUY" else ((_orig_close - entry_px) > _max_chase)
        _broken = ((_orig_close - entry_px) > 3.0 * _sigma * _orig_close) if action == "BUY" else ((entry_px - _orig_close) > 3.0 * _sigma * _orig_close)
        if _chased or _broken:
            _mark_live_signal_consumed(sym, sig_ns)
            _save_live_consumed_signals()
            log.info(
                f"[Sniper] {sym} invalidated (chased={_chased}, broken={_broken}, "
                f"px={entry_px:.6f}, orig={_orig_close:.6f}) — dropped"
            )
            _SNIPER_QUEUE.pop(sym, None)
            continue

        # ── Step B: 5m Structural Shield + 1m Trigger ──
        arr5 = _sniper_fetch_closed_ohlcv_cached(
            exchange, sym, '5m', 300, int(getattr(CFG, 'SNIPER_5M_LOOKBACK', 48))
        )
        arr1 = _sniper_fetch_closed_ohlcv_cached(
            exchange, sym, '1m', 60, int(getattr(CFG, 'SNIPER_1M_LOOKBACK', 15))
        )
        if arr5 is None or arr1 is None:
            continue

        sh5 = _sniper_5m_shield_metrics(arr5[0], arr5[1], arr5[2], arr5[3], arr5[4],
                                        action, entry_px, _sl_d)
        trig1, trig_mode, sliding1 = _sniper_subbar_trigger(
            arr1[0], arr1[1], arr1[2], arr1[3], arr1[4], action
        )

        # Trap & sliding guards
        if sliding1 or ob_info['magnet_trap'] or ob_info['ceiling_trap'] or sh5['magnet_trap']:
            log.debug(
                f"[Sniper] {sym} WAIT (slide={sliding1}, ob_mag={ob_info['magnet_trap']}, "
                f"ob_ceil={ob_info['ceiling_trap']}, 5m_mag={sh5['magnet_trap']})"
            )
            continue

        if not trig1:
            continue

        # Adverse OFI gate
        _ofi_blk = float(getattr(CFG, 'SNIPER_OFI_BLOCK', 0.35))
        _ofi = float(ob_info['ofi_norm'])
        if (action == "BUY" and _ofi < -_ofi_blk) or (action == "SELL" and _ofi > _ofi_blk):
            log.debug(f"[Sniper] {sym} WAIT adverse OFI={_ofi:+.2f}")
            continue

        # Protection fusion (L2 full-coverage OR near-L2 + 5m structural shield)
        if ob_info['full_cov']:
            _l2_ok = (
                (ob_info['shield_ratio'] >= float(CFG.SNIPER_MIN_SHIELD_RATIO)
                 or ob_info['wall_in_shield'])
                and ob_info['persist'] >= int(CFG.SNIPER_PERSIST_POLLS)
            )
            _shield_ok = _l2_ok or (sh5['shield_ok'] and ob_info['shield_ratio'] >= 1.0)
        else:
            # Dense-tick book (e.g., BTC): combine near-touch L2 + 5m structural shield
            _near_ok = (
                (ob_info['imbalance'] >= float(CFG.SNIPER_MIN_IMBALANCE))
                if action == "BUY"
                else (-ob_info['imbalance'] >= float(CFG.SNIPER_MIN_IMBALANCE))
            )
            _shield_ok = sh5['shield_ok'] and _near_ok

        if not _shield_ok:
            log.debug(
                f"[Sniper] {sym} WAIT shield weak (cov={ob_info['cov_own']:.2f}, "
                f"ratio={ob_info['shield_ratio']:.2f}, persist={ob_info['persist']}, "
                f"5m_sh={sh5['shield_score']:.2f})"
            )
            continue

        if trig_mode == "jump":
            _imb_ok = (
                (ob_info['imbalance'] >= float(CFG.SNIPER_MIN_IMBALANCE))
                if action == "BUY"
                else (-ob_info['imbalance'] >= float(CFG.SNIPER_MIN_IMBALANCE))
            )
            if not _imb_ok and _ofi < 0:
                continue

        # ── Step C: Fresh Risk, Correlation, Sizing, Setup, Fire Marketable ──
        if CFG.REENTRY_COOLDOWN_ENABLED:
            _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
            _cd_s = CFG.REENTRY_COOLDOWN_BARS * (CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600)
            if (time.time() - _last_t) < _cd_s:
                continue

        _n_op = len(open_pos_live)
        _corr_thr = CFG.CORRELATION_THRESHOLD * ((0.85 ** _n_op) if getattr(CFG, 'LIVE_ADAPTIVE_CORR', False) else 1.0)
        if any(abs(corr_cache.get((sym, s), 0.0)) > _corr_thr for s in open_pos_live):
            _mark_live_signal_consumed(sym, sig_ns)
            _SNIPER_QUEUE.pop(sym, None)
            continue

        # Re-anchor sig_ns around live entry_px keeping original R:R
        _rr_s = float(rec['orig_tp_dist']) / max(float(rec['orig_sl_dist']), 1e-12)
        _tp_d = _sl_d * _rr_s
        sig_ns.price = entry_px
        sig_ns.sl = (entry_px - _sl_d) if action == "BUY" else (entry_px + _sl_d)
        sig_ns.tp1 = (entry_px + _tp_d) if action == "BUY" else (entry_px - _tp_d)

        _dd_b = float(_LV_STATE.get('_wallet_now', cap_live))
        if _dd_b <= 0:
            _dd_b = cap_live
        _dd_l = (peak_cap_live - _dd_b) / (peak_cap_live + 1e-12)
        _dd_m = _get_risk_multiplier(_dd_l)
        _free_r = max(0.0, (cap_live - CFG.CAPITAL_FLOOR) / max(cap_live, 1e-9))
        _open_b = {}
        for _os, _op in open_pos_live.items():
            try:
                _open_b[_os] = type('P', (), {
                    'signal': type('S', (), {'dynamic_risk': float(_op.get('dyn_risk', 0.01))})()
                })()
            except Exception:
                pass
        _rf = compute_portfolio_risk_frac(sig_ns, cap_live, _open_b, CFG)
        if _rf <= 0.0 or cap_live <= CFG.CAPITAL_FLOOR + 0.1:
            continue
        _rf *= np.sqrt(_free_r) * (_dd_m if getattr(CFG, 'LIVE_APPLY_DD_MULT', True) else 1.0)
        _rf = float(np.clip(
            _rf,
            CFG.MIN_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MIN_RISK,
            CFG.MAX_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MAX_RISK,
        ))
        _eq_b = max(cap_live - CFG.CAPITAL_FLOOR, 0.0)
        _qty_r = (_eq_b * _rf) / _sl_d
        _dyn_lev = compute_adaptive_leverage(
            symbol=sym, sig=sig_ns, open_pos_live=open_pos_live,
            capital=cap_live, peak_capital=peak_cap_live,
            corr_cache=corr_cache, exchange=exchange, cfg=CFG,
        )
        if getattr(CFG, 'LIQ_ENABLED', True):
            _mmr_s = _get_mmr_for_symbol(exchange, sym)
            _lev_liq = compute_max_leverage_by_liq(
                sl_frac_max=_max_sl_frac, mmr=_mmr_s,
                safety_mult=float(getattr(CFG, 'LIQ_SAFETY_MULT', 1.5)), symbol=sym,
            )
            if _dyn_lev > _lev_liq:
                _dyn_lev = max(int(CFG.LEVERAGE_MIN), _lev_liq)
        if _dyn_lev < int(CFG.LEVERAGE_MIN):
            _mark_live_signal_consumed(sym, sig_ns)
            _SNIPER_QUEUE.pop(sym, None)
            continue

        _max_not = min(cap_live, float(free_bal or cap_live)) * _dyn_lev
        _qty = min(_qty_r, _max_not / entry_px)
        _qty = cap_notional(_qty, entry_px)
        if _qty * entry_px < CFG.MIN_NOTIONAL:
            continue
        sig_ns.dynamic_risk = float(_rf)

        # Safety check: verify no exchange position exists before setup
        _ex_pos_map = _lv_fetch_positions(exchange, [sym])
        if _ex_pos_map is None or sym in _ex_pos_map:
            continue

        try:
            _sd = 'buy' if action == 'BUY' else 'sell'
            for _oo in exchange.fetch_open_orders(sym):
                if _is_protective_order(_oo) or _oo.get('side') == _sd:
                    try:
                        exchange.cancel_order(_oo['id'], sym)
                    except Exception:
                        pass
            if not ensure_symbol_setup(exchange, sym, int(_dyn_lev), margin_mode='isolated'):
                continue

            _t_wait = float(CFG.PO_MAX_WAIT_S if getattr(CFG, 'PO_MAX_WAIT_S', 0) else 300.0)
            _placed = place_pending_entry(
                exchange, sym, _sd, _qty, sig_ns,
                timeout_s=_t_wait, leverage=int(_dyn_lev), ad=ad,
                explicit_target=None,
            )
            if _placed is not None:
                _mark_live_signal_consumed(sym, sig_ns)
                _save_live_consumed_signals()
                _SNIPER_QUEUE.pop(sym, None)
                try:
                    save_pending_orders()
                except Exception:
                    pass
                log.info(
                    f"🎯 [Sniper-FIRE] {action} {sym} [{trig_mode}] @ {entry_px:.6f} "
                    f"(orig={_orig_close:.6f}) | sh_ratio={ob_info['shield_ratio']:.2f} "
                    f"wall={ob_info['wall_in_shield']} persist={ob_info['persist']} "
                    f"5m_sh={sh5['shield_score']:.2f} ofi={_ofi:+.2f}"
                )
        except Exception as _fe:
            log.warning(f"[Sniper] fire {sym} failed: {_fe}")


_REV_ENTRY_SUB = {}"""

    src = replace_once(src, "_REV_ENTRY_SUB = {}", sniper_engine_code, "inject_sniper_engine")

    # ── 5. precompute_entry_fills: invoke _sniper_bt_find_fill when SNIPER_ENTRY_ENABLED ──
    src = replace_once(
        src,
        """            # ── Stage 1 ──
            # [PARITY-FIX] Fill criterion now matches live exactly:""",
        """            # ══ [SNIPER-V1] Sub-bar Shield + Jump/Exhaustion Trigger ══
            if (getattr(CFG, 'SNIPER_ENTRY_ENABLED', True)
                    and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)):
                result[sig_i] = _sniper_bt_find_fill(ad, sig, CFG)
                continue

            # ── Stage 1 ──
            # [PARITY-FIX] Fill criterion now matches live exactly:""",
        "precompute_sniper_hook",
    )

    # ── 6. simulate_portfolio: Sniper Taker fees, slippage, opt_sub_idx, current_ci ──
    src = replace_once(
        src,
        """        # ══ [FEES] entry is maker (GTX); exit is maker or taker ══
        entry_fee = pos.pos_size * pos.entry_px * CFG.MAKER_FEE""",
        """        # ══ [FEES / SNIPER-V1] entry fee matches maker vs sniper taker ══
        _entry_fee_rate = (CFG.TAKER_FEE
                           if getattr(pos, 'entry_is_taker', False)
                           else CFG.MAKER_FEE)
        entry_fee = pos.pos_size * pos.entry_px * _entry_fee_rate""",
        "simulate_close_sniper_fee",
    )

    src = replace_once(
        src,
        """        _entry_fee = _close_qty * pos.entry_px * CFG.MAKER_FEE
        _exit_fee  = _close_qty * px * CFG.TAKER_FEE""",
        """        _entry_fee_rate_p = (CFG.TAKER_FEE
                             if getattr(pos, 'entry_is_taker', False)
                             else CFG.MAKER_FEE)
        _entry_fee = _close_qty * pos.entry_px * _entry_fee_rate_p
        _exit_fee  = _close_qty * px * CFG.TAKER_FEE""",
        "simulate_partial_sniper_fee",
    )

    src = replace_once(
        src,
        """        if (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                and isinstance(fill_info, tuple) and fill_info[0] == 'S1'):
            _rk = (str(sym), int(sig.close_idx))
            if _rk in _REV_ENTRY_SUB:
                opt_sub_idx = int(_REV_ENTRY_SUB[_rk])""",
        """        _is_sniper_taker = False
        if (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                and isinstance(fill_info, tuple) and fill_info[0] == 'S1'):
            _rk = (str(sym), int(sig.close_idx))
            if _rk in _REV_ENTRY_SUB:
                opt_sub_idx = int(_REV_ENTRY_SUB[_rk])
        elif (isinstance(fill_info, tuple) and fill_info[0] == 'SNIPER'):
            _is_sniper_taker = True
            _sk_s = (str(sym), int(sig.close_idx))
            if _sk_s in _SNIPER_ENTRY_SUB:
                opt_sub_idx = int(_SNIPER_ENTRY_SUB[_sk_s])""",
        "simulate_sniper_sub_idx",
    )

    src = replace_once(
        src,
        """        # تنفيذ الانزلاق (مساوي لصفر لأننا صانعي سيولة Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action, mode)""",
        """        # تنفيذ الانزلاق (Taker في Sniper، وصفر في Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action,
                                   mode, is_taker=_is_sniper_taker)""",
        "simulate_sniper_slippage",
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
        """        _has_sub_sn = (
            _is_sniper_taker
            and ad.sub_highs is not None and ad.sub_lows is not None
            and ad.sub_per_main >= 2
        )
        open_pos[sym] = OpenPosition(
            symbol=sym, signal=sig,
            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,
            entry_cap=capital, entry_ci=opt_ci,
            current_ci=(opt_ci - 1 if _has_sub_sn else opt_ci),
            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_sniper_taker,
        )""",
        "simulate_sniper_open_position",
    )

    # ── 7. run_live: load/save sniper queue, enqueue signals, monitor & fire ──
    src = replace_once(
        src,
        """    # ══ [Watch] Load persisted watched signals ══
    load_watched_signals(cfg.mode)""",
        """    # ══ [Sniper] Load persisted sniper queue ══
    _sniper_load_queue(cfg.mode)

    # ══ [Watch] Load persisted watched signals ══
    load_watched_signals(cfg.mode)""",
        "run_live_load_sniper",
    )

    src = replace_once(
        src,
        """                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue""",
        """                    if sym in _SNIPER_QUEUE:
                        log.debug(f"[Sniper] {sym} already in sniper queue — skip")
                        continue
                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue""",
        "run_live_skip_queued_sniper",
    )

    src = replace_once(
        src,
        """                    # ══ [WATCH-REGISTRATION-EARLY] ══""",
        """                    # ══ [SNIPER-V1] Enqueue for Order Book + Sub-bar confirmation ══
                    if (getattr(CFG, 'SNIPER_ENTRY_ENABLED', True)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                            and not ((not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False))):
                        _ad_sn = assets.get(sym)
                        if _ad_sn is not None and _sniper_enqueue(sym, sig, _ad_sn):
                            _sniper_save_queue()
                        continue

                    # ══ [WATCH-REGISTRATION-EARLY] ══""",
        "run_live_sniper_enqueue",
    )

    src = replace_once(
        src,
        """            # ══ Periodic reconcile ══""",
        """            # ══ [SNIPER-V1] Evaluate Order Book Shield + 1m/5m Triggers ══
            if (getattr(CFG, 'SNIPER_ENTRY_ENABLED', True)
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                    and 'assets' in dir() and assets):
                try:
                    _sniper_monitor_and_fire(
                        exchange, open_pos_live, assets,
                        cap_live, peak_cap_live, corr_cache,
                        _LV_STATE.get('free', cap_live), last_exit_time,
                    )
                except Exception as _se:
                    log.warning(f"[Sniper] monitor error: {_se}")

            # ══ Periodic reconcile ══""",
        "run_live_sniper_monitor",
    )

    src = replace_once(
        src,
        """            save_watched_signals()
            save_symbol_meta()""",
        """            save_watched_signals()
            _sniper_save_queue()
            save_symbol_meta()""",
        "run_live_save_sniper",
    )

    # ── 8. main(): Sniper CLI flags & wiring ──
    src = replace_once(
        src,
        """    p.add_argument("--no-entry-window-backtest", action="store_true",
                   help="Apply entry-candle-open window filter to Live only")
    args = p.parse_args()""",
        """    p.add_argument("--no-entry-window-backtest", action="store_true",
                   help="Apply entry-candle-open window filter to Live only")
    p.add_argument("--no-sniper", action="store_true",
                   help="[Sniper] Disable Order-Book + Sub-bar Sniper entry engine")
    p.add_argument("--sniper-book-limit", type=int, default=None,
                   help="[Sniper] Order book depth levels to inspect (default: 500)")
    p.add_argument("--sniper-shield-ratio", type=float, default=None,
                   help="[Sniper] Min [SL,Entry] shield/resist ratio (default: 1.25)")
    p.add_argument("--sniper-persist", type=int, default=None,
                   help="[Sniper] Consecutive L2 snapshots required (default: 2)")
    p.add_argument("--sniper-max-chase-sigma", type=float, default=None,
                   help="[Sniper] Abort if price already chased > K*sigma (default: 1.8)")
    p.add_argument("--sniper-allow-fallback", action="store_true",
                   help="[Sniper] Allow fallback entry at window end if no strict trigger")
    args = p.parse_args()""",
        "main_cli_sniper",
    )

    src = replace_once(
        src,
        """        log.info(
            f"[EntryWindow] ENABLED max_age={CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S:.0f}s "
            f"({CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S/60:.1f}m) | "
            f"backtest={CFG.ENTRY_CANDLE_FILTER_BACKTEST}"
        )""",
        """        log.info(
            f"[EntryWindow] ENABLED max_age={CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S:.0f}s "
            f"({CFG.ENTRY_CANDLE_MAX_OPEN_AGE_S/60:.1f}m) | "
            f"backtest={CFG.ENTRY_CANDLE_FILTER_BACKTEST}"
        )
    if getattr(args, "no_sniper", False):
        CFG.SNIPER_ENTRY_ENABLED = False
        log.info("[Sniper] DISABLED via --no-sniper")
    else:
        if getattr(args, "sniper_book_limit", None) is not None:
            CFG.SNIPER_BOOK_LIMIT = int(args.sniper_book_limit)
        if getattr(args, "sniper_shield_ratio", None) is not None:
            CFG.SNIPER_MIN_SHIELD_RATIO = float(args.sniper_shield_ratio)
        if getattr(args, "sniper_persist", None) is not None:
            CFG.SNIPER_PERSIST_POLLS = int(args.sniper_persist)
        if getattr(args, "sniper_max_chase_sigma", None) is not None:
            CFG.SNIPER_MAX_CHASE_SIGMA = float(args.sniper_max_chase_sigma)
        if getattr(args, "sniper_allow_fallback", False):
            CFG.SNIPER_REQUIRE_STRICT_TRIGGER = False
        log.info(
            f"[Sniper] ENABLED | depth={CFG.SNIPER_BOOK_LIMIT} "
            f"shield_ratio>={CFG.SNIPER_MIN_SHIELD_RATIO:.2f} "
            f"persist={CFG.SNIPER_PERSIST_POLLS} "
            f"max_chase={CFG.SNIPER_MAX_CHASE_SIGMA:.1f}σ "
            f"strict={CFG.SNIPER_REQUIRE_STRICT_TRIGGER}"
        )""",
        "main_wire_sniper",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Apply Quantum Sniper Entry Engine patch"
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
        b = os.path.basename(args.target) + ".bak_before_sniper_"
        baks = sorted(f for f in os.listdir(d) if f.startswith(b))
        if not baks:
            print("ERROR: No Sniper backup found.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(d, baks[-1])
        shutil.copy2(latest, args.target)
        print(f"Restored {args.target} from {latest}")
        return

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_sniper_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Sniper anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_before_sniper_{ts}"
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
