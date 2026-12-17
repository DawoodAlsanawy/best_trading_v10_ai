#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script for trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py

Implements strict bounded-slippage Trailing & Stop-Loss protection:
  1. Adds Config controls for strict STOP_LIMIT buffer (default 0.2%) and
     bounded local SL execution with anti-liquidation gap escalation.
  2. Upgrades _place_protective_orders & _place_split_protective_orders:
       - Uses strict PROTECTIVE_SL_LIMIT_BUFFER_FRAC (0.2%) when
         PROTECTIVE_SL_STRICT_BUFFER=True (avoids 0.5*sigma widening).
       - Place-Before-Cancel on STOP_LIMIT SL replacement during trailing
         (eliminates the 0.4s unprotected gap; falls back safely on -2022).
       - Does NOT fall back to unbounded STOP_MARKET on -2021.
  3. Adds _execute_bounded_sl_exit() and wires run_live Emergency SL:
       - Short grace window (6s) so exchange STOP_LIMIT can execute first.
       - Otherwise uses bounded Limit @ sl -/+ buffer (no blind Market dump).
       - Escalates to Market ONLY if price gaps >= 2.5*buffer beyond SL or
         LiqProgress >= 45%.
  4. Fixes main() so --no-dynamic-trail respects TRAIL_USE_SUBBARS_ONLY=False.
  5. Adds CLI flags: --sl-limit-buf-bps, --sl-sigma-buffer, --no-sl-bounded-local.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_6.py"
