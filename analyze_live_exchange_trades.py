#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Binance USDT-M Futures Live Trade Analyzer (Exchange-Truth)
===========================================================
Fetches ALL account income, commissions, funding fees, executions, open
positions, and balances directly from Binance Futures API since a given
start time (default: 2026-12-26 03:00:00 UTC+3 / Yemen local time).
"""

import argparse
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import ccxt
import numpy as np
import pandas as pd


def load_dotenv(path: str = ".env") -> None:
    candidates = [path, os.path.join(os.path.dirname(os.path.abspath(__file__)), path)]
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    for raw in f:
                        line = raw.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, _, v = line.partition("=")
                        k = k.strip()
                        if k.startswith("export "):
                            k = k[7:].strip()
                        v = v.strip().strip('"').strip("'")
                        if k and k not in os.environ:
                            os.environ[k] = v
                break
            except Exception:
                pass


def parse_start_ms(dt_str: str, tz_offset_hours: float) -> Tuple[int, datetime, datetime]:
    tz_local = timezone(timedelta(hours=float(tz_offset_hours)))
    dt_naive = datetime.strptime(dt_str.strip(), "%Y-%m-%d %H:%M:%S")
    dt_local = dt_naive.replace(tzinfo=tz_local)
    dt_utc = dt_local.astimezone(timezone.utc)
    return int(dt_utc.timestamp() * 1000), dt_local, dt_utc


def build_symbol_mapper(exchange) -> Dict[str, str]:
    id_map: Dict[str, str] = {}
    for sym, m in (exchange.markets or {}).items():
        if m.get("linear") and m.get("quote") == "USDT":
            mid = str(m.get("id") or "")
            if mid:
                id_map[mid] = sym
    return id_map


def resolve_ccxt_symbol(raw_id: str, id_map: Dict[str, str], markets: Dict) -> Optional[str]:
    if not raw_id:
        return None
    if raw_id in id_map:
        return id_map[raw_id]
    if raw_id in markets:
        return raw_id
    if raw_id.endswith("USDT"):
        base = raw_id[:-4]
        for cand in (f"{base}/USDT:USDT", f"{base}/USDT"):
            if cand in markets:
                return cand
    return None


def fetch_all_income(exchange, start_ms: int, end_ms: int) -> List[Dict]:
    """Fetch complete Binance Futures /fapi/v1/income history since start_ms."""
    all_rows: List[Dict] = []
    seen = set()
    cur_start = int(start_ms)

    while cur_start <= end_ms:
        params = {"startTime": cur_start, "endTime": end_ms, "limit": 1000}
        rows = exchange.fapiPrivateGetIncome(params)
        if not rows:
            break
        new_added = 0
        last_t = cur_start
        for r in rows:
            t = int(r.get("time") or 0)
            last_t = max(last_t, t)
            key = (
                str(r.get("tranId") or ""),
                t,
                str(r.get("symbol") or ""),
                str(r.get("incomeType") or ""),
                str(r.get("income") or ""),
                str(r.get("tradeId") or ""),
            )
            if key not in seen:
                seen.add(key)
                all_rows.append(r)
                new_added += 1
        if len(rows) < 1000:
            break
        cur_start = last_t + 1 if (last_t > cur_start or new_added == 0) else last_t
        time.sleep(0.08)

    all_rows.sort(key=lambda x: int(x.get("time") or 0))
    return all_rows


def fetch_symbol_trades(exchange, sym: str, since_ms: int, end_ms: int) -> List[Dict]:
    """Lossless pagination over userTrades for a symbol."""
    out: List[Dict] = []
    seen_ids = set()

    # Initial query by time
    chunk = exchange.fetch_my_trades(sym, since=since_ms, limit=1000)
    if not chunk:
        return out
    for t in chunk:
        tid = str(t.get("id") or "")
        ts = int(t.get("timestamp") or 0)
        if ts <= end_ms and tid not in seen_ids:
            seen_ids.add(tid)
            out.append(t)

    # Paginate via fromId if 1000 returned
    while len(chunk) >= 1000:
        last_id = int(chunk[-1]["id"])
        last_ts = int(chunk[-1]["timestamp"] or 0)
        if last_ts > end_ms:
            break
        time.sleep(0.08)
        chunk = exchange.fetch_my_trades(sym, since=None, limit=1000, params={"fromId": last_id + 1})
        if not chunk:
            break
        added = 0
        for t in chunk:
            tid = str(t.get("id") or "")
            ts = int(t.get("timestamp") or 0)
            if ts <= end_ms and tid not in seen_ids:
                seen_ids.add(tid)
                out.append(t)
                added += 1
        if added == 0:
            break

    out.sort(key=lambda x: (int(x.get("timestamp") or 0), int(x.get("id") or 0)))
    return out


def get_asset_usd_rates(exchange) -> Dict[str, float]:
    rates = {"USDT": 1.0, "USDC": 1.0, "FDUSD": 1.0, "BUSD": 1.0}
    try:
        tk = exchange.fetch_ticker("BNB/USDT:USDT")
        p = float(tk.get("last") or 0.0)
        if p > 0:
            rates["BNB"] = p
    except Exception:
        try:
            tk = exchange.fetch_ticker("BNB/USDT")
            p = float(tk.get("last") or 0.0)
            if p > 0:
                rates["BNB"] = p
        except Exception:
            rates["BNB"] = 650.0
    return rates


def reconstruct_round_trips(
    trades_by_sym: Dict[str, List[Dict]],
    funding_events: List[Dict],
    asset_rates: Dict[str, float],
    analysis_start_ms: int,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Reconstruct closed round-trip trades & active open trades using exact
    signed-inventory tracking per (symbol, positionSide).
    Only closed trades with close_ts >= analysis_start_ms are included in closed_trades.
    """
    closed_trades: List[Dict] = []
    open_from_fills: List[Dict] = []

    funding_by_sym: Dict[str, List[Tuple[int, float]]] = defaultdict(list)
    for fe in funding_events:
        sym = fe.get("ccxt_sym")
        if sym:
            funding_by_sym[sym].append((int(fe["time"]), float(fe["usd_val"])))

    def _fee_usd(tr: Dict) -> float:
        fee = tr.get("fee") or {}
        cost = float(fee.get("cost") or 0.0)
        cur = str(fee.get("currency") or "USDT").upper()
        return cost * float(asset_rates.get(cur, 1.0))

    def _is_maker(tr: Dict) -> bool:
        tm = str(tr.get("takerOrMaker") or "").lower()
        if tm == "maker":
            return True
        if tm == "taker":
            return False
        return bool((tr.get("info") or {}).get("maker"))

    for sym, fills in trades_by_sym.items():
        by_pos_side: Dict[str, List[Dict]] = defaultdict(list)
        for tr in fills:
            ps = str((tr.get("info") or {}).get("positionSide") or "BOTH").upper()
            by_pos_side[ps].append(tr)

        for ps, flist in by_pos_side.items():
            flist.sort(key=lambda x: (int(x.get("timestamp") or 0), int(x.get("id") or 0)))
            net_qty = 0.0
            cur: Optional[Dict] = None

            def _init_trade(direction: str, ts_ms: int) -> Dict:
                return {
                    "symbol": sym.split(":")[0],
                    "ccxt_symbol": sym,
                    "position_side": ps,
                    "direction": direction,
                    "open_ts": ts_ms,
                    "close_ts": ts_ms,
                    "entry_qty": 0.0,
                    "entry_cost": 0.0,
                    "entry_fee_usd": 0.0,
                    "entry_fills": 0,
                    "entry_maker_usd": 0.0,
                    "entry_taker_usd": 0.0,
                    "exit_qty": 0.0,
                    "exit_cost": 0.0,
                    "exit_fee_usd": 0.0,
                    "exit_fills": 0,
                    "exit_maker_usd": 0.0,
                    "exit_taker_usd": 0.0,
                    "realized_pnl_exch": 0.0,
                }

            for tr in flist:
                ts_ms = int(tr.get("timestamp") or 0)
                side = str(tr.get("side") or "").lower()
                amt = float(tr.get("amount") or 0.0)
                px = float(tr.get("price") or 0.0)
                if amt <= 0 or px <= 0:
                    continue
                signed_amt = amt if side == "buy" else -amt
                fee_u = _fee_usd(tr)
                rpnl = float((tr.get("info") or {}).get("realizedPnl") or 0.0)
                is_mk = _is_maker(tr)

                # Opening from flat
                if abs(net_qty) <= 1e-10:
                    direction = "BUY" if signed_amt > 0 else "SELL"
                    cur = _init_trade(direction, ts_ms)
                    net_qty = signed_amt
                    notional = amt * px
                    cur["entry_qty"] += amt
                    cur["entry_cost"] += notional
                    cur["entry_fee_usd"] += fee_u
                    cur["entry_fills"] += 1
                    cur["realized_pnl_exch"] += rpnl
                    if is_mk:
                        cur["entry_maker_usd"] += notional
                    else:
                        cur["entry_taker_usd"] += notional
                    continue

                # Same direction -> scaling in
                if (net_qty > 0 and signed_amt > 0) or (net_qty < 0 and signed_amt < 0):
                    net_qty += signed_amt
                    notional = amt * px
                    cur["entry_qty"] += amt
                    cur["entry_cost"] += notional
                    cur["entry_fee_usd"] += fee_u
                    cur["entry_fills"] += 1
                    cur["realized_pnl_exch"] += rpnl
                    if is_mk:
                        cur["entry_maker_usd"] += notional
                    else:
                        cur["entry_taker_usd"] += notional
                    continue

                # Opposite direction -> reducing / closing / flipping
                abs_open = abs(net_qty)
                close_part = min(abs_open, amt)
                rem_part = max(0.0, amt - close_part)
                close_frac = close_part / amt
                close_notional = close_part * px

                cur["exit_qty"] += close_part
                cur["exit_cost"] += close_notional
                cur["exit_fee_usd"] += fee_u * close_frac
                cur["exit_fills"] += 1
                cur["realized_pnl_exch"] += rpnl * close_frac
                cur["close_ts"] = ts_ms
                if is_mk:
                    cur["exit_maker_usd"] += close_notional
                else:
                    cur["exit_taker_usd"] += close_notional

                net_qty += signed_amt

                if abs(net_qty) <= 1e-10 or rem_part > 1e-10:
                    # Finalize closed round-trip
                    if cur["close_ts"] >= analysis_start_ms and cur["entry_qty"] > 0 and cur["exit_qty"] > 0:
                        avg_in = cur["entry_cost"] / cur["entry_qty"]
                        avg_out = cur["exit_cost"] / cur["exit_qty"]
                        gross = cur["realized_pnl_exch"]
                        if abs(gross) < 1e-12:
                            gross = (
                                (avg_out - avg_in) * cur["exit_qty"]
                                if cur["direction"] == "BUY"
                                else (avg_in - avg_out) * cur["exit_qty"]
                            )
                        tot_fee = cur["entry_fee_usd"] + cur["exit_fee_usd"]
                        # Match funding fees accrued during this trade
                        f_sum = sum(
                            fv for ft, fv in funding_by_sym.get(sym, [])
                            if cur["open_ts"] <= ft <= cur["close_ts"]
                        )
                        net = gross - tot_fee + f_sum
                        dur_h = (cur["close_ts"] - cur["open_ts"]) / 3600000.0
                        move_pct = (
                            ((avg_out - avg_in) / avg_in * 100.0)
                            if cur["direction"] == "BUY"
                            else ((avg_in - avg_out) / avg_in * 100.0)
                        )
                        en_mk_pct = cur["entry_maker_usd"] / max(cur["entry_cost"], 1e-12) * 100.0
                        ex_mk_pct = cur["exit_maker_usd"] / max(cur["exit_cost"], 1e-12) * 100.0
                        closed_trades.append({
                            "symbol": cur["symbol"],
                            "direction": cur["direction"],
                            "open_ts": cur["open_ts"],
                            "close_ts": cur["close_ts"],
                            "hold_hours": dur_h,
                            "qty": cur["entry_qty"],
                            "notional_usd": cur["entry_cost"],
                            "avg_entry": avg_in,
                            "avg_exit": avg_out,
                            "move_pct": move_pct,
                            "gross_pnl": gross,
                            "fees_usd": tot_fee,
                            "funding_usd": f_sum,
                            "net_pnl": net,
                            "entry_fills": cur["entry_fills"],
                            "exit_fills": cur["exit_fills"],
                            "entry_maker_pct": en_mk_pct,
                            "exit_maker_pct": ex_mk_pct,
                        })

                    if rem_part > 1e-10:
                        new_dir = "BUY" if net_qty > 0 else "SELL"
                        cur = _init_trade(new_dir, ts_ms)
                        rem_frac = rem_part / amt
                        rem_not = rem_part * px
                        cur["entry_qty"] = rem_part
                        cur["entry_cost"] = rem_not
                        cur["entry_fee_usd"] = fee_u * rem_frac
                        cur["entry_fills"] = 1
                        cur["realized_pnl_exch"] = rpnl * rem_frac
                        if is_mk:
                            cur["entry_maker_usd"] = rem_not
                        else:
                            cur["entry_taker_usd"] = rem_not
                    else:
                        net_qty = 0.0
                        cur = None

            if cur is not None and abs(net_qty) > 1e-10:
                open_from_fills.append({
                    "symbol": cur["symbol"],
                    "direction": cur["direction"],
                    "open_ts": cur["open_ts"],
                    "qty": abs(net_qty),
                    "avg_entry": cur["entry_cost"] / max(cur["entry_qty"], 1e-12),
                    "fees_so_far": cur["entry_fee_usd"] + cur["exit_fee_usd"],
                })

    closed_trades.sort(key=lambda x: x["close_ts"])
    return closed_trades, open_from_fills


