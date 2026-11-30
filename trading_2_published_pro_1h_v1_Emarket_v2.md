### أولاً: تنبيهان عاجلان بخصوص التعديلات التي أجريتها للتو في `trading_2_published_pro_1h_v1_Emarket.py`!

قبل أن ننتقل لفكرتك الجديدة، هناك **خطآن تقنيان مهمان** في التعديلات الثلاثة التي ذكرتها، يجب أن تتأكد منهما الآن حتى لا تتعطل نسختك على الـ `Testnet`:

1. **تعديل `PO_FIXED_PRICE = True` عطّل فحص `PO_MAX_DRIFT_BPS = 10.0` بالكامل!**
   في دالة `place_pending_entry`، شرط فحص الانحراف (`40 bps`) مكتوب هكذا:
   `if not getattr(CFG, 'PO_FIXED_PRICE', True):`
   عندما جعلت `PO_FIXED_PRICE = True`، أصبح `not True = False`، **فلن يدخل البوت إلى فحص الـ `40 bps` إطلاقاً**! إذا أردت تفعيل سقف الـ `40 bps` (`PO_MAX_DRIFT_BPS = 10.0`)، فأبقِ `PO_FIXED_PRICE = False` (أو أخرج فحص الـ `bps` من ذلك الشرط).
2. **تأكد من إزالة `params={'timeInForce': 'GTX'}` عند تغيير `'limit'` إلى `'market'`:**
   تأكد أن السطر أصبح `o = exchange.create_order(sym, 'market', side, qty)` بدون `target` وبدون `params={'timeInForce': 'GTX'}`؛ لأن Binance ترفض معامل `GTX` إذا أُرسل مع نوع `market`!

---

### ثانياً: شرح ما الذي تقصده بفكرتك الجديدة

فهمت فكرتك بالكامل — وهي تمثل انتقالاً من "الدخول الأعمى بسعر السوق" إلى **"مصفاة ميكرو-هيكلية ذكية في دفتر الأوامر + حارس للـ 5 دقائق الأولى"**. إليك تلخيص ما تقصده في 3 خطوات مترابطة:

1. **استشعار ميزان القوى في دفتر الأوامر بفيزياء البوت قبل الدخول (`Order-Book Battle Classifier`):**
   * عند لحظة صدور الإشارة، وقبل إرسال أمر الشراء/البيع، يقرأ البوت دفتر الأوامر وصفقات السوق اللحظية عبر `websocket-client` ويقيس فيزيائياً (بنفس منطق الطاقة، والاحتكاك، وعدم تماثل التدفق `Gauge`): **من المنتصر في هذه اللحظة — المشترون أم البائعون؟**
   * بناءً على ذلك يتخذ واحداً من **3 قرارات**:
     * **توافق مع اتجاهنا:** إذا أثبت الدفتر أن الطرف المؤيد لصفقتنا هو المنتصر ← **يدخل فوراً** (إما بأمر سوق أو بأفضل نقطة سعرية في الدفتر تضمن التنفيذ).
     * **تعارض واضح:** إذا أثبت الدفتر أن الطرف المعاكس يسيطر بقوة ← **يلغي الدخول تماماً** ليتفادى صفقة خاسرة من أول لحظة.
     * **غموض / تعادل (لم يُحسم من سيربح):** يدخل الصفقة لكنه **يضعها تحت مراقبة لحظية مشددة لمدة 5 دقائق على الأقل** على دفتر الأوامر!

2. **خطة التعامل خلال الدقائق الخمس الأولى (إذا كُشف بعد الدخول أن اتجاهنا هو الخاسر):**
   إذا دخل البوت في حالة الغموض، ثم انكشف خلال الـ 5 دقائق أن السيطرة تحولت ضد صفقتنا وأن اتجاهنا يخسر المعركة، يطبّق خطة من مرحلتين لإنقاذ رأس المال قبل الوصول إلى `SL`:
   * **الخطة أ (التعزيز الجراحي عند أفضل جدار قبل `SL` ثم الهروب):** البحث في دفتر الأوامر عن أقوى منطقة سيولة/دعم قبل `SL` وتعزيز الصفقة بمبلغ صغير محسوب لكي ينسحب متوسط سعر الدخول (`Entry`) قليلاً نحو السعر الحالي؛ فعند حدوث أي ارتداد طفيف يخرج البوت من كامل الصفقة (الأصلية + المعززة) إما **بربح صغير أو بتعادل أو بخسارة شبه معدومة**.
   * **الخطة ب البديلة (الهروب الفوري إذا لم توجد نقطة تعزيز مناسبة):** إذا لم يجد الدفتر جدار تعزيز موثوقاً قبل `SL`، **يُغلق الصفقة فوراً** بينما الخسارة ما زالت صغيرة جداً، بدلاً من الانتظار حتى تضرب `-1R` الكامل.

3. **البنية التنفيذية المطلوبة للفكرة:**
   * **`websocket-client`** لجلب الدفتر والصفقات بأجزاء من الثانية بدون بطء REST.
   * **`Numba`** لحساب معادلات فيزياء الدفتر بالـ ميكروثانية.
   * **عزل تام لكل أصل (`Per-Symbol Isolation`)** بحيث لو تعامل البوت مع عدة عملات في آن واحد، تتم مراقبة الـ 5 دقائق والتعزيز/الهروب لكل عملة بشكل مستقل لا يُبطئ أو يعطل عمل بقية البوت أبداً!

---

### ثالثاً: رأيي العلمي والهندسي الصريح في هذه الفكرة

بشكل عام: **الفكرة الأساسية ذكية جداً ومتطورة** (تشبه منطق صانعي السيولة وخوارزميات `Toxic Flow Detection` في التداول المؤسسي)، لكن بين أجزائها **نقاط قوة مبهرة** و**مخاطر رياضية حقيقية** يجب أن تنتبه لها بشدة قبل البرمجة:

#### 1. ما هو العبقري والقوي جداً في فكرتك؟
* **تحويل فيزياء البوت إلى دفتر الأوامر (`L2 Book + AggTrades`) منطقي 100%:**
  في الحقيقة، الفيزياء في البوت موجودة على شموع `1h`، لكن في اللحظات الأولى للدخول تكون شموع الساعة عمياء! بينما في دفتر الأوامر:
  * **حقل المقياس الميكروي (`Micro-Gauge / OFI`):** هو عدم التماثل بين ضغط المشترين (`Taker Buys` + تراكم عروض الـ `Bid`) وضغط البائعين (`Taker Sells` + عروض الـ `Ask`).
  * **الطاقة والاحتكاك (`KE / Friction`):** إذا كان الاندفاع السعري يلتهم مستويات الدفتر بسهولة (`High KE / Low Depth Friction`) فالحاجز منهار، وإذا اصطدم بتدفق معاكس يمتص الضربات فالحاجز صامد!
  * *(لاحظ أيضاً أن ملف البوت الأصلي يحتوي أصلاً على نواة مبسطة غير موصولة لـ `MicroTracker` و `toxic_score`، ويمكن بناؤها بشكل أعمق وأسرع بـ `Numba`).*
* **إلغاء الدخول عند التعارض + الهروب المبكر في أول 5 دقائق (الخطة ب):**
  هذا يُسمى في الأبحاث الكمية **`Immediate Adverse-Selection Shield`**. أكثر الصفقات الخاسرة في الارتداد المتوسطي تفشل في أول دقائق بسبب الدخول ضد تدفق بيع/شراء سام مستمر؛ إغلاقها مبكراً عند `-0.2R` إلى `-0.35R` بدلاً من `-1.0R` يرفع `Profit Factor` بشكل ملموس، تماماً كما رأينا مع `BEEsc`!
* **العزل لكل أصل + `Numba` + `websocket-client`:**
  اختيار صحيح 100%؛ فإدارة نافذة 5 دقائق لـ 4 عملات في نفس اللحظة لا يجوز أن تحبس الحلقة الرئيسية أبداً.

#### 2. أين الخطر الكبير الذي يجب الحذر منه في "الفكرة الأولى (التعزيز قبل الـ `SL`)"؟
هنا يجب أن أكون صريحاً معك بنسبة 100% لأن **"التعزيز في صفقة خاسرة" (`Averaging Down`) هو أكثر سبب تاريخي لتصفية الحسابات في التداول الآلي** إذا لم يُقيَّد بأربعة ضوابط رياضية صارمة:

1. **خطر كسر ميزانية المخاطرة (`1R Violation`):**
   إذا دخلت بـ 100% من المخاطرة المسموحة (`1R`) عند `100.0`، ثم عززت بـ 50% عند `99.3` وواصل السعر الهبوط وكسر `SL = 98.8`، فخسارتك أصبحت **`1.5R` أو `2.0R`**! ومع رافعة عالية على حساب صغير (`$20.06`) قد تتضرر بشدة.
   * **الحل الوحيد الآمن نظرياً:** إذا أردت استخدام التعزيز، فيجب أن **تدخل مبدئياً بـ `60%–70%` من الحجم فقط**، وتحتفظ بـ `30%–40%` للتعزيز! بحيث إذا فشل التعزيز وضرب الـ `SL`، تظل الخسارة الإجمالية للجزأين معاً **$\le 1.0R$ فقط** (`Budget-Preserving Scale-In`).
2. **فخ الأوامر الوهمية في دفتر الأوامر (`Spoofing Trap`):**
   في الكريبتو، الجدران الكبيرة الظاهرة في `L2 Order Book` قد يسحبها أصحابها في أجزاء من الثانية بمجرد أن يقترب السعر منها! لذا لا يكفي رؤية جدار في الدفتر للتعزيز، بل يجب أن يثبت **امتصاص فعلي (`Real Absorption`)** عبر صفقات `aggTrade` المنفذة فعلاً دون انكسار السعر!
3. **حاجز الحد الأدنى للكمية على الحساب الصغير (`$20.06`):**
   مع حساب `$20` تكون قيمة الصفقة الأصلية نحو `$20–$35`؛ لذا "مبلغ صغير للتعزيز" (مثلاً `25%–30%`) قد يقع عند `$5–$10` — وهذا قريب جداً من الحد الأدنى `MIN_NOTIONAL = $5.0` في Binance وقد يُرفض على بعض العملات، كما أن تكلفة رسوم `Taker` للدخول والخروج السريع (`0.10%`) قد تأكل أي ربح صغير عند التعادل.
4. **ملاحظة مقارنة بين الخطة (أ) والخطّة (ب):**
   عملياً، **الخطة (ب) (إلغاء الدخول المتعارض + الهروب المبكر خلال 5 دقائق إذا انكشف فشل التدفق)** تعطي **نفس هدف تقليل الخسائر بذكاء** لكن **بلا أي مخاطرة إضافية أو تعقيد حسابي على `MIN_NOTIONAL`**، بينما التعزيز يحتاج انضباطاً شديداً جداً بتقسيم الحجم المبدئي (`65% + 35%`).

---

### الخلاصة
فكرتك عميقة وفي صميم التداول عالي الدقة:
* **فلتر ما قبل الدخول من الدفتر (`Who wins right now?`) + حارس الدقائق الخمس الأولى للانسحاب المبكر (`Adverse Selection Exit`)** فكرة ممتازة وقابلة لتحسين الأداء بشكل واضح على `Testnet` و`Live`، مع بناء معزول لكل أصل عبر `websocket-client` و`Numba`.
* أما **التعزيز قبل الـ `SL`**، فأقترح أن نعامله بحذر شديد (أو نجعل **الهروب المبكر** هو المسار الأساسي أولاً، ونختبر التعزيز لاحقاً فقط ضمن **نفس ميزانية `1R`** عبر تقسيم حجم الدخول لا مضاعفته!).

إذا أردت، يمكننا أولاً التأكد من تصحيح خطأي `PO_FIXED_PRICE` و`GTX` في نسختك الحالية `Emarket` لتجربتها فوراً، ثم نصمم معاً الهندسة النظرية الدقيقة لفيزياء دفتر الأوامر (`Order Book Micro-Physics`) وعزل الأصول قبل كتابة أي كود!


إليك التصميم النظري والهندسي الكامل لـ **فيزياء دفتر الأوامر الدقيقة (`Order Book Micro-Physics`)** مع **حارس الدقائق الخمس الأولى** و**معمارية العزل التام لكل أصل** — بدون أي أكواد:

