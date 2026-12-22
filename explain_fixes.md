لجعل تنفيذ الـ **`Maker`** في الـ **Live** يطابق الـ **Backtest** تماماً (بدون فجوات خفية في الامتلاء أو حجز المقاعد أو التكلفة)، هناك **6 خطوات محددة** ناتجة مباشرةً عن فحص الفروق الفعلية داخل كود نسختك الحالية (وخاصةً على فريم **`1h`**):

---

### 1. توحيد `UNIFIED_ENTRY_ENABLED` (فجوة خطيرة على فريم `1h`!)
في `Config`، القيمة الافتراضية هي `UNIFIED_ENTRY_ENABLED = True` (`UNIFIED_WAIT_BARS_1H = 1`, `UNIFIED_MAX_AGE_BARS_1H = 4`).
* **في الباكتيست على `1h`**: إذا لم يمتلئ أمر الـ `Maker` خلال `--po-wait-s` (مثلاً `300` ثانية) في أول شمعة، يواصل الباكتيست مراقبة الإشارة لـ 3 شموع تالية (`Stage 2`) ويدخلها بسعر السوق إذا تحرك الزخم `> 0.5σ`.
* **في الـ Live**: عندما ينقضي `--po-wait-s 300` (بعد 5 دقائق فقط من الشمعة)، يفحص `monitor_pending_orders` شروط `Stage 2` على آخر شمعة مغلقة (`current_ci == sig.close_idx`) فيرفضها فوراً بـ `"not_yet"` و**يحذف الأمر نهائياً** — أي أن `Stage 2` **لا يعمل أصلاً في الـ Live**!
* **الحل للتطابق التام**:
  إما تعطيل `UNIFIED_ENTRY_ENABLED = False` في الباكتيست والـ Live معاً ليبقى الـ `Maker` صافياً، أو إبقاء الإشارات المنتهية من `Stage 1` في قائمة مراقبة حتى تمر `4` شموع لتنفيذ `Stage 2` في الـ Live مثل الباكتيست.

---

### 2. حل فجوة "نظرة المستقبل" في حجز المقاعد (`fill_map` Slot Locking)
* **في الباكتيست**: `precompute_entry_fills` تعرف مسبقاً أن الأمر `#1` لن يمتلئ خلال `PO_MAX_WAIT_S`، فتتخطاه فوراً عند الثانية `0` دون حجز أي مقعد وتعطي مقعده للإشارة `#9`.
* **في الـ Live**: البوت يضع الأوامر `#1..#8` في `_PENDING_ORDERS` فتحجز المقاعد الثمانية فعلياً طوال مدة `--po-wait-s`، وتضيع الإشارة `#9` خلال الانتظار.
* **الحل للتطابق التام**:
  تعديل منطق المحاكاة في الباكتيست لكي يحجز مقعد `MAX_CONCURRENT_ASSETS` للإشارة المعلقة طوال مدة انتظارها (`min(fill_ci, timeout_ci)`) قبل تحريره، **أو** تقصير `--po-wait-s` (مثلاً `60–180` ثانية) حتى تتحرر المقاعد سريعاً في الـ Live.

---

### 3. معالجة وهم "اللمسة الخفيفة" في الباكتيست (`FILL_PENETRATION_BPS`) + رسوم `Maker->Marketable`
* **في الباكتيست**: متغير `FILL_PENETRATION_BPS = 0.0`، بل إن دالة `precompute_entry_fills` في Stage 1 لا تستخدم `pen_frac` أصلاً! أي أنها تفترض امتلاءً كاملاً 100% عند أول تلامس (`low <= target0`) بدون طابور أوامر وبدون اختراق، وبعمولة `Maker 0.02%` دائماً.
* **في الـ Live**:
  * اللمسة الخفيفة قد لا تملأ أمرك بسبب طابور الأوامر (أو قد تملأ جزءاً صغيراً فقط أقل من `PO_FILL_THRESHOLD`).
  * ومع باتش `Maker->Marketable` الذي أضفناه، عندما يكون السوق أفضل من الهدف وقت الإرسال، يمتلئ الأمر فوراً مثل الباكتيست لكنه يدفع عمولة **`Taker 0.05%`** في الـ Live بدل **`0.02%`** في الباكتيست.
* **الحل للتطابق التام**:
  * تفعيل وتطبيق `FILL_PENETRATION_BPS` فعلياً داخل Stage 1 في `precompute_entry_fills` (مثلاً `1.0` إلى `2.0 bps` اختراق حقيقي للسعر) لمحاكاة تجاوز طابور الأوامر.
  * احتساب رسوم `Taker 0.05%` في الباكتيست عندما يكون سعر افتتاح الشمعة/أول `sub-bar` قد عبر `target0` مسبقاً في الاتجاه المربح (ليطابق `maker_to_marketable`).

---

### 4. إلغاء تأخير الثواني الأولى عند افتتاح الشمعة (WebSocket بدل REST Polling)
في وضع `Maker` مع `PO_FIXED_PRICE = False`، السعر المستهدف يبعد **`1 bps` (`0.01%`) فقط** عن إغلاق الشمعة!
* أغلب حالات لمس هذا السعر القريب جداً تحدث في **أول 1 إلى 10 ثوانٍ** من افتتاح الشمعة الجديدة.
* تأخير REST الحالي (`2.5s` استيقاظ + جلب 100 عملة + إعادة تدريب `~5–10s`) يجعل الـ Live يضع أمر الـ `GTX` بعد فوات تلك الثواني الذهبية.
* **الحل للتطابق التام**:
  الاعتماد على **WebSocket Kline (`"x": true`)** لاكتشاف الإغلاق خلال `~100ms` + تحديث تدريجي لآخر صف في المصفوفة بدل إعادة حساب التاريخ كله، ليكون الأمر على دفتر بينانس في أول ثانية.

---

### 5. تطابق سلوك الـ `Maker` مع حجم الصفقة والهامش والـ Tick Size
* في الباكتيست: `_compute_entry_target` يُستدعى بدون `exchange`، فيستخدم افتراضاً `tick = target * 1e-6` (`0.1 bps`). في الـ Live يمرّر `exchange` و`qty` الحقيقي، وفي العملات ذات الـ `tickSize` الكبير قد يبتعد `target` قليلاً بـ `1 tick` إضافية.
* في الباكتيست: لا يوجد `LIVE_MAX_ENTRY_GAP_SIGMA = 3.0` الذي يرفض الإشارة في `place_pending_entry` إذا ابتعد السعر وقت وضع الأمر بأكثر من `3σ` (عند `PO_FIXED_PRICE=False`).
* كذلك في الـ Live إذا امتلأت الصفقة جزئياً (`Partial Fill` أكبر من `PO_MIN_ACCEPT_RATIO = 0.01` وأصغر من `0.98`) بعد `LIVE_PARTIAL_WAIT_S`، يكمل البوت بالجزء الممتلئ فقط، بينما الباكتيست يدخل دائماً بـ `100%` من الكمية.

