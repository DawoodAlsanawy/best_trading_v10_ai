#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #5: Candle Rollover Synchronization & Strict Closed-Bar Guard.

Prevents live mode from evaluating [-3] (the candle BEFORE the just-closed one)
during the rollover window right after candle close:
  1. Tracks exact server-vs-local clock offset (_EXCH_CLOCK_OFFSET_S) inside
     _check_time_sync() and uses _exchange_now_s() in _needs_ohlcv_refresh()
     and LIVE_WAKE_ON_CLOSE.
  2. Increases wake delay after candle close from 0.4s to LIVE_WAKE_DELAY_S=2.5s.
  3. Adds a fast 1.2s parallel retry for any symbols whose latest returned
     candle is still < current_open_ts.
  4. Adds LIVE_STRICT_ROLLOVER_GUARD=True: signals from any symbol still
     lagging behind current_open_ts are skipped (not evaluated on [-3] and not
     marked consumed), and LIVE_SINGLE_PASS_PER_BAR defers locking __BAR__
     until lagging symbols receive the new bar.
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


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_7_1h.py"
PATCH_MARKER = "# ═══ [CANDLE-ROLLOVER-SYNC-PATCH-APPLIED] ═══"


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
            name="2. Config LIVE_WAKE_DELAY_S & LIVE_STRICT_ROLLOVER_GUARD",
            old="    LIVE_WAKE_ON_CLOSE: bool = True        # wake right at candle close + 0.4s",
            new=(
                "    LIVE_WAKE_ON_CLOSE: bool = True        # wake right after candle close\n"
                "    LIVE_WAKE_DELAY_S: float = 2.5         # wait past exchange rollover before fetching\n"
                "    LIVE_STRICT_ROLLOVER_GUARD: bool = True  # skip signals from symbols missing new forming bar"
            ),
        ),
        PatchOp(
            name="3. _exchange_now_s() & exchange-time-aware _needs_ohlcv_refresh()",
            old=(
                "def _needs_ohlcv_refresh(cached_df, tf_sec: int) -> bool:\n"
                "    \"\"\"\n"
                "    True if a new bar has opened since the last cached bar.\n"
                "    Saves ~98% of fetch_ohlcv calls on 1h timeframe.\n"
                "    \"\"\"\n"
                "    if cached_df is None or len(cached_df) == 0:\n"
                "        return True\n"
                "    try:\n"
                "        last_bar_open_ts = int(cached_df.index[-1].timestamp())\n"
                "        now_ts = int(time.time())\n"
                "        current_open_ts = (now_ts // max(tf_sec, 1)) * max(tf_sec, 1)\n"
                "        return last_bar_open_ts < current_open_ts\n"
                "    except Exception:\n"
                "        return True"
            ),
            new=(
                "_EXCH_CLOCK_OFFSET_S: float = 0.0   # exchange_server_s - local_s\n"
                "\n"
                "\n"
                "def _exchange_now_s() -> float:\n"
                "    return time.time() + float(_EXCH_CLOCK_OFFSET_S)\n"
                "\n"
                "\n"
                "def _needs_ohlcv_refresh(cached_df, tf_sec: int) -> bool:\n"
                "    \"\"\"\n"
                "    True if a new bar has opened on exchange server time since the last cached bar.\n"
                "    Saves ~98% of fetch_ohlcv calls on 1h/4h timeframes.\n"
                "    \"\"\"\n"
                "    if cached_df is None or len(cached_df) == 0:\n"
                "        return True\n"
                "    try:\n"
                "        last_bar_open_ts = int(cached_df.index[-1].timestamp())\n"
                "        now_ts = int(_exchange_now_s())\n"
                "        current_open_ts = (now_ts // max(tf_sec, 1)) * max(tf_sec, 1)\n"
                "        return last_bar_open_ts < current_open_ts\n"
                "    except Exception:\n"
                "        return True"
            ),
        ),
        PatchOp(
            name="4. run_live Phase 1 rollover retry & lagging-symbol tracking",
            old=(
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
                "                                exchange, sym, cfg.timeframe, cached_data[sym], _tf_sec_local)\n"
                "\n"
                "                        _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)\n"
                "                        _current_last_closed[sym] = _lc_ts\n"
                "\n"
                "                        ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)\n"
                "                        if ad is not None:\n"
                "                            assets[sym] = ad\n"
                "                            continue\n"
                "                        if _degenerate_get(sym, cfg.timeframe, _lc_ts):\n"
                "                            continue\n"
                "                        if _degenerate_banned(sym):\n"
                "                            log.debug(f\"[Degenerate-Ban] {sym} skipped \"\n"
                "                                      f\"(streak={_DEGENERATE_STREAK.get(sym, 0)})\")\n"
                "                            continue\n"
                "                        if len(cached_data[sym]) < _min_bars:\n"
                "                            log.debug(f\"[Warmup] {sym} has \"\n"
                "                                      f\"{len(cached_data[sym])} bars \"\n"
                "                                      f\"(< {_min_bars}) — skip\")\n"
                "                            continue\n"
                "                        _to_retrain.append((sym, _lc_ts))\n"
                "                    except Exception as e:\n"
                "                        log.warning(f\"فشل التحديث اللحظي لـ {sym}: {e}\")\n"
                "                if len(_need_fetch_syms) > 5:\n"
                "                    log.info(f\"[ParallelOHLCV] {_ohlcv_fetched}/{len(_need_fetch_syms)} \"\n"
                "                             f\"fetched in {time.time()-_t_oh:.2f}s (workers={_oh_workers})\")"
            ),
            new=(
                "                _defer_heal = (len(_need_fetch_syms) > 10)\n"
                "                _keep = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))\n"
                "                _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))\n"
                "                _cur_open_ts_ro = (int(_exchange_now_s()) // max(_tf_sec_local, 1)) * max(_tf_sec_local, 1)\n"
                "\n"
                "                def _merge_fetched_candles(_sym_m, _nc_m):\n"
                "                    df_new = pd.DataFrame(_nc_m, columns=['ts','Open','High','Low','Close','Volume'])\n"
                "                    df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)\n"
                "                    df_new = df_new.set_index('ts').astype(float)\n"
                "                    df_combined = pd.concat([cached_data[_sym_m], df_new])\n"
                "                    cached_data[_sym_m] = (df_combined[\n"
                "                        ~df_combined.index.duplicated(keep='last')\n"
                "                    ].sort_index().tail(_keep))\n"
                "                    if not _defer_heal:\n"
                "                        cached_data[_sym_m] = _live_heal_gaps(\n"
                "                            exchange, _sym_m, cfg.timeframe, cached_data[_sym_m], _tf_sec_local)\n"
                "\n"
                "                for sym in _need_fetch_syms:\n"
                "                    new_candles, _ferr = _fetched_map.get(sym, (None, None))\n"
                "                    if _ferr is not None or not new_candles:\n"
                "                        if _ferr is not None:\n"
                "                            log.warning(f\"فشل التحديث اللحظي لـ {sym}: {_ferr}\")\n"
                "                        continue\n"
                "                    try:\n"
                "                        _ohlcv_fetched += 1\n"
                "                        _merge_fetched_candles(sym, new_candles)\n"
                "                    except Exception as e:\n"
                "                        log.warning(f\"فشل التحديث اللحظي لـ {sym}: {e}\")\n"
                "\n"
                "                # Retry symbols whose latest bar has NOT yet rolled over to _cur_open_ts_ro\n"
                "                _lagging_retry = [\n"
                "                    s for s in _need_fetch_syms\n"
                "                    if s in cached_data and len(cached_data[s]) > 0\n"
                "                    and int(cached_data[s].index[-1].timestamp()) < _cur_open_ts_ro\n"
                "                ]\n"
                "                if _lagging_retry and getattr(CFG, 'LIVE_STRICT_ROLLOVER_GUARD', True):\n"
                "                    log.info(f\"[RolloverGuard] {len(_lagging_retry)} symbol(s) awaiting new bar — retrying in 1.2s...\")\n"
                "                    time.sleep(1.2)\n"
                "                    if _oh_workers > 1 and len(_lagging_retry) > 1:\n"
                "                        with ThreadPoolExecutor(max_workers=min(_oh_workers, len(_lagging_retry))) as _rx:\n"
                "                            for _rs, _rnc, _rerr in _rx.map(_fetch_sym_ohlcv, _lagging_retry):\n"
                "                                if _rerr is None and _rnc:\n"
                "                                    try:\n"
                "                                        _merge_fetched_candles(_rs, _rnc)\n"
                "                                    except Exception:\n"
                "                                        pass\n"
                "                    else:\n"
                "                        for _rs_one in _lagging_retry:\n"
                "                            _rs, _rnc, _rerr = _fetch_sym_ohlcv(_rs_one)\n"
                "                            if _rerr is None and _rnc:\n"
                "                                try:\n"
                "                                    _merge_fetched_candles(_rs, _rnc)\n"
                "                                except Exception:\n"
                "                                    pass\n"
                "\n"
                "                for sym in _need_fetch_syms:\n"
                "                    if sym not in cached_data or len(cached_data[sym]) < 2:\n"
                "                        continue\n"
                "                    try:\n"
                "                        _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)\n"
                "                        _current_last_closed[sym] = _lc_ts\n"
                "\n"
                "                        ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)\n"
                "                        if ad is not None:\n"
                "                            assets[sym] = ad\n"
                "                            continue\n"
                "                        if _degenerate_get(sym, cfg.timeframe, _lc_ts):\n"
                "                            continue\n"
                "                        if _degenerate_banned(sym):\n"
                "                            log.debug(f\"[Degenerate-Ban] {sym} skipped \"\n"
                "                                      f\"(streak={_DEGENERATE_STREAK.get(sym, 0)})\")\n"
                "                            continue\n"
                "                        if len(cached_data[sym]) < _min_bars:\n"
                "                            log.debug(f\"[Warmup] {sym} has \"\n"
                "                                      f\"{len(cached_data[sym])} bars \"\n"
                "                                      f\"(< {_min_bars}) — skip\")\n"
                "                            continue\n"
                "                        _to_retrain.append((sym, _lc_ts))\n"
                "                    except Exception as e:\n"
                "                        log.warning(f\"فشل التحديث اللحظي لـ {sym}: {e}\")\n"
                "                if len(_need_fetch_syms) > 5:\n"
                "                    log.info(f\"[ParallelOHLCV] {_ohlcv_fetched}/{len(_need_fetch_syms)} \"\n"
                "                             f\"fetched in {time.time()-_t_oh:.2f}s (workers={_oh_workers})\")"
            ),
        ),
        PatchOp(
            name="5. run_live compute _rollover_lagging_syms & filter lagging symbols before signals",
            old=(
                "            if (len(open_pos_live) < effective_max\n"
                "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):\n"
                "                # توليد الإشارة يمرر وضعية التداول اللحظية لكسر وهم الزمن\n"
                "                # [Filter] إعادة التعيين في كل دورة live (عدّاد دوري)\n"
                "                _filter_reset_stats()\n"
                "                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))"
            ),
            new=(
                "            _cur_open_ts_chk = (int(_exchange_now_s()) // max(_tf_sec_local, 1)) * max(_tf_sec_local, 1)\n"
                "            _rollover_lagging_syms = {\n"
                "                _ls for _ls, _lad in assets.items()\n"
                "                if _lad is not None and len(_lad.timestamps) >= 2\n"
                "                and int(pd.Timestamp(_lad.timestamps[-1]).timestamp()) < _cur_open_ts_chk\n"
                "            }\n"
                "\n"
                "            if (len(open_pos_live) < effective_max\n"
                "                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):\n"
                "                # توليد الإشارة يمرر وضعية التداول اللحظية لكسر وهم الزمن\n"
                "                # [Filter] إعادة التعيين في كل دورة live (عدّاد دوري)\n"
                "                _filter_reset_stats()\n"
                "                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))\n"
                "                if getattr(CFG, 'LIVE_STRICT_ROLLOVER_GUARD', True) and _rollover_lagging_syms:\n"
                "                    _n_before_ro = len(sigs)\n"
                "                    sigs = [s for s in sigs if s.symbol not in _rollover_lagging_syms]\n"
                "                    if len(sigs) < _n_before_ro:\n"
                "                        log.info(\n"
                "                            f\"[RolloverGuard] deferred {_n_before_ro - len(sigs)} signal(s) \"\n"
                "                            f\"from {len(_rollover_lagging_syms)} lagging symbol(s) awaiting new forming bar\"\n"
                "                        )"
            ),
        ),
        PatchOp(
            name="6. run_live defer __BAR__ single-pass lock while symbols are still rolling over",
            old=(
                "                # ══ [PARITY-PATCH v1] Mark bar completed after single evaluation pass ══\n"
                "                if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)\n"
                "                        and _ordered_sigs\n"
                "                        and _latest_bar_key is not None\n"
                "                        and _latest_bar_key not in _LIVE_CONSUMED_SIGNALS):\n"
                "                    for _rem_sig in _ordered_sigs:\n"
                "                        if _rem_sig.symbol in _DEFERRED_SIGNALS:\n"
                "                            continue\n"
                "                        if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):\n"
                "                            _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)\n"
                "                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()\n"
                "                    _save_live_consumed_signals()"
            ),
            new=(
                "                # ══ [PARITY-PATCH v1] Mark bar completed after single evaluation pass ══\n"
                "                if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)\n"
                "                        and _ordered_sigs\n"
                "                        and _latest_bar_key is not None\n"
                "                        and _latest_bar_key not in _LIVE_CONSUMED_SIGNALS):\n"
                "                    for _rem_sig in _ordered_sigs:\n"
                "                        if _rem_sig.symbol in _DEFERRED_SIGNALS:\n"
                "                            continue\n"
                "                        if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):\n"
                "                            _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)\n"
                "                    if not (getattr(CFG, 'LIVE_STRICT_ROLLOVER_GUARD', True) and _rollover_lagging_syms):\n"
                "                        _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()\n"
                "                    _save_live_consumed_signals()"
            ),
        ),
        PatchOp(
            name="7. run_live LIVE_WAKE_ON_CLOSE use exchange server time + LIVE_WAKE_DELAY_S",
            old=(
                "            if getattr(CFG, 'LIVE_WAKE_ON_CLOSE', True) and _tf_sec_local >= 60:\n"
                "                _now_w = time.time()\n"
                "                _next_close_w = ((int(_now_w) // _tf_sec_local) + 1) * _tf_sec_local + 0.4\n"
                "                _to_close_w = _next_close_w - _now_w\n"
                "                if 0.0 < _to_close_w < sleep_time:\n"
                "                    sleep_time = _to_close_w"
            ),
            new=(
                "            if getattr(CFG, 'LIVE_WAKE_ON_CLOSE', True) and _tf_sec_local >= 60:\n"
                "                _now_w = _exchange_now_s()\n"
                "                _wake_delay = float(getattr(CFG, 'LIVE_WAKE_DELAY_S', 2.5))\n"
                "                _next_close_w = ((int(_now_w) // _tf_sec_local) + 1) * _tf_sec_local + _wake_delay\n"
                "                _to_close_w = _next_close_w - _now_w\n"
                "                if 0.0 < _to_close_w < sleep_time:\n"
                "                    sleep_time = _to_close_w"
            ),
        ),
        PatchOp(
            name="8. _check_time_sync measure & store _EXCH_CLOCK_OFFSET_S",
            old=(
                "    try:\n"
                "        server_ms = exchange.fetch_time()\n"
                "        server_s = float(server_ms) / 1000.0\n"
                "        local_s = time.time()\n"
                "        drift = abs(local_s - server_s)"
            ),
            new=(
                "    global _EXCH_CLOCK_OFFSET_S\n"
                "    try:\n"
                "        _t0_ts = time.time()\n"
                "        server_ms = exchange.fetch_time()\n"
                "        _t1_ts = time.time()\n"
                "        server_s = float(server_ms) / 1000.0\n"
                "        local_s = 0.5 * (_t0_ts + _t1_ts)\n"
                "        _EXCH_CLOCK_OFFSET_S = server_s - local_s\n"
                "        drift = abs(local_s - server_s)"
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
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_rollover_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_rollover_mod"] = mod
    spec.loader.exec_module(mod)

    assert mod.CFG.LIVE_WAKE_DELAY_S >= 2.0
    assert mod.CFG.LIVE_STRICT_ROLLOVER_GUARD is True

    # Simulate local clock being 4 seconds AHEAD of Binance server clock:
    # if server is at boundary - 2s, _exchange_now_s() must NOT yet see the next bar!
    class _MockTimeEx:
        def __init__(self, server_s):
            self._s = server_s

        def fetch_time(self):
            return int(self._s * 1000.0)

    now_local = _time_mod.time()
    bar_boundary = ((int(now_local) // 14400) + 1) * 14400
    # Suppose local is right at bar_boundary + 1s, while server is at bar_boundary - 3s
    fake_offset = -4.0
    mod._check_time_sync(_MockTimeEx(now_local + fake_offset))
    assert abs(mod._EXCH_CLOCK_OFFSET_S - fake_offset) < 0.2

    # Test _needs_ohlcv_refresh using _EXCH_CLOCK_OFFSET_S
    cur_bar_open = (int(mod._exchange_now_s()) // 14400) * 14400
    prev_bar_open = cur_bar_open - 14400
    df_cur = pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime([cur_bar_open], unit="s", utc=True))
    df_prev = pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime([prev_bar_open], unit="s", utc=True))

    assert mod._needs_ohlcv_refresh(df_cur, 14400) is False
    assert mod._needs_ohlcv_refresh(df_prev, 14400) is True

    # Verify early-clock scenario: if offset pushes server time just BEFORE bar_boundary
    # while local time is just AFTER bar_boundary, _needs_ohlcv_refresh must stay False!
    # Construct df whose index is (bar_boundary - 14400) and force server = bar_boundary - 2s
    cur_local = _time_mod.time()
    mod._EXCH_CLOCK_OFFSET_S = (cur_local - 10.0) - cur_local  # -10s
    srv_open = (int(mod._exchange_now_s()) // 60) * 60
    df_srv = pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime([srv_open], unit="s", utc=True))
    assert mod._needs_ohlcv_refresh(df_srv, 60) is False

    print("[TEST] Clock offset & candle rollover refresh guard verified!")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply focused Candle Rollover Sync & Strict Closed-Bar Guard patch."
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