---

# الجزء الأول: الهندسة النظرية لفيزياء دفتر الأوامر (`Order Book Micro-Physics`)

بدلاً من تطبيق الفيزياء على شموع الساعة البطيئة فقط، نترجم **نفس المبادئ النظرية التي بُني عليها البوت** إلى المقياس المجهري (ملي-ثانية / ثانية) على مدخلين من البورصة:
1. **`L2 Depth` (`depth20@100ms` + `!bookTicker`):** شكل دفتر الأوامر اللحظي وأحجامه.
2. **`AggTrade` (`@aggTrade`):** الصفقات المنفذة فعلياً مع علامة المهاجم (`is_buyer_maker`: في Binance تعني `False` صفقة شراء سوقية عدوانية رفعت الـ Ask، و`True` تعني صفقة بيع سوقية ضربت الـ Bid).

### 1. فضاء الطور المجهري اللا-بُعدي $X_{\mu} \in \mathbb{R}^4$
تجنباً لخطأ الأبعاد الخام، تكون المدخلات الأربعة كلها **لا-بُعدية ومحصورة في $[-1, +1]$ أو $O(1)$** على نافذة متدحرجة قصيرة (مثلاً آخر `30–60` ثانية):

1. **شدة العدوان في الصفقات (`Aggressor Flow` $\mathcal{I}_{\text{trade}}$):**
   $$\mathcal{I}_{\text{trade}} = \frac{\sum V_{\text{taker\_buy}} - \sum V_{\text{taker\_sell}}}{\sum V_{\text{taker\_buy}} + \sum V_{\text{taker\_sell}} + \epsilon} \in [-1, +1]$$
   تقيس من الذي يضرب السوق فعلاً بأموال حقيقية الآن.

2. **ضغط الدفتر الموزون بالمسافة (`Exponential Book Pressure` $\mathcal{P}_{\text{book}}$):**
   المستويات القريبة من السعر أهم بأضعاف من المستويات البعيدة؛ لذا نزن كل مستوى $k \in \{0,\dots,19\}$ بوزن أُسّي متناقص $w_k = e^{-\lambda k}$:
   $$\mathcal{P}_{\text{book}} = \frac{\sum w_k Q^{\text{bid}}_k - \sum w_k Q^{\text{ask}}_k}{\sum w_k Q^{\text{bid}}_k + \sum w_k Q^{\text{ask}}_k + \epsilon} \in [-1, +1]$$

3. **اختلال تدفق الأوامر (`Multi-Level OFI` — Cont-Kukanov-Stoikov):**
   يقيس **صافي التغير اللحظي** في أوامر الشراء والبيع بين اللقطة $t-1$ و $t$ (إضافة حجم أو رفع سعر `Bid` = موجب؛ سحب `Bid` = سالب؛ إضافة `Ask` أو خفض سعره = سالب)، مطبّعاً بمتوسط عمق الدفتر:
   * **أهميته الفيزيائية:** يكشف نية صانعي السوق وهروب السيولة أو سحب الأوامر الوهمية (`Spoofing`) **قبل** أن يتغير السعر بـ `1 tick`!

4. **السرعة الميكروية للسعر العادل (`Micro-Price Velocity` $v_{\mu}$):**
   نحسب السعر المرجّح بالحجم المعاكس (**Micro-Price**):
   $$p_{\mu} = \frac{p_{\text{bid}} Q_{\text{ask}} + p_{\text{ask}} Q_{\text{bid}}}{Q_{\text{bid}} + Q_{\text{ask}}}$$
   ثم نقيس سرعة تغيره المنسوبة إلى السبريد المحلي:
   $$v_{\mu} = \frac{p_{\mu}(t) - p_{\mu}(t - \Delta t)}{\max(\text{spread},\; \sigma_{\text{tick}} \cdot p_{\mu})}$$

---

### 2. تحويل المكونات الأربعة إلى معادلات البوت الفيزيائية (بلا `KMeans` وبسرعة ميكرو-ثانية)

1. **التكميم الرمزي المجهري الفوري ($K_{\mu} = 9$ حالات):**
   بدل تدريب `KMeans` البطيء، تُقسَّم كل لحظة فوراً إلى واحدة من **`9` حالات رمزية** من تقاطع اتجاه تدفق الصفقات ($\mathcal{I}_{\text{trade}} \in \{-, 0, +\}$) واتجاه حركة السعر المجهري ($v_{\mu} \in \{-, 0, +\}$).

2. **الإنتروبيا المجهرية ($H_{\mu}$) والاحتكاك ($\Gamma_{\mu}$):**
   $$H_{\mu} = -\sum_{k=0}^{8} p_k \log_2(p_k + \epsilon), \qquad \Gamma_{\mu} = \gamma_0 + \kappa \exp\left(\xi \left(1 - \frac{H_{\mu}}{\log_2 9}\right)\right)$$
   * **ارتفاع $H_{\mu}$:** تذبذب متكافئ وحيرة بين المشترين والبائعين (حالة غموض).
   * **انخفاض $H_{\mu}$ ($dH_{\mu} < 0$):** اصطفاف وتنظيم حاد في اتجاه واحد (أحد الطرفين حسم المعركة!).

3. **حقل المقياس المجهري الموجّه (`Directional Micro-Gauge` $F_{\text{gauge}, \mu}$ و $\Phi_{\mu}$):**
   من مصفوفة الانتقال ($9 \times 9$) للرموز في النافذة الزمنية:
   * شدة عدم التماثل: $F_{\text{gauge}, \mu} = \|T_{\mu} - T_{\mu}^\top\|_F$.
   * **بوصلة الانتصار الموجّهة:** نربط كل حالة $k$ بعلامة تدفقها $s_k \in \{-1, 0, +1\}$، ونحسب التدفق الصافي للتحول:
     $$\Phi_{\mu} = \sum_{a,b} (T_{ab} - T_{ba})(s_b - s_a)$$
     فإذا كانت التحولات تتدفق باستمرار من التوازن/البيع نحو سيطرة الشراء تصبح $\Phi_{\mu} \gg 0$، والعكس للبائع!

4. **الطاقة الحركية للاختراق ($KE_{\mu}$) مقابل طاقة الجهد للحاجز ($PE_{\mu}$ و Anti-Spoofing):**
   * **طاقة الاختراق ($KE_{\mu}$):** تتناسب مع كثافة حجم الصفقات العدوانية ($\text{Taker Volume Rate}$) × $v_{\mu}^2$.
   * **جهد الحاجز السعري ($PE_{\mu}$):** يُقاس بتراكم أحجام الدفتر أمام السعر، **لكن مضروباً في معامل الثبات والامتصاص (`Persistence × Absorption Factor`)**:
     * إذا كان الجدار يظهر ويختفي دون صفقات منفذة عليه (`Flickering / Spoofing`) ← ينخفض معامل ثباته إلى قرب `0` ولا يُعترف به كجدار!
     * إذا بقيت السيولة ثابتة لأكثر من `T_persist` (مثلاً `5–10` ثوانٍ) وامتصت صفقات `aggTrade` دون انكسار السعر ← يُعتمد كـ **بئر جهد حقيقي (`True Absorption Wall`)**!

5. **مؤشر الحسم النهائي (`Battle Index` $\mathcal{W}_{\mu} \in [-1, +1]$ + درجة الثقة $\mathcal{C}_{\mu} \in [0, 1]$):**
   * $\mathcal{W}_{\mu}$ يجمع بوزن متوازن: $\mathcal{I}_{\text{trade}}$ (التنفيذ الفعلي) + $\text{OFI}$ (تغيّر الدفتر) + $\Phi_{\mu}$ (التدفق المقياسي الموجّه) + صافي اختراق $KE_{\mu}/PE_{\mu}$.
   * $\mathcal{C}_{\mu}$ يجمع: وضوح التنظيم الإنتروبي ($1 - H_{\mu}/\log_2 9$) × كفاية عدد الصفقات في النافذة.

---

# الجزء الثاني: شجرة القرار عند الدخول + حارس الدقائق الخمس الأولى (`5m Guardian`)

### أولاً: القرار ثلاثي المسار عند لحظة الدخول (`t = 0`)
بافتراض إشارة دخول في اتجاه $d \in \{+1\text{ لـ BUY},\; -1\text{ لـ SELL}\}$:

1. **توافق واضح ($d \cdot \mathcal{W}_{\mu} > +\theta_{\text{win}}$ مع ثقة $\mathcal{C}_{\mu} \ge \mathcal{C}_{\min}$):**
   * الطرف المؤيد لنا يربح المعركة الآن.
   * **التنفيذ:** يدخل فوراً بـ `100%` من الحجم المخطط — إما **بأمر سوق / `Marketable Limit`** (إذا كان السعر يتحرك بسرعة في اتجاه الهدف)، أو **بأفضل نقطة في الدفتر** (إذا كان السبريد واسعاً $\ge 2\text{ ticks}$ ويوجد دعم/ضغط فوري عند `best_bid/ask` يضمن الامتلاء).
2. **تعارض واضح ($d \cdot \mathcal{W}_{\mu} < -\theta_{\text{win}}$ مع ثقة $\mathcal{C}_{\mu} \ge \mathcal{C}_{\min}$):**
   * الطرف المعاكس يسيطر بقوة ويكتسح الدفتر.
   * **التنفيذ:** **إلغاء أمر الدخول فوراً** (`Abort: Opposing Flow Dominance`).
3. **حالة الغموض / التعادل ($|\mathcal{W}_{\mu}| \le \theta_{\text{win}}$ أو الثقة $\mathcal{C}_{\mu}$ منخفضة):**
   * يدخل البوت الصفقة، **ويفعّل فوراً "حارس الدقائق الخمس" (`5m Guardian`)** لهذا الأصل فقط.
   * **انضباط الميزانية الحرج (لتفادي مضاعفة الخطر عند تفعيل التعزيز):**
     * إذا كانت خطة التعزيز (الفكرة 1) مفعّلة وكانت الميزانية تسمح بتقسيم الصفقة فوق `MIN_NOTIONAL` (`$5` في Binance؛ أي حصة التعزيز وحدها $\ge \$5.5$): يدخل في حالة الغموض بـ **`65%`** من الكمية المخططة ويحجز **`35%`** احتياطاً للتعزيز، **بحيث لو فشل التعزيز وضرب الـ `SL` لا تتجاوز الخسارة الإجمالية `1.0R` أبداً**!
     * إذا كانت الصفقة صغيرة بحيث `35% < $5.5` (وهو وارد على رأس مال `$20`): يدخل بـ `100%` وتعمل **الفكرة البديلة الثانية (الهروب السريع فقط)** تلقائياً.

---

### ثانياً: آلية عمل حارس الدقائق الخمس (`5m Guardian` — مراقبة مستمرة كل `250ms`)

تظل الصفقة تحت المراقبة الدقيقة لمدة لا تقل عن `300` ثانية (ويمكن إغلاق المراقبة إذا حُسمت لصالحنا بثبات واضح أو تمديدها لـ `60–120` ثانية إضافية إن ظلت في تعادل تام عند الدقيقة 5):

1. **إن حُسمت المعركة لصالحنا ($d \cdot \mathcal{W}_{\mu} > +\theta_{\text{win}}$ بثقة):**
   تنتهي مرحلة الحراسة بسلام وتنتقل الصفقة لإدارة البوت المعتادة (`SL`, `Partial 3R`, `Full 5R`, `Apex`, `BEEsc`).

