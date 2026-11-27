#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║   QTT Standalone Physics Verification & Diagnostic Engine (Zero Bot Import)  ║
║   Audits all mathematical, causal, statistical & ablation properties on      ║
║   cached market data inside `market_data_cache/`.                            ║
╚══════════════════════════════════════════════════════════════════════════════╝

Usage:
  python verify_physics_engine.py
  python verify_physics_engine.py --timeframe 1h --history-days 180 --enable-sell --be-escape --be-escape-move-r 0.3 --be-escape-min-profit-r 0.1 --no-be-escape-ema --sl-widen-mult 0.8 --partial-tp-r 3 --rule-filter --rule-min-score 3
"""

import argparse
import glob
import json
import os
import time
import warnings
from collections import defaultdict
# [VERIFY-PHYSICS-TURBO-APPLIED]
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.stats import kurtosis, linregress, skew, spearmanr, ttest_1samp
from sklearn.cluster import KMeans

try:
    from numba import njit
    _NUMBA_OK = True
except ImportError:
    _NUMBA_OK = False
    def njit(*args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return lambda f: f

warnings.filterwarnings("ignore")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")


# ═════════════════════════════════════════════════════════════════════════════
# § 1  Configuration Mirror (Standalone)
# ═════════════════════════════════════════════════════════════════════════════

@dataclass
class AuditConfig:
    cache_dir: str = "market_data_cache"
    out_dir: str = "physics_audit_out"
    timeframe: str = "1h"
    history_days: int = 180
    max_assets: int = 0
    capital: float = 20.06
    seed: int = 42
    use_numba: bool = True
    workers: int = 0

    # Physics windows (calibrated to 1h, TF-scaled at runtime)
    N_HOURS: float = 24.0
    W_HOURS: float = 20.0
    L_HOURS: float = 10.0
    ADV_HOURS: float = 24.0
    N: int = 24
    W: int = 20
    L: int = 10
    ADV_BARS: int = 24
    TF_SCALE: float = 1.0
    TF_SECONDS: int = 3600
    TF_HOURS: float = 1.0

    TRAIN_FRACTION: float = 0.50
    K_MIN: int = 30
    K_MAX: int = 60
    KQUANT_ALPHA: float = 100.0
    K_MIN_TRAIN_POINTS_PER_CLUSTER: int = 100
    K_DEGENERATE_H_RATIO: float = 0.25
    KMEANS_N_INIT: int = 1
    KMEANS_MAX_ITER: int = 50

    EPSILON: float = 1e-9
    GAMMA_0: float = 0.01
    KAPPA: float = 0.1
    XI: float = 1.0
    LORENTZ_CHARGE_Q: float = 1.0

    W_CURV: float = 1.0
    W_VOL: float = 1.0
    W_ENTROPY: float = 2.0
    W_HMM: float = 2.0
    W_FREE_E: float = 1.0
    MIN_SCORE: int = -3

    CURV_THRESHOLD: float = 0.01
    DH_ENTROPY_THRESHOLD: float = 0.005
    DH_HMM_UPPER: float = 0.01
    DH_HMM_LOWER: float = -0.01
    DF_FREE_E_THRESHOLD: float = -0.01

    BASE_RISK: float = 0.02
    MIN_RISK: float = 0.001
    MAX_RISK: float = 0.05

    SL_REF_KAPPA: float = 1.5
    SL_MIN_SIGMA: float = 1.0
    SL_MAX_SIGMA: float = 5.0
    MAX_SL_FRAC: float = 0.015
    SL_WIDEN_MULT: float = 0.8
    TP_MULT: float = 5.0
    PARTIAL_TP_ENABLED: bool = True
    PARTIAL_TP_R: float = 3.0
    PARTIAL_TP_PCT: float = 0.60

    GAUGE_FILTER_ENABLED: bool = True
    GAUGE_PERCENTILE_BUY: float = 0.60
    GAUGE_PERCENTILE_SELL: float = 0.95
    GAUGE_DISABLE_SELL: bool = False
    ENABLE_SELL: bool = True
    SELL_MIN_SCORE: int = 3
    SELL_MIN_ZDEV: float = 1.5

    RULE_FILTER_ENABLED: bool = True
    RULE_MIN_SCORE: int = 3

    APEX_ENABLED: bool = True
    TOPO_DIV_THRESHOLD: float = 0.05
    LYA_WINDOW: int = 20
    LYA_THRESHOLD_MULT: float = 2.0

    BE_ESCAPE_ENABLED: bool = True
    BE_ESCAPE_MOVE_R: float = 0.3
    BE_ESCAPE_MIN_PROFIT_R: float = 0.1
    BE_ESCAPE_REQUIRE_EMA: bool = False
    BE_ESCAPE_MFE_GUARD_R: float = 0.50

    MAKER_FEE: float = 0.0002
    TAKER_FEE: float = 0.0005

    N_PERM: int = 1000
    N_MC: int = 150


# ═════════════════════════════════════════════════════════════════════════════
# § 2  Numba & Reference Physics Kernels
# ═════════════════════════════════════════════════════════════════════════════

@njit(cache=True, nogil=True)
def _features_kernel(lr, closes, volumes, N):
    n = len(closes)
    out = np.zeros((n - N, 7), dtype=np.float64)
    for i in range(N, n):
        mean_r = 0.0
        for j in range(N):
            mean_r += lr[i - N + j]
        mean_r /= N

        var_sum = 0.0
        m3_sum = 0.0
        m4_sum = 0.0
        for j in range(N):
            diff = lr[i - N + j] - mean_r
            diff2 = diff * diff
            var_sum += diff2
            m3_sum += diff2 * diff
            m4_sum += diff2 * diff2

        s = np.sqrt(var_sum / (N - 1))
        if s < 1e-10:
            continue

        m2_pop = var_sum / N
        m3_pop = m3_sum / N
        m4_pop = m4_sum / N

        if m2_pop > 0.0 and N > 2:
            g1 = m3_pop / (m2_pop ** 1.5)
            skew_val = g1 * np.sqrt(N * (N - 1.0)) / (N - 2.0)
        else:
            skew_val = 0.0

        if m2_pop > 0.0 and N > 3:
            R = m4_pop / (m2_pop * m2_pop)
            kurt_val = (((N * N - 1.0) * R - 3.0 * (N - 1.0) ** 2)
                        / ((N - 2.0) * (N - 3.0)))
        else:
            kurt_val = 0.0

        p_min = closes[i - N]
        p_max = closes[i - N]
        for j in range(1, N + 1):
            v = closes[i - N + j]
            if v < p_min:
                p_min = v
            if v > p_max:
                p_max = v

        v_mean = 0.0
        for j in range(N):
            v_mean += volumes[i - N + j]
        v_mean /= N
        if v_mean <= 0.0:
            v_mean = 1.0

        pct_change = (closes[i] - closes[i - N]) / (closes[i - N] + 1e-12)
        prange = p_max - p_min
        norm = np.sqrt(
            mean_r * mean_r + s * s + skew_val * skew_val + kurt_val * kurt_val
            + prange * prange + v_mean * v_mean + pct_change * pct_change
        )
        scale = 1.0 / norm if norm > 1.0 else 1.0

        out[i - N, 0] = mean_r * scale
        out[i - N, 1] = s * scale
        out[i - N, 2] = skew_val * scale
        out[i - N, 3] = kurt_val * scale
        out[i - N, 4] = prange * scale
        out[i - N, 5] = v_mean * scale
        out[i - N, 6] = pct_change * scale
    return out


@njit(cache=True, nogil=True)
def _entropy_kernel(sym_q, W, k):
    n = len(sym_q)
    H = np.zeros(n, dtype=np.float64)
    if n < W:
        return H
    counts = np.zeros(k, dtype=np.int64)
    for i in range(W - 1, n):
        for kk in range(k):
            counts[kk] = 0
        for j in range(i - W + 1, i + 1):
            idx = sym_q[j]
            if 0 <= idx < k:
                counts[idx] += 1
        h_val = 0.0
        for kk in range(k):
            c = counts[kk]
            if c > 0:
                p = c / W
                h_val -= p * np.log2(p + 1e-12)
        H[i] = h_val
    return H


@njit(cache=True, nogil=True)
def _gauge_kernel(sym_q, dyn_k, W):
    n = len(sym_q)
    gauge_force = np.zeros(n, dtype=np.float64)
    delta_gap = np.zeros(n, dtype=np.float64)
    if n <= W:
        return gauge_force, delta_gap

    p_star = 1.0 / dyn_k
    counts = np.zeros(dyn_k, dtype=np.int64)
    t_mat = np.zeros((dyn_k, dyn_k), dtype=np.float64)

    for i in range(W, n):
        for k in range(dyn_k):
            counts[k] = 0
        for j in range(i - W, i):
            counts[sym_q[j]] += 1
        max_dev = 0.0
        for k in range(dyn_k):
            dev = abs(counts[k] / W - p_star)
            if dev > max_dev:
                max_dev = dev
        delta_gap[i] = max_dev

        for a in range(dyn_k):
            for b in range(dyn_k):
                t_mat[a, b] = 0.0
        for j in range(i - W + 1, i):
            t_mat[sym_q[j - 1], sym_q[j]] += 1.0

        sum_t = 0.0
        for a in range(dyn_k):
            for b in range(dyn_k):
                sum_t += t_mat[a, b]
        if sum_t > 0.0:
            for a in range(dyn_k):
                for b in range(dyn_k):
                    t_mat[a, b] /= sum_t

        frob_sq = 0.0
        for a in range(dyn_k):
            for b in range(dyn_k):
                diff = t_mat[a, b] - t_mat[b, a]
                frob_sq += diff * diff
        gauge_force[i] = frob_sq ** 0.5
    return gauge_force, delta_gap


@njit(cache=True, nogil=True)
def _lyapunov_kernel(X, window, steps, min_dist):
    n, d = X.shape
    lya = np.zeros(n, dtype=np.float64)
    if n < 2 * min_dist + steps + window:
        return lya
    sr = max(1, window // 20)
    max_divs = (window // sr) + 1
    divs = np.empty(max_divs, dtype=np.float64)

    for i in range(window, n):
        st = i - window
        ndivs = 0
        for t in range(0, window, sr):
            ta = st + t
            if ta + steps >= n:
                continue
            bd = 1.0e18
            bj = -1
            for j in range(0, window, sr):
                if abs(t - j) < min_dist:
                    continue
                dd = 0.0
                for k in range(d):
                    diff = X[ta, k] - X[st + j, k]
                    dd += diff * diff
                dd = dd ** 0.5
                if dd < bd:
                    bd = dd
                    bj = j
            if bj == -1 or bd < 1e-12:
                continue
            ja = st + bj
            if ja + steps >= n:
                continue
            ds = 0.0
            for k in range(d):
                diff = X[ta + steps, k] - X[ja + steps, k]
                ds += diff * diff
            ds = ds ** 0.5
            if bd > 0.0 and ds > 0.0 and ndivs < max_divs:
                divs[ndivs] = np.log(ds / bd)
                ndivs += 1
        if ndivs > 3:
            s = 0.0
            for k in range(ndivs):
                s += divs[k]
            lya[i] = (s / ndivs) / steps
    return lya


def _features_python_ref(closes, volumes, N):
    lr = np.diff(np.log(np.maximum(closes, 1e-12)))
    out = []
    raw = []
    for i in range(N, len(closes)):
        r = lr[i - N:i]
        p = closes[i - N:i + 1]
        v = volumes[i - N:i]
        s = float(np.std(r, ddof=1))
        if s < 1e-10:
            z = np.zeros(7, dtype=np.float64)
            raw.append(z.copy())
            out.append(z)
            continue
        vec = np.array([
            float(np.mean(r)),
            s,
            float(skew(r, bias=False)),
            float(kurtosis(r, bias=False)),
            float(np.max(p) - np.min(p)),
            float(np.mean(v)) if len(v) > 0 else 1.0,
            float((closes[i] - closes[i - N]) / (closes[i - N] + 1e-12)),
        ], dtype=np.float64)
        raw.append(vec.copy())
        nm = float(np.linalg.norm(vec))
        if nm > 1.0:
            vec = vec / nm
        out.append(vec)
    return np.array(out, dtype=np.float64), np.array(raw, dtype=np.float64)


@njit(cache=True, nogil=True)
def _features_raw_kernel(lr, closes, volumes, N):
    n = len(closes)
    out = np.zeros((n - N, 7), dtype=np.float64)
    for i in range(N, n):
        mean_r = 0.0
        for j in range(N):
            mean_r += lr[i - N + j]
        mean_r /= N

        var_sum = 0.0
        m3_sum = 0.0
        m4_sum = 0.0
        for j in range(N):
            diff = lr[i - N + j] - mean_r
            diff2 = diff * diff
            var_sum += diff2
            m3_sum += diff2 * diff
            m4_sum += diff2 * diff2

        s = np.sqrt(var_sum / (N - 1))
        if s < 1e-10:
            continue

        m2_pop = var_sum / N
        m3_pop = m3_sum / N
        m4_pop = m4_sum / N

        if m2_pop > 0.0 and N > 2:
            skew_val = (m3_pop / (m2_pop ** 1.5)) * np.sqrt(N * (N - 1.0)) / (N - 2.0)
        else:
            skew_val = 0.0

        if m2_pop > 0.0 and N > 3:
            R = m4_pop / (m2_pop * m2_pop)
            kurt_val = ((N * N - 1.0) * R - 3.0 * (N - 1.0) ** 2) / ((N - 2.0) * (N - 3.0))
        else:
            kurt_val = 0.0

        p_min = closes[i - N]
        p_max = closes[i - N]
        for j in range(1, N + 1):
            v = closes[i - N + j]
            if v < p_min:
                p_min = v
            if v > p_max:
                p_max = v

        v_mean = 0.0
        for j in range(N):
            v_mean += volumes[i - N + j]
        v_mean /= N
        if v_mean <= 0.0:
            v_mean = 1.0

        pct_change = (closes[i] - closes[i - N]) / (closes[i - N] + 1e-12)
        out[i - N, 0] = mean_r
        out[i - N, 1] = s
        out[i - N, 2] = skew_val
        out[i - N, 3] = kurt_val
        out[i - N, 4] = p_max - p_min
        out[i - N, 5] = v_mean
        out[i - N, 6] = pct_change
    return out


@njit(cache=True, nogil=True)
def _geometry_causal_kernel(X, diffs, win, eps):
    n, d = X.shape
    C = np.zeros(n, dtype=np.float64)
    V = np.full(n, eps, dtype=np.float64)
    if n < 2:
        return C, V
    means = np.empty(d, dtype=np.float64)
    cov = np.empty((d, d), dtype=np.float64)
    for i in range(1, n):
        s = i - win + 1
        if s < 0:
            s = 0
        m = i - s + 1
        if m < 2:
            continue
        dsum = 0.0
        for j in range(s, i):
            dsum += diffs[j]
        C[i] = -(dsum / (i - s))

        for a in range(d):
            ms = 0.0
            for r in range(s, i + 1):
                ms += X[r, a]
            means[a] = ms / m

        denom = float(m - 1)
        for a in range(d):
            ma = means[a]
            for b in range(a, d):
                mb = means[b]
                csum = 0.0
                for r in range(s, i + 1):
                    csum += (X[r, a] - ma) * (X[r, b] - mb)
                val = csum / denom
                cov[a, b] = val
                cov[b, a] = val
        for a in range(d):
            cov[a, a] += eps
        det_v = np.linalg.det(cov)
        V[i] = det_v if det_v > eps else eps
    return C, V


@njit(cache=True, nogil=True)
def _eval_trade_kernel(
    closes, highs, lows,
    sh, sl_arr, spm, use_sub,
    E_therm, dF, geodesic_accel, V, dH, score, feat_start,
    ci0, action_buy, tgt, sl_dist, orig_score,
    tp_mult, partial_enabled, partial_r, partial_pct,
    be_enabled, be_move_r, be_min_profit_r, be_mfe_guard_r,
    use_apex, use_topo, topo_thr,
    maker_fee, taker_fee,
):
    n_bars = len(closes)
    first_bar = ci0 + 1
    if first_bar >= n_bars or sl_dist <= 1e-12:
        return False, 0.0, 0.0, 0.0, 0, -1

    filled = False
    entry_px = 0.0
    entry_ci = -1

    if action_buy and lows[first_bar] <= tgt:
        filled = True
        entry_px = tgt
        entry_ci = first_bar
    elif (not action_buy) and highs[first_bar] >= tgt:
        filled = True
        entry_px = tgt
        entry_ci = first_bar

    if not filled:
        p0 = closes[ci0]
        end_s2 = first_bar + 4
        if end_s2 > n_bars:
            end_s2 = n_bars
        for bar in range(first_bar + 1, end_s2):
            fi = bar - feat_start
            if fi < 0 or fi >= len(score):
                continue
            sb = E_therm[fi]
            if sb < 1e-6:
                sb = 1e-6
            pc = closes[bar]
            mv = (pc - p0) if action_buy else (p0 - pc)
            if mv > 0.50 * sb * p0 and score[fi] >= 0.85 * orig_score:
                filled = True
                entry_px = pc
                entry_ci = bar
                break

    if not filled:
        return False, 0.0, 0.0, 0.0, 0, -1

    sl = (entry_px - sl_dist) if action_buy else (entry_px + sl_dist)
    tp = (entry_px + sl_dist * tp_mult) if action_buy else (entry_px - sl_dist * tp_mult)

    partial_taken = False
    partial_R = 0.0
    rem_frac = 1.0
    be_done = False
    mfe_R = 0.0
    mae_R = 0.0
    fee_R = ((maker_fee + taker_fee) * entry_px) / sl_dist

    end_hold = entry_ci + 200
    if end_hold > n_bars:
        end_hold = n_bars

    for cidx in range(entry_ci + 1, end_hold):
        fi = cidx - feat_start
        p = closes[cidx]

        if be_enabled and (not be_done) and mfe_R <= be_mfe_guard_r:
            adv = (entry_px - p) if action_buy else (p - entry_px)
            if adv >= be_move_r * sl_dist:
                if action_buy:
                    tp = entry_px + be_min_profit_r * sl_dist
                else:
                    tp = entry_px - be_min_profit_r * sl_dist
                be_done = True

        if use_sub:
            for j in range(spm):
                hi_s = sh[cidx, j]
                lo_s = sl_arr[cidx, j]
                if not (np.isfinite(hi_s) and np.isfinite(lo_s)):
                    continue
                if action_buy:
                    c_mfe = (hi_s - entry_px) / sl_dist
                    c_mae = (entry_px - lo_s) / sl_dist
                    if c_mfe > mfe_R: mfe_R = c_mfe
                    if c_mae > mae_R: mae_R = c_mae
                    if partial_enabled and (not partial_taken) and (not be_done):
                        if hi_s >= entry_px + partial_r * sl_dist:
                            partial_taken = True
                            partial_R += partial_pct * partial_r
                            rem_frac -= partial_pct
                    if lo_s <= sl:
                        return True, partial_R - rem_frac - fee_R, mfe_R, mae_R, 1, entry_ci
                    if hi_s >= tp:
                        tp_r = (tp - entry_px) / sl_dist
                        return True, partial_R + rem_frac * tp_r - fee_R, mfe_R, mae_R, (3 if be_done else 2), entry_ci
                else:
                    c_mfe = (entry_px - lo_s) / sl_dist
                    c_mae = (hi_s - entry_px) / sl_dist
                    if c_mfe > mfe_R: mfe_R = c_mfe
                    if c_mae > mae_R: mae_R = c_mae
                    if partial_enabled and (not partial_taken) and (not be_done):
                        if lo_s <= entry_px - partial_r * sl_dist:
                            partial_taken = True
                            partial_R += partial_pct * partial_r
                            rem_frac -= partial_pct
                    if hi_s >= sl:
                        return True, partial_R - rem_frac - fee_R, mfe_R, mae_R, 1, entry_ci
                    if lo_s <= tp:
                        tp_r = (entry_px - tp) / sl_dist
                        return True, partial_R + rem_frac * tp_r - fee_R, mfe_R, mae_R, (3 if be_done else 2), entry_ci
        else:
            hi_s = highs[cidx]
            lo_s = lows[cidx]
            if action_buy:
                c_mfe = (hi_s - entry_px) / sl_dist
                c_mae = (entry_px - lo_s) / sl_dist
                if c_mfe > mfe_R: mfe_R = c_mfe
                if c_mae > mae_R: mae_R = c_mae
                if lo_s <= sl:
                    return True, partial_R - rem_frac - fee_R, mfe_R, mae_R, 1, entry_ci
                if hi_s >= tp:
                    tp_r = (tp - entry_px) / sl_dist
                    return True, partial_R + rem_frac * tp_r - fee_R, mfe_R, mae_R, (3 if be_done else 2), entry_ci
            else:
                c_mfe = (entry_px - lo_s) / sl_dist
                c_mae = (hi_s - entry_px) / sl_dist
                if c_mfe > mfe_R: mfe_R = c_mfe
                if c_mae > mae_R: mae_R = c_mae
                if hi_s >= sl:
                    return True, partial_R - rem_frac - fee_R, mfe_R, mae_R, 1, entry_ci
                if lo_s <= tp:
                    tp_r = (entry_px - tp) / sl_dist
                    return True, partial_R + rem_frac * tp_r - fee_R, mfe_R, mae_R, (3 if be_done else 2), entry_ci

        if use_apex and 3 <= fi < len(dF):
            sb = E_therm[fi]
            if sb < 1e-6:
                sb = 1e-6
            pnl_f = ((p - entry_px) / entry_px) if action_buy else ((entry_px - p) / entry_px)
            sum_df = dF[fi - 2] + dF[fi - 1] + dF[fi]
            if pnl_f >= 0.5 * sb and sum_df > 0.5 * sb:
                am = (geodesic_accel[fi - 2] + geodesic_accel[fi - 1] + geodesic_accel[fi]) / 3.0
                if (action_buy and am < 0.3 * sb) or ((not action_buy) and am > -0.3 * sb):
                    cur_r = ((p - entry_px) / sl_dist) if action_buy else ((entry_px - p) / sl_dist)
                    return True, partial_R + rem_frac * cur_r - fee_R, mfe_R, mae_R, 4, entry_ci

        if use_topo and 0 < fi < len(V):
            dt = (V[fi] - V[fi - 1]) / (V[fi - 1] + 1e-12)
            if dt > topo_thr and dH[fi] > 0.0:
                cur_r = ((p - entry_px) / sl_dist) if action_buy else ((entry_px - p) / sl_dist)
                return True, partial_R + rem_frac * cur_r - fee_R, mfe_R, mae_R, 5, entry_ci

    cur_r = ((closes[n_bars - 1] - entry_px) / sl_dist) if action_buy else ((entry_px - closes[n_bars - 1]) / sl_dist)
    return True, partial_R + rem_frac * cur_r - fee_R, mfe_R, mae_R, 6, entry_ci


def _warmup_audit_numba() -> None:
    if not _NUMBA_OK:
        return
    dc = np.linspace(100.0, 110.0, 120).astype(np.float64)
    dv = np.ones(120, dtype=np.float64) * 1000.0
    dlr = np.diff(np.log(dc))
    _ = _features_kernel(dlr, dc, dv, 10)
    _ = _features_raw_kernel(dlr, dc, dv, 10)
    dq = np.zeros(120, dtype=np.int64)
    _ = _entropy_kernel(dq, 20, 4)
    _ = _gauge_kernel(dq, 4, 20)
    dx = np.random.randn(120, 7).astype(np.float64)
    _ = _lyapunov_kernel(dx, 60, 5, 10)
    dd = np.linalg.norm(np.diff(dx, axis=0), axis=1)
    _ = _geometry_causal_kernel(dx, dd, 10, 1e-9)
    emp2d = np.empty((0, 0), dtype=np.float64)
    z = np.ones(110, dtype=np.float64)
    _ = _eval_trade_kernel(
        dc, dc, dc, emp2d, emp2d, 0, False,
        z, z, z, z, z, z, 10,
        20, True, 102.0, 1.0, 3.0,
        5.0, True, 3.0, 0.6,
        True, 0.3, 0.1, 0.5,
        True, True, 0.05, 0.0002, 0.0005,
    )


def _features_raw_unnorm(closes, volumes, N, use_numba=True):
    lr = np.diff(np.log(np.maximum(closes, 1e-12)))
    if _NUMBA_OK and use_numba:
        return _features_raw_kernel(
            np.ascontiguousarray(lr, dtype=np.float64),
            np.ascontiguousarray(closes, dtype=np.float64),
            np.ascontiguousarray(volumes, dtype=np.float64),
            int(N),
        )
    n = len(closes) - N
    raw = np.zeros((n, 7), dtype=np.float64)
    for idx, i in enumerate(range(N, len(closes))):
        r = lr[i - N:i]
        p = closes[i - N:i + 1]
        v = volumes[i - N:i]
        s = float(np.std(r, ddof=1))
        if s < 1e-10:
            continue
        raw[idx, 0] = float(np.mean(r))
        raw[idx, 1] = s
        raw[idx, 2] = float(skew(r, bias=False)) if N > 2 else 0.0
        raw[idx, 3] = float(kurtosis(r, bias=False)) if N > 3 else 0.0
        raw[idx, 4] = float(np.max(p) - np.min(p))
        raw[idx, 5] = float(np.mean(v)) if len(v) > 0 else 1.0
        raw[idx, 6] = float((closes[i] - closes[i - N]) / (closes[i - N] + 1e-12))
    return raw


def _features_scale_invariant(closes, volumes, N):
    """Alternative scale-invariant 7D features for Axis 1/2 ablation comparison."""
    raw = _features_raw_unnorm(closes, volumes, N)
    # Replace raw dollar range (col 4) with relative range, and raw volume (col 5) with log1p
    inv = raw.copy()
    c_tail = np.maximum(closes[N:], 1e-12)
    inv[:, 4] = raw[:, 4] / c_tail
    inv[:, 5] = np.log1p(np.maximum(raw[:, 5], 0.0))
    # Robust z-score per column using first 50% only (strictly causal)
    tr = max(20, len(inv) // 2)
    out = np.zeros_like(inv)
    for j in range(7):
        col = inv[:tr, j]
        med = float(np.median(col))
        q25, q75 = np.percentile(col, [25, 75])
        scale = (q75 - q25) / 1.349
        if scale <= 1e-12:
            scale = float(np.std(col))
        if scale <= 1e-12:
            scale = 1.0
        out[:, j] = np.clip((inv[:, j] - med) / scale, -10.0, 10.0)
    return out


# ═════════════════════════════════════════════════════════════════════════════
# § 3  Cache Data Loader (Read-Only from market_data_cache)
# ═════════════════════════════════════════════════════════════════════════════

def _parse_tf_seconds(tf: str) -> int:
    tf = tf.strip().lower()
    if tf.endswith("m"):
        return int(tf[:-1]) * 60
    if tf.endswith("h"):
        return int(tf[:-1]) * 3600
    if tf.endswith("d"):
        return int(tf[:-1]) * 86400
    return 3600


def _clean_df(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    if df is None or len(df) == 0:
        return None
    if not isinstance(df.index, pd.DatetimeIndex):
        return None
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    req = ["Open", "High", "Low", "Close", "Volume"]
    cmap = {c: r for r in req for c in df.columns if c.lower() == r.lower() and c != r}
    if cmap:
        df = df.rename(columns=cmap)
    if not all(r in df.columns for r in req):
        return None
    df = df[req].astype(float).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    df["Volume"] = df["Volume"].fillna(0.0)
    valid = (
        (df["High"] >= df["Low"])
        & (df["Open"] > 0) & (df["Close"] > 0)
        & (df["High"] > 0) & (df["Low"] > 0)
        & (df["Volume"] >= 0)
    )
    df = df[valid]
    if len(df) == 0:
        return None
    df["High"] = np.maximum(df["High"], np.maximum(df["Open"], df["Close"]))
    df["Low"] = np.minimum(df["Low"], np.minimum(df["Open"], df["Close"]))
    return df


def load_cached_universe(cfg: AuditConfig) -> Tuple[Dict[str, pd.DataFrame], Dict[str, pd.DataFrame]]:
    pattern = os.path.join(cfg.cache_dir, f"*_{cfg.timeframe}.parquet")
    files = sorted(glob.glob(pattern))
    main_data: Dict[str, pd.DataFrame] = {}
    sub_data: Dict[str, pd.DataFrame] = {}

    sub_tf_map = {"15m": "1m", "30m": "5m", "1h": "5m", "2h": "15m", "4h": "5m", "1d": "1h"}
    sub_tf = sub_tf_map.get(cfg.timeframe.lower())
    min_bars = max(cfg.N + cfg.W + 120, 500)

    for fp in files:
        base = os.path.basename(fp)
        if base.endswith("_sub.parquet"):
            continue
        sym_raw = base[: -len(f"_{cfg.timeframe}.parquet")]
        if "_" in sym_raw:
            parts = sym_raw.rsplit("_", 1)
            sym = f"{parts[0]}/{parts[1]}"
        else:
            sym = sym_raw
        try:
            df = _clean_df(pd.read_parquet(fp))
            if df is None or len(df) < min_bars:
                continue
            if cfg.history_days > 0:
                end_ts = df.index.max()
                start_ts = end_ts - pd.Timedelta(days=int(cfg.history_days))
                df_w = df[df.index >= start_ts]
                if len(df_w) >= min_bars:
                    df = df_w
            main_data[sym] = df
            if sub_tf:
                sub_fp = os.path.join(cfg.cache_dir, f"{sym_raw}_{sub_tf}_sub.parquet")
                if os.path.exists(sub_fp):
                    sdf = _clean_df(pd.read_parquet(sub_fp))
                    if sdf is not None and len(sdf) >= 200:
                        sdf_w = sdf[(sdf.index >= df.index.min()) & (sdf.index <= df.index.max())]
                        if len(sdf_w) >= 200:
                            sub_data[sym] = sdf_w
        except Exception:
            continue
        if cfg.max_assets > 0 and len(main_data) >= cfg.max_assets:
            break

    return main_data, sub_data


# ═════════════════════════════════════════════════════════════════════════════
# § 4  Full Physics Computation per Asset (Bot Exact + Causal Variant)
# ═════════════════════════════════════════════════════════════════════════════

def compute_geometry_bot(X: np.ndarray, step: int, eps: float) -> Tuple[np.ndarray, np.ndarray]:
    n, d = X.shape
    C = np.zeros(n, dtype=np.float64)
    V = np.zeros(n, dtype=np.float64)
    if n < 2:
        V[:] = eps
        return C, V
    diffs = np.linalg.norm(np.diff(X, axis=0), axis=1)
    eye_d = eps * np.eye(d)
    for s in range(0, n, step):
        e = min(s + step, n)
        chunk = X[s:e]
        if len(chunk) < 2:
            C[s:e] = 0.0
            V[s:e] = eps
            continue
        C[s:e] = -float(np.mean(diffs[s:e - 1]))
        cov = np.cov(chunk.T) if chunk.shape[0] > 1 else np.eye(d)
        V[s:e] = max(float(np.linalg.det(cov + eye_d)), eps)
    return C, V


def compute_geometry_causal(X: np.ndarray, win: int, eps: float,
                            use_numba: bool = True) -> Tuple[np.ndarray, np.ndarray]:
    """Strictly causal trailing rolling version (no future bars inside block)."""
    n, d = X.shape
    if n < 2:
        return np.zeros(n, dtype=np.float64), np.full(n, eps, dtype=np.float64)
    diffs = np.linalg.norm(np.diff(X, axis=0), axis=1)
    if _NUMBA_OK and use_numba:
        return _geometry_causal_kernel(
            np.ascontiguousarray(X, dtype=np.float64),
            np.ascontiguousarray(diffs, dtype=np.float64),
            int(win), float(eps),
        )
    C = np.zeros(n, dtype=np.float64)
    V = np.full(n, eps, dtype=np.float64)
    eye_d = eps * np.eye(d)
    for i in range(1, n):
        s = max(0, i - win + 1)
        chunk = X[s:i + 1]
        if len(chunk) < 2:
            continue
        C[i] = -float(np.mean(diffs[s:i]))
        cov = np.cov(chunk.T)
        V[i] = max(float(np.linalg.det(cov + eye_d)), eps)
    return C, V


def _align_subbars_quick(main_index, sub_df, sub_per_main, tf_sec):
    n = len(main_index)
    sh = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sl = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sc = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    if sub_df is None or len(sub_df) == 0 or sub_per_main < 2:
        return sh, sl, sc
    sub_ns = sub_df.index.asi8
    main_ns = main_index.asi8
    tf_ns = int(tf_sec * 1_000_000_000)
    hv = sub_df["High"].values.astype(np.float64)
    lv = sub_df["Low"].values.astype(np.float64)
    cv = sub_df["Close"].values.astype(np.float64)
    lo_a = np.searchsorted(sub_ns, main_ns, side="left")
    hi_a = np.searchsorted(sub_ns, main_ns + tf_ns, side="left")
    cnts = np.minimum(hi_a - lo_a, sub_per_main)
    mk = int(min(int(cnts.max()), sub_per_main)) if len(cnts) else 0
    m = len(sub_ns)
    for k in range(mk):
        mask = cnts > k
        if not mask.any():
            continue
        src = lo_a[mask] + k
        v = src < m
        midx = np.where(mask)[0][v] if not v.all() else np.where(mask)[0]
        src = src[v]
        sh[midx, k] = hv[src]
        sl[midx, k] = lv[src]
        sc[midx, k] = cv[src]
    return sh, sl, sc


def compute_asset_physics(sym: str, df: pd.DataFrame, cfg: AuditConfig,
                          sub_df: Optional[pd.DataFrame] = None) -> Optional[Dict]:
    closes = df["Close"].values.astype(np.float64)
    highs = df["High"].values.astype(np.float64)
    lows = df["Low"].values.astype(np.float64)
    vols = df["Volume"].values.astype(np.float64)
    N = cfg.N
    if len(closes) < N + cfg.W + 100:
        return None
    feat_start = N
    lr_full = np.diff(np.log(np.maximum(closes, 1e-12)))

    if _NUMBA_OK and cfg.use_numba:
        X = _features_kernel(np.ascontiguousarray(lr_full),
                             np.ascontiguousarray(closes),
                             np.ascontiguousarray(vols), N)
    else:
        X, _ = _features_python_ref(closes, vols, N)

    n = len(X)
    if n < cfg.W + 50:
        return None
    train_end = int(n * cfg.TRAIN_FRACTION)

    adv_raw = pd.Series(vols * closes).rolling(cfg.ADV_BARS, min_periods=1).mean().values
    adv_tr = adv_raw[:train_end + feat_start]
    adv_mean = float(np.mean(adv_tr[adv_tr > 0])) if np.any(adv_tr > 0) else 1e6
    cap_ratio = cfg.capital / (adv_mean + cfg.EPSILON)
    k_c = int(np.floor(cfg.K_MAX * np.exp(-cfg.KQUANT_ALPHA * cap_ratio)))
    k_c = int(np.clip(k_c, cfg.K_MIN, cfg.K_MAX))
    k_data = max(cfg.K_MIN, train_end // max(cfg.K_MIN_TRAIN_POINTS_PER_CLUSTER, 1))
    k_initial = min(k_c, k_data)

    k_cands = [k_initial]
    kc = k_initial
    while kc > 2:
        kc = max(2, kc // 2)
        if kc not in k_cands:
            k_cands.append(kc)

    km = sym_q = H = None
    dyn_k = k_initial
    fallback_used = False
    for kt in k_cands:
        try:
            km_t = KMeans(n_clusters=kt, n_init=cfg.KMEANS_N_INIT,
                          random_state=42, max_iter=cfg.KMEANS_MAX_ITER)
            km_t.fit(X[:train_end])
            sq_t = km_t.predict(X).astype(np.int32)
            H_t = _entropy_kernel(sq_t.astype(np.int64), cfg.W, kt)
            ratio_t = float(np.mean(H_t[:train_end])) / max(np.log2(max(kt, 2)), 1e-9)
            if ratio_t >= cfg.K_DEGENERATE_H_RATIO:
                km, sym_q, H, dyn_k = km_t, sq_t, H_t, kt
                if kt != k_initial:
                    fallback_used = True
                break
        except Exception:
            continue

    if km is None:
        dyn_k = 2
        fallback_used = True
        km = KMeans(n_clusters=2, n_init=cfg.KMEANS_N_INIT,
                    random_state=42, max_iter=cfg.KMEANS_MAX_ITER).fit(X[:train_end])
        sym_q = km.predict(X).astype(np.int32)
        H = _entropy_kernel(sym_q.astype(np.int64), cfg.W, 2)

    dH = np.diff(H, prepend=H[0])
    d2H = np.diff(dH, prepend=dH[0])

    E_therm = np.zeros(n, dtype=np.float64)
    for i in range(n):
        ci = feat_start + i
        if ci >= N:
            w = lr_full[ci - N:ci]
            E_therm[i] = float(np.std(w, ddof=1)) if len(w) >= 2 else 0.0

    F = E_therm - H
    dF = np.diff(F, prepend=F[0])
    T_info = np.clip(
        np.abs(dF / (np.abs(dH) + 1e-9)) + E_therm * 400.0 * np.sqrt(max(cfg.TF_SCALE, 1e-6)),
        0.5, 20.0
    )

    gauge_force, delta_gap = _gauge_kernel(sym_q.astype(np.int64), int(dyn_k), int(cfg.W))
    H_max = np.log2(max(dyn_k, 2)) + 1e-12
    S_ratio = np.clip(H / H_max, 0.0, 1.0)
    friction = cfg.GAMMA_0 + cfg.KAPPA * np.exp(cfg.XI * (1.0 - S_ratio))
    geodesic_accel = (-dF + cfg.LORENTZ_CHARGE_Q * gauge_force * dH - friction * dH).astype(np.float64)

    C, V = compute_geometry_bot(X, cfg.L, cfg.EPSILON)
    C_causal, V_causal = compute_geometry_causal(X, cfg.L, cfg.EPSILON, use_numba=cfg.use_numba)

    V_tr = V[:train_end]
    vv = V_tr[V_tr > cfg.EPSILON]
    V_q20 = float(np.percentile(vv, 20)) if len(vv) > 0 else float(np.percentile(V_tr, 20))

    Vc_tr = V_causal[:train_end]
    vcv = Vc_tr[Vc_tr > cfg.EPSILON]
    Vc_q20 = float(np.percentile(vcv, 20)) if len(vcv) > 0 else float(np.percentile(Vc_tr, 20))

    h = np.ones(n, dtype=np.int32)
    h[dH > cfg.DH_HMM_UPPER] = 0
    h[dH < cfg.DH_HMM_LOWER] = 2

    t_accel = np.abs(geodesic_accel) * 10.0
    t_curv = cfg.W_CURV * (C > cfg.CURV_THRESHOLD).astype(float)
    t_vol = cfg.W_VOL * (V < V_q20).astype(float)
    t_ent = cfg.W_ENTROPY * ((dH < cfg.DH_ENTROPY_THRESHOLD) & (d2H < 0)).astype(float)
    t_hmm = cfg.W_HMM * ((h == 2) | ((h == 0) & (dH < -cfg.DH_ENTROPY_THRESHOLD))).astype(float)
    t_fe = cfg.W_FREE_E * (dF < cfg.DF_FREE_E_THRESHOLD).astype(float)
    score = t_accel + t_curv + t_vol + t_ent + t_hmm + t_fe

    ema200 = pd.Series(closes).ewm(span=200, adjust=False).mean().values
    tr_arr = np.maximum(
        highs[1:] - lows[1:],
        np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1]))
    )
    tr_arr = np.concatenate([[tr_arr[0]], tr_arr])
    atr14 = pd.Series(tr_arr).rolling(14, min_periods=1).mean().values

    lr_sq = lr_full ** 2
    cs = np.concatenate([[0.0], np.cumsum(lr_sq)])
    ci_arr = np.arange(feat_start, feat_start + n, dtype=np.int64)
    KE = 0.5 * (cs[ci_arr] - cs[ci_arr - N]) / N
    dKE = np.diff(KE, prepend=KE[0])
    lya = _lyapunov_kernel(np.ascontiguousarray(X), 60, 5, 10)

    centroids = km.cluster_centers_
    dists = np.linalg.norm(X - centroids[sym_q], axis=1)
    PE = dists * np.clip(1.0 - H / H_max, 0.0, 1.0)
    ME = KE + PE

    q75 = float(np.percentile(lya[lya > 0], 75)) if np.any(lya > 0) else 1.0
    lya_thr = q75 * cfg.LYA_THRESHOLD_MULT
    tri = (
        (dF > 0).astype(np.float32)
        + (d2H > 0.01).astype(np.float32)
        + (dKE < 0).astype(np.float32)
        + (lya > lya_thr).astype(np.float32)
    )

    sh = sl = sc = None
    sub_pm = 0
    if sub_df is not None and len(sub_df) > 0:
        sub_pm = 12 if cfg.timeframe == "1h" else 1
        if sub_pm >= 2:
            sh, sl, sc = _align_subbars_quick(df.index, sub_df, sub_pm, cfg.TF_SECONDS)

    return {
        "symbol": sym, "df": df,
        "closes": closes, "highs": highs, "lows": lows, "volumes": vols,
        "timestamps": df.index, "feat_start": feat_start, "train_end": train_end,
        "X": X, "km": km, "sym_q": sym_q, "k_initial": k_initial, "dyn_k": dyn_k,
        "fallback_used": fallback_used,
        "H": H, "dH": dH, "d2H": d2H, "E_therm": E_therm, "F": F, "dF": dF,
        "T_info": T_info, "gauge_force": gauge_force, "delta_gap": delta_gap,
        "friction": friction, "geodesic_accel": geodesic_accel,
        "C": C, "V": V, "V_q20": V_q20,
        "C_causal": C_causal, "V_causal": V_causal, "Vc_q20": Vc_q20,
        "h": h, "score": score,
        "score_terms": {"accel": t_accel, "curv": t_curv, "vol": t_vol,
                        "entropy": t_ent, "hmm": t_hmm, "free_e": t_fe},
        "ema200": ema200, "atr14": atr14, "adv_usd": adv_raw,
        "KE": KE, "dKE": dKE, "PE": PE, "ME": ME, "lya": lya, "tri": tri,
        "sub_highs": sh, "sub_lows": sl, "sub_closes": sc, "sub_per_main": sub_pm,
    }


# ═════════════════════════════════════════════════════════════════════════════
# § 5  Axis Verifiers (Axes 1 through 8)
# ═════════════════════════════════════════════════════════════════════════════

def _verdict(ok: bool, warn: bool = False) -> str:
    if ok and not warn:
        return "PASS"
    if warn:
        return "WARN"
    return "FAIL"


def _js_divergence(p: np.ndarray, q: np.ndarray) -> float:
    p = np.asarray(p, dtype=np.float64) + 1e-12
    q = np.asarray(q, dtype=np.float64) + 1e-12
    p /= p.sum()
    q /= q.sum()
    m = 0.5 * (p + q)
    return float(0.5 * np.sum(p * np.log2(p / m)) + 0.5 * np.sum(q * np.log2(q / m)))


def verify_axis1_features(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    max_numba_err = 0.0
    raw_shares = []
    norm_vars = []
    eff_ranks_raw = []
    eff_ranks_std = []
    top1_pca_raw = []
    top1_pca_std = []
    pct_norm_gt1 = []

    for idx, (sym, ad) in enumerate(assets.items()):
        closes, vols = ad["closes"], ad["volumes"]
        if idx < 3:
            c_sub, v_sub = closes[:400], vols[:400]
            lr_s = np.diff(np.log(np.maximum(c_sub, 1e-12)))
            x_nb = _features_kernel(lr_s, c_sub, v_sub, cfg.N)
            x_py, _ = _features_python_ref(c_sub, v_sub, cfg.N)
            max_numba_err = max(max_numba_err, float(np.max(np.abs(x_nb - x_py))))

        raw = _features_raw_unnorm(closes, vols, cfg.N)
        norms = np.linalg.norm(raw, axis=1)
        pct_norm_gt1.append(float(np.mean(norms > 1.0)))

        sq = raw ** 2
        row_sum = np.maximum(np.sum(sq, axis=1, keepdims=True), 1e-12)
        raw_shares.append(np.mean(sq / row_sum, axis=0))

        X = ad["X"]
        norm_vars.append(np.var(X, axis=0))

        # PCA Effective Rank of raw normalized X vs scale-invariant X_std
        for arr, er_list, t1_list in (
            (X, eff_ranks_raw, top1_pca_raw),
            (_features_scale_invariant(closes, vols, cfg.N), eff_ranks_std, top1_pca_std),
        ):
            cov = np.cov(arr.T)
            evals = np.maximum(np.linalg.eigvalsh(cov), 0.0)
            tot = float(np.sum(evals))
            if tot > 1e-18:
                p = evals / tot
                nz = p[p > 1e-12]
                er = float(np.exp(-np.sum(nz * np.log(nz))))
                t1 = float(np.max(p))
            else:
                er, t1 = 1.0, 1.0
            er_list.append(er)
            t1_list.append(t1)

    mean_shares = np.mean(raw_shares, axis=0)
    mean_norm_vars = np.mean(norm_vars, axis=0)
    er_raw_m = float(np.mean(eff_ranks_raw))
    er_std_m = float(np.mean(eff_ranks_std))
    t1_raw_m = float(np.mean(top1_pca_raw))
    t1_std_m = float(np.mean(top1_pca_std))
    vol_range_share = float(mean_shares[4] + mean_shares[5])

    return {
        "axis": "Axis 1: 7D Phase Space X",
        "numba_vs_scipy_max_err": max_numba_err,
        "numba_parity": _verdict(max_numba_err < 1e-10),
        "pct_vectors_norm_gt1": float(np.mean(pct_norm_gt1) * 100.0),
        "raw_sqnorm_share_by_dim": [round(float(x), 6) for x in mean_shares],
        "post_norm_var_by_dim": [float(x) for x in mean_norm_vars],
        "vol_plus_prange_raw_share_pct": vol_range_share * 100.0,
        "effective_rank_raw_of_7": er_raw_m,
        "effective_rank_scale_invariant_of_7": er_std_m,
        "pca_top1_var_ratio_raw": t1_raw_m,
        "pca_top1_var_ratio_scale_invariant": t1_std_m,
        "scale_collapse_verdict": _verdict(er_raw_m >= 3.0, warn=(er_raw_m >= 1.8)),
        "note": (
            f"Raw X dims [price_range, volume] carry {vol_range_share*100:.2f}% of L2 norm; "
            f"PCA effective rank raw={er_raw_m:.2f}/7 vs scale-invariant={er_std_m:.2f}/7."
        ),
    }


def verify_axis2_quantization(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    fallbacks = 0
    h_ratios_tr, h_ratios_te = [], []
    active_pct_tr, active_pct_te = [], []
    js_divs = []
    chi2_fail = 0
    er_std_js = []

    def _one_a2(item):
        _sym, ad = item
        sq, tr, k = ad["sym_q"], ad["train_end"], ad["dyn_k"]
        hmax = np.log2(max(k, 2))
        c_tr = np.bincount(sq[:tr], minlength=k).astype(np.float64)
        c_te = np.bincount(sq[tr:], minlength=k).astype(np.float64)
        p_tr = c_tr / max(c_tr.sum(), 1.0)
        p_te = c_te / max(c_te.sum(), 1.0)
        nz_tr, nz_te = p_tr[p_tr > 0], p_te[p_te > 0]
        js = _js_divergence(p_tr, p_te)

        x_std = _features_scale_invariant(ad["closes"], ad["volumes"], cfg.N)
        km_s = KMeans(n_clusters=k, n_init=1, max_iter=50, random_state=42).fit(x_std[:tr])
        sq_s = km_s.predict(x_std)
        cs_tr = np.bincount(sq_s[:tr], minlength=k).astype(np.float64)
        cs_te = np.bincount(sq_s[tr:], minlength=k).astype(np.float64)
        return (
            ad["fallback_used"],
            float(np.mean(c_tr > 0) * 100.0),
            float(np.mean(c_te > 0) * 100.0),
            float(-np.sum(nz_tr * np.log2(nz_tr)) / hmax),
            float(-np.sum(nz_te * np.log2(nz_te)) / hmax),
            js,
            _js_divergence(cs_tr, cs_te),
        )

    _w2 = cfg.workers or min(12, max(4, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=min(_w2, max(len(assets), 1))) as _ex2:
        for fb, atr, ate, htr, hte, js, js_s in _ex2.map(_one_a2, assets.items()):
            if fb:
                fallbacks += 1
            active_pct_tr.append(atr)
            active_pct_te.append(ate)
            h_ratios_tr.append(htr)
            h_ratios_te.append(hte)
            js_divs.append(js)
            if js > 0.10:
                chi2_fail += 1
            er_std_js.append(js_s)

    mean_js = float(np.mean(js_divs))
    mean_h_tr = float(np.mean(h_ratios_tr))
    mean_h_te = float(np.mean(h_ratios_te))

    return {
        "axis": "Axis 2: Dynamic K & KMeans Quantization",
        "n_assets": len(assets),
        "fallback_assets": fallbacks,
        "fallback_pct": 100.0 * fallbacks / max(len(assets), 1),
        "mean_active_clusters_train_pct": float(np.mean(active_pct_tr)),
        "mean_active_clusters_test_pct": float(np.mean(active_pct_te)),
        "mean_H_ratio_train": mean_h_tr,
        "mean_H_ratio_test": mean_h_te,
        "mean_js_divergence_train_vs_test": mean_js,
        "assets_with_js_gt_0.10": chi2_fail,
        "mean_js_scale_invariant_X": float(np.mean(er_std_js)),
        "verdict": _verdict(mean_h_te >= 0.50 and mean_js <= 0.15, warn=(mean_h_te >= 0.35)),
    }


def verify_axis3_thermodynamics(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    max_h_err = 0.0
    bounds_ok = True
    corr_df_neg_dh = []
    d_etherm_over_dh = []
    t_clip_lo, t_clip_hi = [], []

    # Arrow of entropy OOS samples
    fwd_ret_dh_neg, fwd_ret_dh_pos = [], []
    fwd_vol_h_lo, fwd_vol_h_hi = [], []

    for idx, (sym, ad) in enumerate(assets.items()):
        sq = ad["sym_q"]
        k = ad["dyn_k"]
        H = ad["H"]
        dH = ad["dH"]
        dF = ad["dF"]
        E = ad["E_therm"]
        T = ad["T_info"]
        hmax = np.log2(max(k, 2))

        if np.any(H < -1e-9) or np.any(H > hmax + 1e-6):
            bounds_ok = False

        if idx < 3:
            sq_s = sq[:300]
            h_nb = _entropy_kernel(sq_s.astype(np.int64), cfg.W, k)
            h_py = np.zeros(len(sq_s))
            for i in range(cfg.W - 1, len(sq_s)):
                c = np.bincount(sq_s[i - cfg.W + 1:i + 1], minlength=k).astype(float)
                p = c / cfg.W
                nz = p[p > 0]
                h_py[i] = float(-np.sum(nz * np.log2(nz + 1e-12)))
            max_h_err = max(max_h_err, float(np.max(np.abs(h_nb - h_py))))

        tr = ad["train_end"]
        dE = np.diff(E, prepend=E[0])
        if np.std(dF[tr:]) > 1e-12 and np.std(dH[tr:]) > 1e-12:
            corr_df_neg_dh.append(float(np.corrcoef(dF[tr:], -dH[tr:])[0, 1]))
            d_etherm_over_dh.append(float(np.std(dE[tr:]) / (np.std(dH[tr:]) + 1e-12)))

        t_clip_lo.append(float(np.mean(T[tr:] <= 0.5001) * 100.0))
        t_clip_hi.append(float(np.mean(T[tr:] >= 19.999) * 100.0))

        # Vectorized OOS forward 6-bar absolute return & volatility
        closes = ad["closes"]
        fs = ad["feat_start"]
        fi_end = min(len(H) - 7, len(closes) - fs - 7)
        if fi_end > tr:
            ci_sl = slice(fs + tr, fs + fi_end)
            fi_sl = slice(tr, fi_end)
            lr_c = np.diff(np.log(np.maximum(closes, 1e-12)))
            cs1 = np.concatenate([[0.0], np.cumsum(lr_c)])
            cs2 = np.concatenate([[0.0], np.cumsum(lr_c * lr_c)])
            c_idx = np.arange(fs + tr, fs + fi_end)
            r6_arr = np.abs(np.log(closes[c_idx + 6] / closes[c_idx]))
            m6 = (cs1[c_idx + 6] - cs1[c_idx]) / 6.0
            v6_arr = np.sqrt(np.maximum(0.0, (cs2[c_idx + 6] - cs2[c_idx]) / 6.0 - m6 * m6))

            dh_sub = dH[fi_sl]
            hr_sub = H[fi_sl] / hmax
            q_lo, q_hi = np.percentile(hr_sub, [30, 70])
            fwd_ret_dh_neg.extend(r6_arr[dh_sub < -cfg.DH_ENTROPY_THRESHOLD].tolist())
            fwd_ret_dh_pos.extend(r6_arr[dh_sub > cfg.DH_ENTROPY_THRESHOLD].tolist())
            fwd_vol_h_lo.extend(v6_arr[hr_sub <= q_lo].tolist())
            fwd_vol_h_hi.extend(v6_arr[hr_sub >= q_hi].tolist())

    mean_corr_df = float(np.mean(corr_df_neg_dh)) if corr_df_neg_dh else 0.0
    ratio_de_dh = float(np.mean(d_etherm_over_dh)) if d_etherm_over_dh else 0.0
    m_lo = float(np.mean(fwd_vol_h_lo)) if fwd_vol_h_lo else 0.0
    m_hi = float(np.mean(fwd_vol_h_hi)) if fwd_vol_h_hi else 0.0

    return {
        "axis": "Axis 3: Informational Thermodynamics",
        "entropy_numba_max_err": max_h_err,
        "entropy_bounds_ok": bounds_ok,
        "corr_dF_vs_neg_dH": mean_corr_df,
        "std_dEtherm_over_std_dH": ratio_de_dh,
        "T_info_pct_pinned_min_0.5": float(np.mean(t_clip_lo)),
        "T_info_pct_pinned_max_20.0": float(np.mean(t_clip_hi)),
        "fwd_6h_abs_ret_dH_neg": float(np.mean(fwd_ret_dh_neg)) if fwd_ret_dh_neg else 0.0,
        "fwd_6h_abs_ret_dH_pos": float(np.mean(fwd_ret_dh_pos)) if fwd_ret_dh_pos else 0.0,
        "fwd_6h_vol_low_H": m_lo,
        "fwd_6h_vol_high_H": m_hi,
        "verdict": _verdict(bounds_ok and max_h_err < 1e-10, warn=(mean_corr_df > 0.95)),
        "note": (
            f"corr(dF, -dH)={mean_corr_df:.4f} (std(dE)/std(dH)={ratio_de_dh:.4f}) -> "
            + ("F is practically -H!" if mean_corr_df > 0.95 else "F carries independent E_therm info.")
        ),
    }


def verify_axis4_gauge_geodesic(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    max_g_err = 0.0
    bounds_ok = True
    skew_sym_err = 0.0
    rms_df, rms_gf, rms_fr = [], [], []
    corr_eff_gamma = []

    buy_hi_rets, buy_lo_rets = [], []
    sell_hi_rets, sell_lo_rets = [], []
    pool = []

    for sym, ad in assets.items():
        tr = ad["train_end"]
        gf = ad["gauge_force"][tr:]
        gf_pos = gf[gf > 0]
        if len(gf_pos) > 0:
            pool.extend(gf_pos.tolist())

    thr_buy = float(np.percentile(pool, cfg.GAUGE_PERCENTILE_BUY * 100)) if pool else 0.0
    thr_sell = float(np.percentile(pool, cfg.GAUGE_PERCENTILE_SELL * 100)) if pool else 0.0

    for idx, (sym, ad) in enumerate(assets.items()):
        gf = ad["gauge_force"]
        dg = ad["delta_gap"]
        k = ad["dyn_k"]
        if np.any(gf < -1e-9) or np.any(gf > np.sqrt(2.0) + 1e-5):
            bounds_ok = False
        if np.any(dg < -1e-9) or np.any(dg > 1.0 - 1.0 / k + 1e-5):
            bounds_ok = False

        if idx < 3:
            sq_s = ad["sym_q"][:250]
            g_nb, dg_nb = _gauge_kernel(sq_s.astype(np.int64), k, cfg.W)
            g_py = np.zeros(len(sq_s))
            dg_py = np.zeros(len(sq_s))
            for i in range(cfg.W, len(sq_s)):
                win = sq_s[i - cfg.W:i]
                cnt = np.bincount(win, minlength=k) / cfg.W
                dg_py[i] = float(np.max(np.abs(cnt - 1.0 / k)))
                tm = np.zeros((k, k), dtype=np.float64)
                for j in range(1, len(win)):
                    tm[win[j - 1], win[j]] += 1.0
                if tm.sum() > 0:
                    tm /= tm.sum()
                A = tm - tm.T
                skew_sym_err = max(skew_sym_err, float(np.max(np.abs(A + A.T))))
                g_py[i] = float(np.linalg.norm(A, ord="fro"))
            max_g_err = max(max_g_err, float(np.max(np.abs(g_nb - g_py))),
                            float(np.max(np.abs(dg_nb - dg_py))))

        tr = ad["train_end"]
        t1 = -ad["dF"][tr:]
        t2 = cfg.LORENTZ_CHARGE_Q * ad["gauge_force"][tr:] * ad["dH"][tr:]
        t3 = -ad["friction"][tr:] * ad["dH"][tr:]
        rms_df.append(float(np.sqrt(np.mean(t1 ** 2))))
        rms_gf.append(float(np.sqrt(np.mean(t2 ** 2))))
        rms_fr.append(float(np.sqrt(np.mean(t3 ** 2))))

        closes = ad["closes"]
        fs = ad["feat_start"]
        N = cfg.N
        # Vectorized friction efficiency & gauge forward returns
        fi_end = min(len(gf) - 7, len(closes) - fs - 7)
        if fi_end > tr:
            c_idx = np.arange(fs + tr, fs + fi_end)
            f_idx = np.arange(tr, fi_end)
            abs_dc = np.abs(np.diff(closes))
            cs_dc = np.concatenate([[0.0], np.cumsum(abs_dc)])
            effs = np.abs(closes[c_idx + 6] - closes[c_idx]) / (cs_dc[c_idx + 6] - cs_dc[c_idx] + 1e-12)
            gams = ad["friction"][f_idx]
            if len(effs) > 20:
                corr_eff_gamma.append(float(spearmanr(gams, effs).statistic or 0.0))

            s_cl = pd.Series(closes).shift(1)
            mu_c = s_cl.rolling(N).mean().values[c_idx]
            sd_c = s_cl.rolling(N).std(ddof=0).values[c_idx]
            valid_z = np.isfinite(sd_c) & (sd_c > 1e-12)
            z_arr = np.zeros_like(sd_c)
            z_arr[valid_z] = (closes[c_idx[valid_z]] - mu_c[valid_z]) / sd_c[valid_z]
            fwd6 = (closes[c_idx + 6] - closes[c_idx]) / closes[c_idx]
            gf_sub = gf[f_idx]

            bm = valid_z & (z_arr <= -2.0)
            sm = valid_z & (z_arr >= 2.0)
            if bm.any():
                b_hi = bm & (gf_sub >= thr_buy)
                b_lo = bm & (gf_sub < thr_buy)
                buy_hi_rets.extend(fwd6[b_hi].tolist())
                buy_lo_rets.extend(fwd6[b_lo].tolist())
            if sm.any():
                s_hi = sm & (gf_sub >= thr_sell)
                s_lo = sm & (gf_sub < thr_sell)
                sell_hi_rets.extend((-fwd6[s_hi]).tolist())
                sell_lo_rets.extend((-fwd6[s_lo]).tolist())

    # Permutation test on BUY gauge edge
    rng = np.random.default_rng(cfg.seed)
    p_val_buy = 1.0
    diff_obs_buy = 0.0
    if len(buy_hi_rets) >= 20 and len(buy_lo_rets) >= 20:
        hi_a = np.asarray(buy_hi_rets, dtype=np.float64)
        lo_a = np.asarray(buy_lo_rets, dtype=np.float64)
        diff_obs_buy = float(np.mean(hi_a) - np.mean(lo_a))
        comb = np.concatenate([hi_a, lo_a])
        nhi = len(hi_a)
        cnt_ge = 0
        for _ in range(cfg.N_PERM):
            perm = rng.permutation(comb)
            if (float(np.mean(perm[:nhi]) - np.mean(perm[nhi:]))) >= diff_obs_buy:
                cnt_ge += 1
        p_val_buy = float((cnt_ge + 1) / (cfg.N_PERM + 1))

    return {
        "axis": "Axis 4: Gauge Field, Friction & Geodesic",
        "numba_max_err": max_g_err,
        "skew_symmetry_err": skew_sym_err,
        "bounds_ok": bounds_ok,
        "rms_terms_dF_gauge_fric": [
            float(np.mean(rms_df)), float(np.mean(rms_gf)), float(np.mean(rms_fr))
        ],
        "spearman_friction_vs_efficiency": float(np.mean(corr_eff_gamma)) if corr_eff_gamma else 0.0,
        "buy_gauge_hi_n": len(buy_hi_rets),
        "buy_gauge_lo_n": len(buy_lo_rets),
        "buy_6h_ret_hi": float(np.mean(buy_hi_rets)) if buy_hi_rets else 0.0,
        "buy_6h_ret_lo": float(np.mean(buy_lo_rets)) if buy_lo_rets else 0.0,
        "buy_gauge_diff_perm_p": p_val_buy,
        "sell_gauge_hi_n": len(sell_hi_rets),
        "sell_6h_ret_hi": float(np.mean(sell_hi_rets)) if sell_hi_rets else 0.0,
        "sell_6h_ret_lo": float(np.mean(sell_lo_rets)) if sell_lo_rets else 0.0,
        "verdict": _verdict(bounds_ok and max_g_err < 1e-10 and skew_sym_err < 1e-12,
                            warn=(p_val_buy > 0.10)),
    }


def _lyapunov_py_ref(X, window=60, steps=5, min_dist=10):
    n, _ = X.shape
    lya = np.zeros(n)
    sr = max(1, window // 20)
    for i in range(window, n):
        st = i - window
        divs = []
        for t in range(0, window, sr):
            ta = st + t
            if ta + steps >= n:
                continue
            bd, bj = float("inf"), -1
            for j in range(0, window, sr):
                if abs(t - j) < min_dist:
                    continue
                dd = float(np.linalg.norm(X[ta] - X[st + j]))
                if dd < bd:
                    bd, bj = dd, j
            if bj == -1 or bd < 1e-12 or st + bj + steps >= n:
                continue
            ds = float(np.linalg.norm(X[ta + steps] - X[st + bj + steps]))
            if bd > 0 and ds > 0:
                divs.append(np.log(ds / bd))
        if len(divs) > 3:
            lya[i] = float(np.mean(divs)) / steps
    return lya


def verify_axis5_topology_energy(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    curv_active = []
    vol_clamped_eps = []
    vol_q20_active = []
    topo_total = 0
    topo_at_block_boundary = 0
    topo_post_abs_rets = []
    base_post_abs_rets = []

    max_lya_err = 0.0
    corr_lya_vol = []
    corr_pe_ke = []
    apex_triggers = 0
    apex_reversed_ok = 0
    tri_hi_rev, tri_lo_rev = [], []

    for idx, (sym, ad) in enumerate(assets.items()):
        tr = ad["train_end"]
        C = ad["C"][tr:]
        V = ad["V"][tr:]
        dH = ad["dH"][tr:]
        closes = ad["closes"]
        fs = ad["feat_start"]

        curv_active.append(float(np.mean(C > cfg.CURV_THRESHOLD) * 100.0))
        vol_clamped_eps.append(float(np.mean(V <= cfg.EPSILON * 1.01) * 100.0))
        vol_q20_active.append(float(np.mean(ad["V"][tr:] < ad["V_q20"]) * 100.0))

        if idx < 2:
            x_s = ad["X"][:220]
            l_nb = _lyapunov_kernel(np.ascontiguousarray(x_s), 60, 5, 10)
            l_py = _lyapunov_py_ref(x_s, 60, 5, 10)
            max_lya_err = max(max_lya_err, float(np.max(np.abs(l_nb - l_py))))

        # Vectorized Lyapunov, Topo-Div, TRI, PE/KE & Apex
        fi_end = min(len(ad["lya"]) - 7, len(closes) - fs - 7)
        if fi_end > tr:
            c_idx = np.arange(fs + tr, fs + fi_end)
            f_idx = np.arange(tr, fi_end)
            lr_c = np.diff(np.log(np.maximum(closes, 1e-12)))
            cs1 = np.concatenate([[0.0], np.cumsum(lr_c)])
            cs2 = np.concatenate([[0.0], np.cumsum(lr_c * lr_c)])
            m5 = (cs1[c_idx + 5] - cs1[c_idx]) / 5.0
            fv5 = np.sqrt(np.maximum(0.0, (cs2[c_idx + 5] - cs2[c_idx]) / 5.0 - m5 * m5))
            lya_v = ad["lya"][f_idx]
            if len(fv5) > 20 and np.std(lya_v) > 1e-12:
                corr_lya_vol.append(float(spearmanr(lya_v, fv5).statistic or 0.0))
            if np.std(ad["PE"][tr:]) > 1e-12 and np.std(ad["KE"][tr:]) > 1e-12:
                corr_pe_ke.append(float(spearmanr(ad["PE"][tr:], ad["KE"][tr:]).statistic or 0.0))

            r5_abs = np.abs(np.log(closes[c_idx + 5] / closes[c_idx]))
            base_post_abs_rets.extend(r5_abs[(f_idx % 5) == 0].tolist())

            if tr > 0:
                v_cur = ad["V"][f_idx]
                v_prv = ad["V"][f_idx - 1]
                div_arr = (v_cur - v_prv) / (v_prv + 1e-12)
                tm_mask = (div_arr > cfg.TOPO_DIV_THRESHOLD) & (ad["dH"][f_idx] > 0)
                if tm_mask.any():
                    topo_total += int(np.sum(tm_mask))
                    topo_at_block_boundary += int(np.sum((f_idx[tm_mask] % cfg.L) == 0))
                    topo_post_abs_rets.extend(r5_abs[tm_mask].tolist())

            ok_tri = (c_idx - 3) >= 0
            if ok_tri.any():
                c_t = c_idx[ok_tri]
                f_t = f_idx[ok_tri]
                pdir = np.sign(closes[c_t] - closes[c_t - 3])
                ndir = np.sign(closes[c_t + 3] - closes[c_t])
                revs = ((pdir != 0) & (ndir == -pdir)).astype(np.float64)
                hi_t = ad["tri"][f_t] >= 3
                tri_hi_rev.extend(revs[hi_t].tolist())
                tri_lo_rev.extend(revs[~hi_t].tolist())

            # Vectorized Apex
            ok_ap = (f_idx >= 3) & ((c_idx - 6) >= 0)
            if ok_ap.any():
                ca = c_idx[ok_ap]
                fa = f_idx[ok_ap]
                sb = np.maximum(ad["E_therm"][fa], 1e-6)
                sum_df = ad["dF"][fa - 2] + ad["dF"][fa - 1] + ad["dF"][fa]
                acc_m = (ad["geodesic_accel"][fa - 2] + ad["geodesic_accel"][fa - 1] + ad["geodesic_accel"][fa]) / 3.0
                ret_in = (closes[ca] - closes[ca - 6]) / closes[ca - 6]
                ap_m = (ret_in >= 0.5 * sb) & (sum_df > 0.5 * sb) & (acc_m < 0.3 * sb)
                if ap_m.any():
                    apex_triggers += int(np.sum(ap_m))
                    apex_reversed_ok += int(np.sum(closes[ca[ap_m] + 6] < closes[ca[ap_m]]))

    curv_pct = float(np.mean(curv_active))
    v_eps_pct = float(np.mean(vol_clamped_eps))
    boundary_pct = 100.0 * topo_at_block_boundary / max(topo_total, 1)

    return {
        "axis": "Axis 5: Topology, Energy, Lyapunov, TRI & Apex",
        "curv_gt_0.01_active_pct": curv_pct,
        "vol_clamped_at_epsilon_pct": v_eps_pct,
        "vol_lt_Vq20_active_pct": float(np.mean(vol_q20_active)),
        "topo_div_events": topo_total,
        "topo_div_on_block_boundary_pct": boundary_pct,
        "topo_post5h_abs_ret": float(np.mean(topo_post_abs_rets)) if topo_post_abs_rets else 0.0,
        "baseline_post5h_abs_ret": float(np.mean(base_post_abs_rets)) if base_post_abs_rets else 0.0,
        "lyapunov_numba_max_err": max_lya_err,
        "spearman_lya_vs_future_vol": float(np.mean(corr_lya_vol)) if corr_lya_vol else 0.0,
        "spearman_PE_vs_KE": float(np.mean(corr_pe_ke)) if corr_pe_ke else 0.0,
        "tri_ge3_reversal_rate": float(np.mean(tri_hi_rev)) if tri_hi_rev else 0.0,
        "tri_lt3_reversal_rate": float(np.mean(tri_lo_rev)) if tri_lo_rev else 0.0,
        "apex_triggers": apex_triggers,
        "apex_reversal_precision": (apex_reversed_ok / apex_triggers) if apex_triggers else 0.0,
        "verdict": _verdict(max_lya_err < 1e-10 and curv_pct > 0.0,
                            warn=(curv_pct == 0.0 or v_eps_pct > 50.0)),
        "note": (
            f"C>0.01 active={curv_pct:.2f}% (dead because C<=0!), "
            f"V clamped@1e-9={v_eps_pct:.1f}%, Topo-Div on boundary={boundary_pct:.1f}%."
        ),
    }


def _collect_signals(assets: Dict[str, Dict], cfg: AuditConfig,
                     causal_mode: bool = False) -> List[Dict]:
    """Extract signals using bot logic (or causal overrides when causal_mode=True)."""
    pool = []
    for sym, ad in assets.items():
        tr = ad["train_end"]
        gf = ad["gauge_force"][:tr] if causal_mode else ad["gauge_force"][tr:]
        gf = gf[gf > 0]
        if len(gf) > 0:
            pool.extend(gf.tolist())
    thr_buy = float(np.percentile(pool, cfg.GAUGE_PERCENTILE_BUY * 100)) if pool else 0.0
    thr_sell = float(np.percentile(pool, cfg.GAUGE_PERCENTILE_SELL * 100)) if pool else 0.0

    # Rule thresholds
    rvol_v, dh_v, tfs_v, rp_v = [], [], [], []
    for sym, ad in assets.items():
        closes, highs, lows = ad["closes"], ad["highs"], ad["lows"]
        lim = (ad["feat_start"] + ad["train_end"]) if causal_mode else len(closes)
        for ci in range(100, lim, 10):
            rvol_v.append(float(np.std(np.diff(np.log(np.maximum(closes[ci - 100:ci + 1], 1e-12))))))
            h20 = float(np.max(highs[ci - 20:ci + 1]))
            l20 = float(np.min(lows[ci - 20:ci + 1]))
            dh_v.append((closes[ci] - h20) / closes[ci])
            s20 = [np.sign(closes[ci - k] - closes[ci - k - 60]) for k in range(20) if ci - k >= 60]
            if len(s20) >= 5:
                tfs_v.append(float(np.std(s20)))
            rp_v.append((closes[ci] - l20) / (h20 - l20 + 1e-12))

    q_rvol = float(np.quantile(rvol_v, 0.33)) if rvol_v else 0.0
    q_dhi = float(np.quantile(dh_v, 0.66)) if dh_v else 0.0
    q_tfs = float(np.quantile(tfs_v, 0.66)) if tfs_v else 0.0
    q_rp = float(np.quantile(rp_v, 0.66)) if rp_v else 0.5

    sigs = []
    max_sl_frac = cfg.MAX_SL_FRAC * cfg.SL_WIDEN_MULT
    for sym, ad in assets.items():
        closes, highs, lows = ad["closes"], ad["highs"], ad["lows"]
        fs = ad["feat_start"]
        tr = ad["train_end"]
        V_arr = ad["V_causal"] if causal_mode else ad["V"]
        V_q20 = ad["Vc_q20"] if causal_mode else ad["V_q20"]
        V_mean = float(np.mean(V_arr[:tr])) + 1e-9

        fi_end = min(len(ad["score"]), len(closes) - 2 - fs)
        if fi_end <= tr + 1:
            continue

        s_cl = pd.Series(closes).shift(1)
        mu_arr = s_cl.rolling(cfg.N).mean().values
        sd_arr = s_cl.rolling(cfg.N).std(ddof=0).values

        lr_c = np.diff(np.log(np.maximum(closes, 1e-12)))
        cs1 = np.concatenate([[0.0], np.cumsum(lr_c)])
        cs2 = np.concatenate([[0.0], np.cumsum(lr_c * lr_c)])
        h20_arr = pd.Series(highs).rolling(21, min_periods=1).max().values
        l20_arr = pd.Series(lows).rolling(21, min_periods=1).min().values

        f_idx = np.arange(tr + 1, fi_end)
        c_idx = fs + f_idx
        sd_sub = sd_arr[c_idx]
        ok_z = np.isfinite(sd_sub) & (sd_sub > 1e-12)
        z_sub = np.zeros_like(sd_sub)
        z_sub[ok_z] = (closes[c_idx[ok_z]] - mu_arr[c_idx[ok_z]]) / sd_sub[ok_z]
        cand_pos = np.where(ok_z & (np.abs(z_sub) >= 2.0))[0]

        for pos_i in cand_pos:
            fi = int(f_idx[pos_i])
            ci = int(c_idx[pos_i])
            z_dev = float(z_sub[pos_i])
            p = float(closes[ci])
            action = "BUY" if z_dev < 0 else "SELL"

            if causal_mode:
                sc_val = float(
                    ad["score_terms"]["accel"][fi]
                    + ad["score_terms"]["curv"][fi]
                    + cfg.W_VOL * float(V_arr[fi] < V_q20)
                    + ad["score_terms"]["entropy"][fi]
                    + ad["score_terms"]["hmm"][fi]
                    + ad["score_terms"]["free_e"][fi]
                )
            else:
                sc_val = float(ad["score"][fi])

            if action == "SELL":
                if not cfg.ENABLE_SELL:
                    continue
                if sc_val < cfg.SELL_MIN_SCORE or abs(z_dev) < cfg.SELL_MIN_ZDEV:
                    continue

            gf_val = float(ad["gauge_force"][fi])
            gauge_pass = True
            if cfg.GAUGE_FILTER_ENABLED:
                if action == "BUY" and gf_val < thr_buy:
                    gauge_pass = False
                if action == "SELL" and gf_val < thr_sell:
                    gauge_pass = False

            if sc_val < cfg.MIN_SCORE:
                continue

            if ci >= 101:
                m_rv = (cs1[ci] - cs1[ci - 100]) / 100.0
                rvol24 = float(np.sqrt(max(0.0, (cs2[ci] - cs2[ci - 100]) / 100.0 - m_rv * m_rv)))
            else:
                rvol24 = 0.0
            h20 = float(h20_arr[ci]) if ci >= 20 else p
            l20 = float(l20_arr[ci]) if ci >= 20 else p
            d_hi = (p - h20) / p
            s20 = [np.sign(closes[ci - k] - closes[ci - k - 60]) for k in range(20) if ci - k >= 60]
            tfs = float(np.std(s20)) if len(s20) >= 5 else 0.0
            rp = (p - l20) / (h20 - l20 + 1e-12)
            rule_votes = int(rvol24 < q_rvol) + int(d_hi > q_dhi) + int(tfs > q_tfs) + int(rp > q_rp)
            rule_pass = (rule_votes < cfg.RULE_MIN_SCORE) if cfg.RULE_FILTER_ENABLED else True

            # Geodesic stop & kelly
            unc = float(np.clip(V_arr[fi] / V_mean, 0.5, 3.0))
            fric = float(ad["friction"][fi]) + 1e-6
            sig_f = max(float(ad["E_therm"][fi]), 1e-6)
            sl_sig = float(np.clip((cfg.SL_REF_KAPPA * unc) / (1.0 + fric * 5.0),
                                   cfg.SL_MIN_SIGMA, cfg.SL_MAX_SIGMA))
            sl_raw = sl_sig * sig_f * p
            clipped = sl_raw > p * max_sl_frac
            sl_dist = min(sl_raw, p * max_sl_frac)

            f_ratio = abs(float(ad["geodesic_accel"][fi])) / fric
            t_damp = np.exp(-0.01 / (float(ad["T_info"][fi]) + 1e-6))
            kelly = cfg.MIN_RISK + (cfg.MAX_RISK - cfg.MIN_RISK) / (1.0 + np.exp(-(f_ratio * t_damp - 2.0)))

            # Entry offset (1 bps fallback as in backtest)
            off = p * 1e-4
            target = (p - off) if action == "BUY" else (p + off)

            sigs.append({
                "sym": sym, "ci": ci, "fi": fi, "ts": ad["timestamps"][ci],
                "action": action, "z_dev": z_dev, "score": sc_val,
                "gauge_pass": gauge_pass, "rule_pass": rule_pass, "rule_votes": rule_votes,
                "price": p, "target": target, "sl_dist": sl_dist, "sl_raw": sl_raw,
                "sl_clipped": clipped, "kelly": float(kelly), "sigma": sig_f,
                "T_info": float(ad["T_info"][fi]),
            })
    sigs.sort(key=lambda s: (s["ts"], -s["score"]))
    return sigs


_EMP2D = np.empty((0, 0), dtype=np.float64)
_REASON_CODES = {1: "SL", 2: "TP", 3: "BEEsc", 4: "Apex", 5: "Topo", 6: "End"}


def _eval_trade_outcome(ad: Dict, sig: Dict, cfg: AuditConfig,
                        use_apex: bool = True, use_topo: bool = True,
                        use_beesc: bool = True) -> Optional[Dict]:
    """Simulate a single signal's fill + exit using Numba kernel."""
    sh, sl_arr, spm = ad["sub_highs"], ad["sub_lows"], int(ad["sub_per_main"])
    use_sub = (sh is not None and sl_arr is not None and spm >= 2)
    sh_in = sh if use_sub else _EMP2D
    sl_in = sl_arr if use_sub else _EMP2D
    filled, R_val, mfe_R, mae_R, rcode, eci = _eval_trade_kernel(
        ad["closes"], ad["highs"], ad["lows"],
        sh_in, sl_in, spm, use_sub,
        ad["E_therm"], ad["dF"], ad["geodesic_accel"], ad["V"], ad["dH"],
        ad["score"], int(ad["feat_start"]),
        int(sig["ci"]), (sig["action"] == "BUY"), float(sig["target"]),
        float(sig["sl_dist"]), float(sig["score"]),
        float(cfg.TP_MULT), bool(cfg.PARTIAL_TP_ENABLED),
        float(cfg.PARTIAL_TP_R), float(cfg.PARTIAL_TP_PCT),
        bool(use_beesc and cfg.BE_ESCAPE_ENABLED),
        float(cfg.BE_ESCAPE_MOVE_R), float(cfg.BE_ESCAPE_MIN_PROFIT_R),
        float(cfg.BE_ESCAPE_MFE_GUARD_R),
        bool(use_apex), bool(use_topo), float(cfg.TOPO_DIV_THRESHOLD),
        float(cfg.MAKER_FEE), float(cfg.TAKER_FEE),
    )
    if not filled:
        return None
    return {
        "R": float(R_val), "mfe_R": float(mfe_R), "mae_R": float(mae_R),
        "reason": _REASON_CODES.get(int(rcode), "End"),
        "entry_ci": int(eci), "ts": sig["ts"],
    }


