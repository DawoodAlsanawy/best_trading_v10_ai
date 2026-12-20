#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #1: Maker -> Marketable retry when market price is ALREADY
favorable relative to our target price.

Scope (ONLY touches Maker entry placement):
  1. Header marker: [MAKER-TO-MARKETABLE-PATCH-APPLIED]
  2. _execute_sliced_limit_entry(): if favorable cross (BUY: ask <= target,
     SELL: bid >= target), route to sliced marketable entry immediately.
  3. place_pending_entry():
       - Slicer dispatch: treat favorable cross as marketable.
       - Single-order GTX path:
           * Before sending GTX: if best_ask <= target (BUY) or
             best_bid >= target (SELL), send target-capped Marketable-Limit
             ('maker_to_marketable').
           * On -5022 rejection: refresh orderbook; if favorable cross now
             holds, retry immediately as target-capped Marketable-Limit.
           * When market is NOT favorable (worse than target), preserves
             strict GTX Maker behavior (never chases worse prices).
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7.py"
PATCH_MARKER = "# ═══ [MAKER-TO-MARKETABLE-PATCH-APPLIED] ═══"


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
            name="2. place_pending_entry Maker->Marketable on favorable price (pre-check, -5022, slicer)",
            old=(
                "    # ══ [PHASE-3] Multi-Chunk Quantum Slicer Dispatch ══\n"
                "    if getattr(CFG, 'SLICER_ENABLED', True):\n"
                "        _use_mkt_sl = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        _is_mkt_sl = (_exec_mode != \"gtx\") or _use_mkt_sl\n"
                "        _ob_sl = None\n"
                "        try:\n"
                "            _ob_sl = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "        except Exception:\n"
                "            pass\n"
                "        _ref_px_sl = float((_ob_sl['asks'][0][0] if (_ob_sl and side == 'buy') else _ob_sl['bids'][0][0])\n"
                "                           if (_ob_sl and _ob_sl.get('bids') and _ob_sl.get('asks')) else target)\n"
                "        _chunks_sl = _plan_order_chunks(\n"
                "            exchange, sym, qty, _ref_px_sl,\n"
                "            is_market_like=_is_mkt_sl, ob=_ob_sl, side=side,\n"
                "        )\n"
                "        if len(_chunks_sl) > 1:\n"
                "            if _is_mkt_sl:\n"
                "                return _execute_sliced_marketable_entry(\n"
                "                    exchange, sym, side, qty, _chunks_sl, sig, ad, leverage,\n"
                "                    timeout_s, _audit_uid, _audit_opp_id, _t_place_start,\n"
                "                )\n"
                "            return _execute_sliced_limit_entry(\n"
                "                exchange, sym, side, qty, _chunks_sl, target, sig, ad, leverage,\n"
                "                timeout_s, _audit_uid, _audit_opp_id, _t_place_start,\n"
                "            )\n"
                "\n"
                "    # ══ وضع الأمر النهائي ══\n"
                "    if _exec_mode == \"gtx\":\n"
                "        _use_mkt = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        if not _use_mkt:\n"
                "            # Pure GTX Post-Only Maker path with dynamic σ-scaled clamp + defer tagging\n"
                "            _gtx_target = float(target)\n"
                "            _max_clamp_bps = _compute_dynamic_clamp_bps(ad, sig)\n"
                "            if _ob_bid <= 0.0 or _ob_ask <= 0.0:\n"
                "                try:\n"
                "                    _ob_g = exchange.fetch_order_book(sym, limit=5)\n"
                "                    _ob_bid = float(_ob_g['bids'][0][0])\n"
                "                    _ob_ask = float(_ob_g['asks'][0][0])\n"
                "                except Exception:\n"
                "                    pass\n"
                "            _tick_g = _get_tick_size(exchange, sym) or (_gtx_target * 1e-5)\n"
                "\n"
                "            def _clamp_gtx(_tgt, _bb, _ba):\n"
                "                if _bb <= 0 or _ba <= 0:\n"
                "                    return _tgt, True\n"
                "                _c = _tgt\n"
                "                if side == 'buy' and _tgt >= _ba:\n"
                "                    _c = min(_bb, _ba - _tick_g)\n"
                "                elif side == 'sell' and _tgt <= _bb:\n"
                "                    _c = max(_ba, _bb + _tick_g)\n"
                "                _drift_c = abs(_tgt - _c) / max(_tgt, 1e-12) * 1e4\n"
                "                if _drift_c > _max_clamp_bps:\n"
                "                    return _c, False\n"
                "                return _c, True\n"
                "\n"
                "            _gtx_target, _clamp_ok = _clamp_gtx(_gtx_target, _ob_bid, _ob_ask)\n"
                "            if not _clamp_ok:\n"
                "                try:\n"
                "                    sig._defer_reason = f'clamp_exceeded({_max_clamp_bps:.1f}bps)'\n"
                "                except Exception:\n"
                "                    pass\n"
                "                log.info(\n"
                "                    f\"[Pending] {sym} GTX-Maker deferred: price crossed beyond \"\n"
                "                    f\"dynamic clamp ({_max_clamp_bps:.1f}bps)\"\n"
                "                )\n"
                "                return None\n"
                "\n"
                "            _o_ok = False\n"
                "            for _gtx_try in range(2):\n"
                "                try:\n"
                "                    _t_snap = float(exchange.price_to_precision(sym, _gtx_target))\n"
                "                    _slicer_throttle_order_rate()\n"
                "                    o = exchange.create_order(\n"
                "                        sym, 'limit', side, qty, _t_snap,\n"
                "                        params={'timeInForce': 'GTX'}\n"
                "                    )\n"
                "                    target = _t_snap\n"
                "                    _o_ok = True\n"
                "                    log.info(\n"
                "                        f\"[Pending] {sym} {sig.action} GTX-Maker \"\n"
                "                        f\"@ {target:.6f} qty={qty:.6f}\"\n"
                "                    )\n"
                "                    break\n"
                "                except Exception as e:\n"
                "                    _emsg_g = str(e)\n"
                "                    if \"-5022\" in _emsg_g or \"post only\" in _emsg_g.lower():\n"
                "                        if _gtx_try == 0:\n"
                "                            try:\n"
                "                                _ob_r = exchange.fetch_order_book(sym, limit=5)\n"
                "                                _bb2 = float(_ob_r['bids'][0][0])\n"
                "                                _ba2 = float(_ob_r['asks'][0][0])\n"
                "                                _gtx_target, _ok2 = _clamp_gtx(_gtx_target, _bb2, _ba2)\n"
                "                                if _ok2:\n"
                "                                    continue\n"
                "                            except Exception:\n"
                "                                pass\n"
                "                        try:\n"
                "                            sig._defer_reason = 'post_only_5022'\n"
                "                        except Exception:\n"
                "                            pass\n"
                "                    log.info(f\"[Pending] {sym} GTX-Maker rejected @ {_gtx_target:.6f}: {e}\")\n"
                "                    return None\n"
                "            if not _o_ok:\n"
                "                return None"
            ),
            new=(
                "    def _is_favorable_cross(_tgt: float, _bb: float, _ba: float) -> bool:\n"
                "        if side == 'buy':\n"
                "            return _ba > 0.0 and _ba <= _tgt\n"
                "        return _bb > 0.0 and _bb >= _tgt\n"
                "\n"
                "    # ══ [PHASE-3] Multi-Chunk Quantum Slicer Dispatch ══\n"
                "    if getattr(CFG, 'SLICER_ENABLED', True):\n"
                "        _use_mkt_sl = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        _ob_sl = None\n"
                "        try:\n"
                "            _ob_sl = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "        except Exception:\n"
                "            pass\n"
                "        _bb_sl = float(_ob_sl['bids'][0][0]) if (_ob_sl and _ob_sl.get('bids')) else 0.0\n"
                "        _ba_sl = float(_ob_sl['asks'][0][0]) if (_ob_sl and _ob_sl.get('asks')) else 0.0\n"
                "        _fav_sl = (not _use_mkt_sl) and _is_favorable_cross(float(target), _bb_sl, _ba_sl)\n"
                "        _is_mkt_sl = (_exec_mode != \"gtx\") or _use_mkt_sl or _fav_sl\n"
                "        _ref_px_sl = float((_ba_sl if side == 'buy' else _bb_sl) if (_bb_sl > 0 and _ba_sl > 0) else target)\n"
                "        _chunks_sl = _plan_order_chunks(\n"
                "            exchange, sym, qty, _ref_px_sl,\n"
                "            is_market_like=_is_mkt_sl, ob=_ob_sl, side=side,\n"
                "        )\n"
                "        if len(_chunks_sl) > 1:\n"
                "            if _fav_sl:\n"
                "                log.info(\n"
                "                    f\"[Slicer-Maker->Marketable] {sym} favorable market \"\n"
                "                    f\"(bid={_bb_sl:.6f}, ask={_ba_sl:.6f}, target={target:.6f}) -> sliced marketable\"\n"
                "                )\n"
                "            if _is_mkt_sl:\n"
                "                return _execute_sliced_marketable_entry(\n"
                "                    exchange, sym, side, qty, _chunks_sl, sig, ad, leverage,\n"
                "                    timeout_s, _audit_uid, _audit_opp_id, _t_place_start,\n"
                "                )\n"
                "            return _execute_sliced_limit_entry(\n"
                "                exchange, sym, side, qty, _chunks_sl, target, sig, ad, leverage,\n"
                "                timeout_s, _audit_uid, _audit_opp_id, _t_place_start,\n"
                "            )\n"
                "\n"
                "    def _place_maker_to_marketable(_tgt: float, _bb: float, _ba: float, reason_tag: str):\n"
                "        nonlocal _exec_mode, _marketable_px, target, _ob_bid, _ob_ask\n"
                "        _buf_m2m = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0)) * 1e-4\n"
                "        if side == 'buy':\n"
                "            _raw_px = min(float(_tgt), _ba * (1.0 + _buf_m2m)) if _ba > 0.0 else float(_tgt)\n"
                "        else:\n"
                "            _raw_px = max(float(_tgt), _bb * (1.0 - _buf_m2m)) if _bb > 0.0 else float(_tgt)\n"
                "        try:\n"
                "            _mk_p = float(exchange.price_to_precision(sym, _raw_px))\n"
                "        except Exception:\n"
                "            _mk_p = float(_raw_px)\n"
                "        _slicer_throttle_order_rate()\n"
                "        _ord = exchange.create_order(sym, 'limit', side, qty, _mk_p, params={})\n"
                "        _exec_mode = \"maker_to_marketable\"\n"
                "        _marketable_px = _mk_p\n"
                "        target = _mk_p\n"
                "        _ob_bid, _ob_ask = _bb, _ba\n"
                "        log.info(\n"
                "            f\"[Pending] {sym} {sig.action} Maker->Marketable ({reason_tag}) \"\n"
                "            f\"@ {_mk_p:.6f} (target={_tgt:.6f}, bid={_bb:.6f}, ask={_ba:.6f}, qty={qty:.6f})\"\n"
                "        )\n"
                "        return _ord\n"
                "\n"
                "    # ══ وضع الأمر النهائي ══\n"
                "    if _exec_mode == \"gtx\":\n"
                "        _use_mkt = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        if not _use_mkt:\n"
                "            # Pure GTX Post-Only Maker path, converting to Marketable when market is already better\n"
                "            _orig_maker_target = float(target)\n"
                "            _gtx_target = _orig_maker_target\n"
                "            _max_clamp_bps = _compute_dynamic_clamp_bps(ad, sig)\n"
                "            if _ob_bid <= 0.0 or _ob_ask <= 0.0:\n"
                "                try:\n"
                "                    _ob_g = exchange.fetch_order_book(sym, limit=5)\n"
                "                    _ob_bid = float(_ob_g['bids'][0][0])\n"
                "                    _ob_ask = float(_ob_g['asks'][0][0])\n"
                "                except Exception:\n"
                "                    pass\n"
                "\n"
                "            if _is_favorable_cross(_orig_maker_target, _ob_bid, _ob_ask):\n"
                "                try:\n"
                "                    o = _place_maker_to_marketable(_orig_maker_target, _ob_bid, _ob_ask, \"favorable_book\")\n"
                "                except Exception as _m2m_e:\n"
                "                    log.warning(f\"[Pending] {sym} Maker->Marketable failed: {_m2m_e}\")\n"
                "                    return None\n"
                "            else:\n"
                "                _tick_g = _get_tick_size(exchange, sym) or (_gtx_target * 1e-5)\n"
                "\n"
                "                def _clamp_gtx(_tgt, _bb, _ba):\n"
                "                    if _bb <= 0 or _ba <= 0:\n"
                "                        return _tgt, True\n"
                "                    _c = _tgt\n"
                "                    if side == 'buy' and _tgt >= _ba:\n"
                "                        _c = min(_bb, _ba - _tick_g)\n"
                "                    elif side == 'sell' and _tgt <= _bb:\n"
                "                        _c = max(_ba, _bb + _tick_g)\n"
                "                    _drift_c = abs(_tgt - _c) / max(_tgt, 1e-12) * 1e4\n"
                "                    if _drift_c > _max_clamp_bps:\n"
                "                        return _c, False\n"
                "                    return _c, True\n"
                "\n"
                "                _gtx_target, _clamp_ok = _clamp_gtx(_gtx_target, _ob_bid, _ob_ask)\n"
                "                if not _clamp_ok:\n"
                "                    try:\n"
                "                        sig._defer_reason = f'clamp_exceeded({_max_clamp_bps:.1f}bps)'\n"
                "                    except Exception:\n"
                "                        pass\n"
                "                    log.info(\n"
                "                        f\"[Pending] {sym} GTX-Maker deferred: price crossed beyond \"\n"
                "                        f\"dynamic clamp ({_max_clamp_bps:.1f}bps)\"\n"
                "                    )\n"
                "                    return None\n"
                "\n"
                "                _o_ok = False\n"
                "                for _gtx_try in range(2):\n"
                "                    try:\n"
                "                        _t_snap = float(exchange.price_to_precision(sym, _gtx_target))\n"
                "                        _slicer_throttle_order_rate()\n"
                "                        o = exchange.create_order(\n"
                "                            sym, 'limit', side, qty, _t_snap,\n"
                "                            params={'timeInForce': 'GTX'}\n"
                "                        )\n"
                "                        target = _t_snap\n"
                "                        _o_ok = True\n"
                "                        log.info(\n"
                "                            f\"[Pending] {sym} {sig.action} GTX-Maker \"\n"
                "                            f\"@ {target:.6f} qty={qty:.6f}\"\n"
                "                        )\n"
                "                        break\n"
                "                    except Exception as e:\n"
                "                        _emsg_g = str(e)\n"
                "                        if \"-5022\" in _emsg_g or \"post only\" in _emsg_g.lower():\n"
                "                            try:\n"
                "                                _ob_r = exchange.fetch_order_book(sym, limit=5)\n"
                "                                _bb2 = float(_ob_r['bids'][0][0])\n"
                "                                _ba2 = float(_ob_r['asks'][0][0])\n"
                "                                if _is_favorable_cross(_orig_maker_target, _bb2, _ba2):\n"
                "                                    o = _place_maker_to_marketable(_orig_maker_target, _bb2, _ba2, \"5022_favorable\")\n"
                "                                    _o_ok = True\n"
                "                                    break\n"
                "                                if _gtx_try == 0:\n"
                "                                    _gtx_target, _ok2 = _clamp_gtx(_gtx_target, _bb2, _ba2)\n"
                "                                    if _ok2:\n"
                "                                        continue\n"
                "                            except Exception as _r_e:\n"
                "                                log.debug(f\"[Pending] {sym} -5022 recovery failed: {_r_e}\")\n"
                "                            try:\n"
                "                                sig._defer_reason = 'post_only_5022'\n"
                "                            except Exception:\n"
                "                                pass\n"
                "                        log.info(f\"[Pending] {sym} GTX-Maker rejected @ {_gtx_target:.6f}: {e}\")\n"
                "                        return None\n"
                "                if not _o_ok:\n"
                "                    return None"
            ),
        ),
        PatchOp(
            name="3. _execute_sliced_limit_entry favorable cross -> sliced marketable",
            old=(
                "    try:\n"
                "        ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "        bb, ba = float(ob['bids'][0][0]), float(ob['asks'][0][0])\n"
                "    except Exception:\n"
                "        bb, ba = 0.0, 0.0\n"
                "\n"
                "    tick = _get_tick_size(exchange, sym) or (base_target * 1e-5)\n"
                "    stack_ticks = int(getattr(CFG, 'SLICER_LIMIT_STACK_TICKS', 1))\n"
                "    max_clamp_bps = _compute_dynamic_clamp_bps(ad, sig)\n"
                "\n"
                "    anchor_px = float(base_target)\n"
                "    if bb > 0 and ba > 0:\n"
                "        if side == 'buy' and anchor_px >= ba:"
            ),
            new=(
                "    try:\n"
                "        ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "        bb, ba = float(ob['bids'][0][0]), float(ob['asks'][0][0])\n"
                "    except Exception:\n"
                "        bb, ba = 0.0, 0.0\n"
                "\n"
                "    if bb > 0 and ba > 0 and ((side == 'buy' and ba <= base_target) or (side == 'sell' and bb >= base_target)):\n"
                "        log.info(\n"
                "            f\"[Slicer-GTX] {sym} favorable market (bid={bb:.6f}, ask={ba:.6f}, \"\n"
                "            f\"target={base_target:.6f}) -> retrying as sliced marketable\"\n"
                "        )\n"
                "        return _execute_sliced_marketable_entry(\n"
                "            exchange, sym, side, total_qty, chunks, sig, ad, leverage,\n"
                "            timeout_s, audit_uid, audit_opp_id, t_start,\n"
                "        )\n"
                "\n"
                "    tick = _get_tick_size(exchange, sym) or (base_target * 1e-5)\n"
                "    stack_ticks = int(getattr(CFG, 'SLICER_LIMIT_STACK_TICKS', 1))\n"
                "    max_clamp_bps = _compute_dynamic_clamp_bps(ad, sig)\n"
                "\n"
                "    anchor_px = float(base_target)\n"
                "    if bb > 0 and ba > 0:\n"
                "        if side == 'buy' and anchor_px >= ba:"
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
        print(f"[DRY-RUN] All {len(patches)} anchors verified cleanly; file was NOT modified.")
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
    from types import SimpleNamespace
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_maker_fix_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_maker_fix_mod"] = mod
    spec.loader.exec_module(mod)

    class _MockEx:
        def __init__(self, books):
            # books: list of (bid, ask) returned sequentially
            self.books = list(books)
            self.orders = []
            self._n = 0

        def market(self, sym):
            return {
                "limits": {"amount": {"min": 0.01, "max": 100000}, "cost": {"min": 5.0}},
                "precision": {"price": 0.01},
                "info": {"filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]},
            }

        def price_to_precision(self, sym, p):
            return round(float(p), 2)

        def amount_to_precision(self, sym, q):
            return round(float(q), 4)

        def fetch_order_book(self, sym, limit=5):
            b, a = self.books[0] if len(self.books) == 1 else self.books.pop(0)
            return {"bids": [[b, 100.0]], "asks": [[a, 100.0]]}

        def fetch_leverage_tiers(self, syms):
            return {syms[0]: {"tiers": [{"maintenanceMarginRate": 0.01, "maxLeverage": 50}]}}

        def create_order(self, sym, otype, side, qty, price, params=None):
            params = params or {}
            b, a = self.books[-1] if self.books else (0.0, 0.0)
            if params.get("timeInForce") == "GTX":
                if (side == "buy" and price >= a) or (side == "sell" and price <= b):
                    raise RuntimeError("-5022 Post Only order will be executed as a taker")
            self._n += 1
            self.orders.append((otype, side, qty, price, dict(params)))
            return {"id": str(self._n), "status": "open"}

    mod.CFG.LIVE_ENTRY_MARKETABLE = False
    mod.CFG.PO_FIXED_PRICE = True
    mod.CFG.SLICER_ENABLED = False
    mod.CFG.SING_TIMING_ENABLED = False
    mod.CFG.SING_FUNDING_GUARD_ENABLED = False
    mod.CFG.AUDIT_ENABLED = False

    sig_buy = SimpleNamespace(
        symbol="ETH/USDT", action="BUY", price=100.0, sl=98.0, tp1=114.0,
        score=2.0, T_info_val=5.0, dynamic_risk=0.02, feat_idx=0, close_idx=10,
        timestamp=pd.Timestamp("2026-12-01", tz="UTC"),
    )
    sig_sell = SimpleNamespace(
        symbol="SOL/USDT", action="SELL", price=100.0, sl=102.0, tp1=86.0,
        score=2.0, T_info_val=5.0, dynamic_risk=0.02, feat_idx=0, close_idx=10,
        timestamp=pd.Timestamp("2026-12-01", tz="UTC"),
    )

    # 1. BUY: ask=99.5 <= target=100.0 -> immediate Marketable @ <=100.0
    mod._PENDING_ORDERS.clear()
    ex1 = _MockEx([(99.4, 99.5)])
    r1 = mod.place_pending_entry(ex1, "ETH/USDT", "buy", 1.0, sig_buy, 300.0, 20)
    assert r1 is not None and r1["execution_mode"] == "maker_to_marketable"
    assert ex1.orders[0][4] == {} and ex1.orders[0][3] <= 100.0

    # 2. SELL: bid=100.5 >= target=100.0 -> immediate Marketable @ >=100.0
    mod._PENDING_ORDERS.clear()
    ex2 = _MockEx([(100.5, 100.6)])
    r2 = mod.place_pending_entry(ex2, "SOL/USDT", "sell", 1.0, sig_sell, 300.0, 20)
    assert r2 is not None and r2["execution_mode"] == "maker_to_marketable"
    assert ex2.orders[0][4] == {} and ex2.orders[0][3] >= 100.0

    # 3. BUY: book moves mid-flight -> GTX -5022 -> fresh book ask=99.7 <= 100.0 -> Marketable
    mod._PENDING_ORDERS.clear()
    ex3 = _MockEx([(100.9, 101.0), (99.6, 99.7)])
    r3 = mod.place_pending_entry(ex3, "ETH/USDT", "buy", 1.0, sig_buy, 300.0, 20)
    assert r3 is not None and r3["execution_mode"] == "maker_to_marketable"
    assert ex3.orders[0][4] == {} and ex3.orders[0][3] <= 100.0

    # 4. BUY: market is MORE EXPENSIVE (ask=102.0 > target=100.0) -> stays strict GTX Maker
    mod._PENDING_ORDERS.clear()
    ex4 = _MockEx([(101.9, 102.0)])
    r4 = mod.place_pending_entry(ex4, "ETH/USDT", "buy", 1.0, sig_buy, 300.0, 20)
    assert r4 is not None and r4["execution_mode"] == "gtx"
    assert ex4.orders[0][4] == {"timeInForce": "GTX"} and ex4.orders[0][3] == 100.0

    print("[TEST] All 4 Maker->Marketable verification cases passed!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply focused Maker->Marketable patch."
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
        help="Run mock-exchange tests against the patched file",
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