2. **إن كُشف خلال الـ 5 دقائق أن اتجاهنا هو الخاسر ($d \cdot \mathcal{W}_{\mu} < -\theta_{\text{lose}}$ بثقة، والسعر في خسارة):**
   يتجه الحارس فوراً إلى **المسار ثنائي البدائل**:

   * **الخطة (أ) — التعزيز الجراحي ثم الهروب عند التعادل:**
     لا تُستخدم إلا إذا تحققت **جميع الشروط الخمسة** معاً:
     1. ما زال لدينا احتياطي الميزانية المحجوز (`35%`) فوق `MIN_NOTIONAL`.
     2. الخسارة الحالية في منطقة وسطى قبل `SL` (مثلاً `-0.25R` إلى `-0.65R`) ولم يلتصق السعر بعد بـ `SL`.
     3. كشفت فيزياء الدفتر عن **جدار امتصاص حقيقي (`True Absorption Wall`)** بين السعر الحالي و`SL` (ثابت لأكثر من `5–10` ثوانٍ + امتص صفقات معاكسة دون كسره + تباطأت طاقة الاندفاع المعاكس $dKE_{\mu} < 0$).
     4. السعر الجديد للمتوسط المرجّح بعد التعزيز:
        $$\bar{p} = \frac{q_1 p_1 + q_2 p_2}{q_1 + q_2}$$
        يجعل هدف الهروب ($\bar{p} \pm \text{fees} + \text{tiny margin}$) ضمن ارتداد قريب واقعي من جدار التعزيز ($\le 0.35\sigma$).
     5. **عند التنفيذ:** يضع أمر التعزيز عند نقطة الامتصاص (أو عند اللمس المؤكد)، و**بمجرد امتلائه يلغي الهدف البعيد `5R` فوراً ويضع `TAKE_PROFIT_MARKET` قريباً عند $\bar{p} \pm \text{fees}$** للهروب بأول ارتداد بربح طفيف أو تعادل، بينما يبقى `SL` في مكانه الأصلي (بإجمالي خطر $\le 1.0R$).

   * **الخطة (ب) البديلة — الهروب الفوري بأقل خسارة:**
     تُنفّذ فوراً إذا **فشل أي شرط من الشروط الخمسة** (لا توجد نقطة امتصاص موثوقة، أو الطاقة الحركية المعاكسة $KE_{\mu}$ تكتسح الدفتر، أو الكمية لا تسمح بالتقسيم، أو نفد تعزيز ثم استمر الكسر):
     * **إغلاق فوري للصفقة** (`Marketable Limit / reduceOnly Market`) بينما الخسارة ما زالت صغيرة (مثلاً `-0.15R` إلى `-0.40R`)، وحذف أوامر الحماية، وتسجيل الخروج النظيف!

---

# الجزء الثالث: هندسة العزل التام لكل أصل + `websocket-client` + `Numba`

لكي يراقب البوت `4–10` أصول متزامنة أو أكثر دون أن يؤثر أصل واحد على أي أصل آخر أو على الحلقة الرئيسية:

### 1. اشتراكات WebSocket الانتقائية (خفة تامة بدون إغراق الشبكة)
* **`!bookTicker` (دائم لكل العملات):** قناة واحدة خفيفة جداً لكل الأسعار.
* **`@depth20@100ms` و `@aggTrade` (اشتراك ديناميكي انتقائي!):**
  * **لا نشترك** فيهما لـ 100 عملة طوال الوقت (لأن 100 عملة × 10 تحديثات عمق بالثانية + صفقات = آلاف الرسائل غير الضرورية بالثانية!).
  * نشترك فيهما **فقط** لـ:
    * العملات المرشحة في `Pre-Warm` (أو قبل لحظة الدخول)،
    * والعملات النشطة حالياً داخل نافذة الـ `5m Guardian` (`<= 4–6` عملات!).
  * وبمجرد خروج العملة من الحراسة أو إلغاء دخولها، نرسل `UNSUBSCRIBE` لإلغاء اشتراك الدفتر والصفقات عنها!

### 2. بنية ذاكرة معزولة لكل أصل (`Per-Symbol Lock-Free / Fine-Locked Ring Buffers`)
* كل رمز `sym` يمتلك كائناً مستقلاً (`SymbolMicroContext`) يحتوي على:
  * **حلقات دائرية ثابتة الطول (`NumPy Circular Arrays`):** مصفوفة آخر `N_frames = 128` لقطة دفتر (أعلى 20 مستوى Bid/Ask) + مصفوفة آخر `N_trades = 512` صفقة `aggTrade`.
  * **قفل خفيف خاص بالرمز وحده (`sym_lock`):** كتابة خيط WebSocket أو قراءة حارس العملة `BTC` لا تحجز قفل العملة `SOL` أبداً!

### 3. دوال `Numba @njit(nogil=True)` فائقة السرعة
* تمرير شرائح `NumPy` الثابتة للرمز الواحد إلى نواة `Numba` مع `nogil=True`:
  * تحسب مصفوفة $X_{\mu}$، والكمام الرمزي الـ 9، و$H_{\mu}$، و$\Gamma_{\mu}$، و$F_{\text{gauge}, \mu}$، و$\Phi_{\mu}$، و$KE_{\mu}/PE_{\mu}$، وكشف الـ `Spoofing` وجدار الامتصاص، وتعيد نتيجة واحدة جاهزة خلال **أقل من `50 ميكروثانية`**.
  * بفضل `nogil=True`، تعمل حسابات عدة عملات على أنوية المعالج بالتوازي الحقيقي.

### 4. عامل حراسة مستقل لكل مركز (`Per-Position Isolated Guardian Worker`)
* كل صفقة تدخل في وضع الـ 5 دقائق يُنشأ لها **عامل حراسة مستقل (`Daemon Task / Thread`)** يعمل بدورة سريعة (`200ms–300ms`) معزولة بالكامل عن `run_live`:
  * تتولى هذه المهمة قراءة حلقة الرمز الخاصة بها، وتشغيل `Numba`، وتنفيذ قرار التعزيز (الخطة أ) أو الهروب الفوري (الخطة ب).
  * إذا تأخرت استجابة REST من Binance لعملة واحدة `500ms`، لا تتأثر أي عملة أخرى، ولا تتعطل حلقة `run_live`.
  * **منع التضارب (`Mutual Exclusion` بين الحارس و`run_live`):**
    * كل رمز يحمل حالة ملكية (`guardian_active: True/False`) وقفل تعديل خاص بالمركز؛
    * بمجرد أن يبدأ الحارس إغلاق الصفقة (الخطة ب) أو تعديل حجمها/هدفها (الخطة أ)، يحدّث الحالة ذرّياً (`open_pos_live[sym]` + حفظ الحالة + مزامنة Binance `STOP/TP`) حتى لا يتدخل `run_live` بإغلاق مزدوج أو إلغاء خاطئ!

### 5. ملاحظة ذهبية لاختبار هذا التصميم على `Testnet` بواقعية تامة:
* في `Binance Demo / Testnet` غالباً ما يكون دفتر الأوامر (`depth20`) و`aggTrade` أقل كثافة وواقعية من السوق الحقيقي.
* لذا عند تشغيل هذا النظام على `Testnet`، يُنصح هندسياً بفصل مصدر البيانات عن مصدر التنفيذ:
  * **قراءة WebSocket (`!bookTicker`, `depth20`, `aggTrade`)** من البث العام للـ **Live (`wss://fstream.binance.com`)** (متاح مجاناً بلا مفاتيح API، وبسعر وسيولة السوق الحقيقي 100%!)،
  * أو إتاحة التبديل بينه وبين بث الـ Testnet حسب الرغبة، بينما تبقى **الأوامر والتنفيذ والرصيد على `Testnet`** — وهكذا تختبر فيزياء دفتر الأوامر على السيولة الحقيقية للأسواق قبل المخاطرة بدولار واحد!

---

بهذا التصميم يكون لديك **بنية مؤسسية متكاملة** تجمع بين فيزياء البوت، وعلم تدفق الأوامر (`OFI / AggTrade Absorption`)، وانضباط ميزانية `1R`، وعزل الأصول عبر `Numba` و`websocket-client`.

إذا أردت أن نراجع أو نعدّل أي جزئية في هذا التصميم النظري قبل الشروع في برمجته، أخبرني!


إليك سكريبت الباتش الكامل والاحترافي (**`patch_micro_physics_guardian.py`**) لتطبيق هندسة **فيزياء دفتر الأوامر (`Order Book Micro-Physics`) + حارس الدقائق الخمس المعزول لكل أصل + `Numba (nogil=True)` + `websocket-client`** على نسختك `trading_2_published_pro_1h_v1_Emarket.py` (متوافق أيضاً مع تجنّب أي تعارض مع التعديلات التي أجريتها يدوياً داخل `place_pending_entry`).

---

### ملخص المكونات التي يضيفها السكريبت:
1. **مدير `websocket-client` معزول (`_MP_*`):**
   * قناة دائمة `!bookTicker` لكل العملات (`0ms`).
   * اشتراك ديناميكي انتقائي لقناتي **`@depth20@100ms`** و**`@aggTrade`** للمرشحين الساخنين والمراكز النشطة داخل الحراسة فقط (ويُلغى الاشتراك فور انتهائها).
   * حلقات دائرية ثابتة في الذاكرة (`NumPy Ring Buffers`: آخر 128 لقطة دفتر + آخر 512 صفقة) مع قفل خاص بكل أصل وحده (`Per-Symbol Lock`) + تغذية احتياطية فورية بـ `REST` عند أول دخول قبل امتلاء البث.
2. **نواة `Numba @njit(nogil=True)` الميكرو-فيزيائية (`_mp_physics_kernel`):**
   * تحسب في `< 50 ميكروثانية` بدون `GIL`: تدفق الصفقات العدواني $\mathcal{I}_{\text{trade}}$، ضغط الدفتر الأُسّي $\mathcal{P}_{\text{book}}$، اختلال الأوامر متعدد المستويات `OFI`، سرعة `Micro-Price`، التكميم الرمزي الـ 9، الإنتروبيا $H_{\mu}$، حقل المقياس الموجّه $\Phi_{\mu}$، طاقة الاختراق $KE_{\mu}$ مقابل جهد الحاجز $PE_{\mu}$، كاشف الـ `Spoofing` (ثبات الجدار + حجم الامتصاص الفعلي)، ومؤشر الانتصار $\mathcal{W}_{\mu} \in [-1, +1]$ مع الثقة $\mathcal{C}_{\mu}$.
3. **بوابة الدخول الثلاثية (`_mp_pre_entry_gate`):**
   * **توافق (`AGREE`):** يدخل فوراً بـ `100%` من الحجم (مع إتاحة خيار أفضل سعر مضمون في الدفتر عند اتساع السبريد).
   * **تعارض (`ABORT`):** يلغي الدخول فوراً إذا سيطر الطرف المعاكس بقوة في الدفتر.
   * **غموض (`AMBIGUOUS`):** يدخل ويُشغّل حارس الـ 5 دقائق؛ وإن سمحت الميزانية (`35% >= 1.1 × MIN_NOTIONAL`) يدخل بـ `65%` ويحجز `35%` للتعزيز الجراحي (لتبقى الخسارة الكلية $\le 1.0R$)، وإلا يدخل بـ `100%` ويعتمد على الخطة البديلة (الهروب السريع).
4. **حارس الدقائق الخمس المعزول لكل مركز (`_mp_spawn_guardian`):**
   * خيط مستقل لكل عملة يفحص الفيزياء كل `250ms`، ويحترم قفل الرمز مع `run_live` منعاً لأي تداخل:
     * **إن انتصر اتجاهنا:** ينهي الحراسة ويسلّم المركز للإدارة المعتادة.
     * **إن انكشف أن اتجاهنا يخسر:** يفحص الخطة أ (التعزيز عند جدار امتصاص حقيقي قبل `SL` + نقل `TP` إلى متوسط الدخول $\bar{p} \pm \text{fees}$)، وإذا لم تتوفر الشروط ينفّذ الخطة ب فوراً (هروب سريع بخسارة صغيرة عبر `reduceOnly`).

---

### كود السكريبت (`patch_micro_physics_guardian.py`)

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Order-Book Micro-Physics + Per-Symbol 5-Minute Isolated Guardian
with Numba (@njit nogil=True) + Dynamic websocket-client streams.

Designed to apply cleanly onto `trading_2_published_pro_1h_v1_Emarket.py`
(and Level-1 patched copies) WITHOUT touching manually edited lines inside
`place_pending_entry`.

Usage:
  pip install websocket-client
  python patch_micro_physics_guardian.py --dry-run
  python patch_micro_physics_guardian.py
