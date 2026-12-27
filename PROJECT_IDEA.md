# المواصفة الهندسية والنظرية الكاملة لبناء محرك التداول الثرموديناميكي الكمي (QTT Engine) من الصفر

> **الغرض من هذا المستند:** مرجع نظري وهندسي متكامل يوثّق كل معادلة، فهرسة زمنية، قاعدة تنفيذ، وآلية حماية في النظام، مع توثيق دقيق لجميع **الأفخاخ التقنية الخفية (Hidden Pitfalls)** التي تم اكتشافها وحلها لضمان تطابق صارم بين الـ `Backtest` والـ `Live`.

---

## 1. النظرة المعمارية وفصل الطبقات

لضمان خلو النظام من التباين بين الباكتيست والتنفيذ الحي، يجب فصل الكود إلى **نواة نقية (`Pure Core`)** لا تعرف البورصة ولا الشبكة، و**طبقة تنفيذ (`Broker Adapter`)**:

1. **النواة النقية (`physics/`, `signals/`, `risk/`, `exits/`):** تعمل على مصفوفات NumPy وهياكل بيانات موحّدة (`AssetData`, `Signal`, `PositionState`, `Trade`).
2. **طبقة الوسيط (`BrokerAdapter`):**
   - `SimulatedBroker`: يحاكي الملء والانزلاق والرسوم والتمويل وتأمين الهامش وحجز المقاعد.
   - `BinanceFuturesBroker`: ينفّذ على Binance USDT-M Futures مع إدارة الـ Rate Limit وتزامن الساعة والـ WebSocket.
   - *(قابلة للتوسع إلى `BinanceSpotBroker` عبر تطبيق نفس الواجهة مع قيود Spot الموضحة في القسم 11).*
3. **قانون موحّد:** منطق الإشارة، وتحديد الحجم، وحساب الوقف/الهدف، وقواعد الخروج (`SL`, `TP`, `Partial`, `Trail`, `BEEsc`, `Apex`, `Topo-Div`, `Rescue`, `MaxHold`) يُكتب **مرة واحدة فقط** ويُستدعى في الوضعين.

---

## 2. طبقة البيانات، التوقيت، والوحدات الزمنية (Data & Time Invariants)

### 2.1 اصطلاح توقيت الشموع (Bar Open Timestamp)
- كل طابع زمني $t_k$ في فهرس البيانات (`DatetimeIndex`) يمثل **وقت افتتاح الشمعة** بتوقيت `UTC`.
- وقت إغلاق الشمعة $k$ هو $t_k + \text{TF\_SECONDS}$.
- **المصفوفات في الوضع الحي:**
  - العنصر `[-1]` هو **الشمعة التكوينية المفتوحة حالياً** (لم تغلق بعد).
  - العنصر `[-2]` هو **آخر شمعة مكتملة أُغلقت للتو** — وهي وحدها التي تُبنى عليها الإشارات وقرارات `Apex` و`Topo-Div` و`BEEsc`.

### 2.2 حارس الوحدات الزمنية (`Nanosecond Safety`) — [فخّ حرج #1]
- في `pandas >= 2.0/3.0` وملفات `Parquet`، قد تكون دقة `DatetimeIndex.asi8` بالملي ثانية (`ms`) أو الميكروثانية (`us`)، بينما `pd.Timestamp.value` يكون دائماً بالنانوثانية (`ns`).
- **القاعدة الإلزامية:** أي مقارنة أو بحث ثنائي (`np.searchsorted`) على الطوابع الزمنية أو محاذاة الشموع الفرعية (`sub-bars`) **يجب** أن يحوّل كلا الطرفين صراحةً عبر `.as_unit('ns').asi8` (و`.as_unit('ns').value` للـ Timestamp).
- **أثر الإهمال:** مقارنة `ns` ($10^{18}$) مع `ms` ($10^{12}$) تجعل `searchsorted` يرجع آخر شمعة في البيانات دائماً (`len - 1`)، فيُسرَّع الباكتيست كل الصفقات للمستقبل ويكسر `--maxcon`!

### 2.3 جلب البيانات والكاش والفجوات — [فخّ حرج #2]
- **لا تستخدم `parse8601(dt.isoformat() + "Z")` أبداً** على كائن `datetime` يحمل `tzinfo=UTC` (ينتج `+00:00Z` ويفشل التحويل). استخدم دائماً ملي ثانية صريحة: `int(dt.timestamp() * 1000)`.
- **التحقق المحلي من الكاش:** تحويل الفهرس إلى `UTC`، الفرز التصاعدي، حذف التكرارات (`keep='last'`)، حذف صفوف `NaN` في `OHLC`، تعويض `Volume NaN -> 0.0`، حذف الصفوف المستحيلة (`High < Low` أو `<= 0`)، وضبط `High >= max(O, C)` و`Low <= min(O, C)`.
- **سجل الفجوات الميتة (`dead_gaps`):** أي فجوة زمنية `> 1.5 * tf_sec` لا تعيد البورصة لها بيانات تُسجل نهائياً في `cache_dead_gaps.json` لمنع إعادة محاولة جلبها في كل تشغيل.
- **الاقتطاع الصارم:** احترام `--history-days` بدقة دون الرجوع الصامت لكاش أطول عند نقص البيانات.

### 2.4 حدود البيانات الكافية ومصيدة `min_bars == tail_bars` — [فخّ حرج #3]
- المعادلة:
  $$\text{strict\_min\_bars} = 2 \times K_{\max} \times \text{MIN\_PTS\_PER\_CLUSTER} + N$$
  (مع $K_{\max}=60$ و$\text{MIN\_PTS}=100$: يساوي `12,096` شمعة على `1h` بـ `N=96`، و`12,024` على `4h` بـ `N=24`).
- **قاعدة الهامش الإلزامي:** في الوضع الحي، يجب ألا يساوي `LIVE_MIN_BARS_FOR_PROCESS` قيمة `tail_bars` أبداً؛ إذا نقصت شمعة واحدة عند التقطيع الزمني (`tail_bars - 1`)، سترفض `run_live` جميع الأصول بصمت!
- **القيم الدنيا الموصى بها:**
  - `1h` (`N_HOURS=96, W_HOURS=80, L_HOURS=40`): **`530–550` يوماً** فأكثر (`> 12,096` شمعة مع هامش أمان للوصول لـ `K=60` وجودة `full`).
  - `4h` (`N=24, W=20, L=10`): **`550–730` يوماً** (`3,300–4,380` شمعة لاستقرار `K=30`).
  - لا تستخدم قيماً صغيرة مثل `40` يوماً (تدمّر `KMeans` بالـ Overfitting على `1h` وتوقف التداول تماماً على `4h` لأن `240 < 500`).

