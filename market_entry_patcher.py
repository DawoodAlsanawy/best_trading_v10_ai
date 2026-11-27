#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
═══════════════════════════════════════════════════════════════════════════════
  Market Entry Patcher — v2 (Corrected for fixed_LV_v5)
═══════════════════════════════════════════════════════════════════════════════
يحول place_pending_entry من GTX إلى Market/Marketable Limit
Anchor الجديد يستخدم:
  if _exec_mode == "gtx":
      _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))
(بدون أي نص عربي، ASCII نقي، فريد)

الاستخدام:
  python3 market_entry_patcher.py --dry-run
  python3 market_entry_patcher.py
  python3 market_entry_patcher.py --rollback
═══════════════════════════════════════════════════════════════════════════════
"""
import argparse
import ast
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v5.py"
MARKER = "# ═══ [MARKET-ENTRY-APPLIED] ═══"


PATCHES = [

    # ═════════════════════════════════════════════════════════════════════
    # P01 — Config
    # ═════════════════════════════════════════════════════════════════════
    {
        "id": "P01-config",
        "desc": "Add ENTRY_MARKET_* config fields",
        "old": (
            "    PENDING_ENABLED: bool = True\n"
            "    PENDING_FILE_PREFIX: str = \"pending_orders\"\n"
        ),
        "new": (
            "    PENDING_ENABLED: bool = True\n"
            "    # ══ [MARKET ENTRY] ══\n"
            "    ENTRY_MARKET_ORDER: bool = False\n"
            "    ENTRY_MARKET_USE_LIMIT: bool = True\n"
            "    ENTRY_MARKET_LIMIT_BUFFER_BPS: float = 5.0\n"
            "    # ══ [MARKET ENTRY end] ══\n"
            "    PENDING_FILE_PREFIX: str = \"pending_orders\"\n"
        ),
    },

    # ═════════════════════════════════════════════════════════════════════
    # P02 — Market entry block (new anchor: _allow_crossed line)
    # ═════════════════════════════════════════════════════════════════════
    {
        "id": "P02-market-entry-block",
        "desc": "Insert market/marketable entry before GTX block",
        "old": (
            "    if _exec_mode == \"gtx\":\n"
            "        _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))\n"
        ),
        "new": (
            "    # ══ [MARKET ENTRY] ══\n"
            "    if (getattr(CFG, 'ENTRY_MARKET_ORDER', False)\n"
            "            and _exec_mode == \"gtx\"):\n"
            "        _me_use_limit = bool(getattr(CFG, 'ENTRY_MARKET_USE_LIMIT', True))\n"
            "        _me_buf_bps = float(getattr(CFG, 'ENTRY_MARKET_LIMIT_BUFFER_BPS', 5.0))\n"
            "        _me_order = None\n"
            "        try:\n"
            "            if _me_use_limit:\n"
            "                _me_ob = exchange.fetch_order_book(sym, limit=5)\n"
            "                if not _me_ob.get('bids') or not _me_ob.get('asks'):\n"
            "                    log.warning(f\"[MarketEntry] {sym} empty book - skip\")\n"
            "                    return None\n"
            "                _me_bb = float(_me_ob['bids'][0][0])\n"
            "                _me_ba = float(_me_ob['asks'][0][0])\n"
            "                if side == 'buy':\n"
            "                    _me_px = _me_ba * (1.0 + _me_buf_bps * 1e-4)\n"
            "                else:\n"
            "                    _me_px = _me_bb * (1.0 - _me_buf_bps * 1e-4)\n"
            "                try:\n"
            "                    _me_px = float(exchange.price_to_precision(sym, _me_px))\n"
            "                except Exception:\n"
            "                    pass\n"
            "                _me_order = exchange.create_order(\n"
            "                    sym, 'limit', side, qty, _me_px, params={}\n"
            "                )\n"
            "            else:\n"
            "                _me_order = exchange.create_order(\n"
            "                    sym, 'market', side, qty\n"
            "                )\n"
            "        except Exception as _me_err:\n"
            "            log.warning(f\"[MarketEntry] {sym} order failed: {_me_err}\")\n"
            "            return None\n"
            "        _me_v = verify_fill(exchange, _me_order['id'], sym, timeout_s=3.0)\n"
            "        if _me_v and _me_v.get('filled'):\n"
            "            _me_entry_px = float(_me_v.get('avg_price') or 0.0)\n"
            "            _me_filled = float(_me_v.get('qty') or qty)\n"
            "            _me_status = 'closed'\n"
            "        else:\n"
            "            log.warning(f\"[MarketEntry] {sym} fill not confirmed - registering as open\")\n"
            "            _me_entry_px = float(target) if target > 0 else float(sig.price)\n"
            "            _me_filled = 0.0\n"
            "            _me_status = 'open'\n"
            "        _me_fi = 0\n"
            "        try:\n"
            "            if ad is not None:\n"
            "                _me_fi = max(0, min(int(sig.feat_idx), len(ad.E_therm) - 1))\n"
            "        except Exception:\n"
            "            pass\n"
            "        _me_rec = {\n"
            "            'order_id': str(_me_order['id']),\n"
            "            'sym': sym, 'side': side, 'action': sig.action,\n"
            "            'qty': float(qty), 'price': float(_me_entry_px),\n"
            "            'orig_sl_dist': float(abs(sig.price - sig.sl)),\n"
            "            'orig_tp_dist': float(abs(sig.tp1 - sig.price)),\n"
            "            'T_info': float(sig.T_info_val),\n"
            "            'dyn_risk': float(sig.dynamic_risk),\n"
            "            'leverage': int(leverage),\n"
            "            'entry_fi': int(_me_fi),\n"
            "            'placed_at': time.time(),\n"
            "            'timeout_s': float(timeout_s),\n"
            "            'status': _me_status,\n"
            "            'filled': float(_me_filled),\n"
            "            'avg_price': float(_me_entry_px),\n"
            "            'signal_ref': sig,\n"
            "            '_orig_score': float(getattr(sig, 'score', 0.0)),\n"
            "            'score_ref': float(sig.score),\n"
            "            'capital_at_placement': 0.0,\n"
            "            'mmr_at_placement': float(_get_mmr_for_symbol(exchange, sym)),\n"
            "            'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),\n"
            "            'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0) or 0.0),\n"
            "            'decay_stage': 0,\n"
            "            'ad_ref': ad,\n"
            "            'execution_mode': 'market' if not _me_use_limit else 'marketable_limit',\n"
            "            'marketable_px': 0.0,\n"
            "        }\n"
            "        _PENDING_ORDERS[sym] = _me_rec\n"
            "        log.info(f\"[MarketEntry] {sig.action} {sym} @ {_me_entry_px:.6f} \"\n"
            "                 f\"qty={_me_filled:.6f} status={_me_status} \"\n"
            "                 f\"({'marketable_limit' if _me_use_limit else 'market'})\")\n"
            "        return _me_rec\n"
            "    if _exec_mode == \"gtx\":\n"
            "        _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))\n"
        ),
    },

    # ═════════════════════════════════════════════════════════════════════
    # P03 — CLI flags
    # ═════════════════════════════════════════════════════════════════════
    {
        "id": "P03-cli-flags",
        "desc": "Add market entry CLI flags",
        "old": (
            "    p.add_argument(\"--no-pending\", action=\"store_true\",\n"
            "                   help=\"Disable non-blocking pending orders (use legacy blocking)\")\n"
        ),
        "new": (
            "    p.add_argument(\"--no-pending\", action=\"store_true\",\n"
            "                   help=\"Disable non-blocking pending orders (use legacy blocking)\")\n"
            "    p.add_argument(\"--market-entry\", action=\"store_true\",\n"
            "                   help=\"[MarketEntry] marketable limit at best bid/ask\")\n"
            "    p.add_argument(\"--market-entry-pure\", action=\"store_true\",\n"
            "                   help=\"[MarketEntry] pure market order (no price cap)\")\n"
            "    p.add_argument(\"--market-entry-buffer-bps\", type=float, default=None,\n"
            "                   help=\"[MarketEntry] buffer over best bid/ask (default 5 bps)\")\n"
        ),
    },

    # ═════════════════════════════════════════════════════════════════════
    # P04 — CLI wiring
    # ═════════════════════════════════════════════════════════════════════
    {
        "id": "P04-cli-wiring",
        "desc": "Wire CLI flags into CFG",
        "old": (
            "    if args.no_pending:\n"
            "        CFG.PENDING_ENABLED = False\n"
        ),
        "new": (
            "    if args.no_pending:\n"
            "        CFG.PENDING_ENABLED = False\n"
            "    # ══ [MARKET ENTRY] ══\n"
            "    if getattr(args, 'market_entry', False):\n"
            "        CFG.ENTRY_MARKET_ORDER = True\n"
            "        CFG.ENTRY_MARKET_USE_LIMIT = True\n"
            "        log.info('[MarketEntry] ENABLED - marketable limit')\n"
            "    if getattr(args, 'market_entry_pure', False):\n"
            "        CFG.ENTRY_MARKET_ORDER = True\n"
            "        CFG.ENTRY_MARKET_USE_LIMIT = False\n"
            "        log.info('[MarketEntry] ENABLED - pure market')\n"
            "    if getattr(args, 'market_entry_buffer_bps', None) is not None:\n"
            "        CFG.ENTRY_MARKET_LIMIT_BUFFER_BPS = float(args.market_entry_buffer_bps)\n"
        ),
    },

    # ═════════════════════════════════════════════════════════════════════
    # P05 — Marker
    # ═════════════════════════════════════════════════════════════════════
    {
        "id": "P05-marker",
        "desc": "Add marker at file top",
        "old": (
            "# -*- coding: utf-8 -*-\n"
        ),
        "new": (
            "# ═══ [MARKET-ENTRY-APPLIED] ═══\n"
            "# -*- coding: utf-8 -*-\n"
        ),
    },
]


# ═══════════════════════════════════════════════════════════════════════════════
# CORE ENGINE
# ═══════════════════════════════════════════════════════════════════════════════

def _cnt(text, pat):
    return text.count(pat) if pat else 0


def _apply(content, patch):
    old, new, pid = patch["old"], patch["new"], patch["id"]
    if _cnt(content, new) == 1:
        return content, "already_applied", f"{pid}: already present"
    oc = _cnt(content, old)
    if oc == 0:
        return content, "not_found", f"{pid}: anchor not found"
    if oc > 1:
        return content, "ambiguous", f"{pid}: appears {oc}×"
    return content.replace(old, new, 1), "applied", f"{pid}: OK"


def _verify_syntax(c):
    try:
        ast.parse(c)
        return True, ""
    except SyntaxError as e:
        return False, f"line {e.lineno}: {e.msg}"


def run_patch(target, dry_run=False):
    print(f"\n{'═' * 70}")
    print(f"  Market Entry Patcher — v2 (Corrected)")
    print(f"  Target: {target}")
    print(f"  Mode  : {'DRY-RUN' if dry_run else 'APPLY'}")
    print(f"{'═' * 70}\n")

    if not target.exists():
        print(f"  ❌ Target not found: {target}\n")
        return 1

    original = target.read_text(encoding="utf-8")
    print(f"  📄 Loaded {len(original):,} chars "
          f"({original.count(chr(10)):,} lines)\n")

    if MARKER in original:
        if all(_cnt(original, p["new"]) == 1 for p in PATCHES):
            print(f"  ✅ File already fully patched.\n")
            return 0
        print(f"  ⚠️  Marker present but patches incomplete — use --rollback\n")
        return 2

    content = original
    applied, skipped, failed = [], [], []

    for i, patch in enumerate(PATCHES, 1):
        print(f"  [{i:02d}/{len(PATCHES)}] {patch['id']:<28} ", end="", flush=True)
        nc, st, d = _apply(content, patch)
        if st == "applied":
            content = nc
            applied.append(patch)
            print("✅ applied")
        elif st == "already_applied":
            skipped.append(patch)
            print("⏭️  already")
        else:
            failed.append((patch, d))
            print(f"❌ {st}")
            print(f"      └─ {d}")

    print(f"\n{'─' * 70}")
    print(f"  Summary: {len(applied)} applied, {len(skipped)} already, "
          f"{len(failed)} failed")
    print(f"{'─' * 70}\n")

    if failed:
        print(f"  ❌ Patching aborted — {len(failed)} failed. No file modified.\n")
        for p, d in failed:
            print(f"     • {p['id']}: {d}\n")
        return 3

    if not applied:
        print(f"  ✅ Already fully patched.\n")
        return 0

    print(f"  🔍 Validating syntax (ast.parse)...")
    ok, err = _verify_syntax(content)
    if not ok:
        print(f"  ❌ Syntax FAILED: {err}")
        print(f"     No file modified.\n")
        return 4
    print(f"  ✅ Syntax OK\n")

    if dry_run:
        print(f"  🧪 DRY-RUN — would write {len(content):,} chars\n")
        return 0

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = target.with_suffix(target.suffix + f".market_entry_{ts}")
    try:
        shutil.copy2(target, bk)
        print(f"  💾 Backup: {bk.name}")
    except Exception as e:
        print(f"  ❌ Backup failed: {e}\n")
        return 5

    tmp = target.with_suffix(target.suffix + ".market_entry_tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
        print(f"  ✅ Written: {target}\n")
    except Exception as e:
        print(f"  ❌ Write failed: {e}")
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        try:
            if bk.exists():
                shutil.copy2(bk, target)
                print(f"  🔄 Auto-rollback complete.\n")
        except Exception:
            pass
        return 6

    print(f"{'═' * 70}")
    print(f"  ✅ Applied successfully!")
    print(f"{'═' * 70}")
    print(f"  To use market entry:")
    print(f"    --market-entry        → marketable limit (recommended)")
    print(f"    --market-entry-pure   → pure market (no price cap)")
    print(f"")
    print(f"  Rollback: python3 {Path(__file__).name} --rollback")
    print(f"{'═' * 70}\n")
    return 0


def run_verify(target):
    if not target.exists():
        print(f"  ❌ Not found\n")
        return 1
    c = target.read_text(encoding="utf-8")
    print(f"  Marker: {'✅' if MARKER in c else '❌'}\n")
    ok, bad = 0, 0
    for p in PATCHES:
        if _cnt(c, p["new"]) == 1:
            print(f"  ✅ {p['id']}")
            ok += 1
        else:
            print(f"  ❌ {p['id']}")
            bad += 1
    print(f"\n  {ok}/{len(PATCHES)} verified\n")
    return 0 if ok == len(PATCHES) else 2


def run_rollback(target):
    if not target.exists():
        print(f"  ❌ Not found\n")
        return 1
    bks = sorted(target.parent.glob(target.name + ".market_entry_*"),
                 key=lambda p: p.stat().st_mtime, reverse=True)
    if not bks:
        print(f"  ❌ No backups\n")
        return 1
    latest = bks[0]
    print(f"  🔍 Restoring: {latest.name}")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    pre = target.with_suffix(target.suffix + f".pre_rollback_{ts}")
    shutil.copy2(target, pre)
    shutil.copy2(latest, target)
    print(f"  ✅ Rolled back\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Market Entry Patcher v2 — Corrected",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 market_entry_patcher.py --dry-run\n"
            "  python3 market_entry_patcher.py\n"
            "  python3 market_entry_patcher.py --verify-only\n"
            "  python3 market_entry_patcher.py --rollback\n"
        ),
    )
    parser.add_argument("--target", default=DEFAULT_TARGET)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args(argv)
    target = Path(args.target).resolve()
    try:
        if args.rollback:
            return run_rollback(target)
        if args.verify_only:
            return run_verify(target)
        return run_patch(target, dry_run=args.dry_run)
    except KeyboardInterrupt:
        print("\n\n  ⏹️  Interrupted.\n")
        return 130
    except Exception as e:
        print(f"\n  💥 {type(e).__name__}: {e}\n")
        import traceback
        traceback.print_exc()
        return 99


if __name__ == "__main__":
    sys.exit(main())