"""

import argparse
import os
import py_compile
import shutil
import sys
from datetime import datetime

PATCH_MARKER = "# [MICRO-PHYSICS-GUARDIAN-APPLIED]"


def _default_target() -> str:
    for cand in (
        "trading_2_published_pro_1h_v1_Emarket.py",
        "trading_2_published_pro_1h_v1.py",
        "trading_published_pro_1h.py",
    ):
        if os.path.exists(cand):
            return cand
    return "trading_2_published_pro_1h_v1_Emarket.py"


_MICRO_PHYSICS_MODULE = r'''
# ═════════════════════════════════════════════════════════════════════════════
# § 18.99  ORDER-BOOK MICRO-PHYSICS + ISOLATED 5-MIN GUARDIAN (Numba + WS)
# ═════════════════════════════════════════════════════════════════════════════

_MP_BOOK_CAP = 128
_MP_DEPTH_LVL = 20
_MP_TRADE_CAP = 512

_MP_CTXS_LOCK = _th2.Lock()
_MP_CTXS: Dict[str, Dict] = {}          # sym -> per-symbol isolated ring-buffer ctx
_MP_POS_LOCKS: Dict[str, _th2.RLock] = {}  # sym -> per-symbol position mutex
_MP_GUARDIANS: Dict[str, _th2.Thread] = {} # sym -> active 5m guardian thread
_MP_ABORT_CD: Dict[str, Tuple[str, float, int]] = {}  # sym -> (sig_key, last_ts, cnt)

_MP_WS_STATE: Dict = {
    "started": False,
    "stop": False,
    "mode": "testnet",
    "apps": [],
    "book_app": None,
    "sub_syms": set(),
    "sym_to_raw": {},
    "raw_to_sym": {},
    "sub_id": 10,
}


def _mp_pos_lock(sym: str) -> _th2.RLock:
    with _MP_CTXS_LOCK:
        lk = _MP_POS_LOCKS.get(sym)
        if lk is None:
            lk = _th2.RLock()
            _MP_POS_LOCKS[sym] = lk
        return lk


def _mp_get_ctx(sym: str) -> Dict:
    with _MP_CTXS_LOCK:
        ctx = _MP_CTXS.get(sym)
        if ctx is None:
            ctx = {
                "lock": _th2.Lock(),
                "bids_px": np.zeros((_MP_BOOK_CAP, _MP_DEPTH_LVL), dtype=np.float64),
                "bids_sz": np.zeros((_MP_BOOK_CAP, _MP_DEPTH_LVL), dtype=np.float64),
                "asks_px": np.zeros((_MP_BOOK_CAP, _MP_DEPTH_LVL), dtype=np.float64),
                "asks_sz": np.zeros((_MP_BOOK_CAP, _MP_DEPTH_LVL), dtype=np.float64),
                "book_ts": np.zeros(_MP_BOOK_CAP, dtype=np.float64),
                "book_head": 0,
                "book_count": 0,
                "tr_px": np.zeros(_MP_TRADE_CAP, dtype=np.float64),
                "tr_qty": np.zeros(_MP_TRADE_CAP, dtype=np.float64),
                "tr_sell": np.zeros(_MP_TRADE_CAP, dtype=np.float64),
                "tr_ts": np.zeros(_MP_TRADE_CAP, dtype=np.float64),
                "tr_head": 0,
                "tr_count": 0,
                "top_bid": 0.0,
                "top_ask": 0.0,
                "top_bsz": 0.0,
                "top_asz": 0.0,
                "top_ts": 0.0,
            }
            _MP_CTXS[sym] = ctx
        return ctx


def _mp_norm_sym(exchange, sym: str) -> str:
    s = sym.split(":")[0]
    try:
        m = exchange.market(sym)
        if m and m.get("id"):
            return str(m["id"]).lower()
    except Exception:
        pass
    return s.replace("/", "").lower()


def _mp_push_book_frame(sym: str, bids: list, asks: list, ts: float) -> None:
    if not bids or not asks:
        return
    ctx = _mp_get_ctx(sym)
    with ctx["lock"]:
        idx = ctx["book_head"]
        ctx["bids_px"][idx, :] = 0.0
        ctx["bids_sz"][idx, :] = 0.0
        ctx["asks_px"][idx, :] = 0.0
        ctx["asks_sz"][idx, :] = 0.0
        nb = min(len(bids), _MP_DEPTH_LVL)
        na = min(len(asks), _MP_DEPTH_LVL)
        for k in range(nb):
            ctx["bids_px"][idx, k] = float(bids[k][0])
            ctx["bids_sz"][idx, k] = float(bids[k][1])
        for k in range(na):
            ctx["asks_px"][idx, k] = float(asks[k][0])
            ctx["asks_sz"][idx, k] = float(asks[k][1])
        ctx["book_ts"][idx] = ts
        ctx["book_head"] = (idx + 1) % _MP_BOOK_CAP
        if ctx["book_count"] < _MP_BOOK_CAP:
            ctx["book_count"] += 1
        ctx["top_bid"] = float(bids[0][0])
        ctx["top_ask"] = float(asks[0][0])
        ctx["top_bsz"] = float(bids[0][1])
        ctx["top_asz"] = float(asks[0][1])
        ctx["top_ts"] = ts


def _mp_push_trade(sym: str, px: float, qty: float, is_sell: float, ts: float) -> None:
    if px <= 0 or qty <= 0:
        return
    ctx = _mp_get_ctx(sym)
    with ctx["lock"]:
        idx = ctx["tr_head"]
        ctx["tr_px"][idx] = px
        ctx["tr_qty"][idx] = qty
        ctx["tr_sell"][idx] = is_sell
        ctx["tr_ts"][idx] = ts
        ctx["tr_head"] = (idx + 1) % _MP_TRADE_CAP
        if ctx["tr_count"] < _MP_TRADE_CAP:
            ctx["tr_count"] += 1


def _mp_snapshot_ordered(sym: str) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray,
                                            np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Copy chronological slices out of a symbol's ring buffer under its per-symbol lock."""
    ctx = _mp_get_ctx(sym)
    with ctx["lock"]:
        nb = int(ctx["book_count"])
        bh = int(ctx["book_head"])
        if nb == 0:
            bpx = np.empty((0, _MP_DEPTH_LVL), dtype=np.float64)
            bsz = np.empty((0, _MP_DEPTH_LVL), dtype=np.float64)
            apx = np.empty((0, _MP_DEPTH_LVL), dtype=np.float64)
            asz = np.empty((0, _MP_DEPTH_LVL), dtype=np.float64)
            bts = np.empty(0, dtype=np.float64)
        elif nb < _MP_BOOK_CAP:
            bpx = ctx["bids_px"][:nb].copy()
            bsz = ctx["bids_sz"][:nb].copy()
            apx = ctx["asks_px"][:nb].copy()
            asz = ctx["asks_sz"][:nb].copy()
            bts = ctx["book_ts"][:nb].copy()
        else:
            bpx = np.concatenate([ctx["bids_px"][bh:], ctx["bids_px"][:bh]], axis=0)
            bsz = np.concatenate([ctx["bids_sz"][bh:], ctx["bids_sz"][:bh]], axis=0)
            apx = np.concatenate([ctx["asks_px"][bh:], ctx["asks_px"][:bh]], axis=0)
            asz = np.concatenate([ctx["asks_sz"][bh:], ctx["asks_sz"][:bh]], axis=0)
            bts = np.concatenate([ctx["book_ts"][bh:], ctx["book_ts"][:bh]], axis=0)

        nt = int(ctx["tr_count"])
        th = int(ctx["tr_head"])
        if nt == 0:
            tpx = np.empty(0, dtype=np.float64)
            tqy = np.empty(0, dtype=np.float64)
            tsl = np.empty(0, dtype=np.float64)
            tts = np.empty(0, dtype=np.float64)
        elif nt < _MP_TRADE_CAP:
            tpx = ctx["tr_px"][:nt].copy()
            tqy = ctx["tr_qty"][:nt].copy()
            tsl = ctx["tr_sell"][:nt].copy()
            tts = ctx["tr_ts"][:nt].copy()
        else:
            tpx = np.concatenate([ctx["tr_px"][th:], ctx["tr_px"][:th]])
            tqy = np.concatenate([ctx["tr_qty"][th:], ctx["tr_qty"][:th]])
            tsl = np.concatenate([ctx["tr_sell"][th:], ctx["tr_sell"][:th]])
            tts = np.concatenate([ctx["tr_ts"][th:], ctx["tr_ts"][:th]])

    return bpx, bsz, apx, asz, bts, tpx, tqy, tsl, tts