def verify_axis6_signals_rules_sizing(assets: Dict[str, Dict], cfg: AuditConfig,
                                      sub_data: Dict[str, pd.DataFrame]) -> Dict:
    sigs = _collect_signals(assets, cfg, causal_mode=False)
    buy_6h, sell_6h = [], []
    scores, r_out, kellys, maes_raw, sl_dists = [], [], [], [], []
    kept_r, rej_r = [], []
    clipped_cnt = 0

    for s in sigs:
        if s["sl_clipped"]:
            clipped_cnt += 1
        ad = assets[s["sym"]]
        ci = s["ci"]
        if ci + 6 < len(ad["closes"]):
            ret6 = (ad["closes"][ci + 6] - ad["closes"][ci]) / ad["closes"][ci]
            (buy_6h if s["action"] == "BUY" else sell_6h).append(ret6 if s["action"] == "BUY" else -ret6)
        out = _eval_trade_outcome(ad, s, cfg)
        if out is not None:
            if s["gauge_pass"] and s["rule_pass"]:
                scores.append(s["score"])
                r_out.append(out["R"])
                kellys.append(s["kelly"])
                maes_raw.append(out["mae_R"] * s["sl_dist"] / s["price"])
                sl_dists.append(s["sl_raw"] / s["price"])
            if s["gauge_pass"]:
                (kept_r if s["rule_pass"] else rej_r).append(out["R"])

    # Score quartile monotonicity
    mono = {}
    if len(scores) >= 40:
        qs = np.quantile(scores, [0.25, 0.50, 0.75])
        q_bins = np.digitize(scores, qs)
        for qb in range(4):
            grp = [r_out[i] for i in range(len(r_out)) if q_bins[i] == qb]
            mono[f"Q{qb+1}"] = float(np.mean(grp)) if grp else 0.0

    # compute_signal_strength behavior with MIN_SCORE = -3
    lo = float(cfg.MIN_SCORE)
    hi = lo * 2.5
    strength_vals = [float(np.clip((sc - lo) / max(hi - lo, 1e-9), 0.0, 1.0)) for sc in scores]

    # TF-Unified check on 1h vs 5m sub_data
    tf_ratios_e = []
    for sym, sdf in list(sub_data.items())[:15]:
        if sym not in assets:
            continue
        lr_sub = np.diff(np.log(np.maximum(sdf["Close"].values, 1e-12)))
        e_sub = float(np.std(lr_sub)) if len(lr_sub) > 10 else 0.0
        e_1h = float(np.mean(assets[sym]["E_therm"][assets[sym]["train_end"]:]))
        if e_sub > 1e-9:
            tf_ratios_e.append(e_1h / (e_sub * np.sqrt(12.0)))

    return {
        "axis": "Axis 6: Signals, Score, RuleFilter, Stop, Kelly & TF-Unified",
        "total_raw_signals": len(sigs),
        "buy_6h_mean_ret": float(np.mean(buy_6h)) if buy_6h else 0.0,
        "sell_6h_mean_ret": float(np.mean(sell_6h)) if sell_6h else 0.0,
        "score_quartile_mean_R": mono,
        "spearman_score_vs_R": float(spearmanr(scores, r_out).statistic or 0.0) if len(scores) > 20 else 0.0,
        "spearman_kelly_vs_R": float(spearmanr(kellys, r_out).statistic or 0.0) if len(kellys) > 20 else 0.0,
        "spearman_sl_raw_vs_realized_mae": float(spearmanr(sl_dists, maes_raw).statistic or 0.0) if len(sl_dists) > 20 else 0.0,
        "sl_clipped_pct": 100.0 * clipped_cnt / max(len(sigs), 1),
        "signal_strength_mean": float(np.mean(strength_vals)) if strength_vals else 0.0,
        "rule_filter_kept_n": len(kept_r),
        "rule_filter_kept_mean_R": float(np.mean(kept_r)) if kept_r else 0.0,
        "rule_filter_rejected_n": len(rej_r),
        "rule_filter_rejected_mean_R": float(np.mean(rej_r)) if rej_r else 0.0,
        "tf_unified_1h_over_5m_sqrt12_ratio": float(np.mean(tf_ratios_e)) if tf_ratios_e else 0.0,
        "verdict": _verdict(
            (np.mean(kept_r) if kept_r else 0.0) >= (np.mean(rej_r) if rej_r else 0.0),
            warn=(len(strength_vals) > 0 and np.std(strength_vals) < 1e-6),
        ),
        "note": (
            f"SignalStrength pinned at {np.mean(strength_vals):.2f} (because hi=2.5*MIN_SCORE<lo); "
            f"RuleFilter kept R={np.mean(kept_r) if kept_r else 0:.3f} vs rejected R={np.mean(rej_r) if rej_r else 0:.3f}."
        ),
    }


