#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_subbar_equity_charts.py
─────────────────────────────
Upgrades Backtest equity & drawdown charts (quantum_v6_results.png,
quantum_v6_results_v2.png, and report.html) to plot Mark-to-Market Total
Equity after the close of EVERY sub-bar on a real UTC time axis.
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [SUBBAR-EQUITY-CHARTS-APPLIED] ═══"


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
            "Add SUBBAR-EQUITY-CHARTS header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
        ),
        # 1. Global holder & vectorized sub-bar MTM reconstructor before simulate_portfolio
        (
            "Add _LAST_SUBBAR_EQUITY and _build_subbar_equity_curve helper",
            "def simulate_portfolio(signals, assets, corr_matrix, mode=\"backtest\"):",
            "_LAST_SUBBAR_EQUITY: Dict = {'values': None, 'timestamps': None}\n"
            "\n\n"
            "def _build_subbar_equity_curve(mtm_records: List[Dict], assets: Dict, init_cap: float) -> None:\n"
            "    \"\"\"\n"
            "    Reconstructs Mark-to-Market Total Equity at the close of every sub-bar\n"
            "    (Realized Capital + Unrealized PnL of all open positions).\n"
            "    \"\"\"\n"
            "    global _LAST_SUBBAR_EQUITY\n"
            "    _LAST_SUBBAR_EQUITY = {'values': None, 'timestamps': None}\n"
            "    if not mtm_records or not assets:\n"
            "        return\n"
            "    try:\n"
            "        tf_sec = int(CFG.TF_SECONDS) if getattr(CFG, 'TF_SECONDS', 0) > 0 else 3600\n"
            "        sub_pm = 1\n"
            "        for _ad in assets.values():\n"
            "            if getattr(_ad, 'sub_per_main', 0) >= 2 and getattr(_ad, 'sub_closes', None) is not None:\n"
            "                sub_pm = int(_ad.sub_per_main)\n"
            "                break\n"
            "        sub_sec = max(1, tf_sec // max(sub_pm, 1))\n"
            "\n"
            "        asset_epochs: Dict[str, np.ndarray] = {}\n"
            "        for _s, _ad in assets.items():\n"
            "            _ts_idx = pd.DatetimeIndex(_ad.timestamps)\n"
            "            if _ts_idx.tz is None:\n"
            "                _ts_idx = _ts_idx.tz_localize('UTC')\n"
            "            asset_epochs[_s] = (_ts_idx.asi8 // 1_000_000_000).astype(np.int64)\n"
            "\n"
            "        def _event_epoch(sym_e: str, ci: int, sub_j: int, is_open: bool = False) -> int:\n"
            "            ep_arr = asset_epochs.get(sym_e)\n"
            "            if ep_arr is None or len(ep_arr) == 0:\n"
            "                return 0\n"
            "            ci_c = max(0, min(int(ci), len(ep_arr) - 1))\n"
            "            ad_e = assets[sym_e]\n"
            "            pm_e = int(getattr(ad_e, 'sub_per_main', 0) or 1)\n"
            "            ss_e = max(1, tf_sec // max(pm_e, 1))\n"
            "            if is_open:\n"
            "                j_eff = 0 if int(sub_j) < 0 else int(sub_j)\n"
            "                return int(ep_arr[ci_c]) + (j_eff + 1) * ss_e\n"
            "            j_eff = (pm_e - 1) if int(sub_j) < 0 else int(sub_j)\n"
            "            return int(ep_arr[ci_c]) + (j_eff + 1) * ss_e\n"
            "\n"
            "        t_min = min(_event_epoch(r['symbol'], r['entry_ci'], r['entry_sub'], is_open=True) for r in mtm_records)\n"
            "        t_max = max(_event_epoch(r['symbol'], r['exit_ci'], r['exit_sub'], is_open=False) for r in mtm_records)\n"
            "        if t_min <= 0 or t_max <= t_min:\n"
            "            return\n"
            "\n"
            "        grid_ts = np.arange(t_min - sub_sec, t_max + sub_sec, sub_sec, dtype=np.int64)\n"
            "        M = len(grid_ts)\n"
            "        if M < 2:\n"
            "            return\n"
            "\n"
            "        realized_delta = np.zeros(M, dtype=np.float64)\n"
            "        unrealized_mtm = np.zeros(M, dtype=np.float64)\n"
            "\n"
            "        for r in mtm_records:\n"
            "            sym = r['symbol']\n"
            "            ad = assets.get(sym)\n"
            "            if ad is None:\n"
            "                continue\n"
            "            ep_arr = asset_epochs[sym]\n"
            "            t_ent = _event_epoch(sym, r['entry_ci'], r['entry_sub'], is_open=True)\n"
            "            t_ext = _event_epoch(sym, r['exit_ci'], r['exit_sub'], is_open=False)\n"
            "            i_ent = max(0, min(int(np.searchsorted(grid_ts, t_ent, side='left')), M - 1))\n"
            "            i_ext = max(i_ent, min(int(np.searchsorted(grid_ts, t_ext, side='left')), M - 1))\n"
            "\n"
            "            partials = sorted(r.get('partials') or [], key=lambda x: (x[0], x[1]))\n"
            "            part_idx_events = []\n"
            "            for p_ci, p_sub, p_net, p_qty in partials:\n"
            "                t_p = _event_epoch(sym, p_ci, p_sub, is_open=False)\n"
            "                i_p = max(i_ent, min(int(np.searchsorted(grid_ts, t_p, side='left')), i_ext))\n"
            "                realized_delta[i_p] += float(p_net)\n"
            "                part_idx_events.append((i_p, float(p_qty)))\n"
            "\n"
            "            realized_delta[i_ext] += float(r['net_final'])\n"
            "            if i_ext <= i_ent:\n"
            "                continue\n"
            "\n"
            "            c0 = max(0, int(r['entry_ci']))\n"
            "            c1 = min(len(ad.closes) - 1, int(r['exit_ci']))\n"
            "            use_sub = (getattr(ad, 'sub_closes', None) is not None and getattr(ad, 'sub_per_main', 0) >= 2)\n"
            "            if use_sub:\n"
            "                pm_a = int(ad.sub_per_main)\n"
            "                ss_a = max(1, tf_sec // pm_a)\n"
            "                sub_block = ad.sub_closes[c0: c1 + 1].reshape(-1)\n"
            "                main_starts = ep_arr[c0: c1 + 1]\n"
            "                sub_offs = (np.arange(1, pm_a + 1, dtype=np.int64) * ss_a)\n"
            "                px_ts = (main_starts[:, None] + sub_offs[None, :]).reshape(-1)\n"
            "                px_vals = sub_block.astype(np.float64, copy=True)\n"
            "                if not np.all(np.isfinite(px_vals)):\n"
            "                    last_v = float(r['entry_px'])\n"
            "                    for _k in range(len(px_vals)):\n"
            "                        if np.isfinite(px_vals[_k]) and px_vals[_k] > 0:\n"
            "                            last_v = px_vals[_k]\n"
            "                        else:\n"
            "                            px_vals[_k] = last_v\n"
            "            else:\n"
            "                px_ts = ep_arr[c0: c1 + 1] + tf_sec\n"
            "                px_vals = ad.closes[c0: c1 + 1].astype(np.float64)\n"
            "\n"
            "            seg_ts = grid_ts[i_ent:i_ext]\n"
            "            idx_map = np.clip(np.searchsorted(px_ts, seg_ts, side='right') - 1, 0, len(px_vals) - 1)\n"
            "            seg_px = px_vals[idx_map]\n"
            "\n"
            "            qty_arr = np.full(len(seg_ts), float(r['qty_initial']), dtype=np.float64)\n"
            "            for i_p, p_qty in part_idx_events:\n"
            "                rel = i_p - i_ent\n"
            "                if 0 <= rel < len(qty_arr):\n"
            "                    qty_arr[rel:] = np.maximum(0.0, qty_arr[rel:] - p_qty)\n"
            "\n"
            "            sign = 1.0 if r['action'] == 'BUY' else -1.0\n"
            "            entry_px = float(r['entry_px'])\n"
            "            fee_rate = float(r['entry_fee_rate'])\n"
            "            mtm = sign * (seg_px - entry_px) * qty_arr - (qty_arr * entry_px * fee_rate)\n"
            "            unrealized_mtm[i_ent:i_ext] += mtm\n"
            "\n"
            "        total_eq = float(init_cap) + np.cumsum(realized_delta) + unrealized_mtm\n"
            "        total_eq = np.maximum(total_eq, 1e-6)\n"
            "        _LAST_SUBBAR_EQUITY['values'] = total_eq\n"
            "        _LAST_SUBBAR_EQUITY['timestamps'] = pd.to_datetime(grid_ts, unit='s', utc=True)\n"
            "        log.info(f\"  [SubBar-Equity] reconstructed {M:,} sub-bar points ({sub_sec}s step)\")\n"
            "    except Exception as _e:\n"
            "        log.warning(f\"[SubBar-Equity] reconstruction failed: {_e}\")\n"
            "\n\n"
            "def simulate_portfolio(signals, assets, corr_matrix, mode=\"backtest\"):",
            1,
        ),
        # 2A. Track sub-bar index for Partial TP in _advance (universal anchor)
        (
            "_advance track sub-bar index for Partial TP",
            "                        if s_high >= _trig:\n"
            "                            pos.partial_taken = True\n"
            "                            partial_cb(pos, _trig, cidx)\n"
            "                    else:\n"
            "                        _trig = pos.entry_px - pos.sl_dist_initial * _ptr\n"
            "                        if s_low <= _trig:\n"
            "                            pos.partial_taken = True\n"
            "                            partial_cb(pos, _trig, cidx)",
            "                        if s_high >= _trig:\n"
            "                            pos.partial_taken = True\n"
            "                            pos._partial_sub_idx = j\n"
            "                            partial_cb(pos, _trig, cidx)\n"
            "                    else:\n"
            "                        _trig = pos.entry_px - pos.sl_dist_initial * _ptr\n"
            "                        if s_low <= _trig:\n"
            "                            pos.partial_taken = True\n"
            "                            pos._partial_sub_idx = j\n"
            "                            partial_cb(pos, _trig, cidx)",
            1,
        ),
        # 2B. Track sub-bar index for SL / TP exits in _advance (universal anchor)
        (
            "_advance track sub-bar index for SL & TP exits",
            "                # SL / TP check on sub-bar\n"
            "                res, px = _check_sl_tp(s_high, s_low, p, fi)\n"
            "                if res == \"SL\":\n"
            "                    pos.trail_sl = trail_sl; pos.current_ci = cidx\n"
            "                    return px, \"Emergency SL\", cidx\n"
            "                if res == \"TP\":\n"
            "                    pos.trail_sl = trail_sl; pos.current_ci = cidx",
            "                # SL / TP check on sub-bar\n"
            "                res, px = _check_sl_tp(s_high, s_low, p, fi)\n"
            "                if res == \"SL\":\n"
            "                    pos.trail_sl = trail_sl; pos.current_ci = cidx\n"
            "                    pos._exit_sub_idx = j\n"
            "                    return px, \"Emergency SL\", cidx\n"
            "                if res == \"TP\":\n"
            "                    pos.trail_sl = trail_sl; pos.current_ci = cidx\n"
            "                    pos._exit_sub_idx = j",
            1,
        ),
        # 3. Record MTM trade events in simulate_portfolio & build subbar equity curve at end
        (
            "simulate_portfolio init _mtm_records",
            "    equity   = [capital]\n"
            "    trades_out: List[Trade] = []",
            "    equity   = [capital]\n"
            "    trades_out: List[Trade] = []\n"
            "    _mtm_records: List[Dict] = []",
            1,
        ),
        (
            "simulate_portfolio record close event in _mtm_records",
            "        # [P1.1] partial_pnl already booked into capital in _partial_tp\n"
            "        # → exclude it from the capital delta\n"
            "        _partial = float(getattr(pos, 'partial_pnl', 0.0))\n"
            "        net = gross - fee - funding_cost + _partial   # trade-level PnL (unchanged)\n"
            "        cap0 = pos.entry_cap\n"
            "        capital = max(capital + (net - _partial), 0.)\n"
            "        peak_cap= max(peak_cap, capital)\n"
            "        equity.append(capital)",
            "        _partial = float(getattr(pos, 'partial_pnl', 0.0))\n"
            "        net = gross - fee - funding_cost + _partial\n"
            "        cap0 = pos.entry_cap\n"
            "        capital = max(capital + (net - _partial), 0.)\n"
            "        peak_cap= max(peak_cap, capital)\n"
            "        equity.append(capital)\n"
            "        _mtm_records.append({\n"
            "            'symbol': sig.symbol,\n"
            "            'action': sig.action,\n"
            "            'entry_ci': int(pos.entry_ci),\n"
            "            'entry_sub': int(pos.entry_sub_idx),\n"
            "            'exit_ci': int(exit_ci),\n"
            "            'exit_sub': int(getattr(pos, '_exit_sub_idx', -1)),\n"
            "            'entry_px': float(pos.entry_px),\n"
            "            'qty_initial': float(getattr(pos, '_qty_initial', pos.pos_size)),\n"
            "            'entry_fee_rate': float(_entry_fee_rate),\n"
            "            'net_final': float(net - _partial),\n"
            "            'partials': list(getattr(pos, '_mtm_partials', [])),\n"
            "        })",
            1,
        ),
        (
            "simulate_portfolio record partial event in _mtm_partials",
            "        pos.partial_pnl = pos.partial_pnl + _net\n"
            "        pos.pos_size -= _close_qty",
            "        if not hasattr(pos, '_qty_initial'):\n"
            "            pos._qty_initial = float(pos.pos_size)\n"
            "        if not hasattr(pos, '_mtm_partials'):\n"
            "            pos._mtm_partials = []\n"
            "        pos._mtm_partials.append((int(ci), int(getattr(pos, '_partial_sub_idx', -1)), float(_net), float(_close_qty)))\n"
            "        pos.partial_pnl = pos.partial_pnl + _net\n"
            "        pos.pos_size -= _close_qty",
            1,
        ),
        (
            "simulate_portfolio build sub-bar MTM equity curve before return",
            "    return trades_out, equity",
            "    _build_subbar_equity_curve(_mtm_records, assets, CFG.INITIAL_CAPITAL)\n"
            "    return trades_out, equity",
            1,
        ),
        # 4. Update plot_results_v2 (24-panel PNG) to use sub-bar equity & timestamps
        (
            "plot_results_v2 use sub-bar MTM equity & timestamps",
            "        eq = np.array(equity) if len(equity) > 0 else np.array([0])\n"
            "        \n"
            "        # ── Row 1: Macro ──\n"
            "        ax = fig.add_subplot(gs[0, :])\n"
            "        ax.semilogy(eq, c='#00e5ff', lw=0.8, alpha=0.9)\n"
            "        ax.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1)\n"
            "        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)\n"
            "        ax.set_title(\n"
            "            f\"Equity (Log) | {m['n_trades']:,} trades | \"\n"
            "            f\"Final=${m.get('final_capital', 0):,.0f} | \"\n"
            "            f\"MaxDD={m.get('max_drawdown_pct', 0):.1f}%\",\n"
            "            c='#00e5ff', fontsize=14, fontweight='bold')",
            "        _sb_eq = _LAST_SUBBAR_EQUITY.get('values')\n"
            "        _sb_ts = _LAST_SUBBAR_EQUITY.get('timestamps')\n"
            "        _has_sb = (_sb_eq is not None and _sb_ts is not None and len(_sb_eq) > 1)\n"
            "        eq = np.asarray(_sb_eq, dtype=np.float64) if _has_sb else (np.array(equity) if len(equity) > 0 else np.array([0]))\n"
            "        _peak_sb = np.maximum.accumulate(eq)\n"
            "        _dd_sb_max = float(np.max((_peak_sb - eq) / (_peak_sb + 1e-12) * 100.0)) if len(eq) > 0 else m.get('max_drawdown_pct', 0)\n"
            "        \n"
            "        # ── Row 1: Macro ──\n"
            "        ax = fig.add_subplot(gs[0, :])\n"
            "        if _has_sb:\n"
            "            ax.semilogy(_sb_ts, eq, c='#00e5ff', lw=0.7, alpha=0.9)\n"
            "            _eq_lbl = f\"Equity Sub-Bar MTM (Log) | {len(eq):,} bars | {m['n_trades']:,} trades\"\n"
            "        else:\n"
            "            ax.semilogy(eq, c='#00e5ff', lw=0.8, alpha=0.9)\n"
            "            _eq_lbl = f\"Equity (Log) | {m['n_trades']:,} trades\"\n"
            "        ax.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1)\n"
            "        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)\n"
            "        ax.set_title(\n"
            "            f\"{_eq_lbl} | Final=${m.get('final_capital', 0):,.0f} | \"\n"
            "            f\"MaxDD={_dd_sb_max:.1f}%\",\n"
            "            c='#00e5ff', fontsize=14, fontweight='bold')",
            1,
        ),
        (
            "plot_results_v2 drawdown panel use sub-bar timestamps",
            "        # ── Row 2 col 3: Drawdown ──\n"
            "        ax = fig.add_subplot(gs[1, 3])\n"
            "        peak = np.maximum.accumulate(eq)\n"
            "        dd = (peak - eq) / (peak + 1e-12) * 100\n"
            "        ax.fill_between(range(len(dd)), 0, -dd, color='#ef5350', alpha=0.6)\n"
            "        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)\n"
            "        ax.set_title(f\"Drawdown (max={m.get('max_drawdown_pct', 0):.1f}%)\",\n"
            "                     c='#ef5350', fontsize=10)",
            "        # ── Row 2 col 3: Drawdown ──\n"
            "        ax = fig.add_subplot(gs[1, 3])\n"
            "        peak = np.maximum.accumulate(eq)\n"
            "        dd = (peak - eq) / (peak + 1e-12) * 100\n"
            "        if _has_sb:\n"
            "            ax.fill_between(_sb_ts, 0, -dd, color='#ef5350', alpha=0.6)\n"
            "            ax.tick_params(axis='x', labelsize=7, rotation=25)\n"
            "        else:\n"
            "            ax.fill_between(range(len(dd)), 0, -dd, color='#ef5350', alpha=0.6)\n"
            "        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)\n"
            "        ax.set_title(f\"Drawdown Sub-Bar (max={float(np.max(dd)):.1f}%)\",\n"
            "                     c='#ef5350', fontsize=10)",
            1,
        ),
        # 5. Update plot_results (quantum_v6_results.png) to use sub-bar equity & timestamps
        (
            "plot_results use sub-bar MTM equity & timestamps",
            "    eq = np.array(equity)\n"
            "\n"
            "    # منحنى الأسهم (عرض كامل)\n"
            "    ax1 = fig.add_subplot(gs[0,:])\n"
            "    ax1.semilogy(eq, c='#00e5ff', lw=0.7, alpha=0.9)\n"
            "    ax1.fill_between(range(len(eq)), CFG.INITIAL_CAPITAL, eq,\n"
            "                     where=eq>=CFG.INITIAL_CAPITAL, color='#00e5ff', alpha=0.08)\n"
            "    ax1.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1.)\n"
            "    ax1.set_facecolor(bk); ax1.grid(True,c=gr,lw=0.4)\n"
            "    ax1.set_title(\n"
            "        f\"منحنى الأسهم (Log) | v6.0 Singularity Engine | \"\n"
            "        f\"{m['n_trades']:,} صفقة | MaxDD={m['max_drawdown_pct']:.1f}%\",\n"
            "        c='#00e5ff', fontsize=11)",
            "    _sb_eq = _LAST_SUBBAR_EQUITY.get('values')\n"
            "    _sb_ts = _LAST_SUBBAR_EQUITY.get('timestamps')\n"
            "    _has_sb = (_sb_eq is not None and _sb_ts is not None and len(_sb_eq) > 1)\n"
            "    eq = np.asarray(_sb_eq, dtype=np.float64) if _has_sb else np.array(equity)\n"
            "    _peak_sb = np.maximum.accumulate(eq)\n"
            "    _dd_sb_max = float(np.max((_peak_sb - eq) / (_peak_sb + 1e-12) * 100.0)) if len(eq) > 0 else m['max_drawdown_pct']\n"
            "\n"
            "    # منحنى رأس المال الشمعي (Sub-Bar MTM)\n"
            "    ax1 = fig.add_subplot(gs[0,:])\n"
            "    if _has_sb:\n"
            "        ax1.semilogy(_sb_ts, eq, c='#00e5ff', lw=0.7, alpha=0.9)\n"
            "        ax1.fill_between(_sb_ts, CFG.INITIAL_CAPITAL, eq,\n"
            "                         where=eq>=CFG.INITIAL_CAPITAL, color='#00e5ff', alpha=0.08)\n"
            "    else:\n"
            "        ax1.semilogy(eq, c='#00e5ff', lw=0.7, alpha=0.9)\n"
            "        ax1.fill_between(range(len(eq)), CFG.INITIAL_CAPITAL, eq,\n"
            "                         where=eq>=CFG.INITIAL_CAPITAL, color='#00e5ff', alpha=0.08)\n"
            "    ax1.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1.)\n"
            "    ax1.set_facecolor(bk); ax1.grid(True,c=gr,lw=0.4)\n"
            "    ax1.set_title(\n"
            "        f\"منحنى رأس المال بعد كل شمعة فرعية (Sub-Bar MTM Log) | \"\n"
            "        f\"{m['n_trades']:,} صفقة | MaxDD={_dd_sb_max:.1f}%\",\n"
            "        c='#00e5ff', fontsize=11)",
            1,
        ),
        (
            "plot_results drawdown panel use sub-bar timestamps",
            "    # Drawdown\n"
            "    ax3 = fig.add_subplot(gs[1,1])\n"
            "    peak=np.maximum.accumulate(eq); dd=(peak-eq)/(peak+1e-12)*100\n"
            "    ax3.fill_between(range(len(dd)),0,-dd,color='#ef5350',alpha=0.6)\n"
            "    ax3.set_facecolor(bk); ax3.grid(True,c=gr,lw=0.4)\n"
            "    ax3.set_title(f\"Drawdown (max={m['max_drawdown_pct']:.1f}%)\",c='#ef5350',fontsize=10)",
            "    # Drawdown\n"
            "    ax3 = fig.add_subplot(gs[1,1])\n"
            "    peak=np.maximum.accumulate(eq); dd=(peak-eq)/(peak+1e-12)*100\n"
            "    if _has_sb:\n"
            "        ax3.fill_between(_sb_ts, 0, -dd, color='#ef5350', alpha=0.6)\n"
            "        ax3.tick_params(axis='x', labelsize=7, rotation=25)\n"
            "    else:\n"
            "        ax3.fill_between(range(len(dd)),0,-dd,color='#ef5350',alpha=0.6)\n"
            "    ax3.set_facecolor(bk); ax3.grid(True,c=gr,lw=0.4)\n"
            "    ax3.set_title(f\"Drawdown Sub-Bar (max={float(np.max(dd)):.1f}%)\",c='#ef5350',fontsize=10)",
            1,
        ),
        # 6. Update generate_html_report to plot Sub-Bar MTM Equity & Drawdown with timestamps
        (
            "generate_html_report use sub-bar MTM equity & timestamps",
            "        eq = np.array(equity) if len(equity) > 0 else np.array([0])\n"
            "        n_trades = len(trades)\n"
            "        \n"
            "        # ═══ Overview charts ═══\n"
            "        # 1. Equity curve\n"
            "        fig_eq = go.Figure()\n"
            "        fig_eq.add_trace(go.Scatter(\n"
            "            y=eq.tolist(), mode='lines', name='Equity',\n"
            "            line=dict(color='#00e5ff', width=1.5)\n"
            "        ))\n"
            "        fig_eq.add_hline(y=CFG.INITIAL_CAPITAL, line_dash=\"dash\",\n"
            "                          line_color=\"red\", opacity=0.6)\n"
            "        fig_eq.update_layout(\n"
            "            title=\"Equity Curve (Log Scale)\",\n"
            "            yaxis_type=\"log\", template=\"plotly_dark\",\n"
            "            height=400, showlegend=False\n"
            "        )\n"
            "        \n"
            "        # 2. Drawdown\n"
            "        peak = np.maximum.accumulate(eq)\n"
            "        dd_pct = (peak - eq) / (peak + 1e-12) * 100\n"
            "        fig_dd = go.Figure()\n"
            "        fig_dd.add_trace(go.Scatter(\n"
            "            y=(-dd_pct).tolist(), fill='tozeroy',\n"
            "            mode='lines', name='Drawdown',\n"
            "            line=dict(color='#ef5350', width=1)\n"
            "        ))",
            "        _sb_eq = _LAST_SUBBAR_EQUITY.get('values')\n"
            "        _sb_ts = _LAST_SUBBAR_EQUITY.get('timestamps')\n"
            "        _has_sb = (_sb_eq is not None and _sb_ts is not None and len(_sb_eq) > 1)\n"
            "        eq = np.asarray(_sb_eq, dtype=np.float64) if _has_sb else (np.array(equity) if len(equity) > 0 else np.array([0]))\n"
            "        _x_vals = _sb_ts.strftime('%Y-%m-%d %H:%M').tolist() if _has_sb else list(range(len(eq)))\n"
            "        _TraceCls = go.Scattergl if len(eq) > 10000 else go.Scatter\n"
            "        n_trades = len(trades)\n"
            "        \n"
            "        # ═══ Overview charts ═══\n"
            "        # 1. Equity curve (Sub-Bar MTM)\n"
            "        fig_eq = go.Figure()\n"
            "        fig_eq.add_trace(_TraceCls(\n"
            "            x=_x_vals, y=eq.tolist(), mode='lines', name='Total Equity (Sub-Bar MTM)',\n"
            "            line=dict(color='#00e5ff', width=1.5)\n"
            "        ))\n"
            "        fig_eq.add_hline(y=CFG.INITIAL_CAPITAL, line_dash=\"dash\",\n"
            "                          line_color=\"red\", opacity=0.6)\n"
            "        fig_eq.update_layout(\n"
            "            title=\"Total Equity After Every Sub-Bar Close (Log Scale)\" if _has_sb else \"Equity Curve (Log Scale)\",\n"
            "            yaxis_type=\"log\", template=\"plotly_dark\",\n"
            "            height=400, showlegend=False\n"
            "        )\n"
            "        \n"
            "        # 2. Drawdown (Sub-Bar MTM)\n"
            "        peak = np.maximum.accumulate(eq)\n"
            "        dd_pct = (peak - eq) / (peak + 1e-12) * 100\n"
            "        fig_dd = go.Figure()\n"
            "        fig_dd.add_trace(_TraceCls(\n"
            "            x=_x_vals, y=(-dd_pct).tolist(), fill='tozeroy',\n"
            "            mode='lines', name='Drawdown',\n"
            "            line=dict(color='#ef5350', width=1)\n"
            "        ))",
            1,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch QTT v6.1 charts to display Sub-Bar Mark-to-Market Total Equity."
    )
    parser.add_argument(
        "--file",
        default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_5.py",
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
