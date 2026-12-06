#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_phase2_hardening.py
-------------------------
Implements Phase-2 Hardening & Zero-Latency Opportunity/Order Audit on:
  trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_1.py

Includes:
  1. Unified _safe_api_call() with rate tracking, exponential backoff,
     429/418 global cooldown, and -1021 time resync.
  2. Live Universe daily refresh (UNIVERSE_REFRESH_S = 86400s).
  3. Cached Live Funding Rate Guard (LIVE_FUNDING_GUARD_ENABLED).
  4. Zero-latency async Opportunity & Order Audit Engine:
     - Displays structured [OppAudit] & [OrderAudit] lines in log
     - Writes asynchronously (background Queue thread) to:
         audit_state_<mode>.json   (structured live snapshot for inspection)
         audit_events_<mode>.jsonl (full append-only event stream)
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_2.py"
REQ_MARKER = "# ═══ [PHASE1-HARDENED-V1-APPLIED] ═══"
MARKER = "# ═══ [PHASE2-HARDENED-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def apply_phase2_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has PHASE2-HARDENED-V1 applied.")
    if REQ_MARKER not in src:
        raise RuntimeError(
            "Expected PHASE1-HARDENED-V1-APPLIED in target file first."
        )

    # ── 0. Top marker ──
    src = replace_once(
        src,
        REQ_MARKER,
        f"{MARKER}\n{REQ_MARKER}",
        "top_marker",
    )

    # ── 1. Config: UNIVERSE_REFRESH_S=86400 + Phase-2 & Audit fields ──
    src = replace_once(
        src,
        "    UNIVERSE_REFRESH_S: float = 100000000 # 604800.0  # 7 أيام",
        "    UNIVERSE_REFRESH_S: float = 86400.0   # Daily background universe refresh (24h)",
        "config_universe_refresh_24h",
    )

    src = replace_once(
        src,
        "    LIVE_BG_REFRESH_ENABLED: bool = True        # Mid-candle background KMeans/Rule/Corr refresh\n\nCFG = Config()",
        """    LIVE_BG_REFRESH_ENABLED: bool = True        # Mid-candle background KMeans/Rule/Corr refresh
    # ══ [PHASE-2 LIVE HARDENING & AUDIT] ══
    LIVE_FUNDING_GUARD_ENABLED: bool = True     # Block entries into extreme adverse funding
    LIVE_FUNDING_MAX_ADVERSE_RATE: float = 0.0008  # 0.08% (8 bps) max adverse funding rate
    LIVE_FUNDING_CACHE_S: float = 900.0         # 15m funding cache (0ms latency at signal)
    AUDIT_ENABLED: bool = True                  # Zero-latency async JSON + Log audit
    AUDIT_LOG_OPPORTUNITIES: bool = True        # Log every discovered opportunity once
    AUDIT_LOG_ORDERS: bool = True               # Log every order status transition
    AUDIT_JSON_FLUSH_S: float = 5.0             # Background JSON snapshot write interval
    AUDIT_JSON_MAX_RECORDS: int = 2000          # Rolling cap inside audit_state_<mode>.json

CFG = Config()""",
        "config_phase2_fields",
    )

    # ── 2. Inject Phase-2 Helpers (_safe_api_call, Funding Guard, Async _AuditManager) ──
    phase2_helpers = """# ════════════════════════════════════════════════════════════════
# § 18.985  PHASE-2: SAFE API WRAPPER, FUNDING GUARD & ASYNC AUDIT
# ════════════════════════════════════════════════════════════════
import queue as _audit_queue_mod
import atexit as _audit_atexit_mod

_API_GLOBAL_BACKOFF_UNTIL: float = 0.0
_API_BACKOFF_STEP: float = 0.0
_FUNDING_CACHE: Dict[str, Tuple[float, float]] = {}  # {sym: (rate, ts)}


def _safe_api_call(exchange, method_name: str, *args, weight: float = 1.0,
                   retries: int = 2, allow_retry: bool = True, **kwargs):
    \"\"\"
    Unified safe REST wrapper with rate tracking, exponential backoff,
    429/418 global cooldown, and -1021 time resync.
    \"\"\"
    global _API_GLOBAL_BACKOFF_UNTIL, _API_BACKOFF_STEP
    fn = getattr(exchange, method_name)
    max_tries = (max(1, int(retries)) + 1) if allow_retry else 1
    last_err = None

    for attempt in range(max_tries):
        now = time.time()
        if now < _API_GLOBAL_BACKOFF_UNTIL:
            wait_s = min(_API_GLOBAL_BACKOFF_UNTIL - now, 5.0)
            if wait_s > 0:
                time.sleep(wait_s)
        try:
            _rate_record(float(weight))
            res = fn(*args, **kwargs)
            _API_BACKOFF_STEP = 0.0
            return res
        except Exception as e:
            last_err = e
            msg = str(e)
            ename = type(e).__name__
            if "-1021" in msg or "Timestamp for this request" in msg:
                try:
                    _time_resync(exchange, f"api_err:{method_name}")
                except Exception:
                    pass
            is_rl = ("429" in msg or "418" in msg or "RateLimit" in ename
                     or "DDoS" in ename or "Too many requests" in msg)
            if is_rl:
                step = min(120.0, max(2.0, _API_BACKOFF_STEP * 2.0))
                if "418" in msg:
                    step = max(step, 60.0)
                _API_BACKOFF_STEP = step
                _API_GLOBAL_BACKOFF_UNTIL = time.time() + step
                log.warning(f"[SafeAPI] {method_name} rate-limited ({ename}) — cooldown {step:.1f}s")
                if attempt < max_tries - 1:
                    time.sleep(min(step, 3.0))
                    continue
                raise
            is_transient = ("NetworkError" in ename or "RequestTimeout" in ename
                            or "ExchangeNotAvailable" in ename or "-1001" in msg
                            or "timed out" in msg.lower())
            if is_transient and attempt < max_tries - 1:
                time.sleep(0.4 * (2 ** attempt))
                continue
            raise
    if last_err is not None:
        raise last_err


def _get_cached_funding_rate(exchange, sym: str) -> Optional[float]:
    \"\"\"Cached live funding rate (15m TTL) for zero-latency entry check.\"\"\"
    if not getattr(CFG, 'LIVE_FUNDING_GUARD_ENABLED', True) or exchange is None:
        return None
    now = time.time()
    ttl = float(getattr(CFG, 'LIVE_FUNDING_CACHE_S', 900.0))
    cached = _FUNDING_CACHE.get(sym)
    if cached is not None and (now - cached[1]) < ttl:
        return cached[0]
    try:
        fr = _safe_api_call(exchange, 'fetch_funding_rate', sym, weight=1.0, retries=1)
        rate = float(fr.get('fundingRate') if isinstance(fr, dict) else 0.0)
        if np.isfinite(rate):
            _FUNDING_CACHE[sym] = (rate, now)
            return rate
    except Exception as e:
        log.debug(f"[FundingGuard] {sym} fetch failed: {e}")
    return cached[0] if cached is not None else None


def _check_funding_guard(exchange, sym: str, action: str) -> Tuple[bool, Optional[float], str]:
    \"\"\"Returns (allowed, rate, reason).\"\"\"
    if not getattr(CFG, 'LIVE_FUNDING_GUARD_ENABLED', True):
        return True, None, "disabled"
    rate = _get_cached_funding_rate(exchange, sym)
    if rate is None:
        return True, None, "unavailable"
    max_r = float(getattr(CFG, 'LIVE_FUNDING_MAX_ADVERSE_RATE', 0.0008))
    if action == "BUY" and rate > max_r:
        return False, rate, f"adverse_funding_long({rate*100:+.4f}%>{max_r*100:.3f}%)"
    if action == "SELL" and rate < -max_r:
        return False, rate, f"adverse_funding_short({rate*100:+.4f}%<-{max_r*100:.3f}%)"
    return True, rate, "ok"


class _AsyncAuditManager:
    \"\"\"
    Zero-latency non-blocking audit writer.
    Main trading loop calls queue.put_nowait() (~2 microseconds).
    Background daemon thread persists both JSONL stream and structured JSON state.
    \"\"\"
    def __init__(self):
        self.enabled = False
        self.mode = "live"
        self.q = _audit_queue_mod.Queue(maxsize=10000)
        self.th = None
        self.stop_ev = _th2.Event()
        self.jsonl_path = ""
        self.json_path = ""
        self.seen_opps: set = set()
        self.opps_list: List[Dict] = []
        self.orders_map: Dict[str, Dict] = {}
        self.summary: Dict = {
            'opportunities_total': 0,
            'opportunities_accepted': 0,
            'opportunities_rejected': 0,
            'reject_reasons': {},
            'orders_total': 0,
            'orders_by_status': {},
        }
        self._dirty = False
        self._last_json_flush = 0.0
        self._order_seq = 0

    def start(self, mode: str) -> None:
        if not getattr(CFG, 'AUDIT_ENABLED', True):
            return
        if self.th is not None and self.th.is_alive():
            return
        self.mode = str(mode)
        self.jsonl_path = f"audit_events_{self.mode}.jsonl"
        self.json_path = f"audit_state_{self.mode}.json"
        self.enabled = True
        # Restore prior structured snapshot if present
        if os.path.exists(self.json_path):
            try:
                with open(self.json_path, "r", encoding="utf-8") as f:
                    prev = json.load(f)
                self.opps_list = list(prev.get("opportunities") or [])
                self.orders_map = dict(prev.get("orders") or {})
                if isinstance(prev.get("summary"), dict):
                    self.summary.update(prev["summary"])
                for op in self.opps_list:
                    _ok = op.get("dedup_key")
                    if _ok:
                        self.seen_opps.add(_ok)
            except Exception as e:
                log.debug(f"[Audit] restore snapshot skipped: {e}")

        self.stop_ev.clear()
        self.th = _th2.Thread(target=self._worker, daemon=True, name="audit-writer")
        self.th.start()
        log.info(f"[Audit] Async writer started -> {self.json_path} & {self.jsonl_path}")

    def stop(self) -> None:
        if not self.enabled:
            return
        self.stop_ev.set()
        if self.th is not None and self.th.is_alive():
            self.th.join(timeout=3.0)
        self._drain_and_flush(force=True)

    def _enqueue(self, item: Dict) -> None:
        if not self.enabled:
            return
        try:
            self.q.put_nowait(item)
        except Exception:
            pass  # Never block trading thread

    def new_order_uid(self, sym: str, role: str) -> str:
        self._order_seq += 1
        safe = sym.replace("/", "_").replace(":", "_")
        return f"{safe}_{role}_{int(time.time())}_{self._order_seq:05d}"

    def _apply_item(self, item: Dict, jfh) -> None:
        kind = item.get("_kind")
        try:
            jfh.write(json.dumps(item, default=str) + "\\n")
        except Exception:
            pass

        if kind == "opp":
            self.opps_list.append(item)
            cap = int(getattr(CFG, 'AUDIT_JSON_MAX_RECORDS', 2000))
            if len(self.opps_list) > cap:
                self.opps_list = self.opps_list[-cap:]
            self.summary['opportunities_total'] = int(self.summary.get('opportunities_total', 0)) + 1
            if item.get('decision') == 'ACCEPTED':
                self.summary['opportunities_accepted'] = int(self.summary.get('opportunities_accepted', 0)) + 1
            else:
                self.summary['opportunities_rejected'] = int(self.summary.get('opportunities_rejected', 0)) + 1
                rsn = str(item.get('reject_reason') or 'unknown').split('(')[0]
                rr = self.summary.setdefault('reject_reasons', {})
                rr[rsn] = int(rr.get(rsn, 0)) + 1
            self._dirty = True

        elif kind == "order":
            uid = str(item.get('order_uid') or '')
            if not uid:
                return
            st = str(item.get('status') or 'UNKNOWN')
            now_iso = str(item.get('iso') or '')
            rec = self.orders_map.get(uid)
            if rec is None:
                rec = {
                    'order_uid': uid,
                    'opp_id': item.get('opp_id', ''),
                    'symbol': item.get('symbol', ''),
                    'role': item.get('role', ''),
                    'side': item.get('side', ''),
                    'order_type': item.get('order_type', ''),
                    'exec_mode': item.get('exec_mode', ''),
                    'exchange_order_id': item.get('exchange_order_id', ''),
                    'client_order_id': item.get('client_order_id', ''),
                    'requested_qty': item.get('requested_qty'),
                    'requested_price': item.get('requested_price'),
                    'stop_price': item.get('stop_price'),
                    'best_bid': item.get('best_bid'),
                    'best_ask': item.get('best_ask'),
                    'spread_bps': item.get('spread_bps'),
                    'created_at': now_iso,
                    'updated_at': now_iso,
                    'status': st,
                    'filled_qty': item.get('filled_qty', 0.0),
                    'avg_fill_price': item.get('avg_fill_price', 0.0),
                    'slippage_bps': item.get('slippage_bps'),
                    'latency_ms': item.get('latency_ms'),
                    'net_pnl': item.get('net_pnl'),
                    'exit_reason': item.get('exit_reason'),
                    'error': item.get('error'),
                    'history': [],
                }
                self.orders_map[uid] = rec
                self.summary['orders_total'] = int(self.summary.get('orders_total', 0)) + 1
            else:
                for k in ('exchange_order_id', 'client_order_id', 'filled_qty',
                          'avg_fill_price', 'slippage_bps', 'latency_ms',
                          'net_pnl', 'exit_reason', 'error', 'exec_mode'):
                    if item.get(k) is not None and item.get(k) != '':
                        rec[k] = item[k]
                rec['status'] = st
                rec['updated_at'] = now_iso

            rec['history'].append({
                'ts': item.get('ts'),
                'iso': now_iso,
                'status': st,
                'filled_qty': item.get('filled_qty'),
                'avg_fill_price': item.get('avg_fill_price'),
                'note': item.get('note', ''),
            })
            if len(rec['history']) > 50:
                rec['history'] = rec['history'][-50:]

            # Prune rolling orders map
            cap = int(getattr(CFG, 'AUDIT_JSON_MAX_RECORDS', 2000))
            if len(self.orders_map) > cap:
                for _ok in list(self.orders_map.keys())[:len(self.orders_map) - cap]:
                    self.orders_map.pop(_ok, None)

            # Recompute status breakdown
            sb = {}
            for _o in self.orders_map.values():
                _ost = str(_o.get('status') or '?')
                sb[_ost] = sb.get(_ost, 0) + 1
            self.summary['orders_by_status'] = sb
            self._dirty = True

    def _flush_json(self) -> None:
        if not self._dirty or not self.json_path:
            return
        try:
            payload = {
                'mode': self.mode,
                'updated_at': datetime.now(timezone.utc).isoformat(),
                'summary': self.summary,
                'opportunities': self.opps_list,
                'orders': self.orders_map,
            }
            tmp = self.json_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, default=str)
            os.replace(tmp, self.json_path)
            self._dirty = False
            self._last_json_flush = time.time()
        except Exception as e:
            log.debug(f"[Audit] json flush failed: {e}")

    def _drain_and_flush(self, force: bool = False) -> None:
        batch = []
        while True:
            try:
                batch.append(self.q.get_nowait())
            except Exception:
                break
        if batch and self.jsonl_path:
            try:
                with open(self.jsonl_path, "a", encoding="utf-8") as jfh:
                    for it in batch:
                        self._apply_item(it, jfh)
            except Exception as e:
                log.debug(f"[Audit] jsonl write failed: {e}")
        flush_iv = float(getattr(CFG, 'AUDIT_JSON_FLUSH_S', 5.0))
        if force or (self._dirty and (time.time() - self._last_json_flush) >= flush_iv):
            self._flush_json()

    def _worker(self) -> None:
        while not self.stop_ev.is_set():
            self._drain_and_flush(force=False)
            self.stop_ev.wait(0.5)
        self._drain_and_flush(force=True)


_AUDIT = _AsyncAuditManager()
_audit_atexit_mod.register(_AUDIT.stop)


def _audit_opp_dedup_key(sig) -> str:
    try:
        _ts = pd.Timestamp(sig.timestamp)
        if _ts.tz is None:
            _ts = _ts.tz_localize('UTC')
        return f"{sig.symbol}|{int(_ts.timestamp())}|{sig.action}"
    except Exception:
        return f"{getattr(sig, 'symbol', '?')}|{getattr(sig, 'close_idx', 0)}|{getattr(sig, 'action', '?')}"


def _audit_build_opp_snapshot(sig, ad) -> Dict:
    fi = int(getattr(sig, 'feat_idx', -1))
    ci = int(getattr(sig, 'close_idx', -1))
    p_sig = float(getattr(sig, 'price', 0.0) or 0.0)
    sl = float(getattr(sig, 'sl', 0.0) or 0.0)
    tp = float(getattr(sig, 'tp1', 0.0) or 0.0)
    sl_dist = abs(p_sig - sl)
    snap = {
        '_kind': 'opp',
        'ts': time.time(),
        'iso': datetime.now(timezone.utc).isoformat(),
        'opp_id': f"{sig.symbol.replace('/', '_')}_{int(time.time())}_{ci}_{sig.action}",
        'dedup_key': _audit_opp_dedup_key(sig),
        'symbol': str(sig.symbol),
        'action': str(sig.action),
        'timeframe': str(CFG.timeframe),
        'bar_open_ts': str(sig.timestamp),
        'close_idx': ci,
        'feat_idx': fi,
        'score': float(getattr(sig, 'score', 0.0)),
        'signal_price': p_sig,
        'sl': sl,
        'tp1': tp,
        'sl_dist_frac': (sl_dist / p_sig) if p_sig > 0 else 0.0,
        'rr_design': (abs(tp - p_sig) / sl_dist) if sl_dist > 1e-12 else 0.0,
        'atr': float(getattr(sig, 'atr', 0.0)),
        'adv_usd': float(getattr(sig, 'adv_usd', 0.0)),
        'tri_val': float(getattr(sig, 'tri_val', 0.0)),
        'T_info': float(getattr(sig, 'T_info_val', 0.0)),
        'dynamic_risk': float(getattr(sig, 'dynamic_risk', 0.0)),
        'P_activation': float(getattr(sig, 'mfal_p_act', 0.0)),
    }
    if ad is not None:
        try:
            if 0 <= ci < len(ad.closes):
                snap['bar_close_px'] = float(ad.closes[ci])
                snap['bar_high_px'] = float(ad.highs[ci])
                snap['bar_low_px'] = float(ad.lows[ci])
                snap['bar_volume'] = float(ad.volumes[ci])
            if 0 <= ci < len(ad.ema200):
                snap['ema200'] = float(ad.ema200[ci])
                if ci >= 50:
                    snap['ema_slope_50'] = float((ad.ema200[ci] - ad.ema200[ci - 50]) / 50.0)
            if 0 <= fi < len(ad.E_therm):
                snap['sigma_bar'] = float(ad.E_therm[fi])
                snap['geodesic_accel'] = float(ad.geodesic_accel[fi])
                snap['friction'] = float(ad.friction[fi])
                snap['gauge_force'] = float(ad.gauge_force[fi])
                snap['delta_gap'] = float(ad.delta_gap[fi])
                snap['H'] = float(ad.H[fi])
                snap['dH'] = float(ad.dH[fi])
                snap['dF'] = float(ad.dF[fi])
                snap['V'] = float(ad.V[fi])
                snap['C'] = float(ad.C[fi])
            if 0 <= ci < len(ad.closes):
                _zw = ad.closes[max(0, ci - CFG.N): ci]
                if len(_zw) >= 2 and np.std(_zw) > 1e-12:
                    snap['z_dev'] = float((ad.closes[ci] - np.mean(_zw)) / np.std(_zw))
        except Exception:
            pass
    try:
        sig._audit_opp_id = snap['opp_id']
    except Exception:
        pass
    return snap


def _audit_emit_opp(snap: Dict, decision: str, reject_reason: str = "",
                    extra: Optional[Dict] = None) -> None:
    if not snap:
        return
    dkey = snap.get('dedup_key', '')
    if dkey and dkey in _AUDIT.seen_opps:
        return
    if dkey:
        _AUDIT.seen_opps.add(dkey)
        if len(_AUDIT.seen_opps) > 5000:
            _AUDIT.seen_opps.clear()

    snap['decision'] = decision
    snap['reject_reason'] = reject_reason
    if extra:
        snap.update(extra)

    if getattr(CFG, 'AUDIT_LOG_OPPORTUNITIES', True):
        _sym = snap.get('symbol', '?')
        _act = snap.get('action', '?')
        _sc = float(snap.get('score', 0.0) or 0.0)
        _px = float(snap.get('signal_price', 0.0) or 0.0)
        _sl_f = float(snap.get('sl_dist_frac', 0.0) or 0.0) * 100.0
        _gf = float(snap.get('gauge_force', 0.0) or 0.0)
        _zd = float(snap.get('z_dev', 0.0) or 0.0)
        _fr = snap.get('funding_rate')
        _fr_s = f" fund={_fr*100:+.4f}%" if _fr is not None else ""
        if decision == 'ACCEPTED':
            log.info(
                f"[OppAudit] ACCEPT {_act} {_sym} @ {_px:.6f} | "
                f"score={_sc:.2f} z={_zd:+.2f} gauge={_gf:.4f} sl={_sl_f:.2f}% "
                f"qty={snap.get('qty', 0):.6f} lev={snap.get('leverage', '?')}x "
                f"risk={float(snap.get('dynamic_risk', 0))*100:.2f}%{_fr_s} "
                f"id={snap.get('opp_id')}"
            )
        else:
            log.info(
                f"[OppAudit] REJECT {_act} {_sym} @ {_px:.6f} | "
                f"reason={reject_reason} | score={_sc:.2f} z={_zd:+.2f} "
                f"gauge={_gf:.4f} sl={_sl_f:.2f}%{_fr_s}"
            )
    _AUDIT._enqueue(snap)


def _audit_emit_order(order_uid: str, opp_id: str, sym: str, role: str,
                      status: str, **fields) -> None:
    if not getattr(CFG, 'AUDIT_ENABLED', True):
        return
    ev = {
        '_kind': 'order',
        'ts': time.time(),
        'iso': datetime.now(timezone.utc).isoformat(),
        'order_uid': str(order_uid),
        'opp_id': str(opp_id or ''),
        'symbol': str(sym),
        'role': str(role),
        'status': str(status),
    }
    ev.update(fields)
    if getattr(CFG, 'AUDIT_LOG_ORDERS', True):
        _px_s = ev.get('avg_fill_price') or ev.get('requested_price') or ev.get('stop_price') or 0.0
        _fq = ev.get('filled_qty')
        _rq = ev.get('requested_qty')
        _q_s = f"filled={_fq}/{_rq}" if (_fq is not None and _rq is not None) else f"qty={_rq or _fq or '?'}"
        _err = f" err={ev.get('error')}" if ev.get('error') else ""
        _note = f" [{ev.get('note')}]" if ev.get('note') else ""
        log.info(
            f"[OrderAudit] {role} {sym} status={status} mode={ev.get('exec_mode', '-')} "
            f"px={float(_px_s or 0):.6f} {_q_s} oid={ev.get('exchange_order_id', '-')}{_note}{_err}"
        )
    _AUDIT._enqueue(ev)


# ════════════════════════════════════════════════════════════════
# § 18.99  PHASE-1 LIVE HARDENING HELPERS"""

    src = replace_once(
        src,
        "# ════════════════════════════════════════════════════════════════\n# § 18.99  PHASE-1 LIVE HARDENING HELPERS",
        phase2_helpers,
        "inject_phase2_helpers",
    )

    # ── 3. Hook _safe_api_call into _lv_fetch_positions, _live_fetch_candles, fetch_balance, fetch_ticker ──
    src = replace_once(
        src,
        """    try:
        _rate_record(5.0)
        raw = exchange.fetch_positions(list(symbols)) if symbols else exchange.fetch_positions()""",
        """    try:
        raw = (_safe_api_call(exchange, 'fetch_positions', list(symbols), weight=5.0)
               if symbols else _safe_api_call(exchange, 'fetch_positions', weight=5.0))""",
        "safe_api_lv_fetch_positions",
    )

    src = replace_once(
        src,
        """    try:
        _rate_record(1.0 if limit < 100 else (2.0 if limit < 500 else 5.0))
    except Exception:
        pass
    if since is None:
        return exchange.fetch_ohlcv(sym, tf, limit=limit)
    return exchange.fetch_ohlcv(sym, tf, since, limit)""",
        """    _w_oh = 1.0 if limit < 100 else (2.0 if limit < 500 else 5.0)
    if since is None:
        return _safe_api_call(exchange, 'fetch_ohlcv', sym, tf, limit=limit, weight=_w_oh)
    return _safe_api_call(exchange, 'fetch_ohlcv', sym, tf, since, limit, weight=_w_oh)""",
        "safe_api_live_fetch_candles",
    )

    src = replace_once(
        src,
        """            try:
                bal = exchange.fetch_balance()""",
        """            try:
                bal = _safe_api_call(exchange, 'fetch_balance', weight=5.0)""",
        "safe_api_fetch_balance",
    )

    src = replace_once(
        src,
        """                    try:
                        _tk = exchange.fetch_ticker(sym)
                        _rate_record(float(getattr(CFG,
                            'LIVE_PRICE_RATE_WEIGHT', 2.0)))""",
        """                    try:
                        _tk = _safe_api_call(
                            exchange, 'fetch_ticker', sym,
                            weight=float(getattr(CFG, 'LIVE_PRICE_RATE_WEIGHT', 2.0)),
                            retries=1,
                        )""",
        "safe_api_fetch_ticker",
    )

    # ── 4. Hook OrderAudit into _place_protective_orders, _sweep_pending_once, place_pending_entry, run_live ──
    src = replace_once(
        src,
        """        _ok = (placed['sl'] and placed['tp']
               and (placed['partial_tp'] or not _partial_enabled))
        if _ok:
            return True""",
        """        _prot_uid_base = str(pos.get('order_uid') or pos.get('_sym') or sym)
        if placed['sl'] and _ex_sl is None:
            _audit_emit_order(
                f"{_prot_uid_base}_SL", pos.get('opp_id', ''), sym, 'PROTECTIVE_SL',
                'OPEN', side=close_side, order_type=('STOP' if _use_sl_limit else 'STOP_MARKET'),
                requested_qty=qty, stop_price=sl,
                exec_mode=('stop_limit' if _use_sl_limit else 'stop_market'),
                note=f"buf={_sl_buf*100:.2f}%",
            )
        if placed['partial_tp'] and _ex_tp_partial is None:
            _audit_emit_order(
                f"{_prot_uid_base}_PTP", pos.get('opp_id', ''), sym, 'PROTECTIVE_PARTIAL_TP',
                'OPEN', side=close_side, order_type='TAKE_PROFIT_MARKET',
                requested_qty=_partial_qty, stop_price=_partial_price,
            )
        if placed['tp'] and _ex_tp_full is None:
            _audit_emit_order(
                f"{_prot_uid_base}_TP", pos.get('opp_id', ''), sym, 'PROTECTIVE_TP',
                'OPEN', side=close_side, order_type='TAKE_PROFIT_MARKET',
                requested_qty=(_full_qty if _partial_enabled else qty), stop_price=tp,
            )

        _ok = (placed['sl'] and placed['tp']
               and (placed['partial_tp'] or not _partial_enabled))
        if _ok:
            return True""",
        "audit_protective_orders",
    )

    src = replace_once(
        src,
        """    status = st.get('status', 'unknown')
    fq = float(st.get('filled') or 0.0)
    fp = float(st.get('average') or st.get('price') or rec.get('price') or 0.0)
    rec['status'] = status
    rec['filled'] = fq
    rec['avg_price'] = fp
    rec['updated_ts'] = time.time()
    return rec""",
        """    prev_status = str(rec.get('status') or '')
    prev_filled = float(rec.get('filled') or 0.0)
    status = st.get('status', 'unknown')
    fq = float(st.get('filled') or 0.0)
    fp = float(st.get('average') or st.get('price') or rec.get('price') or 0.0)
    rec['status'] = status
    rec['filled'] = fq
    rec['avg_price'] = fp
    rec['updated_ts'] = time.time()
    if status != prev_status or abs(fq - prev_filled) > 1e-12:
        _st_norm = ('PARTIAL' if (fq > 0 and status in ('open', 'new', 'partially_filled'))
                    else str(status).upper())
        if _st_norm == 'CLOSED':
            _st_norm = 'FILLED' if fq > 0 else 'CLOSED'
        _audit_emit_order(
            rec.get('order_uid') or str(oid), rec.get('opp_id', ''), sym,
            'ENTRY', _st_norm,
            exchange_order_id=str(oid), side=rec.get('side', ''),
            exec_mode=rec.get('execution_mode', ''),
            requested_qty=rec.get('qty'), requested_price=rec.get('price'),
            filled_qty=fq, avg_fill_price=fp,
        )
    return rec""",
        "audit_sweep_pending_once",
    )

    src = replace_once(
        src,
        """def place_pending_entry(exchange, sym: str, side: str, qty: float,
                        sig, timeout_s: float, leverage: int,
                        ad=None,
                        explicit_target: Optional[float] = None
                        ) -> Optional[Dict]:
    \"\"\"
    Place a single Post-Only order and register it as pending (non-blocking).
    Returns the pending record or None on failure.
    \"\"\"""",
        """def place_pending_entry(exchange, sym: str, side: str, qty: float,
                        sig, timeout_s: float, leverage: int,
                        ad=None,
                        explicit_target: Optional[float] = None
                        ) -> Optional[Dict]:
    \"\"\"
    Place a single Post-Only order and register it as pending (non-blocking).
    Returns the pending record or None on failure.
    \"\"\"
    _t_place_start = time.time()
    _audit_uid = _AUDIT.new_order_uid(sym, 'ENTRY')
    _audit_opp_id = str(getattr(sig, '_audit_opp_id', '') or '')""",
        "audit_place_pending_start",
    )

    src = replace_once(
        src,
        """        # ══ [SING-TIMING Layer 2] نمط التنفيذ ══
        'execution_mode': str(_exec_mode),
        'marketable_px': (float(_marketable_px)
                           if _marketable_px is not None else 0.0),
    }
    _PENDING_ORDERS[sym] = rec""",
        """        # ══ [SING-TIMING Layer 2] نمط التنفيذ ══
        'execution_mode': str(_exec_mode),
        'marketable_px': (float(_marketable_px)
                           if _marketable_px is not None else 0.0),
        'order_uid': _audit_uid,
        'opp_id': _audit_opp_id,
    }
    _lat_ms = round((time.time() - _t_place_start) * 1000.0, 1)
    _sp_bps = ((_ob_ask - _ob_bid) / ((_ob_ask + _ob_bid) * 0.5) * 1e4
               if (_ob_bid > 0 and _ob_ask > 0) else None)
    _audit_emit_order(
        _audit_uid, _audit_opp_id, sym, 'ENTRY', 'SUBMITTED',
        exchange_order_id=rec['order_id'], side=side, order_type='limit' if _exec_mode != 'market' else 'market',
        exec_mode=str(_exec_mode), requested_qty=float(qty), requested_price=float(target),
        best_bid=(_ob_bid if _ob_bid > 0 else None), best_ask=(_ob_ask if _ob_ask > 0 else None),
        spread_bps=(round(_sp_bps, 2) if _sp_bps is not None else None),
        latency_ms=_lat_ms, note=f"lev={leverage}x",
    )
    _PENDING_ORDERS[sym] = rec""",
        "audit_place_pending_end",
    )

    src = replace_once(
        src,
        "        '_orig_score': float(rec.get('_orig_score', 0.0)",
        """        'order_uid': str(rec.get('order_uid') or ''),
        'opp_id': str(rec.get('opp_id') or ''),
        '_orig_score': float(rec.get('_orig_score', 0.0)""",
        "audit_promote_carry_ids",
    )

    # Audit exit orders inside _lv_on_exchange_closed and run_live
    src = replace_once(
        src,
        """    log.info(f"[Exit-Cleanup] {sym} closed on exchange px={px:.6f} "
             f"net=${(net or 0.0):+.4f} src={src} reason={cls}")""",
        """    log.info(f"[Exit-Cleanup] {sym} closed on exchange px={px:.6f} "
             f"net=${(net or 0.0):+.4f} src={src} reason={cls}")
    _audit_emit_order(
        _AUDIT.new_order_uid(sym, 'EXCH_EXIT'), pos.get('opp_id', ''), sym,
        'EXCHANGE_PROTECTIVE_CLOSED', 'FILLED',
        filled_qty=float(pos.get('qty') or 0.0), avg_fill_price=float(px),
        net_pnl=float(net or 0.0), exit_reason=reason, exec_mode=src,
    )""",
        "audit_exchange_closed",
    )

    # ── 5. run_live: start/stop audit, Funding Guard, Opportunity Audit on every signal & filter ──
    src = replace_once(
        src,
        """    log.info(f"🔴 [{cfg.mode.upper()}] بدء التشغيل (State Machine v2)")""",
        """    log.info(f"🔴 [{cfg.mode.upper()}] بدء التشغيل (State Machine v2)")
    _AUDIT.start(cfg.mode)""",
        "run_live_start_audit",
    )

    src = replace_once(
        src,
        """                    del open_pos_live[sym]
                    last_exit_time[sym] = time.time()""",
        """                    _audit_emit_order(
                        _AUDIT.new_order_uid(sym, 'EXIT'), pos.get('opp_id', ''), sym,
                        'EXIT', 'FILLED', side=s, exec_mode=('market' if 'market' in exit_reason else 'marketable_or_limit'),
                        requested_qty=float(pos.get('qty') or 0.0), filled_qty=float(pos.get('qty') or 0.0),
                        avg_fill_price=float(exec_price or 0.0), net_pnl=float(_net_pnl_lg),
                        exit_reason=str(exit_reason),
                    )
                    del open_pos_live[sym]
                    last_exit_time[sym] = time.time()""",
        "run_live_audit_exit",
    )

    old_sigs_audit = """                _filter_reset_stats()
                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))

                # ══ [Rule Filter — Live] ══
                if CFG.RULE_FILTER_ENABLED:
                    if not _RULE_THRESHOLDS:
                        compute_rule_thresholds(assets)
                    sigs = filter_signals_rules(sigs, assets)

                # ══ [ML Filter — Live] ══
                if CFG.ML_FILTER_ENABLED:
                    sigs = filter_signals_ml_live(sigs, assets)
                    log_ml_live_stats()"""

    new_sigs_audit = """                _filter_reset_stats()
                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))
                _opp_snaps = {}
                for _sg_a in sigs:
                    _opp_snaps[id(_sg_a)] = _audit_build_opp_snapshot(_sg_a, assets.get(_sg_a.symbol))

                # ══ [Rule Filter — Live] ══
                if CFG.RULE_FILTER_ENABLED:
                    if not _RULE_THRESHOLDS:
                        compute_rule_thresholds(assets)
                    _before_rf = list(sigs)
                    sigs = filter_signals_rules(sigs, assets)
                    _kept_rf = {id(x) for x in sigs}
                    for _sg_rf in _before_rf:
                        if id(_sg_rf) not in _kept_rf:
                            _audit_emit_opp(_opp_snaps.get(id(_sg_rf)), 'REJECTED', 'rule_filter')

                # ══ [ML Filter — Live] ══
                if CFG.ML_FILTER_ENABLED:
                    _before_ml = list(sigs)
                    sigs = filter_signals_ml_live(sigs, assets)
                    _kept_ml = {id(x) for x in sigs}
                    for _sg_ml in _before_ml:
                        if id(_sg_ml) not in _kept_ml:
                            _audit_emit_opp(_opp_snaps.get(id(_sg_ml)), 'REJECTED', 'ml_filter')
                    log_ml_live_stats()"""

    src = replace_once(src, old_sigs_audit, new_sigs_audit, "run_live_audit_rule_ml")

    old_loop_rejects = """                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    # ══ [PARITY-PATCH v1] Bar-close staleness gate ══
                    try:
                        _tf_sec_sg = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _sig_ts_u = pd.Timestamp(sig.timestamp)
                        if _sig_ts_u.tz is None:
                            _sig_ts_u = _sig_ts_u.tz_localize('UTC')
                        _bar_close_ep = float(_sig_ts_u.timestamp()) + float(_tf_sec_sg)
                        _max_age_s = float(getattr(CFG, 'LIVE_SIGNAL_MAX_AGE_S', 0.0) or 0.0)
                        if _max_age_s <= 0.0:
                            _po_w_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
                            if _po_w_s > 0.0:
                                _max_age_s = _po_w_s
                            elif getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True):
                                _max_age_s = 300.0
                            else:
                                _max_age_s = float(_tf_sec_sg)
                        _sig_age_s = time.time() - _bar_close_ep
                        if _sig_age_s > _max_age_s:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} stale "
                                     f"({_sig_age_s:.0f}s > {_max_age_s:.0f}s) — skipped")
                            continue
                    except Exception:
                        pass

                    # ══ [EARLY-SKIP] قبل أي حساب فيزيائي ══
                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue
                    if sym in _PENDING_ORDERS:
                        log.debug(f"[Pending] {sym} already has active "
                                  f"pending — skip signal")
                        continue

                    # احتساب التعرّض الإجمالي (مراكز + معلّقات + مُراقَبة)
                    _total_exposure = (len(open_pos_live)
                                       + len(_PENDING_ORDERS)
                                       + len(_WATCHED_SIGNALS))
                    if (_total_exposure >= int(cfg.MAX_CONCURRENT_ASSETS)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                        if getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True):
                            for _rem_sig in _ordered_sigs:
                                if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                                    _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                            if _latest_bar_key is not None:
                                _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                            _save_live_consumed_signals()
                        log.debug(f"[Watch] exposure cap reached "
                                  f"({_total_exposure}≥"
                                  f"{cfg.MAX_CONCURRENT_ASSETS}) — "
                                  f"consumed bar & stopping scan")
                        break

                    # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
                    if CFG.REENTRY_COOLDOWN_ENABLED:
                        _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
                        _tf_sec_cd = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _cd_secs = CFG.REENTRY_COOLDOWN_BARS * _tf_sec_cd
                        _elapsed = time.time() - _last_t
                        if _elapsed < _cd_secs:
                            log.debug(f"[Cooldown] {sym} blocked "
                                      f"({_elapsed:.0f}s < {_cd_secs}s)")
                            continue
                    
                    # ══ [SAFETY] Adaptive correlation threshold ══
                    n_open = len(open_pos_live)
                    # أكثر مراكز → عتبة ارتباط أصرم
                    corr_thresh = cfg.CORRELATION_THRESHOLD * (
                        (0.85 ** n_open) if getattr(CFG, 'LIVE_ADAPTIVE_CORR', False) else 1.0)
                    if any(abs(corr_cache.get((sym, s), 0.0)) > corr_thresh
                           for s in open_pos_live):
                        log.debug(f"[CorrGuard] {sym} rejected "
                                  f"(threshold={corr_thresh:.3f})")
                        continue
                        
                    ad = assets[sym]

                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and len(ad.closes) >= 2):
                        _sv_ok, _sv_rsn = signal_still_valid(
                            ad, sig, len(ad.closes) - 1, max_age_bars=2
                        )
                        if not _sv_ok:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} drifted: {_sv_rsn}")
                            continue

                    _lv_clip_sl(sig, sym)
                    lmt = sig.price 
                    delta = abs(lmt - sig.sl)
                    if delta < 1e-8: continue
                    if cap_live <= cfg.CAPITAL_FLOOR + 0.1: continue

                    # ══ [SR FILTER — Live] ══
                    _live_ci = max(0, len(ad.closes) - 2)
                    _sr_ok, _sr_reason = _sr_filter_check(sig, ad, _live_ci)
                    if not _sr_ok:
                        log.info(f"[SR] {sym} rejected: {_sr_reason}")
                        continue"""

    new_loop_rejects = """                for _sig_idx_l, sig in enumerate(_ordered_sigs):
                    sym = sig.symbol
                    _op_s = _opp_snaps.get(id(sig)) or _audit_build_opp_snapshot(sig, assets.get(sym))
                    if sym in open_pos_live:
                        _audit_emit_opp(_op_s, 'REJECTED', 'already_open')
                        continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    # ══ [PARITY-PATCH v1] Bar-close staleness gate ══
                    try:
                        _tf_sec_sg = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _sig_ts_u = pd.Timestamp(sig.timestamp)
                        if _sig_ts_u.tz is None:
                            _sig_ts_u = _sig_ts_u.tz_localize('UTC')
                        _bar_close_ep = float(_sig_ts_u.timestamp()) + float(_tf_sec_sg)
                        _max_age_s = float(getattr(CFG, 'LIVE_SIGNAL_MAX_AGE_S', 0.0) or 0.0)
                        if _max_age_s <= 0.0:
                            _po_w_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
                            if _po_w_s > 0.0:
                                _max_age_s = _po_w_s
                            elif getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True):
                                _max_age_s = 300.0
                            else:
                                _max_age_s = float(_tf_sec_sg)
                        _sig_age_s = time.time() - _bar_close_ep
                        if _sig_age_s > _max_age_s:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            _audit_emit_opp(_op_s, 'REJECTED', f'stale({_sig_age_s:.0f}s>{_max_age_s:.0f}s)')
                            log.info(f"[Parity] {sym} {sig.action} stale "
                                     f"({_sig_age_s:.0f}s > {_max_age_s:.0f}s) — skipped")
                            continue
                    except Exception:
                        pass

                    if sym in _WATCHED_SIGNALS:
                        continue
                    if sym in _PENDING_ORDERS:
                        _audit_emit_opp(_op_s, 'REJECTED', 'pending_exists')
                        continue

                    _total_exposure = (len(open_pos_live)
                                       + len(_PENDING_ORDERS)
                                       + len(_WATCHED_SIGNALS))
                    if (_total_exposure >= int(cfg.MAX_CONCURRENT_ASSETS)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                        for _rem_sig in _ordered_sigs[_sig_idx_l:]:
                            _rem_snap = _opp_snaps.get(id(_rem_sig)) or _audit_build_opp_snapshot(_rem_sig, assets.get(_rem_sig.symbol))
                            _audit_emit_opp(_rem_snap, 'REJECTED', f'exposure_cap({_total_exposure}/{cfg.MAX_CONCURRENT_ASSETS})')
                        if getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True):
                            for _rem_sig in _ordered_sigs:
                                if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                                    _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                            if _latest_bar_key is not None:
                                _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                            _save_live_consumed_signals()
                        log.debug(f"[Watch] exposure cap reached "
                                  f"({_total_exposure}≥"
                                  f"{cfg.MAX_CONCURRENT_ASSETS}) — "
                                  f"consumed bar & stopping scan")
                        break

                    # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
                    if CFG.REENTRY_COOLDOWN_ENABLED:
                        _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
                        _tf_sec_cd = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _cd_secs = CFG.REENTRY_COOLDOWN_BARS * _tf_sec_cd
                        _elapsed = time.time() - _last_t
                        if _elapsed < _cd_secs:
                            _audit_emit_opp(_op_s, 'REJECTED', f'cooldown({_elapsed:.0f}s<{_cd_secs}s)')
                            log.debug(f"[Cooldown] {sym} blocked "
                                      f"({_elapsed:.0f}s < {_cd_secs}s)")
                            continue

                    # ══ [SAFETY] Adaptive correlation threshold ══
                    n_open = len(open_pos_live)
                    corr_thresh = cfg.CORRELATION_THRESHOLD * (
                        (0.85 ** n_open) if getattr(CFG, 'LIVE_ADAPTIVE_CORR', False) else 1.0)
                    if any(abs(corr_cache.get((sym, s), 0.0)) > corr_thresh
                           for s in open_pos_live):
                        _audit_emit_opp(_op_s, 'REJECTED', f'corr_guard(thr={corr_thresh:.2f})')
                        log.debug(f"[CorrGuard] {sym} rejected "
                                  f"(threshold={corr_thresh:.3f})")
                        continue

                    ad = assets[sym]

                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and len(ad.closes) >= 2):
                        _sv_ok, _sv_rsn = signal_still_valid(
                            ad, sig, len(ad.closes) - 1, max_age_bars=2
                        )
                        if not _sv_ok:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            _audit_emit_opp(_op_s, 'REJECTED', f'drift({_sv_rsn})')
                            log.info(f"[Parity] {sym} {sig.action} drifted: {_sv_rsn}")
                            continue

                    _lv_clip_sl(sig, sym)
                    lmt = sig.price
                    delta = abs(lmt - sig.sl)
                    if delta < 1e-8:
                        _audit_emit_opp(_op_s, 'REJECTED', 'zero_sl_delta')
                        continue
                    if cap_live <= cfg.CAPITAL_FLOOR + 0.1:
                        _audit_emit_opp(_op_s, 'REJECTED', 'capital_floor')
                        continue

                    # ══ [SR FILTER — Live] ══
                    _live_ci = max(0, len(ad.closes) - 2)
                    _sr_ok, _sr_reason = _sr_filter_check(sig, ad, _live_ci)
                    if not _sr_ok:
                        _audit_emit_opp(_op_s, 'REJECTED', f'sr_filter({_sr_reason})')
                        log.info(f"[SR] {sym} rejected: {_sr_reason}")
                        continue

                    # ══ [PHASE-2] Live Funding Rate Guard ══
                    _fg_ok, _fg_rate, _fg_rsn = _check_funding_guard(exchange, sym, sig.action)
                    if _fg_rate is not None:
                        _op_s['funding_rate'] = float(_fg_rate)
                    if not _fg_ok:
                        _audit_emit_opp(_op_s, 'REJECTED', _fg_rsn)
                        log.info(f"[FundingGuard] {sym} {sig.action} rejected: {_fg_rsn}")
                        continue"""

    src = replace_once(src, old_loop_rejects, new_loop_rejects, "run_live_opp_audit_and_funding")

    # Audit remaining rejections (budget, lev_cap, min_notional, setup, pending) & ACCEPTED!
    src = replace_once(
        src,
        """                    risk_frac = compute_portfolio_risk_frac(sig, cap_live, _open_for_budget, CFG)
                    if risk_frac <= 0.0:
                        log.debug(f"[Budget] {sym} skipped: no heat budget")
                        continue""",
        """                    risk_frac = compute_portfolio_risk_frac(sig, cap_live, _open_for_budget, CFG)
                    if risk_frac <= 0.0:
                        _audit_emit_opp(_op_s, 'REJECTED', 'no_heat_budget')
                        log.debug(f"[Budget] {sym} skipped: no heat budget")
                        continue""",
        "audit_budget_reject",
    )

    src = replace_once(
        src,
        """                    if dynamic_leverage < int(cfg.LEVERAGE_MIN):
                        log.info(
                            f"[LevCap] {sym} leverage {dynamic_leverage}x "
                            f"< LEVERAGE_MIN={cfg.LEVERAGE_MIN}x — skip signal"
                        )
                        continue""",
        """                    if dynamic_leverage < int(cfg.LEVERAGE_MIN):
                        _audit_emit_opp(_op_s, 'REJECTED', f'lev_cap({dynamic_leverage}x<{cfg.LEVERAGE_MIN}x)')
                        log.info(
                            f"[LevCap] {sym} leverage {dynamic_leverage}x "
                            f"< LEVERAGE_MIN={cfg.LEVERAGE_MIN}x — skip signal"
                        )
                        continue""",
        "audit_lev_cap_reject",
    )

    src = replace_once(
        src,
        """                    if max_notional < _eff_min_not:
                        log.info(
                            f"[MinNotional] {sym} skip: max_notional=${max_notional:.2f} "
                            f"< exchange_min=${_eff_min_not:.2f}"
                        )
                        continue""",
        """                    if max_notional < _eff_min_not:
                        _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(max=${max_notional:.2f}<min=${_eff_min_not:.2f})')
                        log.info(
                            f"[MinNotional] {sym} skip: max_notional=${max_notional:.2f} "
                            f"< exchange_min=${_eff_min_not:.2f}"
                        )
                        continue""",
        "audit_min_not_reject1",
    )

    src = replace_once(
        src,
        """                        if not _rec_ok_lv:
                            log.info(
                                f"[MinNotional] {sym} skip: notional=${qty*lmt:.2f} < "
                                f"min=${_eff_min_not:.2f}"
                            )
                            continue""",
        """                        if not _rec_ok_lv:
                            _audit_emit_opp(_op_s, 'REJECTED', f'min_notional(size=${qty*lmt:.2f}<min=${_eff_min_not:.2f})')
                            log.info(
                                f"[MinNotional] {sym} skip: notional=${qty*lmt:.2f} < "
                                f"min=${_eff_min_not:.2f}"
                            )
                            continue""",
        "audit_min_not_reject2",
    )

    src = replace_once(
        src,
        """                        if _has_exch_pos:
                            log.warning(
                                f"[Entry-Cleanup] {sym} exchange has an "
                                f"open position not in local state — "
                                f"skipping entry. Next reconcile will "
                                f"adopt it."
                            )
                            continue""",
        """                        if _has_exch_pos:
                            _audit_emit_opp(_op_s, 'REJECTED', 'exchange_position_exists')
                            log.warning(
                                f"[Entry-Cleanup] {sym} exchange has an "
                                f"open position not in local state — "
                                f"skipping entry. Next reconcile will "
                                f"adopt it."
                            )
                            continue""",
        "audit_exch_pos_reject",
    )

    src = replace_once(
        src,
        """                        if not ensure_symbol_setup(exchange, sym, dynamic_leverage,
                                                    margin_mode='isolated'):
                            log.warning(f"[Entry] {sym} setup failed — skip")
                            continue""",
        """                        if not ensure_symbol_setup(exchange, sym, dynamic_leverage,
                                                    margin_mode='isolated'):
                            _audit_emit_opp(_op_s, 'REJECTED', 'symbol_setup_failed')
                            log.warning(f"[Entry] {sym} setup failed — skip")
                            continue""",
        "audit_setup_reject",
    )

    src = replace_once(
        src,
        """                            if rec is None:
                                _sk = _live_sig_key(sym, sig)
                                _LIVE_SIG_FAIL_COUNTS[_sk] = _LIVE_SIG_FAIL_COUNTS.get(_sk, 0) + 1
                                if _LIVE_SIG_FAIL_COUNTS[_sk] >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue""",
        """                            if rec is None:
                                _sk = _live_sig_key(sym, sig)
                                _LIVE_SIG_FAIL_COUNTS[_sk] = _LIVE_SIG_FAIL_COUNTS.get(_sk, 0) + 1
                                if _LIVE_SIG_FAIL_COUNTS[_sk] >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                _audit_emit_opp(_op_s, 'REJECTED', 'place_pending_rejected')
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            _audit_emit_opp(_op_s, 'ACCEPTED', '', extra={
                                'qty': float(rec.get('qty', qty)),
                                'leverage': int(dynamic_leverage),
                                'notional_usd': float(rec.get('qty', qty) * rec.get('price', lmt)),
                                'dynamic_risk': float(risk_frac),
                                'mmr': float(_mmr_sig or 0.02),
                                'order_uid': str(rec.get('order_uid', '')),
                                'exchange_order_id': str(rec.get('order_id', '')),
                                'exec_mode': str(rec.get('execution_mode', '')),
                            })
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue""",
        "audit_place_pending_verdict",
    )

    src = replace_once(
        src,
        """        except KeyboardInterrupt: 
            log.info("تم إيقاف الروبوت يدوياً.")
            break""",
        """        except KeyboardInterrupt:
            log.info("تم إيقاف الروبوت يدوياً.")
            _AUDIT.stop()
            break""",
        "run_live_stop_audit_on_exit",
    )

    # ── 6. main(): Phase-2 CLI options ──
    src = replace_once(
        src,
        """    p.add_argument("--no-recovery-floor", action="store_true",
                   help="[Phase-1] Disable small-account recovery min-notional floor")
    args = p.parse_args()""",
        """    p.add_argument("--no-recovery-floor", action="store_true",
                   help="[Phase-1] Disable small-account recovery min-notional floor")
    p.add_argument("--no-funding-guard", action="store_true",
                   help="[Phase-2] Disable live funding rate guard")
    p.add_argument("--max-funding-bps", type=float, default=None,
                   help="[Phase-2] Max adverse funding rate in bps (default: 8.0)")
    p.add_argument("--no-audit", action="store_true",
                   help="[Phase-2] Disable async opportunity/order JSON & log audit")
    args = p.parse_args()""",
        "main_cli_phase2",
    )

    src = replace_once(
        src,
        """    if getattr(args, "no_recovery_floor", False):
        CFG.LIVE_RECOVERY_FLOOR_ENABLED = False""",
        """    if getattr(args, "no_recovery_floor", False):
        CFG.LIVE_RECOVERY_FLOOR_ENABLED = False
    if getattr(args, "no_funding_guard", False):
        CFG.LIVE_FUNDING_GUARD_ENABLED = False
    if getattr(args, "max_funding_bps", None) is not None:
        CFG.LIVE_FUNDING_MAX_ADVERSE_RATE = float(args.max_funding_bps) * 1e-4
    if getattr(args, "no_audit", False):
        CFG.AUDIT_ENABLED = False""",
        "main_wire_phase2",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Apply Phase-2 Hardening & Zero-Latency Audit to v3_1"
    )
    parser.add_argument("--target", default=TARGET_DEFAULT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.target):
        print(f"ERROR: Target not found: {args.target}", file=sys.stderr)
        sys.exit(1)

    if args.restore:
        d = os.path.dirname(os.path.abspath(args.target)) or "."
        b = os.path.basename(args.target) + ".bak_before_phase2_"
        baks = sorted(f for f in os.listdir(d) if f.startswith(b))
        if not baks:
            print("ERROR: No Phase-2 backup found.", file=sys.stderr)
            sys.exit(1)
        latest = os.path.join(d, baks[-1])
        shutil.copy2(latest, args.target)
        print(f"Restored {args.target} from {latest}")
        return

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_phase2_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All Phase-2 anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_before_phase2_{ts}"
    shutil.copy2(args.target, bak)
    tmp = f"{args.target}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(patched)
    os.replace(tmp, args.target)

    print(f"SUCCESS: Patched {args.target}")
    print(f"BACKUP : {bak}")
    print("AST    : Valid Python syntax verified.")


if __name__ == "__main__":
    main()