### 2.5 محاذاة الشموع الفرعية (`Sub-Bars`)
- لكل إطار رئيسي يُختار إطار فرعي أدق (مثلاً `5m` لـ `1h` = `12` شمعة فرعية، و`5m` لـ `4h` = `48` شمعة فرعية).
- تُحاذى مصفوفات `(sub_highs, sub_lows, sub_closes)` بأبعاد `(n_main, M)` عبر `searchsorted` بوحدة `ns` لحل غموض المسار داخل الشمعة. القيم المفقودة تبقى `NaN` ويتم تخطيها دون اختلاق أسعار.

---

## 3. توحيد النوافذ الزمنية والفيزياء الثرموديناميكية (Physics Engine)

### 3.1 توحيد النوافذ عبر الأطر الزمنية
للحفاظ على نفس الأفق الزمني الحقيقي عند تغيير الإطار (`TF_HOURS` = ساعات الشمعة الواحدة، `TF_SCALE = 1.0 / TF_HOURS`):
- $N = \max(24,\ \lceil N_{\text{HOURS}} / \text{TF\_HOURS} \rceil)$ (مثلاً `96` على `1h` = `24` على `4h`)
- $W = \max(20,\ \lceil W_{\text{HOURS}} / \text{TF\_HOURS} \rceil)$ (مثلاً `80` على `1h` = `20` على `4h`)
- $L = \max(10,\ \lceil L_{\text{HOURS}} / \text{TF\_HOURS} \rceil)$ (مثلاً `40` على `1h` = `10` على `4h`)
- $\text{ADV\_BARS} = \max(1,\ \text{round}(\text{ADV\_HOURS} / \text{TF\_HOURS}))$
- أي عدد شموع مُعايَر على `1h` (مثل `MAX_HOLD_BARS` و`FUNDING_INTERVAL_BARS`) يُحوَّل عبر:
  $$\text{effective\_bars}(b_{1\text{h}}) = \max(1,\ \text{round}(b_{1\text{h}} \times \text{TF\_SCALE}))$$

### 3.2 متجه الميزات السباعي $X \in \mathbb{R}^7$
- العوائد اللوغاريتمية: $r_t = \ln(\max(P_t, 10^{-12})) - \ln(\max(P_{t-1}, 10^{-12}))$.
- لكل مؤشر شمعة $ci \in [N,\ n_{\text{bars}}-1]$ (حيث `feat_start = N` ومؤشر الميزات `fi = ci - N`):
  - $r_w = r[ci-N : ci]$، $p_w = P[ci-N : ci+1]$، $v_w = V[ci-N : ci]$.
  - $s = \text{std}(r_w, \text{ddof}=1)$. إذا كان $s < 10^{-10}$ يكون المتجه صفرياً.
  - المتجه الخام:
    $$\vec{x} = \left[\ \bar{r}_w,\ s,\ \text{skew}_{\text{unbiased}}(r_w),\ \text{kurt}_{\text{unbiased, Fisher}}(r_w),\ \max(p_w)-\min(p_w),\ \bar{v}_w \text{ (أو } 1),\ \frac{P_{ci}-P_{ci-N}}{P_{ci-N}+10^{-12}}\ \right]$$
  - تطبيع الوحدة: إذا كان $\|\vec{x}\|_2 > 1.0$، نُقسّم $\vec{x} \leftarrow \vec{x} / \|\vec{x}\|_2$.

### 3.3 التكميم الرمزي (`KMeans`) ومنع انهيار العناقيد
- تقسيم التدريب/الاختبار: `train_end = int(len(X) * 0.50)`.
- حساب $K$ الديناميكي:
  $$K = \min\left(\text{clip}\left(\left\lfloor K_{\max} e^{-\alpha \frac{C}{\overline{\text{ADV}}_{\text{train}}}} \right\rfloor,\ K_{\min},\ K_{\max}\right),\ \max\left(K_{\min},\ \left\lfloor \frac{\text{train\_end}}{100} \right\rfloor\right)\right)$$
- يُدرَّب `KMeans` **حصراً** على `X[:train_end]` (`random_state=42`).
- **حارس الانهيار (`K-Fallback`):** إذا كان $\overline{H}_{\text{train}} / \log_2(K) < 0.25$، يُنصف $K$ تدريجياً ($K \to K/2 \to \dots \to 2$). إذا بقي منهاراً يُستبعد الأصل مؤقتاً بـ TTL (`24h`).

### 3.4 المعادلات الثرموديناميكية والجيوديسية وحقل المقياس
- **إنتروبيا شانون المنزلقة:** على `sym_q[i-W+1 : i+1]`:
  $$H_i = -\sum_{k=0}^{K-1} p_k \log_2(p_k + 10^{-12}),\quad dH = \Delta H,\quad d^2H = \Delta(dH)$$
- **الطاقة الحرارية:** $E_{\text{therm}}[i] = \text{std}(r[ci-N : ci], \text{ddof}=1)$.
- **الطاقة الحرة لهلمهولتز:** $F_i = E_{\text{therm}}[i] - H_i$، و$dF = \Delta F$.
- **الحرارة المعلوماتية:**
  $$T_{\text{info}}[i] = \text{clip}\left(\left|\frac{dF_i}{|dH_i|+10^{-9}}\right| + 400 \cdot E_{\text{therm}}[i] \cdot \sqrt{\text{TF\_SCALE}},\ 0.5,\ 20.0\right)$$
- **حقل المقياس وفجوة التوازن** (على نافذة `sym_q[i-W : i]`):
  - $\Delta_{\text{gap}}[i] = \max_k |P_k - 1/K|$.
  - مصفوفة الانتقالات المطبّعة $T_{ab}$ (مجموعها $= 1$):
    $$F_{\text{gauge}}[i] = \|T - T^\top\|_F$$
    *(تقيس كسر التوازن التفصيلي ووجود تدفق احتمالي موجه غير متناظر).*
- **الاحتكاك الإنتروبي:**
  $$\Gamma_i = \gamma_0 + \kappa \exp\left(\xi\left(1 - \text{clip}\left(\frac{H_i}{\log_2 K + 10^{-12}}, 0, 1\right)\right)\right)$$
- **التسارع الجيوديسي القسري:**
  $$a_{\text{geo}}[i] = -dF_i + q \cdot F_{\text{gauge}}[i] \cdot dH_i - \Gamma_i \cdot dH_i$$
- **الهندسة والطوبولوجيا والطاقة:**
  - على مقاطع بطول $L$: الانحناء $C = -\overline{\|\Delta X\|}$، وحجم فضاء الطور $V = \max(\det(\text{Cov}(X_{\text{chunk}}) + \epsilon I),\ \epsilon)$، وعتبة التقلص $V_{q20} = \text{percentile}_{20}(V_{\text{train}} > \epsilon)$.
  - الطاقة الحركية $KE_i = \frac{1}{2N}\sum r[ci-N : ci]^2$، وطاقة الوضع $PE_i = \|X_i - \mu_{s_i}\|_2 \cdot \text{clip}(1 - H_i / \log_2 K, 0, 1)$.
  - أس ليابونوف $\lambda_i$ (`window=60, steps=5, min_dist=10`) ومؤشر `TRI`.