def fmt_ts_local(ms: int, tz_offset: float) -> str:
    tz = timezone(timedelta(hours=float(tz_offset)))
    return datetime.fromtimestamp(ms / 1000.0, tz=tz).strftime("%Y-%m-%d %H:%M")


def print_analysis(
    closed_trades: List[Dict],
    income_rows: List[Dict],
    asset_rates: Dict[str, float],
    bal_info: Dict,
    open_positions: List[Dict],
    raw_fills_in_window: List[Dict],
    dt_local: datetime,
    dt_utc: datetime,
    tz_offset: float,
) -> None:
    sep = "═" * 82
    print(f"\n{sep}")
    print("  📊  تحليل صفقات الـ Live مباشرةً من Binance Futures API")
    print(f"  من : {dt_local.strftime('%Y-%m-%d %H:%M:%S')} (UTC{tz_offset:+.0f})  |  {dt_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    print(f"  إلى: {datetime.now(timezone(timedelta(hours=tz_offset))).strftime('%Y-%m-%d %H:%M:%S')} (الآن)")
    print(sep)

    # 1. Balance & Exchange Income Ledger
    print("\n▶ 1. ملخص الحساب وسجل المنصة الرسمي (/fapi/v1/income)")
    print(f"   الرصيد الحالي (Wallet) : ${bal_info['wallet']:,.4f}  |  المتاح (Free): ${bal_info['free']:,.4f}  |  غير محقق: ${bal_info['upnl']:+,.4f}")

    inc_by_type = defaultdict(float)
    for r in income_rows:
        itype = str(r.get("incomeType") or "OTHER")
        amt = float(r.get("income") or 0.0)
        cur = str(r.get("asset") or "USDT").upper()
        usd_v = amt * float(asset_rates.get(cur, 1.0))
        inc_by_type[itype] += usd_v

    rpnl_inc = inc_by_type.get("REALIZED_PNL", 0.0)
    comm_inc = inc_by_type.get("COMMISSION", 0.0)
    fund_inc = inc_by_type.get("FUNDING_FEE", 0.0)
    trf_inc = inc_by_type.get("TRANSFER", 0.0)
    net_ledger = rpnl_inc + comm_inc + fund_inc

    print(f"   إجمالي الربح المحقق (REALIZED_PNL) : ${rpnl_inc:+10,.4f}")
    print(f"   إجمالي العمولات (COMMISSION)       : ${comm_inc:+10,.4f}")
    print(f"   إجمالي التمويل (FUNDING_FEE)       : ${fund_inc:+10,.4f}")
    if abs(trf_inc) > 1e-6:
        print(f"   تحويلات داخلية (TRANSFER)         : ${trf_inc:+10,.4f}")
    print(f"   ─────────────────────────────────────────────────────")
    print(f"   صافي ربح/خسارة التداول على المنصة  : ${net_ledger:+10,.4f}")

    # 2. Execution Maker vs Taker stats
    if raw_fills_in_window:
        tot_vol = sum(float(t.get("cost") or 0.0) for t in raw_fills_in_window)
        mk_vol = sum(
            float(t.get("cost") or 0.0) for t in raw_fills_in_window
            if str(t.get("takerOrMaker") or "").lower() == "maker" or (t.get("info") or {}).get("maker")
        )
        tk_vol = tot_vol - mk_vol
        print(f"\n▶ 2. تدقيق التنفيذ الفعلي (Fills = {len(raw_fills_in_window):,})")
        print(f"   إجمالي حجم التداول (Volume)        : ${tot_vol:,.2f}")
        print(f"   تنفيذ Maker                        : ${mk_vol:,.2f} ({mk_vol/max(tot_vol,1e-9)*100:.1f}%)")
        print(f"   تنفيذ Taker                        : ${tk_vol:,.2f} ({tk_vol/max(tot_vol,1e-9)*100:.1f}%)")

    if not closed_trades:
        print("\n   ⚠ لم تُغلق أي صفقات كاملة منذ هذا التاريخ.")
    else:
        pnls = np.array([t["net_pnl"] for t in closed_trades], dtype=np.float64)
        gross_arr = np.array([t["gross_pnl"] for t in closed_trades], dtype=np.float64)
        fees_arr = np.array([t["fees_usd"] for t in closed_trades], dtype=np.float64)
        wins = pnls[pnls > 0]
        losses = pnls[pnls <= 0]
        pf = (float(wins.sum()) / abs(float(losses.sum()))) if len(losses) > 0 and len(wins) > 0 else (float("inf") if len(wins) > 0 else 0.0)
        wr = len(wins) / len(pnls) * 100.0

        # Drawdown & streaks on cumulative net PnL
        cum = np.cumsum(pnls)
        pk = np.maximum.accumulate(np.insert(cum, 0, 0.0))[1:]
        dd_abs = float(np.max(pk - cum)) if len(cum) else 0.0
        cur_w = cur_l = max_w = max_l = 0
        for p in pnls:
            if p > 0:
                cur_w += 1; cur_l = 0; max_w = max(max_w, cur_w)
            else:
                cur_l += 1; cur_w = 0; max_l = max(max_l, cur_l)

        avg_en_mk = float(np.mean([t["entry_maker_pct"] for t in closed_trades]))
        avg_ex_mk = float(np.mean([t["exit_maker_pct"] for t in closed_trades]))
        med_hold = float(np.median([t["hold_hours"] for t in closed_trades]))
        avg_hold = float(np.mean([t["hold_hours"] for t in closed_trades]))

        print(f"\n▶ 3. إحصاءات الصفقات المغلقة (Round-Trip Trades = {len(closed_trades)})")
        print(f"   نسبة النجاح (Win Rate)             : {wr:.2f}% ({len(wins)} رابحة / {len(losses)} خاسرة)")
        print(f"   عامل الربح (Profit Factor)         : {pf:.3f}")
        print(f"   الربح الإجمالي (قبل العمولات)      : ${gross_arr.sum():+,.4f}")
        print(f"   العمولات المقتطعة لهذه الصفقات     : -${fees_arr.sum():,.4f}")
        print(f"   صافي الربح (الصافي النهائي)        : ${pnls.sum():+,.4f}")
        print(f"   متوسط الصفقة (Expectancy)          : ${pnls.mean():+,.4f}")
        print(f"   متوسط الربح / متوسط الخسارة        : ${wins.mean() if len(wins) else 0:+,.4f} / ${losses.mean() if len(losses) else 0:+,.4f}")
        print(f"   أكبر ربح / أكبر خسارة              : ${pnls.max():+,.4f} / ${pnls.min():+,.4f}")
        print(f"   أقصى تراجع تراكمي (Max DD)         : -${dd_abs:,.4f} | أطول سلسلة ربح/خسارة: {max_w} / {max_l}")
        print(f"   مدة الاحتفاظ (متوسط / وسيط)        : {avg_hold:.2f}h / {med_hold:.2f}h")
        print(f"   نسبة Maker (دخول / خروج)           : {avg_en_mk:.1f}% / {avg_ex_mk:.1f}%")

        # 4. BUY vs SELL
        print("\n▶ 4. أداء الشراء (BUY/Long) مقابل البيع (SELL/Short)")
        for d in ("BUY", "SELL"):
            sub = [t for t in closed_trades if t["direction"] == d]
            if not sub:
                print(f"   {d:5s}: 0 صفقات")
                continue
            sp = np.array([t["net_pnl"] for t in sub])
            swr = np.mean(sp > 0) * 100.0
            print(
                f"   {d:5s}: n={len(sub):3d} | Win={swr:5.1f}% | "
                f"Gross=${sum(t['gross_pnl'] for t in sub):+8.4f} | "
                f"Fee=-${sum(t['fees_usd'] for t in sub):6.4f} | "
                f"Net=${sp.sum():+8.4f} | Avg=${sp.mean():+7.4f}"
            )

        # 5. By Hold Duration
        print("\n▶ 5. الأداء حسب مدة الصفقة (Hold Time)")
        buckets = [
            ("< 1h", lambda h: h < 1.0),
            ("1h - 3h", lambda h: 1.0 <= h <= 3.1),
            ("> 3h", lambda h: h > 3.1),
        ]
        for lbl, fn in buckets:
            sub = [t for t in closed_trades if fn(t["hold_hours"])]
            if not sub:
                continue
            sp = np.array([t["net_pnl"] for t in sub])
            print(f"   {lbl:8s}: n={len(sub):3d} | Win={np.mean(sp>0)*100:5.1f}% | Net=${sp.sum():+8.4f} | Avg=${sp.mean():+7.4f}")

        # 6. Daily breakdown
        print("\n▶ 6. الأداء اليومي (حسب وقت الإغلاق)")
        by_day = defaultdict(list)
        tz_loc = timezone(timedelta(hours=float(tz_offset)))
        for t in closed_trades:
            day_str = datetime.fromtimestamp(t["close_ts"] / 1000.0, tz=tz_loc).strftime("%Y-%m-%d")
            by_day[day_str].append(t)
        for day_str in sorted(by_day.keys()):
            sub = by_day[day_str]
            sp = np.array([t["net_pnl"] for t in sub])
            print(
                f"   {day_str}: n={len(sub):3d} | Win={np.mean(sp>0)*100:5.1f}% | "
                f"Gross=${sum(t['gross_pnl'] for t in sub):+8.4f} | "
                f"Fee=-${sum(t['fees_usd'] for t in sub):6.4f} | Net=${sp.sum():+8.4f}"
            )

        # 7. Top/Bottom Symbols
        by_sym = defaultdict(lambda: [0, 0, 0.0, 0.0])
        for t in closed_trades:
            st = by_sym[t["symbol"]]
            st[0] += 1
            if t["net_pnl"] > 0:
                st[1] += 1
            st[2] += t["net_pnl"]
            st[3] += t["fees_usd"]
        sym_sorted = sorted(by_sym.items(), key=lambda x: x[1][2])
        print("\n▶ 7. أسوأ 10 عملات")
        for s, (cnt, wcnt, npnl, sfee) in sym_sorted[:10]:
            print(f"   {s:14s}: n={cnt:2d} (W={wcnt:2d}) | Net=${npnl:+8.4f} | Fees=-${sfee:6.4f}")
        print("\n▶ 8. أفضل 10 عملات")
        for s, (cnt, wcnt, npnl, sfee) in reversed(sym_sorted[-10:]):
            print(f"   {s:14s}: n={cnt:2d} (W={wcnt:2d}) | Net=${npnl:+8.4f} | Fees=-${sfee:6.4f}")

        # 8. Top 10 Worst Individual Trades
        worst_tr = sorted(closed_trades, key=lambda x: x["net_pnl"])[:10]
        print("\n▶ 9. أسوأ 10 صفقات تفصيلاً")
        for t in worst_tr:
            print(
                f"   {t['symbol']:12s} {t['direction']:4s} | "
                f"{fmt_ts_local(t['open_ts'], tz_offset)} -> {fmt_ts_local(t['close_ts'], tz_offset)} "
                f"({t['hold_hours']:.1f}h) | in={t['avg_entry']:.5f} out={t['avg_exit']:.5f} "
                f"({t['move_pct']:+.2f}%) | Net=${t['net_pnl']:+.4f} Fee=${t['fees_usd']:.4f} "
                f"| Maker={t['entry_maker_pct']:.0f}%/{t['exit_maker_pct']:.0f}%"
            )

    # 9. Open positions currently on exchange
    if open_positions:
        print(f"\n▶ 10. المراكز المفتوحة حالياً على المنصة ({len(open_positions)})")
        for p in open_positions:
            print(
                f"   {p['symbol']:14s} {p['side']:4s} qty={p['qty']} "
                f"entry={p['entry']:.6f} mark={p['mark']:.6f} uPnL=${p['upnl']:+.4f}"
            )
    print(f"\n{sep}\n")


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(description="Analyze Live Binance Futures trades directly from Exchange API.")
    p.add_argument("--api-key", default=os.environ.get("BINANCE_API_KEY", ""))
    p.add_argument("--api-secret", default=os.environ.get("BINANCE_API_SECRET", ""))
    p.add_argument("--since", default="2026-12-26 03:00:00", help="Start datetime 'YYYY-MM-DD HH:MM:SS'")
    p.add_argument("--tz-offset", type=float, default=3.0, help="Timezone offset from UTC in hours (default 3.0 = Yemen)")
    p.add_argument("--lookback-days", type=float, default=7.0, help="Extra fill lookback days to catch entries opened before --since")
    p.add_argument("--testnet", action="store_true", help="Query Binance Futures Demo/Testnet instead of Live")
    p.add_argument("--out-csv", default="live_trades_analysis.csv", help="Save reconstructed round-trip trades CSV")
    args = p.parse_args()

    if not args.api_key or not args.api_secret:
        print("ERROR: Missing BINANCE_API_KEY / BINANCE_API_SECRET (set in .env or pass --api-key / --api-secret).")
        sys.exit(1)

    start_ms, dt_local, dt_utc = parse_start_ms(args.since, args.tz_offset)
    now_ms = int(time.time() * 1000)
    fill_fetch_ms = start_ms - int(float(args.lookback_days) * 86400 * 1000)

    exchange = ccxt.binance({
        "apiKey": args.api_key,
        "secret": args.api_secret,
        "enableRateLimit": True,
        "options": {"defaultType": "future", "adjustForTimeDifference": True, "recvWindow": 20000},
    })
    if args.testnet:
        exchange.enable_demo_trading(True)

    print("[1/4] Loading Binance Futures markets & current balance/positions...")
    exchange.load_markets()
    id_map = build_symbol_mapper(exchange)
    asset_rates = get_asset_usd_rates(exchange)

    bal = exchange.fetch_balance()
    usdt_bal = bal.get("USDT") or {}
    info_bal = bal.get("info") or {}
    wallet_b = float(info_bal.get("totalWalletBalance") or usdt_bal.get("total") or 0.0)
    free_b = float(usdt_bal.get("free") or 0.0)
    upnl_b = float(info_bal.get("totalUnrealizedProfit") or 0.0)
    bal_info = {"wallet": wallet_b, "free": free_b, "upnl": upnl_b}

    open_positions = []
    open_syms = set()
    for pos in exchange.fetch_positions():
        info = pos.get("info") or {}
        amt = float(info.get("positionAmt") or 0.0)
        if abs(amt) > 1e-12:
            sym = str(pos.get("symbol") or "")
            open_syms.add(sym)
            open_positions.append({
                "symbol": sym.split(":")[0],
                "side": "BUY" if amt > 0 else "SELL",
                "qty": abs(amt),
                "entry": float(info.get("entryPrice") or pos.get("entryPrice") or 0.0),
                "mark": float(info.get("markPrice") or pos.get("markPrice") or 0.0),
                "upnl": float(info.get("unRealizedProfit") or pos.get("unrealizedPnl") or 0.0),
            })

    print("[2/4] Fetching exchange income ledger (/fapi/v1/income)...")
    income_rows = fetch_all_income(exchange, start_ms, now_ms)
    income_lookback = fetch_all_income(exchange, fill_fetch_ms, now_ms)

    active_syms = set(open_syms)
    funding_events: List[Dict] = []
    for r in income_lookback:
        raw_id = str(r.get("symbol") or "")
        sym = resolve_ccxt_symbol(raw_id, id_map, exchange.markets)
        if sym:
            active_syms.add(sym)
            if str(r.get("incomeType") or "") == "FUNDING_FEE":
                cur = str(r.get("asset") or "USDT").upper()
                funding_events.append({
                    "ccxt_sym": sym,
                    "time": int(r.get("time") or 0),
                    "usd_val": float(r.get("income") or 0.0) * float(asset_rates.get(cur, 1.0)),
                })

    print(f"[3/4] Fetching trade executions (fetch_my_trades) for {len(active_syms)} active symbols...")
    trades_by_sym: Dict[str, List[Dict]] = {}
    raw_fills_in_window: List[Dict] = []
    for sym in sorted(active_syms):
        try:
            trs = fetch_symbol_trades(exchange, sym, fill_fetch_ms, now_ms)
            if trs:
                trades_by_sym[sym] = trs
                for tr in trs:
                    if int(tr.get("timestamp") or 0) >= start_ms:
                        raw_fills_in_window.append(tr)
        except Exception as e:
            print(f"   [WARN] fetch_my_trades {sym}: {e}")

    print("[4/4] Reconstructing round-trip trades & generating report...")
    closed_trades, _ = reconstruct_round_trips(trades_by_sym, funding_events, asset_rates, start_ms)

    print_analysis(
        closed_trades=closed_trades,
        income_rows=income_rows,
        asset_rates=asset_rates,
        bal_info=bal_info,
        open_positions=open_positions,
        raw_fills_in_window=raw_fills_in_window,
        dt_local=dt_local,
        dt_utc=dt_utc,
        tz_offset=args.tz_offset,
    )

    if closed_trades and args.out_csv:
        df_out = pd.DataFrame(closed_trades)
        df_out["open_time_local"] = [fmt_ts_local(int(t), args.tz_offset) for t in df_out["open_ts"]]
        df_out["close_time_local"] = [fmt_ts_local(int(t), args.tz_offset) for t in df_out["close_ts"]]
        df_out.to_csv(args.out_csv, index=False, encoding="utf-8-sig")
        print(f"💾 تم حفظ تفاصيل الصفقات في: {args.out_csv}")


if __name__ == "__main__":
    main()
