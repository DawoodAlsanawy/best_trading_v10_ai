# خطة إعادة البناء الهندسية الشاملة — محرك التداول الثرموديناميكي الكمي (QTT Engine v7.0)

> **الهدف الاستراتيجي:** تفكيك الملف الأحادي الضخم (`~25,500` سطر) إلى بنية برمجية معيارية (`Modular Clean Architecture`) خالية من العيوب التقنية، تضمن **تطابقاً تاماً بين الـ Backtest والـ Live**، قابلية الاختبار التلقائي (`Unit + Integration + Chaos Tests`)، وسهولة التوسع لدعم العقود الآجلة (`Futures`) والتداول الفوري (`Spot`) مستقبلاً دون أي ازدواجية في المنطق.

---

## 1. المبادئ المعمارية الحاكمة (Core Engineering Principles)

1. **فصل النواة الكمية عن طبقة الإدخال والإخراج (`Pure Core vs I/O`):**
   - وحدات الفيزياء (`physics/`)، وتوليد الإشارات (`signals/`)، والمخاطرة (`risk/`)، وقواعد الخروج (`exits/`) تكون **دوالاً نقية (Pure Functions)** لا تستورد `ccxt` ولا تتعامل مع الشبكة أو القرص.
2. **مصدر حقيقة واحد لمنطق التداول (`Single Source of Truth`):**
   - إلغاء الازدواجية بين `OpenPosition` (في الباكتيست) وقاموس `dict` (في الـ Live) بتوحيدهما في نموذج واحد `PositionState`.
   - دالة خروج واحدة فقط تقود الباكتيست والـ Live عبر واجهة `BrokerAdapter` (`SimulatedBroker` مقابل `BinanceFuturesBroker` / `BinanceSpotBroker`).
3. **إلغاء الحالة العالمية المبعثرة (`Zero Global Mutable State`):**
   - استبدال القواميس العالمية (`_PENDING_ORDERS`, `_LV_STATE`, `_SYMBOL_META`, `_LIVE_ASSET_CACHE`, `_DEFERRED_SIGNALS`, `CFG`) بكائنات مُدارة (`EngineContext`, `StateStore`, `OrderManager`, `MarketDataCache`) تُحقن بوضوح (`Dependency Injection`).
4. **لا صمت على الأخطاء الحرجة (`No Silent Swallowing`):**
   - إزالة كل `except Exception: pass` من مسارات التنفيذ والتسعير والفلاتر، واستبدالها بمعالجة صريحة للأخطاء وتسجيل منظم (`Structured Logging`) وتنبيهات فورية.
5. **العزل الصارم بين الأوضاع (`Strict Mode Isolation`):**
   - فصل كامل بين معاملات الـ `backtest` (مثل `--capital`) ومعاملات الـ `live/testnet` (الرصيد الفعلي من البورصة و`live_c0`).

---

## 2. الهيكل المقترح للمشروع (`qtt_engine/`)

