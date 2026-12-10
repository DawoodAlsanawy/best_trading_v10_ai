#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LTC_orderbook_scalper.py (v2 — Ultra-Fast WS-100ms + Cont-Stoikov OFI + Spoof Guard)
─────────────────────────────────────────────────────────────────────────────────────
Standalone real-time LTC/USDT Order-Book & Tape Strength Meter + Auto-Scalper.
- Speed : WebSocket 100ms streams (0% API weight, <5ms loop) with automatic
          Parallel REST fallback if `websockets` is unavailable.
- Accuracy: Price-aware Cont-Stoikov OFI, 2s/8s multi-horizon Tape Delta,
            Distance-Weighted Depth Pressure, and Spoof/Divergence damping.
- Modes : paper (dashboard only) | testnet (Binance Demo) | live (Binance Futures).
"""

import argparse
import asyncio
import importlib.util
import json
import os
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np

try:
    import websockets
    _WS_AVAILABLE = True
except ImportError:
    _WS_AVAILABLE = False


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


class _BinanceWSFeed:
    """Background 100ms WebSocket feed for depth20 + aggTrade (Live & Demo-Testnet)."""

    def __init__(self, mode: str, depth: int = 20):
        self.mode = mode
        self.depth = 20 if depth >= 20 else (10 if depth >= 10 else 5)
        self.lock = threading.Lock()
        self.latest_ob: Optional[Dict] = None
        self.latest_ob_ts: float = 0.0
        self.trades_buf: Deque[Dict] = deque(maxlen=500)
        self.connected_depth: bool = False
        self.connected_trade: bool = False
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []

        if mode == "testnet":
            self.depth_url = f"wss://demo-fstream.binance.com/public/stream?streams=LTCusdt@depth{self.depth}@100ms"
            self.trade_url = "wss://demo-fstream.binance.com/market/stream?streams=LTCusdt@aggTrade"
        else:
            self.depth_url = f"wss://fstream.binance.com/public/stream?streams=LTCusdt@depth{self.depth}@100ms"
            self.trade_url = "wss://fstream.binance.com/market/stream?streams=LTCusdt@aggTrade"

    def start(self) -> None:
        if not _WS_AVAILABLE:
            return
        for name, fn in (("ws-depth", self._run_depth), ("ws-trade", self._run_trade)):
            th = threading.Thread(target=fn, daemon=True, name=name)
            th.start()
            self._threads.append(th)

    def stop(self) -> None:
        self._stop.set()

    def _run_depth(self) -> None:
        asyncio.run(self._ws_loop(self.depth_url, is_depth=True))

    def _run_trade(self) -> None:
        asyncio.run(self._ws_loop(self.trade_url, is_depth=False))

    async def _ws_loop(self, url: str, is_depth: bool) -> None:
        while not self._stop.is_set():
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20, close_timeout=3) as ws:
                    if is_depth:
                        self.connected_depth = True
                    else:
                        self.connected_trade = True
                    while not self._stop.is_set():
                        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                        msg = json.loads(raw)
                        data = msg.get("data", msg)
                        now = time.time()
                        if is_depth:
                            bids_raw = data.get("b") or data.get("bids") or []
                            asks_raw = data.get("a") or data.get("asks") or []
                            if bids_raw and asks_raw:
                                ob = {
                                    "bids": [[float(p), float(q)] for p, q in bids_raw],
                                    "asks": [[float(p), float(q)] for p, q in asks_raw],
                                    "timestamp": int(data.get("T") or data.get("E") or now * 1000),
                                }
                                with self.lock:
                                    self.latest_ob = ob
                                    self.latest_ob_ts = now
                        else:
                            px = float(data.get("p") or 0.0)
                            qty = float(data.get("q") or 0.0)
                            if px > 0 and qty > 0:
                                is_maker_buyer = bool(data.get("m", False))
                                tr = {
                                    "id": str(data.get("a") or data.get("T") or f"{now}_{px}"),
                                    "timestamp": int(data.get("T") or data.get("E") or now * 1000),
                                    "price": px,
                                    "amount": qty,
                                    "side": "sell" if is_maker_buyer else "buy",
                                }
                                with self.lock:
                                    self.trades_buf.append(tr)
            except Exception:
                if is_depth:
                    self.connected_depth = False
                else:
                    self.connected_trade = False
                await asyncio.sleep(1.5)

    def snapshot(self, max_stale_s: float = 3.0) -> Tuple[Optional[Dict], List[Dict], bool]:
        now = time.time()
        with self.lock:
            ob = self.latest_ob if (self.latest_ob is not None and (now - self.latest_ob_ts) <= max_stale_s) else None
            trs = list(self.trades_buf)
            self.trades_buf.clear()
        return ob, trs, (ob is not None)


class LTCScalpEngineV2:
    def __init__(self, bot, exchange, args):
        self.bot = bot
        self.exchange = exchange
        self.args = args
        self.symbol = "LTC/USDT"
        self.mode = args.mode
        self.log_path = f"scalper_trades_{self.mode}.jsonl"

        self.tracker = bot.MicroTracker(alpha_fair=0.25, max_hist=200)
        self._rest_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rest-feed")
        self._ws = _BinanceWSFeed(self.mode, depth=int(args.depth))
        if not args.no_ws:
            self._ws.start()

        # Price-aware Cont-Stoikov OFI state
        self._prev_top: Optional[Tuple[float, float, float, float]] = None
        self._ofi_ema: float = 0.0

        # Multi-horizon tape buffer: (ts_sec, side, qty, px)
        self._seen_trade_ids: Deque[str] = deque(maxlen=4000)
        self._seen_trade_set: set = set()
        self._tape_10s: Deque[Tuple[float, str, float, float]] = deque()

        # Signal state
        self.strength_1s: float = 0.0
        self.strength_ema: float = 0.0
        self._consec_buy: int = 0
        self._consec_sell: int = 0
        self._feed_label: str = "INIT"

        # Position & stats
        self.pos: Optional[Dict] = None
        self.last_exit_ts: float = 0.0
        self.last_pos_sync_ts: float = 0.0
        self.stats = {"trades": 0, "wins": 0, "losses": 0, "net_pnl": 0.0}

    # ─────────────────────────────────────────────────────────────
    def _fetch_market_data(self) -> Tuple[Optional[Dict], List[Dict]]:
        if not self.args.no_ws:
            ob, trs, ws_ok = self._ws.snapshot(max_stale_s=3.0)
            if ws_ok:
                self._feed_label = f"WS-100ms ({'OK' if self._ws.connected_trade else 'DepthOnly'})"
                if not self._ws.connected_trade:
                    try:
                        trs = self.bot._safe_api_call(
                            self.exchange, "fetch_trades", self.symbol, limit=40, weight=1.0, retries=1
                        )
                    except Exception:
                        pass
                return ob, trs

        self._feed_label = "Parallel-REST"
        f_ob = self._rest_pool.submit(
            self.bot._safe_api_call, self.exchange, "fetch_order_book",
            self.symbol, limit=int(self.args.depth), weight=2.0, retries=1,
        )
        f_tr = self._rest_pool.submit(
            self.bot._safe_api_call, self.exchange, "fetch_trades",
            self.symbol, limit=50, weight=1.0, retries=1,
        )
        ob = f_ob.result()
        trs = f_tr.result()
        return ob, trs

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
                m = (t.get("info") or {}).get("m")
                side = "sell" if m is True else ("buy" if m is False else "")
            if side not in ("buy", "sell"):
                continue
            qty = float(t.get("amount") or 0.0)
            px = float(t.get("price") or 0.0)
            if qty > 0 and px > 0:
                self._tape_10s.append((ts_s, side, qty, px))
                new_trades.append(t)

        cutoff = now - 10.0
        while self._tape_10s and self._tape_10s[0][0] < cutoff:
            self._tape_10s.popleft()
        return new_trades

    # ─────────────────────────────────────────────────────────────
    def _compute_cont_ofi(self, bid: float, bid_sz: float, ask: float, ask_sz: float) -> float:
        if self._prev_top is None:
            self._prev_top = (bid, bid_sz, ask, ask_sz)
            return 0.0
        pb, pbs, pa, pas = self._prev_top
        self._prev_top = (bid, bid_sz, ask, ask_sz)

        if bid > pb:
            e_bid = bid_sz
        elif bid == pb:
            e_bid = bid_sz - pbs
        else:
            e_bid = -pbs

        if ask < pa:
            e_ask = ask_sz
        elif ask == pa:
            e_ask = ask_sz - pas
        else:
            e_ask = -pas

        return float(e_bid - e_ask)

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

        # 2. Distance-Weighted Multi-Level Depth Pressure
        n_lvl = min(len(bids), len(asks), int(self.args.depth))
        w_bid = w_ask = raw_bid_n = raw_ask_n = 0.0
        for i in range(n_lvl):
            bq, aq = float(bids[i][1]), float(asks[i][1])
            raw_bid_n += bq
            raw_ask_n += aq
            w = float(np.exp(-0.28 * i))
            w_bid += bq * w
            w_ask += aq * w
        c_depth = float((w_bid - w_ask) / (w_bid + w_ask + 1e-12))

        # 3. Price-Aware Cont-Stoikov OFI
        cont_ofi = self._compute_cont_ofi(ms.bid, ms.bid_size, ms.ask, ms.ask_size)
        self._ofi_ema = 0.55 * cont_ofi + 0.45 * self._ofi_ema
        depth_ref = max(ms.depth_bid_5 + ms.depth_ask_5, 1e-9)
        c_ofi = float(np.tanh((self._ofi_ema / depth_ref) * 5.0))

        # 4. Multi-Horizon Signed Tape Delta (2s burst + 10s sustained)
        b2 = sum(q for t, s, q, _ in self._tape_10s if s == "buy" and t >= now - 2.0)
        s2 = sum(q for t, s, q, _ in self._tape_10s if s == "sell" and t >= now - 2.0)
        b10 = sum(q for _, s, q, _ in self._tape_10s if s == "buy")
        s10 = sum(q for _, s, q, _ in self._tape_10s if s == "sell")
        d2 = (b2 - s2) / (b2 + s2 + 1e-12) if (b2 + s2) > 0 else 0.0
        d10 = (b10 - s10) / (b10 + s10 + 1e-12) if (b10 + s10) > 0 else 0.0
        c_tape = float(0.60 * d2 + 0.40 * d10)

        # 5. Micro-Price Edge
        c_micro = float(np.tanh(((ms.micro_price - ms.mid) / max(ms.spread, 1e-9)) * 2.0))

        raw = 0.12 * c_top + 0.23 * c_depth + 0.25 * c_ofi + 0.30 * c_tape + 0.10 * c_micro

        # Spoof / Divergence Damping: if Book & Tape strongly oppose each other
        book_side = 0.5 * c_depth + 0.5 * c_ofi
        spoof_risk = (book_side * c_tape < 0.0) and (abs(book_side) > 0.25) and (abs(c_tape) > 0.15)
        if spoof_risk:
            raw *= 0.55
            align_tag = "DIVERGENCE/SPOOF_RISK"
        elif (book_side > 0.20 and c_tape > 0.15) or (book_side < -0.20 and c_tape < -0.15):
            align_tag = "ALIGNED"
        else:
            align_tag = "MIXED"

        strength_1s = float(np.tanh(raw * 1.7) * 100.0)
        if abs(strength_1s) < 0.05:
            strength_1s = 0.0

        self.strength_1s = strength_1s
        self.strength_ema = 0.55 * strength_1s + 0.45 * self.strength_ema

        thr = float(self.args.entry_threshold)
        if self.strength_ema >= thr and not spoof_risk:
            self._consec_buy += 1
            self._consec_sell = 0
        elif self.strength_ema <= -thr and not spoof_risk:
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
            "cont_ofi": cont_ofi,
            "raw_bid_n": raw_bid_n,
            "raw_ask_n": raw_ask_n,
            "buy_vol_10s": b10,
            "sell_vol_10s": s10,
            "align_tag": align_tag,
            "spoof_risk": spoof_risk,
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
                "action": side, "entry": entry, "qty": float(ep["qty"]),
                "sl": sl, "tp1": tp, "sl_dist_initial": abs(entry - sl),
                "peak_px": entry, "entry_ts": time.time(), "_sym": self.symbol,
                "adopted": True,
            }
            self.bot._place_protective_orders(self.exchange, self.symbol, self.pos)

    # ─────────────────────────────────────────────────────────────
    def _compute_order_qty(self, price: float) -> float:
        if price <= 0:
            return 0.0
        min_not = 5.5
        try:
            mkt = self.exchange.market(self.symbol)
            cmin = ((mkt.get("limits") or {}).get("cost") or {}).get("min")
            if cmin and float(cmin) > 0:
                min_not = max(min_not, float(cmin) * 1.05)
        except Exception:
            pass

        if self.args.notional > 0:
            notional = max(float(self.args.notional), min_not)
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
            max_not = cap * float(self.args.leverage)
            notional = min(risk_amt / sl_frac, max_not)
            if notional < min_not:
                if max_not >= min_not:
                    notional = min_not
                else:
                    return 0.0
        return float(self.bot._snap_qty(self.exchange, self.symbol, notional / price))

    # ─────────────────────────────────────────────────────────────
    def _execute_entry(self, action: str, metrics: Dict) -> None:
        ms = metrics["ms"]
        side = "buy" if action == "BUY" else "sell"
        ref_px = ms.ask if action == "BUY" else ms.bid
        qty = self._compute_order_qty(ref_px)
        if qty <= 0:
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
                v = self.bot.verify_fill(self.exchange, o["id"], self.symbol, timeout_s=0.8)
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
                "action": action, "entry": fp, "qty": fq, "sl": sl, "tp1": tp,
                "sl_dist_initial": abs(fp - sl), "peak_px": fp,
                "entry_ts": time.time(), "_sym": self.symbol,
                "leverage": int(self.args.leverage), "dyn_risk": float(self.args.risk),
                "entry_strength": float(metrics["strength_ema"]),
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
            if float(o.get("filled") or 0.0) > 0:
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
            try:
                with open(self.log_path, "a", encoding="utf-8") as lf:
                    lf.write(json.dumps({
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "mode": self.mode, "action": action, "entry": entry,
                        "exit": filled_px, "qty": qty, "net_pnl": round(net, 4),
                        "reason": reason, "held_s": round(time.time() - float(self.pos["entry_ts"]), 2),
                        "entry_strength": self.pos.get("entry_strength", 0.0),
                    }) + "\n")
            except Exception:
                pass
            self.bot._cancel_all_protective_orders(self.exchange, self.symbol)
            self.pos = None
            self.last_exit_ts = time.time()

    # ─────────────────────────────────────────────────────────────
    def _manage_auto_trading(self, metrics: Dict, now: float) -> None:
        if self.mode == "paper":
            return

        ms = metrics["ms"]
        if self.pos is not None:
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

            # Optional fast trailing scalp stop
            trail_bps = float(self.args.trail_bps)
            if trail_bps > 0:
                ent = float(self.pos["entry"])
                if act == "BUY":
                    self.pos["peak_px"] = max(float(self.pos.get("peak_px", ent)), px)
                    mfe_bps = (self.pos["peak_px"] - ent) / ent * 1e4
                    if mfe_bps >= trail_bps:
                        new_sl = self.pos["peak_px"] * (1.0 - trail_bps * 1e-4)
                        if new_sl > float(self.pos["sl"]):
                            self.pos["sl"] = new_sl
                else:
                    self.pos["peak_px"] = min(float(self.pos.get("peak_px", ent)), px)
                    mfe_bps = (ent - self.pos["peak_px"]) / ent * 1e4
                    if mfe_bps >= trail_bps:
                        new_sl = self.pos["peak_px"] * (1.0 + trail_bps * 1e-4)
                        if new_sl < float(self.pos["sl"]):
                            self.pos["sl"] = new_sl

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

        half = 20
        pos_idx = max(-half, min(half, int(round((se / 100.0) * half))))
        left_chars = ["─"] * half
        right_chars = ["─"] * half
        if pos_idx < 0:
            for k in range(half + pos_idx, half):
                left_chars[k] = "◄"
        elif pos_idx > 0:
            for k in range(0, pos_idx):
                right_chars[k] = "►"
        bar = f"[{''.join(left_chars)}|0|{''.join(right_chars)}]"

        if se >= self.args.entry_threshold and not metrics["spoof_risk"]:
            zone = "STRONG BUY SIGNAL"
        elif se >= 15.0:
            zone = "MILD BUY BIAS"
        elif se <= -self.args.entry_threshold and not metrics["spoof_risk"]:
            zone = "STRONG SELL SIGNAL"
        elif se <= -15.0:
            zone = "MILD SELL BIAS"
        else:
            zone = "EQUILIBRIUM (NEUTRAL)"

        lines = [
            "\033[2J\033[H",
            "═" * 78,
            f"  LTC/USDT SCALPER v2  |  MODE: {self.mode.upper():7s}  |  Feed: {self._feed_label}",
            f"  Time: {now_str}  |  API Weight: {rate_pct:4.1f}%  |  Loop: {loop_ms:5.1f} ms",
            "═" * 78,
            f"  Price     : Bid={ms.bid:,.2f}  Ask={ms.ask:,.2f}  Mid={ms.mid:,.2f}",
            f"  Micro/Fair: Micro={ms.micro_price:,.2f}  Fair={ms.fair_price:,.2f}  Spread={ms.spread_bps:.2f} bps",
            f"  Activity  : FastSigma={ms.sigma_fast:.2f} bps   Trades/s={ms.trade_intensity:.1f}   Toxic={ms.toxic_score:.2f}",
            "─" * 78,
            f"  Book Top-5   : Bid={ms.depth_bid_5:8.3f} LTC   |   Ask={ms.depth_ask_5:8.3f} LTC",
            f"  Book Top-{self.args.depth:<2d}  : Bid={metrics['raw_bid_n']:8.3f} LTC   |   Ask={metrics['raw_ask_n']:8.3f} LTC",
            f"  Tape (10s)   : Buy={metrics['buy_vol_10s']:8.3f} LTC   |   Sell={metrics['sell_vol_10s']:8.3f} LTC",
            f"  Cont-OFI     : {metrics['cont_ofi']:+.4f} LTC   |   Status: [{metrics['align_tag']}]",
            "─" * 78,
            f"  Components [-1..+1]: Top={metrics['c_top']:+.2f}  Depth={metrics['c_depth']:+.2f}  "
            f"OFI={metrics['c_ofi']:+.2f}  Tape={metrics['c_tape']:+.2f}  Micro={metrics['c_micro']:+.2f}",
        ]

        if self.mode != "paper":
            lines.append("─" * 78)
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
                    f"  OPEN POS : {self.pos['action']} {self.pos['qty']:.4f} LTC @ {ent:,.2f} | "
                    f"uPnL=${upnl:+.4f} | SL={self.pos['sl']:,.2f} TP={self.pos['tp1']:,.2f} ({held:.0f}s)"
                )
            else:
                lines.append("  OPEN POS : None (waiting for aligned signal threshold)")

        lines.extend([
            "═" * 78,
            f"  SELL (-100)  {bar}  BUY (+100)",
            f"  SIGNAL STRENGTH : {s1:+6.2f}  (1s)   |   {se:+6.2f}  (EMA)   -->  [{zone}]",
            "═" * 78,
        ])
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()

    # ─────────────────────────────────────────────────────────────
    def run(self) -> None:
        self._sync_startup_position()
        interval_s = float(self.args.refresh_s)
        try:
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

                    ob, raw_trades = self._fetch_market_data()
                    now = time.time()
                    new_t = self._ingest_trades(raw_trades, now)
                    if new_t:
                        self.tracker.update_trades(new_t, now=now)

                    if ob is not None:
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
                time.sleep(max(0.0, interval_s - elapsed))
        finally:
            self._ws.stop()
            self._rest_pool.shutdown(wait=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="Ultra-Fast 1s LTC/USDT Order-Book Strength Meter & Scalper v2")
    ap.add_argument("--bot-file", default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_2_1h.py")
    ap.add_argument("--mode", choices=["paper", "testnet", "live"], default="paper")
    ap.add_argument("--api-key", default=os.environ.get("BINANCE_API_KEY", ""))
    ap.add_argument("--api-secret", default=os.environ.get("BINANCE_API_SECRET", ""))
    ap.add_argument("--depth", type=int, default=20, choices=[5, 10, 20])
    ap.add_argument("--refresh-s", type=float, default=1.0, help="Refresh cadence in seconds (default: 1.0)")
    ap.add_argument("--no-ws", action="store_true", help="Force Parallel-REST instead of WebSocket")
    ap.add_argument("--leverage", type=int, default=20)
    ap.add_argument("--capital", type=float, default=0.0)
    ap.add_argument("--notional", type=float, default=0.0)
    ap.add_argument("--risk", type=float, default=0.01)
    ap.add_argument("--sl-bps", type=float, default=12.0)
    ap.add_argument("--tp-bps", type=float, default=20.0)
    ap.add_argument("--trail-bps", type=float, default=6.0, help="Trailing scalp lock in bps (0=off, default: 6.0)")
    ap.add_argument("--entry-threshold", type=float, default=45.0)
    ap.add_argument("--flip-threshold", type=float, default=25.0)
    ap.add_argument("--confirm-secs", type=int, default=2)
    ap.add_argument("--max-spread-bps", type=float, default=2.0)
    ap.add_argument("--cross-bps", type=float, default=5.0)
    ap.add_argument("--max-hold-s", type=float, default=45.0)
    ap.add_argument("--cooldown-s", type=float, default=5.0)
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

    engine = LTCScalpEngineV2(bot, exchange, args)
    engine.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
