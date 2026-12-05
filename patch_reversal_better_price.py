#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_reversal_better_price.py
------------------------------
Applies Confirmed Sub-bar Reversal Entry at a Better Price (Taker)
on top of a file patched with PARITY-PATCH-V1:
  trading_published_pro_1h_fixed_LV_v4_Emarketable.py
"""

import argparse
import ast
import os
import shutil
import sys
from datetime import datetime

TARGET_DEFAULT = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_1.py"
REQ_MARKER = "# ═══ [PARITY-PATCH-V1-APPLIED] ═══"
MARKER = "# ═══ [REV-BETTER-PRICE-V1-APPLIED] ═══"


def replace_once(src: str, old: str, new: str, name: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Anchor '{name}' expected 1 match, found {count}."
        )
    return src.replace(old, new, 1)


def replace_between(src: str, start_anchor: str, end_anchor: str,
                    new_block: str, name: str) -> str:
    s_count = src.count(start_anchor)
    e_count = src.count(end_anchor)
    if s_count != 1 or e_count != 1:
        raise RuntimeError(
            f"[PATCH ABORT] Range '{name}' anchors non-unique "
            f"(start={s_count}, end={e_count})."
        )
    i0 = src.index(start_anchor)
    i1 = src.index(end_anchor)
    if i1 <= i0:
        raise RuntimeError(f"[PATCH ABORT] Range '{name}' end before start.")
    return src[:i0] + new_block + src[i1:]


def apply_rev_patch(src: str) -> str:
    if MARKER in src:
        raise RuntimeError("Target already has REV-BETTER-PRICE-V1 applied.")
    if REQ_MARKER not in src:
        raise RuntimeError(
            "Expected PARITY-PATCH-V1-APPLIED in target file first."
        )

    # ── 0. Top marker ──
    src = replace_once(
        src,
        REQ_MARKER,
        f"{MARKER}\n{REQ_MARKER}",
        "top_marker",
    )

    # ── 1. Config fields ──
    src = replace_once(
        src,
        "    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage\n\nCFG = Config()",
        """    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage
    # ══ [REV-BETTER-PRICE v1] Confirmed Dip + Better-Price Taker Entry ══
    REV_DIP_SIGMA: float = 1.0              # Target dip beyond signal close in sigma_bar units
    REV_DIP_MIN_ATR_MULT: float = 0.25      # Floor: at least 0.25 * ATR dip
    REV_REQUIRE_BETTER_PRICE: bool = True   # Confirm close must beat original signal close
    REV_BETTER_PRICE_BUFFER_BPS: float = 5.0  # Minimum improvement over signal close (bps)