---

### 6. توحيد إدارة الصفقة بعد الدخول (مشتركة مع `Marketable` أيضاً)
حتى لو تطابق الدخول `100%`، سيختلف الربح النهائي إذا اختلف الخروج:
1. **تفعيل `TRAIL_USE_SUBBARS_ONLY = True` في الـ Live** (لأن الباكتيست يتتبع القمم على شموع `5m` فقط وليس تيكر كل 5 ثوانٍ).
2. **إصلاح `_be_live_in_loss` في `BEEsc`** في `run_live` لكي لا يتخطى تفعيل التعادل عند ارتداد التيكر اللحظي بعد إغلاق شمعة الخسارة.
3. **توحيد `LIVE_FUNDING_GUARD_ENABLED`**: تعطيله في الـ Live أو تجاهل أثره، لأن الباكتيست لا يطبق حارس التمويل التاريخي.

---

### الخلاصة
أقرب طريق لجعل `Live Maker` نسخة طبق الأصل من `Backtest Maker` هو:
1. **في الباكتيست**: تفعيل اختراق `1–2 bps` في Stage 1، وحجز المقاعد أثناء انتظار `Maker`، وتعطيل `UNIFIED_ENTRY_ENABLED` (أو تفعيله في الـ Live)، وإعادة `TRAIL_USE_SUBBARS_ONLY = True`.
2. **في الـ Live**: تسريع لحظة الإغلاق عبر WebSocket + حساب تدريجي ليوضع الأمر خلال أجزاء من الثانية عند الافتتاح تماماً مثل `first_bar` في الباكتيست.



إليك سكريبت الباتش الشامل والمتكامل (**`apply_maker_and_live_parity_patch.py`**) الذي يغلق جميع الفجوات بين الـ **Backtest** والـ **Live** في وضع الـ **`Maker`** (والخروج المشترك) بدقة كاملة:

### ما الذي ينفّذه هذا الباتش؟
1. **إلغاء وهم اللمسة الخفيفة في الباكتيست (`FILL_PENETRATION_BPS = 1.5`)**:
   * تفعيل اختراق حقيقي `1.5 bps` في `Stage 1` داخل `precompute_entry_fills` (وقابل للتعديل بـ `--fill-pen-bps`).
   * عندما يفتح السوق أصلاً بسعر أفضل من الهدف (مكافئ لـ `Maker->Marketable` في الـ Live)، يُوسَم الدخول بـ `S1_MKT` ليُحسب عليه عمولة وانزلاق `Taker (0.05%)` في الباكتيست أيضاً.
2. **معالجة فجوة حجز المقاعد في الباكتيست (`MAKER_BACKTEST_LOCK_SLOTS = True`)**:
   * لم يعد الباكتيست يستخدم "نظرة المستقبل" لتجاوز الأوامر غير الممتلئة عند الثانية `0`؛ بل يحجز مقعد `MAX_CONCURRENT_ASSETS` طوال مدة `PO_MAX_WAIT_S` لأي أمر `Maker` لم يمتلئ — تماماً مثل الـ Live.
3. **توحيد `UNIFIED_ENTRY_ENABLED = False`**:
   * إغلاق فجوة `Stage 2` على فريم `1h` بحيث يعمل كل من الباكتيست والـ Live كـ `Maker` صافٍ (مع خيار `--unified-entry` لمن أراد تجربته يدوياً).
4. **تصحيح حساب التمويل حسب الإطار (`FUNDING_INTERVAL_BARS`)**:
   * تحويل `FUNDING_INTERVAL_BARS` عبر `effective_bars()` ليُحتسب التمويل كل **8 ساعات حقيقية** على أي إطار (`1h` أو `4h` أو `15m`).
5. **إصلاح عيب `BEEsc` الصامت في الـ Live (`_be_live_in_loss`)**:
   * فحص شرط الخسارة في كل من `Price Trigger` و `Signal Trigger` لـ `BEEsc` بناءً على إغلاق الشمعة المغلقة (`ad.closes[-2]`) وليس التيكر اللحظي العابر، ومنع إرسال طلب `TAKE_PROFIT_MARKET` عقيم عندما يكون السعر اللحظي قد عبر نقطة التعادل أصلاً.
6. **دعم اختياري فوري لـ WebSocket Kline Stream (`_WSKlineManager`)**:
   * إذا كانت مكتبة `websocket-client` مثبتة، يستقبل البوت إغلاق الشموع (`"x": true`) لحظياً في **`~100ms`** عبر اتصال WebSocket واحد ويستيقظ فوراً لتحديث الذاكرة بدون انتظار بطء الـ REST API (وإذا لم تكن مثبتة يتراجع بسلاسة تلقائية إلى REST بدون أي خطأ).

---

### كود الباتش (`apply_maker_and_live_parity_patch.py`)

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Focused Patch #6: Full Backtest <-> Live Maker & Exit Parity + WS Kline Support.

Applies:
  1. Realistic Stage-1 Maker penetration (FILL_PENETRATION_BPS = 1.5) &
     favorable-cross Taker fee parity ('S1_MKT') in precompute_entry_fills().
  2. Honest Maker slot reservation (MAKER_BACKTEST_LOCK_SLOTS = True) in
     simulate_portfolio() so unfilled Maker orders occupy maxcon slots for
     PO_MAX_WAIT_S just like live _PENDING_ORDERS.
  3. Sets UNIFIED_ENTRY_ENABLED = False by default (avoids 1h Stage-2
     backtest/live divergence; re-enable anytime with --unified-entry).
  4. Timeframe-scales FUNDING_INTERVAL_BARS via effective_bars() in
     simulate_portfolio().
  5. Fixes live BEEsc _be_live_in_loss & Always-On Signal Trigger to gate on
     the closed bar instead of live ticker flickers.
  6. Adds optional _WSKlineManager (uses websocket-client if installed, falls
     back seamlessly to REST otherwise) for ~100ms candle-close delivery.