def verify_axis7_causality_walkforward(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    # 1) Geometry look-ahead check (block vs causal)
    v_q20_agree = []
    for sym, ad in assets.items():
        tr = ad["train_end"]
        b1 = ad["V"][tr:] < ad["V_q20"]
        b2 = ad["V_causal"][tr:] < ad["Vc_q20"]
        v_q20_agree.append(float(np.mean(b1 == b2) * 100.0))

    sigs_bot = _collect_signals(assets, cfg, causal_mode=False)
    sigs_csl = _collect_signals(assets, cfg, causal_mode=True)

    keys_bot = {(s["sym"], s["ci"], s["action"]) for s in sigs_bot if s["gauge_pass"] and s["rule_pass"]}
    keys_csl = {(s["sym"], s["ci"], s["action"]) for s in sigs_csl if s["gauge_pass"] and s["rule_pass"]}
    overlap = 100.0 * len(keys_bot & keys_csl) / max(len(keys_bot | keys_csl), 1)

    res_bot = [o["R"] for s in sigs_bot if s["gauge_pass"] and s["rule_pass"]
               for o in [_eval_trade_outcome(assets[s["sym"]], s, cfg)] if o is not None]
    res_csl_pairs = [(s["ts"], o["R"]) for s in sigs_csl if s["gauge_pass"] and s["rule_pass"]
                     for o in [_eval_trade_outcome(assets[s["sym"]], s, cfg)] if o is not None]
    res_csl = [r for _, r in res_csl_pairs]

    # Walk-Forward 3 chronological thirds on strictly causal trades
    wf = {}
    if len(res_csl_pairs) >= 15:
        res_csl_pairs.sort(key=lambda x: x[0])
        chunks = np.array_split(np.array([r for _, r in res_csl_pairs]), 3)
        for idx_c, ch in enumerate(chunks):
            mu = float(np.mean(ch))
            sd = float(np.std(ch, ddof=1)) if len(ch) > 1 else 0.0
            wf[f"Period_{idx_c+1}"] = {
                "n": int(len(ch)),
                "win_rate": float(np.mean(ch > 0)),
                "mean_R": mu,
                "sharpe": float(mu / sd * np.sqrt(len(ch))) if sd > 1e-9 else 0.0,
            }

    return {
        "axis": "Axis 7: Causality, Look-Ahead Audit & Walk-Forward",
        "V_lt_Vq20_bot_vs_causal_agreement_pct": float(np.mean(v_q20_agree)),
        "accepted_signal_overlap_pct": overlap,
        "bot_mean_R": float(np.mean(res_bot)) if res_bot else 0.0,
        "strictly_causal_mean_R": float(np.mean(res_csl)) if res_csl else 0.0,
        "walk_forward_thirds": wf,
        "verdict": _verdict(
            overlap >= 85.0 and all(v["mean_R"] > 0 for v in wf.values()),
            warn=(overlap < 85.0 or not wf),
        ),
    }


def _summarize_r(r_list: List[float]) -> Dict:
    if not r_list:
        return {"n": 0, "win_rate": 0.0, "mean_R": 0.0, "pf": 0.0, "sharpe_per_trade": 0.0, "p_val": 1.0}
    arr = np.asarray(r_list, dtype=np.float64)
    wins = arr[arr > 0]
    losses = arr[arr <= 0]
    pf = float(wins.sum() / abs(losses.sum())) if len(losses) and len(wins) else (99.0 if len(wins) else 0.0)
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    t_res = ttest_1samp(arr, 0.0) if len(arr) > 2 and sd > 1e-12 else None
    return {
        "n": int(len(arr)),
        "win_rate": float(np.mean(arr > 0)),
        "mean_R": mu,
        "pf": pf,
        "sharpe_per_trade": float(mu / sd) if sd > 1e-12 else 0.0,
        "p_val": float(t_res.pvalue) if t_res is not None else 1.0,
    }


def verify_axis8_benchmarks_ablation(assets: Dict[str, Dict], cfg: AuditConfig) -> Dict:
    sigs = _collect_signals(assets, cfg, causal_mode=True)

    full_r = []
    pure_z_r = []
    no_gauge_r = []
    no_rule_r = []
    no_apex_r = []
    no_topo_r = []
    no_beesc_r = []

    sym_list = list(assets.keys())
    buy_share = float(np.mean([s["action"] == "BUY" for s in sigs])) if sigs else 0.8

    for s in sigs:
        ad = assets[s["sym"]]
        o_full = _eval_trade_outcome(ad, s, cfg, use_apex=True, use_topo=True, use_beesc=True)
        if o_full is None:
            continue
        pure_z_r.append(o_full["R"])
        if s["rule_pass"]:
            no_gauge_r.append(o_full["R"])
        if s["gauge_pass"]:
            no_rule_r.append(o_full["R"])
        if s["gauge_pass"] and s["rule_pass"]:
            full_r.append(o_full["R"])
            o_na = _eval_trade_outcome(ad, s, cfg, use_apex=False, use_topo=True, use_beesc=True)
            o_nt = _eval_trade_outcome(ad, s, cfg, use_apex=True, use_topo=False, use_beesc=True)
            o_nb = _eval_trade_outcome(ad, s, cfg, use_apex=True, use_topo=True, use_beesc=False)
            if o_na: no_apex_r.append(o_na["R"])
            if o_nt: no_topo_r.append(o_nt["R"])
            if o_nb: no_beesc_r.append(o_nb["R"])

    # Random Entry Monte Carlo matching trade count
    rng = np.random.default_rng(cfg.seed)
    n_target = max(min(len(full_r), 300), 30)
    mc_means = []
    if sym_list and full_r:
        for _ in range(cfg.N_MC):
            draw_r = []
            for _j in range(n_target):
                sym = sym_list[int(rng.integers(0, len(sym_list)))]
                ad = assets[sym]
                tr = ad["train_end"]
                hi_fi = len(ad["score"]) - 8
                if hi_fi <= tr + 1:
                    continue
                fi = int(rng.integers(tr + 1, hi_fi))
                ci = ad["feat_start"] + fi
                p = float(ad["closes"][ci])
                act = "BUY" if rng.random() < buy_share else "SELL"
                sl_d = min(1.5 * max(float(ad["E_therm"][fi]), 1e-4) * p, p * cfg.MAX_SL_FRAC * cfg.SL_WIDEN_MULT)
                pseudo = {
                    "sym": sym, "ci": ci, "fi": fi, "ts": ad["timestamps"][ci],
                    "action": act, "score": 3.0, "price": p, "target": p * (1 - 1e-4 if act == "BUY" else 1 + 1e-4),
                    "sl_dist": sl_d,
                }
                o = _eval_trade_outcome(ad, pseudo, cfg, use_apex=True, use_topo=True, use_beesc=True)
                if o is not None:
                    draw_r.append(o["R"])
            if draw_r:
                mc_means.append(float(np.mean(draw_r)))

    mc_mean = float(np.mean(mc_means)) if mc_means else 0.0
    full_sum = _summarize_r(full_r)
    mc_p = float(np.mean(np.array(mc_means) >= full_sum["mean_R"])) if mc_means else 1.0

    return {
        "axis": "Axis 8: Truth Benchmarks & Leave-One-Out Ablation",
        "full_physics": full_sum,
        "pure_zscore_baseline": _summarize_r(pure_z_r),
        "random_mc_mean_R": mc_mean,
        "random_mc_p_val": mc_p,
        "ablation_no_gauge": _summarize_r(no_gauge_r),
        "ablation_no_rule_filter": _summarize_r(no_rule_r),
        "ablation_no_apex": _summarize_r(no_apex_r),
        "ablation_no_topo": _summarize_r(no_topo_r),
        "ablation_no_beesc": _summarize_r(no_beesc_r),
        "verdict": _verdict(full_sum["mean_R"] > mc_mean and mc_p < 0.05,
                            warn=(full_sum["mean_R"] > 0 and mc_p >= 0.05)),
    }


# ═════════════════════════════════════════════════════════════════════════════
# § 6  Reporting & CLI Entrypoint
# ═════════════════════════════════════════════════════════════════════════════

def print_report(rep: Dict) -> None:
    sep = "═" * 78
    print(f"\n{sep}")
    print("  QTT STANDALONE PHYSICS VERIFICATION REPORT")
    print(f"  Assets: {rep['meta']['n_assets']} | Sub-bar files: {rep['meta']['n_sub_assets']} | "
          f"TF: {rep['meta']['timeframe']} | Window: {rep['meta']['history_days']}d")
    print(sep)
    for k, sec in rep["axes"].items():
        v = sec.get("verdict") or sec.get("scale_collapse_verdict") or "?"
        print(f"\n▶ {sec['axis']}   [{v}]")
        for sk, sv in sec.items():
            if sk in ("axis", "verdict", "scale_collapse_verdict"):
                continue
            print(f"   • {sk}: {sv}")
    print(f"\n{sep}\n")


def main() -> None:
    p = argparse.ArgumentParser(description="Standalone Physics Verifier for QTT")
    p.add_argument("--cache-dir", default="market_data_cache")
    p.add_argument("--out-dir", default="physics_audit_out")
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--history-days", type=int, default=180)
    p.add_argument("--max-assets", type=int, default=0)
    p.add_argument("--capital", type=float, default=20.06)
    p.add_argument("--enable-sell", action="store_true")
    p.add_argument("--sell-gauge-pct", type=float, default=0.95)
    p.add_argument("--sl-widen-mult", type=float, default=0.8)
    p.add_argument("--partial-tp-r", type=float, default=3.0)
    p.add_argument("--rule-filter", action="store_true")
    p.add_argument("--rule-min-score", type=int, default=3)
    p.add_argument("--be-escape", action="store_true")
    p.add_argument("--be-escape-move-r", type=float, default=0.3)
    p.add_argument("--be-escape-min-profit-r", type=float, default=0.1)
    p.add_argument("--no-be-escape-ema", action="store_true")
    p.add_argument("--n-perm", type=int, default=1000)
    p.add_argument("--n-mc", type=int, default=150)
    p.add_argument("--no-numba", action="store_true")
    p.add_argument("--workers", type=int, default=0)
    args = p.parse_args()

    cfg = AuditConfig(
        cache_dir=args.cache_dir, out_dir=args.out_dir,
        timeframe=args.timeframe, history_days=args.history_days,
        max_assets=args.max_assets, capital=args.capital,
        ENABLE_SELL=args.enable_sell,
        GAUGE_PERCENTILE_SELL=(args.sell_gauge_pct if args.sell_gauge_pct <= 1.0 else 0.0),
        SL_WIDEN_MULT=args.sl_widen_mult, PARTIAL_TP_R=args.partial_tp_r,
        RULE_FILTER_ENABLED=args.rule_filter, RULE_MIN_SCORE=args.rule_min_score,
        BE_ESCAPE_ENABLED=args.be_escape, BE_ESCAPE_MOVE_R=args.be_escape_move_r,
        BE_ESCAPE_MIN_PROFIT_R=args.be_escape_min_profit_r,
        BE_ESCAPE_REQUIRE_EMA=(not args.no_be_escape_ema),
        N_PERM=args.n_perm, N_MC=args.n_mc, use_numba=(not args.no_numba),
        workers=args.workers,
    )

    cfg.TF_SECONDS = _parse_tf_seconds(cfg.timeframe)
    cfg.TF_HOURS = cfg.TF_SECONDS / 3600.0
    cfg.TF_SCALE = 3600.0 / max(cfg.TF_SECONDS, 1)
    cfg.N = max(6, int(np.ceil(cfg.N_HOURS / cfg.TF_HOURS)))
    cfg.W = max(10, int(np.ceil(cfg.W_HOURS / cfg.TF_HOURS)))
    cfg.L = max(5, int(np.ceil(cfg.L_HOURS / cfg.TF_HOURS)))
    cfg.ADV_BARS = max(1, int(round(cfg.ADV_HOURS / cfg.TF_HOURS)))

    t0 = time.time()
    main_data, sub_data = load_cached_universe(cfg)
    if not main_data:
        raise SystemExit(f"No parquet files found in '{cfg.cache_dir}' for tf={cfg.timeframe}")

    if cfg.use_numba and _NUMBA_OK:
        _tw = time.time()
        _warmup_audit_numba()
        print(f"[Turbo] Numba kernels warm in {time.time() - _tw:.2f}s")

    n_w = cfg.workers or min(12, max(4, os.cpu_count() or 4))
    assets = {}
    if n_w > 1 and len(main_data) > 1:
        def _proc(sym):
            return sym, compute_asset_physics(sym, main_data[sym], cfg, sub_df=sub_data.get(sym))
        with ThreadPoolExecutor(max_workers=min(n_w, len(main_data))) as ex:
            for sym, ad in ex.map(_proc, list(main_data.keys())):
                if ad is not None:
                    assets[sym] = ad
    else:
        for sym, df in main_data.items():
            ad = compute_asset_physics(sym, df, cfg, sub_df=sub_data.get(sym))
            if ad is not None:
                assets[sym] = ad

    if not assets:
        raise SystemExit("All cached assets failed minimum bar/clustering checks.")

    axes = {
        "axis1": verify_axis1_features(assets, cfg),
        "axis2": verify_axis2_quantization(assets, cfg),
        "axis3": verify_axis3_thermodynamics(assets, cfg),
        "axis4": verify_axis4_gauge_geodesic(assets, cfg),
        "axis5": verify_axis5_topology_energy(assets, cfg),
        "axis6": verify_axis6_signals_rules_sizing(assets, cfg, sub_data),
        "axis7": verify_axis7_causality_walkforward(assets, cfg),
        "axis8": verify_axis8_benchmarks_ablation(assets, cfg),
    }

    report = {
        "meta": {
            "n_assets": len(assets), "n_sub_assets": len(sub_data),
            "timeframe": cfg.timeframe, "history_days": cfg.history_days,
            "elapsed_s": round(time.time() - t0, 2),
        },
        "axes": axes,
    }

    os.makedirs(cfg.out_dir, exist_ok=True)
    out_json = os.path.join(cfg.out_dir, "physics_verification_report.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)

    print_report(report)
    print(f"[SAVED] Full JSON report -> {out_json}  (elapsed={report['meta']['elapsed_s']}s)")


if __name__ == "__main__":
    main()
