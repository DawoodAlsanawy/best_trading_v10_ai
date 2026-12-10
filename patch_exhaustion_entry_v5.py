#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_exhaustion_entry_v5.py
────────────────────────────
Implements Dissipative Exhaustion Entry (P_exhaust target + Sub-bar
Touch & Deceleration Confirmation -> Marketable execution) with full
Backtest <-> Live parity on QTT v6.1 (PHASE3-SLICER-V1-APPLIED).
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [EXHAUSTION-ENTRY-V5-APPLIED] ═══"


def _apply_patch_step(
    src: str,
    name: str,
    old: str,
    new: str,
    expected_count: int = 1,
) -> Tuple[str, str]:
    if new in src and old not in src:
        return src, f"SKIP (already applied): {name}"

    cnt = src.count(old)
    if cnt != expected_count:
        raise RuntimeError(
            f"[ABORT] Anchor mismatch for '{name}': "
            f"expected {expected_count} occurrence(s), found {cnt}."
        )
    return src.replace(old, new, expected_count), f"OK: {name}"


def build_patches() -> List[Tuple[str, str, str, int]]:
    return [
        # 0. Header marker
        (
            "Add V5 header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
        ),
        # 1. Config fields
        (
            "Config fields for Dissipative Exhaustion Entry",
            "    REVERSAL_FILL_AT:        str   = \"target\"  # [REV-FIX v1] realizable: confirm-bar close (was \"target\")",
            "    REVERSAL_FILL_AT:        str   = \"target\"  # [REV-FIX v1] realizable: confirm-bar close (was \"target\")\n"
            "    # ══ [EXHAUSTION ENTRY v5] Dissipative Stopping-Point Target ══\n"
            "    EXHAUSTION_ENTRY_ENABLED: bool = False\n"
            "    EXHAUSTION_KAPPA: float = 1.20\n"
            "    EXHAUSTION_MIN_SIGMA: float = 0.35\n"
            "    EXHAUSTION_MAX_SIGMA: float = 2.50\n"
            "    EXHAUSTION_CONFIRM_MODE: str = \"close_back\"\n"
            "    EXHAUSTION_MISS_TP_FRAC: float = 0.45\n"
            "    EXHAUSTION_MAX_HOURS: float = 8.0\n"
            "    EXHAUSTION_W_KE: float = 0.45\n"
            "    EXHAUSTION_W_ACCEL: float = 0.35\n"
            "    EXHAUSTION_W_GAUGE: float = 0.20\n"
            "    EXHAUSTION_C_FRIC: float = 3.0\n"
            "    EXHAUSTION_C_PE: float = 0.50\n"
            "    EXHAUSTION_USE_P_ACT: bool = True\n"
            "    EXHAUSTION_P_ACT_MIN: float = 0.35",
            1,
        ),
        # 2. Add _compute_exhaustion_target right before build_signals
        (
            "Add _compute_exhaustion_target physics solver",
            "def build_signals(assets, mode=\"backtest\"):",
            "def _compute_exhaustion_target(p: float, action: str, ad, fi: int, cfg) -> Tuple[float, float]:\n"
            "    \"\"\"\n"
            "    Causal Dissipative Work-Energy Turning-Point Solver:\n"
            "      Calculates P_exhaust where counter-momentum energy (KE, counter-accel,\n"
            "      gauge current) is dissipated by entropic friction (Gamma) & potential (PE).\n"
            "    Returns (target_price, delta_exhaust_abs).\n"
            "    \"\"\"\n"
            "    try:\n"
            "        sigma_frac = float(ad.E_therm[fi]) if 0 <= fi < len(ad.E_therm) else 0.01\n"
            "        if not np.isfinite(sigma_frac) or sigma_frac <= 1e-6:\n"
            "            sigma_frac = 0.01\n"
            "        sigma_price = sigma_frac * float(p)\n"
            "        lo = max(0, int(fi) - 200)\n"
            "\n"
            "        ke_now = float(ad.KE[fi]) if 0 <= fi < len(ad.KE) else 0.0\n"
            "        ke_win = ad.KE[lo: fi + 1]\n"
            "        ke_pos = ke_win[ke_win > 0]\n"
            "        ke_med = float(np.median(ke_pos)) if len(ke_pos) > 0 else max(ke_now, 1e-12)\n"
            "        ke_norm = float(np.clip(ke_now / max(ke_med, 1e-12), 0.0, 4.0))\n"
            "\n"
            "        sign = 1.0 if action == \"BUY\" else -1.0\n"
            "        ga_now = float(ad.geodesic_accel[fi]) if 0 <= fi < len(ad.geodesic_accel) else 0.0\n"
            "        a_counter = max(0.0, -sign * ga_now)\n"
            "        ga_win = np.abs(ad.geodesic_accel[lo: fi + 1])\n"
            "        ga_pos = ga_win[ga_win > 0]\n"
            "        ga_med = float(np.median(ga_pos)) if len(ga_pos) > 0 else max(a_counter, 1e-12)\n"
            "        a_norm = float(np.clip(a_counter / max(ga_med, 1e-12), 0.0, 4.0))\n"
            "\n"
            "        gf_now = float(ad.gauge_force[fi]) if 0 <= fi < len(ad.gauge_force) else 0.0\n"
            "        gf_win = ad.gauge_force[lo: fi + 1]\n"
            "        gf_pos = gf_win[gf_win > 0]\n"
            "        gf_med = float(np.median(gf_pos)) if len(gf_pos) > 0 else max(gf_now, 1e-12)\n"
            "        gf_norm = float(np.clip(gf_now / max(gf_med, 1e-12), 0.0, 4.0))\n"
            "\n"
            "        pe_now = float(ad.PE[fi]) if 0 <= fi < len(ad.PE) else 0.0\n"
            "        pe_win = ad.PE[lo: fi + 1]\n"
            "        pe_pos = pe_win[pe_win > 0]\n"
            "        pe_med = float(np.median(pe_pos)) if len(pe_pos) > 0 else max(pe_now, 1e-12)\n"
            "        pe_norm = float(np.clip(pe_now / max(pe_med, 1e-12), 0.0, 4.0))\n"
            "\n"
            "        fric_now = float(ad.friction[fi]) if 0 <= fi < len(ad.friction) else 0.15\n"
            "        if not np.isfinite(fric_now) or fric_now < 0.0:\n"
            "            fric_now = 0.15\n"
            "\n"
            "        e_push = (\n"
            "            float(getattr(cfg, 'EXHAUSTION_W_KE', 0.45)) * ke_norm\n"
            "            + float(getattr(cfg, 'EXHAUSTION_W_ACCEL', 0.35)) * a_norm\n"
            "            + float(getattr(cfg, 'EXHAUSTION_W_GAUGE', 0.20)) * gf_norm\n"
            "        )\n"
            "        r_brake = (\n"
            "            1.0\n"
            "            + float(getattr(cfg, 'EXHAUSTION_C_FRIC', 3.0)) * fric_now\n"
            "            + float(getattr(cfg, 'EXHAUSTION_C_PE', 0.50)) * pe_norm\n"
            "        )\n"
            "        raw_sig = float(getattr(cfg, 'EXHAUSTION_KAPPA', 1.20)) * (e_push / max(r_brake, 1e-6))\n"
            "        exh_sig = float(np.clip(\n"
            "            raw_sig,\n"
            "            float(getattr(cfg, 'EXHAUSTION_MIN_SIGMA', 0.35)),\n"
            "            float(getattr(cfg, 'EXHAUSTION_MAX_SIGMA', 2.50)),\n"
            "        ))\n"
            "        delta_p = exh_sig * sigma_price\n"
            "        tgt = (float(p) - delta_p) if action == \"BUY\" else (float(p) + delta_p)\n"
            "        if tgt <= 0.0 or not np.isfinite(tgt):\n"
            "            return float(p), 0.0\n"
            "        return float(tgt), float(delta_p)\n"
            "    except Exception:\n"
            "        return float(p), 0.0\n"
            "\n\n"
            "def build_signals(assets, mode=\"backtest\"):",
            1,
        ),
        # 3. build_signals: optional P_activation gate + Exhaustion target
        (
            "build_signals P_activation gate for exhaustion mode",
            "            force_mag = abs(geo_accel) + 1e-9\n"
            "            P_activation = np.exp(-fric_val / (force_mag * T_info))\n"
            "            \n"
            "            # لا ندخل إلا إذا كان احتمال التفاعل والتغلب على الاحتكاك الحراري أكبر من 35%\n"
            "#            if P_activation < 0.35:\n"
            "#                continue",
            "            force_mag = abs(geo_accel) + 1e-9\n"
            "            P_activation = np.exp(-fric_val / (force_mag * T_info))\n"
            "            if (getattr(CFG, 'EXHAUSTION_ENTRY_ENABLED', False)\n"
            "                    and getattr(CFG, 'EXHAUSTION_USE_P_ACT', True)\n"
            "                    and P_activation < float(getattr(CFG, 'EXHAUSTION_P_ACT_MIN', 0.35))):\n"
            "                continue",
            1,
        ),
        (
            "build_signals compute P_exhaust as tunnel_entry_p",
            "            _entry_dip = max(_friction_dip, 0.5 * _atr_dip)\n"
            "            if _entry_dip <= 0.0:\n"
            "                _entry_dip = p * 0.001\n"
            "\n"
            "            tunnel_entry_p = (p - _entry_dip) if action == \"BUY\" \\\n"
            "                             else (p + _entry_dip)",
            "            if getattr(CFG, 'EXHAUSTION_ENTRY_ENABLED', False):\n"
            "                tunnel_entry_p, _entry_dip = _compute_exhaustion_target(p, action, ad, fi, CFG)\n"
            "            else:\n"
            "                _entry_dip = max(_friction_dip, 0.5 * _atr_dip)\n"
            "                if _entry_dip <= 0.0:\n"
            "                    _entry_dip = p * 0.001\n"
            "                tunnel_entry_p = (p - _entry_dip) if action == \"BUY\" else (p + _entry_dip)",
            1,
        ),
        # 4. Backtest sub-bar scanner _check_exhaustion_fill_subbars
        (
            "Add _check_exhaustion_fill_subbars before precompute_entry_fills",
            "def precompute_entry_fills(",
            "def _check_exhaustion_fill_subbars(ad, sig, target0, cfg,\n"
            "                                   first_main_ci, deadline_main_ci):\n"
            "    \"\"\"\n"
            "    Backtest scanner for Dissipative Exhaustion Entry:\n"
            "      1) Missed-Train Guard before touch.\n"
            "      2) Touch at P_exhaust (reject if SL pierced on touch).\n"
            "      3) Deceleration/Bounce confirmation -> fill at confirm sub-bar close.\n"
            "      4) Pre-entry SL breach guard during bounce wait.\n"
            "    \"\"\"\n"
            "    if ad.sub_highs is None or ad.sub_closes is None or ad.sub_per_main < 2:\n"
            "        return None\n"
            "    action = sig.action\n"
            "    sub_pm = int(ad.sub_per_main)\n"
            "    start_main = int(sig.close_idx) + 1\n"
            "    end_main = min(int(deadline_main_ci), ad.sub_highs.shape[0])\n"
            "    if end_main <= start_main:\n"
            "        return None\n"
            "\n"
            "    sh = ad.sub_highs[start_main:end_main].reshape(-1)\n"
            "    sl = ad.sub_lows[start_main:end_main].reshape(-1)\n"
            "    sc = ad.sub_closes[start_main:end_main].reshape(-1)\n"
            "    n_flat = sh.size\n"
            "    if n_flat == 0:\n"
            "        return None\n"
            "\n"
            "    ref_p = float(getattr(sig, 'entry_ref_price', 0.0) or target0)\n"
            "    tp_dist = abs(float(sig.tp1) - float(target0))\n"
            "    miss_thr = float(getattr(cfg, 'EXHAUSTION_MISS_TP_FRAC', 0.45)) * tp_dist\n"
            "    sig_sl = float(sig.sl)\n"
            "\n"
            "    touch_k = -1\n"
            "    for k in range(n_flat):\n"
            "        if not (np.isfinite(sl[k]) and np.isfinite(sh[k])):\n"
            "            continue\n"
            "        if action == \"BUY\":\n"
            "            if tp_dist > 0 and sh[k] >= ref_p + miss_thr:\n"
            "                return None\n"
            "            if sl[k] <= target0:\n"
            "                if sl[k] <= sig_sl:\n"
            "                    return None\n"
            "                touch_k = k\n"
            "                break\n"
            "        else:\n"
            "            if tp_dist > 0 and sl[k] <= ref_p - miss_thr:\n"
            "                return None\n"
            "            if sh[k] >= target0:\n"
            "                if sh[k] >= sig_sl:\n"
            "                    return None\n"
            "                touch_k = k\n"
            "                break\n"
            "    if touch_k < 0:\n"
            "        return None\n"
            "\n"
            "    bounce_win = max(1, int(getattr(cfg, 'REVERSAL_BOUNCE_SUBBARS', 4)))\n"
            "    b0 = touch_k + 1\n"
            "    b1 = min(b0 + bounce_win, n_flat)\n"
            "    if b1 <= b0:\n"
            "        return None\n"
            "\n"
            "    mode = str(getattr(cfg, 'EXHAUSTION_CONFIRM_MODE', 'close_back'))\n"
            "    confirm_k = -1\n"
            "    sigma_bar = 0.01\n"
            "    fi = int(sig.feat_idx)\n"
            "    if 0 <= fi < len(ad.E_therm) and np.isfinite(ad.E_therm[fi]) and ad.E_therm[fi] > 1e-9:\n"
            "        sigma_bar = float(ad.E_therm[fi])\n"
            "    thr = float(getattr(cfg, 'REVERSAL_CONFIRM_KAPPA', 0.20)) * sigma_bar * float(target0)\n"
            "\n"
            "    for k in range(b0, b1):\n"
            "        if action == \"BUY\" and np.isfinite(sl[k]) and sl[k] <= sig_sl:\n"
            "            return None\n"
            "        if action == \"SELL\" and np.isfinite(sh[k]) and sh[k] >= sig_sl:\n"
            "            return None\n"
            "        c = sc[k]\n"
            "        if not np.isfinite(c):\n"
            "            continue\n"
            "        if mode == \"close_back\":\n"
            "            if (action == \"BUY\" and c > target0) or (action == \"SELL\" and c < target0):\n"
            "                confirm_k = k\n"
            "                break\n"
            "        elif mode == \"sigma_bounce\":\n"
            "            if (action == \"BUY\" and (c - target0) > thr) or (action == \"SELL\" and (target0 - c) > thr):\n"
            "                confirm_k = k\n"
            "                break\n"
            "        elif mode == \"bar_color\":\n"
            "            cp = sc[k - 1] if k > 0 and np.isfinite(sc[k - 1]) else c\n"
            "            if (action == \"BUY\" and c > cp) or (action == \"SELL\" and c < cp):\n"
            "                confirm_k = k\n"
            "                break\n"
            "    if confirm_k < 0:\n"
            "        return None\n"
            "\n"
            "    confirm_main = start_main + (confirm_k // sub_pm)\n"
            "    _entry_sub = confirm_k % sub_pm\n"
            "    fill_px = float(sc[confirm_k]) if np.isfinite(sc[confirm_k]) else float(target0)\n"
            "    _REV_ENTRY_SUB[(str(sig.symbol), int(sig.close_idx))] = int(_entry_sub)\n"
            "    return (int(confirm_main), float(fill_px))\n"
            "\n\n"
            "def precompute_entry_fills(",
            1,
        ),
        # 5. precompute_entry_fills: route EXHAUSTION_ENTRY_ENABLED before marketable shortcut
        (
            "precompute_entry_fills handle EXHAUSTION_ENTRY_ENABLED",
            "            # ═══ [REVERSAL-CONFIRM] Touch-and-Bounce on SUB-BARS ═══",
            "            # ═══ [EXHAUSTION-ENTRY] Dissipative Stopping-Point + Bounce ═══\n"
            "            if getattr(CFG, 'EXHAUSTION_ENTRY_ENABLED', False):\n"
            "                _max_h_ex = float(getattr(CFG, 'EXHAUSTION_MAX_HOURS', 8.0))\n"
            "                _max_mb_ex = max(1, int(np.ceil(_max_h_ex / max(float(CFG.TF_HOURS), 1e-6))))\n"
            "                _dl_ex = min(sig.close_idx + _max_mb_ex + 1, n_bars)\n"
            "                _exh_res = _check_exhaustion_fill_subbars(\n"
            "                    ad, sig, target0, CFG, sig.close_idx + 1, _dl_ex,\n"
            "                )\n"
            "                if _exh_res is None:\n"
            "                    result[sig_i] = None\n"
            "                    continue\n"
            "                result[sig_i] = ('EXH', int(_exh_res[0]), float(_exh_res[1]))\n"
            "                continue\n"
            "\n"
            "            # ═══ [REVERSAL-CONFIRM] Touch-and-Bounce on SUB-BARS ═══",
            1,
        ),
        # 6. simulate_portfolio: handle 'EXH' as taker + sub-bar entry index
        (
            "simulate_portfolio accept EXH tuple",
            "        if len(fill_info) >= 2 and isinstance(fill_info[0], str):\n"
            "            if fill_info[0] == 'S1':\n"
            "                _, opt_ci, opt_px = fill_info",
            "        if len(fill_info) >= 2 and isinstance(fill_info[0], str):\n"
            "            if fill_info[0] in ('S1', 'EXH'):\n"
            "                _, opt_ci, opt_px = fill_info",
            1,
        ),
        (
            "simulate_portfolio mark EXH as taker entry",
            "        _is_mkt_entry = bool(\n"
            "            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
            "            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
            "            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
            "            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)\n"
            "        )",
            "        _is_exh_entry = (isinstance(fill_info, tuple) and len(fill_info) >= 1 and fill_info[0] == 'EXH')\n"
            "        _is_mkt_entry = _is_exh_entry or bool(\n"
            "            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
            "            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
            "            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
            "            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)\n"
            "        )",
            1,
        ),
        (
            "simulate_portfolio restore sub-bar entry index for EXH",
            "        if (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
            "                and isinstance(fill_info, tuple) and fill_info[0] == 'S1'):\n"
            "            _rk = (str(sym), int(sig.close_idx))\n"
            "            if _rk in _REV_ENTRY_SUB:\n"
            "                opt_sub_idx = int(_REV_ENTRY_SUB[_rk])",
            "        if ((getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
            "                or getattr(CFG, 'EXHAUSTION_ENTRY_ENABLED', False))\n"
            "                and isinstance(fill_info, tuple) and fill_info[0] in ('S1', 'EXH')):\n"
            "            _rk = (str(sym), int(sig.close_idx))\n"
            "            if _rk in _REV_ENTRY_SUB:\n"
            "                opt_sub_idx = int(_REV_ENTRY_SUB[_rk])",
            1,
        ),
        # 7. Live Watcher Extensions (_bar_confirms_bounce, _register_reversal_watcher, _rev_scan, monitor_reversal_watchers, _rev_handle_ready, _rev_advance_filling)
        (
            "_bar_confirms_bounce support per-watcher confirm_mode",
            "    mode = str(CFG.REVERSAL_CONFIRM_MODE)",
            "    mode = str(w.get(\"confirm_mode\") or CFG.REVERSAL_CONFIRM_MODE)",
            1,
        ),
        (
            "_register_reversal_watcher support EXHAUSTION_MAX_HOURS & SL pre-breach check",
            "    start_ts = sig_epoch + main_sec              # first sub-bar of bar N+1\n"
            "    expire_ts = start_ts + (tw + bw + lat + 2) * sub_sec",
            "    start_ts = sig_epoch + main_sec              # first sub-bar of bar N+1\n"
            "    _is_exh = bool(getattr(CFG, \"EXHAUSTION_ENTRY_ENABLED\", False))\n"
            "    if _is_exh:\n"
            "        expire_ts = start_ts + float(getattr(CFG, \"EXHAUSTION_MAX_HOURS\", 8.0)) * 3600.0\n"
            "    else:\n"
            "        expire_ts = start_ts + (tw + bw + lat + 2) * sub_sec",
            1,
        ),
        (
            "_register_reversal_watcher guard immediate SL breach & store exhaustion fields",
            "    initial_status = \"WAITING_BOUNCE\" if already_touched else \"WAITING_TOUCH\"\n"
            "    initial_touch_k = 0 if already_touched else -1",
            "    if _is_exh:\n"
            "        if (sig.action == \"BUY\" and current_px <= float(sig.sl)) or (\n"
            "                sig.action == \"SELL\" and current_px >= float(sig.sl)):\n"
            "            log.info(f\"[LiveExh] {sym} already pierced SL {sig.sl:.6f} (curr={current_px:.6f}) — skip\")\n"
            "            return False\n"
            "    initial_status = \"WAITING_BOUNCE\" if already_touched else \"WAITING_TOUCH\"\n"
            "    initial_touch_k = 0 if already_touched else -1",
            1,
        ),
        (
            "_register_reversal_watcher store is_exhaustion & entry_ref_price",
            "        \"order_px\": 0.0, \"cancel_req\": False,\n"
            "    }",
            "        \"order_px\": 0.0, \"cancel_req\": False,\n"
            "        \"is_exhaustion\": _is_exh,\n"
            "        \"entry_ref_price\": float(getattr(sig, \"entry_ref_price\", 0.0) or _bt_target),\n"
            "        \"confirm_mode\": str(getattr(CFG, \"EXHAUSTION_CONFIRM_MODE\", \"close_back\") if _is_exh else CFG.REVERSAL_CONFIRM_MODE),\n"
            "    }",
            1,
        ),
        (
            "_rev_scan add Missed-Train & Pre-Entry SL Breach guards for exhaustion mode",
            "        if st == \"WAITING_TOUCH\":\n"
            "            if k >= tw:\n"
            "                _rev_expire(w, \"touch_window\")\n"
            "                w[\"last_scan_ts\"] = ts\n"
            "                break\n"
            "            if np.isfinite(h) and np.isfinite(l):\n"
            "                if ((action == \"BUY\" and l <= target)\n"
            "                        or (action == \"SELL\" and h >= target)):\n"
            "                    w[\"status\"] = \"WAITING_BOUNCE\"\n"
            "                    w[\"touch_k\"] = k\n"
            "                    log.info(f\"[LiveRev] {sym} TOUCH k={k} \"\n"
            "                             f\"@ {pd.Timestamp(ts, unit='s', tz='UTC')}\")",
            "        if st == \"WAITING_TOUCH\":\n"
            "            _is_exh_w = bool(w.get(\"is_exhaustion\", False))\n"
            "            if (not _is_exh_w) and k >= tw:\n"
            "                _rev_expire(w, \"touch_window\")\n"
            "                w[\"last_scan_ts\"] = ts\n"
            "                break\n"
            "            if np.isfinite(h) and np.isfinite(l):\n"
            "                if _is_exh_w:\n"
            "                    _ref_p = float(w.get(\"entry_ref_price\") or target)\n"
            "                    _tp_d = float(w.get(\"orig_tp_dist\") or 0.0)\n"
            "                    _miss_thr = float(getattr(CFG, \"EXHAUSTION_MISS_TP_FRAC\", 0.45)) * _tp_d\n"
            "                    _sl_lvl = float(w.get(\"sig_sl\") or 0.0)\n"
            "                    if _tp_d > 0 and ((action == \"BUY\" and h >= _ref_p + _miss_thr)\n"
            "                                      or (action == \"SELL\" and l <= _ref_p - _miss_thr)):\n"
            "                        _rev_expire(w, \"missed_train\")\n"
            "                        w[\"last_scan_ts\"] = ts\n"
            "                        break\n"
            "                    if _sl_lvl > 0 and ((action == \"BUY\" and l <= _sl_lvl)\n"
            "                                        or (action == \"SELL\" and h >= _sl_lvl)):\n"
            "                        _rev_expire(w, \"sl_breached_on_touch\")\n"
            "                        w[\"last_scan_ts\"] = ts\n"
            "                        break\n"
            "                if ((action == \"BUY\" and l <= target)\n"
            "                        or (action == \"SELL\" and h >= target)):\n"
            "                    w[\"status\"] = \"WAITING_BOUNCE\"\n"
            "                    w[\"touch_k\"] = k\n"
            "                    log.info(f\"[LiveRev] {sym} TOUCH k={k} \"\n"
            "                             f\"@ {pd.Timestamp(ts, unit='s', tz='UTC')}\")",
            1,
        ),
        (
            "_rev_scan add SL breach guard during WAITING_BOUNCE",
            "            # 2. مؤقت الزمن (Backstop)\n"
            "            if k > int(w[\"touch_k\"]) + bw:",
            "            if w.get(\"is_exhaustion\"):\n"
            "                _sl_b = float(w.get(\"sig_sl\") or 0.0)\n"
            "                if _sl_b > 0 and ((action == \"BUY\" and np.isfinite(l) and l <= _sl_b)\n"
            "                                  or (action == \"SELL\" and np.isfinite(h) and h >= _sl_b)):\n"
            "                    _rev_expire(w, \"sl_breached_before_bounce\")\n"
            "                    w[\"last_scan_ts\"] = ts\n"
            "                    break\n"
            "            # 2. مؤقت الزمن (Backstop)\n"
            "            if k > int(w[\"touch_k\"]) + bw:",
            1,
        ),
        (
            "_rev_handle_ready force marketable for exhaustion mode",
            "    _subbar_mode = bool(getattr(CFG, 'REV_SUBBAR_ENTRY_ENABLED', True))\n"
            "    _confirm_px = w.get(\"confirm_close_px\")\n"
            "    if _subbar_mode and _confirm_px:",
            "    _subbar_mode = bool(getattr(CFG, 'REV_SUBBAR_ENTRY_ENABLED', True)) and (not w.get(\"is_exhaustion\", False))\n"
            "    _confirm_px = w.get(\"confirm_close_px\")\n"
            "    if _subbar_mode and _confirm_px:",
            1,
        ),
        (
            "_rev_advance_filling check SL breach & use ENTRY_MARKETABLE_BUFFER_BPS for exhaustion",
            "    # ════════════════════════════════════════════════════════════════\n"
            "    # [SMART EXECUTION v2] Marketable Limit (الأصلي — fallback)\n"
            "    # ════════════════════════════════════════════════════════════════\n"
            "    orig_sl_dist = float(w.get(\"orig_sl_dist\", ref_px * 0.015))\n"
            "    max_slip_allowed = orig_sl_dist * 0.15 \n"
            "    \n"
            "    if action == \"BUY\":\n"
            "        marketable_px = px + max_slip_allowed\n"
            "    else:\n"
            "        marketable_px = px - max_slip_allowed",
            "    # ════════════════════════════════════════════════════════════════\n"
            "    # [SMART EXECUTION v2] Marketable Limit (الأصلي — fallback)\n"
            "    # ════════════════════════════════════════════════════════════════\n"
            "    if w.get(\"is_exhaustion\"):\n"
            "        _sl_f = float(w.get(\"sig_sl\") or 0.0)\n"
            "        if _sl_f > 0 and ((action == \"BUY\" and px <= _sl_f) or (action == \"SELL\" and px >= _sl_f)):\n"
            "            _rev_clear_order(w)\n"
            "            _rev_expire(w, \"sl_breached_at_fill\")\n"
            "            save_reversal_watchers()\n"
            "            return\n"
            "        _buf_bps = float(getattr(CFG, \"ENTRY_MARKETABLE_BUFFER_BPS\", 150.0))\n"
            "        try:\n"
            "            _ob_m = _rev_api(exchange.fetch_order_book, sym, 5, weight=2.0)\n"
            "            _bb_m = float((_ob_m.get(\"bids\") or [[px]])[0][0])\n"
            "            _ba_m = float((_ob_m.get(\"asks\") or [[px]])[0][0])\n"
            "            marketable_px = (_ba_m * (1.0 + _buf_bps * 1e-4)) if action == \"BUY\" else (_bb_m * (1.0 - _buf_bps * 1e-4))\n"
            "        except Exception:\n"
            "            marketable_px = (px * (1.0 + _buf_bps * 1e-4)) if action == \"BUY\" else (px * (1.0 - _buf_bps * 1e-4))\n"
            "    else:\n"
            "        orig_sl_dist = float(w.get(\"orig_sl_dist\", ref_px * 0.015))\n"
            "        max_slip_allowed = orig_sl_dist * 0.15\n"
            "        if action == \"BUY\":\n"
            "            marketable_px = px + max_slip_allowed\n"
            "        else:\n"
            "            marketable_px = px - max_slip_allowed",
            1,
        ),
        (
            "monitor_reversal_watchers run when EXHAUSTION_ENTRY_ENABLED",
            "def monitor_reversal_watchers(exchange, open_pos_live: Dict,\n"
            "                                assets: Optional[Dict] = None,\n"
            "                                cap_now=None, corr_cache=None) -> None:\n"
            "    if not getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False):",
            "def monitor_reversal_watchers(exchange, open_pos_live: Dict,\n"
            "                                assets: Optional[Dict] = None,\n"
            "                                cap_now=None, corr_cache=None) -> None:\n"
            "    if not (getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False)\n"
            "            or getattr(CFG, \"EXHAUSTION_ENTRY_ENABLED\", False)):",
            1,
        ),
        (
            "_live_keepalive run watchers when EXHAUSTION_ENTRY_ENABLED",
            "    try:\n"
            "        if getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False):\n"
            "            monitor_reversal_watchers(exchange, open_pos_live, assets=assets,",
            "    try:\n"
            "        if (getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False)\n"
            "                or getattr(CFG, \"EXHAUSTION_ENTRY_ENABLED\", False)):\n"
            "            monitor_reversal_watchers(exchange, open_pos_live, assets=assets,",
            1,
        ),
        (
            "run_live startup recover watchers when EXHAUSTION_ENTRY_ENABLED",
            "    # ══ [LiveRev] [REV-FIX v1] startup recovery: stale/legacy watchers, orphan entry orders ══\n"
            "    if getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False):",
            "    # ══ [LiveRev] [REV-FIX v1] startup recovery: stale/legacy watchers, orphan entry orders ══\n"
            "    if (getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False)\n"
            "            or getattr(CFG, \"EXHAUSTION_ENTRY_ENABLED\", False)):",
            1,
        ),
        (
            "run_live allow watcher registration & scanning when EXHAUSTION_ENTRY_ENABLED",
            "            if (len(open_pos_live) < effective_max\n"
            "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):",
            "            if (len(open_pos_live) < effective_max\n"
            "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
            "                    or getattr(CFG, 'EXHAUSTION_ENTRY_ENABLED', False)):",
            1,
        ),
        (
            "run_live register watcher for EXHAUSTION_ENTRY_ENABLED",
            "                            # ══ [LiveRev] register watcher instead ══\n"
            "                            if getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False):\n"
            "                                _ok = _register_reversal_watcher(\n"
            "                                    exchange, sym, sd, qty, sig,\n"
            "                                    int(dynamic_leverage), assets[sym],\n"
            "                                    cap_ref=(cap_live if 'cap_live' in dir() else None)\n"
            "                                )\n"
            "                                if _ok:\n"
            "                                    try:\n"
            "                                        save_reversal_watchers()\n"
            "                                    except Exception:\n"
            "                                        pass\n"
            "                                continue",
            "                            # ══ [LiveRev / Exhaustion] register watcher instead ══\n"
            "                            if (getattr(CFG, \"REVERSAL_CONFIRM_ENABLED\", False)\n"
            "                                    or getattr(CFG, \"EXHAUSTION_ENTRY_ENABLED\", False)):\n"
            "                                _ok = _register_reversal_watcher(\n"
            "                                    exchange, sym, sd, qty, sig,\n"
            "                                    int(dynamic_leverage), assets[sym],\n"
            "                                    cap_ref=(cap_live if 'cap_live' in dir() else None)\n"
            "                                )\n"
            "                                if _ok:\n"
            "                                    _mark_live_signal_consumed(sym, sig)\n"
            "                                    _save_live_consumed_signals()\n"
            "                                    try:\n"
            "                                        save_reversal_watchers()\n"
            "                                    except Exception:\n"
            "                                        pass\n"
            "                                continue",
            1,
        ),
        # 8. CLI flags in main()
        (
            "Add CLI flags for Exhaustion Entry in main()",
            "    p.add_argument(\"--reversal-fill\", type=str, default=None,\n"
            "                   choices=[\"target\",\"close\",\"best\"],\n"
            "                   help=\"Fill price source (default target)\")",
            "    p.add_argument(\"--reversal-fill\", type=str, default=None,\n"
            "                   choices=[\"target\",\"close\",\"best\"],\n"
            "                   help=\"Fill price source (default target)\")\n"
            "    p.add_argument(\"--exhaustion-entry\", action=\"store_true\",\n"
            "                   help=\"[V5] Enable Dissipative Exhaustion Target + Sub-bar Bounce -> Marketable\")\n"
            "    p.add_argument(\"--exhaustion-kappa\", type=float, default=None,\n"
            "                   help=\"[V5] Exhaustion stopping distance multiplier (default: 1.20)\")\n"
            "    p.add_argument(\"--exhaustion-max-hours\", type=float, default=None,\n"
            "                   help=\"[V5] Max hours to wait for P_exhaust touch (default: 8.0)\")\n"
            "    p.add_argument(\"--exhaustion-miss-tp\", type=float, default=None,\n"
            "                   help=\"[V5] Missed-train TP progress threshold (default: 0.45)\")\n"
            "    p.add_argument(\"--no-exhaustion-pact\", action=\"store_true\",\n"
            "                   help=\"[V5] Disable P_activation >= 0.35 gate in exhaustion mode\")",
            1,
        ),
        (
            "Wire Exhaustion Entry CLI flags in main()",
            "    if CFG.REVERSAL_CONFIRM_ENABLED:",
            "    if getattr(args, \"exhaustion_entry\", False):\n"
            "        CFG.EXHAUSTION_ENTRY_ENABLED = True\n"
            "    if getattr(args, \"exhaustion_kappa\", None) is not None:\n"
            "        CFG.EXHAUSTION_KAPPA = float(args.exhaustion_kappa)\n"
            "    if getattr(args, \"exhaustion_max_hours\", None) is not None:\n"
            "        CFG.EXHAUSTION_MAX_HOURS = float(args.exhaustion_max_hours)\n"
            "    if getattr(args, \"exhaustion_miss_tp\", None) is not None:\n"
            "        CFG.EXHAUSTION_MISS_TP_FRAC = float(args.exhaustion_miss_tp)\n"
            "    if getattr(args, \"no_exhaustion_pact\", False):\n"
            "        CFG.EXHAUSTION_USE_P_ACT = False\n"
            "    if CFG.EXHAUSTION_ENTRY_ENABLED:\n"
            "        log.info(f\"[Exhaustion-V5] ENABLED | kappa={CFG.EXHAUSTION_KAPPA} \"\n"
            "                 f\"max_h={CFG.EXHAUSTION_MAX_HOURS}h miss_tp={CFG.EXHAUSTION_MISS_TP_FRAC} \"\n"
            "                 f\"p_act={CFG.EXHAUSTION_USE_P_ACT}\")\n"
            "    if CFG.REVERSAL_CONFIRM_ENABLED:",
            1,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch QTT v6.1 with V5 Dissipative Exhaustion Entry."
    )
    parser.add_argument(
        "--file",
        default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v4.py",
        help="Path to the bot Python file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate all patches without writing changes",
    )
    args = parser.parse_args()

    target = os.path.abspath(args.file)
    if not os.path.exists(target):
        print(f"[ERROR] File not found: {target}", file=sys.stderr)
        return 1

    with open(target, "r", encoding="utf-8") as f:
        original_src = f.read()

    if PATCH_MARKER in original_src:
        print(f"[INFO] {PATCH_MARKER} already present in {target}. Verifying steps...")

    patched_src = original_src
    logs: List[str] = []
    for name, old, new, count in build_patches():
        patched_src, msg = _apply_patch_step(patched_src, name, old, new, count)
        logs.append(msg)

    for line in logs:
        print(" ", line)

    if args.dry_run:
        print("\n[DRY-RUN] Validation succeeded. No files were modified.")
        return 0

    if patched_src == original_src:
        print("\n[INFO] Nothing to update; file is already up to date.")
        return 0

    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target}.{ts}.bak"
    shutil.copy2(target, backup_path)
    print(f"\n[BACKUP] Saved to {backup_path}")

    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(patched_src)
        py_compile.compile(target, doraise=True)
        print(f"[SUCCESS] Patched and syntax-verified: {target}")
        return 0
    except Exception as exc:
        print(f"[ERROR] Verification failed ({exc}). Restoring backup...", file=sys.stderr)
        shutil.copy2(backup_path, target)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
