#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #8: Stealth Maker Execution (Synthetic Iceberg, Shadow Trigger,
and Randomized Size/Price Jitter) to eliminate visible order-book walls.

Verified against exact lines from inspect_stealth_anchors.py:
  - L01166 (Config SLICER_ORDER_RATE_MAX_PER_10S)
  - L14874..L14878 (_sweep_pending_once)
  - L15114..L15121 (monitor_pending_orders)
  - L15796..L16065 (place_pending_entry)
  - L20925..L21038 (_execute_sliced_limit_entry)
  - L21122..L21143 (_sweep_sliced_pending_once & _cancel_sliced_pending)
  - L25146 & L25496 (main() CLI args & wiring)
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_9_1h.py"
PATCH_MARKER = "# ═══ [STEALTH-MAKER-ICEBERG-PATCH-APPLIED] ═══"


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
            name="2. Config Stealth Maker fields (Iceberg, Shadow, Jitter)",
            old="    SLICER_ORDER_RATE_MAX_PER_10S: int = 80",
            new=(
                "    SLICER_ORDER_RATE_MAX_PER_10S: int = 80\n"
                "    # ══ [STEALTH MAKER — Synthetic Iceberg, Shadow Trigger, Jitter] ══\n"
                "    MAKER_ICEBERG_USD: float = 0.0        # >0: only expose up to this $ tip on book\n"
                "    MAKER_ICEBERG_MIN_CHUNKS: int = 2     # min chunks when iceberg active\n"
                "    MAKER_STEALTH_BPS: float = 0.0        # >0: hide order locally until within N bps of target\n"
                "    MAKER_JITTER_ENABLED: bool = False    # randomize slice sizes (±20%) & tick spacing\n"
                "    MAKER_JITTER_FRAC: float = 0.20"
            ),
        ),
        PatchOp(
            name="3. _sweep_pending_once handle shadow records safely",
            old=(
                "    rec = _PENDING_ORDERS.get(sym)\n"
                "    if rec is None:\n"
                "        return None\n"
                "    if rec.get('is_sliced'):\n"
                "        return _sweep_sliced_pending_once(exchange, sym, rec)"
            ),
            new=(
                "    rec = _PENDING_ORDERS.get(sym)\n"
                "    if rec is None:\n"
                "        return None\n"
                "    if str(rec.get('status') or '') == 'shadow':\n"
                "        return _sweep_shadow_pending_once(exchange, sym, rec)\n"
                "    if rec.get('is_sliced'):\n"
                "        return _sweep_sliced_pending_once(exchange, sym, rec)"
            ),
        ),
        PatchOp(
            name="4. monitor_pending_orders check shadow records on every poll",
            old=(
                "    for sym in list(_PENDING_ORDERS.keys()):\n"
                "        rec = _PENDING_ORDERS[sym]\n"
                "\n"
                "        if use_rest and sym not in _pre_swept:\n"
                "            _sweep_pending_once(exchange, sym)\n"
                "            rec = _PENDING_ORDERS.get(sym)\n"
                "            if rec is None:\n"
                "                continue"
            ),
            new=(
                "    for sym in list(_PENDING_ORDERS.keys()):\n"
                "        rec = _PENDING_ORDERS[sym]\n"
                "\n"
                "        if str(rec.get('status') or '') == 'shadow':\n"
                "            _sweep_shadow_pending_once(exchange, sym, rec)\n"
                "            rec = _PENDING_ORDERS.get(sym)\n"
                "            if rec is None:\n"
                "                continue\n"
                "        elif use_rest and sym not in _pre_swept:\n"
                "            _sweep_pending_once(exchange, sym)\n"
                "            rec = _PENDING_ORDERS.get(sym)\n"
                "            if rec is None:\n"
                "                continue"
            ),
        ),
        PatchOp(
            name="5. place_pending_entry accept bypass_stealth parameter",
            old=(
                "def place_pending_entry(exchange, sym: str, side: str, qty: float,\n"
                "                        sig, timeout_s: float, leverage: int,\n"
                "                        ad=None,\n"
                "                        explicit_target: Optional[float] = None,\n"
                "                        prefetched_ob: Optional[Dict] = None\n"
                "                        ) -> Optional[Dict]:"
            ),
            new=(
                "def place_pending_entry(exchange, sym: str, side: str, qty: float,\n"
                "                        sig, timeout_s: float, leverage: int,\n"
                "                        ad=None,\n"
                "                        explicit_target: Optional[float] = None,\n"
                "                        prefetched_ob: Optional[Dict] = None,\n"
                "                        bypass_stealth: bool = False\n"
                "                        ) -> Optional[Dict]:"
            ),
        ),
        PatchOp(
            name="6. place_pending_entry Shadow Stealth gate + Synthetic Iceberg dispatch",
            old=(
                "    def _is_favorable_cross(_tgt: float, _bb: float, _ba: float) -> bool:\n"
                "        if side == 'buy':\n"
                "            return _ba > 0.0 and _ba <= _tgt\n"
                "        return _bb > 0.0 and _bb >= _tgt\n"
                "\n"
                "    # ══ [PHASE-3] Multi-Chunk Quantum Slicer Dispatch ══\n"
                "    if getattr(CFG, 'SLICER_ENABLED', True):\n"
                "        _use_mkt_sl = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        _ob_sl = _ob_cached\n"
                "        if _ob_sl is None:\n"
                "            try:\n"
                "                _ob_sl = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "            except Exception:\n"
                "                pass\n"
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
                "            )"
            ),
            new=(
                "    def _is_favorable_cross(_tgt: float, _bb: float, _ba: float) -> bool:\n"
                "        if side == 'buy':\n"
                "            return _ba > 0.0 and _ba <= _tgt\n"
                "        return _bb > 0.0 and _bb >= _tgt\n"
                "\n"
                "    # ══ [STEALTH SHADOW] Hide Maker order locally until price approaches within MAKER_STEALTH_BPS ══\n"
                "    _stealth_bps = float(getattr(CFG, 'MAKER_STEALTH_BPS', 0.0) or 0.0)\n"
                "    if ((not bypass_stealth) and (_exec_mode == \"gtx\")\n"
                "            and (not bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)))\n"
                "            and _stealth_bps > 0.0):\n"
                "        _ob_sh = _ob_cached\n"
                "        if _ob_sh is None:\n"
                "            try:\n"
                "                _ob_sh = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "                _ob_cached = _ob_sh\n"
                "            except Exception:\n"
                "                _ob_sh = None\n"
                "        if _ob_sh and _ob_sh.get('bids') and _ob_sh.get('asks'):\n"
                "            _bb_sh = float(_ob_sh['bids'][0][0])\n"
                "            _ba_sh = float(_ob_sh['asks'][0][0])\n"
                "            _ob_bid, _ob_ask = _bb_sh, _ba_sh\n"
                "            _dist_sh = (((_ba_sh - float(target)) / max(float(target), 1e-12) * 1e4)\n"
                "                        if side == 'buy' else\n"
                "                        ((float(target) - _bb_sh) / max(float(target), 1e-12) * 1e4))\n"
                "            if _dist_sh > _stealth_bps:\n"
                "                _sh_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1)) if ad is not None else 0\n"
                "                _sh_t = float(timeout_s)\n"
                "                if getattr(CFG, 'PO_MAX_WAIT_S', 0) > 0:\n"
                "                    _sh_t = min(_sh_t, float(CFG.PO_MAX_WAIT_S)) if _sh_t > 0 else float(CFG.PO_MAX_WAIT_S)\n"
                "                _sh_rec = {\n"
                "                    'order_id': '',\n"
                "                    'sym': sym, 'side': side, 'action': sig.action,\n"
                "                    'qty': float(qty), 'price': float(target),\n"
                "                    'orig_sl_dist': float(abs(sig.price - sig.sl)),\n"
                "                    'orig_tp_dist': float(abs(sig.tp1 - sig.price)),\n"
                "                    'T_info': float(sig.T_info_val), 'dyn_risk': float(sig.dynamic_risk),\n"
                "                    'leverage': int(leverage), 'entry_fi': int(_sh_fi),\n"
                "                    'placed_at': time.time(), 'timeout_s': float(_sh_t),\n"
                "                    'status': 'shadow', 'is_shadow': True,\n"
                "                    'filled': 0.0, 'avg_price': 0.0,\n"
                "                    'signal_ref': sig, '_orig_score': float(getattr(sig, 'score', 0.0)),\n"
                "                    'score_ref': float(sig.score), 'capital_at_placement': 0.0,\n"
                "                    'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),\n"
                "                    'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),\n"
                "                    'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),\n"
                "                    'decay_stage': 0, 'ad_ref': ad,\n"
                "                    'execution_mode': 'shadow_stealth', 'marketable_px': 0.0,\n"
                "                    'order_uid': _audit_uid, 'opp_id': _audit_opp_id,\n"
                "                }\n"
                "                _lk_sh = globals().get('_LIVE_BATCH_LOCK')\n"
                "                if _lk_sh is not None:\n"
                "                    with _lk_sh:\n"
                "                        _PENDING_ORDERS[sym] = _sh_rec\n"
                "                else:\n"
                "                    _PENDING_ORDERS[sym] = _sh_rec\n"
                "                log.info(\n"
                "                    f\"👻 [Stealth-Maker] {sig.action} {sym} SHADOW armed @ {target:.6f} \"\n"
                "                    f\"(dist={_dist_sh:.1f}bps > {_stealth_bps:.1f}bps, 0% book footprint)\"\n"
                "                )\n"
                "                return _sh_rec\n"
                "\n"
                "    # ══ [PHASE-3] Multi-Chunk Quantum Slicer & Synthetic Iceberg Dispatch ══\n"
                "    _ice_usd = float(getattr(CFG, 'MAKER_ICEBERG_USD', 0.0) or 0.0)\n"
                "    if getattr(CFG, 'SLICER_ENABLED', True) or _ice_usd > 0.0:\n"
                "        _use_mkt_sl = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))\n"
                "        _ob_sl = _ob_cached\n"
                "        if _ob_sl is None:\n"
                "            try:\n"
                "                _ob_sl = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "            except Exception:\n"
                "                pass\n"
                "        _bb_sl = float(_ob_sl['bids'][0][0]) if (_ob_sl and _ob_sl.get('bids')) else 0.0\n"
                "        _ba_sl = float(_ob_sl['asks'][0][0]) if (_ob_sl and _ob_sl.get('asks')) else 0.0\n"
                "        _fav_sl = (not _use_mkt_sl) and _is_favorable_cross(float(target), _bb_sl, _ba_sl)\n"
                "        _is_mkt_sl = (_exec_mode != \"gtx\") or _use_mkt_sl or _fav_sl\n"
                "        _ref_px_sl = float((_ba_sl if side == 'buy' else _bb_sl) if (_bb_sl > 0 and _ba_sl > 0) else target)\n"
                "        _chunks_sl = _plan_order_chunks(\n"
                "            exchange, sym, qty, _ref_px_sl,\n"
                "            is_market_like=_is_mkt_sl, ob=_ob_sl, side=side,\n"
                "        )\n"
                "        _ice_active = (not _is_mkt_sl) and (_ice_usd > 0.0)\n"
                "        if _ice_active:\n"
                "            _ice_chunks = _plan_iceberg_chunks(exchange, sym, qty, float(target), _ice_usd)\n"
                "            if len(_ice_chunks) > len(_chunks_sl):\n"
                "                _chunks_sl = _ice_chunks\n"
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
                "                iceberg_mode=_ice_active,\n"
                "            )"
            ),
        ),
        PatchOp(
            name="7. Add _plan_iceberg_chunks, _apply_maker_jitter_chunks, _sweep_shadow_pending_once",
            old=(
                "def _execute_sliced_limit_entry(exchange, sym: str, side: str, total_qty: float,\n"
                "                                chunks: List[float], base_target: float, sig, ad,\n"
                "                                leverage: int, timeout_s: float, audit_uid: str,\n"
                "                                audit_opp_id: str, t_start: float) -> Optional[Dict]:"
            ),
            new=(
                "def _plan_iceberg_chunks(exchange, sym: str, total_qty: float, price: float,\n"
                "                         ice_usd: float) -> List[float]:\n"
                "    if total_qty <= 0 or price <= 0 or ice_usd <= 0:\n"
                "        return [total_qty]\n"
                "    q_tot = _snap_qty(exchange, sym, float(total_qty))\n"
                "    if q_tot <= 0:\n"
                "        return []\n"
                "    caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=False)\n"
                "    min_not = caps['min_notional']\n"
                "    exch_max = caps['max_qty']\n"
                "    tip_usd = max(float(ice_usd), min_not * 1.05)\n"
                "    if q_tot * price <= tip_usd * 1.15:\n"
                "        return [q_tot]\n"
                "    n_ch = max(int(getattr(CFG, 'MAKER_ICEBERG_MIN_CHUNKS', 2)),\n"
                "               int(np.ceil((q_tot * price) / tip_usd)))\n"
                "    while n_ch > 1 and ((q_tot / n_ch) * price) < min_not * 1.05:\n"
                "        n_ch -= 1\n"
                "    if n_ch <= 1:\n"
                "        return [q_tot]\n"
                "    q_each = _snap_qty(exchange, sym, q_tot / n_ch)\n"
                "    if q_each <= 0:\n"
                "        return [q_tot]\n"
                "    chunks = [q_each] * (n_ch - 1)\n"
                "    rem = _snap_qty(exchange, sym, max(0.0, q_tot - sum(chunks)))\n"
                "    if rem > 0:\n"
                "        if rem * price < min_not and (chunks[-1] + rem) <= exch_max:\n"
                "            chunks[-1] = _snap_qty(exchange, sym, chunks[-1] + rem)\n"
                "        elif rem * price >= min_not:\n"
                "            chunks.append(rem)\n"
                "    return [c for c in chunks if c > 0]\n"
                "\n"
                "\n"
                "def _apply_maker_jitter_chunks(exchange, sym: str, chunks: List[float], price: float) -> List[float]:\n"
                "    if not getattr(CFG, 'MAKER_JITTER_ENABLED', False) or len(chunks) < 2 or price <= 0:\n"
                "        return list(chunks)\n"
                "    import random as _rnd\n"
                "    q_tot = sum(float(c) for c in chunks)\n"
                "    caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=False)\n"
                "    min_not = caps['min_notional']\n"
                "    exch_max = caps['max_qty']\n"
                "    jf = float(np.clip(getattr(CFG, 'MAKER_JITTER_FRAC', 0.20), 0.0, 0.45))\n"
                "    weights = [_rnd.uniform(1.0 - jf, 1.0 + jf) for _ in chunks]\n"
                "    w_sum = sum(weights) or 1.0\n"
                "    out = []\n"
                "    acc = 0.0\n"
                "    for i, w in enumerate(weights):\n"
                "        if i == len(weights) - 1:\n"
                "            q_i = _snap_qty(exchange, sym, max(0.0, q_tot - acc))\n"
                "        else:\n"
                "            raw_q = q_tot * (w / w_sum)\n"
                "            q_i = _snap_qty(exchange, sym, min(raw_q, exch_max))\n"
                "            if q_i * price < min_not:\n"
                "                q_i = _snap_qty(exchange, sym, chunks[i])\n"
                "        if q_i > 0:\n"
                "            if q_i * price < min_not and out and (out[-1] + q_i) <= exch_max:\n"
                "                out[-1] = _snap_qty(exchange, sym, out[-1] + q_i)\n"
                "                acc += q_i\n"
                "            else:\n"
                "                out.append(q_i)\n"
                "                acc += q_i\n"
                "    return out if out else list(chunks)\n"
                "\n"
                "\n"
                "def _sweep_shadow_pending_once(exchange, sym: str, rec: Dict) -> Optional[Dict]:\n"
                "    \"\"\"Monitor a hidden shadow Maker record; trigger real order once market enters MAKER_STEALTH_BPS.\"\"\"\n"
                "    now = time.time()\n"
                "    timeout_s = float(rec.get('timeout_s') or CFG.PO_MAX_WAIT_S or 300.0)\n"
                "    if (now - float(rec.get('placed_at') or now)) > timeout_s:\n"
                "        rec['status'] = 'canceled'\n"
                "        return rec\n"
                "    stealth_bps = float(getattr(CFG, 'MAKER_STEALTH_BPS', 0.0) or 0.0)\n"
                "    target = float(rec.get('price') or 0.0)\n"
                "    side = str(rec.get('side') or 'buy')\n"
                "    if target <= 0:\n"
                "        rec['status'] = 'canceled'\n"
                "        return rec\n"
                "    try:\n"
                "        ob = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "        bb = float(ob['bids'][0][0])\n"
                "        ba = float(ob['asks'][0][0])\n"
                "    except Exception:\n"
                "        return rec\n"
                "    dist_bps = ((ba - target) / target * 1e4) if side == 'buy' else ((target - bb) / target * 1e4)\n"
                "    if dist_bps > stealth_bps:\n"
                "        return rec\n"
                "    sig = rec.get('signal_ref')\n"
                "    if sig is None:\n"
                "        from types import SimpleNamespace as _SNS\n"
                "        sig = _SNS(\n"
                "            symbol=sym, action=rec.get('action', 'BUY'), price=target,\n"
                "            sl=(target - float(rec.get('orig_sl_dist') or 0)) if rec.get('action') == 'BUY' else (target + float(rec.get('orig_sl_dist') or 0)),\n"
                "            tp1=(target + float(rec.get('orig_tp_dist') or 0)) if rec.get('action') == 'BUY' else (target - float(rec.get('orig_tp_dist') or 0)),\n"
                "            score=float(rec.get('score_ref') or rec.get('_orig_score') or 0.0),\n"
                "            T_info_val=float(rec.get('T_info') or 0.0), dynamic_risk=float(rec.get('dyn_risk') or 0.01),\n"
                "            feat_idx=int(rec.get('entry_fi') or 0), close_idx=int(rec.get('close_idx') or 0),\n"
                "            entry_ref_price=float(rec.get('entry_ref_price') or target), entry_base_dip=float(rec.get('entry_base_dip') or 0.0),\n"
                "        )\n"
                "    rem_wait = max(15.0, timeout_s - (now - float(rec.get('placed_at') or now)))\n"
                "    _PENDING_ORDERS.pop(sym, None)\n"
                "    log.info(f\"⚡ [Stealth-Maker] {sym} triggered @ dist={dist_bps:.1f}bps <= {stealth_bps:.1f}bps (bid={bb:.6f}, ask={ba:.6f})\")\n"
                "    new_rec = place_pending_entry(\n"
                "        exchange, sym, side, float(rec.get('qty') or 0.0), sig,\n"
                "        timeout_s=rem_wait, leverage=int(rec.get('leverage') or 1),\n"
                "        ad=rec.get('ad_ref'), explicit_target=target,\n"
                "        prefetched_ob=ob, bypass_stealth=True,\n"
                "    )\n"
                "    return new_rec\n"
                "\n"
                "\n"
                "def _execute_sliced_limit_entry(exchange, sym: str, side: str, total_qty: float,\n"
                "                                chunks: List[float], base_target: float, sig, ad,\n"
                "                                leverage: int, timeout_s: float, audit_uid: str,\n"
                "                                audit_opp_id: str, t_start: float,\n"
                "                                iceberg_mode: bool = False) -> Optional[Dict]:"
            ),
        ),
        PatchOp(
            name="8. _execute_sliced_limit_entry support Jitter & Synthetic Iceberg visible-tip queue",
            old=(
                "    # Build stacked prices\n"
                "    tasks = []\n"
                "    for idx, cq in enumerate(chunks):\n"
                "        off_t = idx * stack_ticks * tick\n"
                "        px_i = (anchor_px - off_t) if side == 'buy' else (anchor_px + off_t)\n"
                "        try:\n"
                "            px_i = float(exchange.price_to_precision(sym, px_i))\n"
                "        except Exception:\n"
                "            pass\n"
                "        tasks.append((idx, cq, px_i))\n"
                "\n"
                "    def _submit_one(item):\n"
                "        _idx, _cq, _px = item\n"
                "        _cuid = f\"{audit_uid}_L{_idx}\"\n"
                "        try:\n"
                "            o = exchange.create_order(sym, 'limit', side, _cq, _px, params={'timeInForce': 'GTX'})\n"
                "            _oid = str(o.get('id') or '')\n"
                "            _audit_emit_order(\n"
                "                _cuid, audit_opp_id, sym, 'ENTRY', 'OPEN',\n"
                "                exchange_order_id=_oid, side=side, order_type='limit',\n"
                "                exec_mode='sliced_gtx', requested_qty=_cq, requested_price=_px,\n"
                "                note=f\"stack #{_idx+1}/{len(chunks)}\",\n"
                "            )\n"
                "            return {'idx': _idx, 'order_id': _oid, 'qty': float(_cq), 'price': float(_px),\n"
                "                    'filled': 0.0, 'avg_price': 0.0, 'status': 'open', 'order_uid': _cuid}\n"
                "        except Exception as _e:\n"
                "            _audit_emit_order(\n"
                "                _cuid, audit_opp_id, sym, 'ENTRY', 'REJECTED',\n"
                "                side=side, exec_mode='sliced_gtx', requested_qty=_cq, requested_price=_px,\n"
                "                error=str(_e)[:120],\n"
                "            )\n"
                "            return None\n"
                "\n"
                "    workers = min(len(tasks), int(getattr(CFG, 'SLICER_LIMIT_BATCH_WORKERS', 5)))\n"
                "    children = []\n"
                "    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:\n"
                "        for res in ex.map(_submit_one, tasks):\n"
                "            if res is not None:\n"
                "                children.append(res)\n"
                "\n"
                "    if not children:\n"
                "        return None\n"
                "\n"
                "    entry_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1)) if ad is not None else 0\n"
                "    rec = {\n"
                "        'order_id': children[0]['order_id'],\n"
                "        'sym': sym, 'side': side, 'action': sig.action,\n"
                "        'qty': float(sum(c['qty'] for c in children)), 'price': float(anchor_px),\n"
                "        'orig_sl_dist': float(abs(sig.price - sig.sl)),\n"
                "        'orig_tp_dist': float(abs(sig.tp1 - sig.price)),\n"
                "        'T_info': float(sig.T_info_val), 'dyn_risk': float(sig.dynamic_risk),\n"
                "        'leverage': int(leverage), 'entry_fi': int(entry_fi),\n"
                "        'placed_at': time.time(), 'timeout_s': float(timeout_s),\n"
                "        'status': 'open', 'filled': 0.0, 'avg_price': 0.0,\n"
                "        'signal_ref': sig, '_orig_score': float(getattr(sig, 'score', 0.0)),\n"
                "        'score_ref': float(sig.score), 'capital_at_placement': 0.0,\n"
                "        'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),\n"
                "        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),\n"
                "        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),\n"
                "        'decay_stage': 0, 'ad_ref': ad,\n"
                "        'execution_mode': 'sliced_gtx', 'marketable_px': 0.0,\n"
                "        'order_uid': audit_uid, 'opp_id': audit_opp_id,\n"
                "        'is_sliced': True, 'is_marketable_burst': False,\n"
                "        'child_orders': children,\n"
                "    }\n"
                "    _PENDING_ORDERS[sym] = rec\n"
                "    log.info(\n"
                "        f\"📚 [Slicer-GTX-Entry] {sig.action} {sym} stacked {len(children)}/{len(chunks)} \"\n"
                "        f\"slices @ ~{anchor_px:.6f} in {(time.time()-t_start)*1000:.0f}ms\"\n"
                "    )\n"
                "    return rec"
            ),
            new=(
                "    chunks = _apply_maker_jitter_chunks(exchange, sym, chunks, anchor_px)\n"
                "    _use_jit = bool(getattr(CFG, 'MAKER_JITTER_ENABLED', False))\n"
                "    import random as _rnd_t\n"
                "\n"
                "    tasks = []\n"
                "    for idx, cq in enumerate(chunks):\n"
                "        if iceberg_mode:\n"
                "            off_t = (_rnd_t.choice([0, 0, 1]) * tick) if _use_jit else 0.0\n"
                "        elif _use_jit:\n"
                "            off_t = (idx * max(1, stack_ticks) + _rnd_t.choice([0, 1])) * tick\n"
                "        else:\n"
                "            off_t = idx * stack_ticks * tick\n"
                "        px_i = (anchor_px - off_t) if side == 'buy' else (anchor_px + off_t)\n"
                "        try:\n"
                "            px_i = float(exchange.price_to_precision(sym, px_i))\n"
                "        except Exception:\n"
                "            pass\n"
                "        tasks.append((idx, float(cq), float(px_i)))\n"
                "\n"
                "    def _submit_one(item):\n"
                "        _idx, _cq, _px = item\n"
                "        _cuid = f\"{audit_uid}_L{_idx}\"\n"
                "        try:\n"
                "            _slicer_throttle_order_rate()\n"
                "            o = exchange.create_order(sym, 'limit', side, _cq, _px, params={'timeInForce': 'GTX'})\n"
                "            _oid = str(o.get('id') or '')\n"
                "            _audit_emit_order(\n"
                "                _cuid, audit_opp_id, sym, 'ENTRY', 'OPEN',\n"
                "                exchange_order_id=_oid, side=side, order_type='limit',\n"
                "                exec_mode=('maker_iceberg' if iceberg_mode else 'sliced_gtx'),\n"
                "                requested_qty=_cq, requested_price=_px,\n"
                "                note=f\"{'iceberg' if iceberg_mode else 'stack'} #{_idx+1}/{len(tasks)}\",\n"
                "            )\n"
                "            return {'idx': _idx, 'order_id': _oid, 'qty': float(_cq), 'price': float(_px),\n"
                "                    'filled': 0.0, 'avg_price': 0.0, 'status': 'open', 'order_uid': _cuid}\n"
                "        except Exception as _e:\n"
                "            _audit_emit_order(\n"
                "                _cuid, audit_opp_id, sym, 'ENTRY', 'REJECTED',\n"
                "                side=side, exec_mode=('maker_iceberg' if iceberg_mode else 'sliced_gtx'),\n"
                "                requested_qty=_cq, requested_price=_px, error=str(_e)[:120],\n"
                "            )\n"
                "            return None\n"
                "\n"
                "    submit_tasks = [tasks[0]] if iceberg_mode else tasks\n"
                "    ice_queue = [{'idx': i_q, 'qty': q_q, 'price': p_q} for i_q, q_q, p_q in tasks[1:]] if iceberg_mode else []\n"
                "    workers = min(len(submit_tasks), int(getattr(CFG, 'SLICER_LIMIT_BATCH_WORKERS', 5)))\n"
                "    children = []\n"
                "    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:\n"
                "        for res in ex.map(_submit_one, submit_tasks):\n"
                "            if res is not None:\n"
                "                children.append(res)\n"
                "\n"
                "    if not children:\n"
                "        return None\n"
                "\n"
                "    entry_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1)) if ad is not None else 0\n"
                "    _tot_planned_qty = float(sum(t[1] for t in tasks)) if iceberg_mode else float(sum(c['qty'] for c in children))\n"
                "    rec = {\n"
                "        'order_id': children[0]['order_id'],\n"
                "        'sym': sym, 'side': side, 'action': sig.action,\n"
                "        'qty': _tot_planned_qty, 'price': float(anchor_px),\n"
                "        'orig_target': float(base_target),\n"
                "        'orig_sl_dist': float(abs(sig.price - sig.sl)),\n"
                "        'orig_tp_dist': float(abs(sig.tp1 - sig.price)),\n"
                "        'T_info': float(sig.T_info_val), 'dyn_risk': float(sig.dynamic_risk),\n"
                "        'leverage': int(leverage), 'entry_fi': int(entry_fi),\n"
                "        'placed_at': time.time(), 'timeout_s': float(timeout_s),\n"
                "        'status': 'open', 'filled': 0.0, 'avg_price': 0.0,\n"
                "        'signal_ref': sig, '_orig_score': float(getattr(sig, 'score', 0.0)),\n"
                "        'score_ref': float(sig.score), 'capital_at_placement': 0.0,\n"
                "        'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),\n"
                "        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),\n"
                "        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),\n"
                "        'decay_stage': 0, 'ad_ref': ad,\n"
                "        'execution_mode': ('maker_iceberg' if iceberg_mode else 'sliced_gtx'),\n"
                "        'marketable_px': 0.0,\n"
                "        'order_uid': audit_uid, 'opp_id': audit_opp_id,\n"
                "        'is_sliced': True, 'is_marketable_burst': False,\n"
                "        'is_iceberg': bool(iceberg_mode), 'iceberg_queue': ice_queue,\n"
                "        'child_orders': children,\n"
                "    }\n"
                "    _lk_sl = globals().get('_LIVE_BATCH_LOCK')\n"
                "    if _lk_sl is not None:\n"
                "        with _lk_sl:\n"
                "            _PENDING_ORDERS[sym] = rec\n"
                "    else:\n"
                "        _PENDING_ORDERS[sym] = rec\n"
                "    if iceberg_mode:\n"
                "        log.info(\n"
                "            f\"🧊 [Iceberg-GTX] {sig.action} {sym} visible tip=${children[0]['qty']*children[0]['price']:.2f} \"\n"
                "            f\"(1/{len(tasks)} slices, hidden={len(ice_queue)}) @ {children[0]['price']:.6f}\"\n"
                "        )\n"
                "    else:\n"
                "        log.info(\n"
                "            f\"📚 [Slicer-GTX-Entry] {sig.action} {sym} stacked {len(children)}/{len(chunks)} \"\n"
                "            f\"slices @ ~{anchor_px:.6f} in {(time.time()-t_start)*1000:.0f}ms\"\n"
                "        )\n"
                "    return rec"
            ),
        ),
        PatchOp(
            name="9. _sweep_sliced_pending_once refill Iceberg tip slices & clear queue on cancel",
            old=(
                "    if not any_open:\n"
                "        rec['status'] = 'closed' if tot_f > 0 else 'canceled'\n"
                "    elif tot_f > 0:\n"
                "        ts_p = rec.setdefault('_partial_seen_ts', time.time())\n"
                "        if time.time() - float(ts_p) >= float(_lv_cfg('LIVE_PARTIAL_WAIT_S', 20.0)):\n"
                "            for ch in children:\n"
                "                if ch.get('status') in ('open', 'new', 'partially_filled'):\n"
                "                    try:\n"
                "                        _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)\n"
                "                    except Exception:\n"
                "                        pass\n"
                "            rec['status'] = 'closed'\n"
                "    return rec\n"
                "\n"
                "\n"
                "def _cancel_sliced_pending(exchange, sym: str, rec: Dict) -> None:\n"
                "    for ch in (rec.get('child_orders') or []):\n"
                "        if ch.get('status') in ('open', 'new', 'partially_filled') and ch.get('order_id'):\n"
                "            try:\n"
                "                _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)\n"
                "            except Exception:\n"
                "                pass"
            ),
            new=(
                "    # ══ [SYNTHETIC ICEBERG] Refill next tip slice when current tip finishes ══\n"
                "    _ice_q = rec.get('iceberg_queue') or []\n"
                "    _elapsed_ice = time.time() - float(rec.get('placed_at') or time.time())\n"
                "    _timeout_ice = float(rec.get('timeout_s') or CFG.PO_MAX_WAIT_S or 300.0)\n"
                "    if (not any_open) and rec.get('is_iceberg') and _ice_q and (_elapsed_ice < _timeout_ice):\n"
                "        _nxt = _ice_q.pop(0)\n"
                "        _side_i = str(rec.get('side') or 'buy')\n"
                "        _tgt_orig = float(rec.get('orig_target') or rec.get('price') or _nxt['price'])\n"
                "        _px_i = float(_nxt['price'])\n"
                "        _q_i = float(_nxt['qty'])\n"
                "        _cuid_i = f\"{rec.get('order_uid', sym)}_L{_nxt['idx']}\"\n"
                "        _params_i = {'timeInForce': 'GTX'}\n"
                "        try:\n"
                "            _ob_i = _safe_api_call(exchange, 'fetch_order_book', sym, limit=5, weight=2.0, retries=1)\n"
                "            _bb_i = float(_ob_i['bids'][0][0])\n"
                "            _ba_i = float(_ob_i['asks'][0][0])\n"
                "            if (_side_i == 'buy' and _ba_i <= _tgt_orig) or (_side_i == 'sell' and _bb_i >= _tgt_orig):\n"
                "                _buf_i = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0)) * 1e-4\n"
                "                _px_i = min(_tgt_orig, _ba_i * (1.0 + _buf_i)) if _side_i == 'buy' else max(_tgt_orig, _bb_i * (1.0 - _buf_i))\n"
                "                _params_i = {}\n"
                "            else:\n"
                "                _tk_i = _get_tick_size(exchange, sym) or (_px_i * 1e-5)\n"
                "                if _side_i == 'buy' and _px_i >= _ba_i:\n"
                "                    _px_i = min(_bb_i, _ba_i - _tk_i)\n"
                "                elif _side_i == 'sell' and _px_i <= _bb_i:\n"
                "                    _px_i = max(_ba_i, _bb_i + _tk_i)\n"
                "        except Exception:\n"
                "            pass\n"
                "        try:\n"
                "            _px_i = float(exchange.price_to_precision(sym, _px_i))\n"
                "        except Exception:\n"
                "            pass\n"
                "        try:\n"
                "            _slicer_throttle_order_rate()\n"
                "            _o_i = exchange.create_order(sym, 'limit', _side_i, _q_i, _px_i, params=_params_i)\n"
                "            _ch_new = {\n"
                "                'idx': _nxt['idx'], 'order_id': str(_o_i.get('id') or ''),\n"
                "                'qty': _q_i, 'price': _px_i, 'filled': 0.0, 'avg_price': 0.0,\n"
                "                'status': 'open', 'order_uid': _cuid_i,\n"
                "            }\n"
                "            children.append(_ch_new)\n"
                "            rec['order_id'] = _ch_new['order_id']\n"
                "            rec['_partial_seen_ts'] = time.time()\n"
                "            any_open = True\n"
                "            log.info(f\"🧊 [Iceberg-Refill] {sym} tip #{_nxt['idx']+1} placed @ {_px_i:.6f} (remaining={len(_ice_q)})\")\n"
                "        except Exception as _ie:\n"
                "            log.warning(f\"[Iceberg-Refill] {sym} tip #{_nxt['idx']+1} failed: {_ie}\")\n"
                "            _ice_q.clear()\n"
                "\n"
                "    if not any_open:\n"
                "        rec['status'] = 'closed' if tot_f > 0 else 'canceled'\n"
                "    elif tot_f > 0 and not (rec.get('is_iceberg') and _ice_q and (_elapsed_ice < _timeout_ice)):\n"
                "        ts_p = rec.setdefault('_partial_seen_ts', time.time())\n"
                "        if time.time() - float(ts_p) >= float(_lv_cfg('LIVE_PARTIAL_WAIT_S', 20.0)):\n"
                "            for ch in children:\n"
                "                if ch.get('status') in ('open', 'new', 'partially_filled'):\n"
                "                    try:\n"
                "                        _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)\n"
                "                    except Exception:\n"
                "                        pass\n"
                "            rec['status'] = 'closed'\n"
                "    return rec\n"
                "\n"
                "\n"
                "def _cancel_sliced_pending(exchange, sym: str, rec: Dict) -> None:\n"
                "    if rec.get('iceberg_queue'):\n"
                "        rec['iceberg_queue'] = []\n"
                "    for ch in (rec.get('child_orders') or []):\n"
                "        if ch.get('status') in ('open', 'new', 'partially_filled') and ch.get('order_id'):\n"
                "            try:\n"
                "                _safe_api_call(exchange, 'cancel_order', ch['order_id'], sym, weight=1.0)\n"
                "            except Exception:\n"
                "                pass"
            ),
        ),
        PatchOp(
            name="10. CLI flags --maker-iceberg-usd, --maker-stealth-bps, --maker-jitter",
            old=(
                "    p.add_argument(\"--maker-clamp-bps\", type=float, default=None,\n"
                "                   help=\"[Phase-1] Max bps clamp to best_bid/ask for GTX -5022 guard (default: 15.0)\")"
            ),
            new=(
                "    p.add_argument(\"--maker-clamp-bps\", type=float, default=None,\n"
                "                   help=\"[Phase-1] Max bps clamp to best_bid/ask for GTX -5022 guard (default: 15.0)\")\n"
                "    p.add_argument(\"--maker-iceberg-usd\", type=float, default=None,\n"
                "                   help=\"[Stealth] Synthetic Iceberg visible tip size in USD (0=off)\")\n"
                "    p.add_argument(\"--maker-stealth-bps\", type=float, default=None,\n"
                "                   help=\"[Stealth] Hide Maker order locally until market within N bps of target (0=off)\")\n"
                "    p.add_argument(\"--maker-jitter\", action=\"store_true\",\n"
                "                   help=\"[Stealth] Randomize slice sizes (±20%%) and tick offsets\")"
            ),
        ),
        PatchOp(
            name="11. main() wiring for Stealth Maker flags",
            old=(
                "    if getattr(args, \"maker_clamp_bps\", None) is not None:\n"
                "        CFG.LIVE_MAKER_CLAMP_MAX_BPS = float(args.maker_clamp_bps)"
            ),
            new=(
                "    if getattr(args, \"maker_clamp_bps\", None) is not None:\n"
                "        CFG.LIVE_MAKER_CLAMP_MAX_BPS = float(args.maker_clamp_bps)\n"
                "    if getattr(args, \"maker_iceberg_usd\", None) is not None:\n"
                "        CFG.MAKER_ICEBERG_USD = max(0.0, float(args.maker_iceberg_usd))\n"
                "        log.info(f\"[Stealth] Synthetic Iceberg tip = ${CFG.MAKER_ICEBERG_USD:.2f}\")\n"
                "    if getattr(args, \"maker_stealth_bps\", None) is not None:\n"
                "        CFG.MAKER_STEALTH_BPS = max(0.0, float(args.maker_stealth_bps))\n"
                "        log.info(f\"[Stealth] Shadow Maker trigger band = {CFG.MAKER_STEALTH_BPS:.1f} bps\")\n"
                "    if getattr(args, \"maker_jitter\", False):\n"
                "        CFG.MAKER_JITTER_ENABLED = True\n"
                "        log.info(\"[Stealth] Slice size & tick jitter ENABLED\")"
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

    spec = importlib.util.spec_from_file_location("qtt_stealth_maker_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_stealth_maker_mod"] = mod
    spec.loader.exec_module(mod)

    class _MockIceEx:
        def __init__(self, bid=100.4, ask=100.5):
            self.bid = bid
            self.ask = ask
            self.open_orders = []
            self.all_created = []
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
            return {"bids": [[self.bid, 100.0]], "asks": [[self.ask, 100.0]]}

        def fetch_leverage_tiers(self, syms):
            return {syms[0]: {"tiers": [{"maintenanceMarginRate": 0.01, "maxLeverage": 50}]}}

        def fetch_open_orders(self, sym=None, params=None):
            return list(self.open_orders)

        def create_order(self, sym, otype, side, qty, price, params=None):
            self._n += 1
            oid = str(self._n)
            rec = {
                "id": oid, "symbol": sym, "type": otype, "side": side,
                "amount": qty, "price": price, "params": dict(params or {}),
                "status": "open", "filled": 0.0, "average": price,
            }
            self.open_orders.append(rec)
            self.all_created.append(rec)
            return rec

        def fill_open_orders(self):
            for o in self.open_orders:
                o["status"] = "closed"
                o["filled"] = o["amount"]
            self.open_orders.clear()

        def fetch_order(self, oid, sym):
            for o in self.all_created:
                if o["id"] == str(oid):
                    return o
            return {"id": oid, "status": "canceled", "filled": 0.0}

    mod.CFG.LIVE_ENTRY_MARKETABLE = False
    mod.CFG.PO_FIXED_PRICE = True
    mod.CFG.SLICER_ENABLED = True
    mod.CFG.SING_TIMING_ENABLED = False
    mod.CFG.SING_FUNDING_GUARD_ENABLED = False
    mod.CFG.AUDIT_ENABLED = False

    sig = SimpleNamespace(
        symbol="ETH/USDT", action="BUY", price=100.0, sl=98.0, tp1=114.0,
        score=2.0, T_info_val=5.0, dynamic_risk=0.02, feat_idx=0, close_idx=10,
        timestamp=pd.Timestamp("2026-12-01", tz="UTC"),
    )

    # 1. Test Jitter preserves total quantity
    mod.CFG.MAKER_JITTER_ENABLED = True
    j_chunks = mod._apply_maker_jitter_chunks(_MockIceEx(), "ETH/USDT", [5.0, 5.0, 5.0, 5.0], 100.0)
    assert abs(sum(j_chunks) - 20.0) < 1e-4

    # 2. Test Synthetic Iceberg: $2500 order with $500 tip -> ONLY 1 tip visible on book initially!
    mod.CFG.MAKER_ICEBERG_USD = 500.0
    mod.CFG.MAKER_STEALTH_BPS = 0.0
    mod._PENDING_ORDERS.clear()
    ex_ice = _MockIceEx(bid=100.4, ask=100.5)
    rec = mod.place_pending_entry(ex_ice, "ETH/USDT", "buy", 25.0, sig, 300.0, 20)
    assert rec is not None and rec["is_iceberg"] is True
    assert len(ex_ice.open_orders) == 1, f"Expected ONLY 1 visible tip on book, got {len(ex_ice.open_orders)}"
    assert ex_ice.open_orders[0]["amount"] * 100.0 < 800.0
    assert len(rec["iceberg_queue"]) >= 3

    safety = 0
    while rec["status"] == "open" and safety < 20:
        ex_ice.fill_open_orders()
        mod._sweep_pending_once(ex_ice, "ETH/USDT")
        safety += 1
    assert rec["status"] == "closed" and abs(rec["filled"] - 25.0) < 1e-4
    print(f"[TEST] 1. Synthetic Iceberg + Jitter filled all 25.0 in {len(ex_ice.all_created)} stealth slices (1 visible at a time)")

    # 3. Test Shadow Stealth: 100 bps away > 8 bps -> 0 orders sent; drops to 5 bps -> fires!
    mod.CFG.MAKER_ICEBERG_USD = 0.0
    mod.CFG.MAKER_STEALTH_BPS = 8.0
    mod.CFG.MAKER_JITTER_ENABLED = False
    mod._PENDING_ORDERS.clear()
    ex_sh = _MockIceEx(bid=100.9, ask=101.0)
    rec_sh = mod.place_pending_entry(ex_sh, "ETH/USDT", "buy", 2.0, sig, 300.0, 20)
    assert rec_sh is not None and rec_sh["status"] == "shadow" and len(ex_sh.all_created) == 0

    ex_sh.bid, ex_sh.ask = 100.04, 100.05
    mod._sweep_pending_once(ex_sh, "ETH/USDT")
    assert len(ex_sh.all_created) == 1 and mod._PENDING_ORDERS["ETH/USDT"]["status"] == "open"
    print("[TEST] 2. Shadow Maker (0% book footprint until <= 8 bps) passed!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply Stealth Maker patch (Synthetic Iceberg, Shadow Trigger, Jitter)."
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
        help="Run offline unit tests against the patched file",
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
