#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔═══════════════════════════════════════════════════════════════════════════╗
║  force_market_entry_patch.py                                              ║
║  ────────────────────────────────────────────────────────────────────     ║
║  يجعل بوت QTT يستخدم أوامر MARKET دائماً للدخول                           ║
║  (بدلاً من وضع Limit والانتظار حتى يلمس السعر).                          ║
║                                                                           ║
║  المزايا:                                                                 ║
║    • نسخة احتياطية .bak تلقائية قبل أي تعديل                              ║
║    • Idempotent — آمن للتشغيل أكثر من مرة                                 ║
║    • --dry-run لمعاينة التغييرات دون كتابة                                ║
║    • يتحقق من كل تعديل ويقدم تقريراً دقيقاً                              ║
║    • يحذّر من CLI flags قد تعطّل التغييرات                                ║
║    • يحذّر من أي create_order('limit') غير متوقع في الكود                ║
║                                                                           ║
║  الاستخدام:                                                               ║
║    python force_market_entry_patch.py TARGET.py                           ║
║    python force_market_entry_patch.py TARGET.py --dry-run                 ║
║    python force_market_entry_patch.py TARGET.py --no-backup               ║
╚═══════════════════════════════════════════════════════════════════════════╝
"""

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path


# ═══════════════════════════════════════════════════════════════════════════
# CONFIG OVERRIDES
# كل عنصر: field_name → (type, target_value, note)
# target_value هو القيمة النصية كما يجب أن تظهر في الملف المصدر
# ═══════════════════════════════════════════════════════════════════════════
CONFIG_OVERRIDES = {
    # ── إصلاحات جوهرية: القيم الحالية خاطئة ──────────────────────────────
    'UNIFIED_ENTRY_ENABLED': (
        'bool', 'False',
        'تعطيل Stage-1 Limit (كان True)'
    ),
    'FILL_ENGINE_ENABLED': (
        'bool', 'False',
        'تعطيل محاكي Maker-fill (كان True)'
    ),
    'FILL_ENTRY_MODE': (
        'str', '"taker"',
        'إجبار وضع Taker (كان "hybrid")'
    ),
    'REV_SUBBAR_ENTRY_ENABLED': (
        'bool', 'False',
        'تعطيل Sub-bar confirm (كان True) — False = Marketable فوري'
    ),
    'REV_SUBBAR_ENTRY_MARKETABLE': (
        'bool', 'True',
        'تأكيد Marketable كإجراء دفاعي (كان False)'
    ),
    'REV_SUBBAR_ENTRY_PEN_BPS': (
        'float', '10.0',
        'اختراق السبريد بقوة لضمان التنفيذ (كان 2.0)'
    ),
    'FILL_ENTRY_MAX_WAIT_BARS': (
        'int', '0',
        'تصفير انتظار الباكتيست (كان 25)'
    ),
    'FILL_PENETRATION_BPS': (
        'float', '0.0',
        'لا حاجة لاختراق في الباكتيست (كان 1.0)'
    ),
    'PO_MAX_ATTEMPTS': (
        'int', '1',
        'محاولة واحدة فقط قبل الـ fallback (كان 3)'
    ),

    # ── تحققات: يجب أن تكون صحيحة أصلاً (لن تتغير) ──────────────────────
    'PO_MAX_WAIT_S': (
        'int', '0',
        'تحقق: لا انتظار (متوقع 0)'
    ),
    'LIVE_ORDER_TYPE': (
        'str', '"MARKET"',
        'تحقق: نوع الأمر Market (متوقع "MARKET")'
    ),
    'SIMULATE_LIVE_FAITHFULLY': (
        'bool', 'True',
        'تحقق: تطابق باكتيست/لايف (متوقع True)'
    ),
    'PO_FIXED_PRICE': (
        'bool', 'False',
        'تحقق: لا سعر ثابت (متوقع False)'
    ),
}


# ═══════════════════════════════════════════════════════════════════════════
# WARNING SCANNERS
# ═══════════════════════════════════════════════════════════════════════════

# CLI flags التي قد تعيد تفعيل مسارات Limit
CLI_OVERRIDE_WARNINGS = [
    (r'add_argument\s*\(\s*[\'"]--unified',
     'CLI flag --unified* موجود — قد يعيد تفعيل UNIFIED_ENTRY_ENABLED'),
    (r'add_argument\s*\(\s*[\'"]--fill',
     'CLI flag --fill* موجود — قد يعيد تفعيل FILL_ENGINE'),
    (r'add_argument\s*\(\s*[\'"]--subbar',
     'CLI flag --subbar* موجود — قد يعيد تفعيل REV_SUBBAR_ENTRY'),
    (r'add_argument\s*\(\s*[\'"]--post-?only',
     'CLI flag --post-only* موجود — قد يعيد تفعيل PO'),
    (r'add_argument\s*\(\s*[\'"]--po-wait',
     'CLI flag --po-wait* موجود — قد يفرض انتظاراً'),
    (r'add_argument\s*\(\s*[\'"]--trailing',
     'CLI flag --trailing موجود — قد يفعّل Trailing'),
]

# أنماط في الكود قد تعني أن الدخول لا يزال يستخدم Limit
CODE_WARNINGS = [
    (r"create_order\s*\([^)]*['\"]limit['\"]",
     "create_order('limit') موجود في الكود — راجع إن كان مسار دخول"),
    (r"['\"]timeInForce['\"]\s*:\s*['\"]GTX['\"]",
     "GTX (post-only) موجود — قد يمنع التنفيذ الفوري"),
    (r"['\"]postOnly['\"]\s*:\s*True",
     "postOnly=True موجود — قد يمنع التنفيذ الفوري"),
]


# ═══════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def build_regex(field_name: str, type_name: str) -> re.Pattern:
    """
    Regex لالتقاط سطر dataclass مثل:
        FIELD_NAME: bool = True   # comment
        FIELD_NAME : str = "x"
        FIELD_NAME:int=0
    """
    return re.compile(
        rf'^(?P<indent>[ \t]*)'
        rf'{re.escape(field_name)}'
        rf'\s*:\s*{re.escape(type_name)}'
        rf'\s*=\s*'
        rf'(?P<value>[^\s#]+)'
        rf'(?P<comment>[ \t]*#[^\n]*)?'
        rf'$',
        re.MULTILINE,
    )


def normalize(v: str) -> str:
    """توحيد القيمة للمقارنة (إزالة علامات التنصيص)."""
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        return v[1:-1]
    return v


def apply_patch(content: str, field_name: str, type_name: str,
                target_value: str, note: str, dry_run: bool):
    """
    تطبق تعديلاً واحداً.
    Returns: (new_content, status, message)
    status ∈ {'changed', 'already_correct', 'not_found', 'error'}
    """
    regex = build_regex(field_name, type_name)
    matches = list(regex.finditer(content))

    if not matches:
        return content, 'not_found', f'{field_name}: لم يُعثر على النمط'

    if len(matches) > 1:
        return content, 'error', (
            f'{field_name}: وُجد {len(matches)} تطابق — غامض، تم التخطي'
        )

    m = matches[0]
    current = m.group('value')
    comment = m.group('comment') or ''

    # هل القيمة صحيحة بالفعل؟
    if normalize(current) == normalize(target_value):
        if 'FORCE-MARKET-ENTRY' in comment:
            return content, 'already_correct', (
                f'{field_name} = {current} (مُصحّح مسبقاً)'
            )
        return content, 'already_correct', (
            f'{field_name} = {current} (قيمة صحيحة أصلاً)'
        )

    # بناء السطر البديل
    new_line = (
        f"{m.group('indent')}{field_name}: {type_name} = {target_value}"
        f"  # [FORCE-MARKET-ENTRY] {note}"
    )

    if dry_run:
        return content, 'changed', (
            f'{field_name}: {current} → {target_value} (معاينة فقط)'
        )

    new_content = content[:m.start()] + new_line + content[m.end():]
    return new_content, 'changed', (
        f'{field_name}: {current} → {target_value}'
    )


def scan_warnings(content: str) -> list:
    """فحص تحذيرات CLI والكود."""
    found = []
    for pattern, msg in CLI_OVERRIDE_WARNINGS:
        try:
            hits = re.findall(pattern, content)
            if hits:
                found.append(('CLI', msg, len(hits)))
        except re.error:
            pass
    for pattern, msg in CODE_WARNINGS:
        try:
            hits = re.findall(pattern, content)
            if hits:
                found.append(('CODE', msg, len(hits)))
        except re.error:
            pass
    return found


# ═══════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════

def main() -> int:
    parser = argparse.ArgumentParser(
        description='فرض استخدام أوامر Market للدخول في بوت QTT.'
    )
    parser.add_argument('target', help='مسار ملف البوت .py')
    parser.add_argument('--dry-run', action='store_true',
                        help='معاينة التغييرات فقط بدون كتابة')
    parser.add_argument('--no-backup', action='store_true',
                        help='عدم إنشاء نسخة احتياطية .bak')
    args = parser.parse_args()

    path = Path(args.target)
    if not path.exists():
        print(f'❌ الملف غير موجود: {path}')
        return 2
    if not path.is_file():
        print(f'❌ ليس ملفاً: {path}')
        return 2

    print(f'📂 قراءة {path} ({path.stat().st_size:,} بايت)')
    try:
        content = path.read_text(encoding='utf-8')
    except Exception as e:
        print(f'❌ فشل قراءة الملف: {e}')
        return 2

    original = content

    # ── فحص التحذيرات ──
    warnings = scan_warnings(content)
    if warnings:
        print('\n⚠️  تحذيرات مكتشفة في الملف المصدر:')
        for kind, msg, count in warnings:
            print(f'   [{kind}] {msg}  (x{count})')
        print('   ← قد تحتاج مراجعة يدوية لضمان عدم تعارضها.\n')

    # ── نسخة احتياطية ──
    if not args.dry_run and not args.no_backup:
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup = path.with_suffix(f'{path.suffix}.bak_{ts}')
        try:
            shutil.copy2(path, backup)
            print(f'💾 نسخة احتياطية: {backup}')
        except Exception as e:
            print(f'❌ فشل إنشاء النسخة الاحتياطية: {e}')
            return 2

    # ── تطبيق التعديلات ──
    print('\n📝 تطبيق تعديلات الإعدادات...\n')
    results = []
    for field_name, (type_name, target_value, note) in CONFIG_OVERRIDES.items():
        content, status, message = apply_patch(
            content, field_name, type_name, target_value, note, args.dry_run
        )
        results.append((field_name, status, message))
        icon = {
            'changed': '✅',
            'already_correct': '🔵',
            'not_found': '❌',
            'error': '⛔',
        }[status]
        print(f'   {icon} {message}')

    # ── الملخص ──
    changed = sum(1 for _, s, _ in results if s == 'changed')
    correct = sum(1 for _, s, _ in results if s == 'already_correct')
    missing = sum(1 for _, s, _ in results if s == 'not_found')
    errors = sum(1 for _, s, _ in results if s == 'error')

    print('\n' + '═' * 68)
    print(f'📊 الملخص: {changed} تغيير · {correct} صحيح أصلاً · '
          f'{missing} مفقود · {errors} خطأ')
    print('═' * 68)

    if missing or errors:
        print('\n⚠️  بعض التعديلات لم تُطبَّق — راجع التقرير أعلاه.')
        print('   قد يكون الملف بنسخة مختلفة، أو تم تعديله يدوياً سابقاً.')

    # ── Dry-run: توقف هنا ──
    if args.dry_run:
        print('\n🔍 وضع المعاينة — لم يُكتب أي ملف.')
        print('   أعد التشغيل بدون --dry-run للتطبيق.')
        return 0

    # ── الكتابة ──
    if content != original:
        try:
            path.write_text(content, encoding='utf-8')
            print(f'\n✅ تم كتابة الملف المُعدَّل: {path}')
            print(f'   الحجم: {len(content):,} بايت '
                  f'(كان {len(original):,})')
        except Exception as e:
            print(f'\n❌ فشل كتابة الملف: {e}')
            return 2
    else:
        print('\nℹ️  لا تغييرات مطلوبة — الملف مُصحّح مسبقاً.')

    # ── خطوات التحقق ──
    print('\n' + '═' * 68)
    print('📋 خطوات التحقق التالية:')
    print('   1. شغّل باكتيست قصير — لا يجب أن ترى [PostOnly] rejections')
    print('   2. افحص trades_log_backtest.jsonl — تأكد أن entry_price ≈ close')
    print('   3. شغّل على testnet لفترة — راقب أن create_order type = market')
    print('   4. راقب الرسوم — Taker (0.05%) أعلى من Maker (0.02%)')
    print('   5. إذا ظهرت أوامر Limit في اللوج → راجع دالة place_entry يدوياً')
    print('═' * 68)

    # ── فحص ما بعد التعديل ──
    final_warnings = scan_warnings(content)
    if final_warnings:
        print('\n⚠️  تحذيرات ما بعد التعديل:')
        for kind, msg, count in final_warnings:
            print(f'   [{kind}] {msg}  (x{count})')
        print('   ← إذا كان create_order(\'limit\') في مسار الدخول، '
              'ستحتاج تعديلاً يدوياً.')

    # رمز الخروج
    if errors:
        return 2
    if missing:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