- **حالة HMM ودرجة الإشارة (`score`):**
  - $h_i = 0$ إذا $dH_i > 0.01$، و$h_i = 2$ إذا $dH_i < -0.01$، وإلا $1$.
  - $\text{score}_i = 10|a_{\text{geo}}[i]| + W_{\text{curv}}(C>0.01) + W_{\text{vol}}(V<V_{q20}) + W_{\text{ent}}(dH<0.005 \land d^2H<0) + W_{\text{hmm}}(h=2 \lor (h=0 \land dH<-0.005)) + W_{\text{freeE}}(dF<-0.01)$.

---

## 4. توليد الإشارات، الفلاتر، والهندسة السعرية

### 4.1 شروط توليد الإشارة
- **الاتجاه (Mean-Reversion):**
  $$z_{\text{dev}} = \frac{P_{ci} - \mu(P_{ci-N : ci})}{\sigma(P_{ci-N : ci})}$$
  - $z_{\text{dev}} \le -2.0 \implies \text{BUY}$ ، و $z_{\text{dev}} \ge +2.0 \implies \text{SELL}$ (مع احترام `BUY_ONLY`/`SELL_ONLY`/`SELL_ENABLED`).
- **فلتر Gauge العالمي (بدون تسرب مستقبلي!) — [فخّ حرج #4]:**
  - يُبنى مجمع `gauge_pool` **حصراً من شريحة التدريب** `gf[:ad.train_end]` (`> 0`).
  - **تطبيع النسب المئوية:** أي قيمة بين `1.0` و`100.0` (مثل `85`) تُقسَم على `100.0` (`0.85`) عند قراءة CLI وقبل `np.percentile`؛ لأن تمرير `8500` كان يرفع استثناءً يُلتقط بصمت ويعطل الفلتر كلياً!
  - تُحسب عتبات `BUY` و`SELL` مرة واحدة قبل الحلقة، مع حارس عندما يكون المجمع أصغر من `GAUGE_MIN_SAMPLES`.
- **إزالة التكرار (`deduplicate_signals`):** تجميع حسب `(symbol, timestamp.floor(tf_bucket))` باستخدام `'min'` للدقائق (لأن `'m'` في pandas الحديثة تعني نهاية الشهر!).

### 4.2 نقطة الدخول، الوقف الجيوديسي، والهدف
- بوحدة تقلب السعر $\sigma_p = E_{\text{therm}}[fi] \cdot P_{ci}$:
  - `friction_dip = FRICTION_DIP_KAPPA * sigma_p`، و`atr_dip` = `ATR × regime_mult` (مع ربط اختياري بأقرب Swing).
  - `entry_dip = max(friction_dip, 0.5 * atr_dip)` $\implies$ `tunnel_entry_p = P ∓ entry_dip`.
- **الوقف الجيوديسي:**
  $$\text{uncertainty} = \text{clip}\left(\frac{V[fi]}{\overline{V}},\ 0.5,\ 3.0\right),\quad \text{sl\_sigma} = \text{clip}\left(\frac{\kappa_{\text{SL}} \cdot \text{uncertainty}}{1 + 5\Gamma[fi]},\ \text{SL\_MIN\_SIGMA},\ \text{SL\_MAX\_SIGMA}\right)$$
  $$\text{sl\_dist} = \text{sl\_sigma} \cdot \sigma_p,\quad \text{tp\_dist} = \text{sl\_dist} \times \text{TP\_MULT}$$
- **قصّ الوقف الموحّد (`SL-Clip`):** يُقصّ `sl_dist` بسقف `MAX_SL_FRAC * SL_WIDEN_MULT * entry_px` (مع الحفاظ على نسبة `R:R`) **قبل** حساب الحجم وفحص `LiqGate` في كل من الباكتيست والـ Live، ثم يُعاد تثبيت `sl` و`tp1` حول سعر الدخول الفعلي.

---

## 5. إدارة المخاطر، الرافعة، وسقف الهامش لكل مقعد

1. **كسر تداخل `--capital` — [فخّ حرج #5]:**
   - `--capital` (`INITIAL_CAPITAL`) يُستخدم **في `backtest` فقط**.
   - في `live`/`testnet`، يُؤخذ رأس المال الابتدائي `live_c0` ورأس المال العامل حصراً من `walletBalance` الحقيقي للبورصة (أو `--live-capital` الصريح)، وتُحفظ `live_c0` في `live_peak_<mode>.json`.
2. **حساب المخاطرة (`Portfolio Risk Budget`):**
   - حصة المقعد: `base_per_slot = PORTFOLIO_HEAT_MAX / MAX_CONCURRENT_ASSETS` موزونة بقوة `score` ومضروبة بمضاعف التراجع `dd_mult` ومقياس بئر دريخليه $\sqrt{\max(0, (C - C_{\text{floor}})/C)}$.
3. **الرافعة الديناميكية + حارس التصفية (`LevCap` & `LiqGate`):**
   - $L = \text{clip}(\text{round}(L_{\text{base}} / \sqrt{\max(C / C_0, 1.0)}),\ L_{\min},\ L_{\max})$، مقربةً لأسفل لأقرب درجة رافعة صالحة للعملة (`_extract_tier_entry` الداعم لصيغة `dict` في `ccxt >= 4.x`).
   - تُقيد الرافعة بالـ `MMR` الخاص بشريحة الحجم المستهدف (`_get_tiered_mmr_for_notional`) بحيث:
     $$\text{sl\_gap} \times \text{LIQ\_SAFETY\_MULT} < \text{liq\_gap}$$
4. **سقف الهامش العادل لكل مقعد (`Slot Margin Cap`) — [فخّ حرج #6]:**
   - عند نمو رأس المال وهبوط الرافعة إلى `LEVERAGE_MIN` (مثل `5x`) مع وقف ضيق، قد يبتلع أول أصل `100%` من `free` margin ويعطّل بقية مقاعد `maxcon`!
   - **الحل المطبّق في الباكتيست والـ Live معاً:**
     $$\text{slot\_margin\_cap} = 0.98 \times \min\left(\frac{C}{\text{MAX\_CONCURRENT\_ASSETS}},\ \frac{\text{free}}{\text{slots\_left}}\right)$$
     $$\text{max\_notional} = \text{slot\_margin\_cap} \times L$$
   - مع تتبع `_margin_used` في الباكتيست، وإعادة حساب `sig.dynamic_risk` الفعلية بعد القص كي لا تُهدر ميزانية `PORTFOLIO_HEAT_MAX`.

---

## 6. محرك الخروج وإدارة المراكز (تطابق تام بين الباكتيست والـ Live)

### 6.1 ترتيب الفحص داخل الشموع الفرعية (`5m`)
1. تحديث `MFE` (أقصى ربح غير محقق).
2. **Breakeven** (يعمل فقط إذا كان `TRAIL_ENABLED = False`): ينقل SL إلى `entry` عند بلوغ `BREAKEVEN_AT_R * sl_dist_initial`.
3. **Trailing SL:** يتفعّل عند بلوغ `MFE >= TRAIL_ACTIVATE_AT_R * sl_frac_init`، ويحرّك الوقف `peak * (1 ∓ trail_dist)` بتدرج لا يقل عن `TRAIL_MIN_STEP`.
   - **فخّ التطابق:** عدم السماح لأي خيار (`--no-dynamic-trail`) بتغيير `TRAIL_USE_SUBBARS_ONLY` قسراً خلف ظهر المستخدم.
4. **Partial TP:** يغلق `PARTIAL_TP_PCT` عند `entry ± PARTIAL_TP_R * sl_dist_initial` (مع حساب عمولة `Taker` وانزلاقه في الباكتيست ووضع `TAKE_PROFIT_MARKET` على البورصة في الـ Live).
5. **فحص SL و TP:** إذا تلامس الاثنان في نفس الـ `5m` sub-bar، **يُقدَّم `SL` دائماً (تشاؤم)**.

### 6.2 الفحوص المبنية على إغلاق الشمعة الرئيسية (`cidx > pos.entry_ci`)
1. **Breakeven Escape (`BEEsc`) — [فخّ حرج #7]:**
   - يفعّل فقط في منطقة الخسارة، وبشرط `MFE <= BREAKEVEN_ESCAPE_MFE_GUARD_R`، عند تحقق هبوط `>= move_r * sl_dist0` (+ تأكيد EMA إن طُلب) أو إشارة معاكسة أقوى.
   - ينقل `tp1` إلى `entry ± min_profit_r * sl_dist0` (تحذير: عند `0.0R` الخروج يكون `Taker` مزدوج الرسوم).
   - **في الـ Live:** يجب فحص شرط الخسارة على **إغلاق الشمعة المغلقة** (`ad.closes[-2]`) وليس التيكر اللحظي العابر، وتجنّب إرسال طلب `TAKE_PROFIT_MARKET` للبورصة إن كان السعر اللحظي قد عبر الهدف الجديد أصلاً (بل يُغلق محلياً فوراً).
2. **`Apex` (استنزاف تكامل الفعل):**
   - يُغلق الصفقة إذا `pnl >= APEX_KAPPA_PNL * sigma` و`sum(dF[fi-2:fi+1]) > 0.5 * sigma` و`mean(geodesic_accel[fi-2:fi+1])` فقدت زخمها (`< +0.3σ` لـ BUY و`> -0.3σ` لـ SELL). يُعامل كـ `Taker`.
3. **`Topo-Div`:** توسع الحجم `(V[fi] - V[fi-1])/V[fi-1] > 0.05` مع `dH[fi] > 0`. يُعامل كـ `Taker`.
4. **`Rescue Exit` (اختياري):** يحسب $P_{\text{rescue}} = P_{\text{BM}}(\mu_{\text{eff}}, \sigma, a, b) \cdot f_{\text{phys}} \cdot f_{\text{time}}$ للخروج من المنطقة الميتة قبل الوقف.
5. **`MaxHold`:** الخروج عند تجاوز `effective_bars(MAX_HOLD_BARS)`.

---

## 7. قواعد الواقعية في الباكتيست (`Backtest Realism`) — [فخّ حرج #8]

1. **الرسوم والانزلاق الواقعي:**
   - `Maker` (`0.02%`، انزلاق `0`) فقط للأوامر المحددة التي توفر سيولة ولا تعبر الدفتر.
   - `Taker` (`0.05%`، انزلاق متدرج حسب `ADV`: `1–20 bps`) للدخول `Marketable`، و`SL`، و`Hard TP`، و`Partial TP`، و`BEEsc`، و`Apex`، و`Topo-Div`، و`MaxHold`.
2. **اختراق الـ Maker (`FILL_PENETRATION_BPS >= 1.5`):**
   - لا يُقبل الملء باللمسة الخفيفة `0 bps`؛ يجب اختراق `target0 * (1 ∓ pen_frac)`، وإذا فتح السوق أصلاً بسعر أفضل من الهدف (`Maker->Marketable` = `S1_MKT`) تُحتسب رسوم `Taker`.
3. **حجز المقاعد في وضع `Maker` (`MAKER_BACKTEST_LOCK_SLOTS = True`):**
   - في الباكتيست، الأوامر غير الممتلئة يجب أن تحجز مقعداً من `maxcon` لمدة `PO_MAX_WAIT_S` قبل تحريره، وإلا يستفيد الباكتيست من "نظرة المستقبل" لتوزيع المقاعد.
4. **مقياس التمويل (`FUNDING_INTERVAL_BARS`):**
   - يُحسب التمويل كل `effective_bars(8)` شمعة (أي كل **8 ساعات حقيقية** على كل الأطر، وليس 32 ساعة على `4h`!).
5. **محاكاة `Stage 2`:** إيقاف `UNIFIED_ENTRY_ENABLED = False` افتراضياً في وضع `Maker` لتطابق الـ Live.

---

## 8. محرك التنفيذ الحي، الحماية من الانزلاق، والتخفي (Live Execution)

### 8.1 بث الشموع ومزامنة الإغلاق (`Rollover Synchronization`) — [فخّ حرج #9]
- **الأولوية لـ WebSocket (`@kline_<tf>`)**: استقبال `"x": true` في `~100ms` وإيقاظ الحلقة الرئيسية عبر `threading.Event`.
- **حارس التراجع الاحتياطي عبر REST:**
  - قياس إزاحة ساعة الخادم `_EXCH_CLOCK_OFFSET_S` في `_check_time_sync()`.
  - انتظار `LIVE_WAKE_DELAY_S >= 2.5s` بتوقيت الخادم، مع إعادة محاولة سريعة (`1.2s`) للأزواج المتأخرة.
  - `LIVE_STRICT_ROLLOVER_GUARD`: عدم تحليل أي زوج ما زالت آخر شمعة له `< current_open_ts`، وعدم قفل `__BAR__` في `LIVE_SINGLE_PASS_PER_BAR` حتى تكتمل الشموع التكوينية.

### 8.2 بوابة `PO_MAX_WAIT_S` المسبقة وخط الأنابيب المتوازي ذو المراحل الثلاث
1. **قبل البحث عن أي فرصة جديدة:** تشغيل `monitor_pending_orders(..., force_rest=True)` + `_process_deferred_signals()` وتحديث `effective_max`، ومزامنة `timeout_s` للأوامر المستعادة مع `PO_MAX_WAIT_S` الحالي.
2. **خط الأنابيب المتوازي (`3-Phase Pipeline`)** عند تعدد الفرص وكِبَر `maxcon`:
   - **Phase 0 (CPU فقط):** تصفية أولية (التبريد، العمر، `SR`, `SL-Clip`).
   - **Phase 1 (قراءة متوازية):** جلب `fetch_order_book`، التمويل، `fetch_positions`، `fetch_open_orders` بالتوازي لمرة واحدة (بدون جلب مكرر للدفتر).
   - **Phase 2 (تخصيص حتمي `<1ms`):** توزيع المقاعد والهامش والمخاطرة والارتباط بالترتيب التنازلي للـ `score` عبر `_virtual_free`.
   - **Phase 3 (تنفيذ متوازٍ + حفظ دفعي واحد):** تنظيف الأوامر العالقة + `ensure_symbol_setup(..., defer_save=True)` + `place_pending_entry(..., prefetched_ob=...)` بالتوازي، ثم حفظ ملفات الحالة مرة واحدة.
   - ومثلها ترقية الأوامر الممتلئة ووضع أوامر حمايتها بالتوازي.

### 8.3 تحويل `Maker -> Marketable` والتخفي في الدفتر (`Stealth Maker`)
- **تحديد السعر الأفضل:** في وضع `Maker`، إذا كان `best_ask <= target` (`BUY`) أو `best_bid >= target` (`SELL`) — سواء قبل الإرسال أو عند ارتداد `-5022` — يتحول الأمر فوراً إلى `Marketable-Limit` محكوم بسقف `target` (`maker_to_marketable`) ولا يؤجل ولا يطارد سعراً أسوأ.
- **منع جدار الدفتر (`Stealth`):**
  - `Synthetic Iceberg` (`--maker-iceberg-usd`): عرض شريحة واحدة صغيرة فقط على الدفتر (`Visible Tip`)، وإعادة التعبئة من `iceberg_queue` فور امتلائها، مع تعطيل مؤقت `LIVE_PARTIAL_WAIT_S` (`30s`) طالما الطابور لم يفرغ والمهلة سارية.
  - `Shadow Stealth` (`--maker-stealth-bps`): إبقاء الأمر مخفياً في الذاكرة المحلية (`status='shadow'`) حتى يدخل السوق ضمن `N bps` من الهدف.
  - `Jitter` (`--maker-jitter`): عشوائية `±20%` في أحجام الشرائح وتباعد غير منتظم بالـ `ticks`.

### 8.4 حماية الـ SL المقيد (`STOP_LIMIT` + `Place-Before-Cancel` + `Bounded Local SL`) — [فخّ حرج #10]
- أوامر البورصة للـ SL تستخدم `'STOP'` (`STOP_LIMIT`, `reduceOnly=True`, `GTC`) مع سقف انزلاق صارم (`PROTECTIVE_SL_LIMIT_BUFFER_FRAC = 0.002` عند `PROTECTIVE_SL_STRICT_BUFFER = True`).
- عند تحريك الـ Trailing SL: يُوضع أمر `STOP` الجديد **قبل** إلغاء القديم (`Place-Before-Cancel`) لتقليص نافذة الانكشاف إلى `0ms` (مع تراجع آمن فقط عند `-2022`).
- عدم التراجع إلى `STOP_MARKET` عند خطأ `-2021`.
- المراقب المحلي (`Emergency SL`) يمنح البورصة مهلة `SL_EXCHANGE_GRACE_S` (`6s`)، ثم ينفذ `Limit` محكوم السقف (`sl ∓ buf`) بدون Market أعمى؛ ولا يُصعّد إلى `Market` إلا إذا تجاوزت الفجوة `2.5 × buf` أو بلغ `LiqProgress >= 45%`.

---

## 9. خصوصيات Binance Futures API و CCXT الواجب مراعاتها

1. **خدمة الأوامر الشرطية (Algo Orders):** `fetch_open_orders(sym)` قد لا ترجع أوامر `STOP` / `TAKE_PROFIT_MARKET` بدون `params={'trigger': True}`؛ يجب استعلام الاثنين ودمجهما وتصنيف أوامر الحماية عبر `info.orderType` / `stopPrice`.
2. **صيغة `fetch_leverage_tiers`:** في `ccxt >= 4.x` تأتي كقاموس `{sym: {...}}` وليس قائمة؛ كما قد ترجع بيئة Demo قيمة `None` من `fetch_leverage`.
3. **حظر تعديل الرافعة مع وجود مركز (`-4046`):** التحقق من عدم وجود مركز مفتوح أولاً، وتنظيف الأوامر اليتيمة قبل `set_leverage`.
4. **أوامر إغلاق الحماية (`reduceOnly`):** كل أوامر الخروج (ما عدا الفتح) تحمل `reduceOnly=True` لمنع انعكاس المركز بالخطأ عند التزامن مع أوامر البورصة.

---

## 10. الموثوقية، التسجيل، وقائمة التحقق قبل التشغيل الحي

1. **حفظ الحالة الذري (`Atomic Persistence`):** الكتابة إلى `.tmp` + `fsync` + `os.replace` (أو SQLite WAL)، وعدم الكتابة إن لم يتغير المحتوى (إلا دورياً).
2. **أمان الإقلاع (`Startup Recovery`):** قفل النسخة (`fcntl` lock)، مزامنة الوقت، فحص المصالحة (`reconcile_state_machine`) مع `LIVE_MISSING_CONFIRM_S = 20s` (لا يُحذف مركز من الذاكرة قبل تأكيدين فاشلين)، وإعادة تسليح الحماية للمراكز اليتيمة باستخدام SL/TP المحفوظة في ملف الحالة أولاً.
3. **التدقيق والـ Kill Switch:** سجل تدقيق غير حاجز (`AsyncAuditManager` عبر Queue وخيط خلفي)، وسجل صفقات موحّد `JSONL`، ومفتاح إيقاف طارئ موثق بـ `HMAC-SHA256` يصفّي البورصة بالكامل.
4. **قائمة تحقق إلزامية قبل الانتقال إلى `Live`:**
   - تشغيل اختبارات الوحدة والتطابق (`pytest`).
   - التحقق من عدم وجود `Look-Ahead` عبر `Walk-Forward` على فترات منفصلة بـ `--end-date`.
   - تشغيل `Testnet` مدة لا تقل عن `7–14` يوماً ومقارنة `audit` الفعلي مع باكتيست لنفس الفترة.
   - تطبيق `Code Freeze` في الإنتاج الحي لعينة لا تقل عن `50–100` صفقة مغلقة قبل الحكم على الأداء.

---

## 11. ملحق التوسع: دعم التداول الفوري (`Binance Spot`)

لإضافة `BinanceSpotBroker` فوق نفس النواة الكمية:
1. فرض `BUY_ONLY = True` عند الدخول (لا بيع على المكشوف)، واستخدام `SELL` للإغلاق فقط.
2. تعيين `leverage = 1` وتعطيل `set_leverage`, `set_margin_mode`, `LiqGate`, و`funding`.
3. استبدال `fetch_positions()` بفحص أرصدة `fetch_balance()`.
4. استبدال `GTX` بـ `LIMIT_MAKER`، واستبدال أمري `SL`/`TP` المنفصلين بأمر **`OCO`** (لأن بينانس Spot يقفل كامل الرصيد في أول أمر بيع منفرد)، وإزالة `reduceOnly` و`closePosition` و`MARK_PRICE`.
5. تعديل الرسوم إلى رسوم Spot (`0.10%` VIP0 أو `0.075%` بـ BNB) وحفظ صافي الكمية المشتراة بعد اقتطاع عمولة العملة الأساسية (في حال عدم الدفع بـ BNB).
6. **تجاهل الحقول الفارغة وتحديث الأوامر المعلّقة في Spot:**
   - استخدام `fetch_balance()` لاحتساب `free` و `locked` لكل عملة بدلاً من `fetch_positions()`.
   - التحقق من أن صافي الكمية المتبقية بعد اقتطاع رسوم العملة الأساسية لا يقل عن `minQty` و`minNotional` قبل إرسال أمر `SELL` للإغلاق (لتفادي أخطاء `LOT_SIZE` أو بقاء غبار `Dust`).

---

## 12. مرجع الثوابت والمعاملات الافتراضية الكامل (`Config Reference`)

> هذه هي القيم الدقيقة التي يجب أن يبدأ بها أي إعادة بناء متطابقة مع النسخة المحسّنة:

### 12.1 النوافذ والفيزياء والتكميم
| المعامل | القيمة الافتراضية | الدور الدقيق |
|---|---|---|
| `N_HOURS` / `W_HOURS` / `L_HOURS` | `24.0 / 20.0 / 10.0` (أو `96 / 80 / 40` لنسخة `1h`) | النوافذ الحقيقية بالساعات للميزات والإنتروبيا والهندسة |
| `ADV_HOURS` | `24.0` | نافذة متوسط حجم التداول بالدولار |
| `EMA_SPAN` / `ATR_PERIOD` | `200` / `14` | فترات EMA ومتوسط المدى الحقيقي |
| `TRAIN_FRACTION` | `0.50` | نسبة التدريب الحصري لـ `KMeans` وعتبات `Gauge`/`V_q20` |
| `K_MIN` / `K_MAX` / `KQUANT_ALPHA` | `30` / `60` / `100.0` | حدود التكميم الديناميكي |
| `K_MIN_TRAIN_POINTS_PER_CLUSTER` | `100` | أدنى عدد عينات تدريب لكل عنقود |
| `K_DEGENERATE_H_RATIO` | `0.25` | حد رفض/تصغير `K` المنهار ($\overline{H}/\log_2 K < 0.25$) |
| `GAMMA_0` / `KAPPA` / `XI` | `0.01` / `0.1` / `1.0` | معاملات الاحتكاك الإنتروبي $\Gamma(H)$ |
| `LORENTZ_CHARGE_Q` | `1.0` | معامل قوة لورنتز لحقل المقياس في $a_{\text{geo}}$ |
| `W_CURV, W_VOL, W_ENTROPY, W_HMM, W_FREE_E` | `1.0, 1.0, 2.0, 2.0, 1.0` | أوزان حساب درجة الإشارة `score` |
| `MIN_SCORE` | `-3` | الحد الأدنى لقبول الإشارة |
| `GAUGE_PERCENTILE_BUY / SELL` | `0.60` / `0.95` | مئينات فلتر حقل المقياس (تُطبّع أي قيمة `>1` بالقسمة على `100`) |
| `GAUGE_MIN_SAMPLES` | `500` | أدنى حجم مجمع لحساب عتبات `Gauge` |

### 12.2 المخاطرة، الرافعة، والهندسة السعرية
| المعامل | القيمة الافتراضية | الدور الدقيق |
|---|---|---|
| `CAPITAL_FLOOR` | `0.15` | أرضية بئر دريخليه (حاجز التنافر) |
| `PORTFOLIO_HEAT_MAX` | `0.10` | سقف المخاطرة الكلية عند الـ SL عبر كل المقاعد |
| `MIN_RISK_PER_TRADE / MAX_RISK_PER_TRADE` | `0.005` / `0.030` | حدود المخاطرة لكل صفقة (`0.5%–3.0%`) |
| `SLOT_MARGIN_CAP_ENABLED / BUFFER_FRAC` | `True` / `0.98` | تقسيم الهامش العادل على `maxcon` |
| `LEVERAGE_BASE / MIN / MAX` | `50.0` / `5` / `50` | الرافعة الابتدائية والحدان الأدنى والأقصى |
| `LIQ_SAFETY_MULT / LIQ_EMERGENCY_PROGRESS` | `1.5` / `0.7` | أمان مسافة التصفية وإغلاق الطوارئ |
| `MAX_ABS_NOTIONAL` | `200,000.0` | سقف الحجم الاسمي لكل صفقة بالدولار |
| `SL_REF_KAPPA / MIN_SIGMA / MAX_SIGMA` | `3.0` / `2.5` / `8.0` | معاملات `compute_geodesic_stop` بوحدة $\sigma_p$ |
| `MAX_SL_FRAC / SL_WIDEN_MULT / TP_MULT` | `0.015` / `1.5` / `5.0` | قصّ الوقف ومعامل الهدف |
| `MAKER_FEE / TAKER_FEE` | `0.0002` / `0.0005` | عمولتا Binance USDT-M VIP0 |
| `FUNDING_RATE_COST / INTERVAL_BARS` | `0.0001` / `8` | تكلفة التمويل كل `effective_bars(8)` شمعة |

### 12.3 الخروج، التنفيذ، والمزامنة الحية
| المعامل | القيمة الافتراضية | الدور الدقيق |
|---|---|---|
| `TRAIL_ENABLED / ACTIVATE_AT_R / DISTANCE` | `True` / `1.5` / `0.0015` | تفعيل التتبع عند `+1.5R` ومسافته الثابتة |
| `TRAIL_MIN_STEP / TRAIL_DYNAMIC` | `0.0005` / `True` | أقل تحسن لتحريك SL والتتبع الديناميكي |
| `PARTIAL_TP_ENABLED / R / PCT` | `True` / `1.5` / `0.60` | جني 60% من الحجم عند `+1.5R` |
| `APEX_ENABLED / KAPPA_PNL / ENERGY / ACCEL` | `True` / `0.0` / `0.5` / `0.3` | عتبات استنزاف الفعل `Apex` |
| `TOPO_DIV_THRESHOLD / MAX_HOLD_BARS` | `0.05` / `15` | عتبة التشتت الطوبولوجي وأقصى مدة احتفاظ |
| `PROTECTIVE_SL_USE_LIMIT / BUFFER / STRICT` | `True` / `0.002` / `True` | `STOP_LIMIT` بـ `20 bps` صارم + `Place-Before-Cancel` |
| `SL_LOCAL_BOUNDED_LIMIT / GRACE_S / ESC_MULT` | `True` / `6.0` / `2.5` | خروج SL المحلي بـ Limit وتصعيد Market عند `2.5*buf` أو `Liq>=45%` |
| `FILL_PENETRATION_BPS / MAKER_LOCK_SLOTS` | `1.5` / `True` | اختراق `Maker` وحجز المقاعد في الباكتيست |
| `LIVE_WAKE_DELAY_S / STRICT_ROLLOVER_GUARD` | `2.5` / `True` | انتظار الإغلاق بتوقيت الخادم ومنع تحليل `[-3]` |
| `LIVE_WS_KLINES_ENABLED / SINGLE_PASS_PER_BAR` | `True` / `True` | بث `WebSocket @kline` ومنع التتابع داخل نفس الشمعة |
| `LIVE_PARTIAL_WAIT_S / PO_MIN_ACCEPT_RATIO` | `30.0` / `0.01` | انتظار إكمال الامتلاء الجزئي وأدنى نسبة قبول |
| `MAKER_ICEBERG_USD / STEALTH_BPS / JITTER` | `0.0` / `0.0` / `False` | أدوات إخفاء `Maker` الاختيارية لرؤوس الأموال الكبيرة |

---

## 13. عقود وهياكل البيانات الموحدة (Data Schemas)

1. **`AssetData` (مخرجات `process_asset` لأصل واحد):**
   - السلاسل السعرية الرئيسية: `closes`, `highs`, `lows`, `volumes`, `timestamps` (`DatetimeIndex` UTC موحّد بالنانوثانية عند البحث عبر `_ts_ns`).
   - مصفوفات الفيزياء (بطول `len(closes) - N`): `X`, `sym_q`, `H`, `dH`, `d2H`, `E_therm`, `F`, `dF`, `C`, `V`, `h`, `score`, `KE`, `PE`, `ME`, `dKE`, `lya`, `tri`, `T_info`, `gauge_force`, `friction`, `delta_gap`, `geodesic_accel`.
   - سياق الأصل: `ema200`, `ema_accel`, `atr14`, `adv_usd`, `train_end`, `feat_start`, `km`, `dynamic_k`, `score_q95_train`.
   - الشموع الفرعية: `sub_highs`, `sub_lows`, `sub_closes` (بشكل `(n_bars, sub_per_main)`).

2. **`Signal` (إشارة دخول مولّدة عند إغلاق شمعة `close_idx`):**
   - `timestamp`, `symbol`, `action` (`"BUY" | "SELL"`), `price` (`tunnel_entry_p`), `sl`, `tp1`, `score`, `atr`, `close_idx`, `feat_idx`, `adv_usd`, `tri_val`, `dynamic_risk`, `T_info_val`, `dyn_sl_factor`, `entry_ref_price`, `entry_base_dip`.

3. **`PositionState` (الكائن الموحّد في الباكتيست والـ Live):**
   - الهوية والاتجاه: `symbol`, `action`, `entry`, `qty`, `sl`, `tp1`, `sl_dist_initial`, `leverage`, `mmr`, `liq_price_estimated`, `margin_used`.
   - تتبع الأداء: `entry_ts`, `entry_ci`, `current_ci`, `entry_sub_idx`, `mfe_frac`, `peak_price`, `_hi`, `_lo`, `partial_taken`, `partial_pnl`.
   - حالة الحماية والتعادل: `_be_esc_done`, `_be_orig_tp1`, `_be_low`, `_be_high`, `_prot_last_sl`, `_prot_last_tp`, `_broker_partial`, `_sl_first_hit_ts`, `_sl_unfilled_cnt`.

4. **`PendingOrder` (سجل الأمر المعلّق / الشبحي / الـ Iceberg):**
   - `order_id`, `order_uid`, `opp_id`, `sym`, `side`, `action`, `qty`, `price`, `orig_target`, `orig_sl_dist`, `orig_tp_dist`, `leverage`, `dyn_risk`, `placed_at`, `timeout_s`, `status` (`"open" | "shadow" | "closed" | "canceled"`), `filled`, `avg_price`, `execution_mode`, `is_sliced`, `is_iceberg`, `iceberg_queue`, `child_orders`.

---

## 14. التدفق التنفيذي الكامل خطوةً بخطوة (Execution Flows)

### 14.1 تدفق حلقة المحاكاة (`simulate_portfolio`)
1. تهيئة `capital = INITIAL_CAPITAL`, `peak_cap = capital`, `open_pos = {}`, `pending_bt_slots = {}`.
2. استدعاء `precompute_entry_fills()` لتحديد امتلاء `Maker` (مع اختراق `FILL_PENETRATION_BPS` ووسم `S1_MKT` عند الفجوة الأفضل) أو الدخول الفوري `Marketable` عند `first_bar = sig.close_idx + 1`.
3. لكل إشارة `sig` في `signals` (مرتبة زمنياً وتنازلياً حسب `score`):
   - **تقدم الزمن للمراكز المفتوحة:** لكل مركز في `open_pos`، حساب `toci = _ts_to_ci(ad, sig.timestamp)` (آمن بـ `ns`) وتشغيل `_advance()` على الشموع الفرعية `5m` ثم إغلاقات الشموع الرئيسية بعد `entry_ci`. إغلاق أي مركز تحقق له خروج وتسجيل `last_exit_ci`.
   - **تحرير مقاعد الـ `Maker` المنتهية:** إزالة أي رمز من `pending_bt_slots` تجاوز وقت انتهائه `<= _sig_eval_ep`.
   - **فحص القيود:** تكرار الرمز (`open_pos` أو `pending_bt_slots`)، حد التبريد، حد `MAX_CONCURRENT_ASSETS`، الارتباط.
   - **التحجيم والمخاطرة:** إذا `fill_info is None` ← حجز مقعد في `pending_bt_slots` (إن فُعّل) وتخطي؛ وإلا قصّ `sl_dist`، حساب `risk_frac` (المتنسقة بميزانية المحفظة و`dd_mult` وبئر دريخليه)، حساب `leverage` + `LiqGate`، تطبيق **سقف الهامش للمقعد (`Slot Margin Cap`)**، حساب الانزلاق، وتخزين `_margin_used` و`dynamic_risk` الفعلية.
4. عند نهاية البيانات: إكمال `_advance()` حتى آخر شمعة وإغلاق أي مركز متبقٍ بـ `EndOfData`.

### 14.2 تدفق حلقة التداول الحية (`run_live`)
1. **الإقلاع والتهيئة:**
   - تهيئة قفل النسخة (`fcntl`)، ومزامنة ساعة الخادم (`_check_time_sync` ← `_EXCH_CLOCK_OFFSET_S`)، وفحص `Kill Switch`.
   - استعادة الملفات الذرية (`symbol_meta`, `pending_orders` مع مزامنة `PO_MAX_WAIT_S`, `live_consumed_signals`, `open_pos_live` مع تسليح الأوامر الواقية فوراً وإزالة الأوامر اليتيمة).
   - جلب بيانات التاريخ (`fetch_all`) + `leverage_tiers`.
   - جلب الرصيد الحقيقي من البورصة (تجاهل `--capital` كلياً!)، تثبيت `live_c0` و`peak_cap_live` في `live_peak_<mode>.json`.
   - تشغيل بث `WebSocket @kline` (`_WS_KLINES`) وكاتب التدقيق غير الحاجز (`_AUDIT`).
2. **داخل الحلقة الدائمة (`while True`):**
   - **أ) الصيانة والإنذار:** فحص `Kill Switch`، ومزامنة الساعة كل ساعة، وإعادة تحميل الأسواق كل 6 ساعات، والتحديث الخلفي للـ KMeans/الكون (`_BG_REFRESH`, `_UNIV`).
   - **ب) مراقبة الأوامر المعلّقة والشبحية والـ Iceberg (`monitor_pending_orders`):**
     تحقق كل `5s` من الأوامر الشبحية (`shadow`)، وإعادة تعبئة شرائح الـ `Iceberg` الممتلئة، وإلغاء المتبقي الجزئي بعد `LIVE_PARTIAL_WAIT_S`، وترقية الممتلئ بالتوازي مع وضع `STOP_LIMIT` + `TAKE_PROFIT_MARKET`.
   - **ج) تحديث البيانات (`Phase 1 OHLCV`):**
     استهلاك الشموع المغلقة الجاهزة من `WebSocket` أولاً (`0ms`)؛ ثم جلب الباقي بـ `REST` متوازٍ؛ وإعادة محاولة بعد `1.2s` لأي رمز لم يصدر شمعته الجديدة بعد؛ وإدراج المتأخر في `_rollover_lagging_syms`.
   - **د) مراقبة المراكز المفتوحة (`open_pos_live`):**
     جلب التيكر الحي، مزامنة الكمية مع البورصة، تحديث القمم/القيعان، تحريك `Trailing SL` بآلية `Place-Before-Cancel`، فحص `BEEsc` على إغلاق الشمعة المغلقة، فحص `Apex` / `Topo-Div` / `Rescue` / `MaxHold` / `LiqProximity`، وعند `Emergency SL` انتظار مهلة البورصة (`6s`) ثم التنفيذ بـ `Bounded Limit` مع تصعيد `Market` عند الفجوة العنيفة فقط.
   - **هـ) بوابة ما قبل الاكتشاف (`Pre-Discovery Sweep`):**
     تشغيل `monitor_pending_orders(force_rest=True)` و`_process_deferred_signals()` وتحديث `effective_max` **قبل** البحث عن فرص جديدة.
   - **و) خط أنابيب الدخول المتوازي ذو المراحل الثلاث (`Phase 0 -> 1 -> 2 -> 3`):**
     تصفية سريعة ← قراءة متوازية (`OB`, تمويل, أوامر مفتوحة, مراكز) ← تخصيص حتمي بالذاكرة (`score`, `heat`, `Slot Margin Cap`, `_virtual_free`) ← إرسال متوازٍ (`Maker->Marketable` أو `Shadow/Iceberg/Jitter` أو `Marketable`) + حفظ دفعي واحد.
   - **ز) الاسترخاء والانتظار:** حفظ الحالة، تحديث `heartbeat`， والانتظار على `_WS_KLINES.wake_event` أو الاستيقاظ عند إغلاق الشمعة بتوقيت الخادم + `LIVE_WAKE_DELAY_S`.