```text
qtt_engine/
├── pyproject.toml                 # إدارة الاعتماديات (ruff, mypy, pytest, numba, ccxt)
├── .env.example
├── main.py                        # نقطة الدخول الموحّدة وربط CLI
├── config/
│   ├── schema.py                  # Configs فرعية مقسّمة (Data, Physics, Risk, Exec, Analytics)
│   ├── validator.py               # تحقق صارم من المدخلات وتعارضات الـ CLI عند الإقلاع
│   └── timeframe.py               # توحيد مقياس الزمن effective_bars & _resolve_data_params
├── core/
│   ├── models.py                  # AssetData, Signal, PositionState, PendingOrder, Trade
│   ├── time_utils.py              # تحويلات انتروبي/طوابع زمنية موحّدة بالنانوثانية (ns-safe)
│   └── state_store.py             # حفظ ذري آمن (SQLite WAL أو JSON بنسخة Schema ثابتة)
├── data/
│   ├── universe.py                # إدارة الأصول (_default_assets / scan_top_assets)
│   ├── cache_health.py            # التحقق المحلي وإصلاح الفجوات وسجل dead_gaps
│   ├── rest_fetcher.py            # جلب البيانات التاريخية واللحظية (بدون خلل +00:00Z)
│   ├── subbars.py                 # محاذاة الشموع الفرعية (ns-safe)
│   └── ws_kline_stream.py         # بث WebSocket @kline ("x": true) مع تراجع تلقائي لـ REST
├── physics/
│   ├── kernels.py                 # نوى Numba JIT المعزولة + Pure Python fallback
│   ├── features.py                # متجه الميزات R^7 وتحديثه التدريجي (Incremental O(1))
│   ├── thermodynamics.py          # KMeans, H, dH, F, dF, T_info, gauge_force, friction
│   └── pipeline.py                # process_asset + إدارة asset_cache بالبصمة
├── signals/
│   ├── generator.py               # build_signals + deduplicate_signals + entry_dip
│   ├── filters.py                 # Gauge (مطبّع), Regime, SR, RuleFilter, TradeFilter, ML
│   └── drift_guard.py             # signal_still_valid (بإعداد تطابق موحد مع الباكتيست)
├── risk/
│   ├── budget.py                  # PORTFOLIO_HEAT_MAX + SLOT_MARGIN_CAP_ENABLED + dynamic_risk
│   ├── leverage_liq.py            # compute_adaptive_leverage + MFAL + Tiered MMR + LiqGate
│   ├── guards.py                  # Correlation Guard, Funding Guard, Kill Switch (HMAC)
│   └── sizing.py                  # حساب الحجم النهائي الموحّد بين Backtest و Live
├── exits/
│   ├── engine.py                  # محرك الخروج الموحد (SL, TP, Partial, Trail, BEEsc, Apex, Topo, Rescue, MaxHold)
│   ├── breakeven_escape.py        # منطق BEEsc الموحد (مغلق الشمعة + MFE Guard)
│   └── trailing.py                # منطق التتبع الموحد (Fixed / Dynamic / Subbar-synced)
├── execution/
│   ├── broker_base.py             # واجهة BrokerAdapter المجردة
│   ├── binance_client.py          # _safe_api_call, RateLimiter, ExchangeClockOffset
│   ├── binance_futures.py         # تنفيذ Futures (GTX, STOP_LIMIT Place-Before-Cancel, OCO-like brackets)
│   ├── binance_spot.py            # (جاهز للتوسع) Spot Adapter (LIMIT_MAKER, OCO, Base-fee, Balance sync)
│   ├── slicer_stealth.py          # Quantum Slicer + Synthetic Iceberg + Shadow Stealth + Jitter
│   ├── bounded_sl.py              # _execute_bounded_sl_exit + Anti-Liquidation Escalation
│   ├── order_manager.py           # Pending/Shadow/Deferred Lifecycle + Forced Pre-Discovery Sweep
│   └── reconciler.py              # State Reconciliation + Orphan Adoption + Startup Cleanup
├── backtest/
│   ├── broker_sim.py              # محاكي البورصة (Penetration, Slippage, Fees, Funding, Slot Locking)
│   ├── fill_precompute.py         # precompute_entry_fills الواقعي
│   └── runner.py                  # simulate_portfolio + Walk-Forward Runner
├── live/
│   ├── pipeline.py                # 3-Phase Parallel Entry + Parallel Promotion + Background Refresh
│   ├── runner.py                  # حلقة التداول الحية + Rollover Guard + Heartbeat + Alerts
│   └── preflight.py               # فحص ما قبل الإقلاع (الوقت، الرصيد، الحدود، الرافعة)
├── analytics/
│   ├── audit.py                   # AsyncAuditManager (غير حاجز)
│   ├── trade_log.py               # سجل الصفقات الموحّد JSONL
│   ├── metrics.py                 # حساب Sharpe, PF, E[ln], Drawdown
│   └── reports.py                 # PNG v2 + HTML Interactive Report
└── tests/
    ├── unit/                      # اختبارات لكل وحدة نقية
    ├── integration/               # اختبارات بمحاكاة بورصة (MockExchange)
    ├── parity/                    # اختبارات إثبات التطابق الرياضي Backtest == Live
    └── chaos/                     # اختبارات انقطاع الشبكة وإعادة التشغيل المفاجئ (Crash Recovery)
```

---

## 3. سجل العيوب التقنية الواجب القضاء عليها نهائياً في إعادة البناء