PATCH_MARKER = "# ═══ [BOUNDED-SL-TRAILING-PATCH-APPLIED] ═══"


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
            name="2. Config fields for strict STOP_LIMIT buffer & bounded local SL",
            old=(
                "    PROTECTIVE_SL_USE_LIMIT: bool = True\n"
                "    PROTECTIVE_SL_LIMIT_BUFFER_FRAC: float = 0.002   # 0.2% buffer\n"
                "    # ══ [SL LIMIT end] ══"
            ),
            new=(
                "    PROTECTIVE_SL_USE_LIMIT: bool = True\n"
                "    PROTECTIVE_SL_LIMIT_BUFFER_FRAC: float = 0.002   # 0.2% buffer\n"
                "    # ══ [BOUNDED SL / TRAILING] ══\n"
                "    PROTECTIVE_SL_STRICT_BUFFER: bool = True         # True = exact 0.2% (no sigma inflation)\n"
                "    SL_LOCAL_BOUNDED_LIMIT: bool = True              # True = local Emergency SL uses sl±buf Limit\n"
                "    SL_EXCHANGE_GRACE_S: float = 6.0                 # let exchange STOP_LIMIT trigger first\n"
                "    SL_MARKET_ESCALATE_GAP_MULT: float = 2.5         # escalate to Market if loss beyond SL >= 2.5*buf\n"
                "    SL_MARKET_ESCALATE_LIQ_PCT: float = 0.45         # escalate to Market if LiqProgress >= 45%\n"
                "    SL_LOCAL_LIMIT_WAIT_S: int = 8                   # wait budget per bounded Limit attempt\n"
                "    # ══ [SL LIMIT end] ══"
            ),
        ),
        PatchOp(
            name="3. _place_protective_orders strict buffer + Place-Before-Cancel STOP_LIMIT",
            old=(
                "        _ex_sl = None\n"
                "        _ex_tp_full = None\n"
                "        _ex_tp_partial = None\n"
                "        _stale_ids = []\n"
                "\n"
                "        for o in _prot:\n"
                "            p = _px(o)\n"
                "            if p <= 0:\n"
                "                continue\n"
                "            if _is_tp(o):\n"
                "                if _partial_enabled and _same_px(p, _partial_price):\n"
                "                    _ex_tp_partial = p\n"
                "                elif _same_px(p, tp):\n"
                "                    _ex_tp_full = p\n"
                "                else:\n"
                "                    _stale_ids.append(o['id'])\n"
                "            else:\n"
                "                if _same_px(p, sl):\n"
                "                    _ex_sl = p\n"
                "                else:\n"
                "                    _stale_ids.append(o['id'])\n"
                "\n"
                "        # ── Cancel ONLY the stale legs ──\n"
                "        for _oid in _stale_ids:\n"
                "            _done = False\n"
                "            for _prm in ({'trigger': True}, {}):\n"
                "                try:\n"
                "                    exchange.cancel_order(_oid, sym, params=_prm)\n"
                "                    _done = True\n"
                "                    break\n"
                "                except Exception as _ce:\n"
                "                    _m = str(_ce).lower()\n"
                "                    if '-2011' in _m or 'unknown order' in _m:\n"
                "                        _done = True\n"
                "                        break\n"
                "            if not _done:\n"
                "                log.warning(f\"[Prot] {sym} stale cancel oid={_oid} failed\")\n"
                "        if _stale_ids:\n"
                "            log.info(f\"[Prot] {sym} cancelled {len(_stale_ids)} stale \"\n"
                "                     f\"protective order(s) before placement\")\n"
                "            time.sleep(0.4)\n"
                "\n"
                "        # ── Early return if everything is already in place ──\n"
                "        if (_ex_sl is not None\n"
                "                and _ex_tp_full is not None\n"
                "                and (not _partial_enabled or _ex_tp_partial is not None)):\n"
                "            log.debug(f\"[Prot] {sym} all legs present -- no action\")\n"
                "            pos['_broker_partial'] = bool(_ex_tp_partial is not None)\n"
                "            return True\n"
                "\n"
                "        placed = {\n"
                "            'sl': _ex_sl is not None,\n"
                "            'tp': _ex_tp_full is not None,\n"
                "            'partial_tp': _ex_tp_partial is not None,\n"
                "        }\n"
                "\n"
                "        # ══════════════════════════════════════════════════════════════\n"
                "        # SL — place only if missing\n"
                "        # ══════════════════════════════════════════════════════════════\n"
                "        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))\n"
                "        _sl_buf_base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))\n"
                "        _sb_pos = float(pos.get('_sigma_bar') or 0.0)\n"
                "        _sl_buf_cap = max(_dynamic_fallback_sl_frac(_sb_pos if _sb_pos > 0 else None), 1.5 * _sb_pos)\n"
                "        _sl_buf_cap = min(0.05, max(0.015, _sl_buf_cap))\n"
                "        _sl_buf = min(_sl_buf_cap, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base\n"
                "\n"
                "        _partial_qty = _snap_q(qty * _partial_pct) if _partial_enabled else 0.0\n"
                "        _full_qty = (_snap_q(max(0.0, qty - _partial_qty))\n"
                "                     if _partial_enabled else qty)\n"
                "        if _partial_enabled and (_partial_qty <= 0 or _full_qty <= 0):\n"
                "            _partial_enabled = False\n"
                "            _partial_qty = 0.0\n"
                "            _full_qty = qty\n"
                "\n"
                "        def _do_place_sl() -> bool:\n"
                "            if placed['sl']:\n"
                "                log.debug(f\"[Prot] {sym} SL already present @ {_ex_sl:.6f} -- kept\")\n"
                "                return True\n"
                "            if _use_sl_limit:\n"
                "                _lim_px = sl * (1.0 - _sl_buf) if close_side == 'sell' else sl * (1.0 + _sl_buf)\n"
                "                try:\n"
                "                    _lim_px = float(exchange.price_to_precision(sym, _lim_px))\n"
                "                except Exception:\n"
                "                    pass\n"
                "                for attempt in range(max_retries):\n"
                "                    try:\n"
                "                        _slicer_throttle_order_rate()\n"
                "                        exchange.create_order(\n"
                "                            sym, 'STOP', close_side, qty, _lim_px,\n"
                "                            params={'stopPrice': sl, 'reduceOnly': True,\n"
                "                                    'workingType': wt, 'timeInForce': 'GTC'})\n"
                "                        log.info(f\"[Prot] {sym} SL STOP_LIMIT trigger={sl:.6f} limit={_lim_px:.6f} (buf={_sl_buf*100:.2f}%)\")\n"
                "                        return True\n"
                "                    except Exception as e:\n"
                "                        log.debug(f\"[Prot] {sym} STOP_LIMIT attempt {attempt+1} failed: {e}\")\n"
                "                        if attempt == max_retries - 1:\n"
                "                            log.warning(f\"[Prot] {sym} STOP_LIMIT failed, falling back to STOP_MARKET\")\n"
                "                            try:\n"
                "                                _slicer_throttle_order_rate()\n"
                "                                exchange.create_order(\n"
                "                                    sym, 'STOP_MARKET', close_side, qty, None,\n"
                "                                    params={'stopPrice': sl, 'reduceOnly': True, 'workingType': wt})\n"
                "                                log.info(f\"[Prot] {sym} SL STOP_MARKET (fallback) @ {sl:.6f}\")\n"
                "                                return True\n"
                "                            except Exception as e2:\n"
                "                                log.debug(f\"[Prot] {sym} STOP_MARKET attempt {attempt+1} failed: {e2}\")\n"
                "            else:\n"
                "                for attempt in range(max_retries):\n"
                "                    try:\n"
                "                        _slicer_throttle_order_rate()\n"
                "                        exchange.create_order(\n"
                "                            sym, 'STOP_MARKET', close_side, None, None,\n"
                "                            params={'stopPrice': sl, 'closePosition': True, 'workingType': wt})\n"
                "                        log.info(f\"[Prot] {sym} SL placed @ {sl:.6f} (closePosition)\")\n"
                "                        return True\n"
                "                    except Exception as e:\n"
                "                        log.debug(f\"[Prot] {sym} SL closePosition attempt {attempt+1} failed: {e}\")\n"
                "                        try:\n"
                "                            _slicer_throttle_order_rate()\n"
                "                            exchange.create_order(\n"
                "                                sym, 'STOP_MARKET', close_side, qty, None,\n"
                "                                params={'stopPrice': sl, 'reduceOnly': True, 'workingType': wt})\n"
                "                            log.info(f\"[Prot] {sym} SL placed @ {sl:.6f} (reduceOnly)\")\n"
                "                            return True\n"
                "                        except Exception as e2:\n"
                "                            log.debug(f\"[Prot] {sym} SL reduceOnly attempt {attempt+1} failed: {e2}\")\n"
                "            return False"
            ),
            new=(
                "        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))\n"
                "        _ex_sl = None\n"
                "        _ex_tp_full = None\n"
                "        _ex_tp_partial = None\n"
                "        _stale_tp_ids = []\n"
                "        _stale_sl_ids = []\n"
                "\n"
                "        for o in _prot:\n"
                "            p = _px(o)\n"
                "            if p <= 0:\n"
                "                continue\n"
                "            if _is_tp(o):\n"
                "                if _partial_enabled and _same_px(p, _partial_price):\n"
                "                    _ex_tp_partial = p\n"
                "                elif _same_px(p, tp):\n"
                "                    _ex_tp_full = p\n"
                "                else:\n"
                "                    _stale_tp_ids.append(o['id'])\n"
                "            else:\n"
                "                if _same_px(p, sl) and _ex_sl is None:\n"
                "                    _ex_sl = p\n"
                "                else:\n"
                "                    _stale_sl_ids.append(o['id'])\n"
                "\n"
                "        def _cancel_order_ids(_oids, label):\n"
                "            for _oid in _oids:\n"
                "                _done = False\n"
                "                for _prm in ({'trigger': True}, {}):\n"
                "                    try:\n"
                "                        exchange.cancel_order(_oid, sym, params=_prm)\n"
                "                        _done = True\n"
                "                        break\n"
                "                    except Exception as _ce:\n"
                "                        _m = str(_ce).lower()\n"
                "                        if '-2011' in _m or 'unknown order' in _m:\n"
                "                            _done = True\n"
                "                            break\n"
                "                if not _done:\n"
                "                    log.warning(f\"[Prot] {sym} stale {label} cancel oid={_oid} failed\")\n"
                "\n"
                "        # Cancel stale TP legs first; keep stale SL alive until new STOP_LIMIT succeeds\n"
                "        _pre_cancel_ids = list(_stale_tp_ids)\n"
                "        if not _use_sl_limit:\n"
                "            _pre_cancel_ids.extend(_stale_sl_ids)\n"
                "            _stale_sl_ids = []\n"
                "        if _pre_cancel_ids:\n"
                "            _cancel_order_ids(_pre_cancel_ids, 'TP/SL')\n"
                "            log.info(f\"[Prot] {sym} cancelled {len(_pre_cancel_ids)} stale \"\n"
                "                     f\"protective order(s) before placement\")\n"
                "            time.sleep(0.25)\n"
                "\n"
                "        # ── Early return if everything is already in place ──\n"
                "        if (_ex_sl is not None\n"
                "                and not _stale_sl_ids\n"
                "                and _ex_tp_full is not None\n"
                "                and (not _partial_enabled or _ex_tp_partial is not None)):\n"
                "            log.debug(f\"[Prot] {sym} all legs present -- no action\")\n"
                "            pos['_broker_partial'] = bool(_ex_tp_partial is not None)\n"
                "            return True\n"
                "\n"
                "        placed = {\n"
                "            'sl': _ex_sl is not None,\n"
                "            'tp': _ex_tp_full is not None,\n"
                "            'partial_tp': _ex_tp_partial is not None,\n"
                "        }\n"
                "\n"
                "        # ══════════════════════════════════════════════════════════════\n"
                "        # SL — place new STOP_LIMIT before cancelling stale SL (zero-gap)\n"
                "        # ══════════════════════════════════════════════════════════════\n"
                "        _sl_buf_base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))\n"
                "        if getattr(CFG, 'PROTECTIVE_SL_STRICT_BUFFER', True):\n"
                "            _sl_buf = _sl_buf_base\n"
                "        else:\n"
                "            _sb_pos = float(pos.get('_sigma_bar') or 0.0)\n"
                "            _sl_buf_cap = max(_dynamic_fallback_sl_frac(_sb_pos if _sb_pos > 0 else None), 1.5 * _sb_pos)\n"
                "            _sl_buf_cap = min(0.05, max(0.015, _sl_buf_cap))\n"
                "            _sl_buf = min(_sl_buf_cap, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base\n"
                "\n"
                "        _partial_qty = _snap_q(qty * _partial_pct) if _partial_enabled else 0.0\n"
                "        _full_qty = (_snap_q(max(0.0, qty - _partial_qty))\n"
                "                     if _partial_enabled else qty)\n"
                "        if _partial_enabled and (_partial_qty <= 0 or _full_qty <= 0):\n"
                "            _partial_enabled = False\n"
                "            _partial_qty = 0.0\n"
                "            _full_qty = qty\n"
                "\n"
                "        def _do_place_sl() -> bool:\n"
                "            nonlocal _stale_sl_ids\n"
                "            if placed['sl']:\n"
                "                if _stale_sl_ids:\n"
                "                    _cancel_order_ids(_stale_sl_ids, 'dup-SL')\n"
                "                    _stale_sl_ids = []\n"
                "                log.debug(f\"[Prot] {sym} SL already present @ {_ex_sl:.6f} -- kept\")\n"
                "                return True\n"
                "            if _use_sl_limit:\n"
                "                _lim_px = sl * (1.0 - _sl_buf) if close_side == 'sell' else sl * (1.0 + _sl_buf)\n"
                "                try:\n"
                "                    _lim_px = float(exchange.price_to_precision(sym, _lim_px))\n"
                "                except Exception:\n"
                "                    pass\n"
                "                for attempt in range(max_retries):\n"
                "                    try:\n"
                "                        _slicer_throttle_order_rate()\n"
                "                        exchange.create_order(\n"
                "                            sym, 'STOP', close_side, qty, _lim_px,\n"
                "                            params={'stopPrice': sl, 'reduceOnly': True,\n"
                "                                    'workingType': wt, 'timeInForce': 'GTC'})\n"
                "                        log.info(f\"[Prot] {sym} SL STOP_LIMIT trigger={sl:.6f} limit={_lim_px:.6f} (buf={_sl_buf*100:.2f}%)\")\n"
                "                        if _stale_sl_ids:\n"
                "                            _cancel_order_ids(_stale_sl_ids, 'old-SL')\n"
                "                            _stale_sl_ids = []\n"
                "                        return True\n"
                "                    except Exception as e:\n"
                "                        _emsg = str(e).lower()\n"
                "                        log.debug(f\"[Prot] {sym} STOP_LIMIT attempt {attempt+1} failed: {e}\")\n"
                "                        if ('-2022' in _emsg or '-4118' in _emsg or 'reduceonly' in _emsg) and _stale_sl_ids:\n"
                "                            _cancel_order_ids(_stale_sl_ids, 'old-SL-retry')\n"
                "                            _stale_sl_ids = []\n"
                "                            time.sleep(0.25)\n"
                "                            continue\n"
                "                        if '-2021' in _emsg or 'immediately trigger' in _emsg:\n"
                "                            # Keep existing stale SL intact if still valid; local bounded exit will handle\n"
                "                            log.debug(f\"[Prot] {sym} STOP_LIMIT -2021 (price near SL); skipping STOP_MARKET\")\n"
                "                            return False\n"
                "                        if attempt == max_retries - 1:\n"
                "                            if _stale_sl_ids:\n"
                "                                _cancel_order_ids(_stale_sl_ids, 'old-SL-fb')\n"
                "                                _stale_sl_ids = []\n"
                "                            log.warning(f\"[Prot] {sym} STOP_LIMIT failed, falling back to STOP_MARKET\")\n"
                "                            try:\n"
                "                                _slicer_throttle_order_rate()\n"
                "                                exchange.create_order(\n"
                "                                    sym, 'STOP_MARKET', close_side, qty, None,\n"
                "                                    params={'stopPrice': sl, 'reduceOnly': True, 'workingType': wt})\n"
                "                                log.info(f\"[Prot] {sym} SL STOP_MARKET (fallback) @ {sl:.6f}\")\n"
                "                                return True\n"
                "                            except Exception as e2:\n"
                "                                log.debug(f\"[Prot] {sym} STOP_MARKET attempt {attempt+1} failed: {e2}\")\n"
                "            else:\n"
                "                for attempt in range(max_retries):\n"
                "                    try:\n"
                "                        _slicer_throttle_order_rate()\n"
                "                        exchange.create_order(\n"
                "                            sym, 'STOP_MARKET', close_side, None, None,\n"
                "                            params={'stopPrice': sl, 'closePosition': True, 'workingType': wt})\n"
                "                        log.info(f\"[Prot] {sym} SL placed @ {sl:.6f} (closePosition)\")\n"
                "                        return True\n"
                "                    except Exception as e:\n"
                "                        log.debug(f\"[Prot] {sym} SL closePosition attempt {attempt+1} failed: {e}\")\n"
                "                        try:\n"
                "                            _slicer_throttle_order_rate()\n"
                "                            exchange.create_order(\n"
                "                                sym, 'STOP_MARKET', close_side, qty, None,\n"
                "                                params={'stopPrice': sl, 'reduceOnly': True, 'workingType': wt})\n"
                "                            log.info(f\"[Prot] {sym} SL placed @ {sl:.6f} (reduceOnly)\")\n"
                "                            return True\n"
                "                        except Exception as e2:\n"
                "                            log.debug(f\"[Prot] {sym} SL reduceOnly attempt {attempt+1} failed: {e2}\")\n"
                "            return False"
            ),
        ),
        PatchOp(
            name="4. Add _execute_bounded_sl_exit helper right before _sync_protective_orders",
            old="def _sync_protective_orders(exchange, sym: str, pos: Dict) -> bool:",
            new=(
                "def _sl_effective_buffer_frac(pos: Dict) -> float:\n"
                "    _base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))\n"
                "    if getattr(CFG, 'PROTECTIVE_SL_STRICT_BUFFER', True):\n"
                "        return _base\n"
                "    _sb = float((pos or {}).get('_sigma_bar') or 0.0)\n"
                "    if _sb <= 0:\n"
                "        return _base\n"
                "    _cap = max(_dynamic_fallback_sl_frac(_sb), 1.5 * _sb)\n"
                "    _cap = min(0.05, max(0.015, _cap))\n"
                "    return float(min(_cap, max(_base, 0.5 * _sb)))\n"
                "\n"
                "\n"
                "def _sl_gap_and_liq_status(pos: Dict, price: float, sl_px: float, buf_frac: float):\n"
                "    action = str(pos.get('action') or 'BUY')\n"
                "    gap_beyond = (((sl_px - price) / max(sl_px, 1e-12))\n"
                "                  if action == 'BUY' else\n"
                "                  ((price - sl_px) / max(sl_px, 1e-12)))\n"
                "    liq_prog = 0.0\n"
                "    entry_px = float(pos.get('entry') or 0.0)\n"
                "    liq_px = float(pos.get('liq_price_estimated') or 0.0)\n"
                "    if entry_px > 0 and liq_px > 0:\n"
                "        _g = abs(entry_px - liq_px)\n"
                "        if _g > 1e-12:\n"
                "            liq_prog = ((entry_px - price) / _g) if action == 'BUY' else ((price - entry_px) / _g)\n"
                "    gap_mult = float(getattr(CFG, 'SL_MARKET_ESCALATE_GAP_MULT', 2.5))\n"
                "    liq_thr = float(getattr(CFG, 'SL_MARKET_ESCALATE_LIQ_PCT', 0.45))\n"
                "    unfilled_cnt = int(pos.get('_sl_unfilled_cnt', 0))\n"
                "    escalate = (\n"
                "        (gap_beyond >= gap_mult * max(buf_frac, 1e-6))\n"
                "        or (liq_prog >= liq_thr)\n"
                "        or (unfilled_cnt >= 3 and gap_beyond > buf_frac)\n"
                "    )\n"
                "    return gap_beyond, liq_prog, escalate\n"
                "\n"
                "\n"
                "def _execute_bounded_sl_exit(exchange, sym: str, pos: Dict, close_side: str,\n"
                "                             price: float, sl_px: float, need_slice: bool):\n"
                "    \"\"\"\n"
                "    Bounded-slippage local Emergency SL exit:\n"
                "      - Uses GTC Limit @ sl -/+ buffer (NO blind Market order).\n"
                "      - Cancels exchange STOP_LIMIT before local fill & verifies qty\n"
                "        to prevent double-fills.\n"
                "      - Escalates to Market ONLY if price gaps >= 2.5*buf beyond SL or\n"
                "        LiqProgress >= 45%.\n"
                "    Returns (status, exec_price, exit_reason, result_dict)\n"
                "      status in {'already_closed', 'retry', 'filled'}\n"
                "    \"\"\"\n"
                "    buf_frac = _sl_effective_buffer_frac(pos)\n"
                "    gap_beyond, liq_prog, escalate = _sl_gap_and_liq_status(pos, price, sl_px, buf_frac)\n"
                "\n"
                "    # 1. Severe gap / liquidation proximity -> panic market sweep\n"
                "    if escalate:\n"
                "        log.warning(\n"
                "            f\"🚨 [SL-Bounded-Escalate] {sym} gap={gap_beyond*100:+.2f}% \"\n"
                "            f\"liq={liq_prog*100:.0f}% unfilled={pos.get('_sl_unfilled_cnt', 0)} \"\n"
                "            f\"-> Market close\"\n"
                "        )\n"
                "        if need_slice:\n"
                "            res = _execute_sliced_exit(\n"
                "                exchange, sym, close_side, float(pos['qty']), pos,\n"
                "                'Emergency SL (gap_escalation)', allow_market_fallback=True,\n"
                "                cross_spread=True, max_wait_s=4,\n"
                "            )\n"
                "            if res.get('filled_qty') and res['filled_qty'] > 0:\n"
                "                return 'filled', float(res['avg_price']), f\"Emergency SL ({res['reason']})\", res\n"
                "            return 'retry', 0.0, '', res\n"
                "        try:\n"
                "            _slicer_throttle_order_rate()\n"
                "            o = exchange.create_order(\n"
                "                sym, 'market', close_side, float(pos['qty']), None,\n"
                "                params={'reduceOnly': True},\n"
                "            )\n"
                "            v = verify_fill(exchange, o['id'], sym, timeout_s=2.0)\n"
                "            ep = float(v['avg_price']) if v and v.get('filled') else float(price)\n"
                "            fq = float(v['qty']) if v and v.get('filled') else float(pos['qty'])\n"
                "            return 'filled', ep, 'Emergency SL (gap_escalation_market)', {\n"
                "                'filled_qty': fq, 'avg_price': ep,\n"
                "                'fill_ratio': fq / max(float(pos['qty']), 1e-12),\n"
                "                'reason': 'gap_escalation_market',\n"
                "            }\n"
                "        except Exception as _e:\n"
                "            log.error(f\"[SL-Bounded-Escalate] {sym} market failed: {_e}\")\n"
                "            return 'retry', 0.0, '', {}\n"
                "\n"
                "    # 2. Cancel exchange STOP_LIMIT first, then confirm position still open\n"
                "    try:\n"
                "        _cancel_all_protective_orders(exchange, sym)\n"
                "    except Exception:\n"
                "        pass\n"
                "    ex_now = _lv_fetch_positions(exchange, [sym])\n"
                "    if ex_now is not None:\n"
                "        if sym not in ex_now:\n"
                "            return 'already_closed', 0.0, 'ExchangeClosed', {}\n"
                "        pos['qty'] = float(ex_now[sym]['qty'])\n"
                "\n"
                "    # 3. Place bounded Limit at sl -/+ buf (no blind Market fallback)\n"
                "    lim_px = sl_px * (1.0 - buf_frac) if close_side == 'sell' else sl_px * (1.0 + buf_frac)\n"
                "    try:\n"
                "        lim_px = float(exchange.price_to_precision(sym, lim_px))\n"
                "    except Exception:\n"
                "        pass\n"
                "    wait_s = int(getattr(CFG, 'SL_LOCAL_LIMIT_WAIT_S', 8))\n"
                "    res = execute_post_only(\n"
                "        exchange, sym, close_side, float(pos['qty']),\n"
                "        max_wait_s=wait_s,\n"
                "        fallback_market=False,\n"
                "        fixed_target=lim_px,\n"
                "        cross_spread=True,\n"
                "        reduce_only=True,\n"
                "    )\n"
                "    if res.get('filled_qty') and res['filled_qty'] > 0:\n"
                "        pos.pop('_sl_unfilled_cnt', None)\n"
                "        pos.pop('_sl_first_hit_ts', None)\n"
                "        return 'filled', float(res['avg_price']), f\"Emergency SL (bounded_limit@{buf_frac*100:.2f}%)\", res\n"
                "\n"
                "    # 4. Unfilled within wait_s -> re-arm protective STOP_LIMIT immediately\n"
                "    pos['_sl_unfilled_cnt'] = int(pos.get('_sl_unfilled_cnt', 0)) + 1\n"
                "    pos['_prot_last_sl'] = None\n"
                "    pos['_prot_try_ts'] = 0.0\n"
                "    try:\n"
                "        if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):\n"
                "            _place_protective_orders(exchange, sym, pos)\n"
                "    except Exception:\n"
                "        pass\n"
                "    log.warning(\n"
                "        f\"⚠️ [SL-Bounded] {sym} unfilled @ {lim_px:.6f} \"\n"
                "        f\"(try #{pos['_sl_unfilled_cnt']}, gap={gap_beyond*100:+.2f}%) \"\n"
                "        f\"-- re-armed exchange protection\"\n"
                "    )\n"
                "    return 'retry', 0.0, '', res\n"
                "\n"
                "\n"
                "def _sync_protective_orders(exchange, sym: str, pos: Dict) -> bool:"
            ),
        ),
        PatchOp(
            name="5. _place_split_protective_orders respect strict buffer",
            old=(
                "        # 1. Split SL orders\n"
                "        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))\n"
                "        _sl_buf_base = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))\n"
                "        _sb_pos = float(pos.get('_sigma_bar') or 0.0)\n"
                "        _sl_buf_cap = max(_dynamic_fallback_sl_frac(_sb_pos if _sb_pos > 0 else None), 1.5 * _sb_pos)\n"
                "        _sl_buf_cap = min(0.05, max(0.015, _sl_buf_cap))\n"
                "        _sl_buf = min(_sl_buf_cap, max(_sl_buf_base, 0.5 * _sb_pos)) if _sb_pos > 0 else _sl_buf_base"
            ),
            new=(
                "        # 1. Split SL orders\n"
                "        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))\n"
                "        _sl_buf = _sl_effective_buffer_frac(pos)"
            ),
        ),
        PatchOp(
            name="6. run_live Emergency SL grace window + bounded limit execution",
            old=(
                "                if not ex:\n"
                "                    continue\n"
                "\n"
                "                # ══ [LV08/A1] exit was triggered: does the position still exist on the exchange? ══\n"
                "                # 'closed' needs two consecutive successful empty answers; an API error never means flat.\n"
                "                _lv_pc = _lv_exit_precheck(exchange, sym, pos)\n"
                "                if _lv_pc == 'closed':\n"
                "                    log.info(f\"[Exit-Cleanup] {sym} already closed on exchange (protective order) \"\n"
                "                             f\"— reason={rsn}\")\n"
                "                    _lv_on_exchange_closed(exchange, sym, pos, 'ExchangeClosed')\n"
                "                    open_pos_live.pop(sym, None)\n"
                "                    last_exit_time[sym] = time.time()\n"
                "                    _lv_save_state(state_file, open_pos_live)\n"
                "                    continue\n"
                "\n"
                "                # ── Execute exit ──\n"
                "                # ══ [ORDER-OF-OPERATIONS] Design principle ══\n"
                "                # 1. Exit attempt FIRST (with reduceOnly=True internally)\n"
                "                # 2. Only cancel protective orders AFTER exit confirms\n"
                "                # 3. On failure: DO NOT touch protective orders\n"
                "                # Reason: the exchange's closePosition=True auto-cancels the\n"
                "                # protective bracket when the position closes. So we don't\n"
                "                # need to cancel them ourselves. If the exit fails, the\n"
                "                # protective orders remain and continue to protect.\n"
                "                try:\n"
                "                    s = 'sell' if pos['action'] == 'BUY' else 'buy'\n"
                "\n"
                "                    # [APEX & MAXHOLD PARITY] Marketable exits when enabled\n"
                "                    _apex_urgent_lv = bool(getattr(\n"
                "                        CFG, 'PO_EXIT_APEX_URGENT', True))\n"
                "                    _maxhold_urgent_lv = bool(getattr(\n"
                "                        CFG, 'PO_EXIT_MAXHOLD_URGENT', True))\n"
                "                    _urgent = (\n"
                "                        'Emergency' in rsn\n"
                "                        or 'Hard TP' in rsn\n"
                "                        or 'BEEsc-breakeven' in rsn\n"
                "                        or 'LiqProximity' in rsn\n"
                "                        or (_apex_urgent_lv and (\n"
                "                            ('Apex' in rsn) or ('Topo-Div' in rsn)))\n"
                "                        or (_maxhold_urgent_lv and ('MaxHold' in rsn))\n"
                "                    )\n"
                "\n"
                "                    _exit_ok = False\n"
                "                    exec_price = 0.0\n"
                "                    exit_reason = \"\"\n"
                "\n"
                "                    _exit_caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=True)\n"
                "                    _exit_need_slice = bool(\n"
                "                        getattr(CFG, 'SLICER_ENABLED', True)\n"
                "                        and (float(pos.get('qty') or 0.0) > _exit_caps['max_qty']\n"
                "                             or float(pos.get('qty') or 0.0) * price > float(getattr(CFG, 'SLICER_MAX_CHUNK_USD', 25000.0)))\n"
                "                    )\n"
                "                    if _exit_need_slice:\n"
                "                        _apex_fb_s = bool(getattr(CFG, 'PO_EXIT_APEX_MARKET_FALLBACK', True)) and (('Apex' in rsn) or ('Topo-Div' in rsn))\n"
                "                        _mh_fb_s = bool(getattr(CFG, 'PO_EXIT_MAXHOLD_MARKET_FALLBACK', True)) and ('MaxHold' in rsn)\n"
                "                        _sl_fb_s = bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True)) and ('Emergency' in rsn)\n"
                "                        _cross_s = bool(_urgent and getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))\n"
                "                        _wait_s = int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4)) if _urgent else int(CFG.PO_EXIT_MAX_WAIT_S)\n"
                "                        result = _execute_sliced_exit(\n"
                "                            exchange, sym, s, float(pos['qty']), pos, rsn,\n"
                "                            allow_market_fallback=(_apex_fb_s or _mh_fb_s or _sl_fb_s or ('LiqProximity' in rsn)),\n"
                "                            cross_spread=_cross_s, max_wait_s=_wait_s,\n"
                "                        )\n"
                "                        if result.get('filled_qty') and result['filled_qty'] > 0:\n"
                "                            exec_price = float(result['avg_price'])\n"
                "                            exit_reason = f\"{rsn} ({result['reason']})\"\n"
                "                            _exit_ok = True\n"
                "                        else:\n"
                "                            log.warning(f\"⚠️ [Slicer-Exit] {sym} no fill ({result.get('reason')}) — staying open\")\n"
                "                            continue"
            ),
            new=(
                "                if not ex:\n"
                "                    pos.pop('_sl_first_hit_ts', None)\n"
                "                    continue\n"
                "\n"
                "                # Give exchange STOP_LIMIT a short grace window so we don't race it with Market\n"
                "                if (rsn == 'Emergency SL'\n"
                "                        and getattr(CFG, 'SL_LOCAL_BOUNDED_LIMIT', True)\n"
                "                        and getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True)\n"
                "                        and pos.get('_prot_last_sl') is not None):\n"
                "                    _now_sl_g = time.time()\n"
                "                    _hit0 = pos.setdefault('_sl_first_hit_ts', _now_sl_g)\n"
                "                    _grace_s = float(getattr(CFG, 'SL_EXCHANGE_GRACE_S', 6.0))\n"
                "                    _bf_g = _sl_effective_buffer_frac(pos)\n"
                "                    _gb_g, _, _esc_g = _sl_gap_and_liq_status(\n"
                "                        pos, price, float(pos.get('sl') or price), _bf_g)\n"
                "                    if (not _esc_g) and (_gb_g <= _bf_g) and ((_now_sl_g - float(_hit0)) < _grace_s):\n"
                "                        log.debug(f\"[SL-Grace] {sym} waiting for exchange STOP_LIMIT \"\n"
                "                                  f\"({_now_sl_g - float(_hit0):.1f}s/{_grace_s:.1f}s)\")\n"
                "                        continue\n"
                "\n"
                "                # ══ [LV08/A1] exit was triggered: does the position still exist on the exchange? ══\n"
                "                # 'closed' needs two consecutive successful empty answers; an API error never means flat.\n"
                "                _lv_pc = _lv_exit_precheck(exchange, sym, pos)\n"
                "                if _lv_pc == 'closed':\n"
                "                    log.info(f\"[Exit-Cleanup] {sym} already closed on exchange (protective order) \"\n"
                "                             f\"— reason={rsn}\")\n"
                "                    _lv_on_exchange_closed(exchange, sym, pos, 'ExchangeClosed')\n"
                "                    open_pos_live.pop(sym, None)\n"
                "                    last_exit_time[sym] = time.time()\n"
                "                    _lv_save_state(state_file, open_pos_live)\n"
                "                    continue\n"
                "\n"
                "                # ── Execute exit ──\n"
                "                try:\n"
                "                    s = 'sell' if pos['action'] == 'BUY' else 'buy'\n"
                "\n"
                "                    # [APEX & MAXHOLD PARITY] Marketable exits when enabled\n"
                "                    _apex_urgent_lv = bool(getattr(\n"
                "                        CFG, 'PO_EXIT_APEX_URGENT', True))\n"
                "                    _maxhold_urgent_lv = bool(getattr(\n"
                "                        CFG, 'PO_EXIT_MAXHOLD_URGENT', True))\n"
                "                    _urgent = (\n"
                "                        'Emergency' in rsn\n"
                "                        or 'Hard TP' in rsn\n"
                "                        or 'BEEsc-breakeven' in rsn\n"
                "                        or 'LiqProximity' in rsn\n"
                "                        or (_apex_urgent_lv and (\n"
                "                            ('Apex' in rsn) or ('Topo-Div' in rsn)))\n"
                "                        or (_maxhold_urgent_lv and ('MaxHold' in rsn))\n"
                "                    )\n"
                "\n"
                "                    _exit_ok = False\n"
                "                    exec_price = 0.0\n"
                "                    exit_reason = \"\"\n"
                "\n"
                "                    _exit_caps = _get_symbol_order_caps(exchange, sym, price, is_market_like=True)\n"
                "                    _exit_need_slice = bool(\n"
                "                        getattr(CFG, 'SLICER_ENABLED', True)\n"
                "                        and (float(pos.get('qty') or 0.0) > _exit_caps['max_qty']\n"
                "                             or float(pos.get('qty') or 0.0) * price > float(getattr(CFG, 'SLICER_MAX_CHUNK_USD', 25000.0)))\n"
                "                    )\n"
                "                    if rsn == 'Emergency SL' and getattr(CFG, 'SL_LOCAL_BOUNDED_LIMIT', True):\n"
                "                        _bsl_st, _bsl_px, _bsl_rsn, result = _execute_bounded_sl_exit(\n"
                "                            exchange, sym, pos, s, price,\n"
                "                            float(pos.get('sl') or price), _exit_need_slice,\n"
                "                        )\n"
                "                        if _bsl_st == 'already_closed':\n"
                "                            _lv_on_exchange_closed(exchange, sym, pos, 'ExchangeClosed')\n"
                "                            open_pos_live.pop(sym, None)\n"
                "                            last_exit_time[sym] = time.time()\n"
                "                            _lv_save_state(state_file, open_pos_live)\n"
                "                            continue\n"
                "                        if _bsl_st == 'retry':\n"
                "                            continue\n"
                "                        exec_price = _bsl_px\n"
                "                        exit_reason = _bsl_rsn\n"
                "                        _exit_ok = True\n"
                "                    elif _exit_need_slice:\n"
                "                        _apex_fb_s = bool(getattr(CFG, 'PO_EXIT_APEX_MARKET_FALLBACK', True)) and (('Apex' in rsn) or ('Topo-Div' in rsn))\n"
                "                        _mh_fb_s = bool(getattr(CFG, 'PO_EXIT_MAXHOLD_MARKET_FALLBACK', True)) and ('MaxHold' in rsn)\n"
                "                        _sl_fb_s = bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True)) and ('Emergency' in rsn)\n"
                "                        _cross_s = bool(_urgent and getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))\n"
                "                        _wait_s = int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4)) if _urgent else int(CFG.PO_EXIT_MAX_WAIT_S)\n"
                "                        result = _execute_sliced_exit(\n"
                "                            exchange, sym, s, float(pos['qty']), pos, rsn,\n"
                "                            allow_market_fallback=(_apex_fb_s or _mh_fb_s or _sl_fb_s or ('LiqProximity' in rsn)),\n"
                "                            cross_spread=_cross_s, max_wait_s=_wait_s,\n"
                "                        )\n"
                "                        if result.get('filled_qty') and result['filled_qty'] > 0:\n"
                "                            exec_price = float(result['avg_price'])\n"
                "                            exit_reason = f\"{rsn} ({result['reason']})\"\n"
                "                            _exit_ok = True\n"
                "                        else:\n"
                "                            log.warning(f\"⚠️ [Slicer-Exit] {sym} no fill ({result.get('reason')}) — staying open\")\n"
                "                            continue"
            ),
        ),
        PatchOp(
            name="7. CLI flags for bounded SL/trailing buffer",
            old=(
                "    p.add_argument(\"--po-wait-s\", type=int, default=None,\n"
                "                   help=\"Post-Only entry wait time (default 30s)\")"
            ),
            new=(
                "    p.add_argument(\"--po-wait-s\", type=int, default=None,\n"
                "                   help=\"Post-Only entry wait time (default 30s)\")\n"
                "    p.add_argument(\"--sl-limit-buf-bps\", type=float, default=None,\n"
                "                   help=\"STOP_LIMIT buffer in bps (default 20 = 0.2%%)\")\n"
                "    p.add_argument(\"--sl-sigma-buffer\", action=\"store_true\",\n"
                "                   help=\"Scale STOP_LIMIT buffer by 0.5*sigma_bar instead of strict 20bps\")\n"
                "    p.add_argument(\"--no-sl-bounded-local\", action=\"store_true\",\n"
                "                   help=\"Disable local bounded SL limit (legacy Market fallback)\")"
            ),
        ),
        PatchOp(
            name="8. main() wiring for bounded SL CLI flags",
            old="    if args.po_wait_s is not None:   CFG.PO_MAX_WAIT_S = args.po_wait_s",
            new=(
                "    if args.po_wait_s is not None:   CFG.PO_MAX_WAIT_S = args.po_wait_s\n"
                "    if getattr(args, \"sl_limit_buf_bps\", None) is not None:\n"
                "        CFG.PROTECTIVE_SL_LIMIT_BUFFER_FRAC = max(0.0001, float(args.sl_limit_buf_bps) * 1e-4)\n"
                "        log.info(f\"[SL-Limit] buffer={CFG.PROTECTIVE_SL_LIMIT_BUFFER_FRAC*100:.2f}%%\")\n"
                "    if getattr(args, \"sl_sigma_buffer\", False):\n"
                "        CFG.PROTECTIVE_SL_STRICT_BUFFER = False\n"
                "        log.info(\"[SL-Limit] sigma-scaled buffer ENABLED\")\n"
                "    if getattr(args, \"no_sl_bounded_local\", False):\n"
                "        CFG.SL_LOCAL_BOUNDED_LIMIT = False\n"
                "        log.warning(\"[SL-Limit] local bounded SL DISABLED (legacy market fallback)\")"
            ),
        ),
        PatchOp(
            name="9. main() --no-dynamic-trail preserve TRAIL_USE_SUBBARS_ONLY",
            old=(
                "    if args.no_dynamic_trail:\n"
                "        CFG.TRAIL_DYNAMIC = False\n"
                "        # [SUB-BAR-GATE] Auto-enable sub-bar-only trailing in live/testnet\n"
                "        # so live matches backtest (SL updates once per sub-bar close).\n"
                "        if CFG.mode in ('live', 'testnet') and not CFG.TRAIL_USE_SUBBARS_ONLY:\n"
                "            CFG.TRAIL_USE_SUBBARS_ONLY = True\n"
                "            CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC = min(\n"
                "                float(CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC),\n"
                "                float(CFG.TRAIL_MIN_STEP),\n"
                "            )\n"
                "            log.info(\n"
                "                \"[Trail] --no-dynamic-trail in live → \"\n"
                "                \"TRAIL_USE_SUBBARS_ONLY=True (SL updates only on \"\n"
                "                \"sub-bar close, parity with backtest)\"\n"
                "            )"
            ),
            new=(
                "    if args.no_dynamic_trail:\n"
                "        CFG.TRAIL_DYNAMIC = False\n"
                "        if CFG.mode in ('live', 'testnet'):\n"
                "            CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC = min(\n"
                "                float(CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC),\n"
                "                float(CFG.TRAIL_MIN_STEP),\n"
                "            )\n"
                "            log.info(\n"
                "                f\"[Trail] --no-dynamic-trail in {CFG.mode}: \"\n"
                "                f\"TRAIL_USE_SUBBARS_ONLY={CFG.TRAIL_USE_SUBBARS_ONLY}, \"\n"
                "                f\"sync_step={CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC}\"\n"
                "            )"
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
        print("[DRY-RUN] All 9 anchors verified cleanly; file was NOT modified.")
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

    spec = importlib.util.spec_from_file_location("qtt_bounded_sl_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_bounded_sl_mod"] = mod
    spec.loader.exec_module(mod)

    # Mock exchange recording exact order sequence & types
    class _MockExchange:
        def __init__(self):
            self.calls = []
            self.open_orders = []
            self.positions = [
                {
                    "symbol": "SOL/USDT:USDT",
                    "info": {
                        "positionAmt": "10",
                        "entryPrice": "100.0",
                        "liquidationPrice": "90.0",
                    },
                }
            ]
            self.next_id = 100
            self.last_bid = 99.90
            self.last_ask = 99.95

        def price_to_precision(self, sym, px):
            return round(float(px), 4)

        def amount_to_precision(self, sym, q):
            return round(float(q), 4)

        def market(self, sym):
            return {
                "limits": {"amount": {"min": 0.01, "max": 100000}, "cost": {"min": 5.0}},
                "precision": {"price": 0.0001},
                "info": {"filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"}]},
            }

        def fetch_open_orders(self, sym=None, params=None):
            return list(self.open_orders)

        def fetch_positions(self, syms=None):
            return list(self.positions)

        def fetch_order_book(self, sym, limit=5):
            return {"bids": [[self.last_bid, 100.0]], "asks": [[self.last_ask, 100.0]]}

        def create_order(self, sym, otype, side, qty, price=None, params=None):
            self.next_id += 1
            oid = str(self.next_id)
            params = params or {}
            rec = {
                "id": oid,
                "symbol": sym,
                "type": otype,
                "side": side,
                "amount": qty,
                "price": price,
                "params": dict(params),
                "stopPrice": params.get("stopPrice"),
                "info": {
                    "orderType": "STOP" if otype == "STOP" else otype.upper(),
                    "stopPrice": params.get("stopPrice"),
                },
                "status": "open",
                "filled": 0.0,
            }
            self.calls.append(("create", otype, side, qty, price, params))
            if otype == "market":
                rec["status"] = "closed"
                rec["filled"] = qty
                rec["average"] = self.last_bid if side == "sell" else self.last_ask
            elif otype == "limit" and (
                (side == "sell" and price <= self.last_bid)
                or (side == "buy" and price >= self.last_ask)
            ):
                rec["status"] = "closed"
                rec["filled"] = qty
                rec["average"] = self.last_bid if side == "sell" else self.last_ask
            else:
                self.open_orders.append(rec)
            return rec

        def fetch_order(self, oid, sym):
            for o in self.open_orders:
                if str(o["id"]) == str(oid):
                    return o
            return {"id": oid, "status": "closed", "filled": 10.0, "average": self.last_bid}

        def cancel_order(self, oid, sym, params=None):
            self.calls.append(("cancel", oid))
            self.open_orders = [o for o in self.open_orders if str(o["id"]) != str(oid)]
            return {"id": oid, "status": "canceled"}

    # 1. Test strict 0.2% buffer even when _sigma_bar is large (0.02 -> old code gave 1.0%)
    mod.CFG.PROTECTIVE_SL_USE_LIMIT = True
    mod.CFG.PROTECTIVE_SL_STRICT_BUFFER = True
    mod.CFG.PROTECTIVE_SL_LIMIT_BUFFER_FRAC = 0.002
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.SLICER_ENABLED = False

    ex = _MockExchange()
    pos = {
        "action": "BUY",
        "entry": 100.0,
        "qty": 10.0,
        "sl": 99.0,
        "tp1": 107.0,
        "_sigma_bar": 0.02,
        "sl_dist_initial": 1.0,
        "liq_price_estimated": 90.0,
    }
    assert mod._place_protective_orders(ex, "SOL/USDT", pos) is True
    sl_creates = [c for c in ex.calls if c[0] == "create" and c[1] == "STOP"]
    assert len(sl_creates) == 1
    assert abs(sl_creates[0][4] - 99.0 * 0.998) < 1e-6, f"Expected strict 0.2% limit, got {sl_creates[0][4]}"
    print("[TEST] Strict 0.2% STOP_LIMIT buffer verified (no sigma inflation)")

    # 2. Test Place-Before-Cancel when trailing updates SL from 99.0 -> 100.5
    ex.calls.clear()
    pos["sl"] = 100.5
    assert mod._place_protective_orders(ex, "SOL/USDT", pos) is True
    # New STOP order MUST be created BEFORE the old STOP order is cancelled
    create_idx = next(i for i, c in enumerate(ex.calls) if c[0] == "create" and c[1] == "STOP")
    cancel_idx = next(i for i, c in enumerate(ex.calls) if c[0] == "cancel")
    assert create_idx < cancel_idx, f"Expected Place-Before-Cancel, got order {ex.calls}"
    print("[TEST] Place-Before-Cancel trailing SL replacement verified (0ms unprotected gap)")

    # 3. Test _execute_bounded_sl_exit uses bounded Limit (NO market order) on normal SL touch
    ex.calls.clear()
    ex.last_bid, ex.last_ask = 100.40, 100.45
    st, ep, rsn, _ = mod._execute_bounded_sl_exit(
        ex, "SOL/USDT", pos, "sell", price=100.45, sl_px=100.5, need_slice=False
    )
    assert st == "filled"
    assert not any(c[0] == "create" and c[1] == "market" for c in ex.calls), "Unexpected Market order!"
    lim_calls = [c for c in ex.calls if c[0] == "create" and c[1] == "limit"]
    assert len(lim_calls) == 1 and abs(lim_calls[0][4] - 100.5 * 0.998) < 1e-4
    print(f"[TEST] Local bounded SL exit passed without Market order: {rsn} @ {ep}")

    # 4. Test flash-crash escalation triggers Market ONLY when gap >= 2.5*buf
    ex.calls.clear()
    ex.last_bid, ex.last_ask = 99.80, 99.85
    st2, ep2, rsn2, _ = mod._execute_bounded_sl_exit(
        ex, "SOL/USDT", pos, "sell", price=99.80, sl_px=100.5, need_slice=False
    )
    assert st2 == "filled" and "gap_escalation" in rsn2
    assert any(c[0] == "create" and c[1] == "market" for c in ex.calls)
    print(f"[TEST] Anti-liquidation gap escalation passed: {rsn2} @ {ep2}")
    print("[PASS] All bounded SL & trailing verification tests succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply bounded-slippage Trailing & SL STOP_LIMIT patch."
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
        help="Run mock-exchange unit tests against the patched file",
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