---

## 15. حزمة الاختبارات الإلزامية قبل أي إطلاق (Verification Test Suite)

يجب أن تتضمن خطة البناء اختبارات آلية (`pytest`) تتحقق من النقاط التالية في كل تعديل:

1. **اختبار الوحدات الزمنية (`test_time_units`):** تمرير `DatetimeIndex` بدقة `ms` و`us` و`ns` إلى `_ts_to_ci` و`_align_subbars` والتأكد من مطابقة الفهارس تماماً وعدم عودة `len - 1` خطأً.
2. **اختبار السببية ومنع النظر للمستقبل (`test_no_lookahead`):** تعديل الأسعار بعد `t_k` والتأكد من ثبات `X[0..k]` و`KMeans` و`gauge_thr` و`build_signals` عند `t_k` دون أي تغيّر.
3. **اختبار قيد `--maxcon 1` (`test_maxcon_invariant`):** 60 إشارة على 3 عملات عبر 60 شمعة يجب ألا تفتح أكثر من صفقة واحدة متزامنة في أي لحظة.
4. **اختبار سقف الهامش (`test_slot_margin_cap`):** محفظة `$10,000` برافعة `5x` و`maxcon=8` ووقف `0.5%` تفتح الـ 8 صفقات جميعها بالتساوي دون أن يلتهم الأصل الأول كامل الهامش.
5. **اختبار الـ `STOP_LIMIT` والتصعيد (`test_bounded_sl`):** تأكيد استبدال الـ Trailing بترتيب `Place-Before-Cancel`، وتقييد الخروج المحلي بالـ `Limit`، وتفعيل `Market` فقط عند تجاوز `2.5 * buf` أو `LiqProgress >= 45%`.
6. **اختبار `Stealth Maker` (`test_iceberg_shadow_jitter`):** تأكيد إخفاء الـ `shadow` حتى دخول نطاق `bps`، وظهور شريحة واحدة فقط على الدفتر في الـ `Iceberg` مع إعادة التعبئة، وثبات مجموع الكمية مع `Jitter`.
7. **اختبار عزل `--capital` وتزامن الإغلاق (`test_live_cap_and_rollover`):** تأكيد تجاهل `--capital` في `live/testnet`، وتأكيد رفض تحليل `[-3]` عندما يتأخر إغلاق الشمعة على ساعة الخادم.
8. **اختبار التعافي بعد الانهيار (`test_crash_recovery`):** محاكاة إغلاق مفاجئ مع وجود مركز مفتوح وأمر معلّق وأمر يتيم على البورصة، والتأكد عند إعادة الإقلاع من تبنّي المركز اليتيم وتسليح SL/TP دون تكرار.
