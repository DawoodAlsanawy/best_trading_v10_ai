#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h.py

Adds 3 traditional technical indicators to build_signals() (shared 100% by
Backtest and Live, strictly causal, zero look-ahead, all default OFF):
  1. ADX + +DI/-DI Regime Guard (--adx-filter, --adx-period, --adx-max, --adx-strict)
  2. RSI Exhaustion / Hook / Divergence (--rsi-filter, --rsi-period, --rsi-buy-max,
     --rsi-sell-min, --rsi-hook, --rsi-div, --rsi-div-lookback)
  3. Rolling VWAP + Relative Volume RVOL (--vwap-filter, --vwap-hours, --vwap-min-z,
     --rvol-min)
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_8_1h_filters.py"
PATCH_MARKER = "# ═══ [TRADITIONAL-INDICATORS-PATCH-APPLIED] ═══"


@dataclass
class PatchOp:
    name: str
    old: str
    new: str


def build_patches() -> List[PatchOp]:
    return [
        PatchOp(
            name="1. Header patch marker",
            old="# ═══ [DYNAMIC-SL-PARITY-PATCH-APPLIED] ═══",
            new=(
                f"{PATCH_MARKER}\n"
                "# ═══ [DYNAMIC-SL-PARITY-PATCH-APPLIED] ═══"
            ),
        ),
        PatchOp(
            name="2. Config fields for ADX, RSI, Rolling VWAP & RVOL",
            old=(
                "    REGIME_FILTER_ENABLED: bool = False\n"
                "    REGIME_EMA_LOOKBACK: int = 50\n"
                "    REGIME_SLOPE_ATR_MAX: float = 2.0   # |slope×bars|/ATR > this → skip"
            ),
            new=(
                "    REGIME_FILTER_ENABLED: bool = False\n"
                "    REGIME_EMA_LOOKBACK: int = 50\n"
                "    REGIME_SLOPE_ATR_MAX: float = 2.0   # |slope×bars|/ATR > this → skip\n"
                "    # ══ [TRADITIONAL INDICATORS — ADX, RSI, Rolling VWAP & RVOL] ══\n"
                "    ADX_FILTER_ENABLED: bool = False\n"
                "    ADX_PERIOD: int = 14\n"
                "    ADX_MAX_THRESHOLD: float = 28.0\n"
                "    ADX_BLOCK_ANY_HIGH: bool = False     # False = block only rising counter-trend ADX\n"
                "    RSI_FILTER_ENABLED: bool = False\n"
                "    RSI_PERIOD: int = 14\n"
                "    RSI_BUY_MAX: float = 35.0\n"
                "    RSI_SELL_MIN: float = 65.0\n"
                "    RSI_REQUIRE_HOOK: bool = False\n"
                "    RSI_ALLOW_DIVERGENCE: bool = False\n"
                "    RSI_DIV_LOOKBACK: int = 14\n"
                "    VWAP_FILTER_ENABLED: bool = False\n"
                "    VWAP_HOURS: float = 0.0              # 0.0 = match CFG.N bars\n"
                "    VWAP_MIN_Z: float = 1.0              # 0.0 = price < vwap (BUY) / > vwap (SELL)\n"
                "    RVOL_MIN_MULT: float = 0.0           # >0: require Volume >= mult * SMA_Vol(20)"
            ),
        ),
        PatchOp(
            name="3. Add causal traditional indicator helpers & integrate into build_signals()",
            old=(
                "                build_signals._last_pool_warn_ts = _gw_now\n"
                "\n"
                "    for sym, ad in assets.items():"
            ),
            new=(
                "                build_signals._last_pool_warn_ts = _gw_now\n"
                "\n"
                "    # ══ [TRADITIONAL INDICATORS] Causal preparation & gate ══\n"
                "    _use_adx = bool(getattr(CFG, 'ADX_FILTER_ENABLED', False))\n"
                "    _use_rsi = bool(getattr(CFG, 'RSI_FILTER_ENABLED', False))\n"
                "    _use_vwap = bool(getattr(CFG, 'VWAP_FILTER_ENABLED', False))\n"
                "    _rvol_min = float(getattr(CFG, 'RVOL_MIN_MULT', 0.0) or 0.0)\n"
                "    _use_any_trad = (_use_adx or _use_rsi or _use_vwap or _rvol_min > 0.0)\n"
                "    _trad_stats = {'checked': 0, 'kept': 0, 'rej_adx': 0, 'rej_rsi': 0, 'rej_vwap': 0, 'rej_rvol': 0}\n"
                "\n"
                "    def _trad_prepare(_ad, _mode: str) -> Dict:\n"
                "        if not _use_any_trad:\n"
                "            return {}\n"
                "        n_c = len(_ad.closes)\n"
                "        if n_c < 30:\n"
                "            return {}\n"
                "        _tf_h_t = max(float(getattr(CFG, 'TF_HOURS', 1.0)), 1e-6)\n"
                "        _vw_h = float(getattr(CFG, 'VWAP_HOURS', 0.0) or 0.0)\n"
                "        _vw_win = max(5, int(round(_vw_h / _tf_h_t))) if _vw_h > 0.0 else max(5, int(CFG.N))\n"
                "        _adx_p = max(2, int(getattr(CFG, 'ADX_PERIOD', 14)))\n"
                "        _rsi_p = max(2, int(getattr(CFG, 'RSI_PERIOD', 14)))\n"
                "        _rsi_lb = max(4, int(getattr(CFG, 'RSI_DIV_LOOKBACK', 14)))\n"
                "        if _mode == 'backtest':\n"
                "            s0 = 0\n"
                "        else:\n"
                "            need_tail = max(400, _vw_win + 60, _adx_p * 15, _rsi_p * 15 + _rsi_lb)\n"
                "            s0 = max(0, n_c - need_tail)\n"
                "\n"
                "        cl = np.asarray(_ad.closes[s0:], dtype=np.float64)\n"
                "        hi = np.asarray(_ad.highs[s0:], dtype=np.float64)\n"
                "        lo = np.asarray(_ad.lows[s0:], dtype=np.float64)\n"
                "        vo = np.maximum(np.asarray(_ad.volumes[s0:], dtype=np.float64), 0.0)\n"
                "        ctx = {'s0': s0, 'cl': cl, 'hi': hi, 'lo': lo, 'vo': vo}\n"
                "\n"
                "        if _use_adx:\n"
                "            p_c = np.empty_like(cl); p_c[0] = cl[0]; p_c[1:] = cl[:-1]\n"
                "            p_h = np.empty_like(hi); p_h[0] = hi[0]; p_h[1:] = hi[:-1]\n"
                "            p_l = np.empty_like(lo); p_l[0] = lo[0]; p_l[1:] = lo[:-1]\n"
                "            tr = np.maximum(hi - lo, np.maximum(np.abs(hi - p_c), np.abs(lo - p_c)))\n"
                "            up = hi - p_h\n"
                "            dn = p_l - lo\n"
                "            pdm = np.where((up > dn) & (up > 0.0), up, 0.0)\n"
                "            ndm = np.where((dn > up) & (dn > 0.0), dn, 0.0)\n"
                "            al_a = 1.0 / float(_adx_p)\n"
                "            tr_w = pd.Series(tr).ewm(alpha=al_a, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            pdm_w = pd.Series(pdm).ewm(alpha=al_a, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            ndm_w = pd.Series(ndm).ewm(alpha=al_a, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            pdi = 100.0 * pdm_w / np.maximum(tr_w, 1e-12)\n"
                "            mdi = 100.0 * ndm_w / np.maximum(tr_w, 1e-12)\n"
                "            dx = 100.0 * np.abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-12)\n"
                "            adx = pd.Series(dx).ewm(alpha=al_a, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            ctx['adx'] = adx\n"
                "            ctx['pdi'] = pdi\n"
                "            ctx['mdi'] = mdi\n"
                "\n"
                "        if _use_rsi:\n"
                "            df_c = np.diff(cl, prepend=cl[0])\n"
                "            gn = np.where(df_c > 0.0, df_c, 0.0)\n"
                "            ls = np.where(df_c < 0.0, -df_c, 0.0)\n"
                "            al_r = 1.0 / float(_rsi_p)\n"
                "            ag = pd.Series(gn).ewm(alpha=al_r, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            al = pd.Series(ls).ewm(alpha=al_r, adjust=False).mean().to_numpy(dtype=np.float64)\n"
                "            rs = ag / np.maximum(al, 1e-12)\n"
                "            rsi = np.where((ag <= 1e-12) & (al <= 1e-12), 50.0, 100.0 - (100.0 / (1.0 + rs)))\n"
                "            ctx['rsi'] = rsi\n"
                "\n"
                "        if _use_vwap:\n"
                "            tp = (hi + lo + cl) / 3.0\n"
                "            min_p = max(2, min(_vw_win, _vw_win // 4 + 1))\n"
                "            sv = pd.Series(vo).rolling(_vw_win, min_periods=min_p).sum().to_numpy(dtype=np.float64)\n"
                "            spv = pd.Series(tp * vo).rolling(_vw_win, min_periods=min_p).sum().to_numpy(dtype=np.float64)\n"
                "            sp2v = pd.Series((tp * tp) * vo).rolling(_vw_win, min_periods=min_p).sum().to_numpy(dtype=np.float64)\n"
                "            vw = np.where(sv > 1e-12, spv / np.maximum(sv, 1e-12), cl)\n"
                "            vvar = np.maximum(0.0, np.where(sv > 1e-12, (sp2v / np.maximum(sv, 1e-12)) - vw * vw, 0.0))\n"
                "            vsd = np.sqrt(vvar)\n"
                "            vw_z = np.where(vsd > 1e-12, (cl - vw) / vsd, 0.0)\n"
                "            ctx['vwap'] = vw\n"
                "            ctx['vwap_z'] = vw_z\n"
                "\n"
                "        if _rvol_min > 0.0:\n"
                "            ctx['vol_sma'] = pd.Series(vo).rolling(20, min_periods=5).mean().to_numpy(dtype=np.float64)\n"
                "\n"
                "        return ctx\n"
                "\n"
                "    def _trad_pass(ctx: Dict, ci_abs: int, act: str) -> bool:\n"
                "        if not _use_any_trad or not ctx:\n"
                "            return True\n"
                "        _trad_stats['checked'] += 1\n"
                "        i = ci_abs - int(ctx['s0'])\n"
                "        if i < 2 or i >= len(ctx['cl']):\n"
                "            _trad_stats['kept'] += 1\n"
                "            return True\n"
                "\n"
                "        if _use_adx:\n"
                "            adx_v = float(ctx['adx'][i])\n"
                "            adx_p = float(ctx['adx'][i - 1])\n"
                "            pdi_v = float(ctx['pdi'][i])\n"
                "            mdi_v = float(ctx['mdi'][i])\n"
                "            adx_thr = float(getattr(CFG, 'ADX_MAX_THRESHOLD', 28.0))\n"
                "            rising_or_strict = bool(getattr(CFG, 'ADX_BLOCK_ANY_HIGH', False)) or (adx_v >= adx_p)\n"
                "            if adx_v >= adx_thr and rising_or_strict:\n"
                "                if (act == 'BUY' and mdi_v > pdi_v) or (act == 'SELL' and pdi_v > mdi_v):\n"
                "                    _trad_stats['rej_adx'] += 1\n"
                "                    return False\n"
                "\n"
                "        if _use_rsi:\n"
                "            rsi_arr = ctx['rsi']\n"
                "            r_now = float(rsi_arr[i])\n"
                "            r_prev = float(rsi_arr[i - 1])\n"
                "            if act == 'BUY' and r_now > float(getattr(CFG, 'RSI_BUY_MAX', 35.0)):\n"
                "                _trad_stats['rej_rsi'] += 1\n"
                "                return False\n"
                "            if act == 'SELL' and r_now < float(getattr(CFG, 'RSI_SELL_MIN', 65.0)):\n"
                "                _trad_stats['rej_rsi'] += 1\n"
                "                return False\n"
                "            req_hk = bool(getattr(CFG, 'RSI_REQUIRE_HOOK', False))\n"
                "            allow_dv = bool(getattr(CFG, 'RSI_ALLOW_DIVERGENCE', False))\n"
                "            if req_hk or allow_dv:\n"
                "                hk_ok = (r_now > r_prev) if act == 'BUY' else (r_now < r_prev)\n"
                "                dv_ok = False\n"
                "                if allow_dv:\n"
                "                    lb_d = max(4, int(getattr(CFG, 'RSI_DIV_LOOKBACK', 14)))\n"
                "                    j0 = max(0, i - lb_d)\n"
                "                    j1 = i - 1\n"
                "                    if j1 - j0 >= 2:\n"
                "                        if act == 'BUY':\n"
                "                            j_ext = j0 + int(np.argmin(ctx['lo'][j0:j1]))\n"
                "                            if ctx['lo'][i] <= ctx['lo'][j_ext] * 1.001 and r_now > float(rsi_arr[j_ext]) + 1.0:\n"
                "                                dv_ok = True\n"
                "                        else:\n"
                "                            j_ext = j0 + int(np.argmax(ctx['hi'][j0:j1]))\n"
                "                            if ctx['hi'][i] >= ctx['hi'][j_ext] * 0.999 and r_now < float(rsi_arr[j_ext]) - 1.0:\n"
                "                                dv_ok = True\n"
                "                if req_hk and allow_dv:\n"
                "                    pass_rsi = hk_ok or dv_ok\n"
                "                elif req_hk:\n"
                "                    pass_rsi = hk_ok\n"
                "                else:\n"
                "                    pass_rsi = dv_ok\n"
                "                if not pass_rsi:\n"
                "                    _trad_stats['rej_rsi'] += 1\n"
                "                    return False\n"
                "\n"
                "        if _use_vwap:\n"
                "            min_z = float(getattr(CFG, 'VWAP_MIN_Z', 1.0))\n"
                "            c_px = float(ctx['cl'][i])\n"
                "            vw_px = float(ctx['vwap'][i])\n"
                "            vz = float(ctx['vwap_z'][i])\n"
                "            if min_z <= 0.0:\n"
                "                vw_ok = (c_px < vw_px) if act == 'BUY' else (c_px > vw_px)\n"
                "            else:\n"
                "                vw_ok = (vz <= -min_z) if act == 'BUY' else (vz >= min_z)\n"
                "            if not vw_ok:\n"
                "                _trad_stats['rej_vwap'] += 1\n"
                "                return False\n"
                "\n"
                "        if _rvol_min > 0.0:\n"
                "            v_sma = float(ctx['vol_sma'][i])\n"
                "            v_cur = float(ctx['vo'][i])\n"
                "            if v_sma > 0.0 and (v_cur / v_sma) < _rvol_min:\n"
                "                _trad_stats['rej_rvol'] += 1\n"
                "                return False\n"
                "\n"
                "        _trad_stats['kept'] += 1\n"
                "        return True\n"
                "\n"
                "    for sym, ad in assets.items():"
            ),
        ),
        PatchOp(
            name="4. Prepare indicator context per symbol in build_signals()",
            old=(
                "    for sym, ad in assets.items():\n"
                "        n = len(ad.score)"
            ),
            new=(
                "    for sym, ad in assets.items():\n"
                "        _trad_ctx = _trad_prepare(ad, mode)\n"
                "        n = len(ad.score)"
            ),
        ),
        PatchOp(
            name="5. Enforce traditional indicators gate inside build_signals() bar loop",
            old=(
                "                            # Trending — reject regardless of direction.\n"
                "                            # Mean-reversion should not fight a strong trend.\n"
                "                            continue\n"
                "\n"
                "            # ══ [ADAPTIVE FIX #4] dynamic per-asset MIN_SCORE ══"
            ),
            new=(
                "                            # Trending — reject regardless of direction.\n"
                "                            # Mean-reversion should not fight a strong trend.\n"
                "                            continue\n"
                "\n"
                "            # ══ [TRADITIONAL INDICATORS] ADX / RSI / Rolling VWAP / RVOL ══\n"
                "            if _use_any_trad and not _trad_pass(_trad_ctx, ci, action):\n"
                "                continue\n"
                "\n"
                "            # ══ [ADAPTIVE FIX #4] dynamic per-asset MIN_SCORE ══"
            ),
        ),
        PatchOp(
            name="6. Log traditional indicators filter stats at end of build_signals()",
            old=(
                "    sigs.sort(key=lambda s: (s.timestamp, -s.score))\n"
                "    return sigs"
            ),
            new=(
                "    if _use_any_trad and _trad_stats['checked'] > 0:\n"
                "        _ts_now = time.time()\n"
                "        _ts_prev = getattr(build_signals, '_last_trad_log_ts', 0.0)\n"
                "        if mode == 'backtest' or (_ts_now - _ts_prev) >= 300.0:\n"
                "            build_signals._last_trad_log_ts = _ts_now\n"
                "            log.info(\n"
                "                f\"[TradInd] checked={_trad_stats['checked']} kept={_trad_stats['kept']} | \"\n"
                "                f\"rej(adx={_trad_stats['rej_adx']}, rsi={_trad_stats['rej_rsi']}, \"\n"
                "                f\"vwap={_trad_stats['rej_vwap']}, rvol={_trad_stats['rej_rvol']})\"\n"
                "            )\n"
                "    sigs.sort(key=lambda s: (s.timestamp, -s.score))\n"
                "    return sigs"
            ),
        ),
        PatchOp(
            name="7. CLI flags for ADX, RSI, Rolling VWAP & RVOL",
            old=(
                "    p.add_argument(\"--rule-min-score-sell\", type=int, default=None,\n"
                "                   help=\"Reject if #failure-rules matched >= this (default 2)\")"
            ),
            new=(
                "    p.add_argument(\"--rule-min-score-sell\", type=int, default=None,\n"
                "                   help=\"Reject if #failure-rules matched >= this (default 2)\")\n"
                "    # ══ [TRADITIONAL INDICATORS] CLI Options ══\n"
                "    p.add_argument(\"--adx-filter\", action=\"store_true\",\n"
                "                   help=\"Enable ADX+DI regime guard (blocks rising strong counter-trend)\")\n"
                "    p.add_argument(\"--adx-period\", type=int, default=None,\n"
                "                   help=\"ADX period (default 14)\")\n"
                "    p.add_argument(\"--adx-max\", type=float, default=None,\n"
                "                   help=\"ADX threshold to block counter-trend entry (default 28.0)\")\n"
                "    p.add_argument(\"--adx-strict\", action=\"store_true\",\n"
                "                   help=\"Block counter-trend whenever ADX >= --adx-max (even if hooking down)\")\n"
                "    p.add_argument(\"--rsi-filter\", action=\"store_true\",\n"
                "                   help=\"Enable RSI exhaustion filter\")\n"
                "    p.add_argument(\"--rsi-period\", type=int, default=None,\n"
                "                   help=\"RSI period (default 14)\")\n"
                "    p.add_argument(\"--rsi-buy-max\", type=float, default=None,\n"
                "                   help=\"Max RSI allowed for BUY (default 35.0)\")\n"
                "    p.add_argument(\"--rsi-sell-min\", type=float, default=None,\n"
                "                   help=\"Min RSI allowed for SELL (default 65.0)\")\n"
                "    p.add_argument(\"--rsi-hook\", action=\"store_true\",\n"
                "                   help=\"Require RSI turning in trade direction (RSI[t] > RSI[t-1] for BUY)\")\n"
                "    p.add_argument(\"--rsi-div\", action=\"store_true\",\n"
                "                   help=\"Allow/require bullish/bearish RSI divergence\")\n"
                "    p.add_argument(\"--rsi-div-lookback\", type=int, default=None,\n"
                "                   help=\"Lookback bars for RSI divergence (default 14)\")\n"
                "    p.add_argument(\"--vwap-filter\", action=\"store_true\",\n"
                "                   help=\"Enable Rolling VWAP distance filter\")\n"
                "    p.add_argument(\"--vwap-hours\", type=float, default=None,\n"
                "                   help=\"Rolling VWAP window in hours (default 0 = match N_HOURS)\")\n"
                "    p.add_argument(\"--vwap-min-z\", type=float, default=None,\n"
                "                   help=\"Min volume-weighted std stretch from VWAP (default 1.0; 0=above/below)\")\n"
                "    p.add_argument(\"--rvol-min\", type=float, default=None,\n"
                "                   help=\"Min Relative Volume vs SMA20(Volume) (e.g. 1.3; default 0=off)\")"
            ),
        ),
        PatchOp(
            name="8. main() wiring for traditional indicators CLI flags",
            old=(
                "    if args.rule_min_score_sell is not None:\n"
                "        CFG.RULE_MIN_SCORE_SELL = int(args.rule_min_score_sell)"
            ),
            new=(
                "    if args.rule_min_score_sell is not None:\n"
                "        CFG.RULE_MIN_SCORE_SELL = int(args.rule_min_score_sell)\n"
                "    if getattr(args, \"adx_filter\", False):\n"
                "        CFG.ADX_FILTER_ENABLED = True\n"
                "    if getattr(args, \"adx_period\", None) is not None:\n"
                "        CFG.ADX_PERIOD = max(2, int(args.adx_period))\n"
                "    if getattr(args, \"adx_max\", None) is not None:\n"
                "        CFG.ADX_MAX_THRESHOLD = float(args.adx_max)\n"
                "    if getattr(args, \"adx_strict\", False):\n"
                "        CFG.ADX_BLOCK_ANY_HIGH = True\n"
                "    if CFG.ADX_FILTER_ENABLED:\n"
                "        log.info(f\"[TradInd] ADX({CFG.ADX_PERIOD}) ENABLED | max={CFG.ADX_MAX_THRESHOLD:.1f} strict={CFG.ADX_BLOCK_ANY_HIGH}\")\n"
                "\n"
                "    if getattr(args, \"rsi_filter\", False):\n"
                "        CFG.RSI_FILTER_ENABLED = True\n"
                "    if getattr(args, \"rsi_period\", None) is not None:\n"
                "        CFG.RSI_PERIOD = max(2, int(args.rsi_period))\n"
                "    if getattr(args, \"rsi_buy_max\", None) is not None:\n"
                "        CFG.RSI_BUY_MAX = float(args.rsi_buy_max)\n"
                "    if getattr(args, \"rsi_sell_min\", None) is not None:\n"
                "        CFG.RSI_SELL_MIN = float(args.rsi_sell_min)\n"
                "    if getattr(args, \"rsi_hook\", False):\n"
                "        CFG.RSI_REQUIRE_HOOK = True\n"
                "    if getattr(args, \"rsi_div\", False):\n"
                "        CFG.RSI_ALLOW_DIVERGENCE = True\n"
                "    if getattr(args, \"rsi_div_lookback\", None) is not None:\n"
                "        CFG.RSI_DIV_LOOKBACK = max(4, int(args.rsi_div_lookback))\n"
                "    if CFG.RSI_FILTER_ENABLED:\n"
                "        log.info(\n"
                "            f\"[TradInd] RSI({CFG.RSI_PERIOD}) ENABLED | BUY<={CFG.RSI_BUY_MAX:.1f} \"\n"
                "            f\"SELL>={CFG.RSI_SELL_MIN:.1f} hook={CFG.RSI_REQUIRE_HOOK} div={CFG.RSI_ALLOW_DIVERGENCE}\"\n"
                "        )\n"
                "\n"
                "    if getattr(args, \"vwap_filter\", False):\n"
                "        CFG.VWAP_FILTER_ENABLED = True\n"
                "    if getattr(args, \"vwap_hours\", None) is not None:\n"
                "        CFG.VWAP_HOURS = max(0.0, float(args.vwap_hours))\n"
                "    if getattr(args, \"vwap_min_z\", None) is not None:\n"
                "        CFG.VWAP_MIN_Z = max(0.0, float(args.vwap_min_z))\n"
                "    if getattr(args, \"rvol_min\", None) is not None:\n"
                "        CFG.RVOL_MIN_MULT = max(0.0, float(args.rvol_min))\n"
                "    if CFG.VWAP_FILTER_ENABLED or CFG.RVOL_MIN_MULT > 0.0:\n"
                "        log.info(\n"
                "            f\"[TradInd] VWAP={'ON' if CFG.VWAP_FILTER_ENABLED else 'OFF'} \"\n"
                "            f\"(hours={CFG.VWAP_HOURS or 'auto(N)'}, min_z={CFG.VWAP_MIN_Z:.2f}) | \"\n"
                "            f\"RVOL_MIN={CFG.RVOL_MIN_MULT:.2f}\"\n"
                "        )"
            ),
        ),
    ]