| # | العيب في النسخة الحالية | الحل النهائي في التصميم الجديد |
|---|---|---|
| 1 | اختلاط وحدات `DatetimeIndex.asi8` (`ms`/`us`/`ns`) مع `ts.value` (`ns`) في `_ts_to_ci` و`_align_subbars` | طبقة `time_utils.py` تفرض `as_unit('ns')` أو `epoch_ms` الصريح في كل الفهارس والبحث الثنائي |
| 2 | تمرير `isoformat() + "Z"` على توقيت يحمل `+00:00` إلى `parse8601` | استخدام `int(dt.timestamp() * 1000)` مباشرةً بدون سلاسل نصية |
| 3 | سباق إغلاق الشمعة (`+0.4s`) وتحليل `[-3]` قبل وصول الشمعة التكوينية | `WSKlineManager` (`"x": true`) + `ExchangeClockOffset` + `LIVE_WAKE_DELAY_S` + `LIVE_STRICT_ROLLOVER_GUARD` |
| 4 | تعطل `scan_top_assets` على عقود `:USDT` أو الاعتماد الضمني على `_default_assets` | فصل صريح بين وضع `UniverseMode = "static_list" | "dynamic_volume"` بدلاً من الاعتماد على فشل صامت |
| 5 | `LIVE_MIN_BARS_FOR_PROCESS == tail_bars` عندما `tail_bars < strict_min_bars` (خطر رفض العملات عند نقص شمعة) | اشتراط هامش أمان ثابت `tail_bars >= min_bars * 1.05` مع تحذير واضح عند الإقلاع |
| 6 | إعادة حساب كامل التاريخ (`17,520` شمعة × `Lyapunov`) عند كل إغلاق ساعة | تحديث تدريجي (`Incremental State Update`) لآخر شمعة مع إعادة بناء كاملة دورية فقط |
| 7 | تداخل `--capital` مع الـ Live (`compute_dynamic_leverage`, `_lv_load_peak`, fallbacks) | فصل تام: `BacktestConfig.initial_capital` مقابل `LiveState.initial_exchange_c0` |
| 8 | احتكار أصل واحد لكامل الهامش عند كِبَر رأس المال وهبوط الرافعة إلى `5x` | `SLOT_MARGIN_CAP_ENABLED` + تتبع حقيقي للهامش المستخدم في الباكتيست والـ Live مع تحديث `dynamic_risk` |
| 9 | تباين `Maker` في الباكتيست (لمسة `0 bps` + عدم حجز المقاعد + `Stage 2` + `FUNDING_INTERVAL_BARS`) | `FILL_PENETRATION_BPS > 0` + `MAKER_BACKTEST_LOCK_SLOTS` + `S1_MKT` Taker fee + تحجيم فترة التمويل بـ `effective_bars()` |
| 10 | جدار الأوامر الظاهر على الدفتر عند استخدام `Maker` برأس مال كبير | دعم مدمج لـ `Synthetic Iceberg` + `Shadow Stealth` + `Jitter` داخل `slicer_stealth.py` |
| 11 | تنافس المراقب المحلي `Emergency SL` (بأمر `Market`) مع `STOP_LIMIT` + فجوة الإلغاء | `Place-Before-Cancel` للـ `STOP_LIMIT` + `SL_EXCHANGE_GRACE_S` + `Bounded Limit SL` + تصعيد Market عند التصفية فقط |
| 12 | فحص `po-wait-s` بعد قفل الشمعة الجديدة / عدم تطابق `_be_live_in_loss` مع إغلاق الشمعة | بوابة `Pre-Discovery Sweep` الإلزامية قبل `build_signals` + ربط `BEEsc` بإغلاق الشمعة المغلقة |
| 13 | تأخير إرسال الأوامر المتعددة عند كِبَر `maxcon` | خط أنابيب 3 مراحل متوازٍ (`Pre-warm -> In-Memory Allocation -> Parallel Dispatch + Batch Flush`) |
| 14 | تضارب الأعلام الصامت (مثل `--sell-gauge-pct 85` أو `--no-dynamic-trail` يفرض `subbars=True`) | وحدة `config/validator.py` توحّد النسب المئوية وتمنع التعديلات الخفية على الأعلام |
| 15 | بقاء كود ميت ومكرر (`WATCH_REMOVED`, `AdaptiveFillEngine` غير المستخدم, `ROE/Ladder` المتشابكة) | إزالة الكود الميت أو عزله في حزمة تجريبية مستقلة لا تتداخل مع المسار الأساسي |

---

## 4. خارطة طريق إعادة البناء (خطوة بخطوة)

### المرحلة 0 — تجميد المرجع وبناء شبكة الأمان (أيام 1–2)
- حفظ النسخة الحالية المستقرة كمرجع (`legacy_baseline.py`).
- تشغيل باكتيست قياسي مثبّت بـ `--end-date` وحفظ مخرجاته (`trades`, `metrics`, `equity`) كـ **Golden Snapshot** لمقارنة النسخة الجديدة بها.

### المرحلة 1 — الأساس والنواة الرياضية النقية (أيام 3–5)
- بناء `config/` (`schema.py`, `validator.py`, `timeframe.py`) و`core/models.py` و`core/time_utils.py`.
- نقل نوى `Numba` ومعادلات `physics/` مع التحقق الرقمي (`np.allclose`) من مطابقة مخرجات `process_asset` للنسخة المرجعية **بدقة $10^{-12}$**.

