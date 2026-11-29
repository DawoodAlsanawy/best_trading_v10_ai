#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script #9: Hybrid WebSocket-Client + Pre-Warm + REST Fallback Architecture.

Uses `websocket-client` for all latency-critical data:
  1. `!bookTicker` stream       -> 0ms live bid/ask/qty for SL/TP, Pre-Warm & SmartMarket
  2. `<sym>@kline_<tf>` stream  -> instant bar-close wake-up (x=True) + 0ms closed OHLCV
  3. `<sym>@kline_1m` stream    -> 0ms 1m candles for SmartMarket velocity & MFE tracking
  4. User Data Stream           -> instant ORDER_TRADE_UPDATE fill notifications (listenKey)

Keeps `ccxt` REST as-is for non-time-critical work AND as automatic failover
whenever any WebSocket feed is unavailable or older than its staleness guard.

Usage:
  pip install websocket-client   # if not already installed
  python patch_live_ws_hybrid.py --dry-run
  python patch_live_ws_hybrid.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [LIVE-WS-HYBRID-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_published_pro_1h_fixed_LV_WS.py",
#        "trading_published_pro_1h_fixed.py",
 #       "trading_published_pro_1h.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_published_pro_1h_fixed_LV.py"


_WS_ENGINE_CODE = r'''
# ═════════════════════════════════════════════════════════════════════════════
# § 18.99  HYBRID WEBSOCKET-CLIENT ENGINE (Market + User Data + Pre-Warm)
# ═════════════════════════════════════════════════════════════════════════════

_WS_LOCK = _th2.Lock()
_WS_BOOK: Dict[str, Tuple[float, float, float, float, float]] = {}  # sym -> (bid, ask, bsz, asz, ts)
_WS_KLINES_CLOSED: Dict[str, Tuple[int, float, float, float, float, float, float]] = {}  # sym -> (t_ms, o, h, l, c, v, rx_ts)
_WS_KLINES_FORMING: Dict[str, Tuple[int, float, float, float, float, float, float]] = {}
_WS_1M_BARS: Dict[str, list] = {}   # sym -> last up to 4 bars [[t_ms, o, h, l, c, v], ...]
_WS_1M_TS: Dict[str, float] = {}
_WS_ORDER_UPDATES: Dict[str, Dict] = {}   # order_id -> {'status','filled','avg_price','ts'}
_WS_SYM_TO_RAW: Dict[str, str] = {}
_WS_RAW_TO_SYM: Dict[str, str] = {}

_WS_CLOSE_EVENT = _th2.Event()
_WS_ORDER_EVENT = _th2.Event()

_WS_STATE: Dict = {
    "started": False,
    "stop": False,
    "threads": [],
    "apps": [],
    "listen_key": None,
    "listen_key_ts": 0.0,
    "last_close_open_ms": 0,
    "last_closed_count": 0,
    "universe_hash": "",
    "mode": "live",
    "tf": "1h",
}


def _ws_norm_symbol(exchange, sym: str) -> str:
    s = sym.split(":")[0]
    try:
        m = exchange.market(sym)
        if m and m.get("id"):
            return str(m["id"]).lower()
    except Exception:
        pass
    return s.replace("/", "").lower()


def _ws_build_symbol_maps(exchange, symbols: List[str]) -> None:
    s2r, r2s = {}, {}
    for sym in symbols:
        raw_l = _ws_norm_symbol(exchange, sym)
        s2r[sym] = raw_l
        r2s[raw_l] = sym
        r2s[raw_l.upper()] = sym
    with _WS_LOCK:
        _WS_SYM_TO_RAW.clear()
        _WS_SYM_TO_RAW.update(s2r)
        _WS_RAW_TO_SYM.clear()
        _WS_RAW_TO_SYM.update(r2s)


def _ws_endpoints(mode: str) -> Tuple[List[str], List[str]]:
    if str(mode).lower() == "testnet":
        return (
            ["wss://demo-fstream.binance.com", "wss://fstream.binancefuture.com"],
            ["wss://demo-fstream.binance.com", "wss://fstream.binancefuture.com"],
        )
    return (
        ["wss://fstream.binance.com"],
        ["wss://fstream.binance.com"],
    )


def _ws_get_book(sym: str, max_age_s: float = 5.0) -> Optional[Tuple[float, float, float, float]]:
    if not getattr(CFG, "WS_ENABLED", True) or not _WS_LIB_OK:
        return None
    with _WS_LOCK:
        rec = _WS_BOOK.get(sym)
    if rec is None:
        return None
    bid, ask, bsz, asz, ts = rec
    if bid <= 0 or ask <= 0 or (time.time() - ts) > max_age_s:
        return None
    return bid, ask, bsz, asz


def _ws_get_1m_candles(sym: str, max_age_s: float = 65.0) -> Optional[List[list]]:
    if not getattr(CFG, "WS_ENABLED", True) or not _WS_LIB_OK:
        return None
    with _WS_LOCK:
        bars = _WS_1M_BARS.get(sym)
        ts = _WS_1M_TS.get(sym, 0.0)
        if not bars or len(bars) < 2 or (time.time() - ts) > max_age_s:
            return None
        return [list(b) for b in bars]


def _ws_get_closed_kline(sym: str, expected_open_ms: int) -> Optional[Tuple[int, float, float, float, float, float]]:
    with _WS_LOCK:
        rec = _WS_KLINES_CLOSED.get(sym)
    if rec is None:
        return None
    t_ms, o, h, l, c, v, _ = rec
    if int(t_ms) != int(expected_open_ms):
        return None
    return int(t_ms), o, h, l, c, v


def _ws_get_forming_kline(sym: str, expected_open_ms: int) -> Optional[Tuple[int, float, float, float, float, float]]:
    with _WS_LOCK:
        rec = _WS_KLINES_FORMING.get(sym)
    if rec is None:
        return None
    t_ms, o, h, l, c, v, _ = rec
    if int(t_ms) != int(expected_open_ms):
        return None
    return int(t_ms), o, h, l, c, v


def _ws_get_order_update(oid: str, newer_than_ts: float = 0.0) -> Optional[Dict]:
    if not oid:
        return None
    with _WS_LOCK:
        rec = _WS_ORDER_UPDATES.get(str(oid))
        if rec is None:
            return None
        if float(rec.get("ts", 0.0)) <= float(newer_than_ts or 0.0):
            return None
        return dict(rec)


def _ws_create_listen_key(exchange) -> Optional[str]:
    for fn_name in ("fapiPrivatePostListenKey",):
        fn = getattr(exchange, fn_name, None)
        if callable(fn):
            try:
                res = fn()
                if isinstance(res, dict) and res.get("listenKey"):
                    return str(res["listenKey"])
            except Exception as e:
                log.debug(f"[WS-User] {fn_name} failed: {e}")
    try:
        res = exchange.request("listenKey", "fapiPrivate", "POST", {})
        if isinstance(res, dict) and res.get("listenKey"):
            return str(res["listenKey"])
    except Exception as e:
        log.debug(f"[WS-User] listenKey POST failed: {e}")
    return None


def _ws_keepalive_listen_key(exchange) -> bool:
    for fn_name in ("fapiPrivatePutListenKey",):
        fn = getattr(exchange, fn_name, None)
        if callable(fn):
            try:
                fn()
                return True
            except Exception as e:
                log.debug(f"[WS-User] {fn_name} keepalive failed: {e}")
    try:
        exchange.request("listenKey", "fapiPrivate", "PUT", {})
        return True
    except Exception as e:
        log.debug(f"[WS-User] listenKey PUT failed: {e}")
    return False


def _ws_on_market_msg(_ws, raw_msg: str) -> None:
    try:
        msg = json.loads(raw_msg)
    except Exception:
        return
    data = msg.get("data") if isinstance(msg, dict) and "data" in msg else msg
    if not isinstance(data, dict):
        return
    ev = data.get("e")
    now = time.time()

    if ev == "bookTicker":
        s_raw = str(data.get("s") or "").lower()
        with _WS_LOCK:
            sym = _WS_RAW_TO_SYM.get(s_raw)
        if not sym:
            return
        try:
            bid = float(data["b"])
            ask = float(data["a"])
            bsz = float(data.get("B") or 0.0)
            asz = float(data.get("A") or 0.0)
            if bid > 0 and ask > 0:
                with _WS_LOCK:
                    _WS_BOOK[sym] = (bid, ask, bsz, asz, now)
        except Exception:
            pass
        return

    if ev == "kline":
        k = data.get("k") or {}
        s_raw = str(k.get("s") or data.get("s") or "").lower()
        with _WS_LOCK:
            sym = _WS_RAW_TO_SYM.get(s_raw)
        if not sym:
            return
        try:
            interval = str(k.get("i") or "")
            t_ms = int(k["t"])
            o = float(k["o"])
            h = float(k["h"])
            l = float(k["l"])
            c = float(k["c"])
            v = float(k["v"])
            closed = bool(k.get("x", False))
        except Exception:
            return

        if interval == "1m":
            bar = [t_ms, o, h, l, c, v]
            with _WS_LOCK:
                lst = _WS_1M_BARS.setdefault(sym, [])
                if lst and int(lst[-1][0]) == t_ms:
                    lst[-1] = bar
                elif not lst or t_ms > int(lst[-1][0]):
                    lst.append(bar)
                    if len(lst) > 4:
                        del lst[:-4]
                _WS_1M_TS[sym] = now
        elif interval == _WS_STATE.get("tf", "1h"):
            rec = (t_ms, o, h, l, c, v, now)
            with _WS_LOCK:
                if closed:
                    _WS_KLINES_CLOSED[sym] = rec
                    if t_ms > int(_WS_STATE.get("last_close_open_ms", 0)):
                        _WS_STATE["last_close_open_ms"] = t_ms
                        _WS_STATE["last_closed_count"] = 1
                    elif t_ms == int(_WS_STATE.get("last_close_open_ms", 0)):
                        _WS_STATE["last_closed_count"] = int(_WS_STATE.get("last_closed_count", 0)) + 1
                else:
                    _WS_KLINES_FORMING[sym] = rec
            if closed:
                _WS_CLOSE_EVENT.set()


def _ws_on_user_msg(_ws, raw_msg: str) -> None:
    try:
        msg = json.loads(raw_msg)
    except Exception:
        return
    if not isinstance(msg, dict):
        return
    ev = msg.get("e")
    if ev == "listenKeyExpired":
        _WS_STATE["listen_key_ts"] = 0.0
        try:
            _ws.close()
        except Exception:
            pass
        return
    if ev != "ORDER_TRADE_UPDATE":
        return
    o = msg.get("o") or {}
    try:
        oid = str(o.get("i") or "")
        s_raw = str(o.get("s") or "").lower()
        with _WS_LOCK:
            sym = _WS_RAW_TO_SYM.get(s_raw)
        if not oid or not sym:
            return
        x_st = str(o.get("X") or "").upper()
        st_map = {
            "NEW": "open",
            "PARTIALLY_FILLED": "open",
            "FILLED": "closed",
            "CANCELED": "canceled",
            "EXPIRED": "expired",
            "REJECTED": "rejected",
        }
        status = st_map.get(x_st, "open")
        filled = float(o.get("z") or 0.0)
        avg_px = float(o.get("ap") or o.get("L") or o.get("p") or 0.0)
        now = time.time()
        with _WS_LOCK:
            _WS_ORDER_UPDATES[oid] = {
                "sym": sym,
                "status": status,
                "raw_status": x_st,
                "filled": filled,
                "avg_price": avg_px,
                "ts": now,
            }
            if len(_WS_ORDER_UPDATES) > 2000:
                for _ok in list(_WS_ORDER_UPDATES.keys())[:500]:
                    _WS_ORDER_UPDATES.pop(_ok, None)
        if x_st in ("FILLED", "PARTIALLY_FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            _WS_ORDER_EVENT.set()
    except Exception:
        pass


def _ws_stream_loop(name: str, urls: List[str], get_streams_fn, on_msg_fn) -> None:
    idx = 0
    backoff = 1.0
    while not _WS_STATE.get("stop", False):
        base = urls[idx % len(urls)]
        streams = get_streams_fn()
        if not streams:
            time.sleep(1.0)
            continue
        url = f"{base}/stream"
        app_ref = [None]

        def _on_open(ws):
            nonlocal backoff
            backoff = 1.0
            log.info(f"[WS:{name}] connected -> {base} (subscribing {len(streams)} streams)")
            try:
                cur_streams = get_streams_fn()
                for ci in range(0, len(cur_streams), 50):
                    chunk = cur_streams[ci:ci + 50]
                    ws.send(json.dumps({"method": "SUBSCRIBE", "params": chunk, "id": ci + 1}))
                    time.sleep(0.05)
            except Exception as _se:
                log.warning(f"[WS:{name}] subscribe failed: {_se}")

        def _on_err(_ws, err):
            log.debug(f"[WS:{name}] error ({base}): {err}")

        def _on_close(_ws, code, reason):
            log.debug(f"[WS:{name}] closed ({code}): {reason}")

        try:
            app = _ws_client.WebSocketApp(
                url,
                on_open=_on_open,
                on_message=on_msg_fn,
                on_error=_on_err,
                on_close=_on_close,
            )
            app_ref[0] = app
            with _WS_LOCK:
                _WS_STATE["apps"].append(app)
            app.run_forever(ping_interval=120, ping_timeout=20)
        except Exception as _e:
            log.debug(f"[WS:{name}] run_forever exception: {_e}")
        finally:
            if app_ref[0] is not None:
                with _WS_LOCK:
                    try:
                        _WS_STATE["apps"].remove(app_ref[0])
                    except ValueError:
                        pass

        if _WS_STATE.get("stop", False):
            break
        idx += 1
        time.sleep(backoff)
        backoff = min(30.0, backoff * 1.8)


def _ws_user_loop(exchange, urls: List[str]) -> None:
    idx = 0
    backoff = 2.0
    while not _WS_STATE.get("stop", False):
        lk = _ws_create_listen_key(exchange)
        if not lk:
            log.warning("[WS:User] listenKey unavailable — User Data Stream disabled (using REST fallback)")
            time.sleep(60.0)
            continue
        _WS_STATE["listen_key"] = lk
        _WS_STATE["listen_key_ts"] = time.time()
        base = urls[idx % len(urls)]
        url = f"{base}/ws/{lk}"
        app_ref = [None]

        def _on_open(_ws):
            nonlocal backoff
            backoff = 2.0
            log.info(f"[WS:User] connected -> {base}")

        def _on_err(_ws, err):
            log.debug(f"[WS:User] error: {err}")

        def _on_close(_ws, code, reason):
            log.debug(f"[WS:User] closed ({code}): {reason}")

        def _keepalive_thread(ws_obj):
            while (not _WS_STATE.get("stop", False)) and (_WS_STATE.get("listen_key") == lk):
                time.sleep(30.0)
                if _WS_STATE.get("stop", False) or _WS_STATE.get("listen_key") != lk:
                    break
                if time.time() - float(_WS_STATE.get("listen_key_ts", 0.0)) >= 2100.0:
                    if _ws_keepalive_listen_key(exchange):
                        _WS_STATE["listen_key_ts"] = time.time()
                    else:
                        try:
                            ws_obj.close()
                        except Exception:
                            pass
                        break

        try:
            app = _ws_client.WebSocketApp(
                url,
                on_open=_on_open,
                on_message=_ws_on_user_msg,
                on_error=_on_err,
                on_close=_on_close,
            )
            app_ref[0] = app
            with _WS_LOCK:
                _WS_STATE["apps"].append(app)
            _th2.Thread(target=_keepalive_thread, args=(app,), daemon=True, name="ws-lk-keepalive").start()
            app.run_forever(ping_interval=120, ping_timeout=20)
        except Exception as _e:
            log.debug(f"[WS:User] run_forever exception: {_e}")
        finally:
            _WS_STATE["listen_key"] = None
            if app_ref[0] is not None:
                with _WS_LOCK:
                    try:
                        _WS_STATE["apps"].remove(app_ref[0])
                    except ValueError:
                        pass

        if _WS_STATE.get("stop", False):
            break
        idx += 1
        time.sleep(backoff)
        backoff = min(30.0, backoff * 1.8)


def _ws_start_managers(exchange, symbols: List[str], cfg) -> None:
    if not getattr(cfg, "WS_ENABLED", True):
        log.info("[WS] Disabled via CFG.WS_ENABLED=False (pure REST)")
        return
    if not _WS_LIB_OK:
        log.warning("[WS] `websocket-client` not installed (`pip install websocket-client`) — falling back to REST")
        return
    if _WS_STATE.get("started"):
        _ws_update_symbols(exchange, symbols, cfg)
        return

    _WS_STATE["stop"] = False
    _WS_STATE["mode"] = str(cfg.mode)
    _WS_STATE["tf"] = str(cfg.timeframe)
    _WS_STATE["universe_hash"] = "|".join(sorted(symbols))
    _ws_build_symbol_maps(exchange, symbols)

    mkt_urls, usr_urls = _ws_endpoints(cfg.mode)

    def _get_main_streams():
        with _WS_LOCK:
            raws = list(_WS_SYM_TO_RAW.values())
        tf = str(_WS_STATE.get("tf", "1h"))
        return ["!bookTicker"] + [f"{r}@kline_{tf}" for r in raws]

    def _get_1m_streams():
        with _WS_LOCK:
            raws = list(_WS_SYM_TO_RAW.values())
        return [f"{r}@kline_1m" for r in raws]

    t1 = _th2.Thread(
        target=_ws_stream_loop,
        args=("Main+Book", mkt_urls, _get_main_streams, _ws_on_market_msg),
        daemon=True, name="ws-main-book",
    )
    t2 = _th2.Thread(
        target=_ws_stream_loop,
        args=("Kline1m", mkt_urls, _get_1m_streams, _ws_on_market_msg),
        daemon=True, name="ws-1m",
    )
    t1.start()
    t2.start()
    _WS_STATE["threads"].extend([t1, t2])

    if getattr(cfg, "WS_USER_STREAM_ENABLED", True):
        t3 = _th2.Thread(
            target=_ws_user_loop,
            args=(exchange, usr_urls),
            daemon=True, name="ws-user",
        )
        t3.start()
        _WS_STATE["threads"].append(t3)

    _WS_STATE["started"] = True
    log.info(f"[WS] Hybrid managers started ({cfg.mode}, {len(symbols)} symbols, tf={cfg.timeframe})")


def _ws_stop_managers() -> None:
    _WS_STATE["stop"] = True
    with _WS_LOCK:
        apps = list(_WS_STATE.get("apps", []))
    for app in apps:
        try:
            app.close()
        except Exception:
            pass
    _WS_STATE["started"] = False


def _ws_update_symbols(exchange, symbols: List[str], cfg) -> None:
    if not _WS_STATE.get("started"):
        return
    nh = "|".join(sorted(symbols))
    if nh == _WS_STATE.get("universe_hash"):
        return
    _WS_STATE["universe_hash"] = nh
    _ws_build_symbol_maps(exchange, symbols)
    log.info(f"[WS] Universe changed ({len(symbols)} symbols) — reconnecting market streams")
    with _WS_LOCK:
        apps = list(_WS_STATE.get("apps", []))
    for app in apps:
        try:
            app.close()
        except Exception:
            pass


def _ws_merge_closed_into_df(df: pd.DataFrame, sym: str,
                              closed_open_ms: int, tf_sec: int) -> Optional[pd.DataFrame]:
    """
    Merge WS closed candle at `closed_open_ms` AND keep a forming bar row at
    `closed_open_ms + tf_sec*1000` so `df.iloc[-2]` is strictly the just-closed
    candle (exact match with ccxt fetch_ohlcv). Returns updated df or None if WS bar missing.
    """
    kc = _ws_get_closed_kline(sym, closed_open_ms)
    if kc is None or df is None or len(df) == 0:
        return None
    _, o, h, l, c, v = kc
    next_open_ms = int(closed_open_ms) + int(tf_sec) * 1000
    kf = _ws_get_forming_kline(sym, next_open_ms)
    if kf is not None:
        _, fo, fh, fl, fc, fv = kf
    else:
        fo, fh, fl, fc, fv = c, c, c, c, 0.0

    rows = [
        [closed_open_ms, o, h, l, c, v],
        [next_open_ms, fo, fh, fl, fc, fv],
    ]
    df_new = pd.DataFrame(rows, columns=["ts", "Open", "High", "Low", "Close", "Volume"])
    df_new["ts"] = pd.to_datetime(df_new["ts"], unit="ms", utc=True)
    df_new = df_new.set_index("ts").astype(float)
    keep = int(getattr(CFG, "LIVE_TAIL_BARS", 8000))
    df_comb = pd.concat([df, df_new])
    return df_comb[~df_comb.index.duplicated(keep="last")].sort_index().tail(keep)


def _ws_compute_hot_candidates(cached_data: Dict[str, pd.DataFrame],
                               symbols: List[str],
                               open_pos_live: Dict,
                               z_pre_thresh: float = 1.50) -> List[str]:
    """Fast Pre-Warm scan: keep held/pending symbols + symbols near |z_dev| >= threshold."""
    hot = []
    N = int(CFG.N)
    for sym in symbols:
        if sym in open_pos_live or sym in _PENDING_ORDERS:
            hot.append(sym)
            continue
        df = cached_data.get(sym)
        if df is None or len(df) < N + 5:
            continue
        try:
            closes = df["Close"].values
            # Window of last (N-1) closed bars + current forming/WS price approximates the N-bar window at close
            win = closes[-N:-1] if len(closes) >= N + 1 else closes[-(N - 1):]
            if len(win) < 2:
                continue
            wb = _ws_get_book(sym, max_age_s=15.0)
            p_now = ((wb[0] + wb[1]) / 2.0) if wb is not None else float(closes[-1])
            # Approximate [t-N : t] where t closes with p_now -> mean/std of last N bars before p_now
            w_approx = np.append(closes[-N:-1], p_now)
            # Note build_signals computes z_dev on closes[ci-N:ci] vs closes[ci]
            # Wait: at close of bar `ci`, closes[ci-N:ci] are the N bars BEFORE `ci` (already closed!)
            w_prev_n = closes[-(N + 1):-1] if len(closes) >= N + 1 else closes[-N:]
            mu = float(np.mean(w_prev_n))
            sd = float(np.std(w_prev_n))
            if sd <= 1e-12:
                continue
            z_est = abs(p_now - mu) / sd
            if z_est >= z_pre_thresh:
                hot.append(sym)
        except Exception:
            continue
    return hot
'''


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
        # ── 1. Marker + optional websocket-client import ────────────────
        (
            "patch marker 9",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),
        (
            "websocket-client optional import",
            "import argparse, json, logging, os, time, warnings",
            "import argparse, json, logging, os, time, warnings\n"
            "try:\n"
            "    import websocket as _ws_client\n"
            "    _WS_LIB_OK = True\n"
            "except ImportError:\n"
            "    _ws_client = None\n"
            "    _WS_LIB_OK = False",
        ),

        # ── 2. Config WS knobs ──────────────────────────────────────────
        (
            "Config WebSocket & Pre-Warm knobs",
            "    SIMULATE_LIVE_FAITHFULLY: bool = True",
            "    SIMULATE_LIVE_FAITHFULLY: bool = True\n"
            "    # ══ [WS-HYBRID] websocket-client + Pre-Warm settings ══\n"
            "    WS_ENABLED: bool = True\n"
            "    WS_USER_STREAM_ENABLED: bool = True\n"
            "    WS_BOOK_MAX_AGE_S: float = 5.0\n"
            "    WS_1M_MAX_AGE_S: float = 65.0\n"
            "    WS_CLOSE_BURST_WAIT_S: float = 0.25\n"
            "    WS_PREWARM_LEAD_S: float = 6.0\n"
            "    WS_PREWARM_Z_THRESH: float = 1.50",
        ),

        # ── 3. Cache Gauge thresholds in build_signals for hot subsets ──
        (
            "build_signals cache full-pool gauge thresholds",
            r'''        if len(_gauge_pool) >= int(CFG.GAUGE_MIN_SAMPLES):
            _gauge_arr = np.array(_gauge_pool)
            _gauge_thr_buy = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_BUY * 100
            ))
            _gauge_thr_sell = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100
            ))
            # ══ [SPAM-FIX] اطبع فقط عند تغيّر الـ pool ══
            _pool_size = len(_gauge_pool)
            _last_size = getattr(build_signals, '_last_gauge_pool_size', 0)
            if abs(_pool_size - _last_size) > _pool_size * 0.05:
                log.info(
                    f"[Gauge-Filter] thresholds: "
                    f"BUY>p{int(CFG.GAUGE_PERCENTILE_BUY*100)}="
                    f"{_gauge_thr_buy:.5f}, "
                    f"SELL>p{int(CFG.GAUGE_PERCENTILE_SELL*100)}="
                    f"{_gauge_thr_sell:.5f} "
                    f"(pool={_pool_size})"
                )
                build_signals._last_gauge_pool_size = _pool_size
        else:
            # [RATE-LIMIT] Warn at most once per 5 minutes to avoid log
            # spam when the pool is persistently empty.
            _gw_now = time.time()
            _gw_last = getattr(build_signals, '_last_pool_warn_ts', 0.0)
            if _gw_now - _gw_last >= 300.0:
                log.warning(
                    f"[Gauge-Filter] pool too small ({len(_gauge_pool)}"
                    f"<{CFG.GAUGE_MIN_SAMPLES}) — filter disabled "
                    f"(rate-limited to 1 per 5min)"
                )
                build_signals._last_pool_warn_ts = _gw_now''',
            r'''        if len(_gauge_pool) >= int(CFG.GAUGE_MIN_SAMPLES):
            _gauge_arr = np.array(_gauge_pool)
            _gauge_thr_buy = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_BUY * 100
            ))
            _gauge_thr_sell = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100
            ))
            build_signals._cached_gauge = (_gauge_thr_buy, _gauge_thr_sell, _gauge_arr)
            # ══ [SPAM-FIX] اطبع فقط عند تغيّر الـ pool ══
            _pool_size = len(_gauge_pool)
            _last_size = getattr(build_signals, '_last_gauge_pool_size', 0)
            if abs(_pool_size - _last_size) > _pool_size * 0.05:
                log.info(
                    f"[Gauge-Filter] thresholds: "
                    f"BUY>p{int(CFG.GAUGE_PERCENTILE_BUY*100)}="
                    f"{_gauge_thr_buy:.5f}, "
                    f"SELL>p{int(CFG.GAUGE_PERCENTILE_SELL*100)}="
                    f"{_gauge_thr_sell:.5f} "
                    f"(pool={_pool_size})"
                )
                build_signals._last_gauge_pool_size = _pool_size
        elif hasattr(build_signals, '_cached_gauge'):
            _gauge_thr_buy, _gauge_thr_sell, _gauge_arr = build_signals._cached_gauge
            _gauge_pool = [1.0]  # non-empty marker for SELL quantile path
        else:
            # [RATE-LIMIT] Warn at most once per 5 minutes to avoid log
            # spam when the pool is persistently empty.
            _gw_now = time.time()
            _gw_last = getattr(build_signals, '_last_pool_warn_ts', 0.0)
            if _gw_now - _gw_last >= 300.0:
                log.warning(
                    f"[Gauge-Filter] pool too small ({len(_gauge_pool)}"
                    f"<{CFG.GAUGE_MIN_SAMPLES}) — filter disabled "
                    f"(rate-limited to 1 per 5min)"
                )
                build_signals._last_pool_warn_ts = _gw_now''',
        ),

        # ── 4. Inject _WS_* engine right before _sweep_pending_once ─────
        (
            "inject WS engine before _sweep_pending_once",
            "def _sweep_pending_once(exchange, sym: str) -> Optional[Dict]:",
            _WS_ENGINE_CODE + "\n\ndef _sweep_pending_once(exchange, sym: str) -> Optional[Dict]:",
        ),

        # ── 5. _sweep_pending_once checks WS User Data Stream first ─────
        (
            "_sweep_pending_once WS order update fast path",
            r'''    oid = rec.get('order_id')
    if not oid:
        return rec
    try:
        st = exchange.fetch_order(oid, sym)
    except Exception as e:
        log.debug(f"[Pending] fetch_order {sym} failed: {e}")
        return rec''',
            r'''    oid = rec.get('order_id')
    if not oid:
        return rec
    _ws_ord = _ws_get_order_update(str(oid), float(rec.get('updated_ts') or 0.0))
    if _ws_ord is not None:
        rec['status'] = _ws_ord['status']
        if _ws_ord['filled'] > 0:
            rec['filled'] = float(_ws_ord['filled'])
        if _ws_ord['avg_price'] > 0:
            rec['avg_price'] = float(_ws_ord['avg_price'])
        rec['updated_ts'] = time.time()
        return rec
    try:
        st = exchange.fetch_order(oid, sym)
    except Exception as e:
        log.debug(f"[Pending] fetch_order {sym} failed: {e}")
        return rec''',
        ),

        # ── 6. _lv_update_extremes uses WS 1m bars when fresh ───────────
        (
            "_lv_update_extremes WS 1m fast path",
            r'''                t0 = float(pos.get('entry_ts') or now) * 1000.0
                for c in exchange.fetch_ohlcv(sym, '1m', limit=3) or []:''',
            r'''                t0 = float(pos.get('entry_ts') or now) * 1000.0
                _ws1m_e = _ws_get_1m_candles(sym, float(getattr(CFG, 'WS_1M_MAX_AGE_S', 65.0)))
                if _ws1m_e is not None:
                    _candles_1m = _ws1m_e
                else:
                    _rate_record(1.0)
                    _candles_1m = exchange.fetch_ohlcv(sym, '1m', limit=3) or []
                for c in _candles_1m:''',
        ),

        # ── 7. _live_smart_market_entry_check uses WS book + WS 1m ──────
        (
            "_live_smart_market_entry_check WS book & 1m fast path",
            r'''    try:
        if ob is None or ob_bid <= 0 or ob_ask <= 0:
            ob = exchange.fetch_order_book(sym, limit=5)
            _rate_record(2.0)
            ob_bid = float(ob['bids'][0][0])
            ob_ask = float(ob['asks'][0][0])
    except Exception as _e:
        return False, f"ob_err:{_e}", ob_bid, ob_ask, 0.0''',
            r'''    try:
        if ob is None or ob_bid <= 0 or ob_ask <= 0:
            _wb = _ws_get_book(sym, float(getattr(CFG, 'WS_BOOK_MAX_AGE_S', 5.0)))
            if _wb is not None:
                ob_bid, ob_ask, _wbsz, _wasz = _wb
                ob = {'bids': [[ob_bid, _wbsz]], 'asks': [[ob_ask, _wasz]]}
            else:
                ob = exchange.fetch_order_book(sym, limit=5)
                _rate_record(2.0)
                ob_bid = float(ob['bids'][0][0])
                ob_ask = float(ob['asks'][0][0])
    except Exception as _e:
        return False, f"ob_err:{_e}", ob_bid, ob_ask, 0.0''',
        ),
        (
            "_live_smart_market_entry_check WS 1m candles",
            r'''    if getattr(CFG, 'MARKET_ENTRY_CHECK_MICRO_VEL', True):
        try:
            _c1m = exchange.fetch_ohlcv(sym, '1m', limit=2)
            _rate_record(1.0)''',
            r'''    if getattr(CFG, 'MARKET_ENTRY_CHECK_MICRO_VEL', True):
        try:
            _c1m = _ws_get_1m_candles(sym, float(getattr(CFG, 'WS_1M_MAX_AGE_S', 65.0)))
            if _c1m is None or len(_c1m) < 2:
                _c1m = exchange.fetch_ohlcv(sym, '1m', limit=2)
                _rate_record(1.0)''',
        ),

        # ── 8. place_pending_entry uses WS book first ───────────────────
        (
            "place_pending_entry WS book fast path",
            r'''        _ob_bid = 0.0
        _ob_ask = 0.0
        _ob_snap = None
        try:
            ob = exchange.fetch_order_book(sym, limit=5)
            _ob_snap = ob
            _ob_bid = float(ob['bids'][0][0])
            _ob_ask = float(ob['asks'][0][0])''',
            r'''        _ob_bid = 0.0
        _ob_ask = 0.0
        _ob_snap = None
        try:
            _wb_p = _ws_get_book(sym, float(getattr(CFG, 'WS_BOOK_MAX_AGE_S', 5.0)))
            if _wb_p is not None:
                _ob_bid, _ob_ask, _wbsz_p, _wasz_p = _wb_p
                ob = {'bids': [[_ob_bid, _wbsz_p]], 'asks': [[_ob_ask, _wasz_p]]}
            else:
                ob = exchange.fetch_order_book(sym, limit=5)
                _ob_bid = float(ob['bids'][0][0])
                _ob_ask = float(ob['asks'][0][0])
            _ob_snap = ob''',
        ),

        # ── 9. run_live: start WS managers & universe sync ──────────────
        (
            "run_live start WS managers",
            '    log.info("🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...")',
            '    _ws_start_managers(exchange, top_syms, cfg)\n'
            '    _prewarm_state = {"close_ts": 0, "cap": None, "free": None, '
            '"wallet": None, "pos": None, "hot": [], "hot_handled_open": 0, "ts": 0.0}\n'
            '    log.info("🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...")',
        ),
        (
            "run_live stop WS managers on exit",
            '        except KeyboardInterrupt: \n            log.info("تم إيقاف الروبوت يدوياً.")\n            break',
            '        except KeyboardInterrupt: \n            log.info("تم إيقاف الروبوت يدوياً.")\n            _ws_stop_managers()\n            break',
        ),
        (
            "run_live sync WS universe on refresh",
            '                if _uswap is not None:\n                    top_syms, cached_data = _uswap',
            '                if _uswap is not None:\n                    top_syms, cached_data = _uswap\n                    _ws_update_symbols(exchange, top_syms, cfg)',
        ),

        # ── 10. run_live: Pre-Warm + reuse balance + WS ticker + hot close ─
        (
            "run_live reuse prewarmed balance on hot close",
            r'''            try:
                bal = exchange.fetch_balance()''',
            r'''            _tf_sec_local = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            _now_loop = time.time()
            _cur_bar_open = (int(_now_loop) // _tf_sec_local) * _tf_sec_local
            _next_close_ts = _cur_bar_open + _tf_sec_local
            _secs_to_close = _next_close_ts - _now_loop
            _is_hot_close = (
                0.0 <= (_now_loop - _cur_bar_open) <= 12.0
                and int(_prewarm_state.get("hot_handled_open", 0)) != _cur_bar_open
                and int(_prewarm_state.get("close_ts", 0)) == _cur_bar_open
                and len(_prewarm_state.get("hot") or []) > 0
            )

            # Reuse pre-warmed balance during sub-second hot close (0ms)
            if _is_hot_close and (time.time() - float(_prewarm_state.get("ts", 0.0))) < 20.0 and _prewarm_state.get("cap") is not None:
                cap_live = float(_prewarm_state["cap"])
                _LV_STATE['free'] = float(_prewarm_state.get("free", cap_live))
                _LV_STATE['_wallet_now'] = float(_prewarm_state.get("wallet", cap_live))
                _LV_STATE['bal_ok'] = True
                _last_known_cap = cap_live
            else:
                try:
                    bal = exchange.fetch_balance()''',
        ),
        (
            "run_live close else block for prewarmed balance",
            r'''            except Exception as e:
                log.warning(f"[Balance] fetch failed: {e}; "
                            f"using last known ${_last_known_cap:.2f}")
                cap_live = _last_known_cap''',
            r'''                except Exception as e:
                    log.warning(f"[Balance] fetch failed: {e}; "
                                f"using last known ${_last_known_cap:.2f}")
                    cap_live = _last_known_cap''',
        ),
        (
            "run_live WS kline merge & hot-candidate fast path",
            r'''            _to_retrain = []
            _need_fetch_syms = []
            for sym in top_syms:''',
            r'''            # Hot-close burst: process ONLY pre-filtered hot candidates first
            if _is_hot_close:
                _eval_syms = list(_prewarm_state["hot"])
                _exp_closed_open_ms = (_cur_bar_open - _tf_sec_local) * 1000
                _burst_deadline = time.time() + float(getattr(CFG, "WS_CLOSE_BURST_WAIT_S", 0.25))
                if getattr(CFG, "WS_ENABLED", True) and _WS_LIB_OK:
                    while time.time() < _burst_deadline:
                        if all(_ws_get_closed_kline(s, _exp_closed_open_ms) is not None for s in _eval_syms):
                            break
                        time.sleep(0.015)
            else:
                _eval_syms = list(top_syms)
                _exp_closed_open_ms = (_cur_bar_open - _tf_sec_local) * 1000

            _to_retrain = []
            _need_fetch_syms = []
            for sym in _eval_syms:
                if sym not in cached_data:
                    continue
                # Fast WS merge if closed bar arrived on WebSocket (0ms!)
                if getattr(CFG, "WS_ENABLED", True) and _WS_LIB_OK:
                    _df_ws = _ws_merge_closed_into_df(
                        cached_data[sym], sym, _exp_closed_open_ms, _tf_sec_local
                    )
                    if _df_ws is not None:
                        cached_data[sym] = _df_ws

            for sym in _eval_syms:''',
        ),
        (
            "run_live WS live price fast path",
            r'''                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    try:
                        _tk = exchange.fetch_ticker(sym)
                        _rate_record(float(getattr(CFG,
                            'LIVE_PRICE_RATE_WEIGHT', 2.0)))
                        _p = float(_tk.get('last') or 0)
                        if _p > 0:
                            price = _p
                            _live_src = "ticker"
                    except Exception as _e:
                        log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
            r'''                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    _wb_lv = _ws_get_book(sym, float(getattr(CFG, 'WS_BOOK_MAX_AGE_S', 5.0)))
                    if _wb_lv is not None:
                        price = (_wb_lv[0] + _wb_lv[1]) / 2.0
                        _live_src = "ws_book"
                    else:
                        try:
                            _tk = exchange.fetch_ticker(sym)
                            _rate_record(float(getattr(CFG,
                                'LIVE_PRICE_RATE_WEIGHT', 2.0)))
                            _p = float(_tk.get('last') or 0)
                            if _p > 0:
                                price = _p
                                _live_src = "ticker"
                        except Exception as _e:
                            log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
        ),
        (
            "run_live reuse prewarmed positions on hot close",
            r'''                _cycle_exch_positions = None
                if sigs:
                    _cycle_exch_positions = _lv_fetch_positions(exchange, None)''',
            r'''                _cycle_exch_positions = None
                if sigs:
                    if _is_hot_close and _prewarm_state.get("pos") is not None and (time.time() - float(_prewarm_state.get("ts", 0.0))) < 20.0:
                        _cycle_exch_positions = _prewarm_state["pos"]
                    else:
                        _cycle_exch_positions = _lv_fetch_positions(exchange, None)''',
        ),
        (
            "run_live Pre-Warm + event-driven WS sleep",
            r'''            _loop_ok(loop_iter, open_pos_live)   # [REV-FIX v2] resets error streak + heartbeat
            sleep_time = max(0.0, cfg.LIVE_POLL_SECS - (time.time() - t0))
            if getattr(CFG, 'LIVE_WAKE_ON_CLOSE', True) and _tf_sec_local >= 60:
                _now_w = time.time()
                _next_close_w = ((int(_now_w) // _tf_sec_local) + 1) * _tf_sec_local + 0.4
                _to_close_w = _next_close_w - _now_w
                if 0.0 < _to_close_w < sleep_time:
                    sleep_time = _to_close_w
            time.sleep(sleep_time)''',
            r'''            if _is_hot_close:
                _prewarm_state["hot_handled_open"] = _cur_bar_open
                log.info(
                    f"[HotClose] processed {len(_eval_syms)}/{len(top_syms)} candidates "
                    f"in {(time.time() - t0)*1000:.0f}ms"
                )

            _loop_ok(loop_iter, open_pos_live)   # [REV-FIX v2] resets error streak + heartbeat

            # ══ [PRE-WARM] Prepare balance, positions & hot candidates before XX:00:00 ══
            _now_pw = time.time()
            _cur_open_pw = (int(_now_pw) // _tf_sec_local) * _tf_sec_local
            _next_close_pw = _cur_open_pw + _tf_sec_local
            _lead_pw = float(getattr(CFG, "WS_PREWARM_LEAD_S", 6.0))
            _to_close_pw = _next_close_pw - _now_pw

            if _is_hot_close:
                # Immediately continue to quietly sync remaining non-hot symbols
                sleep_time = 0.02
            elif 0.5 < _to_close_pw <= (_lead_pw + 2.0) and int(_prewarm_state.get("close_ts", 0)) != _next_close_pw:
                try:
                    _pw_pos = _lv_fetch_positions(exchange, None)
                    _pw_hot = _ws_compute_hot_candidates(
                        cached_data, top_syms, open_pos_live,
                        z_pre_thresh=float(getattr(CFG, "WS_PREWARM_Z_THRESH", 1.50)),
                    )
                    _prewarm_state.update({
                        "close_ts": _next_close_pw,
                        "cap": float(cap_live),
                        "free": float(_LV_STATE.get("free", cap_live)),
                        "wallet": float(_LV_STATE.get("_wallet_now", cap_live)),
                        "pos": _pw_pos,
                        "hot": _pw_hot,
                        "ts": time.time(),
                    })
                    log.info(
                        f"[PreWarm] {len(_pw_hot)}/{len(top_syms)} hot candidates ready "
                        f"({max(0.0, _next_close_pw - time.time()):.2f}s to close)"
                    )
                except Exception as _pwe:
                    log.debug(f"[PreWarm] failed: {_pwe}")
                _rem_wait = max(0.01, _next_close_pw - time.time() + 0.15)
                if getattr(CFG, "WS_ENABLED", True) and _WS_LIB_OK:
                    _WS_CLOSE_EVENT.clear()
                    _WS_CLOSE_EVENT.wait(timeout=_rem_wait)
                    sleep_time = 0.0
                else:
                    sleep_time = _rem_wait
            else:
                sleep_time = max(0.0, cfg.LIVE_POLL_SECS - (time.time() - t0))
                if getattr(CFG, "LIVE_WAKE_ON_CLOSE", True) and _tf_sec_local >= 60:
                    _to_pw = (_next_close_pw - _lead_pw) - _now_pw
                    if 0.0 < _to_pw < sleep_time:
                        sleep_time = _to_pw
                    elif 0.0 < _to_close_pw < sleep_time:
                        sleep_time = _to_close_pw + 0.15

            if sleep_time > 0.0:
                if getattr(CFG, "WS_ENABLED", True) and _WS_LIB_OK:
                    _WS_ORDER_EVENT.wait(timeout=sleep_time)
                    _WS_ORDER_EVENT.clear()
                else:
                    time.sleep(sleep_time)''',
        ),
    ]

    # Indentation verification helper for the balance `try/else` hunk:
    # Let's check exact indentation of `bal = exchange.fetch_balance()` in `run_live`:
    # In the original file, `            try:\n                bal = exchange.fetch_balance()` is at 12 spaces,
    # and everything inside `try:` (16 spaces) needs +4 spaces when moved under `else:`.
    # Instead of forcing 30 lines inside `else:`, let's make sure the balance block uses a clean flag
    # `_need_bal_rest = True` so NO existing indentation inside `try:` needs shifting!
    replacements = [
        r for r in replacements
        if r[0] not in (
            "run_live reuse prewarmed balance on hot close",
            "run_live close else block for prewarmed balance",
        )
    ]

    bal_hunk = (
        "run_live reuse prewarmed balance cleanly",
        r'''            try:
                bal = exchange.fetch_balance()''',
        r'''            _tf_sec_local = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            _now_loop = time.time()
            _cur_bar_open = (int(_now_loop) // _tf_sec_local) * _tf_sec_local
            _next_close_ts = _cur_bar_open + _tf_sec_local
            _secs_to_close = _next_close_ts - _now_loop
            _is_hot_close = (
                0.0 <= (_now_loop - _cur_bar_open) <= 12.0
                and int(_prewarm_state.get("hot_handled_open", 0)) != _cur_bar_open
                and int(_prewarm_state.get("close_ts", 0)) == _cur_bar_open
                and len(_prewarm_state.get("hot") or []) > 0
            )
            _bal_prewarmed = (
                _is_hot_close
                and (time.time() - float(_prewarm_state.get("ts", 0.0))) < 20.0
                and _prewarm_state.get("cap") is not None
            )
            try:
                if _bal_prewarmed:
                    cap_live = float(_prewarm_state["cap"])
                    _LV_STATE['free'] = float(_prewarm_state.get("free", cap_live))
                    _LV_STATE['_wallet_now'] = float(_prewarm_state.get("wallet", cap_live))
                    _LV_STATE['bal_ok'] = True
                    _last_known_cap = cap_live
                    raise StopIteration("prewarmed_bal")
                bal = exchange.fetch_balance()''',
    )
    bal_catch_hunk = (
        "run_live handle prewarmed_bal StopIteration",
        r'''            except Exception as e:
                log.warning(f"[Balance] fetch failed: {e}; "
                            f"using last known ${_last_known_cap:.2f}")
                cap_live = _last_known_cap''',
        r'''            except StopIteration:
                pass
            except Exception as e:
                log.warning(f"[Balance] fetch failed: {e}; "
                            f"using last known ${_last_known_cap:.2f}")
                cap_live = _last_known_cap''',
    )
    replacements.extend([bal_hunk, bal_catch_hunk])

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
    parser = argparse.ArgumentParser(description="Patch Live mode with Hybrid WebSocket + Pre-Warm + REST Fallback")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