def apply_patch(target_path: str, dry_run: bool = False, backup: bool = True) -> None:
    if not os.path.exists(target_path):
        raise FileNotFoundError(f"Target file not found: {target_path}")

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[SKIP] Patch marker already present in {target_path}. Nothing to do.")
        return

    patches = build_patches()
    for op in patches:
        cnt = src.count(op.old)
        if cnt != 1:
            raise RuntimeError(
                f"Anchor mismatch in '{op.name}': expected 1 occurrence, found {cnt}."
            )

    patched = src
    for op in patches:
        patched = patched.replace(op.old, op.new, 1)
        print(f"[OK]   Applied: {op.name}")

    if dry_run:
        print(f"[DRY-RUN] All {len(patches)} anchors verified cleanly; file was NOT modified.")
        return

    if backup:
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak_path = f"{target_path}.{ts_str}.bak"
        shutil.copy2(target_path, bak_path)
        print(f"[BAK]  Backup created: {bak_path}")

    tmp_path = f"{target_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(patched)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target_path)

    py_compile.compile(target_path, doraise=True)
    print(f"[PASS] Syntax verified via py_compile: {target_path}")


def _make_asset(mod, closes, highs=None, lows=None, volumes=None, train_end=50):
    import numpy as np
    import pandas as pd

    n = len(closes)
    if highs is None:
        highs = closes + 0.1
    if lows is None:
        lows = closes - 0.1
    if volumes is None:
        volumes = np.full(n, 1e6)
    idx = pd.date_range("2026-10-01", periods=n, freq="1h", tz="UTC")
    return mod.AssetData(
        symbol="TEST/USDT",
        closes=closes, highs=highs, lows=lows, volumes=volumes, timestamps=idx,
        X=np.zeros((n, 7)), sym_q=np.zeros(n, dtype=np.int32),
        H=np.ones(n), dH=np.zeros(n), d2H=np.zeros(n),
        E_therm=np.full(n, 0.005), F=np.zeros(n), dF=np.zeros(n),
        C=np.zeros(n), V=np.ones(n), h=np.ones(n, dtype=np.int32),
        score=np.full(n, 3.0), ema200=np.full(n, 100.0), ema_accel=np.zeros(n),
        atr14=np.full(n, 0.5), adv_usd=np.full(n, 1e9),
        KE=np.zeros(n), PE=np.zeros(n), ME=np.zeros(n), dKE=np.zeros(n),
        lya=np.zeros(n), tri=np.zeros(n, dtype=np.float32),
        T_info=np.full(n, 5.0), train_end=train_end, feat_start=0, km=None,
        dynamic_k=30, gauge_force=np.full(n, 0.5), friction=np.full(n, 0.1),
        delta_gap=np.full(n, 0.1), geodesic_accel=np.zeros(n), score_q95_train=1.0,
    )


