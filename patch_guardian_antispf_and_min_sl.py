#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch script:
  1. Anti-Spoofing Order-Book Micro-Physics (EMA-smoothed OFI & P_book,
     aggTrade-dominant W_raw, strict trade-count & entropy gating in C_mu).
  2. Guardian Hardening against premature exits:
       - MP_WINDOW_S: 45s -> 120s
       - MP_GUARDIAN_GRACE_S: 90s initial cool-in (no Plan-B exit unless loss>=0.75R)
       - MP_GUARDIAN_LOSE_PERSIST_S: 2s -> 15s sustained opposing dominance
       - MP_EARLY_LOSS_R: 0.15R -> 0.35R
       - MP_CONF_MIN: 0.25 -> 0.40 (and 0.42 in Guardian) + max entropy ratio 0.85
       - Testnet price alignment: uses Testnet ticker for loss_R when --mp-ws-public
         is active in testnet mode (prevents Testnet/Live price-gap exits).
  3. Add `--min-sl-pct` filter (e.g. --min-sl-pct 0.008 for >=0.8% SL,
     ensuring wide SL & TP targets only).

Usage:
  python patch_guardian_antispf_and_min_sl.py --dry-run
  python patch_guardian_antispf_and_min_sl.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [GUARDIAN-ANTISPF-MIN-SL-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_published_pro_1h_fixed_LV_v4_Emarket_v2.py",
#        "trading_2_published_pro_1h_v1_Emarket.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_published_pro_1h_fixed_LV_v4_Emarket_v2.py"


def apply_patch(target_path: str, dry_run: bool = False) -> None:
    if not os.path.exists(target_path):
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    with open(target_path, "r", encoding="utf-8") as f:
        src = f.read()

    if PATCH_MARKER in src:
        print(f"[OK] Patch already applied ({PATCH_MARKER} found). Nothing to do.")
        return

    replacements = [
        (
            "marker",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),

        # ── 1. Hardened Config defaults + MIN_SL_FRAC ───────────────────
        (
            "Config Guardian hardening & MIN_SL_FRAC",
            r'''    MP_ENABLED: bool = True
    MP_WINDOW_S: float = 45.0
    MP_THETA_WIN: float = 0.22
    MP_THETA_LOSE: float = 0.22
    MP_GUARDIAN_LOSE_THETA: float = 0.25
    MP_CONF_MIN: float = 0.25
    MP_GUARDIAN_MIN_S: float = 300.0
    MP_GUARDIAN_MAX_S: float = 360.0
    MP_GUARDIAN_POLL_S: float = 0.25
    MP_EARLY_LOSS_R: float = 0.15
    MP_SCALE_IN_ENABLED: bool = True
    MP_AMBIGUOUS_INIT_FRAC: float = 0.65
    MP_WALL_MIN_STRENGTH: float = 1.5
    MP_WS_USE_PUBLIC_LIVE: bool = False''',
            r'''    MP_ENABLED: bool = True
    MP_WINDOW_S: float = 120.0
    MP_THETA_WIN: float = 0.24
    MP_THETA_LOSE: float = 0.26
    MP_GUARDIAN_LOSE_THETA: float = 0.32
    MP_CONF_MIN: float = 0.40
    MP_GUARDIAN_MIN_S: float = 300.0
    MP_GUARDIAN_MAX_S: float = 360.0
    MP_GUARDIAN_POLL_S: float = 0.25
    MP_GUARDIAN_GRACE_S: float = 90.0
    MP_GUARDIAN_LOSE_PERSIST_S: float = 15.0
    MP_GUARDIAN_MAX_ENTROPY_RATIO: float = 0.85
    MP_EARLY_LOSS_R: float = 0.35
    MP_SCALE_IN_ENABLED: bool = True
    MP_AMBIGUOUS_INIT_FRAC: float = 0.65
    MP_WALL_MIN_STRENGTH: float = 1.5
    MP_WS_USE_PUBLIC_LIVE: bool = False
    MIN_SL_FRAC: float = 0.0''',
        ),

        # ── 2. Anti-spoofing EMA-smoothed OFI & P_book + trade-dominant W ─
        (
            "_mp_physics_kernel anti-spoofing book smoothing & confidence",
            r'''    wb_sum = 0.0
    wa_sum = 0.0
    top5_sz_sum = 0.0
    for k in range(20):
        w = np.exp(-0.35 * k)
        if bpx[last_i, k] > 0.0:
            wb_sum += w * bsz[last_i, k]
            if k < 5:
                top5_sz_sum += bsz[last_i, k]
        if apx[last_i, k] > 0.0:
            wa_sum += w * asz[last_i, k]
            if k < 5:
                top5_sz_sum += asz[last_i, k]
    P_book = (wb_sum - wa_sum) / (wb_sum + wa_sum + 1e-9)
    mean_top5_sz = top5_sz_sum / 10.0
    if mean_top5_sz <= 1e-9:
        mean_top5_sz = 1.0

    # ── 3) Multi-level OFI + 9-state Symbolic Trajectory ──
    ofi_acc = 0.0
    ofi_norm_denom = 0.0
    states = np.empty(m_b, dtype=np.int64)
    states[0] = 4  # neutral (0, 0)

    # Micro-price series & directional velocities
    v_last = 0.0
    v_sq_sum = 0.0
    n_vel = 0
    for r in range(b_start, nb):
        idx_rel = r - b_start
        b0 = bpx[r, 0]
        a0 = apx[r, 0]
        bq0 = bsz[r, 0]
        aq0 = asz[r, 0]
        mp_cur = (b0 * aq0 + a0 * bq0) / (bq0 + aq0 + 1e-9) if (b0 > 0.0 and a0 > 0.0) else mid_now

        if r > b_start:
            bp = bpx[r - 1, 0]
            ap = apx[r - 1, 0]
            bqp = bsz[r - 1, 0]
            aqp = asz[r - 1, 0]
            mp_prev = (bp * aqp + ap * bqp) / (bqp + aqp + 1e-9) if (bp > 0.0 and ap > 0.0) else mp_cur

            # 5-level OFI
            ofi_step = 0.0
            depth_step = 0.0
            for k in range(5):
                cb, cbs = bpx[r, k], bsz[r, k]
                pb, pbs = bpx[r - 1, k], bsz[r - 1, k]
                if cb > pb:
                    ofi_step += cbs
                elif cb == pb:
                    ofi_step += (cbs - pbs)
                else:
                    ofi_step -= pbs

                ca, cas = apx[r, k], asz[r, k]
                pa, pas = apx[r - 1, k], asz[r - 1, k]
                if ca < pa:
                    ofi_step -= cas
                elif ca == pa:
                    ofi_step -= (cas - pas)
                else:
                    ofi_step += pas
                depth_step += cbs + cas

            ofi_acc += ofi_step
            ofi_norm_denom += (depth_step * 0.5 + 1e-9)

            vel = (mp_cur - mp_prev) / spread
            v_last = vel
            v_sq_sum += vel * vel
            n_vel += 1

            # Local trade imbalance in [bts[r-1], bts[r]]
            tb_l = 0.0
            ts_l = 0.0
            for j in range(nt):
                if bts[r - 1] < tts[j] <= bts[r]:
                    if tsl[j] > 0.5:
                        ts_l += tqy[j]
                    else:
                        tb_l += tqy[j]
            im_l = (tb_l - ts_l) / (tb_l + ts_l + 1e-9)

            s_tr = 1 if im_l > 0.15 else (0 if im_l < -0.15 else 2)  # 0:-, 2:0, 1:+
            # Map linearly to {-1, 0, +1} -> {0, 1, 2}
            c_tr = 2 if im_l > 0.15 else (0 if im_l < -0.15 else 1)
            c_vl = 2 if vel > 0.15 else (0 if vel < -0.15 else 1)
            states[idx_rel] = c_tr * 3 + c_vl

    OFI_norm = np.tanh((ofi_acc / (ofi_norm_denom / max(n_vel, 1) + 1e-9)) * 0.5)''',
            r'''    wb_sum = 0.0
    wa_sum = 0.0
    top5_sz_sum = 0.0
    for k in range(20):
        w = np.exp(-0.35 * k)
        if bpx[last_i, k] > 0.0:
            wb_sum += w * bsz[last_i, k]
            if k < 5:
                top5_sz_sum += bsz[last_i, k]
        if apx[last_i, k] > 0.0:
            wa_sum += w * asz[last_i, k]
            if k < 5:
                top5_sz_sum += asz[last_i, k]
    mean_top5_sz = top5_sz_sum / 10.0
    if mean_top5_sz <= 1e-9:
        mean_top5_sz = 1.0

    # Persistent EMA-smoothed Book Pressure & OFI (kills short-lived spoofing)
    pbook_ema = (wb_sum - wa_sum) / (wb_sum + wa_sum + 1e-9)
    pbook_acc = 0.0
    pbook_n = 0
    ofi_ema = 0.0
    states = np.empty(m_b, dtype=np.int64)
    states[0] = 4

    v_last = 0.0
    v_sq_sum = 0.0
    n_vel = 0
    for r in range(b_start, nb):
        idx_rel = r - b_start
        b0 = bpx[r, 0]
        a0 = apx[r, 0]
        bq0 = bsz[r, 0]
        aq0 = asz[r, 0]
        mp_cur = (b0 * aq0 + a0 * bq0) / (bq0 + aq0 + 1e-9) if (b0 > 0.0 and a0 > 0.0) else mid_now

        # Frame book pressure for persistence average
        wbf = 0.0
        waf = 0.0
        for kk in range(10):
            wf = np.exp(-0.35 * kk)
            if bpx[r, kk] > 0.0:
                wbf += wf * bsz[r, kk]
            if apx[r, kk] > 0.0:
                waf += wf * asz[r, kk]
        pbook_acc += (wbf - waf) / (wbf + waf + 1e-9)
        pbook_n += 1

        if r > b_start:
            bp = bpx[r - 1, 0]
            ap = apx[r - 1, 0]
            bqp = bsz[r - 1, 0]
            aqp = asz[r - 1, 0]
            mp_prev = (bp * aqp + ap * bqp) / (bqp + aqp + 1e-9) if (bp > 0.0 and ap > 0.0) else mp_cur

            ofi_step = 0.0
            depth_step = 0.0
            for k in range(5):
                cb, cbs = bpx[r, k], bsz[r, k]
                pb, pbs = bpx[r - 1, k], bsz[r - 1, k]
                if cb > pb:
                    ofi_step += cbs
                elif cb == pb:
                    ofi_step += (cbs - pbs)
                else:
                    ofi_step -= pbs

                ca, cas = apx[r, k], asz[r, k]
                pa, pas = apx[r - 1, k], asz[r - 1, k]
                if ca < pa:
                    ofi_step -= cas
                elif ca == pa:
                    ofi_step -= (cas - pas)
                else:
                    ofi_step += pas
                depth_step += cbs + cas

            ofi_step_norm = np.tanh(ofi_step / (depth_step * 0.5 + 1e-9))
            ofi_ema = 0.85 * ofi_ema + 0.15 * ofi_step_norm

            vel = (mp_cur - mp_prev) / spread
            v_last = vel
            v_sq_sum += vel * vel
            n_vel += 1

            tb_l = 0.0
            ts_l = 0.0
            for j in range(nt):
                if bts[r - 1] < tts[j] <= bts[r]:
                    if tsl[j] > 0.5:
                        ts_l += tqy[j]
                    else:
                        tb_l += tqy[j]
            im_l = (tb_l - ts_l) / (tb_l + ts_l + 1e-9)

            c_tr = 2 if im_l > 0.15 else (0 if im_l < -0.15 else 1)
            c_vl = 2 if vel > 0.15 else (0 if vel < -0.15 else 1)
            states[idx_rel] = c_tr * 3 + c_vl

    P_book = pbook_acc / max(pbook_n, 1)
    OFI_norm = ofi_ema''',
        ),
        (
            "_mp_physics_kernel trade-dominant W_raw & strict C_mu",
            r'''    # ── 6) Unified Battle Index W_mu in [-1, +1] & Confidence C_mu in [0, 1] ──
    W_raw = 0.40 * I_trade + 0.25 * OFI_norm + 0.20 * P_book + 0.15 * phi_norm
    if W_raw > 1.0:
        W_raw = 1.0
    elif W_raw < -1.0:
        W_raw = -1.0

    # Confidence rises with sample sufficiency (frames & trades) and directional alignment
    samp_conf = min(1.0, m_b / 10.0) * min(1.0, (n_tr_win + 2.0) / 12.0)
    align_conf = abs(W_raw) * (0.5 + 0.5 * (1.0 - S_ratio * 0.5))
    C_mu = samp_conf * min(1.0, align_conf * 1.4)''',
            r'''    # ── 6) Unified Battle Index W_mu (executed trades 55% + smoothed book 30% + gauge 15%) ─
    W_raw = 0.55 * I_trade + 0.15 * OFI_norm + 0.15 * P_book + 0.15 * phi_norm
    if W_raw > 1.0:
        W_raw = 1.0
    elif W_raw < -1.0:
        W_raw = -1.0

    # Confidence requires real trade volume sufficiency + orderly entropy (anti-noise)
    samp_conf = min(1.0, m_b / 15.0) * min(1.0, n_tr_win / 25.0)
    order_factor = 1.0 - S_ratio
    if order_factor < 0.05:
        order_factor = 0.05
    align_conf = abs(W_raw) * (0.35 + 0.65 * order_factor)
    C_mu = samp_conf * min(1.0, align_conf * 1.6)''',
        ),

        # ── 3. Harden Guardian loop (grace period, 15s persistence, entropy gate, Testnet price) ─
        (
            "_mp_spawn_guardian grace period, persistence, entropy gate & testnet price",
            r'''        theta_win = float(getattr(CFG, "MP_THETA_WIN", 0.22))
        theta_lose = float(getattr(CFG, "MP_GUARDIAN_LOSE_THETA", 0.25))
        conf_min = float(getattr(CFG, "MP_CONF_MIN", 0.28))
        wall_min_str = float(getattr(CFG, "MP_WALL_MIN_STRENGTH", 1.5))

        win_streak = 0
        lose_streak = 0
        need_win_ticks = max(4, int(3.0 / max(poll_s, 0.1)))
        need_lose_ticks = max(4, int(2.0 / max(poll_s, 0.1)))''',
            r'''        theta_win = float(getattr(CFG, "MP_THETA_WIN", 0.24))
        theta_lose = float(getattr(CFG, "MP_GUARDIAN_LOSE_THETA", 0.32))
        conf_min = max(0.42, float(getattr(CFG, "MP_CONF_MIN", 0.40)))
        grace_s = float(getattr(CFG, "MP_GUARDIAN_GRACE_S", 90.0))
        lose_persist_s = float(getattr(CFG, "MP_GUARDIAN_LOSE_PERSIST_S", 15.0))
        max_h_ratio = float(getattr(CFG, "MP_GUARDIAN_MAX_ENTROPY_RATIO", 0.85))
        wall_min_str = float(getattr(CFG, "MP_WALL_MIN_STRENGTH", 1.5))

        win_streak = 0
        lose_streak = 0
        need_win_ticks = max(6, int(5.0 / max(poll_s, 0.1)))
        need_lose_ticks = max(12, int(lose_persist_s / max(poll_s, 0.1)))
        _last_tn_px_ts = 0.0
        _last_tn_px = 0.0''',
        ),
        (
            "_mp_spawn_guardian Testnet price alignment & entropy/grace guards",
            r'''                ev = _mp_evaluate_symbol(sym, action, sl_px)
                with ctx["lock"]:
                    mid = 0.5 * (ctx["top_bid"] + ctx["top_ask"]) if (ctx["top_bid"] > 0 and ctx["top_ask"] > 0) else 0.0
                if mid <= 0:
                    continue

                d = 1.0 if action == "BUY" else -1.0
                dir_score = d * ev["W"]
                conf = ev["conf"]
                loss_R = ((entry - mid) / sl_d) if action == "BUY" else ((mid - entry) / sl_d)

                if conf >= conf_min and dir_score > theta_win:
                    win_streak += 1
                    lose_streak = 0
                elif conf >= conf_min and dir_score < -theta_lose:
                    lose_streak += 1
                    win_streak = 0
                else:
                    win_streak = max(0, win_streak - 1)
                    lose_streak = max(0, lose_streak - 1)''',
            r'''                ev = _mp_evaluate_symbol(sym, action, sl_px)
                with ctx["lock"]:
                    mid = 0.5 * (ctx["top_bid"] + ctx["top_ask"]) if (ctx["top_bid"] > 0 and ctx["top_ask"] > 0) else 0.0

                # If using live public WS on testnet, measure loss_R from actual Testnet ticker!
                if str(CFG.mode).lower() == "testnet" and getattr(CFG, "MP_WS_USE_PUBLIC_LIVE", False):
                    if now - _last_tn_px_ts >= 2.0:
                        try:
                            _tk_tn = exchange.fetch_ticker(sym)
                            _rate_record(2.0)
                            _p_tn = float(_tk_tn.get("last") or 0.0)
                            if _p_tn > 0:
                                _last_tn_px = _p_tn
                                _last_tn_px_ts = now
                        except Exception:
                            pass
                    if _last_tn_px > 0:
                        mid = _last_tn_px

                if mid <= 0:
                    continue

                d = 1.0 if action == "BUY" else -1.0
                dir_score = d * ev["W"]
                conf = ev["conf"]
                h_ratio = float(ev["H"]) / np.log2(9.0)
                loss_R = ((entry - mid) / sl_d) if action == "BUY" else ((mid - entry) / sl_d)

                if conf >= conf_min and h_ratio <= max_h_ratio and dir_score > theta_win:
                    win_streak += 1
                    lose_streak = 0
                elif conf >= conf_min and h_ratio <= max_h_ratio and dir_score < -theta_lose:
                    # During grace period, accumulate loss streak only if adverse move is severe
                    if elapsed >= grace_s or loss_R >= 0.70:
                        lose_streak += 1
                    win_streak = 0
                else:
                    win_streak = max(0, win_streak - 1)
                    lose_streak = max(0, lose_streak - 1)''',
        ),

        # ── 4. MIN_SL_FRAC filter in build_signals & run_live ───────────
        (
            "build_signals min_sl_pct gate",
            r'''            # حظر الصفقات الهشة التي تكون تكلفتها أكبر من ربحها
            if (sl_dist * 2.0) < (abs(CFG.MAKER_FEE) * tunnel_entry_p): continue''',
            r'''            # حظر الصفقات الهشة التي تكون تكلفتها أكبر من ربحها
            if (sl_dist * 2.0) < (abs(CFG.MAKER_FEE) * tunnel_entry_p): continue
            # ══ [MIN-SL-FILTER] Skip tight SL/TP trades when --min-sl-pct is set ══
            _min_sl_f = float(getattr(CFG, 'MIN_SL_FRAC', 0.0) or 0.0)
            if _min_sl_f > 0.0 and (sl_dist / max(tunnel_entry_p, 1e-12)) < _min_sl_f:
                continue''',
        ),
        (
            "run_live min_sl_pct gate",
            r'''                    _lv_clip_sl(sig, sym)
                    lmt = sig.price
                    delta = abs(lmt - sig.sl)
                    if delta < 1e-8: continue''',
            r'''                    _lv_clip_sl(sig, sym)
                    lmt = sig.price
                    delta = abs(lmt - sig.sl)
                    if delta < 1e-8: continue
                    _min_sl_lv = float(getattr(CFG, 'MIN_SL_FRAC', 0.0) or 0.0)
                    if _min_sl_lv > 0.0 and (delta / max(lmt, 1e-12)) < _min_sl_lv:
                        log.debug(f"[MinSL] {sym} skipped (sl={delta/lmt*100:.2f}% < {_min_sl_lv*100:.2f}%)")
                        continue''',
        ),

        # ── 5. CLI flag --min-sl-pct in main() ──────────────────────────
        (
            "CLI --min-sl-pct flag & wiring",
            r'''    p.add_argument("--mp-ws-public", action="store_true",
                   help="Use live public Binance WS depth/aggTrade even in testnet")''',
            r'''    p.add_argument("--mp-ws-public", action="store_true",
                   help="Use live public Binance WS depth/aggTrade even in testnet")
    p.add_argument("--min-sl-pct", type=float, default=None,
                   help="Min SL distance fraction of price to enter (e.g. 0.008 = 0.8%%)")''',
        ),
        (
            "CLI --min-sl-pct wiring",
            r'''    if getattr(args, "mp_ws_public", False):
        CFG.MP_WS_USE_PUBLIC_LIVE = True
        log.info("[MicroPhys] Using live public Binance L2/aggTrade WS")''',
            r'''    if getattr(args, "mp_ws_public", False):
        CFG.MP_WS_USE_PUBLIC_LIVE = True
        log.info("[MicroPhys] Using live public Binance L2/aggTrade WS")
    if getattr(args, "min_sl_pct", None) is not None:
        _msl = float(args.min_sl_pct)
        if _msl > 0.10:
            _msl = _msl / 100.0   # normalize if passed as e.g. 0.8 instead of 0.008
        CFG.MIN_SL_FRAC = max(0.0, _msl)
        log.info(f"[MinSL] Only accepting trades with SL >= {CFG.MIN_SL_FRAC*100:.2f}% of price")''',
        ),
    ]

    for name, old, _ in replacements:
        cnt = src.count(old)
        if cnt != 1:
            print(
                f"[ERROR] Hunk '{name}' matched {cnt} times (expected 1). Aborting.",
                file=sys.stderr,
            )
            sys.exit(2)

    patched = src
    for name, old, new in replacements:
        patched = patched.replace(old, new, 1)
        print(f"[PATCH] Applied: {name}")

    if dry_run:
        print("[DRY-RUN] All hunks matched cleanly. No files were modified.")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target_path}.bak_{ts}"
    shutil.copy2(target_path, backup_path)
    print(f"[BACKUP] Created: {backup_path}")

    tmp_path = f"{target_path}.patched.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(patched)
        py_compile.compile(tmp_path, doraise=True)
        os.replace(tmp_path, target_path)
        print(f"[SUCCESS] Patched & syntax-verified: {target_path}")
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        print(f"[ERROR] Verification failed, original file untouched: {e}", file=sys.stderr)
        sys.exit(3)


def main():
    parser = argparse.ArgumentParser(description="Harden Micro-Physics Guardian against spoofing + add --min-sl-pct")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify matches without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
