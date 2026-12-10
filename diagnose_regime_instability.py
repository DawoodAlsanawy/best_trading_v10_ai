#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
diagnose_regime_instability.py
──────────────────────────────
Diagnostic engine for QTT v6.1 multi-period performance instability.
Analyzes `trades_log_*.jsonl` (single long run split into windows, OR multiple
separate period logs) and pinpoints *why* some periods are great and others fail.

Usage:
  1) Split one long backtest log into 30-day windows:
     python3 diagnose_regime_instability.py --log trades_log_backtest.jsonl --window-days 30

  2) Compare multiple separate period runs:
     python3 diagnose_regime_instability.py --logs p1.jsonl p2.jsonl p3.jsonl
"""

import argparse
import json
import os
import sys
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu


FEATURE_COLS = [
    "score", "E_therm", "friction", "gauge_force", "delta_gap",
    "geodesic_accel", "H_over_Hmax", "T_info", "sl_dist_frac", "sl_sigma",
    "rr_design", "ema_slope_against", "dist_from_ema_norm",
    "friction_drag_over_sl", "adv_usd", "mfe_frac", "hold_bars",
    "dynamic_risk", "tri_val",
]


def load_trades_jsonl(path: str, label: Optional[str] = None) -> pd.DataFrame:
    if not os.path.exists(path):
        raise FileNotFoundError(f"Log file not found: {path}")
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if obj.get("_meta"):
                continue
            if label is not None:
                obj["_period_label"] = label
            rows.append(obj)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if "entry_time" in df.columns:
        df["entry_dt"] = pd.to_datetime(df["entry_time"], errors="coerce", utc=True)
        df = df.sort_values("entry_dt").reset_index(drop=True)
    for col in ("net_pnl", "log_return", "mfe_frac", "sl_dist_frac", "sl_sigma",
                "E_therm", "gauge_force", "score", "ema_slope_against",
                "dist_from_ema_norm", "hold_bars", "partial_pnl"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "exit_reason" in df.columns:
        df["exit_cat"] = (
            df["exit_reason"].astype(str)
            .str.split("(").str[0]
            .str.split("=").str[0]
            .str.strip()
        )
    if "sl_dist_initial" in df.columns and "entry_price" in df.columns:
        sl_init = pd.to_numeric(df["sl_dist_initial"], errors="coerce")
        epx = pd.to_numeric(df["entry_price"], errors="coerce")
        df["sl_frac_real"] = (sl_init / epx.replace(0, np.nan)).fillna(df.get("sl_dist_frac"))
    else:
        df["sl_frac_real"] = df.get("sl_dist_frac", np.nan)
    if "mfe_frac" in df.columns and "sl_frac_real" in df.columns:
        df["mfe_R"] = df["mfe_frac"] / df["sl_frac_real"].replace(0, np.nan)
    return df


def assign_time_windows(df: pd.DataFrame, window_days: int) -> pd.DataFrame:
    if "entry_dt" not in df.columns or df["entry_dt"].isna().all():
        df["_period_label"] = "ALL"
        return df
    t0 = df["entry_dt"].min()
    win_idx = ((df["entry_dt"] - t0).dt.total_seconds() // (window_days * 86400)).astype(int)
    labels = {}
    for idx in sorted(win_idx.unique()):
        sub = df[win_idx == idx]
        d_start = sub["entry_dt"].min().strftime("%Y-%m-%d")
        d_end = sub["entry_dt"].max().strftime("%Y-%m-%d")
        labels[idx] = f"W{idx+1:02d} ({d_start}..{d_end})"
    df["_period_label"] = win_idx.map(labels)
    return df


def period_metrics(df: pd.DataFrame) -> Dict:
    n = len(df)
    if n == 0:
        return {"n": 0}
    lrs = df["log_return"].dropna().values
    pnls = df["net_pnl"].dropna().values
    wins = pnls[pnls > 0]
    losses = pnls[pnls <= 0]
    pf = (wins.sum() / abs(losses.sum())) if len(losses) and abs(losses.sum()) > 1e-12 else (
        float("inf") if len(wins) else 0.0
    )
    m_lr = float(np.mean(lrs)) if len(lrs) else 0.0
    s_lr = float(np.std(lrs, ddof=1)) if len(lrs) > 1 else 0.0
    sharpe = (m_lr / s_lr * np.sqrt(252)) if s_lr > 1e-10 else 0.0
    wr = float(np.mean(pnls > 0)) if len(pnls) else 0.0
    cum_lr = float(np.sum(lrs))
    return {
        "n": n,
        "wr": wr,
        "pf": pf,
        "mean_lr": m_lr,
        "sharpe": sharpe,
        "sum_pnl": float(np.sum(pnls)),
        "cum_lr": cum_lr,
        "buy_n": int((df["action"] == "BUY").sum()) if "action" in df else 0,
        "sell_n": int((df["action"] == "SELL").sum()) if "action" in df else 0,
    }


def classify_periods(summary_df: pd.DataFrame) -> pd.DataFrame:
    """Classifies periods into GOOD / AVG / BAD using Sharpe & Mean Log Return."""
    def _cls(row):
        if row["n"] < 5:
            return "TINY"
        if row["sharpe"] >= 1.2 and row["pf"] >= 1.25 and row["mean_lr"] > 0:
            return "GOOD"
        if row["mean_lr"] <= 0 or row["pf"] < 1.0 or row["sharpe"] < 0.0:
            return "BAD"
        return "AVG"
    summary_df["tier"] = summary_df.apply(_cls, axis=1)
    return summary_df


def cohens_d(a: np.ndarray, b: np.ndarray) -> float:
    a = a[np.isfinite(a)]
    b = b[np.isfinite(b)]
    if len(a) < 5 or len(b) < 5:
        return 0.0
    sa = np.var(a, ddof=1)
    sb = np.var(b, ddof=1)
    pooled = np.sqrt(((len(a) - 1) * sa + (len(b) - 1) * sb) / max(len(a) + len(b) - 2, 1))
    if pooled <= 1e-12:
        return 0.0
    return float((np.mean(b) - np.mean(a)) / pooled)


def print_section(title: str) -> None:
    print(f"\n{'═' * 78}")
    print(f"  {title}")
    print(f"{'═' * 78}")


def run_diagnosis(df: pd.DataFrame, min_trades_period: int = 8) -> List[str]:
    findings: List[str] = []

    # ── 1. Period Breakdown ──
    print_section("1) BREAKDOWN BY TIME PERIOD")
    rows = []
    for lbl, grp in df.groupby("_period_label", sort=False):
        m = period_metrics(grp)
        m["period"] = lbl
        rows.append(m)
    p_df = classify_periods(pd.DataFrame(rows))
    for _, r in p_df.iterrows():
        print(
            f"  [{r['tier']:4s}] {r['period']:28s} | n={r['n']:4d} "
            f"(B:{r['buy_n']:3d}/S:{r['sell_n']:3d}) | WR={r['wr']*100:5.1f}% | "
            f"PF={r['pf']:5.2f} | Sharpe={r['sharpe']:+6.2f} | "
            f"E[ln]={r['mean_lr']:+.5f} | PnL=${r['sum_pnl']:+8.2f}"
        )

    good_lbls = set(p_df[p_df["tier"] == "GOOD"]["period"])
    bad_lbls = set(p_df[p_df["tier"] == "BAD"]["period"])

    # Fallback if classification is skewed: use top-third vs bottom-third by mean_lr
    valid_p = p_df[p_df["n"] >= min_trades_period].copy()
    if (not good_lbls or not bad_lbls) and len(valid_p) >= 3:
        valid_p = valid_p.sort_values("mean_lr")
        k = max(1, len(valid_p) // 3)
        bad_lbls = set(valid_p.iloc[:k]["period"])
        good_lbls = set(valid_p.iloc[-k:]["period"])
        print("\n  [Note] Using Top-33% vs Bottom-33% periods for statistical contrast.")

    df_good = df[df["_period_label"].isin(good_lbls)]
    df_bad = df[df["_period_label"].isin(bad_lbls)]

    if len(df_good) < 5 or len(df_bad) < 5:
        print("\n  [Warning] Not enough trades in GOOD vs BAD buckets for deep contrast.")
        return findings

    # ── 2. BUY vs SELL Stability ──
    print_section("2) DIRECTION STABILITY (BUY vs SELL) — GOOD vs BAD PERIODS")
    for act in ("BUY", "SELL"):
        mg = period_metrics(df_good[df_good["action"] == act])
        mb = period_metrics(df_bad[df_bad["action"] == act])
        if mg["n"] == 0 and mb["n"] == 0:
            continue
        print(
            f"  {act:4s} | GOOD: n={mg['n']:4d} WR={mg['wr']*100:5.1f}% PF={mg['pf']:5.2f} E[ln]={mg['mean_lr']:+.5f} "
            f"|| BAD: n={mb['n']:4d} WR={mb['wr']*100:5.1f}% PF={mb['pf']:5.2f} E[ln]={mb['mean_lr']:+.5f}"
        )
        if act == "SELL" and mb["n"] >= 10 and mb["mean_lr"] < -0.002 and mb["pf"] < 0.85:
            findings.append(
                f"SELL trades collapse in BAD periods (PF={mb['pf']:.2f}, E[ln]={mb['mean_lr']:+.5f}). "
                f"Consider tightening --sell-gauge-pct / --sell-require-ema-down or disabling SELL."
            )
        if act == "BUY" and mb["n"] >= 10 and mb["mean_lr"] < -0.002:
            findings.append(
                f"BUY trades degrade in BAD periods (PF={mb['pf']:.2f}, WR={mb['wr']*100:.1f}%). "
                f"Likely fighting a macro downtrend (check EMA slope & volatility)."
            )

    # ── 3. Exit Reason Shift ──
    print_section("3) EXIT REASON DISTRIBUTION & QUALITY (GOOD vs BAD)")
    all_exits = sorted(set(df_good["exit_cat"].dropna()) | set(df_bad["exit_cat"].dropna()))
    for ex in all_exits:
        sg = df_good[df_good["exit_cat"] == ex]
        sb = df_bad[df_bad["exit_cat"] == ex]
        pg = 100.0 * len(sg) / max(len(df_good), 1)
        pb = 100.0 * len(sb) / max(len(df_bad), 1)
        lrg = sg["log_return"].mean() if len(sg) else 0.0
        lrb = sb["log_return"].mean() if len(sb) else 0.0
        print(
            f"  {ex:20s} | GOOD: {pg:5.1f}% (n={len(sg):3d}, μ={lrg:+.5f}) "
            f"|| BAD: {pb:5.1f}% (n={len(sb):3d}, μ={lrb:+.5f})"
        )
        if "Emergency SL" in ex and (pb - pg) > 12.0:
            findings.append(
                f"Emergency SL rate jumps from {pg:.1f}% (GOOD) to {pb:.1f}% (BAD) (+{pb-pg:.1f}pp)."
            )
        if "BEEsc" in ex and lrb < 0 and pb > 15.0:
            findings.append(
                f"BEEsc exits are losing money in BAD periods (μ={lrb:+.5f}, share={pb:.1f}%) — "
                f"fee/slippage drag on --be-escape-min-profit-r 0.0."
            )

    # ── 4. MFE & SL Geometry Diagnosis ──
    print_section("4) MFE & SL GEOMETRY ON LOSING / SL TRADES")
    for tag, sub in (("GOOD", df_good), ("BAD", df_bad)):
        sl_sub = sub[sub["exit_cat"] == "Emergency SL"]
        if len(sl_sub) >= 3 and "mfe_R" in sl_sub.columns:
            mfe_r = sl_sub["mfe_R"].dropna()
            pct_ge_05 = float((mfe_r >= 0.5).mean() * 100) if len(mfe_r) else 0.0
            pct_ge_10 = float((mfe_r >= 1.0).mean() * 100) if len(mfe_r) else 0.0
            pct_ge_15 = float((mfe_r >= 1.5).mean() * 100) if len(mfe_r) else 0.0
            med_sl = float(sl_sub["sl_frac_real"].median() * 100) if "sl_frac_real" in sl_sub else 0.0
            print(
                f"  {tag:4s} SL trades (n={len(sl_sub):3d}) | median SL={med_sl:.2f}% | "
                f"MFE>=0.5R: {pct_ge_05:4.1f}% | >=1.0R: {pct_ge_10:4.1f}% | >=1.5R: {pct_ge_15:4.1f}%"
            )
            if tag == "BAD" and pct_ge_10 > 35.0:
                findings.append(
                    f"In BAD periods, {pct_ge_10:.1f}% of SL losses reached >=+1.0R MFE before reversing! "
                    f"Review --partial-tp-r (currently high?) or trailing/breakeven activation."
                )

    # ── 5. Feature & Market Regime Shift (Cohen's d) ──
    print_section("5) MARKET & FEATURE SHIFT (GOOD vs BAD PERIODS)")
    shifts = []
    for col in FEATURE_COLS:
        if col not in df.columns:
            continue
        va = df_good[col].dropna().values.astype(float)
        vb = df_bad[col].dropna().values.astype(float)
        if len(va) < 8 or len(vb) < 8:
            continue
        d = cohens_d(va, vb)
        try:
            _, pval = mannwhitneyu(va, vb, alternative="two-sided")
        except Exception:
            pval = 1.0
        shifts.append((abs(d), d, pval, col, float(np.median(va)), float(np.median(vb))))
    shifts.sort(reverse=True)
    for _, d, pval, col, med_g, med_b in shifts[:12]:
        sig_s = "***" if pval < 0.001 else ("**" if pval < 0.01 else ("*" if pval < 0.05 else " "))
        print(
            f"  {col:22s} | med_GOOD={med_g:10.4f} | med_BAD={med_b:10.4f} | "
            f"d={d:+6.2f} | p={pval:.4f} {sig_s}"
        )

    # ── 6. Regime Bucket Performance Across ALL Trades ──
    print_section("6) REGIME VULNERABILITY MATRIX (ALL TRADES)")
    regime_checks = [
        ("ema_slope_against", "Trend Alignment", lambda s: np.where(s > 0.5, "Against EMA200", "With EMA200")),
        ("E_therm", "Volatility (E_therm)", lambda s: pd.qcut(s.rank(method="first"), 3, labels=["LowVol", "MidVol", "HighVol"])),
        ("sl_dist_frac", "SL Width", lambda s: pd.qcut(s.rank(method="first"), 3, labels=["TightSL", "MidSL", "WideSL"])),
        ("gauge_force", "Gauge Force", lambda s: pd.qcut(s.rank(method="first"), 3, labels=["LowGauge", "MidGauge", "HighGauge"])),
        ("dist_from_ema_norm", "EMA Extension", lambda s: pd.qcut(s.rank(method="first"), 3, labels=["BelowEMA", "NearEMA", "AboveEMA"])),
    ]
    for col, title, grouper in regime_checks:
        if col not in df.columns or df[col].dropna().nunique() < 2:
            continue
        sub = df.dropna(subset=[col, "log_return"]).copy()
        if len(sub) < 15:
            continue
        try:
            sub["_grp"] = grouper(sub[col])
        except Exception:
            continue
        print(f"\n  [{title}]")
        grp_stats = []
        for gname, gdf in sub.groupby("_grp", observed=False):
            m = period_metrics(gdf)
            grp_stats.append((str(gname), m))
            print(
                f"    {str(gname):16s}: n={m['n']:4d} | WR={m['wr']*100:5.1f}% | "
                f"PF={m['pf']:5.2f} | Sharpe={m['sharpe']:+6.2f} | E[ln]={m['mean_lr']:+.5f}"
            )
        # Detect sharp regime failure
        if len(grp_stats) >= 2:
            worst_n, worst_m = min(grp_stats, key=lambda x: x[1]["mean_lr"])
            best_n, best_m = max(grp_stats, key=lambda x: x[1]["mean_lr"])
            if worst_m["n"] >= 15 and worst_m["mean_lr"] < 0 and (best_m["mean_lr"] - worst_m["mean_lr"]) > 0.004:
                findings.append(
                    f"Strong regime sensitivity in {title}: '{worst_n}' loses (E[ln]={worst_m['mean_lr']:+.5f}, "
                    f"PF={worst_m['pf']:.2f}) vs '{best_n}' (E[ln]={best_m['mean_lr']:+.5f}, PF={best_m['pf']:.2f})."
                )

    # ── 7. Symbol Concentration in BAD Periods ──
    print_section("7) WORST & BEST SYMBOLS IN BAD PERIODS")
    sym_rows = []
    for sym, sgrp in df_bad.groupby("symbol"):
        m = period_metrics(sgrp)
        m["symbol"] = sym
        sym_rows.append(m)
    if sym_rows:
        sdf = pd.DataFrame(sym_rows).sort_values("sum_pnl")
        print("  Worst 5 symbols in BAD periods:")
        for _, r in sdf.head(5).iterrows():
            print(f"    {r['symbol']:14s}: n={r['n']:3d} | WR={r['wr']*100:5.1f}% | PnL=${r['sum_pnl']:+8.2f}")
        print("  Best 5 symbols in BAD periods:")
        for _, r in sdf.tail(5).iloc[::-1].iterrows():
            print(f"    {r['symbol']:14s}: n={r['n']:3d} | WR={r['wr']*100:5.1f}% | PnL=${r['sum_pnl']:+8.2f}")

    # ── 8. Actionable Synthesis ──
    print_section("8) ROOT-CAUSE DIAGNOSIS & TUNING RECOMMENDATIONS")
    if not findings:
        print("  No single dominant regime failure found — check sample size per period or fee drag.")
    else:
        for i, ftxt in enumerate(findings, 1):
            print(f"  {i}. {ftxt}")
    print()
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Diagnose multi-period instability in QTT v6.1 logs.")
    ap.add_argument("--log", default="trades_log_backtest.jsonl",
                    help="Single trades JSONL log to split into time windows")
    ap.add_argument("--logs", nargs="+", default=None,
                    help="Multiple trades JSONL files (each treated as a separate period)")
    ap.add_argument("--window-days", type=int, default=30,
                    help="Window size in days when splitting a single --log (default: 30)")
    ap.add_argument("--min-trades", type=int, default=8,
                    help="Minimum trades per period for ranking (default: 8)")
    args = ap.parse_args()

    if args.logs:
        frames = []
        for lp in args.logs:
            lbl = os.path.basename(lp)
            d = load_trades_jsonl(lp, label=lbl)
            if not d.empty:
                frames.append(d)
        if not frames:
            print("[ERROR] No trades loaded from --logs.", file=sys.stderr)
            return 1
        df = pd.concat(frames, ignore_index=True)
    else:
        df = load_trades_jsonl(args.log)
        if df.empty:
            print(f"[ERROR] No trades found in {args.log}.", file=sys.stderr)
            return 1
        df = assign_time_windows(df, args.window_days)

    print(f"Loaded {len(df):,} trades across {df['_period_label'].nunique()} period(s).")
    run_diagnosis(df, min_trades_period=args.min_trades)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
