#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_gap_heal_fix.py
─────────────────────
Ensures missing OHLCV gaps are always fetched, inserted chronologically,
re-validated, and persisted BEFORE passing data to process_asset — in both
_load_cached (backtest/startup) and _live_heal_gaps (live cycles).
"""

import argparse
import os
import py_compile
import shutil
import sys
import time
from typing import List, Tuple

PATCH_MARKER = "# ═══ [GAP-HEAL-STRICT-APPLIED] ═══"


def _apply_patch_step(
    src: str,
    name: str,
    old: str,
    new: str,
    expected_count: int = 1,
) -> Tuple[str, str]:
    if new in src and old not in src:
        return src, f"SKIP (already applied): {name}"
    cnt = src.count(old)
    if cnt != expected_count:
        raise RuntimeError(
            f"[ABORT] Anchor mismatch for '{name}': "
            f"expected {expected_count} occurrence(s), found {cnt}."
        )
    return src.replace(old, new, expected_count), f"OK: {name}"


def build_patches() -> List[Tuple[str, str, str, int]]:
    return [
        (
            "Add GAP-HEAL header marker",
            "# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            f"{PATCH_MARKER}\n# ═══ [PHASE3-SLICER-V1-APPLIED] ═══",
            1,
        ),
        # 1. Re-validate df in _load_cached right after merging df_gap
        (
            "_load_cached re-validate after gap merge",
            "                try:\n"
            "                    df.to_parquet(fp)\n"
            "                    _CACHE_HEALTH['files_saved'] += 1\n"
            "                except Exception as e:\n"
            "                    log.debug(f\"[Cache-Health] {symbol} save failed: {e}\")\n"
            "            else:\n"
            "                # Every candidate gap returned nothing → mark all dead",
            "                df, _, _ = _validate_cache_local(\n"
            "                    df, symbol, timeframe, _tf_sec, since_ts=since_full_dt\n"
            "                )\n"
            "                if df is None or len(df) < min_rows:\n"
            "                    return None\n"
            "                try:\n"
            "                    df.to_parquet(fp)\n"
            "                    _CACHE_HEALTH['files_saved'] += 1\n"
            "                except Exception as e:\n"
            "                    log.debug(f\"[Cache-Health] {symbol} save failed: {e}\")\n"
            "            else:\n"
            "                # Every candidate gap returned nothing → mark all dead",
            1,
        ),
        # 2. Upgrade _live_heal_gaps to heal all gaps in lookback & validate
        (
            "_live_heal_gaps multi-gap heal + local validate",
            "def _live_heal_gaps(exchange, sym: str, tf: str, df, tf_sec: int):\n"
            "    if (not _cfg2(\"LIVE_GAP_HEAL_ENABLED\", True) or df is None or len(df) < 3):\n"
            "        return df\n"
            "    if _GAP_BUDGET[\"n\"] >= int(_cfg2(\"LIVE_GAP_HEAL_PER_CYCLE\", 5)):\n"
            "        return df\n"
            "    g = _find_first_gap(df, tf_sec, int(_cfg2(\"LIVE_GAP_LOOKBACK_BARS\", 600)))\n"
            "    if g is None:\n"
            "        return df\n"
            "    key = (sym, int(g))\n"
            "    if key in _GAP_ATTEMPTED:\n"
            "        return df                       # dead gap: tried once, never again\n"
            "    if len(_GAP_ATTEMPTED) > 5000:\n"
            "        _GAP_ATTEMPTED.clear()\n"
            "    _GAP_ATTEMPTED.add(key)\n"
            "    _GAP_BUDGET[\"n\"] += 1\n"
            "    try:\n"
            "        now = time.time()\n"
            "        limit = int(min(1000, max(5, int((now - g) // max(int(tf_sec), 1)) + 2)))\n"
            "        _rate_record(2.0 if limit < 500 else 5.0)\n"
            "        raw = exchange.fetch_ohlcv(sym, tf, int(g * 1000), limit)\n"
            "        if not raw:\n"
            "            return df\n"
            "        dn = pd.DataFrame(raw, columns=_OHLCV_COLS)\n"
            "        dn[\"ts\"] = pd.to_datetime(dn[\"ts\"], unit=\"ms\", utc=True)\n"
            "        dn = dn.set_index(\"ts\").astype(float)\n"
            "        before = len(df)\n"
            "        keep = int(_cfg2(\"LIVE_TAIL_BARS\", 8000))\n"
            "        m = pd.concat([df, dn])\n"
            "        m = m[~m.index.duplicated(keep=\"last\")].sort_index().tail(keep)\n"
            "        log.warning(f\"[GapHeal] {sym}: gap after \"\n"
            "                    f\"{pd.Timestamp(g, unit='s', tz='UTC')} -> \"\n"
            "                    f\"{len(m) - before:+d} bars\")\n"
            "        return m\n"
            "    except Exception as e:\n"
            "        log.debug(f\"[GapHeal] {sym} failed: {e}\")\n"
            "        return df",
            "def _live_heal_gaps(exchange, sym: str, tf: str, df, tf_sec: int):\n"
            "    if (not _cfg2(\"LIVE_GAP_HEAL_ENABLED\", True) or df is None or len(df) < 3):\n"
            "        return df\n"
            "    lookback = int(_cfg2(\"LIVE_GAP_LOOKBACK_BARS\", 600))\n"
            "    keep = int(_cfg2(\"LIVE_TAIL_BARS\", 8000))\n"
            "    healed_any = False\n"
            "    for _ in range(5):\n"
            "        if _GAP_BUDGET[\"n\"] >= int(_cfg2(\"LIVE_GAP_HEAL_PER_CYCLE\", 5)):\n"
            "            break\n"
            "        g = _find_first_gap(df, tf_sec, lookback)\n"
            "        if g is None:\n"
            "            break\n"
            "        key = (sym, int(g))\n"
            "        if key in _GAP_ATTEMPTED:\n"
            "            break\n"
            "        if len(_GAP_ATTEMPTED) > 5000:\n"
            "            _GAP_ATTEMPTED.clear()\n"
            "        _GAP_ATTEMPTED.add(key)\n"
            "        _GAP_BUDGET[\"n\"] += 1\n"
            "        try:\n"
            "            now = time.time()\n"
            "            limit = int(min(1000, max(5, int((now - g) // max(int(tf_sec), 1)) + 2)))\n"
            "            _rate_record(2.0 if limit < 500 else 5.0)\n"
            "            raw = exchange.fetch_ohlcv(sym, tf, int(g * 1000), limit)\n"
            "            if not raw:\n"
            "                break\n"
            "            dn = pd.DataFrame(raw, columns=_OHLCV_COLS)\n"
            "            dn[\"ts\"] = pd.to_datetime(dn[\"ts\"], unit=\"ms\", utc=True)\n"
            "            dn = dn.set_index(\"ts\").astype(float)\n"
            "            before = len(df)\n"
            "            m = pd.concat([df, dn])\n"
            "            m = m[~m.index.duplicated(keep=\"last\")].sort_index().tail(keep)\n"
            "            df = m\n"
            "            healed_any = True\n"
            "            log.info(f\"[GapHeal] {sym}: imported missing data after \"\n"
            "                     f\"{pd.Timestamp(g, unit='s', tz='UTC')} -> \"\n"
            "                     f\"{len(m) - before:+d} bars\")\n"
            "        except Exception as e:\n"
            "            log.debug(f\"[GapHeal] {sym} failed: {e}\")\n"
            "            break\n"
            "    if healed_any:\n"
            "        df_chk, _, _ = _validate_cache_local(df, sym, tf, tf_sec)\n"
            "        if df_chk is not None and len(df_chk) >= 3:\n"
            "            df = df_chk.tail(keep)\n"
            "    return df",
            1,
        ),
        # 3. Always run _live_heal_gaps in run_live before process_asset (0ms when no gap exists)
        (
            "run_live always check & heal gaps before process_asset",
            "                _defer_heal = (len(_need_fetch_syms) > 10)\n"
            "                _keep = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))\n"
            "                _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))\n"
            "                for sym in _need_fetch_syms:\n"
            "                    new_candles, _ferr = _fetched_map.get(sym, (None, None))\n"
            "                    if _ferr is not None or not new_candles:\n"
            "                        if _ferr is not None:\n"
            "                            log.warning(f\"فشل التحديث اللحظي لـ {sym}: {_ferr}\")\n"
            "                        continue\n"
            "                    try:\n"
            "                        _ohlcv_fetched += 1\n"
            "                        df_new = pd.DataFrame(new_candles, columns=['ts','Open','High','Low','Close','Volume'])\n"
            "                        df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)\n"
            "                        df_new = df_new.set_index('ts').astype(float)\n"
            "                        df_combined = pd.concat([cached_data[sym], df_new])\n"
            "                        cached_data[sym] = (df_combined[\n"
            "                            ~df_combined.index.duplicated(keep='last')\n"
            "                        ].sort_index().tail(_keep))\n"
            "                        if not _defer_heal:\n"
            "                            cached_data[sym] = _live_heal_gaps(\n"
            "                                exchange, sym, cfg.timeframe, cached_data[sym], _tf_sec_local)",
            "                _keep = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))\n"
            "                _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))\n"
            "                for sym in _need_fetch_syms:\n"
            "                    new_candles, _ferr = _fetched_map.get(sym, (None, None))\n"
            "                    if _ferr is not None or not new_candles:\n"
            "                        if _ferr is not None:\n"
            "                            log.warning(f\"فشل التحديث اللحظي لـ {sym}: {_ferr}\")\n"
            "                        continue\n"
            "                    try:\n"
            "                        _ohlcv_fetched += 1\n"
            "                        df_new = pd.DataFrame(new_candles, columns=['ts','Open','High','Low','Close','Volume'])\n"
            "                        df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)\n"
            "                        df_new = df_new.set_index('ts').astype(float)\n"
            "                        df_combined = pd.concat([cached_data[sym], df_new])\n"
            "                        cached_data[sym] = (df_combined[\n"
            "                            ~df_combined.index.duplicated(keep='last')\n"
            "                        ].sort_index().tail(_keep))\n"
            "                        cached_data[sym] = _live_heal_gaps(\n"
            "                            exchange, sym, cfg.timeframe, cached_data[sym], _tf_sec_local)",
            1,
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Fix OHLCV gap healing in QTT v6.1.")
    parser.add_argument("--file", default="trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_2_1h.py")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    target = os.path.abspath(args.file)
    if not os.path.exists(target):
        print(f"[ERROR] File not found: {target}", file=sys.stderr)
        return 1

    with open(target, "r", encoding="utf-8") as f:
        original_src = f.read()

    patched_src = original_src
    for name, old, new, count in build_patches():
        patched_src, msg = _apply_patch_step(patched_src, name, old, new, count)
        print(" ", msg)

    if args.dry_run:
        print("\n[DRY-RUN] Validation succeeded.")
        return 0
    if patched_src == original_src:
        print("\n[INFO] Already up to date.")
        return 0

    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target}.{ts}.bak"
    shutil.copy2(target, backup_path)
    print(f"\n[BACKUP] Saved to {backup_path}")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(patched_src)
        py_compile.compile(target, doraise=True)
        print(f"[SUCCESS] Patched and syntax-verified: {target}")
        return 0
    except Exception as exc:
        print(f"[ERROR] Verification failed ({exc}). Restoring backup...", file=sys.stderr)
        shutil.copy2(backup_path, target)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
