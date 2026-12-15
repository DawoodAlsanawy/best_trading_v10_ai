#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py

Fixes:
  1. _ts_to_ci(): unit mismatch between non-ns DatetimeIndex.asi8 (ms/us in
     pandas>=2/3 / Parquet) and pd.Timestamp.value (ns), which caused
     simulate_portfolio() to fast-forward open positions to the end of data
     and bypass MAX_CONCURRENT_ASSETS (--maxcon 1).
  2. _align_subbars(): unit mismatch between sub_df.index.asi8 / main_index.asi8
     and hardcoded nanosecond tf_ns.
  3. build_signals() & CLI args: normalize percentage inputs > 1.0 (e.g. 85 -> 0.85)
     for SELL_GAUGE_PCT / GAUGE_PERCENTILE_*, precompute SELL threshold once
     outside the inner loop, and guard against NameError when pool is small.
  4. _asset_cache_key(): bump key tag so stale pickled AssetData objects
     are automatically recomputed.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_5.py"
PATCH_MARKER = "# ═══ [TS-UNIT-AND-GAUGE-PATCH-APPLIED] ═══"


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
            name="2. _align_subbars unit-safe nanosecond conversion",
            old=(
                "    try:\n"
                "        sub_ts_ns = sub_df.index.asi8\n"
                "        sub_high_vals  = sub_df['High'].values.astype(np.float64)\n"
                "        sub_low_vals   = sub_df['Low'].values.astype(np.float64)\n"
                "        sub_close_vals = sub_df['Close'].values.astype(np.float64)\n"
                "        main_ns = main_index.asi8\n"
                "        tf_ns = int(tf_sec * 1_000_000_000)"
            ),
            new=(
                "    try:\n"
                "        sub_ts_ns = (sub_df.index.as_unit('ns').asi8\n"
                "                     if hasattr(sub_df.index, 'as_unit') else sub_df.index.asi8)\n"
                "        sub_high_vals  = sub_df['High'].values.astype(np.float64)\n"
                "        sub_low_vals   = sub_df['Low'].values.astype(np.float64)\n"
                "        sub_close_vals = sub_df['Close'].values.astype(np.float64)\n"
                "        main_ns = (main_index.as_unit('ns').asi8\n"
                "                   if hasattr(main_index, 'as_unit') else main_index.asi8)\n"
                "        tf_ns = int(tf_sec * 1_000_000_000)"
            ),
        ),
        PatchOp(
            name="3. build_signals Gauge percentile normalization & precompute",
            old=(
                "    # ══ [GAUGE-FILTER] حساب العتبات العالمية مرة واحدة ══\n"
                "    _gauge_thr_buy = 0.0\n"
                "    _gauge_thr_sell = 0.0\n"
                "    if getattr(CFG, 'GAUGE_FILTER_ENABLED', False):\n"
                "        _gauge_pool = []\n"
                "        for _sym, _ad in assets.items():\n"
                "            try:\n"
                "                gf = getattr(_ad, 'gauge_force', None)\n"
                "                if gf is None or len(gf) == 0:\n"
                "                    continue\n"
                "                # [PARITY-PATCH v1] Train-slice only (no future test leakage)\n"
                "                _valid = (gf[:_ad.train_end]\n"
                "                          if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                          else gf[_ad.train_end:])\n"
                "                _valid = _valid[_valid > 0]\n"
                "                if len(_valid) > 0:\n"
                "                    _gauge_pool.extend(_valid.tolist())\n"
                "            except Exception:\n"
                "                continue\n"
                "\n"
                "        if len(_gauge_pool) >= int(CFG.GAUGE_MIN_SAMPLES):\n"
                "            _gauge_arr = np.array(_gauge_pool)\n"
                "            _gauge_thr_buy = float(np.percentile(\n"
                "                _gauge_arr, CFG.GAUGE_PERCENTILE_BUY * 100\n"
                "            ))\n"
                "            _gauge_thr_sell = float(np.percentile(\n"
                "                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100\n"
                "            ))\n"
                "            # ══ [SPAM-FIX] اطبع فقط عند تغيّر الـ pool ══\n"
                "            _pool_size = len(_gauge_pool)\n"
                "            _last_size = getattr(build_signals, '_last_gauge_pool_size', 0)\n"
                "            if abs(_pool_size - _last_size) > _pool_size * 0.05:\n"
                "                log.info(\n"
                "                    f\"[Gauge-Filter] thresholds: \"\n"
                "                    f\"BUY>p{int(CFG.GAUGE_PERCENTILE_BUY*100)}=\"\n"
                "                    f\"{_gauge_thr_buy:.5f}, \"\n"
                "                    f\"SELL>p{int(CFG.GAUGE_PERCENTILE_SELL*100)}=\"\n"
                "                    f\"{_gauge_thr_sell:.5f} \"\n"
                "                    f\"(pool={_pool_size})\"\n"
                "                )\n"
                "                build_signals._last_gauge_pool_size = _pool_size\n"
                "        else:\n"
                "            # [RATE-LIMIT] Warn at most once per 5 minutes to avoid log\n"
                "            # spam when the pool is persistently empty.\n"
                "            _gw_now = time.time()\n"
                "            _gw_last = getattr(build_signals, '_last_pool_warn_ts', 0.0)\n"
                "            if _gw_now - _gw_last >= 300.0:\n"
                "                log.warning(\n"
                "                    f\"[Gauge-Filter] pool too small ({len(_gauge_pool)}\"\n"
                "                    f\"<{CFG.GAUGE_MIN_SAMPLES}) — filter disabled \"\n"
                "                    f\"(rate-limited to 1 per 5min)\"\n"
                "                )\n"
                "                build_signals._last_pool_warn_ts = _gw_now"
            ),
            new=(
                "    def _norm_pct_frac(val: float) -> float:\n"
                "        v = float(val)\n"
                "        if 1.0 < v <= 100.0:\n"
                "            v /= 100.0\n"
                "        return float(np.clip(v, 0.0, 1.0))\n"
                "\n"
                "    # ══ [GAUGE-FILTER] حساب العتبات العالمية مرة واحدة ══\n"
                "    _gauge_thr_buy = 0.0\n"
                "    _gauge_thr_sell = 0.0\n"
                "    _gauge_thr_sell_rnd = 0.0\n"
                "    if getattr(CFG, 'GAUGE_FILTER_ENABLED', False):\n"
                "        _pct_buy = _norm_pct_frac(CFG.GAUGE_PERCENTILE_BUY)\n"
                "        _pct_sell = _norm_pct_frac(CFG.GAUGE_PERCENTILE_SELL)\n"
                "        _pct_sell_rnd = _norm_pct_frac(getattr(CFG, 'SELL_GAUGE_PCT', 0.95))\n"
                "        _gauge_pool = []\n"
                "        for _sym, _ad in assets.items():\n"
                "            try:\n"
                "                gf = getattr(_ad, 'gauge_force', None)\n"
                "                if gf is None or len(gf) == 0:\n"
                "                    continue\n"
                "                # [PARITY-PATCH v1] Train-slice only (no future test leakage)\n"
                "                _valid = (gf[:_ad.train_end]\n"
                "                          if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                          else gf[_ad.train_end:])\n"
                "                _valid = _valid[_valid > 0]\n"
                "                if len(_valid) > 0:\n"
                "                    _gauge_pool.extend(_valid.tolist())\n"
                "            except Exception:\n"
                "                continue\n"
                "\n"
                "        if len(_gauge_pool) >= int(CFG.GAUGE_MIN_SAMPLES):\n"
                "            _gauge_arr = np.array(_gauge_pool)\n"
                "            _gauge_thr_buy = float(np.percentile(_gauge_arr, _pct_buy * 100.0))\n"
                "            _gauge_thr_sell = float(np.percentile(_gauge_arr, _pct_sell * 100.0))\n"
                "            _gauge_thr_sell_rnd = float(np.percentile(_gauge_arr, _pct_sell_rnd * 100.0))\n"
                "            # ══ [SPAM-FIX] اطبع فقط عند تغيّر الـ pool ══\n"
                "            _pool_size = len(_gauge_pool)\n"
                "            _last_size = getattr(build_signals, '_last_gauge_pool_size', 0)\n"
                "            if abs(_pool_size - _last_size) > _pool_size * 0.05:\n"
                "                _sell_pct_lbl = int(round((_pct_sell_rnd if getattr(CFG, 'SELL_ENABLED', False) else _pct_sell) * 100))\n"
                "                _sell_thr_lbl = _gauge_thr_sell_rnd if getattr(CFG, 'SELL_ENABLED', False) else _gauge_thr_sell\n"
                "                log.info(\n"
                "                    f\"[Gauge-Filter] thresholds: \"\n"
                "                    f\"BUY>p{int(round(_pct_buy * 100))}=\"\n"
                "                    f\"{_gauge_thr_buy:.5f}, \"\n"
                "                    f\"SELL>p{_sell_pct_lbl}=\"\n"
                "                    f\"{_sell_thr_lbl:.5f} \"\n"
                "                    f\"(pool={_pool_size})\"\n"
                "                )\n"
                "                build_signals._last_gauge_pool_size = _pool_size\n"
                "        else:\n"
                "            # [RATE-LIMIT] Warn at most once per 5 minutes to avoid log\n"
                "            # spam when the pool is persistently empty.\n"
                "            _gw_now = time.time()\n"
                "            _gw_last = getattr(build_signals, '_last_pool_warn_ts', 0.0)\n"
                "            if _gw_now - _gw_last >= 300.0:\n"
                "                log.warning(\n"
                "                    f\"[Gauge-Filter] pool too small ({len(_gauge_pool)}\"\n"
                "                    f\"<{CFG.GAUGE_MIN_SAMPLES}) — filter disabled \"\n"
                "                    f\"(rate-limited to 1 per 5min)\"\n"
                "                )\n"
                "                build_signals._last_pool_warn_ts = _gw_now"
            ),
        ),
        PatchOp(
            name="4. build_signals use precomputed SELL Gauge threshold",
            old=(
                "                    if action == \"SELL\":\n"
                "                        if getattr(CFG, 'SELL_ENABLED', False):\n"
                "                            # Recompute percentile-based threshold on the fly\n"
                "                            _pct_s = float(getattr(CFG, 'SELL_GAUGE_PCT',\n"
                "                                                    0.95))\n"
                "                            _thr_s = np.percentile(_gauge_arr, _pct_s * 100) \\\n"
                "                                     if len(_gauge_pool) > 0 else _gauge_thr_sell\n"
                "                            if _gf < _thr_s:\n"
                "                                continue\n"
                "                        else:\n"
                "                            if _gf < _gauge_thr_sell:\n"
                "                                continue"
            ),
            new=(
                "                    if action == \"SELL\":\n"
                "                        _thr_s = (_gauge_thr_sell_rnd\n"
                "                                  if getattr(CFG, 'SELL_ENABLED', False)\n"
                "                                  else _gauge_thr_sell)\n"
                "                        if _gf < _thr_s:\n"
                "                            continue"
            ),
        ),
        PatchOp(
            name="5. _ts_to_ci unit-safe nanosecond search",
            old=(
                "def _ts_to_ci(ad, ts):\n"
                "    idx = int(np.searchsorted(ad.timestamps.asi8, ts.value, side='right') - 1)\n"
                "    return max(0, min(idx, len(ad.closes)-1))"
            ),
            new=(
                "def _ts_to_ci(ad, ts):\n"
                "    ts_ns = getattr(ad, '_ts_ns', None)\n"
                "    if ts_ns is None:\n"
                "        tidx = ad.timestamps\n"
                "        ts_ns = (tidx.as_unit('ns').asi8\n"
                "                 if hasattr(tidx, 'as_unit') else tidx.asi8)\n"
                "        try:\n"
                "            ad._ts_ns = ts_ns\n"
                "        except Exception:\n"
                "            pass\n"
                "    if not isinstance(ts, pd.Timestamp):\n"
                "        ts = pd.Timestamp(ts)\n"
                "    t_val = int(ts.as_unit('ns').value) if hasattr(ts, 'as_unit') else int(ts.value)\n"
                "    idx = int(np.searchsorted(ts_ns, t_val, side='right') - 1)\n"
                "    return max(0, min(idx, len(ad.closes)-1))"
            ),
        ),
        PatchOp(
            name="6. _asset_cache_key version bump for subbar alignment invalidation",
            old=(
                "        f\"LEVBASE={cfg.LEVERAGE_BASE}|LEVMIN={cfg.LEVERAGE_MIN}|\"\n"
                "        f\"LEVMAX={cfg.LEVERAGE_MAX}\""
            ),
            new=(
                "        f\"LEVBASE={cfg.LEVERAGE_BASE}|LEVMIN={cfg.LEVERAGE_MIN}|\"\n"
                "        f\"LEVMAX={cfg.LEVERAGE_MAX}|PATCH=TS2\""
            ),
        ),
        PatchOp(
            name="7. CLI normalize --gauge-buy-pct / --gauge-sell-pct (>1 -> /100)",
            old=(
                "    if args.gauge_buy_pct is not None:\n"
                "        CFG.GAUGE_PERCENTILE_BUY = float(args.gauge_buy_pct)\n"
                "    if args.gauge_sell_pct is not None:\n"
                "        CFG.GAUGE_PERCENTILE_SELL = float(args.gauge_sell_pct)"
            ),
            new=(
                "    if args.gauge_buy_pct is not None:\n"
                "        _gbp = float(args.gauge_buy_pct)\n"
                "        CFG.GAUGE_PERCENTILE_BUY = (_gbp / 100.0) if (1.0 < _gbp <= 100.0) else _gbp\n"
                "    if args.gauge_sell_pct is not None:\n"
                "        _gsp = float(args.gauge_sell_pct)\n"
                "        CFG.GAUGE_PERCENTILE_SELL = (_gsp / 100.0) if (1.0 < _gsp <= 100.0) else _gsp"
            ),
        ),
        PatchOp(
            name="8. CLI normalize --sell-gauge-pct (>1 -> /100)",
            old=(
                "    if args.sell_gauge_pct is not None:\n"
                "        CFG.SELL_GAUGE_PCT = float(args.sell_gauge_pct)"
            ),
            new=(
                "    if args.sell_gauge_pct is not None:\n"
                "        _sgp = float(args.sell_gauge_pct)\n"
                "        if 1.0 < _sgp <= 100.0:\n"
                "            log.info(f\"[Gauge] normalized --sell-gauge-pct {_sgp} -> {_sgp / 100.0:.4f}\")\n"
                "            _sgp /= 100.0\n"
                "        CFG.SELL_GAUGE_PCT = _sgp"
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

    # Validate all anchors strictly before writing anything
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
        print("[DRY-RUN] All anchors verified cleanly; file was NOT modified.")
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


def run_verification(target_path: str) -> None:
    import importlib.util
    import numpy as np
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_patched_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_patched_mod"] = mod
    spec.loader.exec_module(mod)

    # 1. Verify _ts_to_ci across ms, us, ns DatetimeIndex units
    for unit in ("ms", "us", "ns"):
        ts_idx = pd.date_range("2026-09-01", periods=100, freq="4h", tz="UTC")
        if hasattr(ts_idx, "as_unit"):
            ts_idx = ts_idx.as_unit(unit)

        class _DummyAd:
            def __init__(self, idx):
                self.timestamps = idx
                self.closes = np.linspace(100.0, 200.0, len(idx))

        ad = _DummyAd(ts_idx)
        for expected_i in (0, 1, 25, 50, 98, 99):
            q_ts = pd.Timestamp(ts_idx[expected_i])
            got_i = mod._ts_to_ci(ad, q_ts)
            assert got_i == expected_i, (
                f"_ts_to_ci failed for unit={unit}: expected {expected_i}, got {got_i}"
            )
    print("[TEST] _ts_to_ci passed for ms / us / ns DatetimeIndex units")

    # 2. Verify _align_subbars with mismatched units (4h in us, 5m in ms)
    main_idx = pd.date_range("2026-09-01", periods=10, freq="4h", tz="UTC")
    sub_idx = pd.date_range("2026-09-01", periods=10 * 48, freq="5min", tz="UTC")
    if hasattr(main_idx, "as_unit"):
        main_idx = main_idx.as_unit("us")
        sub_idx = sub_idx.as_unit("ms")

    sub_df = pd.DataFrame(
        {
            "High": np.arange(len(sub_idx), dtype=float) + 1.0,
            "Low": np.arange(len(sub_idx), dtype=float),
            "Close": np.arange(len(sub_idx), dtype=float) + 0.5,
        },
        index=sub_idx,
    )
    sh, sl, sc = mod._align_subbars(main_idx, sub_df, sub_per_main=48, tf_sec=14400)
    assert sh.shape == (10, 48)
    assert abs(sl[0, 0] - 0.0) < 1e-9 and abs(sl[1, 0] - 48.0) < 1e-9
    assert abs(sl[9, 47] - (9 * 48 + 47)) < 1e-9
    print("[TEST] _align_subbars passed with mismatched us/ms indices")

    # 3. Verify simulate_portfolio enforces maxcon=1 on ms-indexed data
    mod.CFG.INITIAL_CAPITAL = 100.0
    mod.CFG.MAX_CONCURRENT_ASSETS = 1
    mod.CFG.CAPITAL_FLOOR = 0.15
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = True
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = False
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    mod.CFG.BUDGET_ENABLED = False
    mod.CFG.TF_SCALE = 0.25
    mod.CFG.TF_SECONDS = 14400
    mod.CFG.TF_HOURS = 4.0

    n_bars = 60
    idx_ms = pd.date_range("2026-09-01", periods=n_bars, freq="4h", tz="UTC")
    if hasattr(idx_ms, "as_unit"):
        idx_ms = idx_ms.as_unit("ms")

    assets = {}
    sigs = []
    for s_idx, sym in enumerate(("AAA/USDT", "BBB/USDT", "CCC/USDT")):
        closes = np.full(n_bars, 100.0)
        highs = np.full(n_bars, 100.5)
        lows = np.full(n_bars, 99.5)
        ad = mod.AssetData(
            symbol=sym,
            closes=closes,
            highs=highs,
            lows=lows,
            volumes=np.full(n_bars, 1e6),
            timestamps=idx_ms,
            X=np.zeros((n_bars, 7)),
            sym_q=np.zeros(n_bars, dtype=np.int32),
            H=np.ones(n_bars),
            dH=np.zeros(n_bars),
            d2H=np.zeros(n_bars),
            E_therm=np.full(n_bars, 0.01),
            F=np.zeros(n_bars),
            dF=np.zeros(n_bars),
            C=np.zeros(n_bars),
            V=np.ones(n_bars),
            h=np.ones(n_bars, dtype=np.int32),
            score=np.full(n_bars, 1.0),
            ema200=np.full(n_bars, 100.0),
            ema_accel=np.zeros(n_bars),
            atr14=np.full(n_bars, 1.0),
            adv_usd=np.full(n_bars, 1e9),
            KE=np.zeros(n_bars),
            PE=np.zeros(n_bars),
            ME=np.zeros(n_bars),
            dKE=np.zeros(n_bars),
            lya=np.zeros(n_bars),
            tri=np.zeros(n_bars, dtype=np.float32),
            T_info=np.full(n_bars, 5.0),
            train_end=10,
            feat_start=0,
            km=None,
            dynamic_k=30,
            gauge_force=np.full(n_bars, 0.5),
            friction=np.full(n_bars, 0.1),
            delta_gap=np.full(n_bars, 0.1),
            geodesic_accel=np.zeros(n_bars),
            score_q95_train=1.0,
        )
        assets[sym] = ad
        # Emit signals on bars 20..39 for all 3 symbols (60 total signals)
        for ci in range(20, 40):
            sigs.append(
                mod.Signal(
                    timestamp=idx_ms[ci],
                    symbol=sym,
                    price=100.0,
                    score=5.0 - s_idx * 0.1,
                    action="BUY",
                    sl=98.5,
                    tp1=110.0,  # never hit within 60 bars -> stays open until EndOfData
                    tp2=0.0,
                    tp3=0.0,
                    atr=1.0,
                    lam=0.0,
                    close_idx=ci,
                    feat_idx=ci,
                    adv_usd=1e9,
                    tri_val=0.0,
                    dynamic_risk=0.02,
                    T_info_val=5.0,
                )
            )

    sigs.sort(key=lambda s: (s.timestamp, -s.score))
    trades, _ = mod.simulate_portfolio(sigs, assets, {})
    assert len(trades) == 1, (
        f"Expected exactly 1 trade under maxcon=1 (never hit SL/TP), got {len(trades)}"
    )
    print(f"[TEST] simulate_portfolio maxcon=1 passed (trades={len(trades)}/60 signals)")

    # 4. Verify SELL_GAUGE_PCT = 85.0 works without silent bypass
    mod.CFG.GAUGE_FILTER_ENABLED = True
    mod.CFG.SELL_ENABLED = True
    mod.CFG.GAUGE_DISABLE_SELL = False
    mod.CFG.SELL_GAUGE_PCT = 85.0
    mod.CFG.GAUGE_MIN_SAMPLES = 10
    mod.CFG.N = 10
    n2 = 120
    idx2 = pd.date_range("2026-09-01", periods=n2, freq="4h", tz="UTC")
    closes2 = np.full(n2, 100.0)
    closes2[80] = 130.0  # strong +z_dev -> SELL signal
    gf2 = np.linspace(0.01, 1.0, n2)
    gf2[80] = 0.20  # well below p85 (0.85), should be rejected!
    ad2 = mod.AssetData(
        symbol="TEST/USDT",
        closes=closes2,
        highs=closes2 + 0.5,
        lows=closes2 - 0.5,
        volumes=np.full(n2, 1e6),
        timestamps=idx2,
        X=np.zeros((n2, 7)),
        sym_q=np.zeros(n2, dtype=np.int32),
        H=np.ones(n2),
        dH=np.zeros(n2),
        d2H=np.zeros(n2),
        E_therm=np.full(n2, 0.01),
        F=np.zeros(n2),
        dF=np.zeros(n2),
        C=np.zeros(n2),
        V=np.ones(n2),
        h=np.ones(n2, dtype=np.int32),
        score=np.full(n2, 1.0),
        ema200=np.full(n2, 100.0),
        ema_accel=np.zeros(n2),
        atr14=np.full(n2, 1.0),
        adv_usd=np.full(n2, 1e9),
        KE=np.zeros(n2),
        PE=np.zeros(n2),
        ME=np.zeros(n2),
        dKE=np.zeros(n2),
        lya=np.zeros(n2),
        tri=np.zeros(n2, dtype=np.float32),
        T_info=np.full(n2, 5.0),
        train_end=60,
        feat_start=0,
        km=None,
        dynamic_k=30,
        gauge_force=gf2,
        friction=np.full(n2, 0.1),
        delta_gap=np.full(n2, 0.1),
        geodesic_accel=np.zeros(n2),
        score_q95_train=1.0,
    )
    sigs2 = mod.build_signals({"TEST/USDT": ad2}, mode="backtest")
    assert len(sigs2) == 0, (
        f"Expected SELL signal with gauge=0.20 to be rejected by p85, got {len(sigs2)}"
    )
    print("[TEST] SELL_GAUGE_PCT=85 normalization & filtering passed")
    print("[PASS] All verification tests succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply TS unit & Gauge percentage fixes to the QTT6 trading script."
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
        help="Run offline unit tests against the patched file",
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
