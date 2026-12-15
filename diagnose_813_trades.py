#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
diagnose_813_trades.py
──────────────────────
Forensic script to uncover why a 4h / 90d / --maxcon 1 backtest produced
813 trades in trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py.
"""

import argparse
import json
import os
import sys
from collections import Counter
import pandas as pd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="trades_log_backtest.jsonl")
    ap.add_argument("--bot", default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py")
    args = ap.parse_args()

    if not os.path.exists(args.log):
        print(f"[ERROR] Log not found: {args.log}", file=sys.stderr)
        return 1

    metas = []
    rows = []
    with open(args.log, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if obj.get("_meta"):
                metas.append(obj)
            else:
                rows.append(obj)

    print("=" * 74)
    print(f"1) LOG METADATA & COUNTS ({args.log})")
    print("=" * 74)
    print(f"  _meta headers count : {len(metas)}")
    for i, m in enumerate(metas):
        print(f"    meta[{i}]: tf={m.get('timeframe')} started={m.get('started_at')} mode={m.get('mode')}")
    print(f"  Total trades in log : {len(rows)}")
    if not rows:
        return 0

    df = pd.DataFrame(rows)
    df["entry_dt"] = pd.to_datetime(df["entry_time"], errors="coerce", utc=True)

    print("\n" + "=" * 74)
    print("2) TIME SPAN & CANDLE ALIGNMENT")
    print("=" * 74)
    t_min = df["entry_dt"].min()
    t_max = df["entry_dt"].max()
    span_days = (t_max - t_min).total_seconds() / 86400.0
    print(f"  First trade entry_time : {t_min}")
    print(f"  Last  trade entry_time : {t_max}")
    print(f"  Actual test span       : {span_days:.2f} days")
    print(f"  Unique entry_time vals : {df['entry_time'].nunique()}")

    hours = Counter(df["entry_dt"].dt.hour.dropna().astype(int))
    print(f"  Entry UTC hours dist   : {dict(sorted(hours.items()))}")

    # Same-timestamp clustering
    ts_counts = df["entry_time"].value_counts()
    multi_ts = ts_counts[ts_counts > 1]
    print(f"  Timestamps with >1 trade: {len(multi_ts)} (max={ts_counts.max()} trades at one timestamp)")
    if len(multi_ts) > 0:
        top_ts = multi_ts.index[0]
        print(f"\n  Sample trades sharing exact timestamp '{top_ts}':")
        sub = df[df["entry_time"] == top_ts][["symbol", "action", "entry_ci", "exit_ci", "hold_bars", "exit_reason"]]
        print(sub.head(10).to_string(index=False))

    print("\n" + "=" * 74)
    print("3) HOLD BARS & CONCURRENCY CHECK")
    print("=" * 74)
    if "hold_bars" in df.columns:
        hb = pd.to_numeric(df["hold_bars"], errors="coerce")
        print(f"  hold_bars == 0 : {(hb == 0).sum()} ({(hb == 0).mean()*100:.1f}%)")
        print(f"  hold_bars == 1 : {(hb == 1).sum()} ({(hb == 1).mean()*100:.1f}%)")
        print(f"  hold_bars >= 2 : {(hb >= 2).sum()} ({(hb >= 2).mean()*100:.1f}%)")
        print(f"  min={hb.min()}  median={hb.median()}  max={hb.max()}")

    # Estimate real concurrent open positions via entry_dt + hold_bars * bar_sec
    tf_sec = 14400
    if hours and any(h % 4 != 0 for h in hours):
        tf_sec = 3600
        print("  [ALERT] Entry hours include non-4h hours -> candles look like 1h, not 4h!")
    df_sorted = df.sort_values("entry_dt").reset_index(drop=True)
    events = []
    for _, r in df_sorted.iterrows():
        t0 = r["entry_dt"]
        hb_v = max(0, int(r.get("hold_bars", 0) or 0))
        t1 = t0 + pd.Timedelta(seconds=hb_v * tf_sec)
        events.append((t0, +1))
        events.append((t1, -1))
    events.sort(key=lambda x: (x[0], x[1]))  # closes (-1) before opens (+1) at same timestamp
    cur = 0
    max_conc = 0
    for _, delta in events:
        cur += delta
        if cur > max_conc:
            max_conc = cur
    print(f"  Reconstructed max concurrent open positions: {max_conc}")

    print("\n" + "=" * 74)
    print("4) FIRST 12 TRADES CHRONOLOGICALLY")
    print("=" * 74)
    cols = [c for c in ["entry_time", "symbol", "action", "entry_ci", "exit_ci", "hold_bars", "exit_reason", "net_pnl"] if c in df_sorted.columns]
    print(df_sorted[cols].head(12).to_string(index=False))

    # Quick static check on bot file for maxcon / simulate_portfolio
    if os.path.exists(args.bot):
        print("\n" + "=" * 74)
        print(f"5) STATIC CHECK ON BOT ({args.bot})")
        print("=" * 74)
        with open(args.bot, "r", encoding="utf-8") as bf:
            bsrc = bf.read()
        for needle in [
            "if len(open_pos) >= CFG.MAX_CONCURRENT_ASSETS: continue",
            "if len(df_window) >= min_rows:",
            "current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci)",
        ]:
            print(f"  contains '{needle[:55]}...' : {needle in bsrc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