CFG = Config()""",
        "config_fields",
    )

    # ── 2. _compute_entry_target: real dip target when REVERSAL_CONFIRM_ENABLED ──
    src = replace_once(
        src,
        """    # Direction: patience convention — away from market reference
    if side == 'buy':
        return float(_base - _off)
    return float(_base + _off)""",
        """    # ══ [REV-BETTER-PRICE v1] Deeper target for confirmed sub-bar reversal ══
    if getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False):
        _dip_sig = float(getattr(CFG, 'REV_DIP_SIGMA', 1.0) or 0.0)
        _dip_atr_m = float(getattr(CFG, 'REV_DIP_MIN_ATR_MULT', 0.25) or 0.0)
        _atr_here = 0.0
        try:
            _ci_r = int(getattr(sig, 'close_idx', -1))
            if ad is not None and 0 <= _ci_r < len(ad.atr14):
                _atr_here = float(ad.atr14[_ci_r])
        except Exception:
            _atr_here = float(getattr(sig, 'atr', 0.0) or 0.0)
        _rev_dip = max(_dip_sig * _sigma * _base, _dip_atr_m * _atr_here)
        if _rev_dip > _off:
            _off = _rev_dip

    # Direction: patience convention — away from market reference
    if side == 'buy':
        return float(_base - _off)
    return float(_base + _off)""",
        "compute_entry_target_dip",
    )

    # ── 3. _check_reversal_fill_subbars: Better-Price Gate ──
    old_bounce_modes = """    confirm_k = -1

    if mode == "close_back":
        for k in range(b0, b1):
            c = sc_flat[k]
            if not np.isfinite(c):
                continue
            if action == "BUY" and c > target0:
                confirm_k = k; break
            if action == "SELL" and c < target0:
                confirm_k = k; break

    elif mode == "two_bar":
        for k in range(b0, b1 - 1):
            c1, c2 = sc_flat[k], sc_flat[k + 1]
            if not (np.isfinite(c1) and np.isfinite(c2)):
                continue
            if action == "BUY" and c1 > target0 and c2 > target0:
                confirm_k = k + 1; break
            if action == "SELL" and c1 < target0 and c2 < target0:
                confirm_k = k + 1; break

    elif mode == "sigma_bounce":
        fi = int(sig.feat_idx)
        sigma_bar = 0.01
        if 0 <= fi < len(ad.E_therm):
            _s = float(ad.E_therm[fi])
            if np.isfinite(_s) and _s > 1e-9:
                sigma_bar = _s
        thr = (float(getattr(cfg, 'REVERSAL_CONFIRM_KAPPA', 0.20))
               * sigma_bar * float(target0))
        for k in range(b0, b1):
            c = sc_flat[k]
            if not np.isfinite(c):
                continue
            if action == "BUY" and (c - target0) > thr:
                confirm_k = k; break
            if action == "SELL" and (target0 - c) > thr:
                confirm_k = k; break

    elif mode == "bar_color":
        for k in range(b0, b1):
            c = sc_flat[k]
            c_prev = sc_flat[k - 1] if k > 0 else c
            if not (np.isfinite(c) and np.isfinite(c_prev)):
                continue
            if action == "BUY" and c > c_prev:
                confirm_k = k; break
            if action == "SELL" and c < c_prev:
                confirm_k = k; break"""

    new_bounce_modes = """    confirm_k = -1
    _req_better = bool(getattr(cfg, 'REV_REQUIRE_BETTER_PRICE', True))
    _sci = int(sig.close_idx)
    _p_orig = float(ad.closes[_sci]) if 0 <= _sci < len(ad.closes) else 0.0
    _buf_bp = float(getattr(cfg, 'REV_BETTER_PRICE_BUFFER_BPS', 5.0)) * 1e-4

    def _rev_better_ok(c_val):
        if not _req_better or _p_orig <= 0 or not np.isfinite(c_val):
            return True
        if action == "BUY":
            return c_val <= _p_orig * (1.0 - _buf_bp)
        return c_val >= _p_orig * (1.0 + _buf_bp)

    if mode == "close_back":
        for k in range(b0, b1):
            c = sc_flat[k]
            if not np.isfinite(c):
                continue
            if action == "BUY" and c > target0 and _rev_better_ok(c):
                confirm_k = k; break
            if action == "SELL" and c < target0 and _rev_better_ok(c):
                confirm_k = k; break

    elif mode == "two_bar":
        for k in range(b0, b1 - 1):
            c1, c2 = sc_flat[k], sc_flat[k + 1]
            if not (np.isfinite(c1) and np.isfinite(c2)):
                continue
            if action == "BUY" and c1 > target0 and c2 > target0 and _rev_better_ok(c2):
                confirm_k = k + 1; break
            if action == "SELL" and c1 < target0 and c2 < target0 and _rev_better_ok(c2):
                confirm_k = k + 1; break

    elif mode == "sigma_bounce":
        fi = int(sig.feat_idx)
        sigma_bar = 0.01
        if 0 <= fi < len(ad.E_therm):
            _s = float(ad.E_therm[fi])
            if np.isfinite(_s) and _s > 1e-9:
                sigma_bar = _s
        thr = (float(getattr(cfg, 'REVERSAL_CONFIRM_KAPPA', 0.20))
               * sigma_bar * float(target0))
        for k in range(b0, b1):
            c = sc_flat[k]
            if not np.isfinite(c):
                continue
            if action == "BUY" and (c - target0) > thr and _rev_better_ok(c):
                confirm_k = k; break
            if action == "SELL" and (target0 - c) > thr and _rev_better_ok(c):
                confirm_k = k; break

    elif mode == "bar_color":
        for k in range(b0, b1):
            c = sc_flat[k]
            c_prev = sc_flat[k - 1] if k > 0 else c
            if not (np.isfinite(c) and np.isfinite(c_prev)):
                continue
            if action == "BUY" and c > c_prev and _rev_better_ok(c):
                confirm_k = k; break
            if action == "SELL" and c < c_prev and _rev_better_ok(c):
                confirm_k = k; break"""

    src = replace_once(src, old_bounce_modes, new_bounce_modes, "reversal_better_price_gate")

    # ── 4. precompute_entry_fills: ensure REVERSAL_CONFIRM bypasses immediate marketable ──
    src = replace_once(
        src,
        """            # ══ [PARITY-PATCH v1] Marketable entry at bar-close ══
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)):""",
        """            # ══ [PARITY-PATCH v1] Marketable entry at bar-close ══
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                    and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)):""",
        "precompute_bypass_when_reversal",
    )

    # ── 5. simulate_portfolio: chronological confirm-time ordering & Taker accounting ──
    old_sim_loop = """    for sig_i, sig in enumerate(signals):
        # حاجز أمان مطلق: يستحيل بدء تداول جديد إذا اقترب الجسيم من عتبة الفناء (5.1$)
        if capital <= CFG.CAPITAL_FLOOR + 0.1:
            break

        # 1. تحديث ومراقبة الفضاء للمراكز المفتوحة (التقدم في الزمكان)
        to_close = []
        for sym, pos in open_pos.items():
            ad   = assets[sym]
            toci = _ts_to_ci(ad, sig.timestamp)
            ep, er, ec = _advance(pos, ad, toci, partial_cb=_partial_tp,
                                   opp_by_sym_ci=_opp_by_sym_ci)"""

    new_sim_loop = """    # ══ [REV-BETTER-PRICE v1] Chronological confirm-time ordering in reversal mode ══
    _rev_chrono = bool(getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False))
    if _rev_chrono:
        _iter_entries = []
        for _si, _sg in enumerate(signals):
            _fi_m = fill_map.get(_si)
            if _fi_m is None:
                continue
            _ad_m = assets.get(_sg.symbol)
            if _ad_m is None or len(_ad_m.timestamps) == 0:
                continue
            _f_ci = int(_fi_m[1]) if (len(_fi_m) >= 2 and isinstance(_fi_m[0], str)) else int(_fi_m[0])
            _f_ci = max(0, min(_f_ci, len(_ad_m.timestamps) - 1))
            _f_sub = int(_REV_ENTRY_SUB.get((str(_sg.symbol), int(_sg.close_idx)), 0))
            _sub_s_m = max(1, int(CFG.TF_SECONDS // max(int(getattr(_ad_m, 'sub_per_main', 1) or 1), 1)))
            _f_ts = _ad_m.timestamps[_f_ci]
            _f_ep = float(_f_ts.timestamp()) + (_f_sub + 1) * _sub_s_m
            _iter_entries.append((_f_ep, -float(_sg.score), _si, _sg, _f_ts))
        _iter_entries.sort(key=lambda x: (x[0], x[1]))
    else:
        _iter_entries = [(0.0, 0.0, _si, _sg, _sg.timestamp) for _si, _sg in enumerate(signals)]

    for _, _, sig_i, sig, _ev_ts in _iter_entries:
        # حاجز أمان مطلق: يستحيل بدء تداول جديد إذا اقترب الجسيم من عتبة الفناء (5.1$)
        if capital <= CFG.CAPITAL_FLOOR + 0.1:
            break

        # 1. تحديث ومراقبة الفضاء للمراكز المفتوحة (التقدم في الزمكان)
        to_close = []
        for sym, pos in open_pos.items():
            ad   = assets[sym]
            toci = (_ts_to_ci(ad, _ev_ts) - 1) if _rev_chrono else _ts_to_ci(ad, sig.timestamp)
            ep, er, ec = _advance(pos, ad, toci, partial_cb=_partial_tp,
                                   opp_by_sym_ci=_opp_by_sym_ci)"""

    src = replace_once(src, old_sim_loop, new_sim_loop, "simulate_portfolio_chrono_loop")

    src = replace_once(
        src,
        """        _is_mkt_entry = bool(
            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)
        )
        opt_sub_idx = -1 if _is_mkt_entry else 0""",
        """        _is_mkt_entry = bool(
            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)
        )
        _is_rev_taker = bool(
            getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
            and (str(getattr(CFG, 'REVERSAL_FILL_AT', 'target')) == 'close'
                 or bool(getattr(CFG, 'REV_SUBBAR_ENTRY_MARKETABLE', False)))
        )
        _is_entry_taker = _is_mkt_entry or _is_rev_taker
        opt_sub_idx = -1 if _is_mkt_entry else 0""",
        "simulate_rev_taker_flag",
    )

    src = replace_once(
        src,
        """        # تنفيذ الانزلاق (Taker عند Marketable، و 0 عند Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action,
                                   mode, is_taker=_is_mkt_entry)""",
        """        # تنفيذ الانزلاق (Taker عند Marketable/Reversal-Close، و 0 عند Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action,
                                   mode, is_taker=_is_entry_taker)""",
        "simulate_rev_entry_slippage",
    )

    src = replace_once(
        src,
        """            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_mkt_entry,""",
        """            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_entry_taker,""",
        "simulate_rev_open_position_taker",
    )

    # ── 6. Live: _register_reversal_watcher, _rev_scan, _rev_advance_filling ──
    src = replace_between(
        src,
        "    current_px = float(ad.closes[-1]) if ad is not None else float(sig.price)",
        '    w = {\n        "sym": sym,',
        """    _orig_sig_close = (
        float(ad.closes[int(sig.close_idx)])
        if (ad is not None and 0 <= int(sig.close_idx) < len(ad.closes))
        else float(sig.price)
    )
    current_px = float(ad.closes[-1]) if ad is not None else float(sig.price)
    already_touched = False
    if not getattr(CFG, 'REV_REQUIRE_BETTER_PRICE', True):
        if sig.action == "BUY" and current_px <= _bt_target:
            already_touched = True
        elif sig.action == "SELL" and current_px >= _bt_target:
            already_touched = True

    initial_status = "WAITING_BOUNCE" if already_touched else "WAITING_TOUCH"
    initial_touch_k = 0 if already_touched else -1

