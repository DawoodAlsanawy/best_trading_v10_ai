#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔═══════════════════════════════════════════════════════════════════════════╗
║  extract_for_review.py                                                    ║
║  ────────────────────────────────────────────────────────────────────     ║
║  يستخرج كل الأكواد المطلوبة قبل تصميم إصلاح "ملاحقة السعر + Market"       ║
║  للبوت QTT.                                                               ║
║                                                                           ║
║  Usage:                                                                   ║
║    python extract_for_review.py TARGET.py                                 ║
║    python extract_for_review.py TARGET.py report.txt                      ║
║    python extract_for_review.py TARGET.py --max-func-lines 500            ║
║    python extract_for_review.py TARGET.py --full                          ║
╚═══════════════════════════════════════════════════════════════════════════╝
"""

import argparse
import ast
import re
import sys
from collections import defaultdict
from pathlib import Path


# ═══════════════════════════════════════════════════════════════════════════
# Function name patterns — which functions to extract in full
# ═══════════════════════════════════════════════════════════════════════════
FUNC_PATTERNS = [
    # Entry paths
    r'^place_entry', r'^_place_entry', r'^_po_entry', r'^_post_only_entry',
    r'^_post_only', r'^_try_entry', r'^_open_position', r'^_execute_entry',
    r'^_send_entry', r'^_maker_entry', r'^_chase_entry', r'^_entry_',
    r'entry$', r'^_unified_entry', r'^_stage1', r'^_stage2',

    # Unified entry
    r'unified',

    # Reversal / sub-bars
    r'subbar', r'reversal', r'_rev_',

    # Pending / fill
    r'pending', r'fill_engine', r'_fill_',

    # Exits & protective
    r'^_close$', r'^_close_position', r'^_sync_protective',
    r'^_place_protective', r'^_protective', r'^_exit_',

    # Main loop
    r'^run_live', r'^run_testnet', r'^run_backtest',
    r'^main$', r'^parse_args', r'^build_signals', r'^scan_top_assets',
]


# ═══════════════════════════════════════════════════════════════════════════
# Keywords to search across the whole file (with context)
# ═══════════════════════════════════════════════════════════════════════════
KEYWORDS = [
    # Entry — Post-Only
    r'PO_MAX_WAIT_S', r'PO_REPRICE_S', r'PO_MAX_ATTEMPTS',
    r'PO_FILL_THRESHOLD', r'PO_MIN_ACCEPT_RATIO', r'PO_DRIFT_BPS',
    r'PO_ENTRY_FALLBACK_MARKET', r'PO_FIXED_PRICE',
    r'PO_PENETRATION_BPS', r'PO_USE_TICK_PENETRATION',
    r'PO_EXIT_FALLBACK_MARKET', r'PO_EXIT_MAX_WAIT_S',
    r'PO_EXIT_URGENT',

    # Unified entry
    r'UNIFIED_ENTRY_ENABLED', r'UNIFIED_WAIT_BARS_1H',
    r'UNIFIED_MAX_AGE_BARS_1H', r'UNIFIED_MOMENTUM_KAPPA',
    r'UNIFIED_REQUIRE_FRESH_SIGNAL',

    # Sub-bar & reversal
    r'REV_SUBBAR_ENTRY_ENABLED', r'REV_SUBBAR_ENTRY_MARKETABLE',
    r'REV_SUBBAR_ENTRY_PEN_BPS', r'REV_SUBBAR_ENTRY_MAX_DRIFT_BPS',
    r'REV_FILL_MAX_WAIT_S', r'REV_REPRICE_S', r'REV_MAX_REJECTS',
    r'REV_LADDER_ENABLED', r'REV_ROE_ENABLED',
    r'REVERSAL_CONFIRM_ENABLED', r'REVERSAL_ESCAPE_ENABLED',

    # Fill engine
    r'FILL_ENGINE_ENABLED', r'FILL_ENTRY_MODE', r'FILL_MAX_WAIT_S',
    r'FILL_PENETRATION_BPS', r'FILL_ENTRY_MAX_WAIT_BARS',
    r'FILL_USE_LADDER', r'FILL_APPLY_TO_EXITS',

    # Pending orders
    r'PENDING_ENABLED', r'PENDING_MAX_PER_CYCLE',
    r'PENDING_REST_CHECK_EVERY', r'PENDING_FILE_PREFIX',

    # Live
    r'LIVE_ORDER_TYPE', r'LIVE_POLL_SECS', r'LIVE_WAKE_ON_CLOSE',
    r'LIVE_ALLOW_CROSSED_LIMIT', r'LIVE_MAX_ENTRY_GAP_SIGMA',

    # Stop / exits
    r'PROTECTIVE_ORDERS_ENABLED', r'PROTECTIVE_SL_USE_LIMIT',
    r'BREAKEVEN_ESCAPE', r'RESCUE_EXIT_ENABLED',
]


# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════

def read_text(p: Path) -> str:
    try:
        return p.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return p.read_text(encoding='utf-8', errors='replace')


def extract_functions(source: str, patterns, max_lines: int):
    """Extract full bodies of functions whose name matches a pattern."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return None, f'AST parse failed: {e}'

    lines = source.splitlines()
    results = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(re.search(p, node.name, re.IGNORECASE) for p in patterns):
                start = node.lineno - 1
                end = node.end_lineno
                body = lines[start:end]
                total = end - start

                if total > max_lines:
                    head = body[: max_lines // 2]
                    tail = body[-(max_lines // 2):]
                    body_out = (head
                                + [f'    # ... [{total - max_lines} lines '
                                   f'omitted — use --full to see all] ...']
                                + tail)
                else:
                    body_out = body

                results.append({
                    'name': node.name,
                    'start': node.lineno,
                    'end': end,
                    'total': total,
                    'body': '\n'.join(body_out),
                })
    results.sort(key=lambda r: r['start'])
    return results, None


def extract_config_fields(source: str):
    """Extract relevant Config dataclass fields."""
    lines = source.splitlines()
    inside = False
    out = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r'^class\s+Config\b', stripped):
            inside = True
            continue
        if inside:
            # End of class: first non-indented non-comment non-empty line
            if line and not line[0].isspace() and not stripped.startswith('#'):
                break
            if any(re.search(kw, line) for kw in [
                r'PO_', r'UNIFIED_', r'REV_', r'FILL_', r'PENDING_',
                r'LIVE_ORDER_TYPE', r'LIVE_POLL_SECS',
                r'PROTECTIVE_', r'BREAKEVEN_ESCAPE', r'RESCUE_EXIT',
            ]):
                out.append((i + 1, line))
    return out


def scan_keyword_hits(source: str, keywords, context: int, max_hits: int):
    """Find code (non-comment) lines containing each keyword, with context."""
    lines = source.splitlines()
    hits = defaultdict(list)
    for kw in keywords:
        pat = re.compile(kw)
        for i, line in enumerate(lines):
            stripped = line.strip()
            # Skip pure comment lines and the Config definition line
            if stripped.startswith('#'):
                continue
            # Skip dataclass field definition itself
            if re.match(rf'^\s+{kw}\s*:\s*\w', line):
                continue
            if pat.search(line):
                start = max(0, i - context)
                end = min(len(lines), i + context + 1)
                snippet_lines = [
                    f'{j+1:6d}: {lines[j]}' for j in range(start, end)
                ]
                hits[kw].append((i + 1, '\n'.join(snippet_lines)))
                if len(hits[kw]) >= max_hits:
                    break
    return hits


def find_create_order_calls(source: str, context: int):
    lines = source.splitlines()
    hits = []
    for i, line in enumerate(lines):
        if 'create_order' in line and not line.strip().startswith('#'):
            start = max(0, i - context)
            end = min(len(lines), i + context + 4)
            snippet = '\n'.join(f'{j+1:6d}: {lines[j]}' for j in range(start, end))
            hits.append((i + 1, snippet))
    return hits


def find_argparse(source: str):
    lines = source.splitlines()
    hits = []
    for i, line in enumerate(lines):
        if 'add_argument' in line and not line.strip().startswith('#'):
            end = min(len(lines), i + 2)
            snippet = '\n'.join(f'{j+1:6d}: {lines[j]}' for j in range(i, end))
            hits.append((i + 1, snippet))
    return hits


def find_gtx_postonly(source: str):
    lines = source.splitlines()
    hits = []
    for i, line in enumerate(lines):
        if ('GTX' in line or 'postOnly' in line) \
                and not line.strip().startswith('#'):
            start = max(0, i - 2)
            end = min(len(lines), i + 3)
            snippet = '\n'.join(f'{j+1:6d}: {lines[j]}' for j in range(start, end))
            hits.append((i + 1, snippet))
    return hits


def find_imports(source: str):
    """Show top-of-file imports (to confirm ccxt version etc.)."""
    lines = source.splitlines()
    out = []
    for i, line in enumerate(lines[:200]):
        if re.match(r'^(import|from)\s', line):
            out.append((i + 1, line))
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target', help='Bot .py file')
    ap.add_argument('output', nargs='?', default='extraction_report.txt',
                    help='Output report file (default: extraction_report.txt)')
    ap.add_argument('--max-func-lines', type=int, default=250,
                    help='Truncate functions longer than this (default 250)')
    ap.add_argument('--full', action='store_true',
                    help='Do NOT truncate large functions')
    ap.add_argument('--context', type=int, default=3,
                    help='Context lines around keyword hits (default 3)')
    ap.add_argument('--max-hits', type=int, default=6,
                    help='Max hits per keyword (default 6)')
    args = ap.parse_args()

    target = Path(args.target)
    if not target.exists():
        print(f'❌ Not found: {target}')
        return 2

    source = read_text(target)
    lines_count = len(source.splitlines())
    print(f'📂 {target}  ({lines_count:,} lines, '
          f'{target.stat().st_size:,} bytes)')

    max_lines = 10**9 if args.full else args.max_func_lines

    out = []
    def w(s=''):
        out.append(s)

    # Header
    w('=' * 80)
    w(f'EXTRACTION REPORT — {target}')
    w(f'Total lines: {lines_count}')
    w('=' * 80)

    # ── Section 0: Imports (for ccxt version context) ──
    w('\n' + '=' * 80)
    w('SECTION 0: IMPORTS (top 200 lines)')
    w('=' * 80)
    for ln, line in find_imports(source):
        w(f'{ln:6d}: {line}')

    # ── Section 1: Full function bodies ──
    w('\n' + '=' * 80)
    w('SECTION 1: ENTRY/EXIT/ORDER FUNCTION BODIES')
    w('=' * 80)
    funcs, err = extract_functions(source, FUNC_PATTERNS, max_lines)
    if err:
        w(f'[ERROR] {err}')
    elif not funcs:
        w('[WARN] No matching functions found by AST. '
          'Falling back to grep-style listing below.')
    else:
        w(f'Found {len(funcs)} matching function(s):')
        w(', '.join(f['name'] for f in funcs))
        w()
        for f in funcs:
            w('─' * 80)
            w(f'FUNCTION: {f["name"]}()  '
              f'[lines {f["start"]}–{f["end"]}, {f["total"]} total]')
            w('─' * 80)
            w(f['body'])
            w()

    # ── Section 2: Config fields ──
    w('\n' + '=' * 80)
    w('SECTION 2: RELEVANT CONFIG FIELDS')
    w('=' * 80)
    for ln, line in extract_config_fields(source):
        w(f'{ln:6d}: {line}')

    # ── Section 3: Keyword references in code ──
    w('\n' + '=' * 80)
    w('SECTION 3: KEYWORD REFERENCES IN CODE (non-Config, with context)')
    w('=' * 80)
    kw_hits = scan_keyword_hits(source, KEYWORDS, args.context, args.max_hits)
    for kw in KEYWORDS:
        hits = kw_hits.get(kw, [])
        w()
        if not hits:
            w(f'[{kw}]  NO USAGE IN CODE (only defined in Config or unused)')
            continue
        w(f'[{kw}]  {len(hits)} hit(s):')
        for ln, snippet in hits:
            w(f'  --- @ line {ln} ---')
            for sl in snippet.splitlines():
                w(f'  {sl}')

    # ── Section 4: create_order calls ──
    w('\n' + '=' * 80)
    w('SECTION 4: ALL create_order() CALLS')
    w('=' * 80)
    for ln, snippet in find_create_order_calls(source, context=2):
        w()
        w(f'--- @ line {ln} ---')
        w(snippet)

    # ── Section 5: argparse ──
    w('\n' + '=' * 80)
    w('SECTION 5: ARGPARSE add_argument() LINES')
    w('=' * 80)
    args_list = find_argparse(source)
    w(f'Total: {len(args_list)} argument(s)\n')
    for ln, snippet in args_list:
        w(f'--- @ line {ln} ---')
        w(snippet)
        w()

    # ── Section 6: GTX / postOnly ──
    w('\n' + '=' * 80)
    w('SECTION 6: GTX / postOnly OCCURRENCES')
    w('=' * 80)
    for ln, snippet in find_gtx_postonly(source):
        w()
        w(f'--- @ line {ln} ---')
        w(snippet)

    # ── Write ──
    body = '\n'.join(out)
    report_size = len(body.encode('utf-8'))
    Path(args.output).write_text(body, encoding='utf-8')

    print(f'\n✅ Report: {args.output}')
    print(f'   Size: {report_size:,} bytes  (~{report_size/1024:.1f} KB)')
    print(f'   Functions extracted: {len(funcs) if funcs else 0}')
    print(f'   Config fields: {len(extract_config_fields(source))}')
    print(f'   create_order calls: {len(find_create_order_calls(source, 2))}')
    print(f'   CLI args: {len(args_list)}')
    print()
    print('📤 أرسل محتوى الملف، أو إذا كان كبيراً:')
    print('   - افتحه وابحث عن "SECTION 1" وأرسل أول 3 دوال')
    print('   - أرسل "SECTION 4" و"SECTION 5" كاملين')
    print('   - أرسل "SECTION 3" للكلمات PO_MAX_WAIT_S و UNIFIED_ENTRY_ENABLED')
    return 0


if __name__ == '__main__':
    sys.exit(main())