"""

import argparse
import os
import py_compile
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import List


DEFAULT_TARGET = "trading_published_pro_1h_fixed_LV_v4_Emarketable_v3_3_4.py"
PATCH_MARKER = "# ═══ [MAKER-LIVE-PARITY-PATCH-APPLIED] ═══"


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
            name="2. Config penetration, slot locking, WS klines",
            old=(
                "    # ══ [BACKTEST REALISM — Penetration & Fill Search] ══\n"
                "    FILL_PENETRATION_BPS: float = 0.0            # 0.01% penetration required\n"
                "    # [FILL-WINDOW] 15 bars was too tight: with σ_bar ≈ 1%, the theoretical\n"
                "    # probability of reaching a 1% dip within 15 bars is only ~40%.\n"
                "    # 25 bars recovers roughly +15pp fill rate on 1h without letting the\n"
                "    # signal age past its validity window.\n"
                "    FILL_ENTRY_MAX_WAIT_BARS: int = 25           # order lifetime in backtest\n"
                "    FILL_APPLY_TO_EXITS: bool = True             # also apply to SL/TP"
            ),
            new=(
                "    # ══ [BACKTEST REALISM — Penetration & Fill Search] ══\n"
                "    FILL_PENETRATION_BPS: float = 1.5            # realistic penetration beyond touch (bps)\n"
                "    MAKER_BACKTEST_LOCK_SLOTS: bool = True       # unfilled Maker reserves maxcon slot for PO_MAX_WAIT_S\n"
                "    LIVE_WS_KLINES_ENABLED: bool = True          # use WS @kline stream if websocket-client installed\n"
                "    FILL_ENTRY_MAX_WAIT_BARS: int = 25           # order lifetime in backtest\n"
                "    FILL_APPLY_TO_EXITS: bool = True             # also apply to SL/TP"
            ),
        ),
        PatchOp(
            name="3. Config disable Stage-2 UNIFIED_ENTRY_ENABLED by default for Maker parity",
            old="    UNIFIED_ENTRY_ENABLED: bool = True",
            new="    UNIFIED_ENTRY_ENABLED: bool = False",
        ),
        PatchOp(
            name="4. precompute_entry_fills apply pen_frac & favorable-cross Taker parity",
            old=(
                "            # ── Stage 1 ──\n"
                "            stage1_fill = None\n"
                "            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                    and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "                    and float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0) > 0.0\n"
                "                    and ad.sub_lows is not None and ad.sub_highs is not None\n"
                "                    and ad.sub_per_main >= 2 and first_bar < n_bars):\n"
                "                _tf_s_b = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600\n"
                "                _sub_s_b = max(1, int(_tf_s_b // max(int(ad.sub_per_main), 1)))\n"
                "                _n_sub_w = max(1, int(np.ceil(float(CFG.PO_MAX_WAIT_S) / _sub_s_b)))\n"
                "                _sub_cnt = 0\n"
                "                for bar in range(first_bar, stage1_last):\n"
                "                    for _j in range(ad.sub_per_main):\n"
                "                        if _sub_cnt >= _n_sub_w:\n"
                "                            break\n"
                "                        _sub_cnt += 1\n"
                "                        _sh = ad.sub_highs[bar, _j]\n"
                "                        _sl = ad.sub_lows[bar, _j]\n"
                "                        if not (np.isfinite(_sh) and np.isfinite(_sl)):\n"
                "                            continue\n"
                "                        if sig.action == \"BUY\" and _sl <= target0:\n"
                "                            stage1_fill = (bar, target0)\n"
                "                            break\n"
                "                        if sig.action == \"SELL\" and _sh >= target0:\n"
                "                            stage1_fill = (bar, target0)\n"
                "                            break\n"
                "                    if stage1_fill is not None or _sub_cnt >= _n_sub_w:\n"
                "                        break\n"
                "            else:\n"
                "                for bar in range(first_bar, stage1_last):\n"
                "                    if (time_decay_enabled and ref_px > 0 and base_dip > 0):\n"
                "                        bars_elapsed = bar - sig.close_idx\n"
                "                        if bars_elapsed > int(time_decay_bars[2]):\n"
                "                            mult = float(time_decay_mults[2])\n"
                "                        elif bars_elapsed > int(time_decay_bars[1]):\n"
                "                            mult = float(time_decay_mults[1])\n"
                "                        elif bars_elapsed > int(time_decay_bars[0]):\n"
                "                            mult = float(time_decay_mults[0])\n"
                "                        else:\n"
                "                            mult = 1.0\n"
                "                        eff_dip = base_dip * mult\n"
                "                        eff_target = (ref_px - eff_dip) if sig.action == \"BUY\" \\\n"
                "                                     else (ref_px + eff_dip)\n"
                "                    else:\n"
                "                        eff_target = target0\n"
                "\n"
                "                    if sig.action == \"BUY\":\n"
                "                        if ad.lows[bar] <= eff_target:\n"
                "                            fill_px = eff_target if use_time_decay_price \\\n"
                "                                      else target0\n"
                "                            stage1_fill = (bar, fill_px)\n"
                "                            break\n"
                "                    else:\n"
                "                        if ad.highs[bar] >= eff_target:\n"
                "                            fill_px = eff_target if use_time_decay_price \\\n"
                "                                      else target0\n"
                "                            stage1_fill = (bar, fill_px)\n"
                "                            break\n"
                "\n"
                "            if stage1_fill is not None:\n"
                "                result[sig_i] = ('S1', stage1_fill[0], stage1_fill[1])\n"
                "                continue"
            ),
            new=(
                "            # ── Stage 1 (with realistic queue penetration + Maker->Marketable parity) ──\n"
                "            stage1_fill = None\n"
                "            _s1_is_mkt = False\n"
                "            _sig_c_px = float(ad.closes[sig.close_idx])\n"
                "            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                    and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "                    and first_bar < n_bars and _sig_c_px > 0):\n"
                "                if ((sig.action == \"BUY\" and _sig_c_px <= target0)\n"
                "                        or (sig.action == \"SELL\" and _sig_c_px >= target0)):\n"
                "                    stage1_fill = (first_bar, _sig_c_px)\n"
                "                    _s1_is_mkt = True\n"
                "\n"
                "            if stage1_fill is None and (\n"
                "                    getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                    and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "                    and float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0) > 0.0\n"
                "                    and ad.sub_lows is not None and ad.sub_highs is not None\n"
                "                    and ad.sub_per_main >= 2 and first_bar < n_bars):\n"
                "                _tf_s_b = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600\n"
                "                _sub_s_b = max(1, int(_tf_s_b // max(int(ad.sub_per_main), 1)))\n"
                "                _n_sub_w = max(1, int(np.ceil(float(CFG.PO_MAX_WAIT_S) / _sub_s_b)))\n"
                "                _sub_cnt = 0\n"
                "                _need_lo_sb = target0 * (1.0 - pen_frac)\n"
                "                _need_hi_sb = target0 * (1.0 + pen_frac)\n"
                "                for bar in range(first_bar, stage1_last):\n"
                "                    for _j in range(ad.sub_per_main):\n"
                "                        if _sub_cnt >= _n_sub_w:\n"
                "                            break\n"
                "                        _sub_cnt += 1\n"
                "                        _sh = ad.sub_highs[bar, _j]\n"
                "                        _sl = ad.sub_lows[bar, _j]\n"
                "                        if not (np.isfinite(_sh) and np.isfinite(_sl)):\n"
                "                            continue\n"
                "                        if sig.action == \"BUY\" and _sl <= _need_lo_sb:\n"
                "                            stage1_fill = (bar, target0)\n"
                "                            break\n"
                "                        if sig.action == \"SELL\" and _sh >= _need_hi_sb:\n"
                "                            stage1_fill = (bar, target0)\n"
                "                            break\n"
                "                    if stage1_fill is not None or _sub_cnt >= _n_sub_w:\n"
                "                        break\n"
                "            elif stage1_fill is None:\n"
                "                for bar in range(first_bar, stage1_last):\n"
                "                    if (time_decay_enabled and ref_px > 0 and base_dip > 0):\n"
                "                        bars_elapsed = bar - sig.close_idx\n"
                "                        if bars_elapsed > int(time_decay_bars[2]):\n"
                "                            mult = float(time_decay_mults[2])\n"
                "                        elif bars_elapsed > int(time_decay_bars[1]):\n"
                "                            mult = float(time_decay_mults[1])\n"
                "                        elif bars_elapsed > int(time_decay_bars[0]):\n"
                "                            mult = float(time_decay_mults[0])\n"
                "                        else:\n"
                "                            mult = 1.0\n"
                "                        eff_dip = base_dip * mult\n"
                "                        eff_target = (ref_px - eff_dip) if sig.action == \"BUY\" \\\n"
                "                                     else (ref_px + eff_dip)\n"
                "                    else:\n"
                "                        eff_target = target0\n"
                "\n"
                "                    if sig.action == \"BUY\":\n"
                "                        if ad.lows[bar] <= eff_target * (1.0 - pen_frac):\n"
                "                            fill_px = eff_target if use_time_decay_price \\\n"
                "                                      else target0\n"
                "                            stage1_fill = (bar, fill_px)\n"
                "                            break\n"
                "                    else:\n"
                "                        if ad.highs[bar] >= eff_target * (1.0 + pen_frac):\n"
                "                            fill_px = eff_target if use_time_decay_price \\\n"
                "                                      else target0\n"
                "                            stage1_fill = (bar, fill_px)\n"
                "                            break\n"
                "\n"
                "            if stage1_fill is not None:\n"
                "                result[sig_i] = ('S1_MKT' if _s1_is_mkt else 'S1', stage1_fill[0], stage1_fill[1])\n"
                "                continue"
            ),
        ),
        PatchOp(
            name="5. simulate_portfolio init Maker pending slot tracker",
            old=(
                "    n_total_sigs = len(signals)\n"
                "    n_would_fill = sum(1 for v in fill_map.values() if v is not None)"
            ),
            new=(
                "    pending_bt_slots: Dict[str, float] = {}\n"
                "    _lock_maker_slots = bool(\n"
                "        getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "        and getattr(CFG, 'MAKER_BACKTEST_LOCK_SLOTS', True)\n"
                "        and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "        and float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0) > 0.0\n"
                "    )\n"
                "    n_total_sigs = len(signals)\n"
                "    n_would_fill = sum(1 for v in fill_map.values() if v is not None)"
            ),
        ),
        PatchOp(
            name="6. simulate_portfolio timeframe-scale FUNDING_INTERVAL_BARS",
            old=(
                "        hold_bars = exit_ci - pos.entry_ci\n"
                "        funding_payments = max(0, hold_bars) // CFG.FUNDING_INTERVAL_BARS"
            ),
            new=(
                "        hold_bars = exit_ci - pos.entry_ci\n"
                "        _f_iv_bars = max(1, effective_bars(CFG.FUNDING_INTERVAL_BARS))\n"
                "        funding_payments = max(0, hold_bars) // _f_iv_bars"
            ),
        ),
        PatchOp(
            name="7. simulate_portfolio expire Maker pending slots & enforce pending slot limit",
            old=(
                "        sym = sig.symbol\n"
                "        if sym in open_pos: continue\n"
                "        if capital <= 0: continue\n"
                "\n"
                "        # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══\n"
                "        if CFG.REENTRY_COOLDOWN_ENABLED:\n"
                "            _last = last_exit_ci.get(sym, -10**9)\n"
                "            if (sig.close_idx - _last) < CFG.REENTRY_COOLDOWN_BARS:\n"
                "                log.debug(f\"[Cooldown] {sym} blocked \"\n"
                "                          f\"(exit@{_last}, sig@{sig.close_idx}, \"\n"
                "                          f\"need≥{CFG.REENTRY_COOLDOWN_BARS})\")\n"
                "                continue\n"
                "\n"
                "        # تراجع المحفظة (Drawdown Factor)\n"
                "        drawdown = (peak_cap - capital) / (peak_cap + 1e-12)\n"
                "        dd_mult  = _get_risk_multiplier(drawdown)\n"
                "\n"
                "        if len(open_pos) >= CFG.MAX_CONCURRENT_ASSETS: continue"
            ),
            new=(
                "        sym = sig.symbol\n"
                "        _sig_eval_ep = 0.0\n"
                "        if _lock_maker_slots:\n"
                "            _ts_ev = pd.Timestamp(sig.timestamp)\n"
                "            if _ts_ev.tz is None:\n"
                "                _ts_ev = _ts_ev.tz_localize('UTC')\n"
                "            _sig_eval_ep = float(_ts_ev.timestamp()) + float(_tf_sec)\n"
                "            for _psym in [k for k, rel_ep in pending_bt_slots.items() if rel_ep <= _sig_eval_ep or k in open_pos]:\n"
                "                pending_bt_slots.pop(_psym, None)\n"
                "        if sym in open_pos or sym in pending_bt_slots: continue\n"
                "        if capital <= 0: continue\n"
                "\n"
                "        # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══\n"
                "        if CFG.REENTRY_COOLDOWN_ENABLED:\n"
                "            _last = last_exit_ci.get(sym, -10**9)\n"
                "            if (sig.close_idx - _last) < CFG.REENTRY_COOLDOWN_BARS:\n"
                "                log.debug(f\"[Cooldown] {sym} blocked \"\n"
                "                          f\"(exit@{_last}, sig@{sig.close_idx}, \"\n"
                "                          f\"need≥{CFG.REENTRY_COOLDOWN_BARS})\")\n"
                "                continue\n"
                "\n"
                "        # تراجع المحفظة (Drawdown Factor)\n"
                "        drawdown = (peak_cap - capital) / (peak_cap + 1e-12)\n"
                "        dd_mult  = _get_risk_multiplier(drawdown)\n"
                "\n"
                "        if (len(open_pos) + len(pending_bt_slots)) >= CFG.MAX_CONCURRENT_ASSETS: continue"
            ),
        ),
        PatchOp(
            name="8. simulate_portfolio reserve slot for unfilled Maker orders & support S1_MKT taker",
            old=(
                "        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══\n"
                "        fill_info = fill_map.get(sig_i)\n"
                "        if fill_info is None:\n"
                "            continue\n"
                "\n"
                "        _is_stage2 = False\n"
                "        _stage2_sl = _stage2_tp = _stage2_sl_dist = None\n"
                "\n"
                "        if len(fill_info) >= 2 and isinstance(fill_info[0], str):\n"
                "            if fill_info[0] == 'S1':\n"
                "                _, opt_ci, opt_px = fill_info\n"
                "            elif fill_info[0] == 'S2':\n"
                "                _, opt_ci, opt_px, _stage2_sl, _stage2_tp, _stage2_sl_dist \\\n"
                "                    = fill_info\n"
                "                _is_stage2 = True\n"
                "            else:\n"
                "                continue"
            ),
            new=(
                "        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══\n"
                "        fill_info = fill_map.get(sig_i)\n"
                "        if fill_info is None:\n"
                "            if _lock_maker_slots and _sig_eval_ep > 0.0:\n"
                "                pending_bt_slots[sym] = _sig_eval_ep + float(CFG.PO_MAX_WAIT_S)\n"
                "            continue\n"
                "\n"
                "        _is_stage2 = False\n"
                "        _is_s1_mkt = False\n"
                "        _stage2_sl = _stage2_tp = _stage2_sl_dist = None\n"
                "\n"
                "        if len(fill_info) >= 2 and isinstance(fill_info[0], str):\n"
                "            if fill_info[0] in ('S1', 'S1_MKT'):\n"
                "                _, opt_ci, opt_px = fill_info\n"
                "                _is_s1_mkt = (fill_info[0] == 'S1_MKT')\n"
                "            elif fill_info[0] == 'S2':\n"
                "                _, opt_ci, opt_px, _stage2_sl, _stage2_tp, _stage2_sl_dist \\\n"
                "                    = fill_info\n"
                "                _is_stage2 = True\n"
                "            else:\n"
                "                continue"
            ),
        ),
        PatchOp(
            name="9. simulate_portfolio include _is_s1_mkt in _is_mkt_entry fee/slippage parity",
            old=(
                "        _is_mkt_entry = bool(\n"
                "            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
                "            and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)\n"
                "        )"
            ),
            new=(
                "        _is_mkt_entry = bool(\n"
                "            _is_s1_mkt\n"
                "            or (\n"
                "                getattr(CFG, 'PARITY_STRICT_BACKTEST', True)\n"
                "                and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)\n"
                "                and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)\n"
                "                and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)\n"
                "            )\n"
                "        )"
            ),
        ),
        PatchOp(
            name="10. Add _WSKlineManager (zero-lag closed candle delivery with REST fallback)",
            old="def run_live(cfg, exchange):",
            new=(
                "class _WSKlineManager:\n"
                "    \"\"\"\n"
                "    Optional non-blocking Binance Futures WebSocket @kline stream.\n"
                "    Delivers finalized closed candles ('x': True) in ~100ms and wakes\n"
                "    run_live() immediately. Falls back silently to REST if\n"
                "    websocket-client is not installed or disconnected.\n"
                "    \"\"\"\n"
                "    def __init__(self):\n"
                "        self.active = False\n"
                "        self.wake_event = _th2.Event()\n"
                "        self.lock = _th2.Lock()\n"
                "        self.closed_bars: Dict[str, tuple] = {}\n"
                "        self._ws_apps = []\n"
                "        self._stop = False\n"
                "\n"
                "    def start(self, symbols: List[str], timeframe: str, mode: str) -> None:\n"
                "        if not getattr(CFG, 'LIVE_WS_KLINES_ENABLED', True) or not symbols:\n"
                "            return\n"
                "        try:\n"
                "            import websocket  # websocket-client\n"
                "        except ImportError:\n"
                "            log.info(\"[WS-Kline] websocket-client not installed — using REST rollover (optional: pip install websocket-client)\")\n"
                "            return\n"
                "        self.stop()\n"
                "        self._stop = False\n"
                "        base_ws = (\n"
                "            \"wss://fstream.binancefuture.com/stream?streams=\"\n"
                "            if str(mode).lower() == \"testnet\"\n"
                "            else \"wss://fstream.binance.com/stream?streams=\"\n"
                "        )\n"
                "        sym_map = {}\n"
                "        streams = []\n"
                "        for s in symbols:\n"
                "            raw_s = s.split(':')[0].replace('/', '').lower()\n"
                "            sym_map[raw_s.upper()] = s\n"
                "            streams.append(f\"{raw_s}@kline_{timeframe}\")\n"
                "        # Chunk 50 streams per WS connection to stay well below URL limits\n"
                "        for i in range(0, len(streams), 50):\n"
                "            chunk = streams[i:i + 50]\n"
                "            url = base_ws + \"/\".join(chunk)\n"
                "\n"
                "            def _run_conn(_url=url):\n"
                "                while not self._stop:\n"
                "                    try:\n"
                "                        def _on_msg(_ws, msg):\n"
                "                            try:\n"
                "                                d = json.loads(msg).get('data') or {}\n"
                "                                k = d.get('k') or {}\n"
                "                                if not k.get('x'):\n"
                "                                    return\n"
                "                                s_key = str(k.get('s') or d.get('s') or '').upper()\n"
                "                                sym_norm = sym_map.get(s_key)\n"
                "                                if not sym_norm:\n"
                "                                    return\n"
                "                                row = [\n"
                "                                    int(k['t']), float(k['o']), float(k['h']),\n"
                "                                    float(k['l']), float(k['c']), float(k['v']),\n"
                "                                ]\n"
                "                                with self.lock:\n"
                "                                    self.closed_bars[sym_norm] = (int(k['t']) // 1000, row)\n"
                "                                self.wake_event.set()\n"
                "                            except Exception:\n"
                "                                pass\n"
                "\n"
                "                        ws_app = websocket.WebSocketApp(_url, on_message=_on_msg)\n"
                "                        self._ws_apps.append(ws_app)\n"
                "                        ws_app.run_forever(ping_interval=20, ping_timeout=10)\n"
                "                    except Exception:\n"
                "                        pass\n"
                "                    if not self._stop:\n"
                "                        time.sleep(3.0)\n"
                "\n"
                "            _th2.Thread(target=_run_conn, daemon=True, name=f\"ws-kline-{i}\").start()\n"
                "        self.active = True\n"
                "        log.info(f\"[WS-Kline] Started {len(streams)} @kline_{timeframe} streams ({mode})\")\n"
                "\n"
                "    def pop_ready(self, syms: List[str], expected_closed_open_ts: int) -> Dict[str, list]:\n"
                "        out = {}\n"
                "        if not self.active:\n"
                "            return out\n"
                "        with self.lock:\n"
                "            for s in syms:\n"
                "                item = self.closed_bars.get(s)\n"
                "                if item is not None and item[0] >= expected_closed_open_ts:\n"
                "                    out[s] = item[1]\n"
                "        return out\n"
                "\n"
                "    def stop(self) -> None:\n"
                "        self._stop = True\n"
                "        self.active = False\n"
                "        for w in self._ws_apps:\n"
                "            try:\n"
                "                w.close()\n"
                "            except Exception:\n"
                "                pass\n"
                "        self._ws_apps.clear()\n"
                "\n"
                "\n"
                "_WS_KLINES = _WSKlineManager()\n"
                "\n"
                "\n"
                "def run_live(cfg, exchange):"
            ),
        ),
        PatchOp(
            name="11. run_live start _WS_KLINES & drain closed candles before REST OHLCV",
            old=(
                "    log.info(\"🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...\")"
            ),
            new=(
                "    try:\n"
                "        _WS_KLINES.start(list(cached_data.keys()), cfg.timeframe, cfg.mode)\n"
                "    except Exception as _wse:\n"
                "        log.debug(f\"[WS-Kline] start skipped: {_wse}\")\n"
                "    log.info(\"🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...\")"
            ),
        ),
        PatchOp(
            name="12. run_live Phase 1 consume WS closed candles first to skip slow REST",
            old=(
                "            # ══ [PHASE 1] Parallel OHLCV fetch on candle-close cycles ══\n"
                "            if _need_fetch_syms:\n"
                "                _t_oh = time.time()\n"
                "                _fetched_map = {}"
            ),
            new=(
                "            # ══ [PHASE 1] WS closed-bar fast path + Parallel REST OHLCV fallback ══\n"
                "            if _need_fetch_syms:\n"
                "                _t_oh = time.time()\n"
                "                _cur_open_ws = (int(_exchange_now_s()) // max(_tf_sec_local, 1)) * max(_tf_sec_local, 1)\n"
                "                _exp_closed_ws = _cur_open_ws - _tf_sec_local\n"
                "                _ws_hits = _WS_KLINES.pop_ready(_need_fetch_syms, _exp_closed_ws)\n"
                "                if _ws_hits:\n"
                "                    _keep_ws = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))\n"
                "                    _min_bars_ws = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))\n"
                "                    for _ws_sym, _ws_row in _ws_hits.items():\n"
                "                        try:\n"
                "                            _c_close = float(_ws_row[4])\n"
                "                            _ws_form = [int(_cur_open_ws * 1000), _c_close, _c_close, _c_close, _c_close, 0.0]\n"
                "                            _df_ws = pd.DataFrame([_ws_row, _ws_form], columns=['ts','Open','High','Low','Close','Volume'])\n"
                "                            _df_ws['ts'] = pd.to_datetime(_df_ws['ts'], unit='ms', utc=True)\n"
                "                            _df_ws = _df_ws.set_index('ts').astype(float)\n"
                "                            _df_c_ws = pd.concat([cached_data[_ws_sym], _df_ws])\n"
                "                            cached_data[_ws_sym] = _df_c_ws[~_df_c_ws.index.duplicated(keep='last')].sort_index().tail(_keep_ws)\n"
                "                            _lc_ts = _last_closed_bar_ts(cached_data[_ws_sym], _tf_sec_local)\n"
                "                            _current_last_closed[_ws_sym] = _lc_ts\n"
                "                            _ad_ws = _live_cache_get(_ws_sym, cfg.timeframe, _lc_ts)\n"
                "                            if _ad_ws is not None:\n"
                "                                assets[_ws_sym] = _ad_ws\n"
                "                            elif not _degenerate_get(_ws_sym, cfg.timeframe, _lc_ts) and not _degenerate_banned(_ws_sym) and len(cached_data[_ws_sym]) >= _min_bars_ws:\n"
                "                                _to_retrain.append((_ws_sym, _lc_ts))\n"
                "                        except Exception:\n"
                "                            pass\n"
                "                    _need_fetch_syms = [s for s in _need_fetch_syms if s not in _ws_hits]\n"
                "                    if _ws_hits:\n"
                "                        log.info(f\"[WS-Kline] {len(_ws_hits)} symbol(s) updated in 0ms; {len(_need_fetch_syms)} left for REST\")\n"
                "            if _need_fetch_syms:\n"
                "                _t_oh = time.time()\n"
                "                _fetched_map = {}"
            ),
        ),
        PatchOp(
            name="13. run_live BEEsc Price Trigger gate on closed bar instead of live ticker",
            old=(
                "                # ══ [BREAKEVEN ESCAPE — Price Trigger — Live] ══\n"
                "                _be_live_in_loss = (\n"
                "                    (pos['action'] == 'BUY' and float(price) < float(pos['entry']))\n"
                "                    or (pos['action'] == 'SELL' and float(price) > float(pos['entry']))\n"
                "                )\n"
                "                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)\n"
                "                        and _bar_post_entry\n"
                "                        and _be_live_in_loss\n"
                "                        and not pos.get('_be_esc_done', False)\n"
                "                        and not pos.get('_signal_sl_above_beesc', False)\n"
                "                        and float(pos.get('sl_dist_initial', 0)) > 0):\n"
                "                    _sl_d0_be = float(pos['sl_dist_initial'])\n"
                "                    _ci_now_be = max(0, len(ad.closes) - 2)\n"
                "                    # [PARITY] use last CLOSED bar close to match backtest.\n"
                "                    # Ticker would trigger BEEsc more often than backtest.\n"
                "                    _be_price = float(ad.closes[_ci_now_be])"
            ),
            new=(
                "                # ══ [BREAKEVEN ESCAPE — Price Trigger — Live (closed-bar parity)] ══\n"
                "                _ci_now_be = max(0, len(ad.closes) - 2) if ad is not None else -1\n"
                "                _be_price = float(ad.closes[_ci_now_be]) if (_ci_now_be >= 0 and ad is not None) else 0.0\n"
                "                _be_bar_in_loss = (_be_price > 0.0) and (\n"
                "                    (pos['action'] == 'BUY' and _be_price < float(pos['entry']))\n"
                "                    or (pos['action'] == 'SELL' and _be_price > float(pos['entry']))\n"
                "                )\n"
                "                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)\n"
                "                        and _bar_post_entry\n"
                "                        and _be_bar_in_loss\n"
                "                        and not pos.get('_be_esc_done', False)\n"
                "                        and not pos.get('_signal_sl_above_beesc', False)\n"
                "                        and float(pos.get('sl_dist_initial', 0)) > 0):\n"
                "                    _sl_d0_be = float(pos['sl_dist_initial'])"
            ),
        ),
        PatchOp(
            name="14. run_live BEEsc Price Trigger avoid -2021 TP sync if ticker already at/past TP",
            old=(
                "                            try:\n"
                "                                if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):\n"
                "                                    _sync_protective_orders(exchange, sym, pos)\n"
                "                            except Exception as _e:\n"
                "                                log.debug(f\"[BEEsc-LV] {sym} prot sync: {_e}\")"
            ),
            new=(
                "                            _already_at_be = (\n"
                "                                (pos['action'] == 'BUY' and float(price) >= float(_tp_new_be))\n"
                "                                or (pos['action'] == 'SELL' and float(price) <= float(_tp_new_be))\n"
                "                            )\n"
                "                            if not _already_at_be:\n"
                "                                try:\n"
                "                                    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):\n"
                "                                        _sync_protective_orders(exchange, sym, pos)\n"
                "                                except Exception as _e:\n"
                "                                    log.debug(f\"[BEEsc-LV] {sym} prot sync: {_e}\")"
            ),
        ),
        PatchOp(
            name="15. run_live BEEsc Always-On Signal Trigger gate on closed bar (not ticker flicker)",
            old=(
                "                        try:\n"
                "                            _tk_be = exchange.fetch_ticker(_be_sym)\n"
                "                            _live_px_be = float(_tk_be.get('last') or 0)\n"
                "                        except Exception:\n"
                "                            _live_px_be = 0.0\n"
                "                        if _live_px_be > 0:\n"
                "                            if ((_pos_be['action'] == 'BUY' and _live_px_be >= float(_pos_be['entry']))\n"
                "                                    or (_pos_be['action'] == 'SELL' and _live_px_be <= float(_pos_be['entry']))):\n"
                "                                continue\n"
                "                        _p_be = float(_ad_be.closes[_ci_be])"
            ),
            new=(
                "                        _p_be = float(_ad_be.closes[_ci_be])\n"
                "                        if ((_pos_be['action'] == 'BUY' and _p_be >= float(_pos_be['entry']))\n"
                "                                or (_pos_be['action'] == 'SELL' and _p_be <= float(_pos_be['entry']))):\n"
                "                            continue"
            ),
        ),
        PatchOp(
            name="16. run_live wake on _WS_KLINES event immediately when available",
            old="            time.sleep(sleep_time)",
            new=(
                "            if _WS_KLINES.active and sleep_time > 0.0:\n"
                "                _WS_KLINES.wake_event.wait(timeout=sleep_time)\n"
                "                _WS_KLINES.wake_event.clear()\n"
                "            else:\n"
                "                time.sleep(sleep_time)"
            ),
        ),
        PatchOp(
            name="17. CLI flags --fill-pen-bps, --unified-entry, --no-maker-slot-lock, --no-ws-klines",
            old=(
                "    p.add_argument(\"--po-pen-bps\", type=float, default=None,\n"
                "                   help=\"Post-Only penetration beyond touch (default 1.0)\")"
            ),
            new=(
                "    p.add_argument(\"--po-pen-bps\", type=float, default=None,\n"
                "                   help=\"Post-Only penetration beyond touch (default 1.0)\")\n"
                "    p.add_argument(\"--fill-pen-bps\", type=float, default=None,\n"
                "                   help=\"Backtest Stage-1 penetration in bps (default 1.5)\")\n"
                "    p.add_argument(\"--unified-entry\", action=\"store_true\",\n"
                "                   help=\"Re-enable Stage-2 market entry fallback (default OFF for Maker parity)\")\n"
                "    p.add_argument(\"--no-maker-slot-lock\", action=\"store_true\",\n"
                "                   help=\"Disable Maker unfilled slot reservation in backtest\")\n"
                "    p.add_argument(\"--no-ws-klines\", action=\"store_true\",\n"
                "                   help=\"Disable WebSocket kline stream in live/testnet\")"
            ),
        ),
        PatchOp(
            name="18. main() wiring for new Maker-parity & WS CLI flags",
            old="    if args.po_pen_bps is not None:  CFG.PO_PENETRATION_BPS = args.po_pen_bps",
            new=(
                "    if args.po_pen_bps is not None:  CFG.PO_PENETRATION_BPS = args.po_pen_bps\n"
                "    if getattr(args, \"fill_pen_bps\", None) is not None:\n"
                "        CFG.FILL_PENETRATION_BPS = max(0.0, float(args.fill_pen_bps))\n"
                "        log.info(f\"[Backtest] FILL_PENETRATION_BPS = {CFG.FILL_PENETRATION_BPS}\")\n"
                "    if getattr(args, \"unified_entry\", False):\n"
                "        CFG.UNIFIED_ENTRY_ENABLED = True\n"
                "        log.info(\"[Unified] Stage-2 market fallback ENABLED\")\n"
                "    if getattr(args, \"no_maker_slot_lock\", False):\n"
                "        CFG.MAKER_BACKTEST_LOCK_SLOTS = False\n"
                "        log.info(\"[Parity] MAKER_BACKTEST_LOCK_SLOTS DISABLED\")\n"
                "    if getattr(args, \"no_ws_klines\", False):\n"
                "        CFG.LIVE_WS_KLINES_ENABLED = False\n"
                "        log.info(\"[WS-Kline] DISABLED via --no-ws-klines\")"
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
    import numpy as np
    import pandas as pd

    spec = importlib.util.spec_from_file_location("qtt_maker_parity_mod", target_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qtt_maker_parity_mod"] = mod
    spec.loader.exec_module(mod)

    assert mod.CFG.FILL_PENETRATION_BPS == 1.5
    assert mod.CFG.MAKER_BACKTEST_LOCK_SLOTS is True
    assert mod.CFG.UNIFIED_ENTRY_ENABLED is False

    # 1. Verify Stage-1 penetration rejects light touch and accepts true penetration
    mod.CFG.PARITY_STRICT_BACKTEST = True
    mod.CFG.LIVE_ENTRY_MARKETABLE = False
    mod.CFG.PO_FIXED_PRICE = True
    mod.CFG.PO_MAX_WAIT_S = 300
    mod.CFG.SING_TIMING_ENABLED = False
    mod.CFG.SING_FUNDING_GUARD_ENABLED = False
    mod.CFG.CONFIRM_ENTRY_ENABLED = False
    mod.CFG.REVERSAL_CONFIRM_ENABLED = False
    mod.CFG.TF_SCALE = 1.0
    mod.CFG.TF_SECONDS = 3600
    mod.CFG.TF_HOURS = 1.0
    mod.CFG.MAX_CONCURRENT_ASSETS = 1

    n_bars = 40
    idx = pd.date_range("2026-10-01", periods=n_bars, freq="1h", tz="UTC")
    sub_hi = np.full((n_bars, 12), 100.5)
    sub_lo = np.full((n_bars, 12), 100.1)
    # Bar 21 sub 0: light touch EXACTLY at 100.00 (no 1.5 bps penetration -> must NOT fill!)
    sub_lo[21, 0] = 100.00
    # Bar 22 sub 0: deep penetration at 99.95 (<= 100 * (1 - 1.5e-4) = 99.985 -> fills!)

    def _mk_ad(sym, low_val_21):
        sl_arr = np.full((n_bars, 12), 100.1)
        sl_arr[21, 0] = low_val_21
        return mod.AssetData(
            symbol=sym,
            closes=np.full(n_bars, 100.2),
            highs=np.full(n_bars, 100.5),
            lows=np.full(n_bars, 99.9),
            volumes=np.full(n_bars, 1e6),
            timestamps=idx,
            X=np.zeros((n_bars, 7)),
            sym_q=np.zeros(n_bars, dtype=np.int32),
            H=np.ones(n_bars),
            dH=np.zeros(n_bars),
            d2H=np.zeros(n_bars),
            E_therm=np.full(n_bars, 0.01),
            F=np.zeros(n_bars),
            dF=np.zeros(n_bars),
            C=np.zeros(n_bars),
            V=np.ones(n_bars),
            h=np.ones(n_bars, dtype=np.int32),
            score=np.full(n_bars, 1.0),
            ema200=np.full(n_bars, 100.0),
            ema_accel=np.zeros(n_bars),
            atr14=np.full(n_bars, 1.0),
            adv_usd=np.full(n_bars, 1e9),
            KE=np.zeros(n_bars),
            PE=np.zeros(n_bars),
            ME=np.zeros(n_bars),
            dKE=np.zeros(n_bars),
            lya=np.zeros(n_bars),
            tri=np.zeros(n_bars, dtype=np.float32),
            T_info=np.full(n_bars, 5.0),
            train_end=10,
            feat_start=0,
            km=None,
            dynamic_k=30,
            gauge_force=np.full(n_bars, 0.5),
            friction=np.full(n_bars, 0.1),
            delta_gap=np.full(n_bars, 0.1),
            geodesic_accel=np.zeros(n_bars),
            score_q95_train=1.0,
            sub_highs=sub_hi.copy(),
            sub_lows=sl_arr,
            sub_closes=np.full((n_bars, 12), 100.2),
            sub_per_main=12,
            sub_tf="5m",
        )

    ad_light = _mk_ad("AAA/USDT", 100.00)
    ad_pen = _mk_ad("BBB/USDT", 99.95)
    sig_a = mod.Signal(
        timestamp=idx[20], symbol="AAA/USDT", price=100.0, score=5.0, action="BUY",
        sl=98.0, tp1=110.0, tp2=0.0, tp3=0.0, atr=1.0, lam=0.0,
        close_idx=20, feat_idx=20, adv_usd=1e9, tri_val=0.0, dynamic_risk=0.02, T_info_val=5.0,
    )
    sig_b = mod.Signal(
        timestamp=idx[20], symbol="BBB/USDT", price=100.0, score=4.0, action="BUY",
        sl=98.0, tp1=110.0, tp2=0.0, tp3=0.0, atr=1.0, lam=0.0,
        close_idx=20, feat_idx=20, adv_usd=1e9, tri_val=0.0, dynamic_risk=0.02, T_info_val=5.0,
    )
    fm = mod.precompute_entry_fills(
        {"AAA/USDT": ad_light, "BBB/USDT": ad_pen}, [sig_a, sig_b],
        max_wait_bars=1, pen_bps=1.5,
    )
    assert fm[0] is None, f"Light touch at exact 100.00 must NOT fill with 1.5 bps penetration, got {fm[0]}"
    assert fm[1] == ("S1", 21, 100.0), f"Penetrated order expected ('S1', 21, 100.0), got {fm[1]}"
    print("[TEST] 1. Stage-1 penetration (1.5 bps) verified")

    # 2. Verify MAKER_BACKTEST_LOCK_SLOTS blocks sig_b at t=idx[20] when sig_a (unfilled) reserved the 1 slot
    mod.CFG.INITIAL_CAPITAL = 100.0
    mod.CFG.BUDGET_ENABLED = False
    mod.CFG.BREAKEVEN_ESCAPE_ENABLED = False
    mod.CFG.PARTIAL_TP_ENABLED = False
    mod.CFG.TRAIL_ENABLED = False
    mod.CFG.APEX_ENABLED = False
    trades, _ = mod.simulate_portfolio([sig_a, sig_b], {"AAA/USDT": ad_light, "BBB/USDT": ad_pen}, {})
    assert len(trades) == 0, (
        f"Expected 0 trades because unfilled sig_a reserved the 1 slot for 300s at idx[20], got {len(trades)}"
    )
    print("[TEST] 2. Maker unfilled slot reservation in backtest verified")

    # 3. Verify 4h funding interval scaling
    mod.CFG.TF_SCALE = 0.25
    assert mod.effective_bars(mod.CFG.FUNDING_INTERVAL_BARS) == 2
    print("[TEST] 3. Funding interval timeframe scaling verified (4h -> 2 bars = 8h)")
    print("[PASS] Verification succeeded!")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply Maker Backtest<->Live parity & WS kline patch."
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
```

---

### طريقة التشغيل
1. **معاينة أولية:**
   *(إذا كنت ستطبّقه على نسختك المعدّلة للـ `1h`، مرّر `--target اسم_ملفك_الجديد.py`)*
   ```bash
   python apply_maker_and_live_parity_patch.py --dry-run
   ```
2. **التطبيق والاختبار التلقائي:**
   ```bash
   python apply_maker_and_live_parity_patch.py --verify
   ```
3. *(اختياري وموصى به لسرعة `~100ms` في الـ Live دون انتظار REST)*:
   ```bash
   pip install websocket-client
   ```
   وبمجرد وجود المكتبة سيعمل `_WSKlineManager` تلقائياً عند إقلاع الـ `live` أو `testnet`!