""",
        "live_rev_register_orig_close",
    )

    src = replace_once(
        src,
        '        "sig_price": float(sig.price),',
        '        "sig_price": float(sig.price),\n        "orig_sig_close": float(_orig_sig_close),',
        "live_rev_store_orig_close",
    )

    src = replace_once(
        src,
        '            # 3. التأكيد (Bounce Confirm)\n            if np.isfinite(c) and _bar_confirms_bounce(w, c):\n                w["status"] = "READY_TO_FILL"',
        '            # 3. التأكيد (Bounce Confirm) + بوابة السعر الأفضل\n            if np.isfinite(c) and _bar_confirms_bounce(w, c):\n                _p_orig = float(w.get("orig_sig_close") or 0.0)\n                _buf_bp = float(getattr(CFG, "REV_BETTER_PRICE_BUFFER_BPS", 5.0)) * 1e-4\n                _better_ok = True\n                if getattr(CFG, "REV_REQUIRE_BETTER_PRICE", True) and _p_orig > 0:\n                    _better_ok = ((action == "BUY" and c <= _p_orig * (1.0 - _buf_bp))\n                                  or (action == "SELL" and c >= _p_orig * (1.0 + _buf_bp)))\n                if not _better_ok:\n                    log.info(f"[LiveRev] {sym} bounce @ {c:.6f} NOT better than "\n                             f"orig={_p_orig:.6f} — waiting")\n                    w["prev_close"] = c\n                    w["last_scan_ts"] = ts\n                    continue\n                w["status"] = "READY_TO_FILL"',
        "live_rev_scan_better_price",
    )

    # Clean fix on anchor above: ensure no trailing space in search string
    # (Done via exact replace below if needed — let's write clean strings)
    src = replace_once(
        src,
        """    if _rev_beyond_chase(action, px, ref_px, chase):
        w["stop_reason"] = "chase_cap"
        return""",
        """    if _rev_beyond_chase(action, px, ref_px, chase):
        w["stop_reason"] = "chase_cap"
        return
    if getattr(CFG, "REV_REQUIRE_BETTER_PRICE", True):
        _p_orig_f = float(w.get("orig_sig_close") or 0.0)
        _buf_f = float(getattr(CFG, "REV_BETTER_PRICE_BUFFER_BPS", 5.0)) * 1e-4
        if _p_orig_f > 0:
            _px_ok = ((action == "BUY" and px <= _p_orig_f * (1.0 - _buf_f))
                      or (action == "SELL" and px >= _p_orig_f * (1.0 + _buf_f)))
            if not _px_ok:
                log.info(f"[LiveRev] {sym} live book {px:.6f} worse than "
                         f"orig={_p_orig_f:.6f} — aborting fill")
                w["stop_reason"] = "worse_than_orig_price"
                return""",
        "live_rev_filling_better_price_guard",
    )

    # ── 7. run_live: skip signal_still_valid when reversal-confirm handles sub-bars ──
    src = replace_once(
        src,
        """                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and len(ad.closes) >= 2):""",
        """                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                            and len(ad.closes) >= 2):""",
        "run_live_skip_drift_for_reversal",
    )

    # ── 8. main(): CLI flags + smart defaults for confirmed reversal taker ──
    src = replace_once(
        src,
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    args = p.parse_args()""",
        """    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    p.add_argument("--rev-dip-sigma", type=float, default=None,
                   help="[RevBetter] Target dip in sigma_bar units (default 1.0)")
    p.add_argument("--rev-dip-atr-mult", type=float, default=None,
                   help="[RevBetter] Min target dip in ATR units (default 0.25)")
    p.add_argument("--rev-better-bps", type=float, default=None,
                   help="[RevBetter] Min bps improvement over original signal close (default 5.0)")
    p.add_argument("--no-rev-better-price", action="store_true",
                   help="[RevBetter] Disable better-than-signal-close gate")
    args = p.parse_args()""",
        "main_cli_rev_better",
    )

    src = replace_once(
        src,
        """    if CFG.REVERSAL_CONFIRM_ENABLED:
        log.info(f"[Reversal] ENABLED "
                 f"touch={CFG.REVERSAL_TOUCH_SUBBARS}sb "
                 f"bounce={CFG.REVERSAL_BOUNCE_SUBBARS}sb "
                 f"max={CFG.REVERSAL_MAX_HOURS}h "
                 f"mode={CFG.REVERSAL_CONFIRM_MODE} "
                 f"fill={CFG.REVERSAL_FILL_AT}")""",
        """    if getattr(args, "rev_dip_sigma", None) is not None:
        CFG.REV_DIP_SIGMA = float(args.rev_dip_sigma)
    if getattr(args, "rev_dip_atr_mult", None) is not None:
        CFG.REV_DIP_MIN_ATR_MULT = float(args.rev_dip_atr_mult)
    if getattr(args, "rev_better_bps", None) is not None:
        CFG.REV_BETTER_PRICE_BUFFER_BPS = float(args.rev_better_bps)
    if getattr(args, "no_rev_better_price", False):
        CFG.REV_REQUIRE_BETTER_PRICE = False

    if CFG.REVERSAL_CONFIRM_ENABLED:
        if getattr(args, "reversal_fill", None) is None:
            CFG.REVERSAL_FILL_AT = "close"
        if not getattr(args, "no_rev_subbar_entry", False):
            CFG.REV_SUBBAR_ENTRY_ENABLED = True
            CFG.REV_SUBBAR_ENTRY_MARKETABLE = True
        log.info(f"[Reversal] ENABLED "
                 f"touch={CFG.REVERSAL_TOUCH_SUBBARS}sb "
                 f"bounce={CFG.REVERSAL_BOUNCE_SUBBARS}sb "
                 f"max={CFG.REVERSAL_MAX_HOURS}h "
                 f"mode={CFG.REVERSAL_CONFIRM_MODE} "
                 f"fill={CFG.REVERSAL_FILL_AT} "
                 f"dip_sigma={CFG.REV_DIP_SIGMA} "
                 f"better_gate={CFG.REV_REQUIRE_BETTER_PRICE}"
                 f"({CFG.REV_BETTER_PRICE_BUFFER_BPS:.1f}bps)")""",
        "main_rev_better_wiring",
    )

    ast.parse(src)
    return src


def main():
    parser = argparse.ArgumentParser(
        description="Apply Confirmed Reversal Better-Price Entry patch"
    )
    parser.add_argument("--target", default=TARGET_DEFAULT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not os.path.exists(args.target):
        print(f"ERROR: Target not found: {args.target}", file=sys.stderr)
        sys.exit(1)

    with open(args.target, "r", encoding="utf-8") as f:
        original = f.read()

    patched = apply_rev_patch(original)
    if args.dry_run:
        print("DRY-RUN OK: All REV-BETTER-PRICE anchors matched & AST valid.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{args.target}.bak_rev_{ts}"
    shutil.copy2(args.target, bak)
    tmp = f"{args.target}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(patched)
    os.replace(tmp, args.target)

    print(f"SUCCESS: Patched {target_name(args.target)}")
    print(f"BACKUP : {bak}")
    print("AST    : Valid Python syntax verified.")


def target_name(p):
    return p


if __name__ == "__main__":
    main()
