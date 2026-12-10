#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
btc_orderbook_scalper.py
────────────────────────
Standalone 1-second BTC/USDT Order-Book & Tape Strength Meter + Auto-Scalper.
Reuses exchange connectivity, rate-limiting, MicroTracker, protective orders,
and position sync blocks from the main QTT v6.1 bot.

Modes:
  paper   : Live market data + 1s terminal dashboard only (no orders sent)
  testnet : Automated 1s scalping on Binance Demo/Testnet
  live    : Automated 1s scalping on Binance Live Futures
"""

import argparse
import importlib.util
import os
import sys
import time
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np


def _load_bot_module(bot_path: str):
    abs_path = os.path.abspath(bot_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Main bot file not found: {abs_path}")
    spec = importlib.util.spec_from_file_location("qtt_main_bot", abs_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {abs_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_main_bot"] = mod
    spec.loader.exec_module(mod)
    return mod


class BTCScalpEngine:
    def __init__(self, bot, exchange, args):
        self.bot = bot
        self.exchange = exchange
        self.args = args
        self.symbol = "BTC/USDT"
        self.mode = args.mode

        # Reuse MicroTracker from main bot
        self.tracker = bot.MicroTracker(alpha_fair=0.20, max_hist=120)

        # Deduplicated 5s tape buffer: (ts_sec, trade_id, side, qty, price)
        self._seen_trade_ids: Deque[str] = deque(maxlen=2000)
        self._seen_trade_set: set = set()
        self._tape_5s: Deque[Tuple[float, str, float, float]] = deque()

        # Smoothed signal strength
        self.strength_1s: float = 0.0
        self.strength_ema: float = 0.0
        self._consec_buy: int = 0
        self._consec_sell: int = 0

        # Active position state (for testnet/live)
        self.pos: Optional[Dict] = None
        self.last_exit_ts: float = 0.0
        self.last_pos_sync_ts: float = 0.0
        self.stats = {"trades": 0, "wins": 0, "losses": 0, "net_pnl": 0.0}

    # ─────────────────────────────────────────────────────────────
    def _ingest_trades(self, raw_trades: List[Dict], now: float) -> List[Dict]:
        new_trades = []
        for t in raw_trades or []:
            tid = str(t.get("id") or f"{t.get('timestamp')}_{t.get('price')}_{t.get('amount')}")
            if tid in self._seen_trade_set:
                continue
            if len(self._seen_trade_ids) == self._seen_trade_ids.maxlen:
                oldest = self._seen_trade_ids.popleft()
                self._seen_trade_set.discard(oldest)
            self._seen_trade_ids.append(tid)
            self._seen_trade_set.add(tid)

            ts_ms = t.get("timestamp")
            ts_s = (float(ts_ms) / 1000.0) if ts_ms else now
            side = str(t.get("side") or "").lower()
            if side not in ("buy", "sell"):
                # Infer taker side from Binance 'm' (isBuyerMaker) if available
                is_maker_buyer = (t.get("info") or {}).get("m")
                if is_maker_buyer is True:
                    side = "sell"
                elif is_maker_buyer is False:
                    side = "buy"
                else:
                    continue
            qty = float(t.get("amount") or 0.0)
            px = float(t.get("price") or 0.0)
            if qty > 0 and px > 0:
                self._tape_5s.append((ts_s, side, qty, px))
                new_trades.append(t)

        cutoff = now - 5.0
        while self._tape_5s and self._tape_5s[0][0] < cutoff:
            self._tape_5s.popleft()
        return new_trades

    # ─────────────────────────────────────────────────────────────
    def compute_metrics(self, ob: Dict, now: float) -> Optional[Dict]:
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        if not bids or not asks:
            return None

        self.tracker.update_book(ob, now=now)
        ms = self.tracker.state(now=now)
        if ms is None:
            return None

        # 1. Top-of-Book Imbalance [-1, +1]
        c_top = float(np.clip(ms.imbalance, -1.0, 1.0))

        # 2. Distance-Weighted Multi-Level Depth Pressure (top N levels)
        n_lvl = min(len(bids), len(asks), int(self.args.depth))
        w_bid = 0.0
        w_ask = 0.0
        raw_bid_20 = 0.0
        raw_ask_20 = 0.0
        for i in range(n_lvl):
            bq = float(bids[i][1])
            aq = float(asks[i][1])
            raw_bid_20 += bq
            raw_ask_20 += aq
            w = float(np.exp(-0.25 * i))
            w_bid += bq * w
            w_ask += aq * w
        c_depth = float((w_bid - w_ask) / (w_bid + w_ask + 1e-12))

        # 3. Order Flow Imbalance (OFI) normalized by top-5 depth
        depth_ref = max(ms.depth_bid_5 + ms.depth_ask_5, 1e-9)
        c_ofi = float(np.tanh((ms.ofi / depth_ref) * 4.0))

        # 4. Signed Tape Delta over last 5s
        buy_vol = sum(q for _, s, q, _ in self._tape_5s if s == "buy")
        sell_vol = sum(q for _, s, q, _ in self._tape_5s if s == "sell")
        tape_tot = buy_vol + sell_vol
        c_tape = float((buy_vol - sell_vol) / (tape_tot + 1e-12)) if tape_tot > 0 else 0.0

        # 5. Micro-Price vs Mid-Price normalized by spread
        c_micro = float(np.tanh(((ms.micro_price - ms.mid) / max(ms.spread, 1e-9)) * 2.0))

        # Combined zero-centered strength in [-100, +100]
        raw = (
            0.15 * c_top
            + 0.25 * c_depth
            + 0.25 * c_ofi
            + 0.25 * c_tape
            + 0.10 * c_micro
        )
        strength_1s = float(np.tanh(raw * 1.6) * 100.0)
        if abs(strength_1s) < 0.05:
            strength_1s = 0.0

        self.strength_1s = strength_1s
        alpha = 0.50  # ~3s EMA
        self.strength_ema = alpha * strength_1s + (1.0 - alpha) * self.strength_ema

        # Update persistence counters
        thr = float(self.args.entry_threshold)
        if self.strength_ema >= thr:
            self._consec_buy += 1
            self._consec_sell = 0
        elif self.strength_ema <= -thr:
            self._consec_sell += 1
            self._consec_buy = 0
        else:
            self._consec_buy = 0
            self._consec_sell = 0

        return {
            "ms": ms,
            "c_top": c_top,
            "c_depth": c_depth,
            "c_ofi": c_ofi,
            "c_tape": c_tape,
            "c_micro": c_micro,
            "raw_bid_20": raw_bid_20,
            "raw_ask_20": raw_ask_20,
            "buy_vol_5s": buy_vol,
            "sell_vol_5s": sell_vol,
            "strength_1s": self.strength_1s,
            "strength_ema": self.strength_ema,
        }

    # ─────────────────────────────────────────────────────────────
    def _sync_startup_position(self) -> None:
        if self.mode == "paper":
            return
        try:
            self.bot.ensure_symbol_setup(
                self.exchange, self.symbol, int(self.args.leverage), margin_mode="isolated"
            )
        except Exception as e:
            self.bot.log.warning(f"[Scalper] setup warning: {e}")

        ex = self.bot._lv_fetch_positions(self.exchange, [self.symbol])
        if ex and self.symbol in ex:
            ep = ex[self.symbol]
            entry = float(ep["entry"])
            side = ep["side"]
            sl_f = float(self.args.sl_bps) * 1e-4
            tp_f = float(self.args.tp_bps) * 1e-4
            sl = entry * (1.0 - sl_f) if side == "BUY" else entry * (1.0 + sl_f)
            tp = entry * (1.0 + tp_f) if side == "BUY" else entry * (1.0 - tp_f)
            self.pos = {
                "action": side,
                "entry": entry,
                "qty": float(ep["qty"]),
                "sl": sl,
                "tp1": tp,
                "sl_dist_initial": abs(entry - sl),
                "entry_ts": time.time(),
                "_sym": self.symbol,
                "adopted": True,
            }
            self.bot._place_protective_orders(self.exchange, self.symbol, self.pos)

    # ─────────────────────────────────────────────────────────────
    def _compute_order_qty(self, price: float) -> float:
        if price <= 0:
            return 0.0
        if self.args.notional > 0:
            notional = float(self.args.notional)
        else:
            cap = float(self.args.capital)
            if cap <= 0:
                try:
                    bal = self.bot._safe_api_call(self.exchange, "fetch_balance", weight=5.0)
                    free_b = float((bal.get("USDT") or {}).get("free") or 0.0)
                    cap = self.bot._lv_wallet_usdt(bal, fallback=free_b)
                except Exception:
                    cap = 15.0
            sl_frac = max(float(self.args.sl_bps) * 1e-4, 1e-4)
            risk_amt = max(cap - 0.15, 0.0) * float(self.args.risk)
            notional = min(risk_amt / sl_frac, cap * float(self.args.leverage))
            notional = max(notional, 5.20) if cap * float(self.args.leverage) >= 5.20 else 0.0
        raw_qty = notional / price
        return float(self.bot._snap_qty(self.exchange, self.symbol, raw_qty))

    # ─────────────────────────────────────────────────────────────
    def _execute_entry(self, action: str, metrics: Dict) -> None:
        ms = metrics["ms"]
        side = "buy" if action == "BUY" else "sell"
        ref_px = ms.ask if action == "BUY" else ms.bid
        qty = self._compute_order_qty(ref_px)
        if qty <= 0 or qty * ref_px < 5.0:
            return

        buf_bps = float(self.args.cross_bps)
        lim_px = ref_px * (1.0 + buf_bps * 1e-4) if action == "BUY" else ref_px * (1.0 - buf_bps * 1e-4)
        try:
            lim_px = float(self.exchange.price_to_precision(self.symbol, lim_px))
        except Exception:
            pass

        try:
            o = self.bot._safe_api_call(
                self.exchange, "create_order", self.symbol, "limit", side, qty, lim_px,
                allow_retry=False, weight=1.0, params={"timeInForce": "IOC"},
            )
            fq = float(o.get("filled") or 0.0)
            fp = float(o.get("average") or o.get("price") or ref_px)
            if fq <= 0.0 and o.get("id"):
                v = self.bot.verify_fill(self.exchange, o["id"], self.symbol, timeout_s=1.0)
                if v and v.get("filled"):
                    fq = float(v.get("qty") or 0.0)
                    fp = float(v.get("avg_price") or fp)
            if fq <= 0.0:
                return

            sl_f = float(self.args.sl_bps) * 1e-4
            tp_f = float(self.args.tp_bps) * 1e-4
            sl = fp * (1.0 - sl_f) if action == "BUY" else fp * (1.0 + sl_f)
            tp = fp * (1.0 + tp_f) if action == "BUY" else fp * (1.0 - tp_f)

            self.pos = {
                "action": action,
                "entry": fp,
                "qty": fq,
                "sl": sl,
                "tp1": tp,
                "sl_dist_initial": abs(fp - sl),
                "entry_ts": time.time(),
                "_sym": self.symbol,
                "leverage": int(self.args.leverage),
                "dyn_risk": float(self.args.risk),
            }
            self.bot._place_protective_orders(self.exchange, self.symbol, self.pos)
        except Exception as e:
            self.bot.log.warning(f"[Scalper] entry failed: {e}")

    # ─────────────────────────────────────────────────────────────
    def _execute_exit(self, reason: str, ref_px: float) -> None:
        if self.pos is None:
            return
        action = self.pos["action"]
        qty = float(self.pos["qty"])
        close_side = "sell" if action == "BUY" else "buy"

        pc = self.bot._lv_exit_precheck(self.exchange, self.symbol, self.pos)
        if pc == "closed":
            self.bot._cancel_all_protective_orders(self.exchange, self.symbol)
            self.pos = None
            self.last_exit_ts = time.time()
            return

        buf_bps = max(25.0, float(self.args.cross_bps) * 2.0)
        lim_px = ref_px * (1.0 + buf_bps * 1e-4) if close_side == "buy" else ref_px * (1.0 - buf_bps * 1e-4)
        try:
            lim_px = float(self.exchange.price_to_precision(self.symbol, lim_px))
        except Exception:
            pass

        filled_px = ref_px
        closed = False
        try:
            o = self.bot._safe_api_call(
                self.exchange, "create_order", self.symbol, "limit", close_side, qty, lim_px,
                allow_retry=False, weight=1.0, params={"timeInForce": "IOC", "reduceOnly": True},
            )
            fq = float(o.get("filled") or 0.0)
            if fq > 0:
                filled_px = float(o.get("average") or o.get("price") or ref_px)
                closed = True
        except Exception:
            closed = False

        if not closed:
            try:
                o2 = self.bot._safe_api_call(
                    self.exchange, "create_order", self.symbol, "market", close_side, qty, None,
                    allow_retry=False, weight=1.0, params={"reduceOnly": True},
                )
                filled_px = float(o2.get("average") or ref_px)
                closed = True
            except Exception as e:
                self.bot.log.error(f"[Scalper] exit failed ({reason}): {e}")
                return

        if closed:
            entry = float(self.pos["entry"])
            gross = ((filled_px - entry) if action == "BUY" else (entry - filled_px)) * qty
            fee = qty * (entry + filled_px) * float(self.bot.CFG.TAKER_FEE)
            net = gross - fee
            self.stats["trades"] += 1
            if net > 0:
                self.stats["wins"] += 1
            else:
                self.stats["losses"] += 1
            self.stats["net_pnl"] += net
            self.bot._cancel_all_protective_orders(self.exchange, self.symbol)
            self.pos = None
            self.last_exit_ts = time.time()

    # ─────────────────────────────────────────────────────────────
    def _manage_auto_trading(self, metrics: Dict, now: float) -> None:
        if self.mode == "paper":
            return

        ms = metrics["ms"]
        if self.pos is not None:
            # Periodic exchange sync (every 10s)
            if now - self.last_pos_sync_ts >= 10.0:
                self.last_pos_sync_ts = now
                ex = self.bot._lv_fetch_positions(self.exchange, [self.symbol])
                if ex is not None and self.symbol not in ex:
                    self.bot._cancel_all_protective_orders(self.exchange, self.symbol)
                    self.pos = None
                    self.last_exit_ts = now
                    return

            act = self.pos["action"]
            px = ms.bid if act == "BUY" else ms.ask
            held_s = now - float(self.pos["entry_ts"])

            if act == "BUY":
                if px <= float(self.pos["sl"]):
                    self._execute_exit("SL", px)
                    return
                if px >= float(self.pos["tp1"]):
                    self._execute_exit("TP", px)
                    return
                if self.strength_ema <= -float(self.args.flip_threshold):
                    self._execute_exit("SignalFlip", px)
                    return
            else:
                if px >= float(self.pos["sl"]):
                    self._execute_exit("SL", px)
                    return
                if px <= float(self.pos["tp1"]):
                    self._execute_exit("TP", px)
                    return
                if self.strength_ema >= float(self.args.flip_threshold):
                    self._execute_exit("SignalFlip", px)
                    return

            if held_s >= float(self.args.max_hold_s):
                self._execute_exit("TimeStop", px)
            return

        # No open position -> evaluate entry
        if (now - self.last_exit_ts) < float(self.args.cooldown_s):
            return
        if ms.spread_bps > float(self.args.max_spread_bps):
            return
        need_sec = int(self.args.confirm_secs)
        if self._consec_buy >= need_sec:
            self._execute_entry("BUY", metrics)
        elif self._consec_sell >= need_sec:
            self._execute_entry("SELL", metrics)

    # ─────────────────────────────────────────────────────────────
    def render_dashboard(self, metrics: Dict, loop_ms: float) -> None:
        ms = metrics["ms"]
        s1 = metrics["strength_1s"]
        se = metrics["strength_ema"]
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        rate_pct = self.bot._rate_usage() * 100.0

        # Build 0-centered bar (41 chars: 20 left, '0' center, 20 right)
        half = 20
        pos_idx = int(round((se / 100.0) * half))
        pos_idx = max(-half, min(half, pos_idx))
        left_chars = ["─"] * half
        right_chars = ["─"] * half
        if pos_idx < 0:
            for k in range(half + pos_idx, half):
                left_chars[k] = "◄"
        elif pos_idx > 0:
            for k in range(0, pos_idx):
                right_chars[k] = "►"
        bar = f"[{''.join(left_chars)}|0|{''.join(right_chars)}]"

        if se >= self.args.entry_threshold:
            zone = "STRONG BUY PRESSURE"
        elif se >= 15.0:
            zone = "MILD BUY BIAS"
        elif se <= -self.args.entry_threshold:
            zone = "STRONG SELL PRESSURE"
        elif se <= -15.0:
            zone = "MILD SELL BIAS"
        else:
            zone = "EQUILIBRIUM (NEUTRAL)"

        lines = [
            "\033[2J\033[H",
            "═" * 74,
            f"  BTC/USDT LIVE ORDER-BOOK SCALPER  |  MODE: {self.mode.upper():7s}  |  {now_str}",
            f"  API Weight: {rate_pct:4.1f}%   |   Loop: {loop_ms:5.1f} ms   |   Refresh: 1.0s",
            "═" * 74,
            f"  Price     : Bid={ms.bid:,.2f}  Ask={ms.ask:,.2f}  Mid={ms.mid:,.2f}",
            f"  Micro/Fair: Micro={ms.micro_price:,.2f}  Fair={ms.fair_price:,.2f}  Spread={ms.spread_bps:.2f} bps",
            f"  Activity  : FastSigma={ms.sigma_fast:.2f} bps   Trades/s={ms.trade_intensity:.1f}   Toxic={ms.toxic_score:.2f}",
            "─" * 74,
            f"  Book Top-5   : Bid={ms.depth_bid_5:8.3f} BTC   |   Ask={ms.depth_ask_5:8.3f} BTC",
            f"  Book Top-{self.args.depth:<2d}  : Bid={metrics['raw_bid_20']:8.3f} BTC   |   Ask={metrics['raw_ask_20']:8.3f} BTC",
            f"  Tape (5s)    : Buy={metrics['buy_vol_5s']:8.3f} BTC   |   Sell={metrics['sell_vol_5s']:8.3f} BTC",
            f"  OFI (delta)  : {ms.ofi:+.4f} BTC",
            "─" * 74,
            f"  Components [-1..+1]: Top={metrics['c_top']:+.2f}  Depth={metrics['c_depth']:+.2f}  "
            f"OFI={metrics['c_ofi']:+.2f}  Tape={metrics['c_tape']:+.2f}  Micro={metrics['c_micro']:+.2f}",
        ]

        if self.mode != "paper":
            lines.append("─" * 74)
            lines.append(
                f"  Session Stats: Trades={self.stats['trades']}  "
                f"W/L={self.stats['wins']}/{self.stats['losses']}  "
                f"NetPnL=${self.stats['net_pnl']:+.4f}"
            )
            if self.pos is not None:
                p_cur = ms.bid if self.pos["action"] == "BUY" else ms.ask
                ent = float(self.pos["entry"])
                upnl = ((p_cur - ent) if self.pos["action"] == "BUY" else (ent - p_cur)) * float(self.pos["qty"])
                held = time.time() - float(self.pos["entry_ts"])
                lines.append(
                    f"  OPEN POS : {self.pos['action']} {self.pos['qty']:.4f} BTC @ {ent:,.2f} | "
                    f"uPnL=${upnl:+.4f} | SL={self.pos['sl']:,.2f} TP={self.pos['tp1']:,.2f} ({held:.0f}s)"
                )
            else:
                lines.append("  OPEN POS : None (waiting for signal threshold)")

        # Bottom Signal Strength block (0 = equilibrium)
        lines.extend([
            "═" * 74,
            f"  SELL (-100)  {bar}  BUY (+100)",
            f"  SIGNAL STRENGTH : {s1:+6.2f}  (1s)   |   {se:+6.2f}  (EMA 3s)   -->  [{zone}]",
            "═" * 74,
        ])
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()

    # ─────────────────────────────────────────────────────────────
    def run(self) -> None:
        self._sync_startup_position()
        while True:
            t0 = time.time()
            try:
                if self.mode != "paper" and getattr(self.bot.CFG, "KILL_SWITCH_ENABLED", True):
                    kill, rsn = self.bot._kill_switch_check_file(
                        self.bot.CFG.KILL_SWITCH_FILE, self.bot.CFG.KILL_SWITCH_SECRET
                    )
                    if kill:
                        if self.pos is not None:
                            self._execute_exit(f"KillSwitch:{rsn}", self.pos["entry"])
                        print(f"\n[KillSwitch] Triggered: {rsn}")
                        break

                ob = self.bot._safe_api_call(
                    self.exchange, "fetch_order_book", self.symbol, limit=int(self.args.depth), weight=2.0, retries=1
                )
                raw_trades = self.bot._safe_api_call(
                    self.exchange, "fetch_trades", self.symbol, limit=40, weight=1.0, retries=1
                )
                now = time.time()
                new_t = self._ingest_trades(raw_trades, now)
                if new_t:
                    self.tracker.update_trades(new_t, now=now)

                metrics = self.compute_metrics(ob, now)
                if metrics is not None:
                    self._manage_auto_trading(metrics, now)
                    loop_ms = (time.time() - t0) * 1000.0
                    self.render_dashboard(metrics, loop_ms)

            except KeyboardInterrupt:
                print("\n[Scalper] Stopped by user.")
                break
            except Exception as e:
                self.bot.log.warning(f"[Scalper] cycle error: {e}")

            elapsed = time.time() - t0
            time.sleep(max(0.0, 1.0 - elapsed))


def main() -> int:
    ap = argparse.ArgumentParser(description="1-Second BTC/USDT Order-Book Strength Meter & Scalper")
    ap.add_argument("--bot-file", default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_2_1h.py",
                    help="Path to main QTT bot file (for reusing API/MicroTracker/protection)")
    ap.add_argument("--mode", choices=["paper", "testnet", "live"], default="paper")
    ap.add_argument("--api-key", default=os.environ.get("BINANCE_API_KEY", ""))
    ap.add_argument("--api-secret", default=os.environ.get("BINANCE_API_SECRET", ""))
    ap.add_argument("--depth", type=int, default=10, choices=[5, 10, 20],
                    help="Order book depth levels (default: 10)")
    ap.add_argument("--leverage", type=int, default=20)
    ap.add_argument("--capital", type=float, default=0.0,
                    help="Override trading capital (0 = fetch wallet from exchange)")
    ap.add_argument("--notional", type=float, default=0.0,
                    help="Fixed order notional USD (0 = size from risk & SL)")
    ap.add_argument("--risk", type=float, default=0.01,
                    help="Risk fraction per scalp trade (default: 0.01 = 1%%)")
    ap.add_argument("--sl-bps", type=float, default=12.0,
                    help="Scalp stop-loss in bps (default: 12.0)")
    ap.add_argument("--tp-bps", type=float, default=20.0,
                    help="Scalp take-profit in bps (default: 20.0)")
    ap.add_argument("--entry-threshold", type=float, default=45.0,
                    help="Signal strength threshold [-100..+100] to enter (default: 45.0)")
    ap.add_argument("--flip-threshold", type=float, default=25.0,
                    help="Opposite signal strength to exit early (default: 25.0)")
    ap.add_argument("--confirm-secs", type=int, default=2,
                    help="Consecutive seconds above threshold before entry (default: 2)")
    ap.add_argument("--max-spread-bps", type=float, default=2.0,
                    help="Max spread in bps allowed for entry (default: 2.0)")
    ap.add_argument("--cross-bps", type=float, default=5.0,
                    help="Marketable limit cross buffer in bps (default: 5.0)")
    ap.add_argument("--max-hold-s", type=float, default=45.0,
                    help="Time-stop in seconds (default: 45.0)")
    ap.add_argument("--cooldown-s", type=float, default=5.0,
                    help="Seconds to wait after exit before next entry (default: 5.0)")
    args = ap.parse_args()

    bot = _load_bot_module(args.bot_file)
    bot._load_dotenv()

    try:
        import ccxt
    except ImportError:
        print("pip install ccxt", file=sys.stderr)
        return 1

    if args.mode in ("testnet", "live"):
        if not args.api_key:
            args.api_key = os.environ.get("BINANCE_API_KEY", "")
        if not args.api_secret:
            args.api_secret = os.environ.get("BINANCE_API_SECRET", "")
        if not args.api_key or not args.api_secret:
            print("[ERROR] --api-key and --api-secret (or .env) required for testnet/live.", file=sys.stderr)
            return 1

    ex_opts = {
        "enableRateLimit": True,
        "options": {"defaultType": "future", "adjustForTimeDifference": True, "recvWindow": 20000},
    }
    if args.mode != "paper":
        ex_opts["apiKey"] = args.api_key
        ex_opts["secret"] = args.api_secret

    exchange = ccxt.binance(ex_opts)
    if args.mode == "testnet":
        exchange.enable_demo_trading(True)

    bot._check_time_sync(exchange)
    exchange.load_markets()

    engine = BTCScalpEngine(bot, exchange, args)
    engine.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
