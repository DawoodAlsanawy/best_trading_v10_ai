#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #4: Synchronize & sweep PO_MAX_WAIT_S (--po-wait-s) BEFORE
discovering new opportunities.

Verified against exact lines from inspect_anchors.py:
  - load_pending_orders() (L14734..L14735)
  - monitor_pending_orders() (L14980..L15005)
  - _lv_monitor_pending_orders() (L17473..L17478)
  - _lv_pending_drop_stale() (L17505..L17514)
  - run_live() pre-discovery block (L23742..L23751)
"""

import argparse
import os
import py_compile
import shutil
import sys
import time as _time_mod
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7.py"
PATCH_MARKER = "# ═══ [PO-WAIT-PRE-DISCOVERY-PATCH-APPLIED] ═══"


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
            name="2. load_pending_orders synchronize timeout_s with active PO_MAX_WAIT_S",
            old=(
                "            log.info(f\"[Pending] Restored {len(_PENDING_ORDERS)} \"\n"
                "                     f\"pending orders (cleaned {_cleaned} stale refs)\")"
            ),
            new=(
                "            _active_po_w = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)\n"
                "            if _active_po_w > 0.0:\n"
                "                _synced_po = 0\n"
                "                for _rec in _PENDING_ORDERS.values():\n"
                "                    _old_t = float(_rec.get('timeout_s') or 0.0)\n"
                "                    if _old_t <= 0.0 or _old_t > _active_po_w:\n"
                "                        _rec['timeout_s'] = _active_po_w\n"
                "                        _synced_po += 1\n"
                "                if _synced_po > 0:\n"
                "                    log.info(f\"[Pending] Re-initialized timeout_s <= {_active_po_w:.0f}s for {_synced_po} restored order(s)\")\n"
                "            log.info(f\"[Pending] Restored {len(_PENDING_ORDERS)} \"\n"
                "                     f\"pending orders (cleaned {_cleaned} stale refs)\")"
            ),
        ),
        PatchOp(
            name="3. monitor_pending_orders add force_rest & enforce active PO_MAX_WAIT_S",
            old=(
                "def monitor_pending_orders(exchange, open_pos_live: Dict,\n"
                "                           loop_iter: int = 0,\n"
                "                           assets: Optional[Dict] = None) -> None:\n"
                "    \"\"\"\n"
                "    Sweep all pending orders. Promote filled ones, drop canceled/expired,\n"
                "    cancel timed-out ones. Bounded to PO_MAX_WAIT_S + grace.\n"
                "    \"\"\"\n"
                "    if not getattr(CFG, 'PENDING_ENABLED', True):\n"
                "        return\n"
                "    now = time.time()\n"
                "    use_rest = (loop_iter % max(int(getattr(CFG, 'PENDING_REST_CHECK_EVERY', 2)), 1) == 0)\n"
                "\n"
                "    # Parallel REST sweep when multiple pending orders exist\n"
                "    _pre_swept = set()\n"
                "    if use_rest and len(_PENDING_ORDERS) > 1:\n"
                "        _p_syms = list(_PENDING_ORDERS.keys())\n"
                "        with ThreadPoolExecutor(max_workers=min(len(_p_syms), 8)) as _sw_ex:\n"
                "            list(_sw_ex.map(lambda _s: _sweep_pending_once(exchange, _s), _p_syms))\n"
                "        _pre_swept.update(_p_syms)\n"
                "\n"
                "    # Parallel promotion fast-path for already-closed full fills\n"
                "    _fast_promote = []\n"
                "    for sym in list(_PENDING_ORDERS.keys()):\n"
                "        rec = _PENDING_ORDERS.get(sym)\n"
                "        if rec is None:\n"
                "            continue"
            ),
            new=(
                "def monitor_pending_orders(exchange, open_pos_live: Dict,\n"
                "                           loop_iter: int = 0,\n"
                "                           assets: Optional[Dict] = None,\n"
                "                           force_rest: bool = False) -> None:\n"
                "    \"\"\"\n"
                "    Sweep all pending orders. Promote filled ones, drop canceled/expired,\n"
                "    cancel timed-out ones. Strictly bounded to active PO_MAX_WAIT_S.\n"
                "    \"\"\"\n"
                "    if not getattr(CFG, 'PENDING_ENABLED', True):\n"
                "        return\n"
                "    now = time.time()\n"
                "    use_rest = force_rest or (loop_iter % max(int(getattr(CFG, 'PENDING_REST_CHECK_EVERY', 2)), 1) == 0)\n"
                "    _active_po_cap = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)\n"
                "\n"
                "    # Parallel REST sweep when multiple pending orders exist\n"
                "    _pre_swept = set()\n"
                "    if use_rest and len(_PENDING_ORDERS) > 1:\n"
                "        _p_syms = list(_PENDING_ORDERS.keys())\n"
                "        with ThreadPoolExecutor(max_workers=min(len(_p_syms), 8)) as _sw_ex:\n"
                "            list(_sw_ex.map(lambda _s: _sweep_pending_once(exchange, _s), _p_syms))\n"
                "        _pre_swept.update(_p_syms)\n"
                "\n"
                "    # Parallel promotion fast-path for already-closed full fills + timeout sync\n"
                "    _fast_promote = []\n"
                "    for sym in list(_PENDING_ORDERS.keys()):\n"
                "        rec = _PENDING_ORDERS.get(sym)\n"
                "        if rec is None:\n"
                "            continue\n"
                "        if _active_po_cap > 0.0:\n"
                "            _cur_t = float(rec.get('timeout_s') or 0.0)\n"
                "            if _cur_t <= 0.0 or _cur_t > _active_po_cap:\n"
                "                rec['timeout_s'] = _active_po_cap"
            ),
        ),
        PatchOp(
            name="4. _lv_monitor_pending_orders forward force_rest parameter",
            old=(
                "def _lv_monitor_pending_orders(exchange, open_pos_live, loop_iter=0, assets=None):\n"
                "    if assets:\n"
                "        _lv_refresh_pending_refs(assets)\n"
                "    before = set(open_pos_live.keys())\n"
                "    _lv_orig_monitor_pending(exchange, open_pos_live, loop_iter, assets=assets)"
            ),
            new=(
                "def _lv_monitor_pending_orders(exchange, open_pos_live, loop_iter=0, assets=None, force_rest=False):\n"
                "    if assets:\n"
                "        _lv_refresh_pending_refs(assets)\n"
                "    before = set(open_pos_live.keys())\n"
                "    _lv_orig_monitor_pending(exchange, open_pos_live, loop_iter, assets=assets, force_rest=force_rest)"
            ),
        ),
        PatchOp(
            name="5. _lv_pending_drop_stale enforce active PO_MAX_WAIT_S on startup",
            old=(
                "def _lv_pending_drop_stale(exchange, max_age_s: float = 600.0) -> int:\n"
                "    # startup: drop only orders older than THEIR OWN timeout (+grace) and cancel them on the exchange.\n"
                "    # (the old code dropped everything older than 1h without cancelling → orphan fills)\n"
                "    now = time.time()\n"
                "    removed = 0\n"
                "    for sym, rec in list(_PENDING_ORDERS.items()):\n"
                "        age = now - float(rec.get('placed_at', 0.0))\n"
                "        limit = float(rec.get('timeout_s') or 0.0) + max_age_s"
            ),
            new=(
                "def _lv_pending_drop_stale(exchange, max_age_s: float = 600.0) -> int:\n"
                "    # startup: enforce active PO_MAX_WAIT_S strictly (short 30s grace when PO_MAX_WAIT_S>0)\n"
                "    now = time.time()\n"
                "    removed = 0\n"
                "    _po_w = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)\n"
                "    for sym, rec in list(_PENDING_ORDERS.items()):\n"
                "        age = now - float(rec.get('placed_at', 0.0))\n"
                "        _t_rec = float(rec.get('timeout_s') or 0.0)\n"
                "        if _po_w > 0.0:\n"
                "            _t_eff = min(_t_rec, _po_w) if _t_rec > 0.0 else _po_w\n"
                "            limit = _t_eff + 30.0\n"
                "        else:\n"
                "            limit = _t_rec + max_age_s"
            ),
        ),
        PatchOp(
            name="6. Add _sync_pending_and_deferred_before_discovery helper",
            old="_LIVE_BATCH_LOCK = _th2.Lock()",
            new=(
                "_LIVE_BATCH_LOCK = _th2.Lock()\n"
                "\n"
                "\n"
                "def _sync_pending_and_deferred_before_discovery(\n"
                "    exchange, open_pos_live: Dict, loop_iter: int, assets: Dict,\n"
                "    cap_live: float, peak_cap_live: float, corr_cache: Dict,\n"
                ") -> None:\n"
                "    \"\"\"\n"
                "    Mandatory pre-discovery PO_MAX_WAIT_S sweep & deferred cleanup:\n"
                "      - Forces REST check on _PENDING_ORDERS so any order whose po-wait-s\n"
                "        expired during OHLCV/retrain (or on odd loop_iter) is cancelled/promoted\n"
                "        and freed BEFORE evaluating _total_exposure and build_signals.\n"
                "    \"\"\"\n"
                "    try:\n"
                "        if getattr(CFG, 'PENDING_ENABLED', True) and _PENDING_ORDERS:\n"
                "            monitor_pending_orders(\n"
                "                exchange, open_pos_live, loop_iter,\n"
                "                assets=assets, force_rest=True,\n"
                "            )\n"
                "            save_pending_orders()\n"
                "    except Exception as _pe:\n"
                "        log.warning(f\"[PreDiscovery-Pending] sweep failed: {_pe}\")\n"
                "    try:\n"
                "        _process_deferred_signals(\n"
                "            exchange, open_pos_live, assets,\n"
                "            cap_live, peak_cap_live, corr_cache,\n"
                "        )\n"
                "    except Exception as _de:\n"
                "        log.debug(f\"[PreDiscovery-Deferred] process error: {_de}\")"
            ),
        ),
        PatchOp(
            name="7. run_live invoke pre-discovery PO_MAX_WAIT_S sweep & refresh effective_max",
            old=(
                "            try:\n"
                "                _process_deferred_signals(\n"
                "                    exchange, open_pos_live, assets,\n"
                "                    cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                    peak_cap_live, corr_cache,\n"
                "                )\n"
                "            except Exception as _def_e:\n"
                "                log.debug(f\"[Deferred] process error: {_def_e}\")\n"
                "\n"
                "            if (len(open_pos_live) < effective_max\n"
                "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):"
            ),
            new=(
                "            # ══ [PRE-DISCOVERY] Sweep PO_MAX_WAIT_S & deferred BEFORE signal discovery ══\n"
                "            _sync_pending_and_deferred_before_discovery(\n"
                "                exchange, open_pos_live, loop_iter, assets,\n"
                "                cap_live if 'cap_live' in dir() else _last_known_cap,\n"
                "                peak_cap_live, corr_cache,\n"
                "            )\n"
                "            # Refresh effective_max in case pending orders promoted/expired above\n"
                "            _n_open = len(open_pos_live)\n"
                "            if not (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
                "                    and getattr(CFG, 'REV_PARITY_NO_SOFTCAP', True)):\n"
                "                effective_max = min(cfg.MAX_CONCURRENT_ASSETS, max(_soft_cap, _n_open + 1))\n"
                "\n"
                "            if (len(open_pos_live) < effective_max\n"
                "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):"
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
    import json
    import tempfile

    spec = importlib.util.spec_from_file_location("qtt_powait_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_powait_mod"] = mod
    spec.loader.exec_module(mod)

    class _MockExPre:
        def __init__(self):
            self.cancelled = []
            self.fetched = []

        def fetch_order(self, oid, sym):
            self.fetched.append((oid, sym))
            return {"id": oid, "status": "open", "filled": 0.0, "price": 100.0}

        def cancel_order(self, oid, sym, params=None):
            self.cancelled.append((oid, sym))
            return {"id": oid, "status": "canceled"}

    # 1. Test load_pending_orders re-initializes stale timeout_s > PO_MAX_WAIT_S
    mod.CFG.PO_MAX_WAIT_S = 300
    with tempfile.TemporaryDirectory() as tmpd:
        old_cwd = os.getcwd()
        os.chdir(tmpd)
        try:
            with open("pending_orders_live.json", "w") as fh:
                json.dump(
                    {
                        "AAA/USDT": {
                            "order_id": "101",
                            "sym": "AAA/USDT",
                            "side": "buy",
                            "action": "BUY",
                            "qty": 1.0,
                            "price": 100.0,
                            "placed_at": _time_mod.time() - 400.0,
                            "timeout_s": 14000.0,
                            "status": "open",
                            "filled": 0.0,
                        }
                    },
                    fh,
                )
            mod.load_pending_orders("live")
            assert mod._PENDING_ORDERS["AAA/USDT"]["timeout_s"] == 300.0

            # 2. Test _lv_pending_drop_stale respects active PO_MAX_WAIT_S=300
            ex_drop = _MockExPre()
            removed = mod._lv_pending_drop_stale(ex_drop, max_age_s=600.0)
            assert removed == 1 and "AAA/USDT" not in mod._PENDING_ORDERS
        finally:
            os.chdir(old_cwd)

    # 3. Test _sync_pending_and_deferred_before_discovery forces REST even on odd loop_iter=1
    mod.CFG.PENDING_ENABLED = True
    mod.CFG.PO_MAX_WAIT_S = 300
    mod._PENDING_ORDERS.clear()
    mod._PENDING_ORDERS["BBB/USDT"] = {
        "order_id": "202",
        "sym": "BBB/USDT",
        "side": "buy",
        "action": "BUY",
        "qty": 1.0,
        "price": 100.0,
        "placed_at": _time_mod.time() - 350.0,
        "timeout_s": 14000.0,
        "status": "open",
        "filled": 0.0,
    }
    ex_sync = _MockExPre()
    mod._PENDING_ORDERS_PATH = ""
    mod._sync_pending_and_deferred_before_discovery(
        ex_sync, {}, loop_iter=1, assets={}, cap_live=500.0, peak_cap_live=500.0, corr_cache={}
    )
    assert "BBB/USDT" not in mod._PENDING_ORDERS, "Expired order was not cleared before discovery!"
    assert len(ex_sync.fetched) >= 1 and len(ex_sync.cancelled) == 1

    print("[TEST] PO_MAX_WAIT_S re-initialization & pre-discovery forced sweep passed!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply focused PO_MAX_WAIT_S pre-discovery synchronization & sweep patch."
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