def run_verification(target_path: str) -> None:
    import importlib.util
    import numpy as np

    spec = importlib.util.spec_from_file_location("qtt_trad_ind_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_trad_ind_mod"] = mod
    spec.loader.exec_module(mod)

    # All traditional indicators must default OFF
    assert mod.CFG.ADX_FILTER_ENABLED is False
    assert mod.CFG.RSI_FILTER_ENABLED is False
    assert mod.CFG.VWAP_FILTER_ENABLED is False
    assert mod.CFG.RVOL_MIN_MULT == 0.0

    # Common base config
    mod.CFG.N = 24
    mod.CFG.GAUGE_FILTER_ENABLED = False
    mod.CFG.SELL_ENABLED = False
    mod.CFG.SR_FILTER_ENABLED = False
    mod.CFG.FILTER_ENABLED = False
    mod.CFG.REGIME_FILTER_ENABLED = False
    mod.CFG.SL_FILTER_REJECT_OVER_CAP = False
    mod.CFG.TF_HOURS = 1.0

    # ── 1. Test ADX blocks strong rising downtrend, allows low-ADX dip ──
    n = 90
    c_crash = np.full(n, 100.0)
    # Strong monotonic 18-bar downtrend at ci=75..85 -> rising ADX > 40, -DI >> +DI, z_dev < -2
    for k in range(70, 86):
        c_crash[k] = c_crash[k - 1] * 0.985
    ad_crash = _make_asset(mod, c_crash, highs=c_crash * 1.002, lows=c_crash * 0.998, train_end=40)

    mod.CFG.ADX_FILTER_ENABLED = False
    sigs_no_adx = mod.build_signals({"TEST/USDT": ad_crash}, mode="backtest")
    assert len(sigs_no_adx) > 0

    mod.CFG.ADX_FILTER_ENABLED = True
    mod.CFG.ADX_MAX_THRESHOLD = 28.0
    mod.CFG.ADX_BLOCK_ANY_HIGH = False
    sigs_with_adx = mod.build_signals({"TEST/USDT": ad_crash}, mode="backtest")
    assert len(sigs_with_adx) < len(sigs_no_adx), "ADX filter should reject accelerating crash bars"
    mod.CFG.ADX_FILTER_ENABLED = False
    print(f"[TEST] 1. ADX filter passed ({len(sigs_no_adx)} -> {len(sigs_with_adx)} signals on crash)")

    # ── 2. Test RSI + Hook + Divergence ──
    c_rsi = np.full(n, 100.0)
    # Steady drop into bar 80 (RSI still falling), then small bounce at bar 81 (RSI hooks up while z_dev still <= -2)
    for k in range(70, 81):
        c_rsi[k] = c_rsi[k - 1] - 0.5
    c_rsi[81] = c_rsi[80] + 0.15  # RSI hooks up; still well below mean -> z_dev <= -2.0
    ad_rsi = _make_asset(mod, c_rsi, train_end=40)

    mod.CFG.RSI_FILTER_ENABLED = True
    mod.CFG.RSI_BUY_MAX = 35.0
    mod.CFG.RSI_REQUIRE_HOOK = True
    mod.CFG.RSI_ALLOW_DIVERGENCE = False
    sigs_hk = mod.build_signals({"TEST/USDT": ad_rsi}, mode="backtest")
    # Bar 80 must be rejected (still falling), bar 81 accepted (hooked up!)
    cis_hk = [s.close_idx for s in sigs_hk]
    assert 80 not in cis_hk and 81 in cis_hk, f"Expected bar 80 rejected & 81 accepted by RSI hook, got {cis_hk}"

    # Bullish divergence test: bar 77 low=93.0 (RSI low), bar 81 lower low=92.5 with higher RSI
    c_div = np.full(n, 100.0)
    c_div[74:78] = [97.0, 95.0, 93.5, 93.0]
    c_div[78:81] = [95.0, 96.0, 94.5]
    c_div[81] = 92.8
    lo_div = c_div - 0.05
    lo_div[77] = 93.0
    lo_div[81] = 92.5
    ad_div = _make_asset(mod, c_div, highs=c_div + 0.05, lows=lo_div, train_end=40)
    mod.CFG.RSI_REQUIRE_HOOK = False
    mod.CFG.RSI_ALLOW_DIVERGENCE = True
    mod.CFG.RSI_BUY_MAX = 45.0
    sigs_dv = mod.build_signals({"TEST/USDT": ad_div}, mode="backtest")
    assert any(s.close_idx == 81 for s in sigs_dv), "Expected bullish RSI divergence accepted at bar 81"
    mod.CFG.RSI_FILTER_ENABLED = False
    mod.CFG.RSI_ALLOW_DIVERGENCE = False
    print("[TEST] 2. RSI filter (zone + hook + divergence) passed")

    # ── 3. Test Rolling VWAP + RVOL ──
    c_vw = np.full(n, 100.0)
    v_vw = np.full(n, 1000.0)
    v_vw[65:75] = 50000.0  # heavy volume anchored VWAP around 100.0
    c_vw[80] = 97.0
    v_vw[80] = 300.0       # low volume at bar 80 -> fails RVOL=1.3
    c_vw[81] = 96.5
    v_vw[81] = 10000.0     # climax volume at bar 81 -> passes VWAP + RVOL=1.3!
    ad_vw = _make_asset(mod, c_vw, volumes=v_vw, train_end=40)

    mod.CFG.VWAP_FILTER_ENABLED = True
    mod.CFG.VWAP_HOURS = 24.0
    mod.CFG.VWAP_MIN_Z = 1.0
    mod.CFG.RVOL_MIN_MULT = 1.3
    sigs_vw = mod.build_signals({"TEST/USDT": ad_vw}, mode="backtest")
    cis_vw = [s.close_idx for s in sigs_vw]
    assert 80 not in cis_vw and 81 in cis_vw, f"Expected bar 80 rejected (low RVOL) & 81 accepted, got {cis_vw}"
    print("[TEST] 3. Rolling VWAP + RVOL climax filter passed")
    print("[PASS] All traditional indicator verification tests succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Add ADX, RSI, and Rolling VWAP/RVOL indicators with CLI flags."
    )
    parser.add_argument(
        "--target",
        default=DEFAULT_TARGET,
        help=f"Path to target python file (default: {DEFAULT_TARGET})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify patch anchors without modifying the target file",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip creating a .bak copy before patching",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run offline verification tests against the patched file",
    )
    args = parser.parse_args()

    apply_patch(
        target_path=args.target,
        dry_run=args.dry_run,
        backup=(not args.no_backup),
    )
    if args.verify and not args.dry_run:
        run_verification(args.target)


if __name__ == "__main__":
    main()
