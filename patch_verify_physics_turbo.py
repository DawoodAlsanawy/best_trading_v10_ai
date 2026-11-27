#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Turbo speed patch for verify_physics_engine.py:
  - Numba @njit kernels for raw features, causal geometry, and full trade/sub-bar simulation
  - Vectorized rolling stats in Axes 3, 4, 5, and signal collection
  - ThreadPoolExecutor parallelism across assets (with main-thread Numba warmup)

Usage:
  python patch_verify_physics_turbo.py --dry-run
  python patch_verify_physics_turbo.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [VERIFY-PHYSICS-TURBO-APPLIED]"


def apply_patch(target_path: str, dry_run: bool = False) -> None:
    if not os.path.exists(target_path):
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[OK] Patch already applied ({PATCH_MARKER} found). Nothing to do.")
        return

    replacements = [
        # ── 1. Marker + ThreadPoolExecutor import ───────────────────────
        (
            "imports & turbo marker",
            r'''from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple''',
            PATCH_MARKER + "\n" + r'''from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple''',
        ),

        # ── 2. Add workers field to AuditConfig ─────────────────────────
        (
            "AuditConfig workers field",
            "    use_numba: bool = True",
            "    use_numba: bool = True\n    workers: int = 0",
        ),

        # ── 3. Add Numba kernels for raw features, causal geom, trade sim ─
        (
            "Numba turbo kernels + _features_raw_unnorm",
            r'''def _features_raw_unnorm(closes, volumes, N):
    lr = np.diff(np.log(np.maximum(closes, 1e-12)))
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
    return raw''',
            r'''@njit(cache=True, nogil=True)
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
    return raw''',
        ),

        # ── 4. Speed up compute_geometry_causal + pass use_numba ────────
        (
            "compute_geometry_causal Numba dispatch",
            r'''def compute_geometry_causal(X: np.ndarray, win: int, eps: float) -> Tuple[np.ndarray, np.ndarray]:
    """Strictly causal trailing rolling version (no future bars inside block)."""
    n, d = X.shape
    C = np.zeros(n, dtype=np.float64)
    V = np.full(n, eps, dtype=np.float64)
    if n < 2:
        return C, V
    diffs = np.linalg.norm(np.diff(X, axis=0), axis=1)
    eye_d = eps * np.eye(d)
    for i in range(1, n):
        s = max(0, i - win + 1)
        chunk = X[s:i + 1]
        if len(chunk) < 2:
            continue
        C[i] = -float(np.mean(diffs[s:i]))
        cov = np.cov(chunk.T)
        V[i] = max(float(np.linalg.det(cov + eye_d)), eps)
    return C, V''',
            r'''def compute_geometry_causal(X: np.ndarray, win: int, eps: float,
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
    return C, V''',
        ),
        (
            "compute_asset_physics pass use_numba to compute_geometry_causal",
            "    C_causal, V_causal = compute_geometry_causal(X, cfg.L, cfg.EPSILON)",
            "    C_causal, V_causal = compute_geometry_causal(X, cfg.L, cfg.EPSILON, use_numba=cfg.use_numba)",
        ),

        # ── 5. Parallelize Axis 2 KMeans check ──────────────────────────
        (
            "verify_axis2_quantization parallel KMeans",
            r'''    for sym, ad in assets.items():
        if ad["fallback_used"]:
            fallbacks += 1
        sq = ad["sym_q"]
        tr = ad["train_end"]
        k = ad["dyn_k"]
        hmax = np.log2(max(k, 2))
        c_tr = np.bincount(sq[:tr], minlength=k).astype(np.float64)
        c_te = np.bincount(sq[tr:], minlength=k).astype(np.float64)
        p_tr = c_tr / max(c_tr.sum(), 1.0)
        p_te = c_te / max(c_te.sum(), 1.0)

        active_pct_tr.append(float(np.mean(c_tr > 0) * 100.0))
        active_pct_te.append(float(np.mean(c_te > 0) * 100.0))
        nz_tr = p_tr[p_tr > 0]
        nz_te = p_te[p_te > 0]
        h_ratios_tr.append(float(-np.sum(nz_tr * np.log2(nz_tr)) / hmax))
        h_ratios_te.append(float(-np.sum(nz_te * np.log2(nz_te)) / hmax))
        js = _js_divergence(p_tr, p_te)
        js_divs.append(js)
        if js > 0.10:
            chi2_fail += 1

        # Compare stationarity with scale-invariant X_std on same K
        x_std = _features_scale_invariant(ad["closes"], ad["volumes"], cfg.N)
        km_s = KMeans(n_clusters=k, n_init=1, max_iter=50, random_state=42).fit(x_std[:tr])
        sq_s = km_s.predict(x_std)
        cs_tr = np.bincount(sq_s[:tr], minlength=k).astype(np.float64)
        cs_te = np.bincount(sq_s[tr:], minlength=k).astype(np.float64)
        er_std_js.append(_js_divergence(cs_tr, cs_te))''',
            r'''    def _one_a2(item):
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
            er_std_js.append(js_s)''',
        ),

        # ── 6. Vectorize Axis 3 forward returns/volatility ──────────────
        (
            "verify_axis3_thermodynamics vectorized forward stats",
            r'''        # OOS forward 6-bar absolute return & volatility conditioned on H & dH
        closes = ad["closes"]
        fs = ad["feat_start"]
        hr = H[tr:] / hmax
        q_lo, q_hi = np.percentile(hr, [30, 70])
        for fi in range(tr, len(H) - 7):
            ci = fs + fi
            if ci + 6 >= len(closes):
                break
            r6 = abs(np.log(closes[ci + 6] / closes[ci]))
            vol6 = float(np.std(np.diff(np.log(closes[ci:ci + 7]))))
            if dH[fi] < -cfg.DH_ENTROPY_THRESHOLD:
                fwd_ret_dh_neg.append(r6)
            elif dH[fi] > cfg.DH_ENTROPY_THRESHOLD:
                fwd_ret_dh_pos.append(r6)
            if H[fi] / hmax <= q_lo:
                fwd_vol_h_lo.append(vol6)
            elif H[fi] / hmax >= q_hi:
                fwd_vol_h_hi.append(vol6)''',
            r'''        # Vectorized OOS forward 6-bar absolute return & volatility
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
            fwd_vol_h_hi.extend(v6_arr[hr_sub >= q_hi].tolist())''',
        ),

        # ── 7. Vectorize Axis 4 efficiency & gauge forward returns ──────
        (
            "verify_axis4_gauge_geodesic vectorized",
            r'''        # Friction vs 6-bar directional travel efficiency
        effs, gams = [], []
        for fi in range(tr, len(gf) - 7):
            ci = fs + fi
            if ci - N < 0 or ci + 6 >= len(closes):
                continue
            net_mv = abs(closes[ci + 6] - closes[ci])
            path_mv = float(np.sum(np.abs(np.diff(closes[ci:ci + 7])))) + 1e-12
            effs.append(net_mv / path_mv)
            gams.append(ad["friction"][fi])

            win_c = closes[max(0, ci - N):ci]
            if len(win_c) < 2:
                continue
            sd_c = float(np.std(win_c))
            if sd_c <= 1e-12:
                continue
            z_dev = (closes[ci] - float(np.mean(win_c))) / sd_c
            if abs(z_dev) < 2.0:
                continue
            fwd_6 = float((closes[ci + 6] - closes[ci]) / closes[ci])
            if z_dev < 0:
                r = fwd_6
                (buy_hi_rets if gf[fi] >= thr_buy else buy_lo_rets).append(r)
            else:
                r = -fwd_6
                (sell_hi_rets if gf[fi] >= thr_sell else sell_lo_rets).append(r)

        if len(effs) > 20:
            corr_eff_gamma.append(float(spearmanr(gams, effs).statistic or 0.0))''',
            r'''        # Vectorized friction efficiency & gauge forward returns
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
                sell_lo_rets.extend((-fwd6[s_lo]).tolist())''',
        ),

        # ── 8. Vectorize Axis 5 topology, energy, TRI, Apex ─────────────
        (
            "verify_axis5_topology_energy vectorized",
            r'''        # Lyapunov vs future volatility + PE vs KE correlation
        fv5, lya_v = [], []
        for fi in range(tr, len(ad["lya"]) - 6):
            ci = fs + fi
            if ci + 5 >= len(closes):
                break
            v5 = float(np.std(np.diff(np.log(closes[ci:ci + 6]))))
            fv5.append(v5)
            lya_v.append(ad["lya"][fi])
            if fi % 5 == 0:
                base_post_abs_rets.append(abs(np.log(closes[ci + 5] / closes[ci])))

            # Topo-Div events
            if fi > tr:
                div_t = (ad["V"][fi] - ad["V"][fi - 1]) / (ad["V"][fi - 1] + 1e-12)
                if div_t > cfg.TOPO_DIV_THRESHOLD and ad["dH"][fi] > 0:
                    topo_total += 1
                    if fi % cfg.L == 0:
                        topo_at_block_boundary += 1
                    topo_post_abs_rets.append(abs(np.log(closes[ci + 5] / closes[ci])))

            # TRI vs directional reversal
            if ci - 3 >= 0:
                prev_dir = np.sign(closes[ci] - closes[ci - 3])
                next_dir = np.sign(closes[ci + 3] - closes[ci])
                is_rev = 1.0 if (prev_dir != 0 and next_dir == -prev_dir) else 0.0
                (tri_hi_rev if ad["tri"][fi] >= 3 else tri_lo_rev).append(is_rev)

        if len(fv5) > 20 and np.std(lya_v) > 1e-12:
            corr_lya_vol.append(float(spearmanr(lya_v, fv5).statistic or 0.0))
        if np.std(ad["PE"][tr:]) > 1e-12 and np.std(ad["KE"][tr:]) > 1e-12:
            corr_pe_ke.append(float(spearmanr(ad["PE"][tr:], ad["KE"][tr:]).statistic or 0.0))

        # Apex accuracy on synthetic profitable bars
        for fi in range(max(tr, 3), len(ad["dF"]) - 7):
            ci = fs + fi
            if ci - 6 < 0 or ci + 6 >= len(closes):
                continue
            sig_v = max(float(ad["E_therm"][fi]), 1e-6)
            sum_df = float(np.sum(ad["dF"][fi - 2:fi + 1]))
            acc_m = float(np.mean(ad["geodesic_accel"][fi - 2:fi + 1]))
            ret_in = (closes[ci] - closes[ci - 6]) / closes[ci - 6]
            if ret_in >= 0.5 * sig_v and sum_df > 0.5 * sig_v and acc_m < 0.3 * sig_v:
                apex_triggers += 1
                if closes[ci + 6] < closes[ci]:
                    apex_reversed_ok += 1''',
            r'''        # Vectorized Lyapunov, Topo-Div, TRI, PE/KE & Apex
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
                    apex_reversed_ok += int(np.sum(closes[ca[ap_m] + 6] < closes[ca[ap_m]]))''',
        ),

        # ── 9. Vectorize _collect_signals ───────────────────────────────
        (
            "_collect_signals vectorized precomputation",
            r'''    for sym, ad in assets.items():
        closes, highs, lows = ad["closes"], ad["highs"], ad["lows"]
        fs = ad["feat_start"]
        tr = ad["train_end"]
        V_arr = ad["V_causal"] if causal_mode else ad["V"]
        V_q20 = ad["Vc_q20"] if causal_mode else ad["V_q20"]
        V_mean = float(np.mean(V_arr[:tr])) + 1e-9

        for fi in range(tr + 1, len(ad["score"])):
            ci = fs + fi
            if ci >= len(closes) - 2:
                break
            p = float(closes[ci])
            win = closes[max(0, ci - cfg.N):ci]
            if len(win) < 2:
                continue
            sd = float(np.std(win))
            if sd <= 1e-12:
                continue
            z_dev = (p - float(np.mean(win))) / sd
            if abs(z_dev) < 2.0:
                continue
            action = "BUY" if z_dev < 0 else "SELL"

            # Recompute score under causal geometry if requested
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

            # Rule features at ci
            rvol24 = float(np.std(np.diff(np.log(np.maximum(closes[ci - 100:ci + 1], 1e-12))))) if ci >= 101 else 0.0
            h20 = float(np.max(highs[ci - 20:ci + 1])) if ci >= 20 else p
            l20 = float(np.min(lows[ci - 20:ci + 1])) if ci >= 20 else p
            d_hi = (p - h20) / p
            s20 = [np.sign(closes[ci - k] - closes[ci - k - 60]) for k in range(20) if ci - k >= 60]
            tfs = float(np.std(s20)) if len(s20) >= 5 else 0.0
            rp = (p - l20) / (h20 - l20 + 1e-12)
            rule_votes = int(rvol24 < q_rvol) + int(d_hi > q_dhi) + int(tfs > q_tfs) + int(rp > q_rp)
            rule_pass = (rule_votes < cfg.RULE_MIN_SCORE) if cfg.RULE_FILTER_ENABLED else True''',
            r'''    for sym, ad in assets.items():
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
            rule_pass = (rule_votes < cfg.RULE_MIN_SCORE) if cfg.RULE_FILTER_ENABLED else True''',
        ),

        # ── 10. Numba-accelerate _eval_trade_outcome ────────────────────
        (
            "_eval_trade_outcome Numba kernel dispatch",
            r'''def _eval_trade_outcome(ad: Dict, sig: Dict, cfg: AuditConfig,
                        use_apex: bool = True, use_topo: bool = True,
                        use_beesc: bool = True) -> Optional[Dict]:
    """Simulate a single signal's fill + exit on bar/subbar grid and return R-multiple."""
    ci0 = sig["ci"]
    n_bars = len(ad["closes"])
    first_bar = ci0 + 1
    if first_bar >= n_bars:
        return None
    action = sig["action"]
    tgt = sig["target"]
    entry_px = None
    entry_ci = -1

    # Stage 1 (1h bar)
    if action == "BUY" and ad["lows"][first_bar] <= tgt:
        entry_px, entry_ci = tgt, first_bar
    elif action == "SELL" and ad["highs"][first_bar] >= tgt:
        entry_px, entry_ci = tgt, first_bar

    # Stage 2 (next 3 bars)
    if entry_px is None:
        p0 = float(ad["closes"][ci0])
        for bar in range(first_bar + 1, min(first_bar + 4, n_bars)):
            fi = bar - ad["feat_start"]
            if fi < 0 or fi >= len(ad["score"]):
                continue
            sb = max(float(ad["E_therm"][fi]), 1e-6)
            pc = float(ad["closes"][bar])
            mv = (pc - p0) if action == "BUY" else (p0 - pc)
            if mv > 0.50 * sb * p0 and ad["score"][fi] >= 0.85 * sig["score"]:
                entry_px, entry_ci = pc, bar
                break

    if entry_px is None:
        return None

    sl_d = sig["sl_dist"]
    if sl_d <= 1e-12:
        return None
    sl = (entry_px - sl_d) if action == "BUY" else (entry_px + sl_d)
    tp = (entry_px + sl_d * cfg.TP_MULT) if action == "BUY" else (entry_px - sl_d * cfg.TP_MULT)
    sh, sl_arr, spm = ad["sub_highs"], ad["sub_lows"], ad["sub_per_main"]
    use_sub = sh is not None and sl_arr is not None and spm >= 2

    partial_taken = False
    partial_R = 0.0
    rem_frac = 1.0
    be_done = False
    mfe_R = 0.0
    mae_R = 0.0
    fee_R = ((cfg.MAKER_FEE + cfg.TAKER_FEE) * entry_px) / sl_d

    for cidx in range(entry_ci + 1, min(entry_ci + 200, n_bars)):
        fi = cidx - ad["feat_start"]
        p = float(ad["closes"][cidx])

        if use_beesc and cfg.BE_ESCAPE_ENABLED and not be_done and mfe_R <= cfg.BE_ESCAPE_MFE_GUARD_R:
            adv = (entry_px - p) if action == "BUY" else (p - entry_px)
            if adv >= cfg.BE_ESCAPE_MOVE_R * sl_d:
                tp = (entry_px + cfg.BE_ESCAPE_MIN_PROFIT_R * sl_d) if action == "BUY" else (
                    entry_px - cfg.BE_ESCAPE_MIN_PROFIT_R * sl_d)
                be_done = True

        if use_sub:
            for j in range(spm):
                hi_s, lo_s = sh[cidx, j], sl_arr[cidx, j]
                if not (np.isfinite(hi_s) and np.isfinite(lo_s)):
                    continue
                if action == "BUY":
                    mfe_R = max(mfe_R, (hi_s - entry_px) / sl_d)
                    mae_R = max(mae_R, (entry_px - lo_s) / sl_d)
                    if cfg.PARTIAL_TP_ENABLED and not partial_taken and not be_done and hi_s >= entry_px + cfg.PARTIAL_TP_R * sl_d:
                        partial_taken = True
                        partial_R += cfg.PARTIAL_TP_PCT * cfg.PARTIAL_TP_R
                        rem_frac -= cfg.PARTIAL_TP_PCT
                    if lo_s <= sl:
                        return {"R": partial_R - rem_frac - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                                "reason": "SL", "entry_ci": entry_ci, "ts": sig["ts"]}
                    if hi_s >= tp:
                        tp_r = ((tp - entry_px) / sl_d)
                        return {"R": partial_R + rem_frac * tp_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                                "reason": "BEEsc" if be_done else "TP", "entry_ci": entry_ci, "ts": sig["ts"]}
                else:
                    mfe_R = max(mfe_R, (entry_px - lo_s) / sl_d)
                    mae_R = max(mae_R, (hi_s - entry_px) / sl_d)
                    if cfg.PARTIAL_TP_ENABLED and not partial_taken and not be_done and lo_s <= entry_px - cfg.PARTIAL_TP_R * sl_d:
                        partial_taken = True
                        partial_R += cfg.PARTIAL_TP_PCT * cfg.PARTIAL_TP_R
                        rem_frac -= cfg.PARTIAL_TP_PCT
                    if hi_s >= sl:
                        return {"R": partial_R - rem_frac - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                                "reason": "SL", "entry_ci": entry_ci, "ts": sig["ts"]}
                    if lo_s <= tp:
                        tp_r = ((entry_px - tp) / sl_d)
                        return {"R": partial_R + rem_frac * tp_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                                "reason": "BEEsc" if be_done else "TP", "entry_ci": entry_ci, "ts": sig["ts"]}
        else:
            hi_s, lo_s = float(ad["highs"][cidx]), float(ad["lows"][cidx])
            if action == "BUY":
                mfe_R = max(mfe_R, (hi_s - entry_px) / sl_d)
                mae_R = max(mae_R, (entry_px - lo_s) / sl_d)
                if lo_s <= sl:
                    return {"R": partial_R - rem_frac - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                            "reason": "SL", "entry_ci": entry_ci, "ts": sig["ts"]}
                if hi_s >= tp:
                    tp_r = ((tp - entry_px) / sl_d)
                    return {"R": partial_R + rem_frac * tp_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                            "reason": "BEEsc" if be_done else "TP", "entry_ci": entry_ci, "ts": sig["ts"]}
            else:
                mfe_R = max(mfe_R, (entry_px - lo_s) / sl_d)
                mae_R = max(mae_R, (hi_s - entry_px) / sl_d)
                if hi_s >= sl:
                    return {"R": partial_R - rem_frac - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                            "reason": "SL", "entry_ci": entry_ci, "ts": sig["ts"]}
                if lo_s <= tp:
                    tp_r = ((entry_px - tp) / sl_d)
                    return {"R": partial_R + rem_frac * tp_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                            "reason": "BEEsc" if be_done else "TP", "entry_ci": entry_ci, "ts": sig["ts"]}

        if use_apex and 3 <= fi < len(ad["dF"]):
            sb = max(float(ad["E_therm"][fi]), 1e-6)
            pnl_f = ((p - entry_px) / entry_px) if action == "BUY" else ((entry_px - p) / entry_px)
            if pnl_f >= 0.5 * sb and float(np.sum(ad["dF"][fi - 2:fi + 1])) > 0.5 * sb:
                am = float(np.mean(ad["geodesic_accel"][fi - 2:fi + 1]))
                if (action == "BUY" and am < 0.3 * sb) or (action == "SELL" and am > -0.3 * sb):
                    cur_r = ((p - entry_px) / sl_d) if action == "BUY" else ((entry_px - p) / sl_d)
                    return {"R": partial_R + rem_frac * cur_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                            "reason": "Apex", "entry_ci": entry_ci, "ts": sig["ts"]}

        if use_topo and 0 < fi < len(ad["V"]):
            dt = (ad["V"][fi] - ad["V"][fi - 1]) / (ad["V"][fi - 1] + 1e-12)
            if dt > cfg.TOPO_DIV_THRESHOLD and ad["dH"][fi] > 0:
                cur_r = ((p - entry_px) / sl_d) if action == "BUY" else ((entry_px - p) / sl_d)
                return {"R": partial_R + rem_frac * cur_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
                        "reason": "Topo", "entry_ci": entry_ci, "ts": sig["ts"]}

    cur_r = ((float(ad["closes"][-1]) - entry_px) / sl_d) if action == "BUY" else (
        (entry_px - float(ad["closes"][-1])) / sl_d)
    return {"R": partial_R + rem_frac * cur_r - fee_R, "mfe_R": mfe_R, "mae_R": mae_R,
            "reason": "End", "entry_ci": entry_ci, "ts": sig["ts"]}''',
            r'''_EMP2D = np.empty((0, 0), dtype=np.float64)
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
    }''',
        ),

        # ── 11. Parallel compute_asset_physics + Numba warmup + --workers
        (
            "CLI --workers arg",
            '    p.add_argument("--no-numba", action="store_true")',
            '    p.add_argument("--no-numba", action="store_true")\n'
            '    p.add_argument("--workers", type=int, default=0)',
        ),
        (
            "main() parallel physics + Numba warmup",
            r'''        N_PERM=args.n_perm, N_MC=args.n_mc, use_numba=(not args.no_numba),
    )''',
            r'''        N_PERM=args.n_perm, N_MC=args.n_mc, use_numba=(not args.no_numba),
        workers=args.workers,
    )''',
        ),
        (
            "main() parallel asset processing",
            r'''    assets = {}
    for sym, df in main_data.items():
        ad = compute_asset_physics(sym, df, cfg, sub_df=sub_data.get(sym))
        if ad is not None:
            assets[sym] = ad''',
            r'''    if cfg.use_numba and _NUMBA_OK:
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
                assets[sym] = ad''',
        ),
    ]

    for name, old, _ in replacements:
        cnt = src.count(old)
        if cnt != 1:
            print(
                f"[ERROR] Hunk '{name}' matched {cnt} times (expected 1). Aborting.",
                file=sys.stderr,
            )
            sys.exit(2)

    patched = src
    for name, old, new in replacements:
        patched = patched.replace(old, new, 1)
        print(f"[PATCH] Applied: {name}")

    if dry_run:
        print("[DRY-RUN] All hunks matched cleanly. No files were modified.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target_path}.bak_{ts}"
    shutil.copy2(target_path, backup_path)
    print(f"[BACKUP] Created: {backup_path}")

    tmp_path = f"{target_path}.patched.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(patched)
        py_compile.compile(tmp_path, doraise=True)
        os.replace(tmp_path, target_path)
        print(f"[SUCCESS] Patched & syntax-verified: {target_path}")
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        print(f"[ERROR] Verification failed, original file untouched: {e}", file=sys.stderr)
        sys.exit(3)


def main():
    parser = argparse.ArgumentParser(description="Apply Numba + Vectorized + Parallel speedups to verify_physics_engine.py")
    parser.add_argument("--target", default="verify_physics_engine.py", help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