### المرحلة 2 — وحدة البيانات والكاش والـ WebSocket (أيام 6–8)
- بناء `data/` مع إصلاح `parse8601`، وضمان سلامة وحدات الـ `DatetimeIndex`، وتغطية `_WSKlineManager` + REST fallback + `RolloverGuard`.
- كتابة اختبارات وحدوية للفجوات، وتكرار الشموع، واختلاف التوقيت مع الخادم.

### المرحلة 3 — الإشارات والفلاتر والمخاطر (أيام 9–11)
- بناء `signals/` و`risk/` (بما فيها `SLOT_MARGIN_CAP`, `MFAL`, `Tiered MMR`, `Kill Switch`).
- التحقق من مطابقة عدد الإشارات وأوزان المخاطرة والرافعة للنسخة المرجعية.

### المرحلة 4 — محرك الخروج الموحد والباكتيست (أيام 12–15)
- توحيد `exits/engine.py` بحيث يعتمد على `PositionState` فقط.
- بناء `backtest/broker_sim.py` و`backtest/runner.py` مع تطبيق اختراق `Maker` وحجز المقاعد والتمويل الحقيقي.
- تشغيل مقارنة كاملة ضد **Golden Snapshot** والتأكد من خلو النتائج من أي انحياز مستقبلي (`Zero Look-Ahead`).

### المرحلة 5 — طبقة التنفيذ الحي والوسيط (`execution/` و `live/`) (أيام 16–20)
- بناء `BinanceFuturesBroker` (`Place-Before-Cancel`, `Bounded SL`, `Stealth Iceberg/Shadow/Jitter`, `3-Phase Parallel Pipeline`, `Reconciler`).
- بناء `StateStore` (يفضل **SQLite في وضع WAL** بدلاً من 5 ملفات JSON متفرقة، لمنع تلف الحالة أو التضارب عند الإغلاق المفاجئ).
- (اختياري لاحقاً): إضافة `BinanceSpotBroker` بتطبيق `LIMIT_MAKER` و`OCO` وتصفية `fetch_balance`.

### المرحلة 6 — حزمة الاختبارات الشاملة والإطلاق المتدرج (أيام 21–28)
1. **اختبارات الوحدة (`tests/unit/`)**: تغطي كل المعادلات والحدود الحرجة (`edge cases`).
2. **اختبارات التطابق (`tests/parity/`)**: تشغيل نفس الإشارات على `SimulatedBroker` و`MockBinanceBroker` في وضع `live` والتحقق من تطابق الدخول والخروج والـ SL والـ TP والـ BEEsc.
3. **اختبارات الفوضى (`tests/chaos/`)**: محاكاة انقطاع الإنترنت، أخطاء `429`/`-1021`/`-5022`/`-2021`، تعطل العمليات في منتصف الإرسال، وإعادة التشغيل المفاجئ.
4. **اختبار الأداء الخارجي (`Walk-Forward`)**: اختبار الاستراتيجية عبر فترات زمنية متتالية مستقلة (`6` أشهر × `4` نوافذ) للتأكد من غياب الـ Overfitting.
5. **الإطلاق المتدرج:**
   - **Shadow / Paper Mode** (3 أيام) لمراقبة إشارات وأوامر السجلات بدون مال حقيقي.
   - **Binance Testnet** (7–14 يوماً) مع مراجعة يومية لـ `audit` والانزلاقات الفعلية.
   - **Canary Live** برأس مال محدود و`Code Freeze` كامل لـ `50–100` صفقة مغلقة قبل التوسع.

---

## 5. معايير الجودة والاعتماد (`Definition of Done`)

لا تُقبل أي وحدة برمجية أو ترقية للإنتاج الحي إلا بتحقق الشروط التالية:
- **فحص الأنواع الساكن (`Static Typing`):** `mypy --strict` أو `pyright` بدون أخطاء.
- **جودة الكود (`Linting & Formatting`):** اجتياز `ruff check` دون تحذيرات في المسارات الحرجة.
- **تغطية الاختبارات:** تغطية `>= 90%` لوحدات `physics/`, `risk/`, `exits/`, `order_manager/`, `reconciler/`.
- **تطابق المرجع:** اختبار Regression تلقائي يؤكد عدم تغيّر منطق الباكتيست دون قصد عند تعديل طبقة التنفيذ الحي.
- **موثوقية التشغيل الطويل:** تشغيل متواصل على Testnet لمدة 72+ ساعة بدون تسرب ذاكرة، بدون أوامر يتيمة على البورصة، وبتعافٍ تلقائي بعد محاكاة إعادة تشغيل مفاجئة.