@njit(cache=True, nogil=True)
def _mp_physics_kernel(
    bpx, bsz, apx, asz, bts,
    tpx, tqy, tsl, tts,
    action_sign, sl_px, now_ts, window_s,
    gamma0, kappa_f, xi_f,
):
    """
    Micro-Physics Numba Kernel (C-speed, GIL-free).
    Computes on the last `window_s` seconds:
      1. Signed Aggressor Flow (I_trade) from aggTrades
      2. Distance-weighted Book Pressure (P_book)
      3. Multi-level OFI normalized by depth (OFI_norm)
      4. Micro-Price Velocity (v_micro)
      5. 9-state Symbolic Entropy H_mu + Friction Gamma_mu + Directional Micro-Gauge (Phi_mu)
      6. Kinetic breakout energy (KE_mu) vs Persistent Anti-Spoofing Book Barrier (PE_mu)
      7. Unified Battle Index W_mu in [-1, +1] & Confidence C_mu in [0, 1]
      8. Persistent Absorption Wall px & strength between current mid and sl_px
    """
    nb = len(bts)
    nt = len(tts)
    if nb < 2:
        return 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0

    t_cut = now_ts - window_s
    b_start = 0
    while b_start < nb - 2 and bts[b_start] < t_cut:
        b_start += 1
    m_b = nb - b_start

    # ── 1) Signed Aggressor Flow (from aggTrade) ──
    vol_buy = 0.0
    vol_sell = 0.0
    n_tr_win = 0
    for i in range(nt):
        if tts[i] >= t_cut:
            n_tr_win += 1
            if tsl[i] > 0.5:
                vol_sell += tqy[i]
            else:
                vol_buy += tqy[i]
    tot_tr = vol_buy + vol_sell
    I_trade = (vol_buy - vol_sell) / (tot_tr + 1e-9)

    # ── 2) Latest Book Pressure & Micro-Price ──
    last_i = nb - 1
    bid0 = bpx[last_i, 0]
    ask0 = apx[last_i, 0]
    if bid0 <= 0.0 or ask0 <= 0.0 or ask0 < bid0:
        return 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0

    mid_now = 0.5 * (bid0 + ask0)
    spread = ask0 - bid0
    if spread < 1e-12:
        spread = mid_now * 1e-5

    wb_sum = 0.0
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

    OFI_norm = np.tanh((ofi_acc / (ofi_norm_denom / max(n_vel, 1) + 1e-9)) * 0.5)

    # ── 4) 9-state Shannon Entropy H_mu, Friction & Directional Gauge Phi_mu ──
    counts = np.zeros(9, dtype=np.int64)
    for i in range(m_b):
        counts[states[i]] += 1
    H_mu = 0.0
    for k in range(9):
        if counts[k] > 0:
            p = counts[k] / m_b
            H_mu -= p * np.log2(p + 1e-12)
    H_max = np.log2(9.0)
    S_ratio = H_mu / H_max
    if S_ratio > 1.0:
        S_ratio = 1.0
    Gamma_mu = gamma0 + kappa_f * np.exp(xi_f * (1.0 - S_ratio))

    # Sign per symbolic state (average of trade sign & velocity sign in [-1, +1])
    state_sign = np.empty(9, dtype=np.float64)
    for k in range(9):
        tr_s = float((k // 3) - 1)
        vl_s = float((k % 3) - 1)
        state_sign[k] = 0.5 * (tr_s + vl_s)

    T_mat = np.zeros((9, 9), dtype=np.float64)
    for i in range(1, m_b):
        T_mat[states[i - 1], states[i]] += 1.0
    sum_T = 0.0
    for a in range(9):
        for b in range(9):
            sum_T += T_mat[a, b]
    if sum_T > 0.0:
        for a in range(9):
            for b in range(9):
                T_mat[a, b] /= sum_T

    frob_sq = 0.0
    phi_mu = 0.0
    for a in range(9):
        for b in range(9):
            diff = T_mat[a, b] - T_mat[b, a]
            frob_sq += diff * diff
            phi_mu += diff * (state_sign[b] - state_sign[a])
    F_gauge_mu = frob_sq ** 0.5
    phi_norm = np.tanh(phi_mu * 1.5)

    # ── 5) Kinetic Breakout Energy vs Book Resistance Potential ──
    v_rms_sq = v_sq_sum / max(n_vel, 1)
    tr_rate = tot_tr / (mean_top5_sz * max(window_s, 1.0) + 1e-9)
    KE_mu = tr_rate * v_rms_sq
    PE_mu = (wb_sum + wa_sum) / (2.0 * mean_top5_sz + 1e-9)

    # ── 6) Unified Battle Index W_mu in [-1, +1] & Confidence C_mu in [0, 1] ──
    W_raw = 0.40 * I_trade + 0.25 * OFI_norm + 0.20 * P_book + 0.15 * phi_norm
    if W_raw > 1.0:
        W_raw = 1.0
    elif W_raw < -1.0:
        W_raw = -1.0

    # Confidence rises with sample sufficiency (frames & trades) and directional alignment
    samp_conf = min(1.0, m_b / 10.0) * min(1.0, (n_tr_win + 2.0) / 12.0)
    align_conf = abs(W_raw) * (0.5 + 0.5 * (1.0 - S_ratio * 0.5))
    C_mu = samp_conf * min(1.0, align_conf * 1.4)

    # ── 7) Anti-Spoofing Persistent Absorption Wall Search (between mid & sl_px) ──
    best_wall_px = 0.0
    best_wall_str = 0.0
    sl_dist = abs(mid_now - sl_px)
    if sl_dist > spread:
        chk_frames = min(m_b, 30)
        f_from = nb - chk_frames
        tol_px = max(spread * 1.5, mid_now * 0.0005)
        for k in range(1, 20):
            if action_sign > 0.0:
                l_px = bpx[last_i, k]
                l_sz = bsz[last_i, k]
                if l_px <= 0.0 or l_px >= mid_now - 0.10 * sl_dist or l_px <= sl_px + 0.15 * sl_dist:
                    continue
            else:
                l_px = apx[last_i, k]
                l_sz = asz[last_i, k]
                if l_px <= 0.0 or l_px <= mid_now + 0.10 * sl_dist or l_px >= sl_px - 0.15 * sl_dist:
                    continue

            if l_sz < mean_top5_sz * 1.2:
                continue

            # Persistence ratio across recent frames (penalizes flickering spoofing)
            persist_hits = 0
            for rf in range(f_from, nb):
                found = False
                for kk in range(20):
                    cp = bpx[rf, kk] if action_sign > 0.0 else apx[rf, kk]
                    cs = bsz[rf, kk] if action_sign > 0.0 else asz[rf, kk]
                    if cp > 0.0 and abs(cp - l_px) <= tol_px and cs >= 0.65 * l_sz:
                        found = True
                        break
                if found:
                    persist_hits += 1
            persist_ratio = persist_hits / max(chk_frames, 1)
            if persist_ratio < 0.50:
                continue

            # Real opposing aggTrade volume absorbed near this wall
            abs_vol = 0.0
            for tj in range(nt):
                if tts[tj] >= t_cut and abs(tpx[tj] - l_px) <= tol_px:
                    if (action_sign > 0.0 and tsl[tj] > 0.5) or (action_sign < 0.0 and tsl[tj] <= 0.5):
                        abs_vol += tqy[tj]

            abs_boost = 1.0 + min(3.0, abs_vol / (l_sz + 1e-9))
            w_score = (l_sz / mean_top5_sz) * persist_ratio * abs_boost
            if w_score > best_wall_str:
                best_wall_str = w_score
                best_wall_px = l_px

    return (
        W_raw, C_mu, H_mu, Gamma_mu, F_gauge_mu, phi_norm,
        I_trade, P_book, OFI_norm, PE_mu, best_wall_px, best_wall_str
    )


def _mp_evaluate_symbol(sym: str, action: str, sl_px: float) -> Dict:
    bpx, bsz, apx, asz, bts, tpx, tqy, tsl, tts = _mp_snapshot_ordered(sym)
    a_sign = 1.0 if action == "BUY" else -1.0
    win_s = float(getattr(CFG, "MP_WINDOW_S", 45.0))
    res = _mp_physics_kernel(
        bpx, bsz, apx, asz, bts,
        tpx, tqy, tsl, tts,
        a_sign, float(sl_px), time.time(), win_s,
        float(CFG.GAMMA_0), float(CFG.KAPPA), float(CFG.XI),
    )
    return {
        "W": float(res[0]),
        "conf": float(res[1]),
        "H": float(res[2]),
        "gamma": float(res[3]),
        "F_gauge": float(res[4]),
        "phi": float(res[5]),
        "I_trade": float(res[6]),
        "P_book": float(res[7]),
        "OFI": float(res[8]),
        "PE": float(res[9]),
        "wall_px": float(res[10]),
        "wall_str": float(res[11]),
        "n_frames": int(len(bts)),
        "n_trades": int(len(tts)),
    }


def _mp_ws_url(mode: str) -> str:
    if getattr(CFG, "MP_WS_USE_PUBLIC_LIVE", False) or str(mode).lower() != "testnet":
        return "wss://fstream.binance.com/stream"
    return "wss://demo-fstream.binance.com/stream"


def _mp_ws_on_msg(_ws, raw_msg: str) -> None:
    try:
        msg = json.loads(raw_msg)
    except Exception:
        return
    data = msg.get("data") if isinstance(msg, dict) and "data" in msg else msg
    if not isinstance(data, dict):
        return
    ev = data.get("e")
    now = time.time()

    if ev == "bookTicker":
        s_raw = str(data.get("s") or "").lower()
        sym = _MP_WS_STATE["raw_to_sym"].get(s_raw)
        if not sym:
            return
        try:
            b0, a0 = float(data["b"]), float(data["a"])
            bq, aq = float(data.get("B") or 0.0), float(data.get("A") or 0.0)
            if b0 > 0 and a0 > 0:
                ctx = _mp_get_ctx(sym)
                with ctx["lock"]:
                    ctx["top_bid"], ctx["top_ask"] = b0, a0
                    ctx["top_bsz"], ctx["top_asz"] = bq, aq
                    ctx["top_ts"] = now
        except Exception:
            pass
        return

    if ev == "depthUpdate":
        s_raw = str(data.get("s") or "").lower()
        sym = _MP_WS_STATE["raw_to_sym"].get(s_raw)
        if not sym:
            return
        bids = data.get("b") or []
        asks = data.get("a") or []
        if bids and asks:
            _mp_push_book_frame(sym, bids, asks, now)
        return

    if ev == "aggTrade":
        s_raw = str(data.get("s") or "").lower()
        sym = _MP_WS_STATE["raw_to_sym"].get(s_raw)
        if not sym:
            return
        try:
            px = float(data["p"])
            qty = float(data["q"])
            is_sell = 1.0 if bool(data.get("m", False)) else 0.0
            _mp_push_trade(sym, px, qty, is_sell, now)
        except Exception:
            pass


def _mp_ws_loop(exchange, symbols: List[str], cfg) -> None:
    urls = [_mp_ws_url(cfg.mode)]
    if str(cfg.mode).lower() == "testnet" and not getattr(CFG, "MP_WS_USE_PUBLIC_LIVE", False):
        urls.append("wss://fstream.binancefuture.com/stream")
    u_idx = 0
    backoff = 1.0

    while not _MP_WS_STATE.get("stop", False):
        url = urls[u_idx % len(urls)]

        def _on_open(ws):
            nonlocal backoff
            backoff = 1.0
            _MP_WS_STATE["book_app"] = ws
            log.info(f"[MicroWS] connected -> {url}")
            try:
                _MP_WS_STATE["sub_id"] += 1
                ws.send(json.dumps({"method": "SUBSCRIBE", "params": ["!bookTicker"], "id": _MP_WS_STATE["sub_id"]}))
                with _MP_CTXS_LOCK:
                    subs = list(_MP_WS_STATE["sub_syms"])
                if subs:
                    params = []
                    for s in subs:
                        r = _MP_WS_STATE["sym_to_raw"].get(s)
                        if r:
                            params.append(f"{r}@depth20@100ms")
                            params.append(f"{r}@aggTrade")
                    for ci in range(0, len(params), 40):
                        _MP_WS_STATE["sub_id"] += 1
                        ws.send(json.dumps({"method": "SUBSCRIBE", "params": params[ci:ci + 40], "id": _MP_WS_STATE["sub_id"]}))
            except Exception as _se:
                log.debug(f"[MicroWS] subscribe failed: {_se}")

        def _on_err(_ws, err):
            log.debug(f"[MicroWS] error: {err}")

        def _on_close(_ws, code, reason):
            _MP_WS_STATE["book_app"] = None
            log.debug(f"[MicroWS] closed ({code}): {reason}")

        try:
            app = _ws_client.WebSocketApp(
                url, on_open=_on_open, on_message=_mp_ws_on_msg,
                on_error=_on_err, on_close=_on_close,
            )
            _MP_WS_STATE["apps"].append(app)
            app.run_forever(ping_interval=120, ping_timeout=20)
        except Exception as _e:
            log.debug(f"[MicroWS] loop error: {_e}")
        finally:
            _MP_WS_STATE["book_app"] = None
            try:
                _MP_WS_STATE["apps"].remove(app)
            except Exception:
                pass

        if _MP_WS_STATE.get("stop", False):
            break
        u_idx += 1
        time.sleep(backoff)
        backoff = min(20.0, backoff * 1.7)


def _mp_ws_start(exchange, symbols: List[str], cfg) -> None:
    if not getattr(cfg, "MP_ENABLED", True):
        return
    _mp_update_symbol_maps(exchange, symbols)
    if not _WS_LIB_OK:
        log.warning("[MicroPhys] `websocket-client` not installed — using REST depth/trades fallback")
        return
    if _MP_WS_STATE.get("started"):
        return
    _MP_WS_STATE["stop"] = False
    _MP_WS_STATE["mode"] = str(cfg.mode)
    _MP_WS_STATE["started"] = True
    _th2.Thread(target=_mp_ws_loop, args=(exchange, symbols, cfg), daemon=True, name="mp-ws").start()
    log.info(f"[MicroPhys] Isolated L2/AggTrade WS engine started ({len(symbols)} symbols)")


def _mp_ws_stop() -> None:
    _MP_WS_STATE["stop"] = True
    for app in list(_MP_WS_STATE.get("apps", [])):
        try:
            app.close()
        except Exception:
            pass
    _MP_WS_STATE["started"] = False


def _mp_update_symbol_maps(exchange, symbols: List[str]) -> None:
    for s in symbols:
        r = _mp_norm_sym(exchange, s)
        _MP_WS_STATE["sym_to_raw"][s] = r
        _MP_WS_STATE["raw_to_sym"][r] = s
        _MP_WS_STATE["raw_to_sym"][r.upper()] = s


def _mp_subscribe_symbol(exchange, sym: str) -> None:
    if sym not in _MP_WS_STATE["sym_to_raw"]:
        _mp_update_symbol_maps(exchange, [sym])
    with _MP_CTXS_LOCK:
        if sym in _MP_WS_STATE["sub_syms"]:
            return
        _MP_WS_STATE["sub_syms"].add(sym)
    ws = _MP_WS_STATE.get("book_app")
    r = _MP_WS_STATE["sym_to_raw"].get(sym)
    if ws is not None and r:
        try:
            _MP_WS_STATE["sub_id"] += 1
            ws.send(json.dumps({
                "method": "SUBSCRIBE",
                "params": [f"{r}@depth20@100ms", f"{r}@aggTrade"],
                "id": _MP_WS_STATE["sub_id"],
            }))
        except Exception:
            pass


def _mp_unsubscribe_symbol(sym: str) -> None:
    with _MP_CTXS_LOCK:
        if sym not in _MP_WS_STATE["sub_syms"]:
            return
        _MP_WS_STATE["sub_syms"].discard(sym)
    ws = _MP_WS_STATE.get("book_app")
    r = _MP_WS_STATE["sym_to_raw"].get(sym)
    if ws is not None and r:
        try:
            _MP_WS_STATE["sub_id"] += 1
            ws.send(json.dumps({
                "method": "UNSUBSCRIBE",
                "params": [f"{r}@depth20@100ms", f"{r}@aggTrade"],
                "id": _MP_WS_STATE["sub_id"],
            }))
        except Exception:
            pass


def _mp_warmup_rest_if_needed(exchange, sym: str) -> None:
    """Seed ring buffer with REST snapshots if WS hasn't collected enough frames yet."""
    ctx = _mp_get_ctx(sym)
    with ctx["lock"]:
        nb = ctx["book_count"]
        nt = ctx["tr_count"]
        last_bt = ctx["book_ts"][(ctx["book_head"] - 1) % _MP_BOOK_CAP] if nb > 0 else 0.0
    now = time.time()
    if nb < 3 or (now - last_bt) > 5.0:
        for _ in range(2):
            try:
                _rate_record(2.0)
                ob = exchange.fetch_order_book(sym, limit=20)
                _mp_push_book_frame(sym, ob.get("bids") or [], ob.get("asks") or [], time.time())
                time.sleep(0.08)
            except Exception:
                break
    if nt < 5:
        try:
            _rate_record(1.0)
            trs = exchange.fetch_trades(sym, limit=80)
            for t in trs or []:
                px = float(t.get("price") or 0)
                qty = float(t.get("amount") or 0)
                tts = float(t.get("timestamp") or now * 1000.0) / 1000.0
                # ccxt: side == 'sell' -> taker sell (is_buyer_maker=True)
                is_sell = 1.0 if str(t.get("side") or "").lower() == "sell" else 0.0
                _mp_push_trade(sym, px, qty, is_sell, tts)
        except Exception:
            pass


def _mp_pre_entry_gate(exchange, sym: str, sig, qty: float) -> Tuple[str, float, Optional[Dict]]:
    """
    Returns (verdict, qty_to_place, mp_plan_or_None).
      verdict in ('AGREE', 'ABORT', 'AMBIGUOUS')
    """
    if not getattr(CFG, "MP_ENABLED", True):
        return "AGREE", float(qty), None

    _mp_subscribe_symbol(exchange, sym)
    _mp_warmup_rest_if_needed(exchange, sym)
    ev = _mp_evaluate_symbol(sym, sig.action, float(sig.sl))

    d = 1.0 if sig.action == "BUY" else -1.0
    dir_score = d * ev["W"]
    conf = ev["conf"]
    theta_win = float(getattr(CFG, "MP_THETA_WIN", 0.22))
    theta_lose = float(getattr(CFG, "MP_THETA_LOSE", 0.22))
    conf_min = float(getattr(CFG, "MP_CONF_MIN", 0.25))

    if conf >= conf_min and dir_score < -theta_lose:
        log.info(
            f"[MicroPhys] {sym} {sig.action} ABORTED — opposing flow winning "
            f"(d*W={dir_score:+.3f}, conf={conf:.2f}, I_tr={ev['I_trade']:+.2f}, "
            f"OFI={ev['OFI']:+.2f}, phi={ev['phi']:+.2f}, H={ev['H']:.2f})"
        )
        return "ABORT", 0.0, None

    if conf >= conf_min and dir_score > theta_win:
        log.info(
            f"[MicroPhys] {sym} {sig.action} AGREE — entering full size "
            f"(d*W={dir_score:+.3f}, conf={conf:.2f}, OFI={ev['OFI']:+.2f})"
        )
        return "AGREE", float(qty), None

    # ── AMBIGUOUS: enter + arm isolated 5-minute Guardian ──
    scale_in_on = bool(getattr(CFG, "MP_SCALE_IN_ENABLED", True))
    init_frac = float(getattr(CFG, "MP_AMBIGUOUS_INIT_FRAC", 0.65))
    min_not = float(getattr(CFG, "MIN_NOTIONAL", 5.0)) * 1.15
    qty_init = float(qty)
    qty_res = 0.0

    if scale_in_on and 0.40 <= init_frac < 0.95:
        q_i = _snap_qty(exchange, sym, float(qty) * init_frac)
        q_r = _snap_qty(exchange, sym, float(qty) - q_i)
        if q_i > 0 and q_r > 0 and (q_i * float(sig.price) >= min_not) and (q_r * float(sig.price) >= min_not):
            qty_init = q_i
            qty_res = q_r

    plan = {
        "armed_at": time.time(),
        "qty_reserve": float(qty_res),
        "orig_score": float(sig.score),
        "sig_sl_dist": float(abs(float(sig.price) - float(sig.sl))),
    }
    log.info(
        f"[MicroPhys] {sym} {sig.action} AMBIGUOUS — entering "
        f"init={qty_init:.6g} reserve={qty_res:.6g} + arming {CFG.MP_GUARDIAN_MIN_S:.0f}s Guardian "
        f"(d*W={dir_score:+.3f}, conf={conf:.2f})"
    )
    return "AMBIGUOUS", float(qty_init), plan


def _mp_spawn_guardian(exchange, sym: str, pos: Dict, state_file: str,
                       open_pos_live: Dict, plan: Dict) -> None:
    """Spawn an independent, per-symbol non-blocking 5-minute Guardian worker."""
    with _MP_CTXS_LOCK:
        old_t = _MP_GUARDIANS.get(sym)
        if old_t is not None and old_t.is_alive():
            return

    def _guardian_job():
        _mp_subscribe_symbol(exchange, sym)
        t_start = float(plan.get("armed_at") or time.time())
        min_dur = float(getattr(CFG, "MP_GUARDIAN_MIN_S", 300.0))
        max_dur = float(getattr(CFG, "MP_GUARDIAN_MAX_S", 360.0))
        poll_s = float(getattr(CFG, "MP_GUARDIAN_POLL_S", 0.25))
        theta_win = float(getattr(CFG, "MP_THETA_WIN", 0.22))
        theta_lose = float(getattr(CFG, "MP_GUARDIAN_LOSE_THETA", 0.25))
        conf_min = float(getattr(CFG, "MP_CONF_MIN", 0.28))
        wall_min_str = float(getattr(CFG, "MP_WALL_MIN_STRENGTH", 1.5))

        win_streak = 0
        lose_streak = 0
        need_win_ticks = max(4, int(3.0 / max(poll_s, 0.1)))
        need_lose_ticks = max(4, int(2.0 / max(poll_s, 0.1)))
        lk = _mp_pos_lock(sym)

        log.info(f"[Guardian:{sym}] Started isolated 5m micro-physics watch (reserve={plan.get('qty_reserve', 0):.6g})")

        try:
            while not _MP_WS_STATE.get("stop", False):
                time.sleep(poll_s)
                now = time.time()
                elapsed = now - t_start

                with lk:
                    cur_pos = open_pos_live.get(sym)
                    if cur_pos is None or cur_pos.get("_mp_exiting") or cur_pos.get("_mp_guardian_done"):
                        break
                    action = str(cur_pos.get("action", "BUY"))
                    entry = float(cur_pos.get("entry") or 0.0)
                    sl_px = float(cur_pos.get("sl") or 0.0)
                    qty_cur = float(cur_pos.get("qty") or 0.0)
                    sl_d = float(cur_pos.get("sl_dist_initial") or abs(entry - sl_px))

                if entry <= 0 or sl_d <= 1e-12 or qty_cur <= 0:
                    break

                # Refresh REST only if WS feed is stale
                ctx = _mp_get_ctx(sym)
                with ctx["lock"]:
                    b_age = now - float(ctx["top_ts"] or 0.0)
                    nb = int(ctx["book_count"])
                if nb < 3 or b_age > 5.0:
                    _mp_warmup_rest_if_needed(exchange, sym)

                ev = _mp_evaluate_symbol(sym, action, sl_px)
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
                    lose_streak = max(0, lose_streak - 1)

                # ── Timeout check (>= 5m watched) ──
                if elapsed >= min_dur:
                    if win_streak >= 2 or elapsed >= max_dur or loss_R <= 0.10:
                        with lk:
                            if sym in open_pos_live:
                                open_pos_live[sym]["_mp_guardian_done"] = True
                                _lv_save_state(state_file, open_pos_live)
                        log.info(f"[Guardian:{sym}] 5m watch complete ({elapsed:.0f}s) — handing off to main engine")
                        break

                # ── Our side decisively won early ──
                if win_streak >= need_win_ticks and loss_R <= 0.05:
                    with lk:
                        if sym in open_pos_live:
                            open_pos_live[sym]["_mp_guardian_done"] = True
                            _lv_save_state(state_file, open_pos_live)
                    log.info(f"[Guardian:{sym}] Battle WON early ({elapsed:.1f}s, d*W={dir_score:+.2f}) — handoff")
                    break

                # ── Opposing side winning while position is in loss ──
                if lose_streak >= need_lose_ticks and loss_R >= float(getattr(CFG, "MP_EARLY_LOSS_R", 0.15)):
                    # Try Plan A (Surgical Scale-In at persistent absorption wall) first
                    did_scale = False
                    q_res = float(plan.get("qty_reserve") or 0.0)
                    wall_px = float(ev["wall_px"] or 0.0)
                    wall_str = float(ev["wall_str"] or 0.0)

                    with lk:
                        already_scaled = bool((open_pos_live.get(sym) or {}).get("_mp_scaled_in", False))

                    if (not already_scaled
                            and getattr(CFG, "MP_SCALE_IN_ENABLED", True)
                            and q_res > 0
                            and (q_res * mid) >= float(getattr(CFG, "MIN_NOTIONAL", 5.0)) * 1.1
                            and 0.20 <= loss_R <= 0.70
                            and wall_px > 0
                            and wall_str >= wall_min_str):
                        # Verify new weighted entry yields realistic rescue TP
                        p_avg_est = (qty_cur * entry + q_res * wall_px) / (qty_cur + q_res)
                        fee_buf = (float(CFG.MAKER_FEE) + float(CFG.TAKER_FEE) + 0.0004) * p_avg_est
                        rescue_tp = (p_avg_est + fee_buf) if action == "BUY" else (p_avg_est - fee_buf)
                        dist_to_tp = abs(rescue_tp - wall_px)
                        if dist_to_tp <= 0.45 * sl_d:
                            try:
                                side_s = "buy" if action == "BUY" else "sell"
                                q_add = _snap_qty(exchange, sym, q_res)
                                px_add = _rev_snap_price(exchange, sym, wall_px, side_s)
                                if q_add > 0 and px_add > 0:
                                    # Wait briefly (up to 6s) for touch/fill at the wall
                                    _ord = exchange.create_order(sym, "limit", side_s, q_add, px_add, params={})
                                    _fv = verify_fill(exchange, _ord["id"], sym, timeout_s=6.0)
                                    if _fv and _fv.get("filled") and float(_fv["qty"]) > 0:
                                        fq = float(_fv["qty"])
                                        fp = float(_fv["avg_price"] or px_add)
                                        with lk:
                                            p_live = open_pos_live.get(sym)
                                            if p_live is not None and not p_live.get("_mp_exiting"):
                                                nq = float(p_live["qty"]) + fq
                                                np_avg = (float(p_live["qty"]) * float(p_live["entry"]) + fq * fp) / nq
                                                fb = (float(CFG.MAKER_FEE) + float(CFG.TAKER_FEE) + 0.0004) * np_avg
                                                new_tp = (np_avg + fb) if action == "BUY" else (np_avg - fb)
                                                p_live["qty"] = nq
                                                p_live["entry"] = np_avg
                                                p_live["tp1"] = new_tp
                                                p_live["_mp_scaled_in"] = True
                                                p_live["_be_esc_done"] = True
                                                p_live["_prot_last_tp"] = None
                                                p_live["_prot_last_sl"] = None
                                                try:
                                                    _place_protective_orders(exchange, sym, p_live)
                                                    p_live["_prot_last_sl"] = float(p_live["sl"])
                                                    p_live["_prot_last_tp"] = float(p_live["tp1"])
                                                except Exception:
                                                    pass
                                                _lv_save_state(state_file, open_pos_live)
                                        did_scale = True
                                        lose_streak = 0
                                        log.info(
                                            f"[Guardian:{sym}] Plan-A SCALE-IN filled {fq} @ {fp:.6f} "
                                            f"(wall_str={wall_str:.2f}) -> avg={np_avg:.6f} rescue_tp={new_tp:.6f}"
                                        )
                                    else:
                                        try:
                                            exchange.cancel_order(_ord["id"], sym)
                                        except Exception:
                                            pass
                            except Exception as _se:
                                log.debug(f"[Guardian:{sym}] Plan-A scale-in error: {_se}")

                    if did_scale:
                        continue

                    # ── Plan B (Alternative): Fast Early Adverse Exit ──
                    with lk:
                        p_live = open_pos_live.get(sym)
                        if p_live is None or p_live.get("_mp_exiting"):
                            break
                        p_live["_mp_exiting"] = True
                        q_exit = float(p_live.get("qty") or 0.0)
                        act_exit = str(p_live.get("action", "BUY"))

                    exit_side = "sell" if act_exit == "BUY" else "buy"
                    exec_px = mid
                    closed_ok = False
                    try:
                        _res_ex = execute_post_only(
                            exchange, sym, exit_side, q_exit,
                            max_wait_s=3, fallback_market=True,
                            cross_spread=True, reduce_only=True,
                        )
                        if (_res_ex.get("filled_qty") or 0) > 0:
                            exec_px = float(_res_ex["avg_price"] or mid)
                            closed_ok = True
                    except Exception as _ex_e:
                        log.warning(f"[Guardian:{sym}] Plan-B exit error: {_ex_e}")

                    if not closed_ok:
                        try:
                            _mo = exchange.create_order(sym, "market", exit_side, q_exit, None, params={"reduceOnly": True})
                            _vf = verify_fill(exchange, _mo["id"], sym, timeout_s=3.0)
                            if _vf and _vf.get("filled"):
                                exec_px = float(_vf["avg_price"] or mid)
                                closed_ok = True
                        except Exception as _me:
                            log.error(f"[Guardian:{sym}] Plan-B market fallback failed: {_me}")

                    if closed_ok:
                        try:
                            _cancel_all_protective_orders(exchange, sym)
                        except Exception:
                            pass
                        with lk:
                            p_fin = open_pos_live.pop(sym, None)
                            if p_fin is not None:
                                rsn_tag = f"Guardian-EarlyExit(loss={loss_R:.2f}R,W={dir_score:+.2f})"
                                try:
                                    net_p = _lv_exit_net(p_fin, exec_px, rsn_tag)
                                    _trade_log_from_live(p_fin, exec_px, rsn_tag, ad=_LV_ASSETS.get(sym), net_pnl=net_p)
                                except Exception:
                                    pass
                                _LV_LAST_EXIT[sym] = time.time()
                                _lv_save_state(state_file, open_pos_live)
                        log.info(f"🛡️ [Guardian:{sym}] Plan-B EARLY EXIT @ {exec_px:.6f} (loss≈{loss_R:.2f}R, W={dir_score:+.2f})")
                        break
                    else:
                        with lk:
                            if sym in open_pos_live:
                                open_pos_live[sym].pop("_mp_exiting", None)
        finally:
            # Keep WS subscription only if another pending/open still needs it
            if sym not in open_pos_live and sym not in _PENDING_ORDERS:
                _mp_unsubscribe_symbol(sym)

    t = _th2.Thread(target=_guardian_job, daemon=True, name=f"guardian-{sym}")
    with _MP_CTXS_LOCK:
        _MP_GUARDIANS[sym] = t
    t.start()
'''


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
        # ── 1. Marker + optional websocket-client import ────────────────
        (
            "marker",
            "# [LIVE-PARITY-FIXES] applied",
            "# [LIVE-PARITY-FIXES] applied\n" + PATCH_MARKER,
        ),
        (
            "websocket-client import",
            "import argparse, json, logging, os, time, warnings",
            "import argparse, json, logging, os, time, warnings\n"
            "try:\n"
            "    import websocket as _ws_client\n"
            "    _WS_LIB_OK = True\n"
            "except ImportError:\n"
            "    _ws_client = None\n"
            "    _WS_LIB_OK = False",
        ),

        # ── 2. Config knobs ─────────────────────────────────────────────
        (
            "Config Micro-Physics & Guardian knobs",
            "    SIMULATE_LIVE_FAITHFULLY: bool = True",
            "    SIMULATE_LIVE_FAITHFULLY: bool = True\n"
            "    # ══ [MICRO-PHYSICS & 5m GUARDIAN] ══\n"
            "    MP_ENABLED: bool = True\n"
            "    MP_WINDOW_S: float = 45.0\n"
            "    MP_THETA_WIN: float = 0.22\n"
            "    MP_THETA_LOSE: float = 0.22\n"
            "    MP_GUARDIAN_LOSE_THETA: float = 0.25\n"
            "    MP_CONF_MIN: float = 0.25\n"
            "    MP_GUARDIAN_MIN_S: float = 300.0\n"
            "    MP_GUARDIAN_MAX_S: float = 360.0\n"
            "    MP_GUARDIAN_POLL_S: float = 0.25\n"
            "    MP_EARLY_LOSS_R: float = 0.15\n"
            "    MP_SCALE_IN_ENABLED: bool = True\n"
            "    MP_AMBIGUOUS_INIT_FRAC: float = 0.65\n"
            "    MP_WALL_MIN_STRENGTH: float = 1.5\n"
            "    MP_WS_USE_PUBLIC_LIVE: bool = False",
        ),

        # ── 3. Inject module right before _lv_orig_sweep_pending_once ───
        (
            "inject Micro-Physics & Guardian engine",
            "_lv_orig_sweep_pending_once = _sweep_pending_once",
            _MICRO_PHYSICS_MODULE + "\n\n_lv_orig_sweep_pending_once = _sweep_pending_once",
        ),

        # ── 4. Warm up Numba _mp_physics_kernel in _warmup_numba_kernels ──
        (
            "warmup _mp_physics_kernel in _warmup_numba_kernels",
            "        log.info(f\"[Level-2] Numba kernels warm (JIT ready in {time.time()-t0:.1f}s)\")",
            "        _b = np.ones((4, 20), dtype=np.float64) * 100.0\n"
            "        _a = np.ones((4, 20), dtype=np.float64) * 100.1\n"
            "        _s = np.ones((4, 20), dtype=np.float64) * 10.0\n"
            "        _t = np.linspace(1.0, 4.0, 4)\n"
            "        _tp = np.ones(4, dtype=np.float64) * 100.05\n"
            "        _ = _mp_physics_kernel(_b, _s, _a, _s, _t, _tp, _tp, np.zeros(4), _t, 1.0, 98.0, 5.0, 45.0, 0.01, 0.1, 1.0)\n"
            "        log.info(f\"[Level-2] Numba kernels warm (JIT ready in {time.time()-t0:.1f}s)\")",
        ),

        # ── 5. Spawn Guardian upon promotion when rec['mp_plan'] exists ─
        (
            "promote pending -> spawn isolated Guardian",
            r'''def _lv_promote_pending_to_position(exchange, sym, rec, open_pos_live) -> bool:
    ok = _lv_orig_promote_pending(exchange, sym, rec, open_pos_live)
    if ok and sym in open_pos_live:
        p = open_pos_live[sym]
        if rec.get('close_idx'):
            p['_entry_ci'] = int(rec['close_idx'])
        _lv_finalize_position(exchange, sym, p, rec.get('ad_ref'))
        # [MFAL] carry the signal-quality vector into the position record
        try:
            p['_mfal_x'] = rec.get('sig_mfal_x')
            p['_mfal_p_act'] = float(rec.get('sig_mfal_p_act', 0.0))
        except Exception:
            pass
    return ok''',
            r'''def _lv_promote_pending_to_position(exchange, sym, rec, open_pos_live) -> bool:
    ok = _lv_orig_promote_pending(exchange, sym, rec, open_pos_live)
    if ok and sym in open_pos_live:
        p = open_pos_live[sym]
        if rec.get('close_idx'):
            p['_entry_ci'] = int(rec['close_idx'])
        _lv_finalize_position(exchange, sym, p, rec.get('ad_ref'))
        try:
            p['_mfal_x'] = rec.get('sig_mfal_x')
            p['_mfal_p_act'] = float(rec.get('sig_mfal_p_act', 0.0))
        except Exception:
            pass
        _mp_plan = rec.get('mp_plan')
        if _mp_plan is not None and getattr(CFG, 'MP_ENABLED', True):
            p['_mp_guardian_armed'] = True
            _sf = f"live_state_{CFG.mode}.json"
            _mp_spawn_guardian(exchange, sym, p, _sf, open_pos_live, _mp_plan)
    return ok''',
        ),

        # ── 6. run_live: start/stop/sync MicroWS ────────────────────────
        (
            "run_live start MicroWS",
            '    log.info("🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...")',
            '    _mp_ws_start(exchange, top_syms, cfg)\n'
            '    log.info("🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...")',
        ),
        (
            "run_live stop MicroWS on KeyboardInterrupt",
            '        except KeyboardInterrupt: \n            log.info("تم إيقاف الروبوت يدوياً.")\n            break',
            '        except KeyboardInterrupt: \n            log.info("تم إيقاف الروبوت يدوياً.")\n            _mp_ws_stop()\n            break',
        ),
        (
            "run_live update MicroWS maps on universe refresh",
            '                if _uswap is not None:\n                    top_syms, cached_data = _uswap',
            '                if _uswap is not None:\n                    top_syms, cached_data = _uswap\n                    _mp_update_symbol_maps(exchange, top_syms)',
        ),

        # ── 7. run_live: use WS top-of-book for live price when fresh ───
        (
            "run_live WS top-of-book live price fast path",
            r'''                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    try:
                        _tk = exchange.fetch_ticker(sym)''',
            r'''                if pos.get('_mp_exiting'):
                    continue
                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    _mp_ctx = _MP_CTXS.get(sym)
                    if _mp_ctx is not None:
                        with _mp_ctx["lock"]:
                            if _mp_ctx["top_bid"] > 0 and _mp_ctx["top_ask"] > 0 and (time.time() - _mp_ctx["top_ts"]) < 5.0:
                                price = 0.5 * (_mp_ctx["top_bid"] + _mp_ctx["top_ask"])
                                _live_src = "mp_ws"
                    if price is None:
                        try:
                            _tk = exchange.fetch_ticker(sym)''',
        ),
        (
            "run_live close nested try for WS live price fast path",
            r'''                            if _p > 0:
                                price = _p
                                _live_src = "ticker"
                        except Exception as _e:
                            log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
            r'''                            if _p > 0:
                                price = _p
                                _live_src = "ticker"
                        except Exception as _e:
                            log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
        ),

        # ── 8. run_live: Micro-Physics Pre-Entry Gate + Immediate Sweep ─
        (
            "run_live Micro-Physics Pre-Entry Gate & fast promote",
            r'''                            rec = place_pending_entry(
                                exchange, sym, sd, qty, sig,
                                timeout_s=_timeout_s,
                                leverage=int(dynamic_leverage),
                                ad=assets[sym],
                            )
                            if rec is None:
                                _sk = _live_sig_key(sym, sig)
                                _LIVE_SIG_FAIL_COUNTS[_sk] = _LIVE_SIG_FAIL_COUNTS.get(_sk, 0) + 1
                                if _LIVE_SIG_FAIL_COUNTS[_sk] >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue''',
            r'''                            # ══ [MICRO-PHYSICS PRE-ENTRY BATTLE GATE] ══
                            _mp_verdict, _qty_entry, _mp_plan = _mp_pre_entry_gate(exchange, sym, sig, qty)
                            if _mp_verdict == "ABORT":
                                _sk_a = _live_sig_key(sym, sig)
                                _prev_ab = _MP_ABORT_CD.get(sym)
                                _ab_cnt = (_prev_ab[2] + 1) if (_prev_ab and _prev_ab[0] == _sk_a) else 1
                                _MP_ABORT_CD[sym] = (_sk_a, time.time(), _ab_cnt)
                                if _ab_cnt >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                if sym not in open_pos_live and sym not in _PENDING_ORDERS:
                                    _mp_unsubscribe_symbol(sym)
                                continue

                            rec = place_pending_entry(
                                exchange, sym, sd, _qty_entry, sig,
                                timeout_s=_timeout_s,
                                leverage=int(dynamic_leverage),
                                ad=assets[sym],
                            )
                            if rec is None:
                                _sk = _live_sig_key(sym, sig)
                                _LIVE_SIG_FAIL_COUNTS[_sk] = _LIVE_SIG_FAIL_COUNTS.get(_sk, 0) + 1
                                if _LIVE_SIG_FAIL_COUNTS[_sk] >= 3:
                                    _mark_live_signal_consumed(sym, sig)
                                    _save_live_consumed_signals()
                                log.info(f"[Pending] {sym} rejected — skip")
                                continue
                            if _mp_plan is not None:
                                rec['mp_plan'] = _mp_plan
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            # Immediate sweep/promote so market orders arm SL/TP & 5m Guardian in <0.5s
                            try:
                                _sweep_pending_once(exchange, sym)
                                _r_imm = _PENDING_ORDERS.get(sym)
                                if _r_imm is not None and str(_r_imm.get('status')) == 'closed':
                                    _promote_pending_to_position(exchange, sym, _r_imm, open_pos_live)
                                    _PENDING_ORDERS.pop(sym, None)
                                    _lv_save_state(state_file, open_pos_live)
                            except Exception as _ei:
                                log.debug(f"[MicroPhys] immediate promote check {sym}: {_ei}")
                            try:
                                save_pending_orders()
                            except Exception:
                                pass
                            continue''',
        ),

        # ── 9. CLI flags in main() ──────────────────────────────────────
        (
            "CLI flags for Micro-Physics & Guardian",
            '    p.add_argument("--no-fixed-price", action="store_true",',
            '    p.add_argument("--no-micro-physics", action="store_true",\n'
            '                   help="Disable Order-Book Micro-Physics gate & 5m Guardian")\n'
            '    p.add_argument("--no-mp-scale-in", action="store_true",\n'
            '                   help="Disable Plan-A scale-in (use Plan-B early exit only)")\n'
            '    p.add_argument("--mp-guardian-secs", type=float, default=None,\n'
            '                   help="Override 5m Guardian duration in seconds (default 300)")\n'
            '    p.add_argument("--mp-ws-public", action="store_true",\n'
            '                   help="Use live public Binance WS depth/aggTrade even in testnet")\n'
            '    p.add_argument("--no-fixed-price", action="store_true",',
        ),
        (
            "CLI wiring for Micro-Physics & Guardian",
            '    if args.no_fixed_price:',
            '    if getattr(args, "no_micro_physics", False):\n'
            '        CFG.MP_ENABLED = False\n'
            '        log.info("[MicroPhys] DISABLED via --no-micro-physics")\n'
            '    if getattr(args, "no_mp_scale_in", False):\n'
            '        CFG.MP_SCALE_IN_ENABLED = False\n'
            '        log.info("[MicroPhys] Plan-A scale-in DISABLED (Plan-B early exit only)")\n'
            '    if getattr(args, "mp_guardian_secs", None) is not None:\n'
            '        CFG.MP_GUARDIAN_MIN_S = float(args.mp_guardian_secs)\n'
            '        CFG.MP_GUARDIAN_MAX_S = float(args.mp_guardian_secs) + 60.0\n'
            '    if getattr(args, "mp_ws_public", False):\n'
            '        CFG.MP_WS_USE_PUBLIC_LIVE = True\n'
            '        log.info("[MicroPhys] Using live public Binance L2/aggTrade WS")\n'
            '    if args.no_fixed_price:',
        ),
    ]

    # Wait: check exact indentation in hunk #7 (LivePrice in run_live)!
    # In the original file (lines 2796-2807):
    #                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
    #                    try:
    #                        _tk = exchange.fetch_ticker(sym)
    #                        _rate_record(float(getattr(CFG,
    #                            'LIVE_PRICE_RATE_WEIGHT', 2.0)))
    #                        _p = float(_tk.get('last') or 0)
    #                        if _p > 0:
    #                            price = _p
    #                            _live_src = "ticker"
    #                    except Exception as _e:
    #                        log.debug(f"[LivePrice] {sym} ticker failed: {_e}")
    # Notice shifting `try:` in by 4 spaces leaves the body at 20 spaces untouched if we DON'T shift it,
    # OR even cleaner: DO NOT indent `try:` inside an `if`! Just skip `try:` cleanly with `if price is None and getattr(...)`? No, match the exact full `try ... except` block cleanly so indentation is 100% exact!
    replacements = [r for r in replacements if not r[0].startswith("run_live WS top-of-book") and not r[0].startswith("run_live close nested")]
    replacements.append((
        "run_live WS top-of-book live price fast path",
        r'''                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    try:
                        _tk = exchange.fetch_ticker(sym)
                        _rate_record(float(getattr(CFG,
                            'LIVE_PRICE_RATE_WEIGHT', 2.0)))
                        _p = float(_tk.get('last') or 0)
                        if _p > 0:
                            price = _p
                            _live_src = "ticker"
                    except Exception as _e:
                        log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
        r'''                if pos.get('_mp_exiting'):
                    continue
                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    _mp_ctx = _MP_CTXS.get(sym)
                    if _mp_ctx is not None:
                        with _mp_ctx["lock"]:
                            if _mp_ctx["top_bid"] > 0 and _mp_ctx["top_ask"] > 0 and (time.time() - _mp_ctx["top_ts"]) < 5.0:
                                price = 0.5 * (_mp_ctx["top_bid"] + _mp_ctx["top_ask"])
                                _live_src = "mp_ws"
                    if price is None:
                        try:
                            _tk = exchange.fetch_ticker(sym)
                            _rate_record(float(getattr(CFG,
                                'LIVE_PRICE_RATE_WEIGHT', 2.0)))
                            _p = float(_tk.get('last') or 0)
                            if _p > 0:
                                price = _p
                                _live_src = "ticker"
                        except Exception as _e:
                            log.debug(f"[LivePrice] {sym} ticker failed: {_e}")''',
    ))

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
    parser = argparse.ArgumentParser(description="Patch Order-Book Micro-Physics + Isolated 5m Guardian")
    parser.add_argument("--target", default=_default_target(), help="Path to target script")
    parser.add_argument("--dry-run", action="store_true", help="Verify all hunks without modifying file")
    args = parser.parse_args()
    apply_patch(args.target, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
```

### خطوات التشغيل على نسختك `trading_2_published_pro_1h_v1_Emarket.py`:
1. تأكد من تثبيت `websocket-client`:
   ```bash
   pip install websocket-client
   ```
2. افحص وطبّق الباتش:
   ```bash
   python patch_micro_physics_guardian.py --target trading_2_published_pro_1h_v1_Emarket.py --dry-run
   python patch_micro_physics_guardian.py --target trading_2_published_pro_1h_v1_Emarket.py
   ```
3. للاختبار على `Testnet` بأعلى واقعية في دفتر الأوامر، يمكنك التجربة أولاً ببث `Testnet` العادي، أو مقارنة أدائه مع `--mp-ws-public` (الذي يقرأ دفتر الأوامر الحقيقي للـ Live وينفذ الصفقات على Testnet)، ومع `--reentry-cooldown 0` كما طلبت!
   كما يمكنك استخدام `--no-mp-scale-in` لتجربة **الخطة ب وحدها (الهروب السريع المبكر بدون تعزيز)** ومقارنتها مع **الخطة أ + ب معاً**!


الخطوة التالية المنطقية والآمنة الآن هي **اختبار وتشخيص النسخة الجديدة `trading_2_published_pro_1h_v1_Emarket_v2.py` عملياً على `Testnet`** عبر 3 مراحل سريعة قبل إجراء أي تعديل إضافي:

---

### المرحلة 1: فحص الجاهزية قبل التشغيل (دقيقة واحدة)
1. **تأكد من وجود `websocket-client` وتوافق الصياغة:**
   ```bash
   python -c "import websocket; print('ws ok:', websocket.__version__)"
   python trading_2_published_pro_1h_v1_Emarket_v2.py --help
   ```
   *(إذا لم تكن `websocket-client` مثبتة فثبّتها بـ `pip install websocket-client`، وإلا سيعمل البوت باحتياط REST فقط).*

---

### المرحلة 2: تشغيل تجريبي مراقَب على `Testnet` (أول 24–48 ساعة)
شغّل `trading_2_published_pro_1h_v1_Emarket_v2.py` على `--mode testnet` بنفس إعداداتك المعتادة ومع `--reentry-cooldown 0`، و**انتبه لثلاث نقاط تشغيلية مهمة أثناء التجربة**:

1. **مقارنة مصدر بث الدفتر (`Testnet WS` مقابل `--mp-ws-public`):**
   * ابدأ بالتشغيل العادي؛ فإذا لاحظت في اللوج أن `conf` ضعيفة جداً أو الصفقات قليلة لأن سيولة `Testnet` أضعف من السوق الحقيقي، أعد التشغيل مع الخيار الجديد **`--mp-ws-public`** (يقرأ دفتر الأوامر والصفقات الحقيقية من `wss://fstream.binance.com` وينفذ الأوامر بأمان على `Testnet`).
2. **تجربة `--no-mp-scale-in` أولاً أو مقارنتها:**
   * على رأس مال `$20.06`، نسبة `35%` المحجوزة للتعزيز غالباً ما تكون قريبة من حد Binance الأدنى (`$5`). البوت سيتعامل مع ذلك تلقائياً (يعطل التعزيز ويعمل بالخطة ب إذا كان الاحتياط `< $5.75`)، لكن ممتاز أن تقارن بين تشغيل **الخطة ب وحدها (`--no-mp-scale-in`)** وتشغيل **الخطة أ + ب معاً**.
3. **لا تنسَ `--live-capital 20.06`** إذا كان رصيد الـ Testnet أكبر من `$20.06` وتريد محاكاة حجم حسابك الصغير بدقة.

---

### المرحلة 3: قائمة التحقق في اللوج `qtt6.log` (ما الذي تراقبه بالضبط؟)

راقب هذه السطور الخمسة خلال أول عدة إغلاقات ساعات:

1. **إقلاع `Numba` و`MicroWS` بنجاح:**
   * ظهور `[Level-2] Numba kernels warm` و `[MicroPhys] Isolated L2/AggTrade WS engine started` و `[MicroWS] connected`.
2. **سلوك بوابة ما قبل الدخول (`[MicroPhys]`):**
   * هل ترى الحالات الثلاث (`AGREE`, `ABORTED`, `AMBIGUOUS`) بتوازن منطقي؟
   * راجع الصفقات التي طبع عندها `ABORTED` بعد ربع ساعة: هل هبطت فعلاً وكانت ستضرب `SL`؟
3. **سرعة الترقية عند الدخول بسعر السوق:**
   * بعد تنفيذ أمر السوق مباشرة، هل يقوم البوت فوراً بوضع `STOP_LIMIT` و `PARTIAL-TP` و `FULL-TP` على Binance وتشغيل `[Guardian:...] Started isolated 5m micro-physics watch` خلال `< 1` ثانية بدون أي أخطاء؟
4. **أداء حارس الـ 5 دقائق (`[Guardian:...]`):**
   * عند ظهور `Plan-B EARLY EXIT` أو `Plan-A SCALE-IN`: هل تُحذف أوامر الحماية المتبقية بنظافة؟ وهل المتوسط في `trades_log_testnet.jsonl` يقلص الخسائر مقارنة بـ `-1.0R`؟
5. **قياس زمن التأخير عند رأس الساعة (`XX:00:00`) — نقطة حاسمة:**
   * لاحظ كم ثانية تمر بين `XX:00:00` وظهور أول إشارة `[MicroPhys]`!
   * لأن هذه النسخة مبنية على `v1` (النسخة الأولى + المستوى الأول فقط)، فإذا كانت ما زالت تستخدم **`KMeans` + جلب REST التسلسلي للـ 100 عملة عند `XX:00:00`**، فستستغرق `20–60` ثانية عند كل رأس ساعة قبل أن تصل أصلاً إلى `[MicroPhys]`!
   * لذلك: بمجرد أن نطمئن من اللوج أن `MicroPhys` و`Guardian` يعملان بسلاسة وبدون أخطاء برمجية، ستكون **الخطوة التالية مباشرةً** هي دمج **تسريع إغلاق الساعة (`Quantile` بدل `KMeans` + `Pre-Warm` + جلب المرشحين فقط)** في هذه النسخة، ليصل `[MicroPhys]` إلى السوق عند `XX:00:00.3` بدلاً من `XX:00:30`!

---

ابدأ الآن بتشغيله ومراقبة أول إغلاق ساعة أو أول بضع صفقات، وأرسل لي مقتطفاً من اللوج لنراجعه معاً ونضبط العتبات أو ننتقل لتسريع `XX:00:00`.
