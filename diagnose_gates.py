#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
═══════════════════════════════════════════════════════════════════════════════
  diagnose_gates.py — v2 (spawn/importlib workaround)
═══════════════════════════════════════════════════════════════════════════════
  يحل مشكلة ModuleNotFoundError: No module named 'bot' عبر تعطيل
  ProcessPoolExecutor (spawn) وتحويله إلى المعالجة التسلسلية.

  Gates المُقاسة:
    • corr_matrix (nan? عدد الأزواج فوق العتبة? التوزيع?)
    • fill rate (كم إشارة امتلأت)
    • عدد الإشارات الداخلة vs الصفقات المفتوحة
    • توزيع الرفض من LevCap
═══════════════════════════════════════════════════════════════════════════════
"""
import sys
import traceback
import importlib.util
from pathlib import Path
import numpy as np

BOT_FILE = "trading_published_pro_1h_fixed_LV_v5.py"


def load_bot_module(path):
    if not Path(path).exists():
        print(f"\n[DIAG] ❌ BOT FILE NOT FOUND: {path}")
        print(f"[DIAG] CWD = {Path.cwd()}")
        for f in Path.cwd().glob("trading_published_pro*.py"):
            print(f"[DIAG]   found: {f.name}")
        return None
    spec = importlib.util.spec_from_file_location("bot", path)
    if spec is None or spec.loader is None:
        return None
    bot = importlib.util.module_from_spec(spec)
    sys.modules["bot"] = bot
    try:
        spec.loader.exec_module(bot)
    except Exception as e:
        print(f"[DIAG] ❌ exec_module failed: {type(e).__name__}: {e}")
        traceback.print_exc()
        return None
    return bot


def main():
    print("\n" + "═" * 78)
    print("  GATE DIAGNOSTIC v2 — spawn/importlib workaround")
    print("═" * 78)

    bot = load_bot_module(BOT_FILE)
    if bot is None:
        return 1

    print(f"[DIAG] ✓ Loaded: {BOT_FILE}")
    print(f"[DIAG] Args   : {' '.join(sys.argv[1:]) or '(none)'}")

    # ═════════════════════════════════════════════════════════════════
    # CRITICAL FIX: Force serial to avoid spawn/importlib incompatibility
    # ═════════════════════════════════════════════════════════════════
    _orig_run_backtest = bot.run_backtest

    def _diag_run_backtest(cfg):
        # Override BEFORE ProcessPoolExecutor is called
        print(f"\n[DIAG] ⚠️  PARALLEL_PROCESSING forced to False (spawn workaround)")
        print(f"[DIAG]     This avoids ModuleNotFoundError in workers.")
        print(f"[DIAG]     Serial processing may be 3-5x slower but behavior identical.")
        cfg.PARALLEL_PROCESSING = False
        return _orig_run_backtest(cfg)

    bot.run_backtest = _diag_run_backtest

    # ═════════════════════════════════════════════════════════════════
    # 1. Wrap precompute_correlations
    # ═════════════════════════════════════════════════════════════════
    _orig_corr = bot.precompute_correlations

    def _diag_corr(assets):
        try:
            result = _orig_corr(assets)
        except Exception as e:
            print(f"\n[DIAG-CORR] ❌ raised: {e}")
            raise

        print(f"\n[DIAG-CORR] assets_loaded={len(assets)}  "
              f"pairs_in_matrix={len(result)}")

        if len(assets) == 0:
            print(f"[DIAG-CORR] ❌ assets is EMPTY — this means parallel/serial "
                  f"processing failed before corr computation")
            return result

        if not result:
            print(f"[DIAG-CORR] ❌ corr_matrix EMPTY")
            return result

        vals = [v for v in result.values() if isinstance(v, (int, float))]
        if not vals:
            print(f"[DIAG-CORR] ❌ no numeric values")
            return result

        vals_a = np.asarray(vals, dtype=float)
        finite_mask = np.isfinite(vals_a)
        n_total = vals_a.size
        n_finite = int(finite_mask.sum())
        n_nan = n_total - n_finite

        print(f"[DIAG-CORR] pairs={n_total}  finite={n_finite}  "
              f"nan/inf={n_nan} ({100*n_nan/max(n_total,1):.1f}%)")

        if n_finite == 0:
            print(f"[DIAG-CORR] ❌ ALL values are nan/inf → filter is a NO-OP")
            return result

        v = vals_a[finite_mask]
        zero_cnt = int((np.abs(v) < 1e-9).sum())
        half_cnt = int((np.abs(v - 0.5) < 1e-9).sum())

        print(f"[DIAG-CORR] zeros={zero_cnt} ({100*zero_cnt/n_finite:.1f}%)  "
              f"default_0.5={half_cnt} ({100*half_cnt/n_finite:.1f}%)")
        print(f"[DIAG-CORR] min={float(v.min()):+.4f}  "
              f"max={float(v.max()):+.4f}  "
              f"median={float(np.median(v)):+.4f}")

        print(f"[DIAG-CORR] distribution of |ρ|:")
        for thr in (0.30, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95):
            cnt = int((np.abs(v) > thr).sum())
            print(f"[DIAG-CORR]   |ρ| > {thr:.2f} : {cnt:>6}  "
                  f"({100*cnt/max(n_finite,1):5.1f}%)")

        try:
            cur_thr = float(getattr(bot.CFG, "CORRELATION_THRESHOLD", 0.70))
            above = int((np.abs(v) > cur_thr).sum())
            print(f"[DIAG-CORR] current threshold = {cur_thr:.3f}  "
                  f"pairs above = {above}")
            if above == 0:
                print(f"[DIAG-CORR] ⚠️  ZERO pairs above threshold")
            elif above == n_finite:
                print(f"[DIAG-CORR] ⚠️  ALL pairs above threshold "
                      f"(filter would reject everything)")
        except Exception:
            pass

        return result

    bot.precompute_correlations = _diag_corr

    # ═════════════════════════════════════════════════════════════════
    # 2. Wrap precompute_entry_fills
    # ═════════════════════════════════════════════════════════════════
    _orig_fills = bot.precompute_entry_fills

    def _diag_fills(*args, **kwargs):
        try:
            result = _orig_fills(*args, **kwargs)
        except Exception as e:
            print(f"\n[DIAG-FILL] ❌ raised: {e}")
            raise
        total = len(result)
        filled = sum(1 for v in result.values() if v is not None)
        pct = 100.0 * filled / total if total > 0 else 0.0
        print(f"\n[DIAG-FILL] signals={total}  filled={filled} ({pct:.1f}%)  "
              f"no_fill={total - filled}")
        if total == 0:
            print(f"[DIAG-FILL] ❌ no signals reached this stage")
        elif pct < 50.0:
            print(f"[DIAG-FILL] ⚠️  LOW FILL RATE — likely the main bottleneck")
        return result

    bot.precompute_entry_fills = _diag_fills

    # ═════════════════════════════════════════════════════════════════
    # 3. Wrap compute_adaptive_leverage
    # ═════════════════════════════════════════════════════════════════
    _lev_stats = {"calls": 0, "below_min": 0, "min": 999, "max": 0}
    _orig_lev = bot.compute_adaptive_leverage

    def _diag_lev(*args, **kwargs):
        try:
            result = _orig_lev(*args, **kwargs)
        except Exception as e:
            print(f"\n[DIAG-LEV] ❌ raised: {e}")
            raise
        _lev_stats["calls"] += 1
        try:
            min_lev = int(getattr(bot.CFG, "LEVERAGE_MIN", 5))
            if result < min_lev:
                _lev_stats["below_min"] += 1
            _lev_stats["min"] = min(_lev_stats["min"], int(result))
            _lev_stats["max"] = max(_lev_stats["max"], int(result))
        except Exception:
            pass
        return result

    bot.compute_adaptive_leverage = _diag_lev

    # ═════════════════════════════════════════════════════════════════
    # 4. Wrap simulate_portfolio
    # ═════════════════════════════════════════════════════════════════
    _orig_sim = bot.simulate_portfolio

    def _diag_sim(signals, assets, corr_matrix, mode="backtest"):
        n_sigs = len(signals)
        print(f"\n[DIAG-SIM] signals_in={n_sigs}  "
              f"assets={len(assets)}  corr_pairs={len(corr_matrix)}")
        try:
            trades, equity = _orig_sim(signals, assets, corr_matrix, mode)
        except Exception as e:
            print(f"[DIAG-SIM] ❌ raised: {e}")
            raise

        n_trades = len(trades)
        n_dropped = n_sigs - n_trades
        pct = 100.0 * n_dropped / n_sigs if n_sigs > 0 else 0.0
        print(f"\n[DIAG-SIM] signals={n_sigs}  trades={n_trades}  "
              f"dropped={n_dropped} ({pct:.1f}%)")

        if n_sigs == 0:
            print(f"[DIAG-SIM] ⚠️  ZERO signals — build_signals is bottleneck")
        elif n_trades == n_sigs:
            print(f"[DIAG-SIM] ⚠️  100% conversion — gates never trigger")
        elif pct < 5.0:
            print(f"[DIAG-SIM] ⚠️  only {pct:.1f}% dropped")
        return trades, equity

    bot.simulate_portfolio = _diag_sim

    # ═════════════════════════════════════════════════════════════════
    # RUN
    # ═════════════════════════════════════════════════════════════════
    print(f"\n[DIAG] ─── Running bot.main() ───")
    try:
        bot.main()
    except SystemExit:
        pass
    except Exception as e:
        print(f"\n[DIAG] ❌ Bot raised: {type(e).__name__}: {e}")
        traceback.print_exc()

    # ═════════════════════════════════════════════════════════════════
    # SUMMARY
    # ═════════════════════════════════════════════════════════════════
    print("\n" + "═" * 78)
    print("  DIAGNOSTIC SUMMARY")
    print("═" * 78)
    print(f"  LevCap calls        : {_lev_stats['calls']}")
    print(f"  Below LEVERAGE_MIN  : {_lev_stats['below_min']}")
    if _lev_stats["calls"] > 0:
        print(f"  Min/Max leverage    : {_lev_stats['min']}x / {_lev_stats['max']}x")
    print("═" * 78 + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
