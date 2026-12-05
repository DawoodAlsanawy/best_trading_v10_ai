# ═══ [REV-BETTER-PRICE-V1-APPLIED] ═══
# ═══ [PARITY-PATCH-V1-APPLIED] ═══
# ═══ [REV-SUBBAR-ENTRY-APPLIED] ═══
# ═══ [DOTENV-APPLIED] ═══
# [RESCUE-EXIT-APPLIED]
# [LIVE-PERF-FIX-APPLIED]
# [ANALYTICS-V1-APPLIED]
# [TRAIL-SUBBARS-ONLY-APPLIED]
# [SIGNAL-BASED-SL-APPLIED]
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║      محرك التداول الثرموديناميكي الكمي – الإصدار 6.1 (محرك التفرد المطور)    ║
║    Quantum Thermodynamic Trading Engine – v6.1  (Singularity Engine)         ║
╠══════════════════════════════════════════════════════════════════════════════╣
║  تم حل مشاكل الإنزلاق السعري بروتوكولياً عبر تكميم الأوامر (Quantum Chunks)  ║
║  تم ضبط المسافات البادئة وتصحيح منطق الأوامر المعلقة الهجومية لضمان التنفيذ.  ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import argparse, json, logging, os, time, warnings
import pickle
import hashlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed, ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import traceback
import numpy as np
import pandas as pd
from scipy.stats import kurtosis, linregress, skew
from sklearn.cluster import KMeans

# ══ [LEVEL-2] Numba optional import with graceful fallback ══
try:
    from numba import njit
    _NUMBA_AVAILABLE = True
except ImportError:
    _NUMBA_AVAILABLE = False
    def njit(*args, **kwargs):
        # Fallback: no-op decorator so code still runs without numba
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        def deco(f):
            return f
        return deco

import matplotlib
matplotlib.use("Agg")
import matplotlib.gridspec as gridspec
import matplotlib.pyplot as plt

warnings.filterwarnings("ignore")

# ══ [DOTENV] Load .env into os.environ at module start ═══════════════
# Runs BEFORE _setup_logging() so that env vars from .env
# (QTT_LOG_FILE, etc.) influence logging. Searches CWD first,
# then the script directory.
_DOTENV_LOADED = 0


def _load_dotenv(path: str = ".env") -> int:
    """Load KEY=VALUE pairs from .env into os.environ.

    - Does NOT override existing os.environ entries (dotenv rule).
    - Supports: comments (#), quotes, `export KEY=value`.
    - Returns: number of NEW env vars added.
    """
    global _DOTENV_LOADED
    candidates = [path]
    try:
        _script_dir = os.path.dirname(os.path.abspath(__file__))
        candidates.append(os.path.join(_script_dir, path))
    except Exception:
        pass
    actual = None
    for _p in candidates:
        if os.path.exists(_p):
            actual = _p
            break
    if actual is None:
        _DOTENV_LOADED = 0
        return 0
    loaded = 0
    try:
        with open(actual, "r", encoding="utf-8") as _f:
            for _raw in _f:
                _line = _raw.strip()
                if not _line or _line.startswith("#"):
                    continue
                if "=" not in _line:
                    continue
                _k, _, _v = _line.partition("=")
                _k = _k.strip()
                if _k.startswith("export "):
                    _k = _k[len("export "):].strip()
                _v = _v.strip()
                if (len(_v) >= 2 and _v[0] == _v[-1]
                        and _v[0] in ("\"", "'")):
                    _v = _v[1:-1]
                if not _k:
                    continue
                if _k not in os.environ:
                    os.environ[_k] = _v
                    loaded += 1
    except Exception as _e:
        try:
            logging.getLogger("QTT6").warning(
                f"[DotEnv] load failed: {_e}"
            )
        except Exception:
            pass
    _DOTENV_LOADED = loaded
    return loaded


_load_dotenv()
# ══ [DOTENV end] ══════════════════════════════════════════════════════

# ══ [WATCH-REMOVED-MASTER] ═══════════════════════════════════════════
# Watch-then-trigger mode has been permanently disabled.
# All watch code paths (state files, signal registration, monitoring)
# short-circuit at entry via this flag. The functions themselves are
# preserved (some share utilities with legacy paths), but they are
# provably dead code now.
#
# To temporarily re-enable watch (NOT recommended):
#   Set WATCH_REMOVED = False and WATCH_MODE_ENABLED = True in Config.
# ═════════════════════════════════════════════════════════════════════
WATCH_REMOVED = True
# ═════════════════════════════════════════════════════════════════════

os.environ["LOKY_MAX_CPU_COUNT"] = "4"
# [Level-1] Prevent BLAS/OpenMP thread oversubscription in workers
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")
CACHE_DIR = "market_data_cache"
os.makedirs(CACHE_DIR, exist_ok=True)

# ══ [Cache-Health] إحصائيات عامة للجلسة ══
_CACHE_HEALTH: Dict = {
    'files_scanned': 0,
    'issues_fixed_local': 0,
    'gaps_found': 0,
    'bars_refetched': 0,
    'files_saved': 0,
}

# ═══════════════════════════════════════════════════════════════
# [DEAD-GAPS] Persistent record of gaps the exchange cannot fill.
# Once a (symbol, timeframe, start_ts, end_ts) is confirmed dead,
# we stop retrying it forever.
# ═══════════════════════════════════════════════════════════════
_DEAD_GAPS_FILE = "cache_dead_gaps.json"
_DEAD_GAPS: Dict[str, list] = {}


def _dead_gaps_load() -> None:
    global _DEAD_GAPS
    if not os.path.exists(_DEAD_GAPS_FILE):
        return
    try:
        with open(_DEAD_GAPS_FILE) as f:
            _DEAD_GAPS = json.load(f)
    except Exception:
        _DEAD_GAPS = {}


def _dead_gaps_save() -> None:
    try:
        tmp = _DEAD_GAPS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(_DEAD_GAPS, f)
        os.replace(tmp, _DEAD_GAPS_FILE)
    except Exception:
        pass


def _is_dead_gap(symbol: str, timeframe: str,
                  start_ts: int, end_ts: int) -> bool:
    """True if the entire [start_ts, end_ts] lies inside a known dead gap."""
    for (ds, de) in _DEAD_GAPS.get(f"{symbol}|{timeframe}", []):
        if ds <= start_ts and end_ts <= de:
            return True
    return False


def _mark_dead_gap(symbol: str, timeframe: str,
                    start_ts: int, end_ts: int) -> None:
    key = f"{symbol}|{timeframe}"
    lst = _DEAD_GAPS.setdefault(key, [])
    for (ds, de) in lst:
        if ds == start_ts and de == end_ts:
            return  # already recorded
    lst.append([int(start_ts), int(end_ts)])
    _dead_gaps_save()


# Load on import
try:
    _dead_gaps_load()
except Exception:
    pass
os.makedirs(CACHE_DIR, exist_ok=True)

def _setup_logging():
    """[REV-FIX v2] stdout + size-rotated file, full dates (multi-week runs).
    env: QTT_LOG_FILE (default qtt6.log, "off" disables), QTT_LOG_MAX_MB, QTT_LOG_BACKUPS."""
    import logging.handlers
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if any(getattr(h, "_qtt", False) for h in root.handlers):
        return
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                            "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh._qtt = True
    root.addHandler(sh)
    path = os.environ.get("QTT_LOG_FILE", "qtt6.log").strip()
    if path and path.lower() not in ("none", "off", "0"):
        try:
            fh = logging.handlers.RotatingFileHandler(
                path,
                maxBytes=int(float(os.environ.get("QTT_LOG_MAX_MB", "20")) * 1024 * 1024),
                backupCount=int(os.environ.get("QTT_LOG_BACKUPS", "10")),
                encoding="utf-8")
            fh.setFormatter(fmt)
            fh._qtt = True
            root.addHandler(fh)
        except Exception as _e:
            root.warning(f"[Log] file handler disabled: {_e}")


_setup_logging()
log = logging.getLogger("QTT6")


# ════════════════════════════════════════════════════════════════
# § 0  الإعدادات المركزية
# ════════════════════════════════════════════════════════════════

@dataclass
class Config:
    mode: str = "backtest"
    api_key: str = ""
    api_secret: str = ""
    testnet_url: str = "https://demo-fapi.binance.com"

    n_assets: int = 15
    min_quote_vol_usd: float = 1e8
    exclude_tokens: List[str] = field(default_factory=lambda: [
        "USDC","BUSD","TUSD","USDP","DAI","FDUSD","BVOL","IBVOL",
        "UP","DOWN","BEAR","BULL","HALF","HEDGE"
    ])

    timeframe: str = "1h"
    history_days: int = 730

    N: int = 24; W: int = 20; L: int = 10; K: int = 8
    EMA_SPAN: int = 200; ATR_PERIOD: int = 14

    W_CURV: float=1.0; W_VOL: float=1.0; W_ENTROPY: float=2.0
    W_HMM: float=2.0; W_FREE_E: float=1.0; MIN_SCORE: int=-3

    CURV_THRESHOLD: float=0.01; DH_ENTROPY_THRESHOLD: float=0.005
    DH_HMM_UPPER: float=0.01;  DH_HMM_LOWER: float=-0.01
    DF_FREE_E_THRESHOLD: float=-0.01

    # ══ التعديل ①: Kelly الجيوديسي (f* = |accel|/Γ × e^{-λT}) ════════════
    # تفرد كيلي المخمد (Sigmoid Limits)
    BASE_RISK: float = 0.02
    MIN_RISK:  float = 0.001
    MAX_RISK:  float = 0.05       # أقصى مخاطرة 5% لحماية الجسيم الصغير
    LAMBDA_KELLY: float = 0.05    # تخميد (سيصبح ديناميكياً)
    KELLY_SCALE: float = 0.50     # مقياس التحويل (تم رفعه إلى 0.50)
    RISK_PER_TRADE: float = 0.15

    LEVERAGE_BASE: float = 50.0   # نبدأ بـ 50x بقوة دفع هائلة
    LEVERAGE_MIN: int = 5
    LEVERAGE_MAX: int = 50
    LEVERAGE: int = 5
    INITIAL_CAPITAL: float = 10.0 # الانطلاق بـ 10$
    # ══ [LIVE-CAPITAL] رأس المال المتداول في Live/Testnet.
    # 0 = استخدم free من البورصة (السلوك الافتراضي).
    # >0 = رأس مال ثابت للـ sizing (لا يتأثر بحركة margin).
    LIVE_TRADING_CAPITAL: float = 0.0
    # [END-DATE-FIELD]
    BACKTEST_END_DATE: Optional[str] = None
    CAPITAL_FLOOR: float = 0.15    # قوة التنافر اللانهائية (نقطة استحالة التصفية)
    # ══ [REALISTIC FEES — Binance USDT-M Futures VIP0] ══
    # Maker: 0.020% (orders that add liquidity: entry GTX, exit post-only)
    # Taker: 0.050% (orders that cross the book: SL, TP-urgent, market)
    # These apply to BOTH entry and exit; the backtest computes each side
    # separately in _close().
    MAKER_FEE: float = 0.0002
    TAKER_FEE: float = 0.0005
    MAX_CHUNK_USD: float = 1000.0 # أقصى حجم للحزمة الكمومية الواحدة بالدولار لتجنب صدمة دفتر الأوامر
    MIN_NOTIONAL: float = 5.0
    SL_FACTOR: float = 0.5
    TP_BETAS: Tuple = (1.5,)

    FUNDING_RATE_COST: float = 0.0001
    FUNDING_INTERVAL_BARS: int = 8

    MAX_DRAWDOWN_HALT: float   = 1.00
    REDUCED_RISK_MULT: float   = 0.25
    REDUCED_RISK_MULT_50: float= 0.10
    REDUCED_RISK_MULT_70: float= 0.05
    DRAWDOWN_REDUCE_AT:  float = 0.15   # [ABL3c] 0.30 -> 0.15
    DRAWDOWN_REDUCE_AT_50: float=0.30   # [ABL3c] 0.50 -> 0.30
    DRAWDOWN_REDUCE_AT_70: float=0.50   # [ABL3c] 0.70 -> 0.50

    MAX_CONCURRENT_ASSETS: int   = 3   # [ABL6] 5 -> 3
    CORRELATION_THRESHOLD: float = 0.70

    MAX_HOLD_BARS: int = 7

    TOPO_DIV_THRESHOLD: float = 0.05

    K_MIN: int = 30 # 4h
    K_MAX: int = 60 # 4h

    # K_MIN: int = 50    # 1h
    # K_MAX: int = 100    # 1h

    KQUANT_ALPHA: float = 100.0

    COSMOLOGICAL_CONSTANT: float = 0

    OPTIMAL_ENTRY_WAIT: int=8; OPTIMAL_ENTRY_DIP: float=0.3

    REVERSAL_MIN_SCORE: int=3; LYA_WINDOW: int=20
    LYA_THRESHOLD_MULT: float=2.0

    SLIP_BASE: float=0.0003; SLIP_IMPACT: float=0.02
    MAX_SLIPPAGE_FRACTION: float=0.0002

    MAX_ADV_FRACTION: float=0.01

    TRAIN_FRACTION: float=0.50

    LIVE_POLL_SECS: int=5 ; LIVE_ORDER_TYPE: str = "MARKET"
    EPSILON: float=1e-9

    GAMMA_0: float = 0.01
    KAPPA: float = 0.1
    XI: float = 1.0
    LORENTZ_CHARGE_Q: float = 1.0
    MAX_EQUILIBRIUM_GAP: float = 0.35
    ERGODIC_DH_WINDOW: int = 12
    ERGODIC_DH_THRESHOLD: float = 0.001
    GEO_EXIT_THRESHOLD: float = 0.02   # (لن يستخدم بعد إلغاء GeoExit)

    # ══ [FILL ENGINE v1 — Adaptive Maker Execution] ══
    FILL_ENGINE_ENABLED: bool = True
    FILL_TARGET: float = 0.90           # target fill rate
    FILL_MAX_WAIT_S: int = 60           # max time to wait for fill
    FILL_RECHECK_MS: int = 300          # cancel/replace interval
    FILL_LADDER_WEIGHTS: Tuple = (0.5, 0.3, 0.2)  # 3-level ladder
    FILL_USE_LADDER: bool = True
    FILL_ADAPT_ENABLED: bool = True
    FILL_ADAPT_WINDOW: int = 20
    FILL_ENTRY_MODE: str = "hybrid"     # "maker" | "taker" | "hybrid"
    FILL_TOXICITY_THRESHOLD_BPS: float = 5.0
    # ══ [ADAPTIVE FILL v2 — Microstructure-Aware] ══
    FILL_BOOK_DEPTH: int = 20               # order book levels to fetch
    FILL_QUEUE_DEPTH_USED: int = 5          # depth used for queue estimate
    FILL_SIGMA_FAST_S: int = 5              # fast vol window (seconds)
    FILL_SIGMA_SLOW_S: int = 60             # slow vol window
    FILL_MICRO_MOMENTUM_S: int = 10         # micro-momentum lookback
    FILL_OFI_WINDOW_S: int = 5              # OFI window
    FILL_KALMAN_ALPHA: float = 0.15         # fair-price EMA alpha
    FILL_TOXIC_THRESHOLD: float = 0.65      # cancel if toxic > this
    FILL_MIN_FILL_EDGE_BPS: float = 1.5     # don't quote if edge < this
    FILL_MAX_REPRICE_PER_MIN: int = 40      # rate limit on cancel/replace
    FILL_LADDER_LEVELS: int = 5             # 5 levels instead of 3
    FILL_URGENCY_KAPPA: float = 2.0         # exponential urgency rate
    FILL_ADVERSE_SELECTION_BPS: float = 3.0 # expected adverse cost baseline

    # ══ [BACKTEST REALISM — Penetration & Fill Search] ══
    FILL_PENETRATION_BPS: float = 0.0            # 0.01% penetration required
    # [FILL-WINDOW] 15 bars was too tight: with σ_bar ≈ 1%, the theoretical
    # probability of reaching a 1% dip within 15 bars is only ~40%.
    # 25 bars recovers roughly +15pp fill rate on 1h without letting the
    # signal age past its validity window.
    FILL_ENTRY_MAX_WAIT_BARS: int = 25           # order lifetime in backtest
    FILL_APPLY_TO_EXITS: bool = True             # also apply to SL/TP
    # ══ [LEVEL-1 PERFORMANCE] ══
    PARALLEL_PROCESSING: bool = True
    PARALLEL_WORKERS: int = 1            # 0 = auto (cpu_count)
    ASSET_CACHE_ENABLED: bool = True
    ASSET_CACHE_DIR: str = "asset_cache"

    # ══ [LEVEL-2 PERFORMANCE] ══
    NUMBA_ENABLED: bool = True       # Ignored if numba not installed

    # ══ [POST-ONLY EXECUTION] ══
    PO_PENETRATION_BPS: float = 1.0      # match backtest's FILL_PENETRATION_BPS
    PO_MAX_WAIT_S: int = 0 # 200              # entry wait time (per attempt)
    PO_EXIT_MAX_WAIT_S: int = 45          # reduced from 180 to prevent long blocking
    PO_REPRICE_S: float = 3.0            # cancel/replace interval
    PO_FILL_THRESHOLD: float = 0.50      # accept partial if ≥ 50%
    PO_EXIT_FALLBACK_MARKET: bool = True # exit → market after timeout
    PO_DRIFT_BPS: float = 0.5            # reprice if target drifts > this

    # ══ [TRAILING STOP] ══
    # ══ [TRAILING STOP LOSS — Master Switch] ══
    # True  → SL يتحرك مع السعر بعد الوصول إلى TRAIL_ACTIVATE_AT_R.
    #         يُحدَّث أيضاً على البورصة عبر _sync_protective_orders.
    # False → SL يبقى ثابتاً عند مستواه عند الدخول (لا Trailing).
    #         مطبّق في الباكتيست واللايف بشكل متطابق.
    # CLI: --no-trailing لتعطيله، --trailing لإجباره.
    TRAIL_ENABLED: bool = True
    # ══ [SUB-BAR-TRAIL-PARITY] Peak/SL update only on sub-bar close ══
    # When True, peak_price and trail_sl are updated ONLY when a new
    # sub-bar (e.g., 15m) closes. No ticker, no 1m forming bar.
    # Matches backtest's ad.sub_highs/ad.sub_lows exactly.
    # Default False → preserves current ticker-based behavior.
    TRAIL_USE_SUBBARS_ONLY: bool = False
    TRAIL_ACTIVATE_MFE: float = 0.004    # activate after 0.4% MFE
    TRAIL_DISTANCE: float = 0.0015        # trail 0.3% below peak
    TRAIL_MIN_STEP: float = 0.0005       # only move SL if improvement ≥ 0.05%

    # ══ [PORTFOLIO RISK BUDGET] ══
    PORTFOLIO_HEAT_MAX: float = 0.10       # 10% total risk-at-SL across all slots
    RISK_STRENGTH_MIN: float = 0.50        # weakest signal → 0.5 × base_per_slot
    RISK_STRENGTH_MAX: float = 1.50        # strongest signal → 1.5 × base_per_slot
    MIN_RISK_PER_TRADE: float = 0.005      # 0.5% floor (skip if below)
    MAX_RISK_PER_TRADE: float = 0.030      # 3.0% ceiling per trade
    BUDGET_ENABLED: bool = True            # master switch
    # ══ [STATE MACHINE — Persistent Symbol Metadata] ══
    SYMBOL_META_FILE: str = "symbol_meta"
    RECONCILE_INTERVAL_S: int = 3600   # [PERF] 30s → 60min
    FAST_MONITOR_SECS: float = 5.0     # [EXIT] فحص سريع للمراكز
    SETUP_VERIFY_LEVERAGE: bool = True
    FILL_VERIFY_TIMEOUT_S: float = 5.0


    # ══ [ANALYTICS v1] Comprehensive Output System ══
    # All disabled by default. Enable with --analytics.
    ANALYTICS_ENABLED: bool = False
    ANALYTICS_OUTPUT_DIR: str = "analytics"
    ANALYTICS_LOG_SIGNALS: bool = True
    ANALYTICS_LOG_PORTFOLIO_TS: bool = True
    ANALYTICS_LOG_MARKET_CONTEXT: bool = True
    ANALYTICS_LOG_POSITION_EVENTS: bool = True
    ANALYTICS_EXPANDED_PNG: bool = True
    ANALYTICS_HTML_REPORT: bool = True
    ANALYTICS_HTML_TITLE: str = "QTT Analytics Report"
    ANALYTICS_BUFFER_FLUSH_SIZE: int = 500
    ANALYTICS_CONTEXT_INTERVAL_S: int = 3600   # market_context sample every N seconds
    ANALYTICS_PORTFOLIO_INTERVAL_BARS: int = 1  # snapshot every N bars

    # ══ [ML FILTER — optional signal rejection] ══
    ML_FILTER_ENABLED: bool = False       # default OFF
    ML_FILTER_MODEL_PATH: str = "ml_filter.pkl"
    ML_FILTER_THRESHOLD: float = 0.45     # may be overridden by --ml-threshold
    # ══ [TIMEFRAME SCALE — set at startup] ══
    TF_SCALE: float = 1.0         # ratio (1h / current_tf) — for bar counts
    TF_SECONDS: int = 3600        # seconds per bar
    TF_HOURS: float = 1.0         # hours per bar
    # ══ [NOTIONAL CAP — anti-compounding] ══
    MAX_ABS_NOTIONAL: float = 200_000.0     # tuned for alt liquidity
    # ══ [DYNAMIC TRAILING — volatility-scaled] ══
    TRAIL_DYNAMIC: bool = True
    TRAIL_KAPPA: float = 0.30                # tuned to 1h timeframe
    TRAIL_MIN_FRAC: float = 0.002
    TRAIL_MAX_FRAC: float = 0.008
    TRAIL_ACT_KAPPA: float = 0.40            # tuned to 1h timeframe
    TRAIL_ACT_MIN_FRAC: float = 0.003
    TRAIL_ACT_MAX_FRAC: float = 0.012
    # ══ [SIGMA-SCALED APEX] ══
    APEX_SIGMA_SCALED: bool = True
    APEX_KAPPA_PNL: float = 0.5
    APEX_KAPPA_ENERGY: float = 0.5
    APEX_KAPPA_ACCEL: float = 0.3
    # ══ [RULE-BASED FILTER] ══
    RULE_FILTER_ENABLED: bool = False
    RULE_REJECT_RVOL24_PCT: float = 0.33    # reject if below this quantile
    RULE_REJECT_DIST_HIGH_PCT: float = 0.66 # reject if above this quantile
    RULE_REJECT_TF_STD_PCT: float = 0.66
    RULE_REJECT_RANGE_POS_PCT: float = 0.66
    RULE_MIN_SCORE: int = 2                  # reject if #rules matched >= this
    # ══ [RE-ENTRY COOLDOWN — prevents close-and-reverse] ══
    REENTRY_COOLDOWN_BARS: int = 0     # bars to wait after exit on same symbol
    REENTRY_COOLDOWN_ENABLED: bool = True
    # ══ [LIVE ASSET CACHE — reuse AssetData when closed bar unchanged] ══
    LIVE_ASSET_CACHE_ENABLED: bool = True
    LIVE_ASSET_CACHE_MAX: int = 40           # max entries (safety)
    # ══ [FIXED PRICE ENTRY — no chasing] ══
    PO_FIXED_PRICE: bool = False              # use sig.price, hold it fixed
    # ══ [TF-UNIFIED SCALING] ══
    # كل المسافات بوحدة σ_price = E_therm[fi] × price.
    # كل النوافذ بالساعات الحقيقية (تُحوَّل إلى شموع عند الإقلاع).
    FRICTION_DIP_KAPPA: float = 0.0       # friction_drag = κ × σ_price
#    SL_REF_KAPPA: float = 2.0             # SL/σ = κ × uncertainty / (1 + fric×5)
#    SL_MIN_SIGMA: float = 1.0             # أدنى SL بوحدة σ
#    SL_MAX_SIGMA: float = 5.0             # أقصى SL بوحدة σ
    SL_REF_KAPPA: float = 1.5 # 1.2     # كان 2.0
    SL_MIN_SIGMA: float = 1.0 # 3.0     # كان 1.0
    SL_MAX_SIGMA: float = 5.0 # 8.0     # كان 5.0
    N_HOURS: float = 24.0                 # نافذة الميزات (ساعات)
    W_HOURS: float = 20.0                 # نافذة الإنتروبيا
    L_HOURS: float = 10.0                 # نافذة الهندسة
    ADV_HOURS: float = 24.0               # نافذة ADV
    ADV_BARS: int = 24                   # يُضبط ديناميكياً في main()
    # ══ [UNIFIED ENTRY LOGIC] ══
    # منطق موحّد بمرحلتين:
    #   Stage 1: أمر Limit عند tunnel_entry_p، انتظر UNIFIED_WAIT_BARS_1H.
    #   Stage 2: إن لم يمتلئ، وُجد زخم مؤيد + إشارة حيّة → ادخل بسعر
    #            السوق، وأعد بناء SL/TP من S_new = p - friction_drag.
    # عند UNIFIED_ENTRY_ENABLED=False، يعمل البوت كما كان (PO_FIXED_PRICE).
    UNIFIED_ENTRY_ENABLED: bool = True
    UNIFIED_WAIT_BARS_1H: int = 1            # نافذة Stage 1 (بوحدات 1h)
    UNIFIED_MAX_AGE_BARS_1H: int = 4        # أقصى عمر للإشارة (Stage 2)
    UNIFIED_MOMENTUM_KAPPA: float = 0.50     # عتبة الزخم المؤيد (× σ_bar)
    UNIFIED_REQUIRE_FRESH_SIGNAL: bool = True
    UNIFIED_FRESH_SCORE_FRAC: float = 0.85   # حداثة الإشارة (نسبة)
    # ══ [ATOMIC FILL ACCOUNTING] ══
    PO_MAX_ATTEMPTS: int = 3              # reduced from 5 (rate-limit safety)
    PO_MAX_DRIFT_BPS: float = 5.0
    PO_MIN_ACCEPT_RATIO: float = 0.01     # reject below 50% (was 0.15, comment was misleading)

    # ══ [NON-BLOCKING PENDING ORDERS] ══
    PENDING_ENABLED: bool = True
    PENDING_FILE_PREFIX: str = "pending_orders"
    PENDING_MAX_PER_CYCLE: int = 3        # cap new placements per loop
    PENDING_REST_CHECK_EVERY: int = 2     # check each pending order every N loops

    # ══ [SMART OHLCV FETCH] ══
    SMART_OHLCV_ENABLED: bool = True
    # ══ [SR-PROTECTED-SL] REVERSED LOGIC ══
    # BUY : a strong SUPPORT must sit between entry and SL
    #       (SL is protected from above)
    # SELL: a strong RESISTANCE must sit between entry and SL
    #       (SL is protected from below)
    SR_FILTER_ENABLED: bool = False       # off by default
    SR_LOOKBACK: int = 60                 # 10 days @ 4h
    SR_MIN_TOUCHES: int = 3               # strong, not casual
    SR_TOUCH_TOLERANCE: float = 0.003     # 0.3% cluster tolerance
    SR_MIN_GAP_BARS: int = 10
    SR_STRENGTH_THRESHOLD: float = 2.0    # stronger threshold
    SR_DECAY_TAU: float = 80.0
    SR_SL_PROXIMITY: float = 0.008        # 0.8% max gap SL↔level
    SR_VOLUME_WEIGHT: float = 1.5
    SR_MIN_GAP_FRAC: float = 0.001        # 0.1% min gap SL↔level
    # ══ [KILL SWITCH — HMAC-authenticated] ══
    KILL_SWITCH_ENABLED: bool = True
    KILL_SWITCH_SECRET: str = ""          # from env or CLI
    KILL_SWITCH_FILE: str = "kill_switch.json"
    KILL_SWITCH_POLL_S: int = 5
    KILL_STATE_ARMED: str = "ARMED"
    KILL_STATE_WARNING: str = "WARNING"
    KILL_STATE_TRIGGERED: str = "TRIGGERED"
    # ══ [THRESHOLD MODE] ══
    # True  → use the ABSOLUTE thresholds (DH_ENTROPY_THRESHOLD,
    #         DF_FREE_E_THRESHOLD, DH_HMM_UPPER, DH_HMM_LOWER).
    #         This is the original design.
    # False → use Z-SCORE thresholds (DH_ENTROPY_Z, ...), the experiment.
    # The diagnostic showed the z-score experiment produced 1.8× signals
    # and a different score distribution. Restored to absolute.
    USE_ABSOLUTE_THRESHOLDS: bool = True

    # Z-score thresholds (kept for the opt-in path)
    DH_ENTROPY_Z: float = -1.0
    DF_FREE_E_Z:  float = -1.0
    DH_HMM_UPPER_Z: float = 0.5
    DH_HMM_LOWER_Z: float = -0.5

    # ══ [ADAPTIVE FIX #2] Data-bound K ══
    # Prevents degenerate clustering when train data is small (e.g. 4h TF).
    K_MIN_TRAIN_POINTS_PER_CLUSTER: int = 100
    K_SKIP_IF_DEGENERATE: bool = True
    K_DEGENERATE_H_RATIO: float = 0.25
    # ══ [SL WIDENING — breathing room] ══
    # Multiplier on the geodesic SL/TP distance. Compensates for the fact
    # that compute_geodesic_stop yields 1.0–1.5% on most assets, which is
    # smaller than typical hourly noise. Widen both SL and TP so R/R is
    # preserved while giving trades room to survive normal volatility.
    #   1.0 → original tight SL
    #   1.5 → moderate widening
    #   2.0 → recommended starting point
    #   2.5 → aggressive widening (fewer SL hits, larger drawdowns)
    SL_WIDEN_MULT: float = 1.5
    MAX_SL_FRAC = 0.01

    # ══ [ADAPTIVE FIX #3] Tick-based penetration ══
    # WIF has 0.254 ticks/bps → 1 bps < 1 tick → orders can't fill properly.
    PO_USE_TICK_PENETRATION: bool = True

    # ══ [ADAPTIVE FIX #4] Dynamic MIN_SCORE (per-asset quantile) ══
    DYNAMIC_MIN_SCORE_ENABLED: bool = False   # opt-in
    DYNAMIC_MIN_SCORE_Q: float = 0.95
    # ══ [DATA AUTO-CONFIG] ══
    # These values are IGNORED at runtime — _resolve_data_params() in main()
    # overrides them based on (mode, timeframe, --history-days).
    # Kept only as fallbacks if main() is bypassed (tests, imports).
    LIVE_HISTORY_DAYS: int = 730
    LIVE_TAIL_BARS: int = 800
    LIVE_MIN_BARS_FOR_PROCESS: int = 300
    # ══ [LIQ AWARENESS] Liquidation safety envelope ══
    LIQ_SAFETY_MULT: float = 1.5          # SL gap × this < Liq gap
    LIQ_EMERGENCY_PROGRESS: float = 0.7    # 70% toward Liq → emergency exit
    LIQ_FALLBACK_MMR: float = 0.02         # 2% if exchange MMR unavailable
    LIQ_ENABLED: bool = True               # master switch (for testing)
    # ══ [LAYER 7 — Broker-side protective orders] ══
    PROTECTIVE_ORDERS_ENABLED: bool = True
    PROTECTIVE_WORKING_TYPE: str = "MARK_PRICE"
    PROTECTIVE_SYNC_MIN_STEP_FRAC: float = 0.001   # 0.1% SL movement → resync
    # ══ [SL LIMIT] تحويل SL من STOP_MARKET إلى STOP_LIMIT ══
    # True  → SL = STOP_LIMIT @ sl±buffer (bounded slippage, maker fee)
    # False → SL = STOP_MARKET (current behavior — taker, unbounded slippage)
    PROTECTIVE_SL_USE_LIMIT: bool = True
    PROTECTIVE_SL_LIMIT_BUFFER_FRAC: float = 0.002   # 0.2% buffer
    # ══ [SL LIMIT end] ══
    PROTECTIVE_MAX_RETRIES: int = 2
    # ══ [LAYER 4 — Live price feed for SL/TP checks] ══
    # ad.closes[-1] only refreshes on new bar; on 1h it's frozen for up to
    # 60 min. Ticker gives fresh price every poll (weight=2). Physics
    # checks (Apex, Topo-Div) keep using ad.closes[-1] for reproducibility.
    LIVE_PRICE_ENABLED: bool = True
    LIVE_PRICE_RATE_WEIGHT: float = 2.0
    LIVE_PRICE_FALLBACK_TO_STALE: bool = True

    # ══ [LAYER 5 — Emergency exit near Liq] ══
    LIQ_EMERGENCY_ENABLED: bool = True
    # Refresh exchange-reported Liq when progress crosses this threshold.
    LIQ_EMERGENCY_REFRESH_AT: float = 0.40
    # Cooldown between refreshes of the same symbol.
    LIQ_EMERGENCY_REFRESH_COOLDOWN_S: int = 30
    # Warn user if LiqProximity triggers too often (unsafe leverage regime).
    LIQ_EMERGENCY_WARN_AT: int = 5
    # ══ [SMART ENTRY — 4-layer dip model] ══
    # Layer 1: ATR-based base dip
    ENTRY_ATR_MULT: float = 0.40            # base_dip = k × ATR
    ENTRY_MIN_DIP_MULT: float = 0.15        # clamp: ≥ 0.15 × ATR
    ENTRY_MAX_DIP_MULT: float = 1.00        # clamp: ≤ 1.00 × ATR
    # Layer 2: regime scaling
    ENTRY_REGIME_SCALE: bool = True
    ENTRY_REGIME_LOOKBACK: int = 100
    ENTRY_REGIME_RANGING_MULT: float = 0.60
    ENTRY_REGIME_TRENDING_MULT: float = 1.00
    ENTRY_REGIME_EXPLOSIVE_MULT: float = 1.30
    # Layer 3: structure anchor (nearest swing)
    ENTRY_STRUCTURE_ANCHOR: bool = True
    ENTRY_STRUCTURE_MIN_ADV_USD: float = 1e8   # only liquid assets
    ENTRY_STRUCTURE_RANGE_MULT_LO: float = 0.30  # don't anchor closer than this × dip
    ENTRY_STRUCTURE_RANGE_MULT_HI: float = 2.00  # don't anchor farther than this × dip
    ENTRY_STRUCTURE_BUFFER_MULT: float = 0.10    # buffer above support = 0.1 × ATR
    # Layer 4: time decay (applied during repricing)
    # [DISABLED] Restored from diagnostic: with base dip = 0.34%,
    # Stage-3 decays it to 0.10% — essentially a market order.
    # With the restored friction dip (≈2%), time decay would chase
    # the market down and destroy the mean-reversion edge.
    ENTRY_TIME_DECAY: bool = False
    ENTRY_TIME_DECAY_BARS_1: int = 5
    ENTRY_TIME_DECAY_BARS_2: int = 10
    ENTRY_TIME_DECAY_BARS_3: int = 15
    ENTRY_TIME_DECAY_BARS_4: int = 20
    ENTRY_TIME_DECAY_MULT_1: float = 0.70
    ENTRY_TIME_DECAY_MULT_2: float = 0.50
    ENTRY_TIME_DECAY_MULT_3: float = 0.30
    # ══ [SUB-BAR PRECISION] ══
    # Resolves intrabar path ambiguity in backtest by using finer bars
    # around the entry bar and (optionally) exit bars.
    SUBBARS_ENABLED: bool = True
    SUBBARS_REFINE_ENTRY_ONLY: bool = True    # True → refine entry bar only
                                              # False → refine all bars (heavy)
    SUBBARS_MAX_ASSETS: int = 0               # 0 = no cap (all symbols)
    # ══ [ADVANCED TRAILING — Physics-Adaptive Chandelier] ══
    TRAIL_ADVANCED_ENABLED: bool = True
    # Chandelier: SL = peak - k × ATR_current
    TRAIL_CHANDELIER_K: float = 0.50
    TRAIL_ACTIVATE_SIGMA_MULT: float = 0.40
    TRAIL_RATCHET_LEVELS: Tuple = (
        (0.4, 0.10),
        (0.6, 0.30),
        (0.8, 0.50),
        (1.0, 0.70),
        (1.5, 1.20),
        (2.0, 1.70),
        (3.0, 2.70),
        (4.0, 3.70),
        (5.0, 4.70),
    )
    TRAIL_MIN_R_FRACTION: float = 1
    TRAIL_PHYSICS_ENABLED: bool = True
    TRAIL_ACCEL_SCALE: float = 0.005
    TRAIL_FRICTION_SCALE: float = 0.15
    TRAIL_GAUGE_SCALE: float = 0.20
    TRAIL_PHYSICS_CLAMP: Tuple = (0.7, 1.3)
    TRAIL_REGIME_ENABLED: bool = True
    TRAIL_REGIME_LOOKBACK: int = 100
    TRAIL_REGIME_EXPLOSIVE_MULT: float = 1.1
    TRAIL_REGIME_TRENDING_MULT: float = 1.0
    TRAIL_REGIME_RANGING_MULT: float = 0.9
    TRAIL_LEGACY_FLOOR_ENABLED: bool = True
    # Structure anchoring
    TRAIL_STRUCTURE_ENABLED: bool = True
    TRAIL_STRUCTURE_LOOKBACK: int = 50
    TRAIL_STRUCTURE_BUFFER_SIGMA: float = 0.3
    # Time decay
    TRAIL_TIME_DECAY_ENABLED: bool = True
    TRAIL_TIME_DECAY_BARS: int = 20
    TRAIL_TIME_DECAY_FACTOR: float = 0.85
    TRAIL_TIME_DECAY_MIN_MULT: float = 0.5
    # API throttling
    TRAIL_MIN_STEP_FRAC: float = 0.0015
    TRAIL_UPDATE_MIN_INTERVAL_S: int = 3

    # ══ [LATENCY FIX — Exits] ══
    # Urgent exits (Emergency SL, Hard TP, LiqProximity) must not wait
    # for post-only. They cross the spread (marketable limit) — cost is
    # ~1 spread (~2-5 bps), not the 5-25% slippage of a raw market order.
    PO_EXIT_MAX_WAIT_S: int = 12            # was 45 (still used for soft exits)
    PO_EXIT_URGENT_WAIT_S: int = 4          # for SL/TP/LiqProximity
    PO_EXIT_URGENT_CROSS_SPREAD: bool = True
    # ══ [APEX-PARITY] Backtest↔Live parity for Apex/Topo-Div exits ══
    # Backtest returns immediately at bar close, but live placed
    # them as post-only GTX (often unfilled). These flags fix it:
    #   - PO_EXIT_APEX_URGENT → treat Apex/Topo-Div as taker exits
    #     (apply slippage in backtest, use marketable in live)
    #   - PO_EXIT_APEX_MARKET_FALLBACK → market order if marketable
    #     somehow fails to fill within the wait window
    PO_EXIT_APEX_URGENT: bool = True
    PO_EXIT_APEX_MARKET_FALLBACK: bool = True
    # ══ [BACKTEST↔LIVE PARITY] ══
    # When True, backtest behaves like live:
    #   - Uses the same entry timeout as live (PO_MAX_WAIT_S seconds)
    #   - Applies time-decay repricing (if ENTRY_TIME_DECAY enabled)
    #   - Applies LevCap (caps leverage by MMR)
    #   - Applies LiqGate (rejects signals with SL too close to Liq)
    # Set to False to restore the legacy "generous" backtest.
    SIMULATE_LIVE_FAITHFULLY: bool = True
    # ══ [FIX 1 — TRAILING ACTIVATION AT R-MULTIPLE] ══
    # Old design activated trailing after a fixed MFE (0.4%), which was
    # often BELOW the SL distance. So SL moved above entry on tiny moves
    # and killed 52% of trades with a "profitable SL" that capped gains.
    # New design: trailing only activates after N × sl_dist_initial of MFE.
    TRAIL_ACTIVATE_AT_R: float = 1.5    # activate at +1R of profit

    # ══ [FIX 2 — REGIME FILTER] ══
    # Skip signals when EMA200 slope (over lookback) is too steep
    # relative to ATR. Mean-reversion hates trending markets.
    REGIME_FILTER_ENABLED: bool = False
    REGIME_EMA_LOOKBACK: int = 50
    REGIME_SLOPE_ATR_MAX: float = 2.0   # |slope×bars|/ATR > this → skip

    # ══ [FIX 3 — TIME-BASED KILL] ══
    # If after N bars the trade hasn't reached TIME_KILL_MIN_R, close it.
    TIME_KILL_ENABLED: bool = False # الاصل False
    TIME_KILL_BARS: int = 10 # كان 10            # bars to wait (TF-scaled)
    TIME_KILL_MIN_R: float = 0.5  # كان 0.5        # must reach +0.5R by then

    # ══ [FIX 4 — PARTIAL TAKE-PROFIT] ══
    # Close PARTIAL_TP_PCT of the position at +PARTIAL_TP_R, let the
    # rest ride with trailing.
    PARTIAL_TP_ENABLED: bool = True
    PARTIAL_TP_R: float = 1.5           # [ABL4a] 3.0 -> 1.5
    PARTIAL_TP_PCT: float = 0.60         # close 50% at that level
    TP_MULT: float = 5.0    # كان 2.0 → الآن 1.5 (R:R = 1.5)
    APEX_ENABLED: bool = True     # عطّله مؤقتاً حتى نضبط عتباته

    # ══ [BREAKEVEN SL — protect trades that reach +N R] ══
    # عند تفعيل --no-trailing، يعمل هذا الميكانيزم المستقل.
    # يحمي 30% من الصفقات التي تلمس +1R قبل الانعكاس.
    BREAKEVEN_ENABLED: bool = True
    BREAKEVEN_AT_R: float = 1.0

    # ══ [BREAKEVEN ESCAPE] reversal-confirmed exit at entry ══
    # When the market is confirmed reversed against our position,
    # the TP is moved to entry ± small_gain. Bounces exit flat
    # instead of a full SL loss. Zero additional risk.
    # ══ [BREAKEVEN ESCAPE] reversal-confirmed exit at entry ± small_gain ══
    # [BEEsc-INTENT-FIX] مطابق لنية المالك:
    #   • يعمل فقط على الصفقات الخاسرة التي لم تكن رابحة سابقاً (MFE guard)
    #   • يُطلق فقط عند انعكاس مؤكد (إشارة معاكسة أو هبوط عميق 0.80R)
    #   • يخرج بهامش صغير موجب يغطي الرسوم (+0.15R)
    #   • BEEsc-Cancel يستخدم high لا close لكشف الارتداد الحقيقي
    BREAKEVEN_ESCAPE_ENABLED: bool = False
    BREAKEVEN_ESCAPE_PRICE_MOVE_R: float = 0.10      # كان 0.30
    BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP: bool = True
    BREAKEVEN_ESCAPE_EMA_LOOKBACK: int = 50
    BREAKEVEN_ESCAPE_SIGNAL_ENABLED: bool = True     # كان False
    BREAKEVEN_ESCAPE_SIGNAL_MAX_AGE_BARS: int = 6
    BREAKEVEN_ESCAPE_SIGNAL_SCORE_MULT: float = 1.15
    BREAKEVEN_ESCAPE_MIN_PROFIT_R: float = 0.15      # كان 0.0
    BREAKEVEN_ESCAPE_RESPECT_PARTIAL: bool = False
    BREAKEVEN_ESCAPE_CANCEL_KAPPA: float = 0.0
    BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY: bool = False
    BREAKEVEN_ESCAPE_CANCEL_SR_CHECK: bool = False
    BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK: int = 60
    # ══ [BEEsc-INTENT-FIX] — NEW FIELDS ══
    # لا تُطلق BEEsc إذا وصلت الصفقة إلى ربح ≥ هذا الحد (بوحدات R).
    # هذا يحمي "منطقة الربح" — حماياتها الخاصة (Partial/Trail/TP) تتولاها.
    BREAKEVEN_ESCAPE_MFE_GUARD_R: float = 0.50
    # استخدم high للكشف عن الارتداد (أدق من close، يمنع إلغاء cancel الوهمي)
    BREAKEVEN_ESCAPE_CANCEL_USE_HIGH: bool = True
    # مهلة مسموحة بين إغلاق صفقة وإعادة فتحها في نفس الرمز داخل BEEsc-Cancel
    BREAKEVEN_ESCAPE_CANCEL_MIN_BOUNCE_SIGMA: float = 1.0

    # ══ [SINGULARITY TIMING LAYER 1 — EMERGING] ══
    # طبقة توقيت تكشف الرنين الكسري قبل الانفجار بدقائق وتُعجّل
    # الأمر المعلّق دون تغيير أي منطق آخر. معطّلة افتراضياً.
    SING_TIMING_ENABLED: bool = False       # المفتاح الرئيسي
    # [DEPRECATED — تم استبدالها بالمراتب المئوية]
    # SING_RESONANCE_THETA, SING_JERK_MIN, SING_JERK_LAMBDA,
    # SING_JERK_PERSIST, SING_RHO_EMERGING, SING_RHO_ACTIVE
    # احتُفظ بها للتوافق مع الإصدارات السابقة، لكنها غير مستخدمة.
    SING_PENDING_WAIT_EMERGING: int = 2     # شموع الانتظار في EMERGING
    SING_PENDING_WAIT_ACTIVE: int = 1       # شموع الانتظار في ACTIVE
    # ══ [Percentile Thresholds] ══
    SING_LOOKBACK_BARS: int = 200
    SING_PCT_EMERGING: float = 0.70
    SING_PCT_ACTIVE: float = 0.90
    SING_PCT_AGAINST_DECAY: float = 0.50
    # ══ [SINGULARITY TIMING LAYER 2 — ACTIVE MARKETABLE] ══
    # عند حالة ACTIVE، يستبدل الأمر GTX بأمر Marketable Limit
    # يقطع السبريد جزئياً ليمتلئ فوراً. معطّلة افتراضياً.
    SING_ACTIVE_MARKETABLE: bool = True
    SING_ACTIVE_PENETRATION_BPS: float = 3.0   # اختراق السبريد
    SING_ACTIVE_MAX_SLIP_BPS: float = 15.0     # أقصى انزلاق عن سعر النفق
    SING_ACTIVE_MIN_FILL_RATIO: float = 0.5    # أدنى نسبة امتلاء مقبولة
    LIVE_PARTIAL_WAIT_S = 30.0
    # ══ [SINGULARITY TIMING LAYER 3 — Funding Guard + Risk Boost] ══
    # 3A: Funding Guard — تجنّب الدخول قبل موعد التمويل بـ N دقيقة.
    # 3B: Resonance Risk Boost — رفع المخاطرة عند ACTIVE.
    # كلاهما معطّل افتراضياً.
    SING_FUNDING_GUARD_ENABLED: bool = False    # 3A
    SING_FUNDING_GUARD_MINUTES: int = 30         # نافذة التجنّب
    SING_FUNDING_HOURS_UTC: Tuple = (0, 8, 16)   # مواعيد Binance الثابتة
    SING_RISK_BOOST_ENABLED: bool = False        # 3B
    SING_RISK_BOOST_ACTIVE: float = 1.20         # مضاعف المخاطرة في ACTIVE
    SING_RISK_BOOST_EMERGING: float = 1.00       # مضاعف في EMERGING (لا تغيير)
    # ══ [SING-TIMING Layer 1 — Percentile Thresholds] ══
    # بدلاً من عتبات مطلقة (التي لا تتكيف مع تقلب كل أصل)، نستخدم
    # مراتب مئوية محسوبة من نافذة زمنية متدحرجة على geodesic_accel.
    SING_LOOKBACK_BARS: int = 200         # نافذة حساب المراتب
    SING_PCT_EMERGING: float = 0.70       # أعلى 30% → EMERGING
    SING_PCT_ACTIVE: float = 0.90         # أعلى 10% → ACTIVE
    SING_PCT_AGAINST_DECAY: float = 0.50  # إذا كان التسارع في الاتجاه المعاكس

    # ══ [TRADE FILTER — Pre-entry rejection] ══
    # فلتر متعدد الإشارات يعمل داخل build_signals قبل إضافة الإشارة.
    # يقبل الإشارة إلا إذا اجتمع عليها عدد كافٍ من "أصوات الرفض".
    #
    # ملاحظة مهمة: FILTER_USE_ACTION_BIAS معطّل افتراضياً لأن
    # التشخيص أظهر أنه انحياز نظام (85% احتمال) وليس حافة حقيقية.
    # فعّله فقط إذا أثبتت اختبارات الاستقرار الزمني أنه حقيقي.
    FILTER_ENABLED: bool = False        # المفتاح الرئيسي (معطّل افتراضياً)

    # الأصوات الفردية (كل صوت = سبب مستقل للرفض)
    FILTER_USE_ACTION_BIAS: bool = False   # ⚠️ انحياز نظام — معطّل
    FILTER_USE_EMA_SLOPE: bool = True      # ✅ بنيوي — مفعّل
    FILTER_USE_HIGH_ATR: bool = True       # ✅ عام — مفعّل
    FILTER_USE_FRICTION_DRAG: bool = True  # ✅ هندسي — مفعّل

    # العتبات
    FILTER_ATR_FRAC_MAX: float = 0.024      # atr_frac فوق هذا = تقلب مرتفع
    FILTER_FRICTION_DRAG_MAX: float = 2.5   # friction_drag/sl_dist فوق هذا = R:R ضعيف

    # الحد الأدنى للأصوات المطلوبة للرفض
    FILTER_MIN_VOTES: int = 2               # يحتاج صوتين على الأقل

    # التسجيل والتحليل
    FILTER_LOG_REJECTIONS: bool = False     # سجّل كل رفض في LOG
    # ══ [WATCH-THEN-TRIGGER — proximity + structure gate] ══
    WATCH_MODE_ENABLED: bool = False
    WATCH_PROX_KAPPA: float = 0.5
    WATCH_SWING_LOOKBACK: int = 60
    WATCH_SWING_BUFFER_MULT: float = 0.3
    WATCH_OPP_P_ACT_MIN: float = 0.35
    WATCH_OPP_SCORE_RATIO: float = 0.85
    WATCH_OPP_ACCEL_RATIO_MAX: float = 2.0
    WATCH_PHASE1_TIMEOUT_BARS_1H: int = 16
    WATCH_PHASE1_ABORT_SCORE: float = 0.5
    WATCH_PHASE1_ABORT_P_ACT: float = 0.30
    WATCH_FILE_PREFIX: str = "watch_signals"
    WATCH_MAX_PER_CYCLE: int = 5          # cap triggers per loop iteration
    # ══ [OPPOSITE-SIGNAL ADAPTIVE TP] ══
    # عندما تظهر إشارة معاكسة على نفس الأصل لمركز مفتوح،
    # يُنقل TP للمركز إلى موقع tunnel_entry_p للإشارة المعاكسة،
    # بشرط أن يكون ذلك أقرب إلى الدخول (monotonic) وأعلى من حد ربح أدنى.
    OPP_TP_ENABLED: bool = False
    OPP_TP_SCORE_MULT: float = 1.20          # score_opp ≥ 1.2 × score_entry
    OPP_TP_MIN_PROFIT_R: float = 0.5         # ربح أدنى مضمون بوحدات R
    OPP_TP_MIN_DELTA_R: float = 0.3          # تحسّن أدنى لنقل TP
    OPP_TP_MAX_AGE_BARS: int = 4             # عمر الإشارة المعاكسة
    OPP_TP_RESPECT_PARTIAL: bool = True      # لا تنقل TP تحت trigger partial

    # ══ [SIGNAL-BASED SL] ══
    # When enabled, if a NEW same-direction signal appears on a symbol
    # with an open position, raise SL to the new signal's SL level
    # (ratchet-only, never widens).
    #
    # Ratchet rule (BUY):  new_sl = max(current_sl, sig.sl)
    # Ratchet rule (SELL): new_sl = min(current_sl, sig.sl)
    #
    # Filters (all must pass):
    #   - S_new.action == pos.action
    #   - S_new.score >= pos.score × SIGNAL_SL_MIN_SCORE_RATIO
    #   - |new_sl - current_sl| / current_sl >= SIGNAL_SL_MIN_IMPROVEMENT
    #   - new_sl is SIGNAL_SL_SAFETY_MARGIN away from current price
    #   - If SIGNAL_SL_PROTECT_PROFIT_ONLY: new_sl above entry (BUY) / below (SELL)
    #
    # BEEsc interaction:
    #   - SIGNAL_SL_ALLOW_ABOVE_BEESC=True: SL may cross BEEsc level.
    #     When it does, BEEsc is disabled for this trade (SL takes priority).
    #   - False: SL clamped to BEEsc level.
    #
    # Design note: SL updates are EVENT-DRIVEN (only on new signals),
    # NOT continuous trailing. This avoids the "cut every winner" failure
    # mode of Smart Center, while still protecting unrealized gains.
    #
    # Enable via --signal-based-sl CLI flag.
    SIGNAL_BASED_SL_ENABLED: bool = False
    SIGNAL_SL_MIN_SCORE_RATIO: float = 1.5
    SIGNAL_SL_MIN_IMPROVEMENT: float = 0.005
    SIGNAL_SL_SAFETY_MARGIN: float = 0.001
    SIGNAL_SL_PROTECT_PROFIT_ONLY: bool = False
    SIGNAL_SL_ALLOW_ABOVE_BEESC: bool = True

    # ══ [RESCUE EXIT — Loss Zone Guardian] ══
    # Fills the "dead zone" between BEEsc trigger and SL.
    # Math: P_rescue = P_BM × f_phys × f_time
    #       Exit if P_rescue < max(1 - L/L_SL - margin, floor)
    #
    # Opt-in only: enable via --rescue-exit
    # Behavior with flag OFF: zero overhead, zero behavior change
    RESCUE_EXIT_ENABLED: bool = False
    RESCUE_EXIT_MODE: str = "conservative"   # conservative | moderate | aggressive
    RESCUE_ONLY_AFTER_BEESC: bool = True     # start rescue only after BEEsc fired
    RESCUE_MIN_BARS_AFTER_BEESC: int = 2     # min bars in dead zone before rescue
    RESCUE_MARGIN: float = 0.05              # safety buffer for exit rule
    RESCUE_FLOOR: float = 0.15               # absolute P_floor (min hope to stay)
    RESCUE_ACCEL_KAPPA: float = 0.5          # accel contribution to drift
    RESCUE_GAUGE_KAPPA: float = 0.3          # gauge contribution to drift
    RESCUE_PHYS_GAMMA: float = 0.5           # physics multiplier strength
    RESCUE_PHYS_MIN: float = 0.4             # clip f_phys low
    RESCUE_PHYS_MAX: float = 1.6             # clip f_phys high
    RESCUE_DRIFT_HIST_BARS: int = 20         # drift estimation window
    RESCUE_LOG_VERBOSE: bool = False         # log every rescue check

    # ══ [WATCH ENTRY OFFSET — dynamic, fills on touch] ══
    # الأمر يُوضع في اتجاه يواجه السعر الهابط/الصاعد، ليملأ عند أول تلامس.
    # BUY : order = tunnel + offset  (above)
    # SELL: order = tunnel − offset  (below)
    WATCH_OFFSET_VOL_KAPPA: float = 0.00001   # جزء من σ_bar
    WATCH_OFFSET_ADV_TIERS: Tuple = (
        (1e10, 1.0),   # ADV ≥ 10B → ×1.0
        (1e9,  1.3),   # ADV ≥ 1B  → ×1.3
        (1e8,  1.8),   # ADV ≥ 100M → ×1.8
        (1e7,  3.0),   # ADV ≥ 10M → ×3.0
        (0.0,  5.0),   # ADV < 10M → ×5.0
    )
    WATCH_OFFSET_MAX_BPS: float = 30.0
    WATCH_OFFSET_MIN_BPS: float = 1.0

    # ══ [CONFIRMATION ENTRY — 1-bar momentum filter] ══
    # After the signal fires at close of bar N, wait for bar N+1.
    # Enter ONLY if the market moved in our direction by at least
    # CONFIRM_KAPPA × σ_bar × close[N]. Filters out the ~48% of
    # trades whose MFE never exceeded 0.5% (premature signals).
    CONFIRM_ENTRY_ENABLED: bool = False
    CONFIRM_KAPPA: float = 0.20

    # ══ [GAUGE FILTER — الأداء المُتحقَّق منه] ══
    # بناءً على تحليل 6973 صفقة على 365 يوم:
    #   BUY + gauge>p60: avg_pnl $99.89 (+178%), Sharpe 2.571
    #   SELL ضعيف دائماً: أفضل حالة top10% = avg $59/صفقة
    # النتيجة: SELL يحتاج عتبة عالية جداً أو إلغاء كامل
    GAUGE_FILTER_ENABLED: bool = True
    GAUGE_PERCENTILE_BUY: float = 0.60
    GAUGE_PERCENTILE_SELL: float = 0.95   # [ABL8b] 0.85 -> 0.95
    GAUGE_MIN_SAMPLES: int = 500       # أدنى عينة لحساب percentile
    # [ABL10] confirmed BUY-only across 2024/2025/2026:
    # Min Sharpe 1.606 (vs 0.937 baseline), GeoFinal $1,873
    GAUGE_DISABLE_SELL: bool = True    # Default: BUY-only
    SELL_ONLY: bool = False
    BUY_ONLY:  bool = False

    # ══ [SELL-RND] معاملات بحث SELL المستقل ══
    # عند SELL_ENABLED=False، هذا كله غير مفعّل.
    # BUY غير متأثر إطلاقاً.
    SELL_ENABLED: bool = False              # master switch
    SELL_MIN_SCORE: int = 3                 # independent from BUY
    SELL_MIN_ZDEV: float = 1.5              # independent from BUY
    SELL_GAUGE_PCT: float = 0.95            # current default
    SELL_REQUIRE_EMA_DOWN: bool = False     # trend-aligned SELL
    SELL_MAJOR_ONLY: bool = False           # only BTC/ETH/SOL/BNB
    SELL_MIN_ATR_FRAC: float = 0.0          # 0 = no gate
    SELL_MAJOR_PAIRS: Tuple = ("BTC/USDT", "ETH/USDT",
                                "SOL/USDT", "BNB/USDT")

    # ══ [PERF-FIX] KMeans tuning (5x speedup on the biggest hot spot) ══
    # n_init 15→3   : inertia diff <2% in practice, 5x faster
    # max_iter 500→100 : convergence typically at ~30-50 iterations
    KMEANS_N_INIT: int = 1
    KMEANS_MAX_ITER: int = 50

    # ══ [PERF-FIX] Parallel retrain via ThreadPoolExecutor ══
    # sklearn KMeans releases the GIL → concurrent calls scale on multi-core.
    LIVE_PARALLEL_RETRAIN: bool = True
    LIVE_PARALLEL_WORKERS: int = 4
    # ══ [LIVE-PARITY-SPEED] Low-latency candle close & entry parity ══
    LIVE_PARALLEL_OHLCV: bool = True
    LIVE_OHLCV_WORKERS: int = 8
    LIVE_KM_CACHE_HOURS: float = 1.0      # reuse KMeans model unless K changes
    LIVE_WAKE_ON_CLOSE: bool = True        # wake right at candle close + 0.4s
    LIVE_MAX_ENTRY_GAP_SIGMA: float = 3.0  # sanity cap in sigma_bar (0=disabled)
    LIVE_ALLOW_CROSSED_LIMIT: bool = True  # on crossed target / -5022 -> Limit @ target

    # ══ [REVERSAL-CONFIRM] Touch-and-Bounce on SUB-BARS ══
    # Main TF gives (action, target, close_idx).
    # Sub-bar TF confirms entry via TOUCH → BOUNCE.
    REVERSAL_CONFIRM_ENABLED: bool = False
    REVERSAL_TOUCH_SUBBARS:  int   = 20       # 5h @ 15m sub-bar
    REVERSAL_BOUNCE_SUBBARS: int   = 4        # 1h @ 15m sub-bar
    REVERSAL_MAX_HOURS:      float = 24.0     # signal validity window
    REVERSAL_CONFIRM_MODE:   str   = "close_back"
    REVERSAL_CONFIRM_KAPPA:  float = 0.20     # for sigma_bounce mode
    REVERSAL_FILL_AT:        str   = "target"  # [REV-FIX v1] realizable: confirm-bar close (was "target")

    # ══ [ESCAPE] Physics-based switch from GTX to Market ══
    # The decision uses two quantities derived from stored signal-time
    # physics + the live ticker:
    #   d_sigma = |p_now − target| / (σ_bar · target)
    #   rho     = |accel| · (1 + gauge) / (friction · d_sigma + ε)
    REVERSAL_ESCAPE_ENABLED: bool = True
    REVERSAL_ESCAPE_D_SIGMA_MIN: float = 1.0
    REVERSAL_ESCAPE_D_SIGMA_MAX: float = 2.0
    REVERSAL_ESCAPE_RHO_THRESHOLD: float = 1.5
    REVERSAL_ESCAPE_CHECK_INTERVAL_S: float = 5.0   # [REV-FIX v1] escape logic removed (unused)
    # ══ [REV-FIX v1] reversal-confirm live/backtest parity knobs ══
    REV_WATCHER_CAP: int = 50                 # memory cap ONLY (watchers never use position slots)
    REV_FILL_MAX_WAIT_S: float = 300.0 # was 90.0         # total time budget of the non-blocking FILLING state
    REV_REPRICE_S: float = 300.0  # was 5.0              # cancel/replace cadence (post-only at best bid/ask)
    # ══ [SUB-BAR ENTRY] الدخول عند إغلاق شمعة التأكيد ══
    # True  → Limit maker عند سعر إغلاق شمعة التأكيد (مطابق للـ backtest)
    # False → Marketable limit عند best bid/ask (السلوك الأصلي)
    # ملاحظة: الدخول يكون فقط إذا لم يتحرك السعر أكثر من
    # REV_SUBBAR_ENTRY_MAX_DRIFT_BPS منذ إغلاق شمعة التأكيد.
    REV_SUBBAR_ENTRY_ENABLED: bool = True
    REV_SUBBAR_ENTRY_PEN_BPS: float = 2.0          # 0.02% انزلاق نحو السوق
    REV_SUBBAR_ENTRY_MAX_DRIFT_BPS: float = 15.0   # 0.15% drift قبل التحول لـ marketable
    REV_SUBBAR_ENTRY_MARKETABLE: bool = False      # True → Limit + تقاطع السبريد (taker)
    # ══ [SUB-BAR ENTRY end] ══
    REV_MAX_CHASE_KAPPA: float = 0.15         # max chase above/below confirm close, in sigma_bar*px
    REV_MAX_CONFIRM_AGE_SUBBARS: int = 2      # confirm bar older than this -> drop (stale)
    REV_ENTRY_LATENCY_SUBBARS: int = 0        # extra sub-bars of latency (backtest + live window)
    REV_MAX_REJECTS: int = 30                 # GTX (-5022) rejects before giving up
    REV_PARITY_NO_SOFTCAP: bool = True        # live uses flat MAX_CONCURRENT_ASSETS like the backtest
    REV_FLATTEN_ON_UNPROTECTED: bool = True   # no SL/TP after N tries -> reduce-only market flatten
    REV_PROTECT_RETRIES: int = 3
    REV_MAX_FETCH_PER_CYCLE: int = 10         # sub-bar REST fetches per loop iteration
    REV_LEDGER_TTL_S: float = 172800.0        # once-per-signal ledger retention
    REV_MIN_FILL_RATIO: float = 0.0           # >0: flatten fills below this ratio of target qty
    REV_RESIZE_AT_FILL: bool = True           # rescale qty by capital(now)/capital(at signal)
    # ══ [REV-FIX v2] long-run hardening knobs ══
    LOOP_WARN_ERRORS: int = 5                 # consecutive loop errors -> alert
    LOOP_MAX_CONSEC_ERRORS: int = 30          # consecutive loop errors -> give up
    LOOP_EXIT_ON_ERRORS: bool = True          # exit(3) so a supervisor restarts the bot
    LOOP_ERR_RESET_AFTER_S: float = 900.0     # quiet period that resets the error streak
    HEARTBEAT_EVERY_S: float = 10.0           # heartbeat_<mode>.json refresh
    TIMESYNC_EVERY_S: float = 3600.0
    TIMESYNC_WARN_DRIFT_S: float = 5.0
    MARKETS_REFRESH_S: float = 21600.0        # load_markets(reload) + clear tick/MMR/tier caches
    DEGENERATE_BAN_TTL_S: float = 86400.0     # degenerate-symbol ban duration
    JSON_FORCE_WRITE_S: float = 300.0         # unchanged JSON state is still rewritten this often
    LIVE_FETCH_MAX_BARS: int = 1000           # catch-up fetch size after missed bars
    LIVE_GAP_HEAL_ENABLED: bool = True
    LIVE_GAP_LOOKBACK_BARS: int = 600
    LIVE_GAP_HEAL_PER_CYCLE: int = 5
    LIVE_KEEPALIVE_S: float = 5.0             # watcher monitoring cadence during retrain
    REV_UNIV_BACKGROUND: bool = True          # universe refresh in a background thread
    UNIVERSE_REFRESH_S: float = 100000000 # 604800.0  # 7 أيام
    UNIVERSE_RETRY_S: float = 600.0
    # ══ [REV-FIX v3] Maker Ladder (Phase 1) - opt-in ══
    REV_LADDER_ENABLED: bool = False
    REV_LADDER_OFFSETS_SIGMA: tuple = (0.0, 0.3, 0.6)   # levels below target, in sigma_bar*target
    REV_LADDER_WEIGHTS: tuple = (0.40, 0.35, 0.25)      # share of qty per level (normalised)
    REV_LADDER_QP_PCT: float = 0.05                     # queue-priority order at target (out of L0); 0 = off
    REV_LADDER_MAX_WAIT_S: float = 21600.0              # hard stop after the bounce confirms (6h)
    REV_LADDER_POLL_S: float = 10.0                     # queue-priority order polling cadence
    REV_LADDER_MIN_FILL_RATIO: float = 0.0              # >0: flatten ladders that end below this ratio
    # ══ [REV-FIX v4] Resting-Option Execution (ROE) ══
    REV_ROE_ENABLED: bool = False
    REV_ROE_FRAC: float = 1.0                 # share of the size resting at target before the touch (1.0 = full replica)
    REV_ROE_OFFSET_TICKS: int = 0             # >0: rest N ticks ABOVE target (BUY) for a higher fill probability
    REV_ROE_FALLBACK: str = "skip"            # bounce confirmed but nothing filled: skip | marketable
    REV_ROE_MAX_SYMBOLS: int = 0              # symbols that may rest/hold provisional exposure (0 = MAX_CONCURRENT_ASSETS)
    REV_ABORT_KAPPA: float = 1.0              # abort level: close beyond target -/+ kappa*sigma_bar*target (live + estimator)
    REV_OPT_STATS: bool = True                # backtest: account the option cost per touched signal
    REV_OPT_REPORT: bool = True               # backtest: print the estimator at exit
    # ══ [MARKETABLE LIMIT ENTRY] ══
    # buffer فوق best_ask (BUY) أو تحت best_bid (SELL) بـ bps
    # 150 bps = 1.5% حماية ضد flash crashes
    # زيادة القيمة → حماية أكثر، لكن احتمال فقدان الصفقات في انزلاق سريع
    # تخفيض القيمة → ملء أسرع، لكن حماية أقل
    ENTRY_MARKETABLE_BUFFER_BPS: float = 150.0
    # ══ [PARITY-PATCH v1] Backtest ↔ Live strict alignment ══
    LIVE_ENTRY_MARKETABLE: bool = True      # True=Marketable Taker, False=Pure GTX Maker
    LIVE_SINGLE_PASS_PER_BAR: bool = True   # Prevent cascading into B/C/D after A closes
    LIVE_SIGNAL_MAX_AGE_S: float = 0.0      # 0 = auto (PO_MAX_WAIT_S or 300s)
    PARITY_STRICT_BACKTEST: bool = True     # Fix entry-bar skip, BEEsc lookahead & filter leakage
    # ══ [REV-BETTER-PRICE v1] Confirmed Dip + Better-Price Taker Entry ══
    REV_DIP_SIGMA: float = 1.0              # Target dip beyond signal close in sigma_bar units
    REV_DIP_MIN_ATR_MULT: float = 0.25      # Floor: at least 0.25 * ATR dip
    REV_REQUIRE_BETTER_PRICE: bool = True   # Confirm close must beat original signal close
    REV_BETTER_PRICE_BUFFER_BPS: float = 5.0  # Minimum improvement over signal close (bps)

CFG = Config()


def _resolve_end_datetime() -> datetime:
    """[END-DATE-HELPER] يحل نهاية نافذة البيانات."""
    _raw = getattr(CFG, 'BACKTEST_END_DATE', None)
    if _raw:
        try:
            _dt = datetime.strptime(str(_raw), "%Y-%m-%d")
            return (_dt.replace(tzinfo=timezone.utc)
                    + timedelta(days=1)
                    - timedelta(seconds=1))
        except Exception as _e:
            log.warning("[EndDate] parse failed: %s -- using now()" % _e)
    return datetime.now(timezone.utc)

# ════════════════════════════════════════════════════════════════
# § TRADE LOGGER — Universal (backtest / testnet / live)
# ════════════════════════════════════════════════════════════════
# يسجّل كل صفقة في ملف JSONL موحّد للتحليل الخارجي.
# يعمل في الأوضاع الثلاثة بنفس الصيغة → قابل للمقارنة.

_TRADE_LOG_PATH = None


def _trade_log_init(mode: str, explicit_path: Optional[str] = None):
    """Initialize trade log file for the current run."""
    global _TRADE_LOG_PATH
    if explicit_path:
        _TRADE_LOG_PATH = explicit_path
    else:
        _TRADE_LOG_PATH = f"trades_log_{mode}.jsonl"
    try:
        # [DUPLICATE-FIX] append mode — keep prior trades
        with open(_TRADE_LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(json.dumps({
                '_meta': True,
                'mode': mode,
                'timeframe': CFG.timeframe,
                'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'N': CFG.N, 'W': CFG.W, 'L': CFG.L,
                'K_MAX': CFG.K_MAX, 'K_MIN': CFG.K_MIN,
                'INITIAL_CAPITAL': CFG.INITIAL_CAPITAL,
                'LEVERAGE_BASE': CFG.LEVERAGE_BASE,
                'PO_FIXED_PRICE': CFG.PO_FIXED_PRICE,
                'GAUGE_DISABLE_SELL': CFG.GAUGE_DISABLE_SELL,
                'TRAIL_ENABLED': CFG.TRAIL_ENABLED,
            }, default=str) + "\n")
        log.info(f"[TradeLog] Logging trades to {_TRADE_LOG_PATH}")
    except Exception as e:
        log.warning(f"[TradeLog] init failed: {e}")
        _TRADE_LOG_PATH = None


def _trade_log_write(record: Dict) -> None:
    """Append one trade record (non-blocking, fail-safe)."""
    if _TRADE_LOG_PATH is None:
        return
    try:
        with open(_TRADE_LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception as e:
        log.debug(f"[TradeLog] write failed: {e}")


def _extract_entry_features_for_log(sig, ad=None) -> Dict:
    """Extract features at entry time (no look-ahead)."""
    out = {}
    try:
        out['score'] = float(getattr(sig, 'score', 0.0))
        out['action'] = str(getattr(sig, 'action', '?'))
        out['signal_price'] = float(getattr(sig, 'price', 0.0))
        out['signal_sl'] = float(getattr(sig, 'sl', 0.0))
        out['signal_tp1'] = float(getattr(sig, 'tp1', 0.0))
        out['atr'] = float(getattr(sig, 'atr', 0.0))
        out['tri_val'] = float(getattr(sig, 'tri_val', 0.0))
        out['dynamic_risk'] = float(getattr(sig, 'dynamic_risk', 0.0))
        out['T_info_val'] = float(getattr(sig, 'T_info_val', 0.0))
        out['dyn_sl_factor'] = float(getattr(sig, 'dyn_sl_factor', 0.0))
        out['adv_usd'] = float(getattr(sig, 'adv_usd', 0.0))
        out['feat_idx'] = int(getattr(sig, 'feat_idx', -1))
        out['close_idx'] = int(getattr(sig, 'close_idx', -1))

        # Geometry
        p = out['signal_price']
        sl = out['signal_sl']
        tp = out['signal_tp1']
        if p > 0:
            out['sl_dist_frac'] = abs(p - sl) / p
            out['rr_design'] = abs(tp - p) / max(abs(p - sl), 1e-12)

        # Asset features at feat_idx
        if ad is not None:
            fi = out['feat_idx']
            if 0 <= fi < len(ad.E_therm):
                out['E_therm'] = float(ad.E_therm[fi])
                out['friction'] = float(ad.friction[fi])
                out['gauge_force'] = float(ad.gauge_force[fi])
                out['delta_gap'] = float(ad.delta_gap[fi])
                out['geodesic_accel'] = float(ad.geodesic_accel[fi])
                out['H'] = float(ad.H[fi])
                out['dH'] = float(ad.dH[fi])
                out['dF'] = float(ad.dF[fi])
                out['T_info'] = float(ad.T_info[fi])
                out['V'] = float(ad.V[fi])
                out['C'] = float(ad.C[fi])
                _dyn_k = max(int(getattr(ad, 'dynamic_k', 2)), 2)
                Hmax = np.log2(_dyn_k) + 1e-12
                out['H_over_Hmax'] = out['H'] / Hmax

                # Sigma-normalized geometry
                sigma_frac = out['E_therm'] if out['E_therm'] > 1e-6 else 0.01
                sigma_price = sigma_frac * p
                fd_kappa = float(getattr(CFG, 'FRICTION_DIP_KAPPA', 4.0))
                fd = fd_kappa * sigma_price
                sl_dist = abs(p - sl)
                out['friction_drag_over_sl'] = fd / max(sl_dist, 1e-12)
                out['sl_sigma'] = sl_dist / max(sigma_price, 1e-12)

                # EMA slope against
                ci = out['close_idx']
                if 0 <= ci < len(ad.ema200) and ci >= 50:
                    ema_now = float(ad.ema200[ci])
                    ema_prev = float(ad.ema200[ci - 50])
                    slope = (ema_now - ema_prev) / 50.0
                    out['ema_slope'] = float(slope)
                    out['ema_slope_against'] = 1.0 if (
                        (out['action'] == 'BUY' and slope < 0) or
                        (out['action'] == 'SELL' and slope > 0)
                    ) else 0.0
                    out['dist_from_ema_norm'] = float(
                        (p - ema_now) / max(sigma_price, 1e-12)
                    )
    except Exception as e:
        out['_extract_err'] = str(e)[:80]
    return out


def _trade_log_from_backtest(pos, ad, exit_px, exit_rsn, exit_ci,
                              capital_before, capital_after,
                              net_pnl=None, log_return=None):
    """Called from simulate_portfolio._close()."""
    try:
        sig = pos.signal
        # [P1.1-L] trade-level PnL when supplied by _close; capital-delta
        # is polluted by concurrent trades (see N4)
        _cap_delta = float(capital_after - capital_before)
        net = float(net_pnl) if net_pnl is not None else _cap_delta
        if log_return is not None:
            lr = float(log_return)
        else:
            lr = float(np.log(capital_after / capital_before)) \
                if capital_before > 0 else 0.0
        rec = {
            'mode': 'backtest',
            'symbol': str(sig.symbol),
            'entry_time': str(sig.timestamp),
            'entry_price': float(pos.entry_px),
            'exit_price': float(exit_px),
            'exit_reason': str(exit_rsn),
            'pos_size': float(pos.pos_size),
            'net_pnl': net,
            'log_return': lr,
            'cap_delta_since_entry': _cap_delta,
            'partial_pnl': float(getattr(pos, 'partial_pnl', 0.0)),
            'capital_before': float(capital_before),
            'capital_after': float(capital_after),
            'is_win': bool(net > 0),
            'mfe_frac': float(getattr(pos, 'mfe_frac', 0.0)),
            'entry_ci': int(pos.entry_ci),
            'exit_ci': int(exit_ci),
            'hold_bars': int(exit_ci - pos.entry_ci),
            'sl_dist_initial': float(getattr(pos, 'sl_dist_initial', 0.0)),
            'be_esc_done': bool(getattr(pos, '_be_esc_done', False)),
            'rescue_p': float(getattr(pos, '_rescue_p', -1.0)),
        }
        rec.update(_extract_entry_features_for_log(sig, ad))
        try:
            rec = _analytics_extend_trade_record(
                rec, pos, ad, exit_px, exit_rsn, exit_ci,
                capital_before, capital_after, net or 0.0, lr, 'backtest'
            )
        except Exception:
            pass
        _trade_log_write(rec)
    except Exception as e:
        log.debug(f"[TradeLog] backtest log failed: {e}")


def _trade_log_from_live(pos: Dict, exit_px: float, exit_rsn: str,
                          ad=None, net_pnl=None):
    """Called from run_live after successful exit."""
    try:
        rec = {
            'mode': str(CFG.mode),
            'symbol': str(pos.get('_sym') or pos.get('symbol') or '?'),
            'entry_time': str(pos.get('entry_ts', 0)),
            'entry_price': float(pos.get('entry', 0.0)),
            'exit_price': float(exit_px),
            'exit_reason': str(exit_rsn),
            'pos_size': float(pos.get('qty', 0.0)),
            'net_pnl': net_pnl,
            'leverage': int(pos.get('leverage', 0)),
            'dyn_risk': float(pos.get('dyn_risk', 0.0)),
            'T_info_val': float(pos.get('T_info', 0.0)),
            'sl_dist_initial': float(pos.get('sl_dist_initial', 0.0)),
            'fill_ratio': float(pos.get('fill_ratio', 0.0)),
            'action': str(pos.get('action', '?')),
            'stage': str(pos.get('stage', 'S1')),
            '_entry_fi': int(pos.get('_entry_fi', -1)),
            '_entry_ci': int(pos.get('_entry_ci', -1)),
        }
        # Minimal feature extraction from ad if available
        if ad is not None:
            try:
                _fi = rec['_entry_fi']
                _ci = rec['_entry_ci']
                if 0 <= _fi < len(ad.E_therm):
                    rec['E_therm'] = float(ad.E_therm[_fi])
                    rec['friction'] = float(ad.friction[_fi])
                    rec['gauge_force'] = float(ad.gauge_force[_fi])
                    rec['delta_gap'] = float(ad.delta_gap[_fi])
                    rec['geodesic_accel'] = float(ad.geodesic_accel[_fi])
                    rec['H'] = float(ad.H[_fi])
                    rec['T_info'] = float(ad.T_info[_fi])
                    rec['V'] = float(ad.V[_fi])
                    _dyn_k = max(int(getattr(ad, 'dynamic_k', 2)), 2)
                    Hmax = np.log2(_dyn_k) + 1e-12
                    rec['H_over_Hmax'] = rec['H'] / Hmax
                if 0 <= _ci < len(ad.ema200) and _ci >= 50:
                    ema_now = float(ad.ema200[_ci])
                    ema_prev = float(ad.ema200[_ci - 50])
                    slope = (ema_now - ema_prev) / 50.0
                    rec['ema_slope'] = float(slope)
                    rec['ema_slope_against'] = 1.0 if (
                        (rec['action'] == 'BUY' and slope < 0) or
                        (rec['action'] == 'SELL' and slope > 0)
                    ) else 0.0
            except Exception:
                pass
        try:
            rec = _analytics_extend_trade_record(
                rec, None, ad, exit_px, exit_rsn, 0,
                0.0, 0.0, net_pnl or 0.0, 0.0, CFG.mode
            )
        except Exception:
            pass
        _trade_log_write(rec)
    except Exception as e:
        log.debug(f"[TradeLog] live log failed: {e}")


def _resolve_data_params(cfg, mode: str, tf_hours: float,
                          user_history_days: Optional[int] = None
                          ) -> Tuple[int, int, int, str, str]:
    """
    Unified resolver for (history_days, tail_bars, min_bars_for_process).
    Works for 1m … 1d and for backtest / testnet / live.

    Design principle:
      - BACKTEST prioritizes statistical power (max useful history).
      - LIVE / TESTNET prioritize lightness (minimum for K=K_max).
      - User override is respected, but physically clamped and quality-warned.

    Physical constants:
      strict_min_bars : minimum n_bars such that K is NOT data-capped
                        = 2 * K_MAX * K_MIN_TRAIN_POINTS_PER_CLUSTER + N
                        (default: 2*12*100 + 24 = 2424)
      MAX_HISTORY_DAYS: 730 (Binance USDT-M futures age)
      MIN_HISTORY_DAYS: 3
      absolute_floor  : max(N + W + 100, 500) — absolute minimum to process

    Mode-dependent hard cap on bars per symbol:
      backtest        : 40000 bars (~40 API pages, ~12 s/symbol)
      live / testnet  : 20000 bars (~20 API pages, ~6 s/symbol)

    Returns:
      (history_days, tail_bars, min_bars, source_label, quality_label)
      quality_label ∈ {"full", "reduced", "degraded"}
    """
    N = int(cfg.N); W = int(cfg.W)
    min_pts = int(getattr(cfg, 'K_MIN_TRAIN_POINTS_PER_CLUSTER', 100))
    K_max = int(cfg.K_MAX)

    # ── Physical constants ──
    strict_min_bars = 2 * K_max * min_pts + N         # 2424
    MAX_HISTORY_DAYS = 10000
    MIN_HISTORY_DAYS = 3
    absolute_floor = max(N + W + 100, 500)

    bars_per_day = 24.0 / max(tf_hours, 1e-6)

    # ── Mode-dependent hard cap ──
    if mode == "backtest":
        HARD_CAP_BARS = 40000
    else:
        HARD_CAP_BARS = 20000

    # ── Determine history_days ──
    if user_history_days is not None and user_history_days > 0:
        # User explicit override — respect, but clamp physically
        hd = int(user_history_days)
        capped_high = False
        if hd > MAX_HISTORY_DAYS:
            hd = MAX_HISTORY_DAYS
            capped_high = True
        if hd < MIN_HISTORY_DAYS:
            hd = MIN_HISTORY_DAYS
        source = f"user({user_history_days}d)"
        if capped_high:
            source += f"-cap{hd}"
    else:
        # Auto: derive from mode + TF
        if mode == "backtest":
            # Want as much history as possible, but not more than
            # HARD_CAP_BARS per symbol (fetch time bound).
            days_from_cap = int(HARD_CAP_BARS / bars_per_day)
            # Also ensure ≥1.5× strict_min for statistical margin
            days_from_min = int(np.ceil(strict_min_bars * 1.5 / bars_per_day))
            hd = max(days_from_min, days_from_cap)
            hd = min(hd, MAX_HISTORY_DAYS)
            hd = max(hd, MIN_HISTORY_DAYS)
        else:
            # Live / testnet: minimum with 40% safety margin
            days_needed = int(np.ceil(strict_min_bars * 1.4 / bars_per_day))
            hd = max(MIN_HISTORY_DAYS, days_needed)
            hd = min(hd, MAX_HISTORY_DAYS)
        source = f"auto({mode})"

    # ── tail_bars derived from history_days ──
    tail_bars = int(hd * bars_per_day)
    if tail_bars > HARD_CAP_BARS:
        hd = max(MIN_HISTORY_DAYS, int(np.floor(HARD_CAP_BARS / bars_per_day)))
        tail_bars = int(hd * bars_per_day)
        source += f"-cap{HARD_CAP_BARS}"

    # ── min_bars_for_process ──
    # Want strict_min_bars when possible, but never exceed tail_bars.
    min_bars = max(absolute_floor, min(strict_min_bars, tail_bars))

    # ── Quality assessment ──
    if tail_bars >= strict_min_bars:
        quality = "full"
    elif tail_bars >= strict_min_bars // 2:
        quality = "reduced"
    else:
        quality = "degraded"

    return int(hd), int(tail_bars), int(min_bars), source, quality

# ════════════════════════════════════════════════════════════════
# § 1  مسح الأصول
# ════════════════════════════════════════════════════════════════

#def _default_assets():
#    return ["BTC/USDT","ETH/USDT","BNB/USDT","SOL/USDT","XRP/USDT",
#            "DOGE/USDT","AVAX/USDT","LINK/USDT","DOT/USDT",
#            "LTC/USDT","UNI/USDT","ATOM/USDT","ETC/USDT","POL/USDT"]

#def _default_assets():
#    return ["BTC/USDT","ETH/USDT","BNB/USDT","SOL/USDT","XRP/USDT",
#            "DOGE/USDT","ADA/USDT","AVAX/USDT","LINK/USDT","DOT/USDT",
#            "LTC/USDT","UNI/USDT","ATOM/USDT","ETC/USDT","POL/USDT",
#            "TRX/USDT","TON/USDT","BCH/USDT","NEAR/USDT",
#            "APT/USDT","HBAR/USDT","VET/USDT",
#            "AAVE/USDT","ARB/USDT",
#            "OP/USDT","INJ/USDT","SUI/USDT","TIA/USDT","SEI/USDT",
#            "ALGO/USDT","GRT/USDT","FET/USDT","RENDER/USDT",
#            "LDO/USDT","KAS/USDT","WIF/USDT","THETA/USDT","EGLD/USDT",
#            "SAND/USDT","MANA/USDT","AXS/USDT","XLM/USDT","CHZ/USDT"]
#def _default_assets():
#    # أعلى 50 عملة من حيث القيمة السوقية مع قبول رافعة 50x على Binance Futures
#    return [
#        "BTC/USDT",   # بيتكوين - أعلى سيولة، رافعة 125x
#        "ETH/USDT",   # إيثيريوم - ثاني أعلى سيولة، رافعة 100x
#        "BNB/USDT",   # بيнанс كوين - رافعة 75x
#        "SOL/USDT",   # سولانا - رافعة 50x
#        "XRP/USDT",   # ريبل - رافعة 50x
#        "DOGE/USDT",  # دوجكوين - رافعة 50x
#        "ADA/USDT",   # كاردانو - رافعة 50x
#        "AVAX/USDT",  # أفالانش - رافعة 50x
#        "LINK/USDT",  # تشين لينك - رافعة 50x
#        "DOT/USDT",   # بولكادوت - رافعة 50x
#        "LTC/USDT",   # لايتكوين - رافعة 50x
#        "UNI/USDT",   # يونيسواب - رافعة 50x
#        "ATOM/USDT",  # كوزموس - رافعة 50x
#        "ETC/USDT",   # إيثيريوم كلاسيك - رافعة 50x
#        "TRX/USDT",   # ترون - رافعة 50x
#        "TON/USDT",   # تون كوين - رافعة 50x
#        "BCH/USDT",   # بيتكوين كاش - رافعة 50x
#        "NEAR/USDT",  # نير بروتوكول - رافعة 50x
#        "APT/USDT",   # أبتوس - رافعة 50x
#        "HBAR/USDT",  # هيدرا - رافعة 50x
#        "VET/USDT",   # في تشين - رافعة 50x
#        "STX/USDT",   # ستاكس - رافعة 50x
#        "AAVE/USDT",  # آفي - رافعة 50x
#        "ARB/USDT",   # أربيتروم - رافعة 50x
#        "OP/USDT",    # أوبتيميزم - رافعة 50x
#        "INJ/USDT",   # إنجكتيف - رافعة 50x
#        "SUI/USDT",   # سوي - رافعة 50x
#        "TIA/USDT",   # سيليستيا - رافعة 50x
#        "SEI/USDT",   # ساي - رافعة 50x
#        "ALGO/USDT",  # ألجوراند - رافعة 50x
#        "GRT/USDT",   # ذا غراف - رافعة 50x
#        "FET/USDT",   # فيتشد أيه آي - رافعة 50x
#        "RENDER/USDT",# ريندر - رافعة 50x
#        "LDO/USDT",   # ليدو داو - رافعة 50x
#        "KAS/USDT",   # كاسبا - رافعة 50x
#        "WIF/USDT",   # دوج ويف هات - رافعة 50x
#        "THETA/USDT", # ثيتا - رافعة 50x
#        "EGLD/USDT",  # مولتي فيرس إكس - رافعة 50x
#        "SAND/USDT",  # ذا ساندبوكس - رافعة 50x
#        "MANA/USDT",  # ديسنترالاند - رافعة 50x
#        "AXS/USDT",   # أكسي إنفينيتي - رافعة 50x
#        "XLM/USDT",   # ستيلر - رافعة 50x
#        "CHZ/USDT",   # تشيليز - رافعة 50x
#        "POL/USDT",   # بوليجون (سابقاً MATIC) - رافعة 50x
#        "FIL/USDT",   # فيل كوين - رافعة 50x
#        "QNT/USDT",   # كوانت - رافعة 50x
#        "DASH/USDT",  # داش - رافعة 50x
#        "ZEC/USDT",   # زدكاش - رافعة 50x
#        "XMR/USDT",   # مونيرو - رافعة 50x
##        "EOS/USDT"    # إيوس - رافعة 50x
#    ]

# "ADA/USDT"

def _default_assets():
    # 100 أصل: أعلى القيمة السوقية + دعم رافعة 50x+ على Binance Futures
    return [
        # --- الطبقة الأولى: أعلى سيولة ورافعة (75x-125x) ---
        "BTC/USDT",    # بيتكوين - رافعة 125x
        "ETH/USDT",    # إيثيريوم - رافعة 100x
        "BNB/USDT",    # بيнанс كوين - رافعة 75x
        "SOL/USDT",    # سولانا - رافعة 50x
#        "XRP/USDT",    # ريبل - رافعة 50x
#        "DOGE/USDT",   # دوجكوين - رافعة 50x
#        "ADA/USDT",    # كاردانو - رافعة 50x
        "AVAX/USDT",   # أفالانش - رافعة 50x
        "LINK/USDT",   # تشين لينك - رافعة 50x
        "DOT/USDT",    # بولكادوت - رافعة 50x
        "LTC/USDT",    # لايتكوين - رافعة 50x
        "UNI/USDT",    # يونيسواب - رافعة 50x
        "ATOM/USDT",   # كوزموس - رافعة 50x
        "ETC/USDT",    # إيثيريوم كلاسيك - رافعة 50x
        "TRX/USDT",    # ترون - رافعة 50x
#        "TON/USDT",    # تون كوين - رافعة 50x
        "BCH/USDT",    # بيتكوين كاش - رافعة 50x
        "NEAR/USDT",   # نير بروتوكول - رافعة 50x
        "APT/USDT",    # أبتوس - رافعة 50x
#        "HBAR/USDT",   # هيدرا - رافعة 50x
#        "VET/USDT",    # في تشين - رافعة 50x
        "STX/USDT",    # ستاكس - رافعة 50x
#        "AAVE/USDT",   # آفي - رافعة 50x
        "ARB/USDT",    # أربيتروم - رافعة 50x
        "OP/USDT",     # أوبتيميزم - رافعة 50x
#        "INJ/USDT",    # إنجكتيف - رافعة 50x
        "SUI/USDT",    # سوي - رافعة 50x
        "TIA/USDT",    # سيليستيا - رافعة 50x
        "SEI/USDT",    # ساي - رافعة 50x
        "ALGO/USDT",   # ألجوراند - رافعة 50x
        "GRT/USDT",    # ذا غراف - رافعة 50x
        "FET/USDT",    # فيتشد أيه آي - رافعة 50x
        "RENDER/USDT", # ريندر - رافعة 50x
        "LDO/USDT",    # ليدو داو - رافعة 50x
        "KAS/USDT",    # كاسبا - رافعة 50x
        "WIF/USDT",    # دوج ويف هات - رافعة 50x
        "THETA/USDT",  # ثيتا - رافعة 50x
        "SAND/USDT",   # ذا ساندبوكس - رافعة 50x
        "MANA/USDT",   # ديسنترالاند - رافعة 50x
        "AXS/USDT",    # أكسي إنفينيتي - رافعة 50x
        "XLM/USDT",    # ستيلر - رافعة 50x
        "CHZ/USDT",    # تشيليز - رافعة 50x
        "POL/USDT",    # بوليجون - رافعة 50x
#        "FIL/USDT",    # فيل كوين - رافعة 50x
        "QNT/USDT",    # كوانت - رافعة 50x
        "DASH/USDT",   # داش - رافعة 50x
#        "EOS/USDT",    # إيوس - رافعة 50x
#        "FTM/USDT",    # فانتوم - رافعة 50x
        "FLOW/USDT",   # فلو - رافعة 50x
        "CAKE/USDT",   # بانكيك سواب - رافعة 50x
        "ROSE/USDT",   # أوايسيس نتوورك - رافعة 50x
#        "ZIL/USDT",    # زيلكا - رافعة 50x
#        "ONE/USDT",    # هارموني - رافعة 50x
        "IOTA/USDT",   # أيوتا - رافعة 50x
        "NEO/USDT",    # نيو - رافعة 50x
#        "KAVA/USDT",   # كافا - رافعة 50x
        "CRV/USDT",    # كورف - رافعة 50x
        "SNX/USDT",    # سينثيتيكس - رافعة 50x
        "COMP/USDT",   # كومباووند - رافعة 50x
#        "MKR/USDT",    # ميكر - رافعة 50x
        "SUSHI/USDT",  # سوشي سواب - رافعة 50x
        "YFI/USDT",    # يرن فايننس - رافعة 50x
        "ZRX/USDT",    # زيرو إكس - رافعة 50x
        "BAT/USDT",    # باسيك أتنشن توكن - رافعة 50x
#        "ENJ/USDT",    # إنجين - رافعة 50x
        "ANKR/USDT",   # أنكر - رافعة 50x
#        "OCEAN/USDT",  # أوشن بروتوكول - رافعة 50x
        "BAND/USDT",   # باند بروتوكول - رافعة 50x
        "NMR/USDT",    # نوميرا - رافعة 50x
#        "STORJ/USDT",  # ستورج - رافعة 50x
        "KSM/USDT",    # كوساما - رافعة 50x
#        "WAVES/USDT",  # ويفز - رافعة 50x
        "ZEN/USDT",    # هوريزن - رافعة 50x
#        "ICP/USDT",    # إنترنت كمبيوتر - رافعة 50x
        "CELO/USDT",   # سيلو - رافعة 50x
#        "AR/USDT",     # أرويف - رافعة 50x
        "MASK/USDT",   # ماسك نتوورك - رافعة 50x
        "DYDX/USDT",   # دي واي دي إكس - رافعة 50x
        "ENS/USDT",    # إيثيريوم نيم سيرفس - رافعة 50x
        "GMX/USDT",    # جي إم إكس - رافعة 50x
        "MAGIC/USDT",  # ماجيك - رافعة 50x
#        "HIGH/USDT",   # هاي - رافعة 50x
        "PENDLE/USDT", # بيندل - رافعة 50x
        "JOE/USDT",    # ترايدر جو - رافعة 50x
        "CYBER/USDT",  # سايبر كونكت - رافعة 50x
        "ARKM/USDT",   # أركهام - رافعة 50x
        "WLD/USDT",    # وورلد كوين - رافعة 50x
        "BLUR/USDT",   # بلور - رافعة 50x
        "ID/USDT",     # سبيس آي دي - رافعة 50x
        "EDU/USDT",    # إيدي - رافعة 50x
#        "PEPE/USDT",   # بيبي - رافعة 50x
#        "FLOKI/USDT",  # فلوكي - رافعة 50x
#        "BONK/USDT",   # بونك - رافعة 50x
#        "MEME/USDT",   # ميم كوين - رافعة 50x
        "ORDI/USDT",   # أوردينالز - رافعة 50x
#        "1000SATS/USDT", # ساتس - رافعة 50x
        "JUP/USDT",    # جوبيتر - رافعة 50x
        "PYTH/USDT",   # بايث - رافعة 50x
        "JTO/USDT",    # جيتو - رافعة 50x
        "DYM/USDT",    # دايمنشن - رافعة 50x
        "STRK/USDT",   # ستارك نت - رافعة 50x
        "MANTA/USDT",  # مانتا - رافعة 50x
        "ALT/USDT",    # ألت لاير - رافعة 50x
        "AEVO/USDT",   # أفيفو - رافعة 50x
        "ETHFI/USDT",  # إيثير فاي - رافعة 50x
#        "BOME/USDT",   # بوك أوف ميم - رافعة 50x
        "W/USDT",      # ورم هول - رافعة 50x
        "SAGA/USDT",   # ساغا - رافعة 50x
#        "OMNI/USDT",   # أومني - رافعة 50x
#        "REZ/USDT",    # رينزو - رافعة 50x
        "BB/USDT",     # باونس بيت - رافعة 50x
        "IO/USDT",     # آي أو نت - رافعة 50x
#        "ZK/USDT",     # zkSync - رافعة 50x
        "LISTA/USDT",  # ليستا - رافعة 50x
        "TAIKO/USDT",  # تايكو - رافعة 50x
        "ZRO/USDT",    # لاير زيرو - رافعة 50x
        "G/USDT",      # جي - رافعة 50x
        "RARE/USDT",   # رير - رافعة 50x
        "SYN/USDT",    # سينابس - رافعة 50x
#        "MEW/USDT",    # ميو - رافعة 50x
        "MERL/USDT",   # ميرلين - رافعة 50x
        "BANANA/USDT", # بانانا - رافعة 50x
    ]

def _robust_center_scale(x):
    """
    Robust center and scale for z-scoring heavy-tailed features.
    - Center: median (immune to outliers)
    - Scale:  IQR / 1.349 (matches σ for normal distributions)
    - Fallback to mean/std if IQR is degenerate.
    Returns (center, scale) with scale > 0.
    """
    x = np.asarray(x, dtype=np.float64)
    x = x[np.isfinite(x)]
    if len(x) < 10:
        return 0.0, 1.0
    med = float(np.median(x))
    q25, q75 = np.percentile(x, [25, 75])
    iqr = q75 - q25
    if iqr > 1e-12:
        scale = iqr / 1.349
    else:
        scale = float(np.std(x))
        if scale <= 1e-12:
            scale = 1.0
    return med, scale

def scan_top_assets(exchange, n=None) -> List[str]:
    n = n or CFG.n_assets
    try:
        tickers = exchange.fetch_tickers()
    except Exception as e:
        log.warning(f"scan_top_assets: {e}")
        return _default_assets()[:n]

    scored = []
    for sym, t in tickers.items():
        if not sym.endswith("/USDT"):
        # if not "/USDT" in sym:
            continue
        base = sym.replace("/USDT","")
        if any(ex in base for ex in CFG.exclude_tokens):
            continue
        qv  = float(t.get("quoteVolume", 0) or 0)
        if qv < CFG.min_quote_vol_usd:
            continue
        chg = abs(float(t.get("percentage",0) or 0))
        scored.append((qv*(chg+1.0), sym))

    scored.sort(key=lambda x: -x[0])
    sel = [s for _,s in scored[:n]]
    if not sel:
        return _default_assets()[:n]
    log.info(f"مسح الأصول: {len(sel)} عملة مختارة")
    return sel
#    return _default_assets()[:n]

# ════════════════════════════════════════════════════════════════
# § 2.05  Timeframe Scaling Helpers
# ════════════════════════════════════════════════════════════════

def compute_tf_scale(exchange, timeframe: str) -> Tuple[float, int, float]:
    """
    Return (scale_to_1h, seconds_per_bar, hours_per_bar).

    scale_to_1h = 3600 / seconds_per_bar
    Used to convert bar counts measured on 1h into current timeframe.
    """
    tf_sec = 3600
    try:
        tf_sec = int(exchange.parse_timeframe(timeframe))
    except Exception:
        # Fallback manual parse
        tf = timeframe.strip().lower()
        try:
            if tf.endswith('m'):
                tf_sec = int(tf[:-1]) * 60
            elif tf.endswith('h'):
                tf_sec = int(tf[:-1]) * 3600
            elif tf.endswith('d'):
                tf_sec = int(tf[:-1]) * 86400
        except Exception:
            tf_sec = 3600
    tf_sec = max(tf_sec, 1)
    tf_scale = 3600.0 / tf_sec
    tf_hours = tf_sec / 3600.0
    return tf_scale, tf_sec, tf_hours


def effective_bars(base_bars_1h: int) -> int:
    """
    Scale a bar-count that was calibrated on 1h to the current timeframe.
    Preserves the same real-time duration.

    Example (MAX_HOLD_BARS = 168 = 7 days on 1h):
        1h  → 168 bars = 7 days
        15m → 672 bars = 7 days
        4h  → 42 bars = 7 days
        1d  → 7 bars = 7 days
    """
    return max(1, int(round(base_bars_1h * CFG.TF_SCALE)))

# ════════════════════════════════════════════════════════════════
# § 2.04  Smart OHLCV Refresh Detection
# ════════════════════════════════════════════════════════════════

def _needs_ohlcv_refresh(cached_df, tf_sec: int) -> bool:
    """
    True if a new bar has opened since the last cached bar.
    Saves ~98% of fetch_ohlcv calls on 1h timeframe.
    """
    if cached_df is None or len(cached_df) == 0:
        return True
    try:
        last_bar_open_ts = int(cached_df.index[-1].timestamp())
        now_ts = int(time.time())
        current_open_ts = (now_ts // max(tf_sec, 1)) * max(tf_sec, 1)
        return last_bar_open_ts < current_open_ts
    except Exception:
        return True

# ════════════════════════════════════════════════════════════════
# [SUB-BARS] — Finer timeframe selection + loader
# ════════════════════════════════════════════════════════════════

# Aim: 6–24 sub-bars per main bar (sweet spot for path resolution).
_SUBBARS_TF_MAP = {
    "1m":  None,   # main is already finest
    "3m":  None,
    "5m":  None,
    "15m": "1m",   # 15 sub-bars
    "30m": "5m",   # 6 sub-bars
    "1h":  "5m",   # 12 sub-bars
    "2h":  "15m",  # 8 sub-bars
    "4h":  "5m",  # 16 sub-bars
    "6h":  "30m",  # 12 sub-bars
    "8h":  "30m",  # 16 sub-bars
    "12h": "1h",   # 12 sub-bars
    "1d":  "1h",   # 24 sub-bars
}


def _get_subbars_tf(main_tf: str) -> Optional[str]:
    """Return sub-bar TF for the given main TF, or None if unavailable."""
    return _SUBBARS_TF_MAP.get(str(main_tf).lower())


def _sub_per_main(main_tf: str, sub_tf: str) -> int:
    """Number of sub-bars per main bar."""
    try:
        import ccxt as _ccxt
        _ex = _ccxt.binance()
        main_s = int(_ex.parse_timeframe(main_tf))
        sub_s  = int(_ex.parse_timeframe(sub_tf))
        if sub_s <= 0: return 0
        return max(1, main_s // sub_s)
    except Exception:
        # Fallback table
        _m = {"15m":900,"30m":1800,"1h":3600,"2h":7200,"4h":14400,
              "6h":21600,"8h":28800,"12h":43200,"1d":86400}
        _s = {"1m":60,"5m":300,"15m":900,"30m":1800,"1h":3600}
        m = _m.get(main_tf); s = _s.get(sub_tf)
        if not m or not s: return 0
        return max(1, m // s)


# ════════════════════════════════════════════════════════════════
# § 2.01  Cache Health — Validation & Local Repair
# ════════════════════════════════════════════════════════════════

_REQUIRED_OHLCV = ('Open', 'High', 'Low', 'Close', 'Volume')
_TS_COL_CANDIDATES = ('ts', 'timestamp', 'time', 'date', 'datetime')


def _validate_cache_local(df, symbol: str, timeframe: str, tf_sec: int,
                           since_ts=None):
    """
    مرحلة الإصلاح المحلي (بدون شبكة).
    Returns: (cleaned_df | None, gap_ranges: list[(start_ts, end_ts)], issues: dict)

    since_ts: if given, only gaps whose end_ts >= since_ts are reported.
              Gaps entirely before it are dropped from gap_ranges AND
              excluded from issues['gaps'].
    """
    issues = {
        'naive_tz': 0, 'wrong_index_type': 0, 'unsorted': 0,
        'duplicates': 0, 'dtype_fixed': 0, 'nan_ohlc_dropped': 0,
        'volume_nan_filled': 0, 'invalid_dropped': 0,
        'hl_clamped': 0, 'gaps': 0,
    }
    if df is None or len(df) == 0:
        return None, [], issues

    # ── 1. Index: DateTimeIndex, tz-aware UTC ──
    if not isinstance(df.index, pd.DatetimeIndex):
        _ts_col = None
        for cand in _TS_COL_CANDIDATES:
            if cand in df.columns:
                _ts_col = cand
                break
            for c in df.columns:
                if str(c).lower() == cand:
                    _ts_col = c
                    break
            if _ts_col:
                break
        if _ts_col is not None:
            try:
                df = df.set_index(_ts_col)
                issues['wrong_index_type'] = 1
            except Exception:
                return None, [], issues
        else:
            return None, [], issues

    try:
        if df.index.tz is None:
            df.index = df.index.tz_localize('UTC')
            issues['naive_tz'] = 1
        else:
            df.index = df.index.tz_convert('UTC')
    except Exception:
        return None, [], issues

    # ── 2. Columns: ensure OHLCV exist (case-insensitive) ──
    _col_map = {}
    for req in _REQUIRED_OHLCV:
        if req in df.columns:
            continue
        for c in df.columns:
            if str(c).lower() == req.lower():
                _col_map[c] = req
                break
    if _col_map:
        df = df.rename(columns=_col_map)

    for req in _REQUIRED_OHLCV:
        if req not in df.columns:
            return None, [], issues

    # ── 3. Coerce numeric ──
    for col in _REQUIRED_OHLCV:
        if not pd.api.types.is_float_dtype(df[col]):
            try:
                df[col] = pd.to_numeric(df[col], errors='coerce')
                issues['dtype_fixed'] += 1
            except Exception:
                return None, [], issues

    # ── 4. Sort ──
    if not df.index.is_monotonic_increasing:
        df = df.sort_index()
        issues['unsorted'] = 1

    # ── 5. Drop duplicates ──
    n_before = len(df)
    df = df[~df.index.duplicated(keep='last')]
    issues['duplicates'] = n_before - len(df)

    # ── 6. Drop NaN in OHLC ──
    n_before = len(df)
    df = df.dropna(subset=['Open', 'High', 'Low', 'Close'])
    issues['nan_ohlc_dropped'] = n_before - len(df)

    # ── 7. Fill NaN in Volume with 0 ──
    vol_na = int(df['Volume'].isna().sum())
    if vol_na > 0:
        df['Volume'] = df['Volume'].fillna(0.0)
        issues['volume_nan_filled'] = vol_na

    # ── 8. Drop impossible rows ──
    n_before = len(df)
    _invalid = (
        (df['High'] < df['Low']) |
        (df['Open'] <= 0) | (df['Close'] <= 0) |
        (df['High'] <= 0) | (df['Low'] <= 0) |
        (df['Volume'] < 0)
    )
    df = df[~_invalid]
    issues['invalid_dropped'] = n_before - len(df)

    if len(df) == 0:
        return None, [], issues

    # ── 9. Clamp High/Low vs Open/Close ──
    _hi_min = df[['Open', 'Close']].max(axis=1)
    _lo_max = df[['Open', 'Close']].min(axis=1)
    _hi_bad = df['High'] < _hi_min
    _lo_bad = df['Low'] > _lo_max
    if _hi_bad.any():
        df.loc[_hi_bad, 'High'] = _hi_min[_hi_bad]
        issues['hl_clamped'] += int(_hi_bad.sum())
    if _lo_bad.any():
        df.loc[_lo_bad, 'Low'] = _lo_max[_lo_bad]
        issues['hl_clamped'] += int(_lo_bad.sum())

    # ── 10. Detect internal gaps ──
    gap_ranges = []
    if len(df) >= 2 and tf_sec > 0:
        expected = pd.Timedelta(seconds=tf_sec)
        diffs = df.index.to_series().diff()
        gap_mask = diffs > expected * 1.5
        gap_idx = np.where(gap_mask.values)[0]
        for gi in gap_idx:
            if gi == 0:
                continue
            start_ts = df.index[gi - 1] + expected
            end_ts = df.index[gi] - expected
            if start_ts > end_ts:
                continue
            # [WINDOW-FILTER] skip gaps entirely outside the current window
            if since_ts is not None:
                try:
                    if end_ts < since_ts:
                        continue
                except Exception:
                    pass
            gap_ranges.append((start_ts, end_ts))
        issues['gaps'] = len(gap_ranges)

    return df, gap_ranges, issues


def _fetch_ranges(exchange, symbol: str, timeframe: str,
                   ranges: list, tf_sec: int):
    """
    جلب فترات محددة فقط من البورصة. لا يعيد تنزيل ما هو موجود.
    ranges: قائمة (start_ts, end_ts) حيث كلا العنصرين pandas Timestamp.
    """
    if not ranges:
        return None
    all_rows = []
    tf_ms = int(tf_sec) * 1000

    for (start_ts, end_ts) in ranges:
        since_ms = int(start_ts.timestamp() * 1000)
        end_ms = int(end_ts.timestamp() * 1000)
        cursor = since_ms
        _pages = 0
        while cursor <= end_ms and _pages < 500:
            try:
                chunk = exchange.fetch_ohlcv(
                    symbol, timeframe, since=cursor, limit=1000
                )
            except Exception as e:
                log.warning(f"[Cache-Health] {symbol} fetch @ {cursor} "
                            f"failed: {e}")
                break
            if not chunk:
                break
            for c in chunk:
                if since_ms <= c[0] <= end_ms:
                    all_rows.append(c)
            last_ts = chunk[-1][0]
            if last_ts >= end_ms:
                break
            new_cursor = last_ts + tf_ms
            if new_cursor <= cursor:
                break
            cursor = new_cursor
            _pages += 1
            time.sleep(0.06)

    if not all_rows:
        return None
    df = pd.DataFrame(
        all_rows,
        columns=['ts', 'Open', 'High', 'Low', 'Close', 'Volume']
    )
    df['ts'] = pd.to_datetime(df['ts'], unit='ms', utc=True)
    df = (df.set_index('ts')
            .drop_duplicates()
            .astype(float)
            .sort_index())
    return df


def _log_cache_health(symbol: str, timeframe: str,
                       issues: dict, gaps_filled: int = 0,
                       bars_fetched: int = 0):
    """يسجّل ملخصاً موجزاً فقط عند وجود مشاكل."""
    _issues = {k: v for k, v in issues.items() if v > 0}
    if not _issues and gaps_filled == 0:
        return
    _fixes = ", ".join(f"{k}={v}" for k, v in _issues.items()
                        if k != 'gaps')
    if _fixes:
        log.info(f"[Cache-Health] {symbol} {timeframe}: "
                 f"local repair [{_fixes}]")
    if gaps_filled > 0:
        if bars_fetched > 0:
            log.info(f"[Cache-Health] {symbol} {timeframe}: "
                     f"filled {bars_fetched} bar(s) across "
                     f"{gaps_filled} gap(s) — network fetch")
        else:
            log.debug(f"[Cache-Health] {symbol} {timeframe}: "
                      f"{gaps_filled} gap(s) confirmed dead "
                      f"(exchange has no data)")

    _CACHE_HEALTH['files_scanned'] += 1
    _CACHE_HEALTH['issues_fixed_local'] += sum(
        v for k, v in issues.items() if k != 'gaps'
    )
    _CACHE_HEALTH['gaps_found'] += gaps_filled
    _CACHE_HEALTH['bars_refetched'] += bars_fetched

def _load_cached_sub(symbol, exchange, sub_tf, days):
    """
    [SAFE HISTORY-DAYS SUB-BARS CACHE]

    نفس منطق _load_cached لكن للـ sub-bars.
    """
    fp = os.path.join(CACHE_DIR,
                      f"{symbol.replace('/','_')}_{sub_tf}_sub.parquet")
    min_rows = 500

    _sub_sec = 300
    try:
        _sub_sec = int(exchange.parse_timeframe(sub_tf))
    except Exception:
        pass
    _sub_sec = max(_sub_sec, 1)

    now_utc = datetime.now(timezone.utc)
    # [END-DATE-CUTOFF]
    _end_dt = _resolve_end_datetime()
    since_full_dt = _end_dt - timedelta(days=int(days))
    since_full = exchange.parse8601(since_full_dt.isoformat() + "Z")

    df = None

    # ═══ 1. قراءة الكاش + forward-update ═══
    if os.path.exists(fp):
        try:
            df_old = pd.read_parquet(fp)
            if df_old.index.tz is None:
                df_old.index = pd.to_datetime(df_old.index, utc=True)
            last_ts = df_old.index.max()
            since = exchange.parse8601(
                (last_ts + timedelta(seconds=_sub_sec)).isoformat() + "Z")
            rows = []
            try:
                while True:
                    chunk = exchange.fetch_ohlcv(
                        symbol, sub_tf, since=since, limit=1000
                    )
                    if not chunk:
                        break
                    rows.extend(chunk)
                    since = chunk[-1][0] + 1
                    time.sleep(0.06)
            except Exception as e:
                log.warning(f"[SubBars] {symbol} update: {e}")

            if rows:
                df_new = pd.DataFrame(
                    rows,
                    columns=['ts','Open','High','Low','Close','Volume']
                )
                df_new['ts'] = pd.to_datetime(
                    df_new['ts'], unit='ms', utc=True
                )
                df_new = (df_new.set_index('ts')
                                .drop_duplicates()
                                .astype(float))
                df = pd.concat([df_old, df_new])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
            else:
                df = df_old

            if len(df) < min_rows:
                try:
                    os.remove(fp)
                except Exception:
                    pass
                df = None
            else:
                try:
                    df.to_parquet(fp)
                except Exception:
                    pass
        except Exception:
            df = None

    # ═══ 2. جلب كامل إن لزم ═══
    if df is None:
        rows = []
        try:
            since = since_full
            while True:
                chunk = exchange.fetch_ohlcv(
                    symbol, sub_tf, since=since, limit=1000
                )
                if not chunk:
                    break
                rows.extend(chunk)
                since = chunk[-1][0] + 1
                time.sleep(0.06)
        except Exception as e:
            log.warning(f"[SubBars] {symbol} {sub_tf} full fetch: {e}")
        if len(rows) < min_rows:
            return None
        df = pd.DataFrame(
            rows, columns=['ts','Open','High','Low','Close','Volume']
        )
        df['ts'] = pd.to_datetime(df['ts'], unit='ms', utc=True)
        df = df.set_index('ts').drop_duplicates().astype(float).sort_index()
        try:
            df.to_parquet(fp)
        except Exception:
            pass

    # ═══ 3. back-fill إذا كان الكاش يبدأ بعد النافذة المطلوبة ═══
    first_ts = df.index.min()
    _gap = timedelta(seconds=_sub_sec * 2)
    if first_ts > since_full_dt + _gap:
        try:
            since = since_full
            end_ms = int(first_ts.timestamp() * 1000)
            _bf = []
            _pages = 0
            while since < end_ms:
                chunk = exchange.fetch_ohlcv(
                    symbol, sub_tf, since=since, limit=1000
                )
                if not chunk:
                    break
                chunk = [c for c in chunk if c[0] < end_ms]
                if not chunk:
                    break
                _bf.extend(chunk)
                since = chunk[-1][0] + 1
                time.sleep(0.06)
                _pages += 1
                if _pages > 400:
                    break
            if _bf:
                df_bf = pd.DataFrame(
                    _bf,
                    columns=['ts','Open','High','Low','Close','Volume']
                )
                df_bf['ts'] = pd.to_datetime(
                    df_bf['ts'], unit='ms', utc=True
                )
                df_bf = (df_bf.set_index('ts')
                              .drop_duplicates()
                              .astype(float))
                df = pd.concat([df_bf, df])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
                try:
                    df.to_parquet(fp)
                except Exception:
                    pass
        except Exception as e:
            log.warning(f"[SubBars] {symbol} backfill: {e}")
    # ═══ 3.5 التحقق والإصلاح المحلي (sub-bars) ═══
    df, gap_ranges, issues = _validate_cache_local(
        df, symbol, sub_tf, _sub_sec, since_ts=since_full_dt
    )
    if df is None or len(df) < min_rows:
        return None

    # ═══ 3.6 جلب فراغات sub-bars فقط ═══
    _gaps_filled = 0
    _bars_fetched = 0
    if issues.get('gaps', 0) > 0 and gap_ranges:
        _relevant = [(s, e) for (s, e) in gap_ranges
                     if e >= since_full_dt]
        if _relevant:
            _n_before = len(df)
            try:
                df_gap = _fetch_ranges(
                    exchange, symbol, sub_tf, _relevant, _sub_sec
                )
            except Exception as e:
                log.warning(f"[Cache-Health-Sub] {symbol} gap fetch "
                            f"failed: {e}")
                df_gap = None
            if df_gap is not None and len(df_gap) > 0:
                df = pd.concat([df, df_gap])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
                _gaps_filled = len(_relevant)
                _bars_fetched = len(df) - _n_before
                try:
                    df.to_parquet(fp)
                    _CACHE_HEALTH['files_saved'] += 1
                except Exception as e:
                    log.debug(f"[Cache-Health-Sub] {symbol} save "
                              f"failed: {e}")

    _log_cache_health(f"{symbol}({sub_tf})", "sub", issues,
                       gaps_filled=_gaps_filled,
                       bars_fetched=_bars_fetched)

    # ═══ 4. الاقتطاع الصارم للـ sub-bars ═══

    # [STRICT-WINDOW-SUB] نطبق نفس المنطق: نحترم --history-days
    # بدقة للفريم الأصغر أيضاً، حتى لا يدخل الكاش القديم في
    # معالجة الشموع الرئيسية للنافذة المطلوبة فقط.
    # [END-DATE-TRUNC]
    df_window = df[(df.index >= since_full_dt) & (df.index <= _end_dt)]

    if len(df_window) >= min_rows:
        log.debug(f"[StrictWindow-Sub] {symbol} {sub_tf}: "
                  f"using {len(df_window)} sub-bars ({days}d)")
        return df_window

    # النافذة صغيرة جداً → لا نرجع للكاش الكامل
    log.debug(f"[StrictWindow-Sub] {symbol} {sub_tf}: window has "
              f"{len(df_window)} sub-bars (< {min_rows}) — "
              f"sub-bar refinement skipped for this symbol")
    return None


def fetch_all_with_subbars(symbols, exchange, main_tf, days, workers=5):
    """Fetch main + sub in one pass. Returns (main_dict, sub_dict)."""
    main = fetch_all(symbols, exchange, main_tf, days, workers=workers)
    sub_tf = _get_subbars_tf(main_tf)
    if not sub_tf or not getattr(CFG, 'SUBBARS_ENABLED', True):
        return main, {}

    sub = {}
    n_limit = int(getattr(CFG, 'SUBBARS_MAX_ASSETS', 0) or 0)
    targets = list(main.keys())[:n_limit] if n_limit > 0 else list(main.keys())

    def _one_sub(sym):
        try:
            df = _load_cached_sub(sym, exchange, sub_tf, days)
            return sym, df
        except Exception as e:
            log.warning(f"[SubBars] {sym} load failed: {e}")
            return sym, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_one_sub, s): s for s in targets}
        for f in as_completed(futs):
            sym, df = f.result()
            if df is not None and len(df) > 0:
                sub[sym] = df
                log.info(f"  ✓ {sym:14s}: {len(df):,} شمعة {sub_tf}")
    return main, sub

def _align_subbars(main_index, sub_df, sub_per_main, tf_sec):
    """
    Align sub-bars to main-bar grid.
    Returns (sub_highs, sub_lows, sub_closes) each (n_main, sub_per_main).
    Missing sub-bars are NaN.
    """
    n = len(main_index)
    sub_highs  = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sub_lows   = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    sub_closes = np.full((n, sub_per_main), np.nan, dtype=np.float64)
    if sub_df is None or len(sub_df) == 0 or sub_per_main <= 0:
        return sub_highs, sub_lows, sub_closes

    try:
        sub_ts_ns = sub_df.index.asi8
        sub_high_vals  = sub_df['High'].values.astype(np.float64)
        sub_low_vals   = sub_df['Low'].values.astype(np.float64)
        sub_close_vals = sub_df['Close'].values.astype(np.float64)
        main_ns = main_index.asi8
        tf_ns = int(tf_sec * 1_000_000_000)

        # ══ [PERF-FIX] Vectorized alignment ══
        # Same result as the per-bar loop, but 50-100× faster.
        _m = len(sub_ts_ns)
        _lo_arr = np.searchsorted(sub_ts_ns, main_ns, side='left')
        _hi_arr = np.searchsorted(sub_ts_ns, main_ns + tf_ns, side='left')
        _counts = np.minimum(_hi_arr - _lo_arr, sub_per_main)
        if len(_counts) > 0:
            _max_k = int(min(int(_counts.max()), sub_per_main))
        else:
            _max_k = 0
        for _k in range(_max_k):
            _mask = _counts > _k
            if not _mask.any():
                continue
            _src_idx = _lo_arr[_mask] + _k
            _valid_2 = _src_idx < _m
            if not _valid_2.all():
                _mask_idx = np.where(_mask)[0][_valid_2]
                _src_idx = _src_idx[_valid_2]
            else:
                _mask_idx = np.where(_mask)[0]
            sub_highs[_mask_idx, _k]  = sub_high_vals[_src_idx]
            sub_lows[_mask_idx, _k]   = sub_low_vals[_src_idx]
            sub_closes[_mask_idx, _k] = sub_close_vals[_src_idx]
    except Exception as e:
        log.warning(f"[SubBars] align failed: {e}")
    return sub_highs, sub_lows, sub_closes

# ════════════════════════════════════════════════════════════════
# § 2  جلب البيانات مع كاش (متوازٍ)
# ════════════════════════════════════════════════════════════════

def _load_cached(symbol, exchange, timeframe, days):
    """
    [SAFE HISTORY-DAYS CACHE]

    المنطق:
      1. قراءة الكاش + forward-update (مطابق للأصل).
      2. back-fill إذا كان الكاش يبدأ بعد since_full_dt.
      3. اقتطاع النافذة فقط إذا كانت ≥ strict_min (2424).
      4. إذا كانت < strict_min → استخدام الكاش الكامل (مطابق للأصل).

    النتيجة:
      - --history-days الكبيرة: تتحكم بالحجم.
      - --history-days الصغيرة: تُرجع الكاش الكامل (كما كان سابقاً).
    """
    fp = os.path.join(CACHE_DIR,
                      f"{symbol.replace('/','_')}_{timeframe}.parquet")
    min_rows = CFG.N + CFG.W + 100
    _tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600

    # الحد الأدنى لـ KMeans
    _kmin_pts = int(getattr(CFG, 'K_MIN_TRAIN_POINTS_PER_CLUSTER', 100))
    _kmax = int(getattr(CFG, 'K_MAX', 12))
    _strict_min = 2 * _kmax * _kmin_pts + CFG.N

    now_utc = datetime.now(timezone.utc)
    # [END-DATE-CUTOFF]
    _end_dt = _resolve_end_datetime()
    since_full_dt = _end_dt - timedelta(days=int(days))
    since_full = exchange.parse8601(since_full_dt.isoformat() + "Z")

    df = None

    # ═══ 1. قراءة الكاش + forward-update ═══
    if os.path.exists(fp):
        try:
            df_old = pd.read_parquet(fp)
            if df_old.index.tz is None:
                df_old.index = pd.to_datetime(df_old.index, utc=True)
            last_ts = df_old.index.max()
            since = exchange.parse8601(
                (last_ts + timedelta(seconds=_tf_sec)).isoformat() + "Z")
            rows = []
            try:
                while True:
                    chunk = exchange.fetch_ohlcv(
                        symbol, timeframe, since=since, limit=1000
                    )
                    if not chunk:
                        break
                    rows.extend(chunk)
                    since = chunk[-1][0] + 1
                    time.sleep(0.06)
            except Exception as e:
                log.warning(f"{symbol} update: {e}")

            if rows:
                df_new = pd.DataFrame(
                    rows,
                    columns=['ts','Open','High','Low','Close','Volume']
                )
                df_new['ts'] = pd.to_datetime(
                    df_new['ts'], unit='ms', utc=True
                )
                df_new = (df_new.set_index('ts')
                                .drop_duplicates()
                                .astype(float))
                df = pd.concat([df_old, df_new])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
            else:
                df = df_old

            if len(df) < min_rows:
                try:
                    os.remove(fp)
                except Exception:
                    pass
                df = None
            else:
                try:
                    df.to_parquet(fp)
                except Exception as e:
                    log.warning(f"{symbol} cache write: {e}")
        except Exception as e:
            log.warning(f"{symbol} cache read: {e}")
            df = None

    # ═══ 2. جلب كامل إن لزم ═══
    if df is None:
        rows = []
        try:
            since = since_full
            while True:
                chunk = exchange.fetch_ohlcv(
                    symbol, timeframe, since=since, limit=1000
                )
                if not chunk:
                    break
                rows.extend(chunk)
                since = chunk[-1][0] + 1
                time.sleep(0.06)
        except Exception as e:
            log.warning(f"{symbol} full fetch: {e}")
        if len(rows) < min_rows:
            return None
        df = pd.DataFrame(
            rows, columns=['ts','Open','High','Low','Close','Volume']
        )
        df['ts'] = pd.to_datetime(df['ts'], unit='ms', utc=True)
        df = df.set_index('ts').drop_duplicates().astype(float).sort_index()
        try:
            df.to_parquet(fp)
        except Exception:
            pass

    # ═══ 3. back-fill إذا كان الكاش يبدأ بعد النافذة المطلوبة ═══
    first_ts = df.index.min()
    _gap = timedelta(seconds=_tf_sec * 2)
    if first_ts > since_full_dt + _gap:
        try:
            since = since_full
            end_ms = int(first_ts.timestamp() * 1000)
            _bf = []
            _pages = 0
            while since < end_ms:
                chunk = exchange.fetch_ohlcv(
                    symbol, timeframe, since=since, limit=1000
                )
                if not chunk:
                    break
                chunk = [c for c in chunk if c[0] < end_ms]
                if not chunk:
                    break
                _bf.extend(chunk)
                since = chunk[-1][0] + 1
                time.sleep(0.06)
                _pages += 1
                if _pages > 200:
                    break
            if _bf:
                df_bf = pd.DataFrame(
                    _bf,
                    columns=['ts','Open','High','Low','Close','Volume']
                )
                df_bf['ts'] = pd.to_datetime(
                    df_bf['ts'], unit='ms', utc=True
                )
                df_bf = (df_bf.set_index('ts')
                              .drop_duplicates()
                              .astype(float))
                df = pd.concat([df_bf, df])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
                try:
                    df.to_parquet(fp)
                except Exception:
                    pass
        except Exception as e:
            log.warning(f"{symbol} backfill: {e}")

    # ═══ 3.5 التحقق والإصلاح المحلي ═══
    df, gap_ranges, issues = _validate_cache_local(
        df, symbol, timeframe, _tf_sec, since_ts=since_full_dt
    )
    if df is None or len(df) < min_rows:
        return None

    # ═══ 3.6 جلب الفراغات فقط (إن وُجدت) ═══
    _gaps_filled = 0
    _bars_fetched = 0
    if issues.get('gaps', 0) > 0 and gap_ranges:
        _candidates = [(s, e) for (s, e) in gap_ranges
                       if e >= since_full_dt]
        # [DEAD-GAPS] Skip gaps the exchange cannot fill
        _relevant = [(s, e) for (s, e) in _candidates
                     if not _is_dead_gap(symbol, timeframe,
                                          int(s.timestamp()),
                                          int(e.timestamp()))]
        _n_dead_skipped = len(_candidates) - len(_relevant)
        if _n_dead_skipped > 0:
            log.debug(f"[Cache-Health] {symbol} {timeframe}: "
                      f"skipped {_n_dead_skipped} known-dead gap(s)")
        if _relevant:
            _n_before = len(df)
            try:
                df_gap = _fetch_ranges(
                    exchange, symbol, timeframe, _relevant, _tf_sec
                )
            except Exception as e:
                log.warning(f"[Cache-Health] {symbol} gap fetch "
                            f"failed: {e}")
                df_gap = None

            # [DEAD-GAPS] Identify gaps that returned no bars
            if df_gap is not None and len(df_gap) > 0:
                _gap_idx = df_gap.index
                for (s, e) in _relevant:
                    _hit = _gap_idx[(_gap_idx >= s) & (_gap_idx <= e)]
                    if len(_hit) == 0:
                        _mark_dead_gap(symbol, timeframe,
                                        int(s.timestamp()),
                                        int(e.timestamp()))
                df = pd.concat([df, df_gap])
                df = (df[~df.index.duplicated(keep='last')]
                        .sort_index())
                _gaps_filled = len(_relevant)
                _bars_fetched = len(df) - _n_before
                try:
                    df.to_parquet(fp)
                    _CACHE_HEALTH['files_saved'] += 1
                except Exception as e:
                    log.debug(f"[Cache-Health] {symbol} save failed: {e}")
            else:
                # Every candidate gap returned nothing → mark all dead
                for (s, e) in _relevant:
                    _mark_dead_gap(symbol, timeframe,
                                    int(s.timestamp()),
                                    int(e.timestamp()))

    # سجّل الملخص
    _log_cache_health(symbol, timeframe, issues,
                       gaps_filled=_gaps_filled,
                       bars_fetched=_bars_fetched)

    # ═══ 4. الاقتطاع الصارم — نحترم --history-days بدقة ═══
    # [STRICT-WINDOW] لا نعود أبداً للكاش الكامل بعد الآن.
    # إذا طلب المستخدم نافذة معينة، نحترمها. إذا كانت النافذة
    # غير كافية رياضياً → يُرفض الأصل بدل تضخيم البيانات بصمت.
    # [END-DATE-TRUNC]
    df_window = df[(df.index >= since_full_dt) & (df.index <= _end_dt)]

    # نتحقق فقط أن النافذة قابلة للمعالجة (N+W+100)
    if len(df_window) >= min_rows:
        log.debug(f"[StrictWindow] {symbol} {timeframe}: "
                  f"using {len(df_window)} bars "
                  f"({days}d requested)")
        return df_window

    # النافذة المطلوبة أصغر من الحد الأدنى للمعالجة → ارفض الأصل
    log.debug(f"[StrictWindow] {symbol} {timeframe}: window has "
              f"{len(df_window)} bars (< {min_rows} required) — "
              f"asset skipped")
    return None


def _fetch_one(args):
    sym, exchange, tf, days = args
    try:
        df = _load_cached(sym, exchange, tf, days)
        if df is None or len(df) < CFG.N+CFG.W+100: return sym, None
        return sym, df
    except Exception as e:
        log.warning(f"{sym}: {e}"); return sym, None


def _fetch_one(args):
    sym, exchange, tf, days = args
    try:
        df = _load_cached(sym, exchange, tf, days)
        if df is None or len(df) < CFG.N+CFG.W+100: return sym, None
        return sym, df
    except Exception as e:
        log.warning(f"{sym}: {e}"); return sym, None


def fetch_all(symbols, exchange, tf, days, workers=5):
    result = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_fetch_one,(s,exchange,tf,days)):s for s in symbols}
        for f in as_completed(futs):
            sym, df = f.result()
            if df is not None:
                result[sym] = df
                log.info(f"  ✓ {sym:14s}: {len(df):,} شمعة")
            else:
                log.warning(f"  ✗ {sym}")
    return result


# ════════════════════════════════════════════════════════════════
# § 3  محرك الميزات R^7
# ════════════════════════════════════════════════════════════════

def compute_features(closes, volumes, N=None):
    N = N or CFG.N

    if _NUMBA_AVAILABLE and CFG.NUMBA_ENABLED:
        closes_f = np.ascontiguousarray(closes, dtype=np.float64)
        volumes_f = np.ascontiguousarray(volumes, dtype=np.float64)
        lr = np.diff(np.log(np.maximum(closes_f, 1e-12)))
        lr = np.ascontiguousarray(lr, dtype=np.float64)
        return _features_kernel(lr, closes_f, volumes_f, int(N))

    # ── Python/scipy fallback (unchanged, only used if numba missing) ──
    n  = len(closes)
    lr = np.diff(np.log(np.maximum(closes, 1e-12)))
    out = []
    for i in range(N, n):
        r = lr[i-N:i]; p = closes[i-N:i+1]; v = volumes[i-N:i]
        s = np.std(r, ddof=1)
        if s < 1e-10: out.append(np.zeros(7)); continue
        vec = np.array([np.mean(r), s,
                        float(skew(r,bias=False)), float(kurtosis(r,bias=False)),
                        float(np.max(p)-np.min(p)),
                        float(np.mean(v)) if len(v)>0 else 1.0,
                        float((closes[i]-closes[i-N])/(closes[i-N]+1e-12))],
                       dtype=np.float64)
        nm = np.linalg.norm(vec)
        if nm > 1.0: vec /= nm
        out.append(vec)
    return np.array(out, dtype=np.float64)


# ════════════════════════════════════════════════════════════════
# § 4  التكميم الديناميكي (التعديل ③)
# ════════════════════════════════════════════════════════════════

def compute_dynamic_k(current_capital: float, adv_usd: np.ndarray,
                       n_train_features: Optional[int] = None) -> int:
    """
    Capital-based K, then capped by data-support bound.

    Capital formula (unchanged):
        K_C = clamp(K_MAX · exp(-α·C/ADV), K_MIN, K_MAX)

    Data-support cap (new):
        K_data = n_train_features / MIN_POINTS_PER_CLUSTER
        K = min(K_C, K_data)

    Rationale: on 4h TF with 930 features and train=465, K=11 produced
    H/theo=0.107 (degenerate). Requiring ≥100 train points per cluster
    yields K_data=4, preventing the collapse.
    """
    adv_mean = float(np.mean(adv_usd[adv_usd > 0])) if np.any(adv_usd > 0) else 1e6
    capital_ratio = current_capital / (adv_mean + CFG.EPSILON)
    k_c = int(np.floor(CFG.K_MAX * np.exp(-CFG.KQUANT_ALPHA * capital_ratio)))
    k_c = max(CFG.K_MIN, min(CFG.K_MAX, k_c))

    if n_train_features is not None and n_train_features > 0:
        min_pts = int(getattr(CFG, 'K_MIN_TRAIN_POINTS_PER_CLUSTER', 100))
        k_data = max(CFG.K_MIN, n_train_features // max(min_pts, 1))
        k_c = min(k_c, k_data)

    return int(k_c)


def fit_kmeans(X, k=None):
    k = k or CFG.K
    # ══ [PERF-FIX] KMeans tuning — 5x speedup, negligible quality loss ══
    # n_init=3 vs 15 : inertia worsens by ~1-2%. random_state=42 makes
    #                  the result fully reproducible regardless.
    # max_iter=100   : typical Lloyd convergence happens at iter 30-50.
    _n_init = int(getattr(CFG, 'KMEANS_N_INIT', 3))
    _max_iter = int(getattr(CFG, 'KMEANS_MAX_ITER', 100))
    km = KMeans(n_clusters=k, n_init=_n_init,
                random_state=42, max_iter=_max_iter)
    km.fit(X); return km

def assign(X, km): return km.predict(X).astype(np.int32)


# ════════════════════════════════════════════════════════════════
# § 5  الثرموديناميك
# ════════════════════════════════════════════════════════════════

def _H(sym, k=None):
    k = k or CFG.K
    c = np.bincount(sym, minlength=k).astype(float)
    p = c/len(sym); nz = p[p>0]
    return float(-np.sum(nz*np.log2(nz+1e-12)))

def entropy_series(sym_q, W=None, k=None):
    """
    Shannon entropy over a sliding window.
    Dispatches to Numba kernel when available (typically 10–30× faster).
    """
    W = W or CFG.W
    k = k or CFG.K

    if _NUMBA_AVAILABLE and CFG.NUMBA_ENABLED:
        sym_q_i = np.ascontiguousarray(sym_q, dtype=np.int64)
        return _entropy_kernel(sym_q_i, int(W), int(k))

    # ── Pure-Python fallback ──
    n = len(sym_q)
    H = np.zeros(n)
    for i in range(W - 1, n):
        H[i] = _H(sym_q[i - W + 1:i + 1], k=k)
    return H

def entropy_regression(H):
    n = len(H)
    if n < 3: return {'slope':0.,'r2':0.,'se':0.,'trend':'neutral'}
    x = np.arange(n,dtype=float)
    sl,_,rv,_,se = linregress(x, H); r2 = rv**2
    if r2 < 0.05: trend='neutral'
    elif sl>0 and (se==0 or sl>2*se): trend='increasing'
    elif sl<0 and (se==0 or abs(sl)>2*se): trend='decreasing'
    else: trend='neutral'
    return {'slope':sl,'r2':r2,'se':se,'trend':trend}


# ════════════════════════════════════════════════════════════════
# § 6  الهندسة
# ════════════════════════════════════════════════════════════════

def compute_geometry(X, step=None):
    step = step or CFG.L; n,d = X.shape
    C = np.zeros(n); V = np.zeros(n)
    if n < 2:
        C[:] = 0.; V[:] = CFG.EPSILON
        return C, V
    # ══ [PERF-FIX] Precomputed diffs (one np.diff/norm call total) ══
    _all_diffs = np.linalg.norm(np.diff(X, axis=0), axis=1)
    _eye_d = CFG.EPSILON * np.eye(d)
    for s in range(0,n,step):
        e = min(s+step,n); chunk = X[s:e]
        if len(chunk)<2: C[s:e]=0.; V[s:e]=CFG.EPSILON; continue
        C[s:e] = -float(np.mean(_all_diffs[s:e-1]))
        cov    = np.cov(chunk.T) if chunk.shape[0]>1 else np.eye(d)
        V[s:e] = max(np.linalg.det(cov+_eye_d), CFG.EPSILON)
    return C, V


# ════════════════════════════════════════════════════════════════
# § 6.5  Level-2 Numba Kernels (C-speed hot loops)
# ════════════════════════════════════════════════════════════════

# ─── Kernel 1: Lyapunov dynamic (the biggest bottleneck) ─────────

@njit(cache=True, nogil=True)
def _lyapunov_kernel(X, window, steps, min_dist):
    """
    Numba-compiled version of compute_lyapunov_dynamic's core loop.
    Preserves exact semantics of the pure-Python version.
    """
    n, d = X.shape
    lya = np.zeros(n)
    if n < 2 * min_dist + steps + window:
        return lya

    sr = max(1, window // 20)
    # Preallocated buffer for divergence samples
    max_divs = (window // sr) + 1
    divs = np.empty(max_divs, dtype=np.float64)

    for i in range(window, n):
        st = i - window
        ndivs = 0

        for t in range(0, window, sr):
            ta = st + t
            if ta + steps >= n:
                continue

            bd = 1.0e18
            bj = -1

            for j in range(0, window, sr):
                if abs(t - j) < min_dist:
                    continue
                # Manual euclidean norm (avoids np.linalg.norm overhead)
                dd = 0.0
                for k in range(d):
                    diff = X[ta, k] - X[st + j, k]
                    dd += diff * diff
                dd = dd ** 0.5
                if dd < bd:
                    bd = dd
                    bj = j

            if bj == -1 or bd < 1e-12:
                continue

            ja = st + bj
            if ja + steps >= n:
                continue

            ds = 0.0
            for k in range(d):
                diff = X[ta + steps, k] - X[ja + steps, k]
                ds += diff * diff
            ds = ds ** 0.5

            if bd > 0.0 and ds > 0.0 and ndivs < max_divs:
                divs[ndivs] = np.log(ds / bd)
                ndivs += 1

        if ndivs > 3:
            s = 0.0
            for k in range(ndivs):
                s += divs[k]
            lya[i] = (s / ndivs) / steps

    return lya


# ─── Kernel 2: Gauge force & equilibrium gap ────────────────────

@njit(cache=True, nogil=True)
def _gauge_kernel(sym_q, dyn_k, W):
    """
    Numba-compiled gauge force & delta_gap.
    Reuses scratch buffers to avoid per-iteration allocations.
    """
    n = len(sym_q)
    gauge_force = np.zeros(n)
    delta_gap = np.zeros(n)
    if n <= W:
        return gauge_force, delta_gap

    P_star = 1.0 / dyn_k
    counts = np.zeros(dyn_k, dtype=np.int64)
    T_mat = np.zeros((dyn_k, dyn_k), dtype=np.float64)

    for i in range(W, n):
        # ---- Reset counts ----
        for k in range(dyn_k):
            counts[k] = 0
        # ---- Count occurrences in window [i-W, i) ----
        for j in range(i - W, i):
            counts[sym_q[j]] += 1
        # ---- delta_gap = max |P_n - P_star| ----
        max_dev = 0.0
        for k in range(dyn_k):
            P_n = counts[k] / W
            dev = P_n - P_star
            if dev < 0.0:
                dev = -dev
            if dev > max_dev:
                max_dev = dev
        delta_gap[i] = max_dev

        # ---- Reset transition matrix ----
        for a in range(dyn_k):
            for b in range(dyn_k):
                T_mat[a, b] = 0.0

        # ---- Build transition counts ----
        for j in range(i - W + 1, i):
            a = sym_q[j - 1]
            b = sym_q[j]
            T_mat[a, b] += 1.0

        # ---- Normalize ----
        sum_T = 0.0
        for a in range(dyn_k):
            for b in range(dyn_k):
                sum_T += T_mat[a, b]
        if sum_T > 0.0:
            for a in range(dyn_k):
                for b in range(dyn_k):
                    T_mat[a, b] /= sum_T

        # ---- Frobenius norm of A = T - T^T ----
        frob_sq = 0.0
        for a in range(dyn_k):
            for b in range(dyn_k):
                diff = T_mat[a, b] - T_mat[b, a]
                frob_sq += diff * diff
        gauge_force[i] = frob_sq ** 0.5

    return gauge_force, delta_gap


# ─── Kernel 3: Entropy series ───────────────────────────────────

@njit(cache=True, nogil=True)
def _entropy_kernel(sym_q, W, k):
    """
    Numba-compiled Shannon entropy over a sliding window.
    """
    n = len(sym_q)
    H = np.zeros(n)
    if n < W:
        return H

    counts = np.zeros(k, dtype=np.int64)

    for i in range(W - 1, n):
        for kk in range(k):
            counts[kk] = 0
        for j in range(i - W + 1, i + 1):
            idx = sym_q[j]
            if 0 <= idx < k:
                counts[idx] += 1

        H_val = 0.0
        for kk in range(k):
            c = counts[kk]
            if c > 0:
                p = c / W
                H_val -= p * np.log2(p + 1e-12)
        H[i] = H_val

    return H

# ─── Kernel 0: Features (compute_features bottleneck) ───────────

@njit(cache=True, nogil=True)
def _features_kernel(lr, closes, volumes, N):
    """
    Numba-compiled feature extractor — replaces scipy-heavy Python loop.

    For each i in [N, n):
      r = lr[i-N : i]                      (N log-returns)
      s = std(r, ddof=1)
      vec = [mean(r), s, skew_bias_false(r), kurt_bias_false(r),
             max(p)-min(p), mean(v), (p[i]-p[i-N])/p[i-N]]
      normalize if ||vec|| > 1
      if s < 1e-10 → leave row as zeros

    Formulas verified against scipy 1.13:
      skew  bias=False:  g1 * sqrt(N*(N-1)) / (N-2),  g1 = m3_pop/m2_pop^1.5
      kurt  bias=False:  ((N^2-1)*R - 3*(N-1)^2) / ((N-2)*(N-3)),
                         R = m4_pop / m2_pop^2
    """
    n = len(closes)
    out = np.zeros((n - N, 7), dtype=np.float64)

    for i in range(N, n):
        # ── mean of returns ──
        mean_r = 0.0
        for j in range(N):
            mean_r += lr[i - N + j]
        mean_r /= N

        # ── central moments (single pass) ──
        var_sum = 0.0
        m3_sum = 0.0
        m4_sum = 0.0
        for j in range(N):
            diff = lr[i - N + j] - mean_r
            diff2 = diff * diff
            var_sum += diff2
            m3_sum += diff2 * diff
            m4_sum += diff2 * diff2

        s = np.sqrt(var_sum / (N - 1))
        if s < 1e-10:
            continue

        m2_pop = var_sum / N
        m3_pop = m3_sum / N
        m4_pop = m4_sum / N

        # ── skew (bias=False) ──
        if m2_pop > 0.0 and N > 2:
            g1 = m3_pop / (m2_pop ** 1.5)
            skew_val = g1 * np.sqrt(N * (N - 1.0)) / (N - 2.0)
        else:
            skew_val = 0.0

        # ── kurtosis (bias=False, fisher=True — scipy default) ──
        if m2_pop > 0.0 and N > 3:
            R = m4_pop / (m2_pop * m2_pop)
            kurt_val = (((N * N - 1.0) * R - 3.0 * (N - 1.0) ** 2)
                        / ((N - 2.0) * (N - 3.0)))
        else:
            kurt_val = 0.0

        # ── range of closes[i-N : i+1] ──
        p_min = closes[i - N]
        p_max = closes[i - N]
        for j in range(1, N + 1):
            v = closes[i - N + j]
            if v < p_min:
                p_min = v
            if v > p_max:
                p_max = v

        # ── mean of volumes[i-N : i] ──
        v_mean = 0.0
        for j in range(N):
            v_mean += volumes[i - N + j]
        v_mean /= N
        if v_mean <= 0.0:
            v_mean = 1.0

        pct_change = (closes[i] - closes[i - N]) / (closes[i - N] + 1e-12)

        # ── build & normalize ──
        prange = p_max - p_min
        norm = np.sqrt(mean_r * mean_r + s * s + skew_val * skew_val +
                       kurt_val * kurt_val + prange * prange +
                       v_mean * v_mean + pct_change * pct_change)
        scale = 1.0 / norm if norm > 1.0 else 1.0

        out[i - N, 0] = mean_r * scale
        out[i - N, 1] = s * scale
        out[i - N, 2] = skew_val * scale
        out[i - N, 3] = kurt_val * scale
        out[i - N, 4] = prange * scale
        out[i - N, 5] = v_mean * scale
        out[i - N, 6] = pct_change * scale

    return out

# ════════════════════════════════════════════════════════════════
# Wrapper functions — dispatch to numba or pure-Python depending on
# availability and CFG.NUMBA_ENABLED.
# ════════════════════════════════════════════════════════════════

def _warmup_numba_kernels():
    """
    Trigger JIT compilation once at startup so timing is predictable.
    Uses tiny dummy data — cheap.
    """
    if not (_NUMBA_AVAILABLE and CFG.NUMBA_ENABLED):
        return
    t0 = time.time()
    try:
        _ = _lyapunov_kernel(
            np.random.randn(120, 7).astype(np.float64),
            window=60, steps=5, min_dist=10
        )
        _ = _gauge_kernel(
            np.random.randint(0, 4, size=100).astype(np.int64),
            dyn_k=4, W=20
        )
        _ = _entropy_kernel(
            np.random.randint(0, 4, size=100).astype(np.int64),
            W=20, k=4
        )
        # NEW: features kernel (biggest hot loop)
        _ = _features_kernel(
            np.random.randn(200).astype(np.float64),
            np.random.randn(201).astype(np.float64) + 100.0,
            np.random.rand(201).astype(np.float64) + 1.0,
            24,
        )
        log.info(f"[Level-2] Numba kernels warm (JIT ready in {time.time()-t0:.1f}s)")
    except Exception as e:
        log.warning(f"[Level-2] Numba warmup failed: {e}")

# ════════════════════════════════════════════════════════════════
# § 7  ديناميكا الطاقة
# ════════════════════════════════════════════════════════════════

def compute_lyapunov_dynamic(X, window=60, steps=5, min_dist=10):
    """
    Lyapunov exponent via nearest-neighbor divergence.
    Dispatches to Numba kernel when available (typically 50–200× faster).
    """
    if _NUMBA_AVAILABLE and CFG.NUMBA_ENABLED:
        # Numba expects contiguous float64
        X_f = np.ascontiguousarray(X, dtype=np.float64)
        return _lyapunov_kernel(X_f, window, steps, min_dist)

    # ── Pure-Python fallback (identical to original) ──
    n, d = X.shape
    lya = np.zeros(n)
    if n < 2 * min_dist + steps + window:
        return lya
    sr = max(1, window // 20)
    for i in range(window, n):
        st = i - window
        chunk = X[st:i]
        divs = []
        for t in range(0, window, sr):
            ta = st + t
            if ta + steps >= n:
                continue
            xt = chunk[t]
            bd = float('inf')
            bj = -1
            for j in range(0, window, sr):
                if abs(t - j) < min_dist:
                    continue
                dd = np.linalg.norm(xt - chunk[j])
                if dd < bd:
                    bd = dd
                    bj = j
            if bj == -1 or bd < 1e-12:
                continue
            ja = st + bj
            if ja + steps >= n:
                continue
            ds = np.linalg.norm(X[ta + steps] - X[ja + steps])
            if bd > 0:
                divs.append(np.log(ds / bd))
        if len(divs) > 3:
            lya[i] = np.mean(divs) / steps
    return lya

def compute_energy_dynamics(closes, lr_full, X, feat_start):
    n = len(X); N = CFG.N; KE = np.zeros(n)
    # ══ [PERF-FIX] Vectorized KE via cumulative sums ══
    # sum(lr_full[ci-N:ci]^2) = cs[ci] - cs[ci-N]
    _lr_sq = lr_full ** 2
    if (n > 0 and feat_start >= N
            and len(_lr_sq) >= (feat_start + n)):
        _cs = np.empty(len(_lr_sq) + 1, dtype=np.float64)
        _cs[0] = 0.0
        np.cumsum(_lr_sq, out=_cs[1:])
        _ci_arr = np.arange(feat_start, feat_start + n, dtype=np.int64)
        _window_sums = _cs[_ci_arr] - _cs[_ci_arr - N]
        KE[:] = 0.5 * _window_sums / N
    else:
        # Safe fallback for edge cases
        for i in range(n):
            ci = feat_start + i
            if ci >= N:
                KE[i] = 0.5 * float(np.mean(_lr_sq[ci - N:ci]))
    lya  = compute_lyapunov_dynamic(X, window=60, steps=5, min_dist=10)
    dKE  = np.diff(KE,  prepend=KE[0])
    d2KE = np.diff(dKE, prepend=dKE[0])
    return {'KE':KE,'dKE':dKE,'d2KE':d2KE,'lya':lya}

def compute_PE(X, km, H):
    centroids = km.cluster_centers_; labels = km.predict(X)
    k = len(centroids)
    H_max = np.log2(k)
    dists = np.linalg.norm(X-centroids[labels], axis=1)
    order = np.clip(1.-H/(H_max+1e-12), 0., 1.)
    return dists*order


# ════════════════════════════════════════════════════════════════
# § 8  كاشف الانعكاس TRI
# ════════════════════════════════════════════════════════════════

def compute_tri(dH, d2H, dF, dKE, lya):
    q75 = np.percentile(lya[lya>0],75) if np.any(lya>0) else 1.
    thr = q75*CFG.LYA_THRESHOLD_MULT
    tri = np.zeros(len(dH), dtype=np.float32)
    tri += (dF  > 0).astype(np.float32)
    tri += (d2H > 0.01).astype(np.float32)
    tri += (dKE < 0).astype(np.float32)
    tri += (lya > thr).astype(np.float32)
    return tri


# ════════════════════════════════════════════════════════════════
# § 9  نقطة الدخول المثلى
# ════════════════════════════════════════════════════════════════

def find_optimal_entry(ci0, closes, KE, atr, action, feat_start):
    start = ci0+1; end = min(start+CFG.OPTIMAL_ENTRY_WAIT, len(closes)-1)
    if start >= end: return ci0, closes[ci0]
    p0   = closes[ci0]; dip = atr/p0*CFG.OPTIMAL_ENTRY_DIP
    ptgt = p0*(1.-dip) if action=="BUY" else p0*(1.+dip)
    for ci in range(start,end):
        p = closes[ci]
        if action=="BUY"  and p<=ptgt: return ci, p
        if action=="SELL" and p>=ptgt: return ci, p
    ks = max(start-feat_start, 0); ke = min(end-feat_start, len(KE)-1)
    if ke>ks:
        lm = int(np.argmin(KE[ks:ke]))
        bi = start+lm
        if bi < len(closes): return bi, closes[bi]
    return start, closes[start]


# ════════════════════════════════════════════════════════════════
# [BACKTEST REALISM] — Slippage & fee helpers
# ════════════════════════════════════════════════════════════════

def _taker_slippage_bps(adv_usd) -> float:
    """
    Taker slippage (half-spread + small impact) in basis points,
    derived from 24h quote volume. Calibrated to typical Binance
    USDT-M Futures order books:

        adv ≥ 5e10 (BTC)       → 1.0 bps
        adv ≥ 5e9  (ETH)       → 1.5 bps
        adv ≥ 1e9  (SOL, BNB)  → 2.5 bps
        adv ≥ 1e8  (WIF, DOGE) → 5.0 bps
        adv ≥ 1e7  (small alt) → 10.0 bps
        adv <  1e7             → 20.0 bps
    """
    try:
        a = float(adv_usd)
    except Exception:
        return 5.0
    if a >= 5e10: return 1.0
    if a >= 5e9:  return 1.5
    if a >= 1e9:  return 2.5
    if a >= 1e8:  return 5.0
    if a >= 1e7:  return 10.0
    return 20.0


def _exit_is_taker(exit_rsn: str) -> bool:
    r = str(exit_rsn or "")
    _apex_urgent = bool(getattr(CFG, 'PO_EXIT_APEX_URGENT', True))
    _apex_match = _apex_urgent and (("Apex" in r) or ("Topo-Div" in r))
    # [BEEsc-FIX] "BEEsc-breakeven" تخرج عند entry → تعبر السبريد
    # → taker (بالضبط مثل Hard TP)
    if (("Emergency" in r) or ("Hard TP" in r)
            or ("BEEsc-breakeven" in r)
            or ("LiqProximity" in r) or _apex_match):
        return True
    return False


# ════════════════════════════════════════════════════════════════
# § 10  نموذج الانزلاق (كايل)
# ════════════════════════════════════════════════════════════════

def apply_slippage(price, qty, adv_usd, action, mode="backtest",
                   is_taker=False):
    """
    Realistic slippage model (Backtest only).

    - Maker fills (entry GTX, exit post-only) → 0 slippage.
    - Taker fills (market, marketable-limit, stop-market) → adverse
      slippage from half-spread, scaled by asset liquidity.

    Live (mode != 'backtest') returns price unchanged: the exchange
    applies real slippage.
    """
    if mode != "backtest":
        return price
    if not is_taker:
        return price
    if price <= 0:
        return price

    bps = _taker_slippage_bps(adv_usd)
    slip_frac = bps * 1e-4

    # Adverse: buyer pays more, seller receives less
    if action == "BUY":
        return float(price * (1.0 + slip_frac))
    else:
        return float(price * (1.0 - slip_frac))

# ════════════════════════════════════════════════════════════════
# § 11  بنية البيانات
# ════════════════════════════════════════════════════════════════

@dataclass
class AssetData:
    symbol: str
    closes: np.ndarray
    highs: np.ndarray
    lows: np.ndarray
    volumes: np.ndarray
    timestamps: pd.DatetimeIndex
    X: np.ndarray
    sym_q: np.ndarray
    H: np.ndarray
    dH: np.ndarray
    d2H: np.ndarray
    E_therm: np.ndarray
    F: np.ndarray
    dF: np.ndarray
    C: np.ndarray
    V: np.ndarray
    h: np.ndarray
    score: np.ndarray
    ema200: np.ndarray
    ema_accel: np.ndarray  
    atr14: np.ndarray
    adv_usd: np.ndarray
    KE: np.ndarray
    PE: np.ndarray
    ME: np.ndarray
    dKE: np.ndarray
    lya: np.ndarray
    tri: np.ndarray
    T_info: np.ndarray  
    train_end: int
    feat_start: int
    km: KMeans
    dynamic_k: int  
    
    # حقول النظرية الموحدة الإضافية:
    gauge_force: np.ndarray
    friction: np.ndarray
    delta_gap: np.ndarray
    geodesic_accel: np.ndarray
    score_q95_train: float
    # ══ [SUB-BARS] ══
    sub_highs:  Optional[np.ndarray] = None   # shape (n_bars, sub_per_main)
    sub_lows:   Optional[np.ndarray] = None
    sub_closes: Optional[np.ndarray] = None
    sub_per_main: int = 0
    sub_tf: str = ""

@dataclass
class Signal:
    timestamp: pd.Timestamp; symbol: str; price: float; score: float
    action: str; sl: float; tp1: float; tp2: float; tp3: float
    atr: float; lam: float; close_idx: int; feat_idx: int
    adv_usd: float; tri_val: float
    dynamic_risk: float
    T_info_val: float
    dyn_sl_factor: float = 0.1
    # ══ [SMART ENTRY] ══
    entry_ref_price: float = 0.0   # close price at signal time (dip ref)
    entry_base_dip: float = 0.0    # |ref_price − price| in price units
    # ══ [MFAL] Signal-time feature vector for Quality factor ══
    mfal_x: Optional[np.ndarray] = None
    mfal_p_act: float = 0.0

@dataclass
class Trade:
    symbol: str; action: str; entry_price: float; exit_price: float
    pos_size: float; gross_pnl: float; fee: float; net_pnl: float
    capital_after: float; log_return: float
    entry_time: pd.Timestamp; exit_reason: str
    score: float; lam: float; liq_warn: bool
    slippage_paid: float; entry_optimized: bool; tri_at_entry: float
    dynamic_risk_used: float
    T_info_at_entry: float
    mfe_frac: float = 0.0   # ← أضف هذا السطر

@dataclass
class OpenPosition:
    symbol: str; signal: Signal
    entry_px: float; pos_size: float; trail_sl: float
    entry_cap: float; entry_ci: int; current_ci: int
    slip_paid: float; opt_entry: bool; tri_entry: float
    mfe_frac: float = 0.0
    peak_price: float = 0.0
    trail_dist_frac: float = 0.003
    trail_activate_frac: float = 0.004
    sl_dist_initial: float = 0.0
    trail_peak_R: float = 0.0
    entry_sub_idx: int = 0
    partial_taken: bool = False      # [FIX 4]
    partial_pnl: float = 0.0         # [FIX 4] accumulated partial profit
    _signal_sl_above_beesc: bool = False   # [Signal-SL] BEEsc disabled flag
    entry_is_taker: bool = False     # [PARITY-PATCH v1]


# ════════════════════════════════════════════════════════════════
# § النظرية الموحدة: حقل المقياس، الاحتكاك، وفجوة التوازن
# ════════════════════════════════════════════════════════════════

def compute_gauge_force_and_gap(sym_q: np.ndarray, dyn_k: int,
                                W: int = CFG.W) -> Tuple[np.ndarray, np.ndarray]:
    """
    Emergent gauge field strength + equilibrium gap from symbolic transitions.
    Dispatches to Numba kernel when available (typically 10–30× faster).
    """
    if _NUMBA_AVAILABLE and CFG.NUMBA_ENABLED:
        sym_q_i = np.ascontiguousarray(sym_q, dtype=np.int64)
        return _gauge_kernel(sym_q_i, int(dyn_k), int(W))

    # ── Pure-Python fallback (identical to original) ──
    n = len(sym_q)
    gauge_force = np.zeros(n, dtype=np.float64)
    delta_gap = np.zeros(n, dtype=np.float64)
    P_star = 1.0 / dyn_k

    for i in range(W, n):
        window = sym_q[i - W:i]
        counts = np.bincount(window, minlength=dyn_k)
        P_n = counts / W
        delta_gap[i] = np.max(np.abs(P_n - P_star))

        T_mat = np.zeros((dyn_k, dyn_k), dtype=np.float64)
        for j in range(1, len(window)):
            T_mat[window[j - 1], window[j]] += 1

        sum_T = np.sum(T_mat)
        if sum_T > 0:
            T_mat /= sum_T

        A = T_mat - T_mat.T
        gauge_force[i] = np.linalg.norm(A, ord='fro')

    return gauge_force, delta_gap


def compute_entropy_friction(H: np.ndarray, dyn_k: int) -> np.ndarray:
    """
    حساب معامل الاحتكاك الإنتروبي المتغير للأنظمة الرمزية (القسم 4.1).
    Γ(S) = γ0 + κ * exp(ξ * (1 - S/S_max))
    """
    H_max = np.log2(dyn_k) + 1e-12
    # نسبة الإنتروبيا المقيدة ضمن المجال [0, 1]
    S_ratio = np.clip(H / H_max, 0.0, 1.0)
    gamma = CFG.GAMMA_0 + CFG.KAPPA * np.exp(CFG.XI * (1.0 - S_ratio))
    return gamma

# ════════════════════════════════════════════════════════════════
# § 12  معالجة أصل واحد (Pipeline) + تسارع EMA (التعديل ⑤)
# ════════════════════════════════════════════════════════════════

def process_asset(symbol, df, km_ext=None, current_capital=None, sub_df=None):
    closes = df['Close'].values.astype(np.float64)
    highs  = df['High'].values.astype(np.float64)
    lows   = df['Low'].values.astype(np.float64)
    vols   = df['Volume'].values.astype(np.float64)
    ts     = df.index; N = CFG.N
    if len(closes) < N+CFG.W+100: return None

    feat_start = N
    X = compute_features(closes, vols, N)
    n = len(X)
    if n < CFG.W+50: return None

    train_end = int(n*CFG.TRAIN_FRACTION)

    # ══ التعديل ③: K ديناميكي ════════════════════════════════
    _adv_bars_eff = int(getattr(CFG, 'ADV_BARS', 24))
    adv_raw = pd.Series(vols*closes).rolling(_adv_bars_eff, min_periods=1).mean().values
    cap_now = current_capital if current_capital else CFG.INITIAL_CAPITAL
    dyn_k   = compute_dynamic_k(cap_now, adv_raw[:train_end+feat_start],
                                 n_train_features=train_end)
    # ══════════════════════════════════════════════════════════

    # ══ [K-ROBUST] Fit KMeans with automatic K-fallback. ══
    # If the initial K yields degenerate clustering (H_train far below
    # log2(K)), retry with K/2, K/4, ..., K=2. Prevents the catastrophic
    # "assets empty -> no signals" failure mode where every symbol
    # returned None on a transient degenerate fit.
    _k_threshold = float(getattr(CFG, 'K_DEGENERATE_H_RATIO', 0.25))
    _k_skip = getattr(CFG, 'K_SKIP_IF_DEGENERATE', True)

    if km_ext is not None:
        # External KMeans provided -> trust it & keep cluster count in sync
        km = km_ext
        dyn_k = int(getattr(km, 'n_clusters', dyn_k))
        sym_q = assign(X, km)
        H = entropy_series(sym_q, k=dyn_k)
        dH = np.diff(H, prepend=H[0])
        d2H = np.diff(dH, prepend=dH[0])
        if _k_skip and train_end > 0:
            _H_train_mean = float(np.mean(H[:train_end]))
            _H_theo = np.log2(max(int(dyn_k), 2))
            _ratio = _H_train_mean / max(_H_theo, 1e-9)
            if _ratio < _k_threshold:
                log.warning(
                    f"[K-Fallback] {symbol}: degenerate with km_ext "
                    f"(ratio={_ratio:.3f}, K={dyn_k}) -- returning None"
                )
                return None
    else:
        # Build candidate list: K_initial, K/2, K/4, ..., 2
        _k_initial = int(dyn_k)
        _k_candidates = [_k_initial]
        _k_cur = _k_initial
        while _k_cur > 2:
            _k_cur = max(2, _k_cur // 2)
            if _k_cur not in _k_candidates:
                _k_candidates.append(_k_cur)

        _k_chosen = None
        _km_chosen = None
        _sym_q_chosen = None
        _H_chosen = None
        _last_ratio = None
        _last_k_tried = None

        for _k_try in _k_candidates:
            _last_k_tried = _k_try
            try:
                _km_try = fit_kmeans(X[:train_end], k=_k_try)
                _sym_q_try = assign(X, _km_try)
                _H_try = entropy_series(_sym_q_try, k=_k_try)
                if _k_skip and train_end > 0:
                    _H_mean_try = float(np.mean(_H_try[:train_end]))
                    _H_theo_try = np.log2(max(_k_try, 2))
                    _ratio_try = _H_mean_try / max(_H_theo_try, 1e-9)
                    _last_ratio = _ratio_try
                    if _ratio_try < _k_threshold:
                        log.debug(
                            f"[K-Fallback] {symbol} K={_k_try} "
                            f"degenerate (ratio={_ratio_try:.3f})"
                        )
                        continue
                _k_chosen = _k_try
                _km_chosen = _km_try
                _sym_q_chosen = _sym_q_try
                _H_chosen = _H_try
                break
            except Exception as _e:
                log.debug(
                    f"[K-Fallback] {symbol} fit K={_k_try} failed: {_e}"
                )
                continue

        if _k_chosen is None:
            # Last resort: force K=2 (guaranteed non-degenerate for any
            # non-trivial distribution: H_max = 1, threshold = 0.25).
            try:
                _k_chosen = 2
                _km_chosen = fit_kmeans(X[:train_end], k=2)
                _sym_q_chosen = assign(X, _km_chosen)
                _H_chosen = entropy_series(_sym_q_chosen, k=2)
                log.warning(
                    f"[K-Fallback] {symbol}: all K degenerate "
                    f"(last K={_last_k_tried}, ratio={_last_ratio}) "
                    f"-- forced K=2"
                )
            except Exception as _e:
                log.warning(
                    f"[K-Fallback] {symbol}: K=2 fallback failed: {_e} "
                    f"-- returning None"
                )
                return None

        if _k_chosen != _k_initial:
            log.info(
                f"[K-Fallback] {symbol}: K={_k_initial}->{_k_chosen} "
                f"(ratio={_last_ratio})"
            )

        km = _km_chosen
        sym_q = _sym_q_chosen
        H = _H_chosen
        dH = np.diff(H, prepend=H[0])
        d2H = np.diff(dH, prepend=dH[0])
        dyn_k = int(_k_chosen)   # propagate for downstream uses

    lr_full = np.diff(np.log(np.maximum(closes,1e-12)))
    E_therm = np.zeros(n)
    for i in range(n):
        ci = feat_start+i
        if ci >= N:
            w = lr_full[ci-N:ci]
            E_therm[i] = float(np.std(w,ddof=1)) if len(w)>=2 else 0.

    F  = E_therm - H
    dF = np.diff(F, prepend=F[0])

    # ══ التعديل ①: درجة الحرارة المعلوماتية (TF-UNIFIED) ══
    # T_abs يجب أن يكون ثابتاً عبر الأُطر. بما أن E_therm ∝ √(TF_SECONDS)،
    # نضرب في √TF_SCALE لجعله مستقلاً عن الإطار.
    T_info_raw = np.abs(dF / (np.abs(dH) + 1e-9))
    _tf_scale_t = max(float(getattr(CFG, 'TF_SCALE', 1.0)), 1e-6)
    T_abs = E_therm * 400.0 * np.sqrt(_tf_scale_t)
    T_info = T_info_raw + T_abs
    T_info = np.clip(T_info, 0.5, 20.0)
    # ══════════════════════════════════════════════════════════

    # ══ حساب المكونات المادية والهندسة الناشئة ═══════════════
    # 1. فجوة التوازن وحقل المقياس
    gauge_force, delta_gap = compute_gauge_force_and_gap(sym_q, dyn_k, CFG.W)
    
    # 2. الاحتكاك التفاضلي Γ
    friction = compute_entropy_friction(H, dyn_k)
    
    # 3. المعادلة الجيوديسية التفاضلية القسرية (القسم 13.5):
    # D_dot(λ_dot) = -∇F + q * F_gauge * λ_dot - Γ * λ_dot
    # ══ [PERF-FIX] vectorized (was Python loop) — ~100x on this block ══
    # Element-wise operations on length-n arrays. Mathematically
    # identical to the loop above.
    geodesic_accel = (
        -dF
        + CFG.LORENTZ_CHARGE_Q * gauge_force * dH
        - friction * dH
    ).astype(np.float64, copy=False)

    C, V = compute_geometry(X)
    V_tr = V[:train_end]; vv = V_tr[V_tr>CFG.EPSILON]
    V_q20 = np.percentile(vv,20) if len(vv)>0 else np.percentile(V_tr,20)
    V_q20a = np.full(n, V_q20)

    # ══ [THRESHOLD MODE] Absolute vs z-score for h and score terms ══
    # We always compute the z-scores (cheap) so they remain available
    # if USE_ABSOLUTE_THRESHOLDS is flipped later. The HMM state and
    # score terms use whichever mode is active.
    _dH_mu, _dH_sd = _robust_center_scale(dH[:max(train_end, 1)])
    _dF_mu, _dF_sd = _robust_center_scale(dF[:max(train_end, 1)])
    dH_z = (dH - _dH_mu) / max(_dH_sd, 1e-12)
    dF_z = (dF - _dF_mu) / max(_dF_sd, 1e-12)

    _use_abs = bool(getattr(CFG, 'USE_ABSOLUTE_THRESHOLDS', True))

    if _use_abs:
        # ── HMM state from ABSOLUTE dH ──
        h = np.ones(n, dtype=np.int32)
        h[dH >  CFG.DH_HMM_UPPER] = 0
        h[dH <  CFG.DH_HMM_LOWER] = 2

        # ── Score uses ABSOLUTE thresholds ──
        sc = np.zeros(n)
        sc += np.abs(geodesic_accel) * 10.0
        sc += CFG.W_CURV    * (C > CFG.CURV_THRESHOLD).astype(float)
        sc += CFG.W_VOL     * (V < V_q20a).astype(float)
        sc += CFG.W_ENTROPY * ((dH < CFG.DH_ENTROPY_THRESHOLD) & (d2H < 0)).astype(float)
        sc += CFG.W_HMM     * ((h == 2) | ((h == 0) & (dH < -CFG.DH_ENTROPY_THRESHOLD))).astype(float)
        sc += CFG.W_FREE_E  * (dF < CFG.DF_FREE_E_THRESHOLD).astype(float)
    else:
        # ── HMM state from Z-SCORED dH ──
        h = np.ones(n, dtype=np.int32)
        h[dH_z >  CFG.DH_HMM_UPPER_Z] = 0
        h[dH_z <  CFG.DH_HMM_LOWER_Z] = 2

        # ── Score uses Z-SCORE thresholds ──
        sc = np.zeros(n)
        sc += np.abs(geodesic_accel) * 10.0
        sc += CFG.W_CURV    * (C > CFG.CURV_THRESHOLD).astype(float)
        sc += CFG.W_VOL     * (V < V_q20a).astype(float)
        sc += CFG.W_ENTROPY * ((dH_z < CFG.DH_ENTROPY_Z) & (d2H < 0)).astype(float)
        sc += CFG.W_HMM     * ((h == 2) | ((h == 0) & (dH_z < -CFG.DH_ENTROPY_Z))).astype(float)
        sc += CFG.W_FREE_E  * (dF_z < CFG.DF_FREE_E_Z).astype(float)
    # ══════════════════════════════════════════════════════════
    # ══════════════════════════════════════════════════════════

    # ══ [ADAPTIVE FIX #4] Q95 of score on training portion ══
    _score_q95_train = float(np.percentile(sc[:max(train_end, 1)], 95))

    # ══ حساب EMA وتسارعه (التعديل ⑤) ════════════════════════
    ema200_series = pd.Series(closes).ewm(span=CFG.EMA_SPAN, adjust=False).mean().values
    ema_diff  = np.diff(ema200_series, prepend=ema200_series[0])
    ema_accel = np.diff(ema_diff,      prepend=ema_diff[0])
    # ══════════════════════════════════════════════════════════

    tr  = np.maximum(highs[1:]-lows[1:],
          np.maximum(np.abs(highs[1:]-closes[:-1]), np.abs(lows[1:]-closes[:-1])))
    tr  = np.concatenate([[tr[0]],tr])
    atr = pd.Series(tr).rolling(CFG.ATR_PERIOD, min_periods=1).mean().values
    adv = pd.Series(vols*closes).rolling(_adv_bars_eff, min_periods=1).mean().values

    ed  = compute_energy_dynamics(closes, lr_full, X, feat_start)
    KE  = ed['KE']; dKE = ed['dKE']
    PE  = compute_PE(X, km, H)
    ME  = KE+PE
    tri = compute_tri(dH, d2H, dF, dKE, ed['lya'])

    # ══ [SUB-BARS] Align finer bars to the main grid ══
    _sub_h, _sub_l, _sub_c = None, None, None
    _sub_pm = 0
    _sub_tf_name = ""
    if (getattr(CFG, 'SUBBARS_ENABLED', True)
            and sub_df is not None and len(sub_df) > 0):
        _sub_tf_name = _get_subbars_tf(CFG.timeframe) or ""
        if _sub_tf_name:
            _sub_pm = _sub_per_main(CFG.timeframe, _sub_tf_name)
            if _sub_pm >= 2:
                _sub_h, _sub_l, _sub_c = _align_subbars(
                    ts, sub_df, _sub_pm, int(CFG.TF_SECONDS)
                )

    return AssetData(
        symbol=symbol, closes=closes, highs=highs, lows=lows,
        volumes=vols, timestamps=ts, X=X, sym_q=sym_q,
        H=H, dH=dH, d2H=d2H, E_therm=E_therm, F=F, dF=dF,
        C=C, V=V, h=h, score=sc,
        ema200=ema200_series, ema_accel=ema_accel,
        atr14=atr, adv_usd=adv,
        KE=KE, PE=PE, ME=ME, dKE=dKE, lya=ed['lya'], tri=tri,
        T_info=T_info,
        train_end=train_end, feat_start=feat_start, km=km,
        dynamic_k=dyn_k,
        gauge_force=gauge_force, friction=friction,
        delta_gap=delta_gap, geodesic_accel=geodesic_accel,
        score_q95_train=_score_q95_train,
        sub_highs=_sub_h,
        sub_lows=_sub_l,
        sub_closes=_sub_c,
        sub_per_main=_sub_pm,
        sub_tf=_sub_tf_name,
    )


# ════════════════════════════════════════════════════════════════
# § 13  بناء الإشارات (التعديلات ①④⑤)
# ════════════════════════════════════════════════════════════════
def compute_geodesic_target(price, geo_accel, friction, delta_gap, cfg):
    """
    القانون الثالث (مُحسَّن): هدف ربح ديناميكي بدون كبح Δ.
    """
    accel = abs(float(geo_accel))
    fric = float(friction) + 1e-6
    kelly_scale = getattr(cfg, 'KELLY_SCALE', 0.50)  # 0.50 بعد التعديل
    move_ratio = (accel / fric) * kelly_scale  # لا نقسم على Δ
    return float(price * move_ratio)


def compute_geodesic_kelly(ad, fi, cfg):
    """
    الطور الرابع: دالة المخاطرة اللوجستية الثرموديناميكية.
    """
    accel = abs(float(ad.geodesic_accel[fi]))
    fric  = float(ad.friction[fi]) + 1e-6
    T_info = float(ad.T_info[fi])
    
    # 1. القوة الخام
    force_ratio = accel / fric
    
    # 2. التخميد الحراري
    thermal_damp = np.exp(-0.01 / (T_info + 1e-6))
    
    # 3. الدالة اللوجستية (Sigmoid) لتوزيع المخاطرة بنعومة
    # نطرح 2.0 لنجعل مركز الدالة متوازناً مع قوى السوق الطبيعية
    x = (force_ratio * thermal_damp) - 2.0 
    sigmoid = 1.0 / (1.0 + np.exp(-x))
    
    f_star = cfg.MIN_RISK + (cfg.MAX_RISK - cfg.MIN_RISK) * sigmoid
    return float(np.clip(f_star, cfg.MIN_RISK, cfg.MAX_RISK))


# ════════════════════════════════════════════════════════════════
# § SINGULARITY TIMING — Resonance State Detector (Layer 1)
# ════════════════════════════════════════════════════════════════
#
# يكشف حالة الرنين الكسري عند الفهرس fi واتجاه محدد (BUY/SELL).
# الحالات: DORMANT / EMERGING / ACTIVE / DECAYING / INVALID
#
# المنطق الرياضي:
#   a(t) = geodesic_accel[fi]           — التسارع الآني
#   j(t) = a(t) - a(t-1)                — الجيرك (تسارع التسارع)
#   ρ    = (a·sign)/θ  +  λ·(j·sign)/θ_j  — مؤشر الرنين
# حيث sign = +1 للـ BUY و -1 للـ SELL.
#
# التصنيف:
#   ρ < 0                → DORMANT
#   0 ≤ ρ < RHO_EMERGING → DORMANT (لكن Jerk لا يزال ضعيفاً)
#   RHO_EMERGING ≤ ρ < RHO_ACTIVE → EMERGING (إن استمر الجيرك)
#   ρ ≥ RHO_ACTIVE       → ACTIVE  (إن استمر الجيرك)
#   a·sign < -θ أو a·sign ≥ 0.9θ → DECAYING (انفجر أو عكس)
# ════════════════════════════════════════════════════════════════

def _resonance_state_for_direction(ad, fi: int, action: str,
                                     cfg=None) -> Tuple[str, float]:
    """
    يُعيد (state, rho) للاتجاه المطلوب باستخدام مراتب مئوية.

    المنهجية الجديدة:
      - يُحسب توزيع |geodesic_accel| على نافذة متدحرجة (SING_LOOKBACK_BARS).
      - يُصنَّف التسارع الحالي حسب مرتبته ضمن هذا التوزيع.
      - هذا يتكيف تلقائياً مع تقلب كل أصل دون عتبات مطلقة.

    الحالات:
      - DECAYING : التسارع قوي وضد الاتجاه (a1_s < -median)
      - ACTIVE   : |a| في أعلى 10% وjerk مؤيد
      - EMERGING : |a| في أعلى 30% وjerk مؤيد
      - DORMANT  : باقي الحالات
      - INVALID  : بيانات غير كافية
    """
    if cfg is None:
        cfg = CFG

    if not getattr(cfg, 'SING_TIMING_ENABLED', False):
        return "DORMANT", 0.0

    try:
        if fi < 30:
            return "INVALID", 0.0
        if fi >= len(ad.geodesic_accel):
            return "INVALID", 0.0

        # ── نافذة التاريخ ──
        _lookback = int(getattr(cfg, 'SING_LOOKBACK_BARS', 200))
        _start = max(0, fi - _lookback)
        _window = ad.geodesic_accel[_start:fi + 1]

        if len(_window) < 30:
            return "DORMANT", 0.0

        _abs_window = np.abs(_window).astype(np.float64)
        _a_med = float(np.median(_abs_window))
        _a_p70 = float(np.percentile(_abs_window, 70))
        _a_p90 = float(np.percentile(_abs_window, 90))

        if _a_med < 1e-12:
            return "DORMANT", 0.0

        # ── القيم الحالية ──
        a1 = float(ad.geodesic_accel[fi])
        j1 = a1 - float(ad.geodesic_accel[fi - 1])
        sign = 1.0 if action == "BUY" else -1.0
        a1_s = a1 * sign
        j1_s = j1 * sign
        a1_abs = abs(a1)

        # ── DECAYING: التسارع قوي وضد الاتجاه ──
        # إذا كان التسارع > الوسيط وضد الاتجاه → انفجار معاكس
        if a1_s < -_a_med:
            return "DECAYING", float(-a1_abs / max(_a_p90, 1e-12))

        # ── رتبة |a| الحالية في النافذة ──
        pct_rank = float(np.mean(_abs_window <= a1_abs))

        # ── التحقق من اتجاه الجيرك ──
        # Jerk مؤيد = j1_s > 0 (التسارع يزيد في اتجاهنا)
        j1_ok = (j1_s > 0.0)

        # ── ACTIVE: أعلى 10% + jerk مؤيد ──
        if pct_rank >= float(getattr(cfg, 'SING_PCT_ACTIVE', 0.90)) and j1_ok:
            return "ACTIVE", pct_rank

        # ── EMERGING: أعلى 30% + jerk مؤيد ──
        if pct_rank >= float(getattr(cfg, 'SING_PCT_EMERGING', 0.70)) and j1_ok:
            return "EMERGING", pct_rank

        # ── DECAYING: التسارع في اتجاهنا لكنه ضعيف ومتراجع ──
        # (اختياري: إذا كان jerk سلبياً بقوة، قد يعني انتهاء الانفجار)
        if (a1_s > 0.0 and j1_s < -0.3 * _a_med):
            return "DECAYING", pct_rank

        return "DORMANT", pct_rank

    except Exception as e:
        log.debug(f"[Sing-Timing] state error: {e}")
        return "INVALID", 0.0

# ════════════════════════════════════════════════════════════════
# § SINGULARITY LAYER 3 — Funding Guard Helper
# ════════════════════════════════════════════════════════════════
#
# يحسب عدد الدقائق حتى موعد التمويل القادم على Binance USDT-M.
# مواعيد التمويل الثابتة: 00:00، 08:00، 16:00 UTC.
#
# المنطق:
#   current_hour → (hour // 8 + 1) * 8
#   إذا تجاوز 24 → 0 (منتصف الليل غداً)
#   الدقائق المتبقية = delta_hours × 60 − current_minute
#
# Returns
# -------
# int
#   عدد الدقائق حتى التمويل القادم (قد يكون سالباً إذا مرّ الوقت).
# ════════════════════════════════════════════════════════════════

def _minutes_to_next_funding_utc(cfg=None) -> int:
    """
    يحسب الدقائق المتبقية حتى موعد التمويل القادم على Binance.

    إذا كان NOW قبل 00:00، 08:00، أو 16:00 UTC:
        يرجع عدد الدقائق الإيجابية.
    إذا كان NOW عند موعد التمويل بالضبط:
        يرجع 0.
    """
    if cfg is None:
        cfg = CFG
    try:
        funding_hours = tuple(getattr(
            cfg, 'SING_FUNDING_HOURS_UTC', (0, 8, 16)
        ))
        if not funding_hours:
            funding_hours = (0, 8, 16)

        now_utc = datetime.now(timezone.utc)
        h = int(now_utc.hour)
        m = int(now_utc.minute)

        # ابحث عن أول ساعة تمويل ≥ h
        next_h = None
        for fh in sorted(funding_hours):
            if fh > h:
                next_h = fh
                break
            if fh == h and m == 0:
                next_h = fh
                break

        if next_h is None:
            # لا يوجد موعد اليوم → التالي غداً
            next_h = min(funding_hours) + 24

        delta_minutes = (next_h - h) * 60 - m
        return int(delta_minutes)
    except Exception as e:
        log.debug(f"[Funding Guard] minutes calc failed: {e}")
        return 9999  # fail-open (لا حجب)

def compute_geodesic_stop(entry_price, ad, fi, cfg):
    """
    الطور الخامس: حساب الوقف بنصف قطر فيشر (Decoherence Edge).

    [TF-UNIFIED] sl_dist يُحسب بوحدة σ_price = E_therm[fi] × entry_price.
    هذا يضمن أن sl_dist/σ ثابت عبر الأُطر.

    على 1h مع uncertainty=1, friction≈0.18:
        sl_sigma = 2.0 × 1 / (1 + 0.18×5) = 1.05σ
    وهو مطابق لسلوك الإصدار السابق على 1h.
    """
    # مقياس عدم اليقين
    uncertainty = np.clip(ad.V[fi] / (np.mean(ad.V) + 1e-9), 0.5, 3.0)
    friction = float(ad.friction[fi]) + 1e-6

    # σ_price في هذه الشمعة
    try:
        sigma_frac = float(ad.E_therm[fi]) if 0 <= fi < len(ad.E_therm) else 0.01
        if not np.isfinite(sigma_frac) or sigma_frac <= 1e-6:
            sigma_frac = 0.01
    except Exception:
        sigma_frac = 0.01
    sigma_price = sigma_frac * entry_price

    # SL بوحدة σ (عدد الانحرافات المعيارية)
    _sl_kappa = float(getattr(cfg, 'SL_REF_KAPPA', 2.0))
    sl_sigma = (_sl_kappa * uncertainty) / (1.0 + friction * 5.0)

    # clip بوحدة σ
    _min_s = float(getattr(cfg, 'SL_MIN_SIGMA', 1.0))
    _max_s = float(getattr(cfg, 'SL_MAX_SIGMA', 5.0))
    sl_sigma = float(np.clip(sl_sigma, _min_s, _max_s))

    return float(sl_sigma * sigma_price)


# ════════════════════════════════════════════════════════════════
# § 12.85  UNIFIED ENTRY — Geometry Rebuild at Market Price
# ════════════════════════════════════════════════════════════════
#
# عند الدخول بسعر السوق (Stage 2)، لا نستخدم SL/TP القديمة لأنها
# محسوبة من tunnel_entry_p. نُعيد بناءها من نقطة التوازن الجديدة
# S_new = p_current ∓ friction_drag_current، ثم نحسب sl_dist_new
# بنفس دالة compute_geodesic_stop المستخدمة في build_signals.
#
# النتيجة: R:R = 2.0 دائماً، والهندسة طازجة بنيوياً.
# ════════════════════════════════════════════════════════════════

def _recompute_entry_geometry_at_market(sig, ad, entry_ci, entry_fi, cfg):
    """
    يعيد بناء SL/TP من سعر السوق الحالي بنفس فيزياء build_signals.

    Returns
    -------
    dict | None
        {'entry_px', 'S_new', 'sl_dist_new', 'sl', 'tp1'}
        أو None عند الفشل.
    """
    try:
        if entry_ci < 0 or entry_ci >= len(ad.closes):
            return None
        if entry_fi < 0 or entry_fi >= len(ad.friction):
            return None

        p_current = float(ad.closes[entry_ci])
        if p_current <= 0:
            return None

        # friction_drag_current (نفس معادلة build_signals)
        fric_current = float(ad.friction[entry_fi])
        if not np.isfinite(fric_current) or fric_current < 0:
            fric_current = 0.0

        # ══ [TF-UNIFIED] friction_drag بوحدة σ_price (مطابق لـ build_signals) ══
        try:
            _sigma_frac_g = float(ad.E_therm[entry_fi]) if 0 <= entry_fi < len(ad.E_therm) else 0.01
            if not np.isfinite(_sigma_frac_g) or _sigma_frac_g <= 1e-6:
                _sigma_frac_g = 0.01
        except Exception:
            _sigma_frac_g = 0.01
        _sigma_price_g = _sigma_frac_g * p_current
        _fd_kappa_g = float(getattr(cfg, 'FRICTION_DIP_KAPPA', 4.0))
        friction_drag = _fd_kappa_g * _sigma_price_g

        if sig.action == "BUY":
            S_new = p_current - friction_drag
        else:
            S_new = p_current + friction_drag

        # نفس دالة build_signals
        sl_dist_new = compute_geodesic_stop(S_new, ad, entry_fi, cfg)
        if sl_dist_new <= 0 or not np.isfinite(sl_dist_new):
            return None

        if sig.action == "BUY":
            sl_new = S_new - sl_dist_new
            tp_new = S_new + (sl_dist_new * 2.0)
        else:
            sl_new = S_new + sl_dist_new
            tp_new = S_new - (sl_dist_new * 2.0)

        return {
            'entry_px': p_current,
            'S_new': S_new,
            'sl_dist_new': float(sl_dist_new),
            'sl': float(sl_new),
            'tp1': float(tp_new),
        }
    except Exception:
        return None


# ════════════════════════════════════════════════════════════════
# § 12.86  UNIFIED ENTRY — Stage 2 Conditions
# ════════════════════════════════════════════════════════════════

def _check_unified_stage2(sig, ad, current_ci, current_fi, cfg):
    """
    فحص شروط Stage 2 (الدخول بسعر السوق بعد فشل Stage 1).

    الشروط:
      1. العمر ≤ UNIFIED_MAX_AGE_BARS_1H (بالوحدات الفعلية).
      2. الزخم المؤيد: p_current تحرك في اتجاه الإشارة
         بأكثر من UNIFIED_MOMENTUM_KAPPA × σ_bar.
      3. الإشارة حيّة: score[current_fi] ≥ UNIFIED_FRESH_SCORE_FRAC
         × score[signal_fi].

    Returns
    -------
    (ok, reason, p_current)
    """
    if not getattr(cfg, 'UNIFIED_ENTRY_ENABLED', True):
        return False, "unified_disabled", 0.0

    try:
        age_bars = current_ci - int(sig.close_idx)
        if age_bars <= 0:
            return False, "not_yet", 0.0

        max_age = effective_bars(
            int(getattr(cfg, 'UNIFIED_MAX_AGE_BARS_1H', 12))
        )
        if age_bars > max_age:
            return False, f"too_old({age_bars}>{max_age})", 0.0

        p_current = float(ad.closes[current_ci])
        p_signal = float(ad.closes[int(sig.close_idx)])
        if p_signal <= 0 or p_current <= 0:
            return False, "invalid_prices", 0.0

        # ── σ_bar الحالي ──
        try:
            sigma_bar = float(ad.E_therm[current_fi]) \
                if 0 <= current_fi < len(ad.E_therm) else 0.01
            if not np.isfinite(sigma_bar) or sigma_bar <= 1e-6:
                sigma_bar = 0.01
        except Exception:
            sigma_bar = 0.01

        # ── شرط الزخم ──
        kappa = float(getattr(cfg, 'UNIFIED_MOMENTUM_KAPPA', 0.5))
        threshold = kappa * sigma_bar * p_signal

        if sig.action == "BUY":
            momentum_ok = (p_current - p_signal) > threshold
            move = p_current - p_signal
        else:
            momentum_ok = (p_signal - p_current) > threshold
            move = p_signal - p_current

        if not momentum_ok:
            return False, (f"no_momentum(move={move:.6f}<"
                           f"thr={threshold:.6f})"), 0.0

        # ── شرط حداثة الإشارة ──
        if getattr(cfg, 'UNIFIED_REQUIRE_FRESH_SIGNAL', True):
            try:
                score_now = float(ad.score[current_fi]) \
                    if 0 <= current_fi < len(ad.score) else 0.0
                score_orig = float(sig.score)
                fresh_frac = float(getattr(cfg,
                    'UNIFIED_FRESH_SCORE_FRAC', 0.85))
                if score_orig > 0 and \
                        score_now < score_orig * fresh_frac:
                    return False, (f"stale_score({score_now:.2f}<"
                                   f"{score_orig*fresh_frac:.2f})"), 0.0
            except Exception:
                pass

        return True, "OK", p_current
    except Exception as e:
        return False, f"error:{e}", 0.0

def compute_dynamic_leverage(capital, cfg, symbol=None):
    """
    ③ الرافعة الديناميكية تتناقص مع نمو رأس المال.

    [ccxt 4.x FIX] When `symbol` is given, snaps to that symbol's
    actual valid tiers (prevents -4028).
    """
    # [FIX-C6 / PARITY-PATCH v1] Keep C0 anchored to INITIAL_CAPITAL when live_capital=0
    _mode_c6 = str(getattr(cfg, 'mode', 'backtest')).lower()
    if _mode_c6 in ('live', 'testnet'):
        _fixed_c6 = float(getattr(cfg, 'LIVE_TRADING_CAPITAL', 0.0))
        if _fixed_c6 > 0:
            C0 = _fixed_c6
        elif float(getattr(cfg, 'INITIAL_CAPITAL', 0.0)) > 0:
            C0 = float(cfg.INITIAL_CAPITAL)
        else:
            C0 = max(float(capital), 1.0)
    else:
        C0 = cfg.INITIAL_CAPITAL
    lev = cfg.LEVERAGE_BASE / np.sqrt(max(capital / max(C0, 1e-9), 1.0))
    raw_lev = int(np.clip(round(lev), cfg.LEVERAGE_MIN, cfg.LEVERAGE_MAX))
    if symbol is None:
        return raw_lev
    try:
        tiers = _symbol_tiers(symbol, cfg)
        lo = int(cfg.LEVERAGE_MIN)
        hi = int(cfg.LEVERAGE_MAX)
        valid = [int(t) for t in tiers if lo <= int(t) <= hi]
        if not valid:
            return lo
        below = [t for t in valid if t <= raw_lev]
        if below:
            return int(below[-1])
        return int(valid[0])
    except Exception:
        return raw_lev

# ══════════════════════════════════════════════════════════════════════
# [MFAL] Multi-Factor Adaptive Leverage
# ══════════════════════════════════════════════════════════════════════
#
# Philosophy:
#   Leverage is not a single number derived from one formula. It is a
#   DECISION that fuses multiple independent factors:
#
#       L_final = L_core * Q * R * T * M
#
#     L_core = physical base (capital + liquidity)
#     Q      = signal quality (learned weights)
#     R      = portfolio capacity (corr, heat, dd, perf)
#     T      = time-of-day liquidity multiplier
#     M      = micro-structure (spread / depth) multiplier
#
#   Hard constraints (Liq cap, symbol max, L_min) applied LAST.
#
# Default state: DISABLED. Enable via --mfal flag.

_MFAL_ENABLED: bool = False
_MFAL_USE_MICRO: bool = True
_MFAL_USE_TIME: bool = True
_MFAL_USE_LEARNING: bool = True
_MFAL_MIN_TRADES_FOR_LEARNING: int = 200
_MFAL_RETRAIN_EVERY: int = 50

_MFAL_WEIGHTS_PATH: str = "mfal_weights.json"
_MFAL_HISTORY_PATH: str = "mfal_history.jsonl"
_MFAL_FEATURE_KEYS = [
    "score", "p_act", "accel_ratio",
    "gauge", "z_dev", "rr", "freshness",
]
_MFAL_DEFAULT_WEIGHTS = np.array(
    [0.30, 0.25, 0.15, 0.10, 0.10, 0.05, 0.05],
    dtype=np.float64,
)
_MFAL_WEIGHTS: np.ndarray = _MFAL_DEFAULT_WEIGHTS.copy()
_MFAL_BIAS: float = 0.0

_MFAL_STATS: Dict = {
    "compute_calls": 0,
    "q_min": float("inf"), "q_max": float("-inf"), "q_sum": 0.0,
    "r_min": float("inf"), "r_max": float("-inf"), "r_sum": 0.0,
    "l_core_sum": 0.0, "l_final_sum": 0.0,
    "trades_recorded": 0, "retrains": 0, "last_report_ts": 0.0,
}
_MFAL_RECENT_R: List[float] = []


def _mfal_load_weights(path=None):
    global _MFAL_WEIGHTS, _MFAL_BIAS
    p = path or _MFAL_WEIGHTS_PATH
    if not os.path.exists(p):
        log.info(f"[MFAL] No weights file at {p} -- using defaults")
        return False
    try:
        with open(p, "r") as f:
            data = json.load(f)
        w = data.get("weights", None)
        b = float(data.get("bias", 0.0))
        if w is None or len(w) != len(_MFAL_FEATURE_KEYS):
            log.warning(f"[MFAL] Invalid weights shape in {p}")
            return False
        _MFAL_WEIGHTS = np.array(w, dtype=np.float64)
        _MFAL_BIAS = b
        log.info(f"[MFAL] Loaded weights from {p}: "
                 f"norm={np.linalg.norm(_MFAL_WEIGHTS):.4f}")
        return True
    except Exception as e:
        log.warning(f"[MFAL] Load failed: {e}")
        return False


def _mfal_save_weights(path=None):
    p = path or _MFAL_WEIGHTS_PATH
    try:
        payload = {
            "weights": _MFAL_WEIGHTS.tolist(),
            "bias": float(_MFAL_BIAS),
            "features": list(_MFAL_FEATURE_KEYS),
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "n_trades_at_save": int(_MFAL_STATS.get("trades_recorded", 0)),
        }
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, p)
    except Exception as e:
        log.warning(f"[MFAL] Save failed: {e}")


def _mfal_signal_features(score, p_act, accel_ratio, gauge, z_dev, rr):
    """7-dim feature vector from signal-time data. Bounded to [-1, 1]."""
    try:
        x = np.array([
            float(score) / 8.0,
            float(p_act),
            float(np.tanh(accel_ratio / 3.0)),
            float(np.tanh(gauge * 10.0)),
            float(np.tanh(abs(z_dev) / 2.0)),
            float(np.tanh(rr / 3.0)),
            1.0,
        ], dtype=np.float64)
        if not np.all(np.isfinite(x)):
            return None
        return x
    except Exception:
        return None


def _mfal_quality(x):
    """Q = 0.4 + 1.4 * sigmoid(w.x), range [0.40, 1.80]."""
    if x is None:
        return 1.0
    try:
        z = float(np.dot(_MFAL_WEIGHTS, x)) + _MFAL_BIAS
        s = 1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0)))
        q = 0.4 + 1.4 * s
        return float(np.clip(q, 0.40, 1.80))
    except Exception:
        return 1.0


def _mfal_time_factor(now_ts=None):
    """Hour-of-day liquidity multiplier (0.75 -> 1.15)."""
    try:
        if now_ts is None:
            now_ts = time.time()
        h = datetime.fromtimestamp(now_ts, timezone.utc).hour
        table = {
            0: 0.85, 1: 0.80, 2: 0.75, 3: 0.75,
            4: 0.80, 5: 0.85, 6: 0.90, 7: 0.95,
            8: 1.00, 9: 1.05, 10: 1.05, 11: 1.00,
            12: 1.05, 13: 1.10, 14: 1.15, 15: 1.15,
            16: 1.10, 17: 1.05, 18: 1.00, 19: 0.95,
            20: 0.90, 21: 0.90, 22: 0.85, 23: 0.85,
        }
        return float(table.get(h, 1.0))
    except Exception:
        return 1.0


def _mfal_micro_factor(exchange, sym):
    """Spread / depth multiplier from live book. Range [0.42, 1.32]."""
    if not _MFAL_USE_MICRO or exchange is None:
        return 1.0
    try:
        ob = exchange.fetch_order_book(sym, limit=5)
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        if not bids or not asks:
            return 1.0
        bb = float(bids[0][0]); ba = float(asks[0][0])
        if bb <= 0 or ba <= 0 or ba < bb:
            return 1.0
        mid = (bb + ba) / 2.0
        spread_bps = (ba - bb) / mid * 1e4
        depth_bid = sum(float(x[1]) for x in bids[:5]) * bb
        depth_ask = sum(float(x[1]) for x in asks[:5]) * ba
        depth_usd = (depth_bid + depth_ask) / 2.0
        f_spread = float(np.clip(
            (3.0 / max(spread_bps, 0.1)) ** 0.5, 0.60, 1.20))
        f_depth = float(np.clip(
            (depth_usd / 1.0e5) ** 0.30, 0.70, 1.10))
        return float(np.clip(f_spread * f_depth, 0.42, 1.32))
    except Exception as e:
        log.debug(f"[MFAL] micro_factor failed for {sym}: {e}")
        return 1.0


def _mfal_portfolio_factor(sym, open_pos_live, capital,
                             peak_capital, corr_cache):
    """R = R_corr * R_heat * R_dd * R_perf, clipped to [0.30, 1.30]."""
    try:
        if open_pos_live and corr_cache:
            rho_max = 0.0
            for other in open_pos_live.keys():
                rho = abs(float(corr_cache.get((sym, other), 0.0)))
                if rho > rho_max:
                    rho_max = rho
            R_corr = 1.0 - 0.5 * rho_max
        else:
            R_corr = 1.0

        heat_max = float(getattr(CFG, "PORTFOLIO_HEAT_MAX", 0.10))
        heat_used = 0.0
        for p in open_pos_live.values():
            try:
                if isinstance(p, dict):
                    heat_used += float(p.get("dyn_risk", 0.0) or 0.0)
                else:
                    try:
                        heat_used += float(p.signal.dynamic_risk)
                    except Exception:
                        heat_used += float(
                            getattr(p, "dynamic_risk", 0.0) or 0.0)
            except Exception:
                pass
        R_heat = (1.0 - 0.4 * min(1.0, heat_used / heat_max)
                  if heat_max > 1e-9 else 1.0)

        dd = (max(0.0, (peak_capital - capital) / peak_capital)
              if peak_capital > 1e-9 else 0.0)
        R_dd = float(np.exp(-3.0 * dd))

        if len(_MFAL_RECENT_R) >= 10:
            r = np.array(_MFAL_RECENT_R[-50:], dtype=np.float64)
            mu = float(np.mean(r))
            sd = float(np.std(r, ddof=1)) if len(r) > 1 else 0.0
            sharpe = (mu / sd * np.sqrt(len(r))) if sd > 1e-9 else 0.0
            R_perf = float(np.clip(0.9 + 0.1 * sharpe, 0.70, 1.20))
        else:
            R_perf = 1.0

        R = R_corr * R_heat * R_dd * R_perf
        return float(np.clip(R, 0.30, 1.30))
    except Exception as e:
        log.debug(f"[MFAL] portfolio_factor failed: {e}")
        return 1.0


def compute_adaptive_leverage(symbol, sig, open_pos_live, capital,
                                peak_capital, corr_cache, exchange,
                                cfg):
    """
    [MFAL] Adaptive leverage:
        L = clamp(L_core * Q * R * T * M, L_min, min(L_liq, L_sym))
    Falls back to compute_dynamic_leverage when MFAL is disabled.
    """
    L_core = int(compute_dynamic_leverage(capital, cfg, symbol=symbol))

    if not _MFAL_ENABLED:
        return L_core

    x = getattr(sig, "mfal_x", None) if sig is not None else None
    Q = _mfal_quality(x)
    R = _mfal_portfolio_factor(
        sym=symbol,
        open_pos_live=open_pos_live or {},
        capital=capital,
        peak_capital=peak_capital,
        corr_cache=corr_cache or {},
    )
    T = _mfal_time_factor() if _MFAL_USE_TIME else 1.0
    M = _mfal_micro_factor(exchange, symbol) if _MFAL_USE_MICRO else 1.0

    L_scored = L_core * Q * R * T * M

    try:
        _mmr = _get_mmr_for_symbol(exchange, symbol) if exchange else 0.02
        _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(cfg, "SL_WIDEN_MULT", 1.0))
        L_liq = int(compute_max_leverage_by_liq(
            sl_frac_max=_sl_frac_max,
            mmr=_mmr,
            safety_mult=float(getattr(cfg, "LIQ_SAFETY_MULT", 1.5)),
            symbol=symbol,
        ))
    except Exception:
        L_liq = int(cfg.LEVERAGE_MAX)

    try:
        L_sym = int(max(_symbol_tiers(symbol, cfg)))
    except Exception:
        L_sym = int(cfg.LEVERAGE_MAX)

    L_min = int(cfg.LEVERAGE_MIN)
    L_final = int(np.floor(L_scored))
    L_final = max(L_min, min(L_final, L_liq, L_sym))

    try:
        tiers = _symbol_tiers(symbol, cfg)
        valid = [int(t) for t in tiers if L_min <= int(t) <= L_final]
        L_final = int(valid[-1]) if valid else L_min
    except Exception:
        pass

    _MFAL_STATS["compute_calls"] += 1
    _MFAL_STATS["q_min"] = min(_MFAL_STATS["q_min"], Q)
    _MFAL_STATS["q_max"] = max(_MFAL_STATS["q_max"], Q)
    _MFAL_STATS["q_sum"] += Q
    _MFAL_STATS["r_min"] = min(_MFAL_STATS["r_min"], R)
    _MFAL_STATS["r_max"] = max(_MFAL_STATS["r_max"], R)
    _MFAL_STATS["r_sum"] += R
    _MFAL_STATS["l_core_sum"] += L_core
    _MFAL_STATS["l_final_sum"] += L_final

    if Q < 0.7 or Q > 1.4 or R < 0.7:
        log.info(
            f"[MFAL] {symbol} L={L_final}x "
            f"(core={L_core}, Q={Q:.2f}, R={R:.2f}, "
            f"T={T:.2f}, M={M:.2f})"
        )

    return int(L_final)


def _mfal_record_trade(sig, outcome_R, success):
    """Records a trade outcome. Accepts Signal object OR dict."""
    try:
        x = None
        if sig is not None:
            if isinstance(sig, dict):
                _x_raw = sig.get("_mfal_x") or sig.get("mfal_x")
                if _x_raw is not None:
                    try:
                        x = np.asarray(_x_raw, dtype=np.float64)
                    except Exception:
                        x = None
            else:
                x = getattr(sig, "mfal_x", None)
        if x is None:
            return
        record = {
            "ts": time.time(),
            "symbol": str(
                sig.get("_sym") if isinstance(sig, dict)
                else getattr(sig, "symbol", "?")),
            "x": np.asarray(x).tolist(),
            "outcome_R": float(outcome_R),
            "success": bool(success),
        }
        try:
            with open(_MFAL_HISTORY_PATH, "a") as f:
                f.write(json.dumps(record) + "\n")
        except Exception:
            pass

        _MFAL_RECENT_R.append(float(outcome_R))
        if len(_MFAL_RECENT_R) > 200:
            _MFAL_RECENT_R[:] = _MFAL_RECENT_R[-100:]

        _MFAL_STATS["trades_recorded"] += 1

        if (_MFAL_USE_LEARNING
                and _MFAL_STATS["trades_recorded"] >= _MFAL_MIN_TRADES_FOR_LEARNING
                and _MFAL_STATS["trades_recorded"] % _MFAL_RETRAIN_EVERY == 0):
            _mfal_retrain()
    except Exception as e:
        log.debug(f"[MFAL] record_trade failed: {e}")


def _mfal_retrain():
    global _MFAL_WEIGHTS, _MFAL_BIAS
    if not os.path.exists(_MFAL_HISTORY_PATH):
        return
    try:
        X, y = [], []
        with open(_MFAL_HISTORY_PATH) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                x = r.get("x")
                if not isinstance(x, list):
                    continue
                if len(x) != len(_MFAL_FEATURE_KEYS):
                    continue
                X.append(x)
                y.append(1.0 if r.get("success") else 0.0)
        if len(X) < _MFAL_MIN_TRADES_FOR_LEARNING:
            return
        Xa = np.array(X, dtype=np.float64)
        ya = np.array(y, dtype=np.float64)
        if ya.sum() < 20 or (1.0 - ya).sum() < 20:
            return
        from scipy.optimize import minimize as _scipy_min

        def _loss(params):
            w = params[:-1]; b = params[-1]
            z = Xa @ w + b
            p = np.where(z >= 0, 1.0 / (1.0 + np.exp(-z)),
                         np.exp(z) / (1.0 + np.exp(z)))
            eps = 1e-9
            p = np.clip(p, eps, 1.0 - eps)
            nll = -np.mean(ya * np.log(p) + (1 - ya) * np.log(1 - p))
            reg = 0.1 * float(np.sum(w * w))
            return float(nll + reg)

        x0 = np.concatenate([_MFAL_WEIGHTS, [_MFAL_BIAS]])
        res = _scipy_min(_loss, x0, method="L-BFGS-B",
                          options={"maxiter": 100})

        _MFAL_WEIGHTS = 0.8 * _MFAL_WEIGHTS + 0.2 * res.x[:-1]
        _MFAL_BIAS = 0.8 * _MFAL_BIAS + 0.2 * float(res.x[-1])

        _MFAL_STATS["retrains"] += 1
        _mfal_save_weights()
        log.info(
            f"[MFAL] Retrained #{_MFAL_STATS['retrains']} "
            f"(n={len(X)}, w_norm={np.linalg.norm(_MFAL_WEIGHTS):.4f})"
        )
    except Exception as e:
        log.warning(f"[MFAL] retrain failed: {e}")


def _mfal_log_stats():
    if not _MFAL_ENABLED:
        return
    now = time.time()
    if now - _MFAL_STATS.get("last_report_ts", 0.0) < 300:
        return
    _MFAL_STATS["last_report_ts"] = now
    n = max(_MFAL_STATS["compute_calls"], 1)
    log.info(
        f"[MFAL] calls={n}, "
        f"Q=[{_MFAL_STATS['q_min']:.2f},{_MFAL_STATS['q_max']:.2f}] "
        f"mu={_MFAL_STATS['q_sum']/n:.2f}, "
        f"R=[{_MFAL_STATS['r_min']:.2f},{_MFAL_STATS['r_max']:.2f}] "
        f"mu={_MFAL_STATS['r_sum']/n:.2f}, "
        f"L_core_avg={_MFAL_STATS['l_core_sum']/n:.2f}, "
        f"L_final_avg={_MFAL_STATS['l_final_sum']/n:.2f}, "
        f"trades={_MFAL_STATS['trades_recorded']}, "
        f"retrains={_MFAL_STATS['retrains']}"
    )


# ══════════════════════════════════════════════════════════════════════
# [/MFAL]
# ══════════════════════════════════════════════════════════════════════


# ════════════════════════════════════════════════════════════════
# § 12.9  Support/Resistance Detection
# ════════════════════════════════════════════════════════════════

def _find_swing_levels(ad, current_ci: int, lookback: int):
    """
    Find candidate support/resistance levels as (price, idx) pairs.

    A swing low at bar j requires:
        lows[j] < lows[j-1]  AND  lows[j] < lows[j+1]
    """
    supports = []
    resistances = []
    try:
        n = len(ad.lows)
        if current_ci < lookback + 2:
            return supports, resistances
        start = current_ci - lookback
        end = current_ci - 1

        for j in range(start + 1, end):
            l_prev = float(ad.lows[j - 1])
            l_curr = float(ad.lows[j])
            l_next = float(ad.lows[j + 1])
            if l_curr < l_prev and l_curr < l_next:
                supports.append((l_curr, j))

            h_prev = float(ad.highs[j - 1])
            h_curr = float(ad.highs[j])
            h_next = float(ad.highs[j + 1])
            if h_curr > h_prev and h_curr > h_next:
                resistances.append((h_curr, j))
    except Exception as e:
        log.debug(f"[SR] swing detection failed {ad.symbol}: {e}")
    return supports, resistances


def _cluster_levels(levels_with_idx, tolerance: float):
    """
    Cluster (price, idx) pairs into a single level per cluster.
    Preserves last_touch_idx = max index among cluster members.
    """
    if not levels_with_idx:
        return []
    # Sort by price descending
    sorted_levels = sorted(levels_with_idx, key=lambda x: -x[0])
    clusters = []
    for price, idx in sorted_levels:
        placed = False
        for c in clusters:
            if abs(price - c['price']) / max(c['price'], 1e-12) < tolerance:
                cnt = c['touch_count']
                c['price'] = (c['price'] * cnt + price) / (cnt + 1)
                c['touch_count'] = cnt + 1
                if idx > c['last_touch_idx']:
                    c['last_touch_idx'] = idx
                placed = True
                break
        if not placed:
            clusters.append({
                'price': price,
                'touch_count': 1,
                'last_touch_idx': idx,
            })
    return clusters


def _compute_level_strength(ad, current_ci: int, cluster: Dict) -> float:
    """
    Combined strength = touches × time_decay × volume_factor.

    time_decay uses bars since LAST touch (not window start):
        time_factor = exp(-Δt / τ_decay)
    """
    try:
        tau = float(getattr(CFG, 'SR_DECAY_TAU', 50.0))
        lookback = int(getattr(CFG, 'SR_LOOKBACK', 100))
        level_price = float(cluster['price'])
        last_idx = int(cluster.get('last_touch_idx', current_ci - lookback))

        delta_t = max(1, current_ci - last_idx)
        time_factor = float(np.exp(-delta_t / tau))

        # Volume factor: mean volume near level / mean volume overall
        tol = float(getattr(CFG, 'SR_TOUCH_TOLERANCE', 0.0025))
        start = max(0, current_ci - lookback)
        vol_at = []
        for j in range(start, current_ci):
            try:
                lj = float(ad.lows[j])
                hj = float(ad.highs[j])
                if (abs(lj - level_price) / max(level_price, 1e-12) < tol
                        or abs(hj - level_price) / max(level_price, 1e-12) < tol):
                    vol_at.append(float(ad.volumes[j]))
            except Exception:
                continue
        if not vol_at:
            return 0.0
        vol_mean_all = float(np.mean(ad.volumes[start:current_ci])) + 1e-12
        vol_factor = float(np.mean(vol_at)) / vol_mean_all

        strength = float(cluster['touch_count']) * time_factor * vol_factor
        return strength
    except Exception as e:
        log.debug(f"[SR] strength compute failed: {e}")
        return 0.0


_SR_REJECT_LOG: Dict[str, int] = defaultdict(int)


def _sr_filter_check(sig, ad, current_ci: int) -> Tuple[bool, str]:
    """
    Reject signal if its SL is not protected by a strong S/R level.
    Logs aggregate rejection reasons for diagnostics.
    """
    if not getattr(CFG, 'SR_FILTER_ENABLED', False):
        return True, "OK"

    try:
        lookback = int(getattr(CFG, 'SR_LOOKBACK', 100))
        min_touches = int(getattr(CFG, 'SR_MIN_TOUCHES', 3))
        tol = float(getattr(CFG, 'SR_TOUCH_TOLERANCE', 0.0025))
        str_thr = float(getattr(CFG, 'SR_STRENGTH_THRESHOLD', 1.5))
        sl_prox = float(getattr(CFG, 'SR_SL_PROXIMITY', 0.004))

        supports, resistances = _find_swing_levels(ad, current_ci, lookback)
        candidates = supports if sig.action == "BUY" else resistances

        if not candidates:
            _SR_REJECT_LOG['no_swings'] += 1
            return False, "no_swing_levels"

        clusters = _cluster_levels(candidates, tol)
        if not clusters:
            _SR_REJECT_LOG['no_clusters'] += 1
            return False, "no_clusters"

        sl_price = float(sig.sl)
        entry_price = float(sig.price)
        best_strength = 0.0
        best_level = 0.0
        best_dist = 999.0

        _min_gap = float(getattr(CFG, 'SR_MIN_GAP_FRAC', 0.001))

        for c in clusters:
            if c['touch_count'] < min_touches:
                continue

            level = float(c['price'])

            # ── [REVERSED] The level must sit BETWEEN entry and SL ──
            if sig.action == "BUY":
                # support between SL and entry
                if not (sl_price < level < entry_price):
                    continue
                gap_frac = (level - sl_price) / max(abs(sl_price), 1e-12)
            else:
                # resistance between entry and SL
                if not (entry_price < level < sl_price):
                    continue
                gap_frac = (sl_price - level) / max(abs(sl_price), 1e-12)

            # gap bounds: neither attached nor too far
            if gap_frac < _min_gap:
                continue
            if gap_frac > sl_prox:
                continue

            strength = _compute_level_strength(ad, current_ci, c)
            if strength > best_strength:
                best_strength = strength
                best_level = level
                best_dist = gap_frac

        if best_strength < str_thr:
            _SR_REJECT_LOG['weak_strength'] += 1
            if _SR_REJECT_LOG['weak_strength'] <= 20:
                log.debug(
                    f"[SR] {sig.symbol} {sig.action} no protection: "
                    f"strength={best_strength:.2f} < {str_thr:.2f} "
                    f"(level={best_level:.6f}, gap={best_dist*100:.2f}%)"
                )
            return False, f"unprotected_SL(strength={best_strength:.2f})"
        return True, (f"OK(level={best_level:.6f}, "
                      f"strength={best_strength:.2f}, "
                      f"gap={best_dist*100:.2f}%)")
    except Exception as e:
        log.warning(f"[SR] check failed {sig.symbol}: {e}")
        return True, "SR_error"  # fail open


# ════════════════════════════════════════════════════════════════
# [SMART ENTRY] — ATR base + regime + structure
# ════════════════════════════════════════════════════════════════

def _regime_entry_mult(regime: str) -> float:
    """Entry dip multiplier by regime."""
    if regime == "explosive":
        return float(getattr(CFG, 'ENTRY_REGIME_EXPLOSIVE_MULT', 1.30))
    if regime == "ranging":
        return float(getattr(CFG, 'ENTRY_REGIME_RANGING_MULT', 0.60))
    return float(getattr(CFG, 'ENTRY_REGIME_TRENDING_MULT', 1.00))


def _find_nearest_swing(ad, ci: int, lookback: int, kind: str):
    """
    Most recent swing low (kind='low') or swing high (kind='high')
    within [ci - lookback, ci - 1]. Returns price or None.
    """
    try:
        end = ci - 1
        start = max(1, ci - lookback)
        if end - start < 3 or ad is None:
            return None
        if kind == "low":
            arr = ad.lows
            for j in range(end - 1, start, -1):
                if arr[j] < arr[j-1] and arr[j] < arr[j+1]:
                    return float(arr[j])
        else:
            arr = ad.highs
            for j in range(end - 1, start, -1):
                if arr[j] > arr[j-1] and arr[j] > arr[j+1]:
                    return float(arr[j])
    except Exception:
        return None
    return None


def _compute_entry_dip(ad, fi: int, ci: int, action: str,
                       close_price: float) -> float:
    """
    Four-layer entry dip (price units, positive).

      Layer 1: base_dip = ENTRY_ATR_MULT × ATR_current
      Layer 2: × regime_multiplier (ranging / trending / explosive)
      Layer 3: structure anchor — snap to nearest swing within a
               reasonable band; otherwise keep ATR dip.
      Layer 4: applied later at repricing time (time decay) — NOT here.

    All layers guarded by ENTRY_* flags. Returns 0.0 on any failure,
    which the caller interprets as "use a tiny fallback dip".
    """
    try:
        if ad is None or ci < 0 or ci >= len(ad.closes):
            return 0.0
        atr_now = float(ad.atr14[ci]) if ci < len(ad.atr14) else 0.0
        if atr_now <= 0 or not np.isfinite(atr_now):
            return 0.0

        # ── Layer 1: ATR base ──
        dip = float(getattr(CFG, 'ENTRY_ATR_MULT', 0.40)) * atr_now

        # ── Layer 2: regime ──
        if getattr(CFG, 'ENTRY_REGIME_SCALE', True) and fi >= 0:
            lookback = int(getattr(CFG, 'ENTRY_REGIME_LOOKBACK', 100))
            regime = _classify_regime_local(ad, fi, lookback)
            dip *= _regime_entry_mult(regime)

        # ── Layer 3: structure anchor ──
        if getattr(CFG, 'ENTRY_STRUCTURE_ANCHOR', True):
            adv_now = float(ad.adv_usd[ci]) if ci < len(ad.adv_usd) else 0.0
            if adv_now >= float(getattr(CFG, 'ENTRY_STRUCTURE_MIN_ADV_USD',
                                         1e8)):
                lookback = int(getattr(CFG, 'ENTRY_REGIME_LOOKBACK', 100))
                lo_mult = float(getattr(CFG,
                    'ENTRY_STRUCTURE_RANGE_MULT_LO', 0.30))
                hi_mult = float(getattr(CFG,
                    'ENTRY_STRUCTURE_RANGE_MULT_HI', 2.00))
                lo_b, hi_b = dip * lo_mult, dip * hi_mult

                if action == "BUY":
                    lvl = _find_nearest_swing(ad, ci, lookback, "low")
                    if lvl is not None and lvl < close_price:
                        dist = close_price - lvl
                        if lo_b <= dist <= hi_b:
                            buf = atr_now * float(getattr(CFG,
                                'ENTRY_STRUCTURE_BUFFER_MULT', 0.10))
                            dip = max(dist - buf, lo_b)
                else:
                    lvl = _find_nearest_swing(ad, ci, lookback, "high")
                    if lvl is not None and lvl > close_price:
                        dist = lvl - close_price
                        if lo_b <= dist <= hi_b:
                            buf = atr_now * float(getattr(CFG,
                                'ENTRY_STRUCTURE_BUFFER_MULT', 0.10))
                            dip = max(dist - buf, lo_b)

        # ── Clamp ──
        min_d = float(getattr(CFG, 'ENTRY_MIN_DIP_MULT', 0.15)) * atr_now
        max_d = float(getattr(CFG, 'ENTRY_MAX_DIP_MULT', 1.00)) * atr_now
        dip = float(np.clip(dip, min_d, max_d))
        return float(dip)
    except Exception:
        return 0.0

# ════════════════════════════════════════════════════════════════
# § TRADE FILTER — Pre-entry multi-signal rejection
# ════════════════════════════════════════════════════════════════

_FILTER_STATS: Dict = {
    'total_signals': 0,
    'kept': 0,
    'rejected': 0,
    'vote_counts': defaultdict(int),   # كم مرة رُفض بسبب كل مزيج
    'vote_singles': defaultdict(int),  # عدد الأصوات لكل صوت منفرد
}


def _filter_reset_stats() -> None:
    """Reset filter statistics (called at start of each run)."""
    _FILTER_STATS['total_signals'] = 0
    _FILTER_STATS['kept'] = 0
    _FILTER_STATS['rejected'] = 0
    _FILTER_STATS['vote_counts'].clear()
    _FILTER_STATS['vote_singles'].clear()


def _trade_filter_check(sig, ad, fi, ci) -> Tuple[bool, str]:
    """
    فحص فلتر الدخول. يعيد (reject, reason).

    المنطق:
      - يحسب "أصوات الرفض" من إشارات مستقلة.
      - يرفض الإشارة إذا كان عدد الأصوات >= FILTER_MIN_VOTES.

    الأصوات:
      1. action_bias  : action == 'BUY' (معطّل افتراضياً)
      2. ema_slope    : ميل EMA200 ضد الإشارة
      3. high_atr     : atr_frac > FILTER_ATR_FRAC_MAX
      4. friction     : friction_drag/sl_dist > FILTER_FRICTION_DRAG_MAX
    """
    if not getattr(CFG, 'FILTER_ENABLED', False):
        return False, ""

    try:
        votes = []
        action = getattr(sig, 'action', '?')
        price = float(getattr(sig, 'price', 0.0))
        sl = float(getattr(sig, 'sl', 0.0))
        atr = float(getattr(sig, 'atr', 0.0))

        if price <= 0:
            return False, ""

        # ── Vote 1: action_bias (BUY) — معطّل افتراضياً ──
        if getattr(CFG, 'FILTER_USE_ACTION_BIAS', False):
            if action == 'BUY':
                votes.append('action_bias')

        # ── Vote 2: EMA slope ضد الإشارة ──
        if getattr(CFG, 'FILTER_USE_EMA_SLOPE', True):
            try:
                if (ad is not None
                        and 0 <= ci < len(ad.ema200)
                        and ci >= 50):
                    ema_now = float(ad.ema200[ci])
                    ema_prev = float(ad.ema200[ci - 50])
                    slope = (ema_now - ema_prev) / 50.0
                    if ((action == 'BUY' and slope < 0) or
                            (action == 'SELL' and slope > 0)):
                        votes.append('ema_slope')
            except Exception:
                pass

        # ── Vote 3: تقلب مرتفع ──
        if getattr(CFG, 'FILTER_USE_HIGH_ATR', True):
            try:
                atr_frac = atr / max(price, 1e-12)
                _thr = float(getattr(CFG, 'FILTER_ATR_FRAC_MAX', 0.024))
                if atr_frac > _thr:
                    votes.append('high_atr')
            except Exception:
                pass

        # ── Vote 4: friction_drag / sl_dist مرتفع ──
        if getattr(CFG, 'FILTER_USE_FRICTION_DRAG', True):
            try:
                sl_dist = abs(price - sl)
                if sl_dist > 1e-12:
                    sigma_frac = float(ad.E_therm[fi]) \
                        if (ad is not None
                            and 0 <= fi < len(ad.E_therm)) else 0.01
                    if not np.isfinite(sigma_frac) or sigma_frac <= 1e-6:
                        sigma_frac = 0.01
                    sigma_price = sigma_frac * price
                    fd_kappa = float(getattr(CFG, 'FRICTION_DIP_KAPPA', 4.0))
                    friction_drag = fd_kappa * sigma_price
                    ratio = friction_drag / sl_dist
                    _thr = float(getattr(CFG, 'FILTER_FRICTION_DRAG_MAX', 2.5))
                    if ratio > _thr:
                        votes.append('friction_drag')
            except Exception:
                pass

        # ── القرار ──
        _min_votes = int(getattr(CFG, 'FILTER_MIN_VOTES', 2))
        if len(votes) >= _min_votes:
            reason = '|'.join(votes)
            # إحصاءات
            _FILTER_STATS['vote_counts'][reason] += 1
            for v in votes:
                _FILTER_STATS['vote_singles'][v] += 1
            if getattr(CFG, 'FILTER_LOG_REJECTIONS', False):
                log.debug(f"[Filter] {sig.symbol} {action} rejected: {reason}")
            return True, reason

        return False, ""
    except Exception as e:
        # fail-open: خطأ في الفلتر لا يمنع الصفقة
        log.debug(f"[Filter] exception (fail-open): {e}")
        return False, "filter_error"


# ═══════════════════════════════════════════════════════════════
# [ANALYTICS v1] — Comprehensive output system
# ═══════════════════════════════════════════════════════════════

_ANALYTICS: Dict = {
    'enabled': False,
    'run_id': '',
    'output_dir': '',
    'config_snapshot': None,
    'started_at': None,
    'started_at_iso': '',
    'buffers': {},
    'n_signals_logged': 0,
    'n_events_logged': 0,
    'n_trades_logged': 0,
    'portfolio_snapshots': [],
    'market_snapshots': [],
    'last_context_ts': 0.0,
    'trade_counter': 0,
    'trade_id_map': {},
    'symbol_states': {},
}

_ANALYTICS_OPTIONAL_DEPS: Dict = {}


def _analytics_check_deps() -> Dict:
    """Return dict of {plotly: bool, pyarrow: bool, ...}."""
    if _ANALYTICS_OPTIONAL_DEPS:
        return _ANALYTICS_OPTIONAL_DEPS
    deps = {'plotly': False, 'pyarrow': False}
    try:
        import plotly  # noqa: F401
        deps['plotly'] = True
    except Exception:
        pass
    try:
        import pyarrow  # noqa: F401
        deps['pyarrow'] = True
    except Exception:
        pass
    _ANALYTICS_OPTIONAL_DEPS.update(deps)
    return _ANALYTICS_OPTIONAL_DEPS


def _analytics_init(mode: str, cfg=None) -> None:
    """Initialize analytics system at start of a run."""
    if cfg is None:
        cfg = CFG
    if not getattr(cfg, 'ANALYTICS_ENABLED', False):
        _ANALYTICS['enabled'] = False
        return
    
    try:
        _ANALYTICS['enabled'] = True
        _ANALYTICS['started_at'] = time.time()
        _ANALYTICS['started_at_iso'] = datetime.now(timezone.utc).isoformat()
        
        # Run ID: timestamp + short hash
        _ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        _rand = str(os.getpid())[-3:]
        _ANALYTICS['run_id'] = f"{mode}_{_ts}_{_rand}"
        
        # Output directory
        base_dir = str(getattr(cfg, 'ANALYTICS_OUTPUT_DIR', 'analytics'))
        run_dir = os.path.join(base_dir, _ANALYTICS['run_id'])
        os.makedirs(run_dir, exist_ok=True)
        _ANALYTICS['output_dir'] = run_dir
        
        # Config snapshot (deep copy of relevant fields)
        try:
            _ANALYTICS['config_snapshot'] = {
                k: (v.tolist() if isinstance(v, np.ndarray) else v)
                for k, v in cfg.__dict__.items()
                if not k.startswith('_')
            }
        except Exception:
            _ANALYTICS['config_snapshot'] = {}
        
        # Buffers
        for key in ('signals', 'events'):
            _ANALYTICS['buffers'][key] = []
        
        # Dependency check
        deps = _analytics_check_deps()
        if not deps['plotly']:
            log.info("[Analytics] plotly not installed — HTML report will be limited")
        if not deps['pyarrow']:
            log.info("[Analytics] pyarrow not installed — parquet → CSV fallback")
        
        log.info(f"[Analytics] Initialized — run_id={_ANALYTICS['run_id']}")
        log.info(f"[Analytics] Output: {run_dir}")
    except Exception as e:
        log.warning(f"[Analytics] init failed: {e}")
        _ANALYTICS['enabled'] = False


def _analytics_path(name: str, ext: str) -> str:
    """Build a file path inside run directory."""
    d = _ANALYTICS.get('output_dir') or '.'
    return os.path.join(d, f"{name}.{ext}")


def _analytics_append_buffer(key: str, record: Dict) -> None:
    """Append record to in-memory buffer, flush if full."""
    if not _ANALYTICS.get('enabled'):
        return
    buf = _ANALYTICS['buffers'].get(key)
    if buf is None:
        _ANALYTICS['buffers'][key] = [record]
        return
    buf.append(record)
    if len(buf) >= int(getattr(CFG, 'ANALYTICS_BUFFER_FLUSH_SIZE', 500)):
        _analytics_flush(key)


def _analytics_flush(key: str) -> None:
    """Flush a buffer to its file (atomic append)."""
    if not _ANALYTICS.get('enabled'):
        return
    buf = _ANALYTICS['buffers'].get(key, [])
    if not buf:
        return
    try:
        if key == 'signals':
            path = _analytics_path('signals_candidates', 'jsonl')
        elif key == 'events':
            path = _analytics_path('position_events', 'jsonl')
        else:
            path = _analytics_path(key, 'jsonl')
        
        with open(path, 'a', encoding='utf-8') as f:
            for rec in buf:
                try:
                    f.write(json.dumps(rec, default=str) + "\n")
                except Exception:
                    pass
        _ANALYTICS['buffers'][key] = []
    except Exception as e:
        log.debug(f"[Analytics] flush {key} failed: {e}")


def _analytics_write_manifest(mode: str, cfg, extra: Optional[Dict] = None) -> None:
    """Write run manifest for reproducibility."""
    if not _ANALYTICS.get('enabled'):
        return
    try:
        # File fingerprint
        import hashlib
        try:
            with open(__file__, 'rb') as f:
                _code_hash = hashlib.md5(f.read()).hexdigest()[:16]
        except Exception:
            _code_hash = "unknown"
        
        import platform
        manifest = {
            'run_id': _ANALYTICS['run_id'],
            'mode': mode,
            'started_at': _ANALYTICS['started_at_iso'],
            'python_version': platform.python_version(),
            'platform': platform.platform(),
            'pid': os.getpid(),
            'cwd': os.getcwd(),
            'file_path': os.path.abspath(__file__),
            'code_hash_md5': _code_hash,
            'config': _ANALYTICS.get('config_snapshot') or {},
            'dependencies': _analytics_check_deps(),
        }
        if extra:
            manifest.update(extra)
        
        path = _analytics_path('run_manifest', 'json')
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, default=str, indent=2)
        os.replace(tmp, path)
        log.info(f"[Analytics] Manifest written: {path}")
    except Exception as e:
        log.warning(f"[Analytics] manifest write failed: {e}")


def _analytics_new_trade_id(symbol: str, entry_ts_iso: str = '') -> str:
    """Generate a unique trade ID."""
    _ANALYTICS['trade_counter'] += 1
    n = _ANALYTICS['trade_counter']
    safe_sym = symbol.replace('/', '_').replace(':', '_')
    ts_part = (entry_ts_iso or _ANALYTICS['started_at_iso'])[:16].replace(':', '').replace('-', '').replace(' ', '_')
    tid = f"{safe_sym}_{ts_part}_{n:06d}"
    _ANALYTICS['trade_id_map'][tid] = {'symbol': symbol, 'created_at': time.time()}
    return tid


def _analytics_log_signal_candidate(sym: str, fi: int, ci: int, price: float,
                                     ad, extra: Optional[Dict] = None) -> Dict:
    """
    Log a signal candidate BEFORE filters.
    Returns a context dict for tracking through the filter chain.
    """
    if not _ANALYTICS.get('enabled'):
        return {}
    try:
        ctx = {
            'ts': time.time(),
            'iso': datetime.now(timezone.utc).isoformat(),
            'symbol': sym,
            'fi': int(fi),
            'ci': int(ci),
            'price': float(price),
        }
        # Snapshot of feature values
        if ad is not None:
            try:
                _feat_names = [
                    ('score', 'score', fi), ('dF', 'dF', fi), ('dH', 'dH', fi),
                    ('gauge_force', 'gauge_force', fi), ('friction', 'friction', fi),
                    ('geodesic_accel', 'geodesic_accel', fi), ('H', 'H', fi),
                    ('T_info', 'T_info', fi), ('E_therm', 'E_therm', fi),
                    ('V', 'V', fi), ('delta_gap', 'delta_gap', fi),
                ]
                for key, attr, idx in _feat_names:
                    arr = getattr(ad, attr, None)
                    if arr is not None and 0 <= idx < len(arr):
                        val = arr[idx]
                        ctx[key] = float(val) if np.isfinite(val) else None
            except Exception:
                pass
        if extra:
            ctx.update(extra)
        ctx['verdict'] = 'pending'
        ctx['rejected_by'] = None
        return ctx
    except Exception:
        return {}


def _analytics_finalize_signal(ctx: Dict, verdict: str, reason: str = '') -> None:
    """Finalize a signal candidate with its verdict (accepted/rejected)."""
    if not _ANALYTICS.get('enabled') or not ctx:
        return
    try:
        ctx['verdict'] = verdict
        ctx['rejected_by'] = reason if verdict == 'rejected' else None
        _analytics_append_buffer('signals', ctx)
        _ANALYTICS['n_signals_logged'] += 1
    except Exception:
        pass


def _analytics_log_position_event(trade_id: str, sym: str, event_type: str,
                                    event_data: Dict) -> None:
    """Log a position management event (SL update, BEEsc, partial, etc.)."""
    if not _ANALYTICS.get('enabled'):
        return
    try:
        rec = {
            'ts': time.time(),
            'iso': datetime.now(timezone.utc).isoformat(),
            'trade_id': trade_id,
            'symbol': sym,
            'event_type': event_type,
            'data': event_data,
        }
        _analytics_append_buffer('events', rec)
        _ANALYTICS['n_events_logged'] += 1
    except Exception:
        pass


def _analytics_portfolio_snapshot(ts: float, capital: float, peak: float,
                                    n_open: int, heat: float,
                                    unrealized_pnl: float = 0.0,
                                    realized_pnl_today: float = 0.0) -> None:
    """Append a portfolio snapshot."""
    if not _ANALYTICS.get('enabled'):
        return
    try:
        dd = ((peak - capital) / peak * 100) if peak > 0 else 0.0
        _ANALYTICS['portfolio_snapshots'].append({
            'ts': float(ts),
            'iso': datetime.fromtimestamp(ts, timezone.utc).isoformat(),
            'capital': float(capital),
            'peak': float(peak),
            'drawdown_pct': float(dd),
            'n_open': int(n_open),
            'heat': float(heat),
            'unrealized_pnl': float(unrealized_pnl),
            'realized_pnl_today': float(realized_pnl_today),
        })
    except Exception:
        pass


def _analytics_market_snapshot(ts: float, assets: Dict, open_pos: Dict) -> None:
    """Append a market context snapshot (rate-limited)."""
    if not _ANALYTICS.get('enabled'):
        return
    try:
        now = float(ts)
        last = float(_ANALYTICS.get('last_context_ts', 0.0))
        interval = float(getattr(CFG, 'ANALYTICS_CONTEXT_INTERVAL_S', 3600))
        if now - last < interval:
            return
        _ANALYTICS['last_context_ts'] = now
        
        rvols, gauges, accels = [], [], []
        regimes = {'trending': 0, 'ranging': 0, 'explosive': 0, 'normal': 0}
        for sym, ad in (assets or {}).items():
            try:
                fi = max(0, len(ad.score) - 2 - ad.feat_start)
                if fi < len(ad.E_therm):
                    rvols.append(float(ad.E_therm[fi]))
                if fi < len(ad.gauge_force):
                    gauges.append(float(ad.gauge_force[fi]))
                if fi < len(ad.geodesic_accel):
                    accels.append(float(ad.geodesic_accel[fi]))
                try:
                    _reg = _classify_regime_local(ad, fi, 100)
                    regimes[_reg] = regimes.get(_reg, 0) + 1
                except Exception:
                    pass
            except Exception:
                continue
        
        def _safe_stats(arr):
            if not arr:
                return (0.0, 0.0)
            return (float(np.mean(arr)), float(np.std(arr)))
        
        rvol_mu, rvol_sd = _safe_stats(rvols)
        gauge_mu, gauge_sd = _safe_stats(gauges)
        accel_mu, accel_sd = _safe_stats(accels)
        
        total_regimes = sum(regimes.values()) or 1
        
        _ANALYTICS['market_snapshots'].append({
            'ts': now,
            'iso': datetime.fromtimestamp(now, timezone.utc).isoformat(),
            'n_symbols': len(assets or {}),
            'n_open_positions': len(open_pos or {}),
            'median_rvol': rvol_mu,
            'rvol_std': rvol_sd,
            'median_gauge': gauge_mu,
            'gauge_std': gauge_sd,
            'median_accel': accel_mu,
            'accel_std': accel_sd,
            'regime_trending_pct': regimes.get('trending', 0) / total_regimes * 100,
            'regime_ranging_pct': regimes.get('ranging', 0) / total_regimes * 100,
            'regime_explosive_pct': regimes.get('explosive', 0) / total_regimes * 100,
        })
    except Exception:
        pass


def _analytics_extend_trade_record(record: Dict, pos, ad,
                                     exit_px: float, exit_rsn: str,
                                     exit_ci: int, entry_cap: float,
                                     capital_after: float, net_pnl: float,
                                     log_return: float, mode: str) -> Dict:
    """
    Extend a trade record with analytics fields.
    Modifies `record` in place and returns it.
    """
    if not _ANALYTICS.get('enabled'):
        return record
    try:
        # Trade ID
        _sym = record.get('symbol', '?')
        _entry_iso = str(record.get('entry_time', ''))
        _tid = _analytics_new_trade_id(_sym, _entry_iso)
        record['trade_id'] = _tid
        record['run_id'] = _ANALYTICS['run_id']
        
        # Duration & timing
        try:
            if hasattr(pos, 'signal') and hasattr(pos.signal, 'timestamp'):
                _entry_ts = pd.Timestamp(pos.signal.timestamp).timestamp()
            else:
                _entry_ts = record.get('entry_ts') or 0
            _exit_ts = time.time() if mode in ('live', 'testnet') else None
            if _exit_ts:
                record['duration_sec'] = float(_exit_ts - float(_entry_ts))
        except Exception:
            pass
        
        # MAE (ما لم يكن موجوداً)
        if 'mae_frac' not in record:
            try:
                if hasattr(pos, 'mae_frac'):
                    record['mae_frac'] = float(pos.mae_frac)
            except Exception:
                pass
        
        # Features at exit
        try:
            if ad is not None and 0 <= exit_ci < len(ad.closes):
                _fi_exit = exit_ci - ad.feat_start
                if 0 <= _fi_exit < len(ad.score):
                    record['exit_score'] = float(ad.score[_fi_exit])
                    record['exit_dF'] = float(ad.dF[_fi_exit])
                    record['exit_dH'] = float(ad.dH[_fi_exit])
                    record['exit_gauge'] = float(ad.gauge_force[_fi_exit])
                    record['exit_accel'] = float(ad.geodesic_accel[_fi_exit])
                    record['exit_H'] = float(ad.H[_fi_exit])
                try:
                    record['exit_regime'] = _classify_regime_local(ad, _fi_exit, 100)
                except Exception:
                    pass
        except Exception:
            pass
        
        # Capital context
        try:
            record['capital_before_trade'] = float(entry_cap)
            record['capital_after_trade'] = float(capital_after)
            if entry_cap > 0:
                record['return_on_capital'] = float((capital_after - entry_cap) / entry_cap)
        except Exception:
            pass
        
        # MFE captured ratio
        try:
            mfe = float(record.get('mfe_frac', 0))
            realized = float(record.get('log_return', 0))
            if mfe > 0.001:
                record['mfe_realized_ratio'] = float(min(abs(realized) / mfe, 10.0))
        except Exception:
            pass
        
        # Analytics counters
        _ANALYTICS['n_trades_logged'] += 1
    except Exception:
        pass
    return record


def _analytics_finalize(mode: str, trades: List, equity: List,
                         metrics: Optional[Dict] = None) -> None:
    """Flush buffers, write timeseries, generate reports."""
    if not _ANALYTICS.get('enabled'):
        return
    try:
        log.info("[Analytics] Finalizing...")
        
        # Flush buffers
        _analytics_flush('signals')
        _analytics_flush('events')
        
        # Portfolio timeseries
        if getattr(CFG, 'ANALYTICS_LOG_PORTFOLIO_TS', True) and _ANALYTICS['portfolio_snapshots']:
            _write_portfolio_ts()
        
        # Market context
        if getattr(CFG, 'ANALYTICS_LOG_MARKET_CONTEXT', True) and _ANALYTICS['market_snapshots']:
            _write_market_context()
        
        # Counterfactual post-processing
        if getattr(CFG, 'ANALYTICS_LOG_SIGNALS', True):
            _compute_signal_counterfactual(mode)
        
        # Expanded PNG
        if getattr(CFG, 'ANALYTICS_EXPANDED_PNG', True):
            try:
                _png_path = _analytics_path('quantum_v6_results_v2', 'png')
                plot_results_v2(trades, equity, metrics or {}, out=_png_path)
            except Exception as e:
                log.warning(f"[Analytics] PNG v2 failed: {e}")
        
        # HTML report
        if getattr(CFG, 'ANALYTICS_HTML_REPORT', True):
            try:
                _html_path = _analytics_path('report', 'html')
                generate_html_report(trades, equity, metrics or {}, out=_html_path)
            except Exception as e:
                log.warning(f"[Analytics] HTML failed: {e}")
        
        # Update manifest with results
        try:
            _analytics_update_manifest_results(mode, trades, equity, metrics or {})
        except Exception:
            pass
        
        log.info(
            f"[Analytics] Finalized: "
            f"{_ANALYTICS['n_trades_logged']} trades, "
            f"{_ANALYTICS['n_signals_logged']} signals, "
            f"{_ANALYTICS['n_events_logged']} events"
        )
    except Exception as e:
        log.warning(f"[Analytics] finalize failed: {e}")


def _write_portfolio_ts() -> None:
    """Write portfolio snapshots to parquet or CSV."""
    snaps = _ANALYTICS['portfolio_snapshots']
    if not snaps:
        return
    try:
        df = pd.DataFrame(snaps)
        if _analytics_check_deps().get('pyarrow'):
            path = _analytics_path('portfolio_timeseries', 'parquet')
            df.to_parquet(path, index=False)
        else:
            path = _analytics_path('portfolio_timeseries', 'csv')
            df.to_csv(path, index=False)
        log.info(f"[Analytics] Portfolio timeseries: {path} ({len(df)} rows)")
    except Exception as e:
        log.warning(f"[Analytics] portfolio ts write failed: {e}")


def _write_market_context() -> None:
    """Write market snapshots to parquet or CSV."""
    snaps = _ANALYTICS['market_snapshots']
    if not snaps:
        return
    try:
        df = pd.DataFrame(snaps)
        if _analytics_check_deps().get('pyarrow'):
            path = _analytics_path('market_context', 'parquet')
            df.to_parquet(path, index=False)
        else:
            path = _analytics_path('market_context', 'csv')
            df.to_csv(path, index=False)
        log.info(f"[Analytics] Market context: {path} ({len(df)} rows)")
    except Exception as e:
        log.warning(f"[Analytics] market context write failed: {e}")


def _compute_signal_counterfactual(mode: str) -> None:
    """
    Post-process signals_candidates: compute hypothetical PnL for rejected signals.
    Simplified: use ATR-based approximation from available features.
    """
    try:
        path = _analytics_path('signals_candidates', 'jsonl')
        if not os.path.exists(path):
            return
        # Read all candidates
        records = []
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    records.append(json.loads(line))
                except Exception:
                    continue
        if not records:
            return
        # Aggregate: count per verdict, avg features
        df = pd.DataFrame(records)
        summary = {
            'total_candidates': len(df),
            'accepted': int((df['verdict'] == 'accepted').sum()) if 'verdict' in df else 0,
            'rejected': int((df['verdict'] == 'rejected').sum()) if 'verdict' in df else 0,
            'rejection_reasons': {},
        }
        try:
            if 'rejected_by' in df.columns:
                reasons = df[df['verdict'] == 'rejected']['rejected_by'].dropna()
                summary['rejection_reasons'] = reasons.value_counts().to_dict()
        except Exception:
            pass
        # Write summary
        path_sum = _analytics_path('signals_summary', 'json')
        with open(path_sum, 'w', encoding='utf-8') as f:
            json.dump(summary, f, indent=2, default=str)
        log.info(
            f"[Analytics] Signal summary: {summary['accepted']} accepted, "
            f"{summary['rejected']} rejected"
        )
    except Exception as e:
        log.warning(f"[Analytics] counterfactual failed: {e}")


def _analytics_update_manifest_results(mode: str, trades: List, equity: List,
                                          metrics: Dict) -> None:
    """Append results to run_manifest.json."""
    try:
        path = _analytics_path('run_manifest', 'json')
        if not os.path.exists(path):
            return
        with open(path, 'r', encoding='utf-8') as f:
            manifest = json.load(f)
        manifest['finalized_at'] = datetime.now(timezone.utc).isoformat()
        manifest['wall_clock_secs'] = round(time.time() - _ANALYTICS['started_at'], 1)
        manifest['results'] = {
            'n_trades': len(trades),
            'final_capital': float(equity[-1]) if equity else 0.0,
            'mean_log_return': float(metrics.get('mean_log_return', 0)),
            'sharpe_ratio': float(metrics.get('sharpe_ratio', 0)),
            'profit_factor': float(metrics.get('profit_factor', 0)),
            'max_drawdown_pct': float(metrics.get('max_drawdown_pct', 0)),
            'win_rate': float(metrics.get('win_rate', 0)),
            'n_signals_logged': _ANALYTICS['n_signals_logged'],
            'n_events_logged': _ANALYTICS['n_events_logged'],
        }
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2, default=str)
        os.replace(tmp, path)
    except Exception:
        pass

# ═══════════════════════════════════════════════════════════════



# ═══════════════════════════════════════════════════════════════
# [RESCUE EXIT] — Loss Zone Guardian
# Fills the "dead zone" between BEEsc trigger and SL with a
# state-based early exit.
# ═══════════════════════════════════════════════════════════════


def _rescue_compute_physics_z(ad, fi, action):
    """
    Compute physics z-score in [-1, +1] for the current bar.

    Each component is normalized to [-1, +1]:
        +1 = physics supports holding (hopeful)
        -1 = physics against holding (breaking)
    """
    sign = 1.0 if action == "BUY" else -1.0
    components = {}
    weights = {
        'accel':    0.30,
        'gauge':    0.20,
        'friction': 0.10,
        'dfree':    0.10,
        'dh':       0.10,
        'ema':      0.15,
        'score':    0.05,
    }

    # 1. Accel alignment
    try:
        a_now = float(ad.geodesic_accel[fi])
        win = ad.geodesic_accel[max(0, fi - 100):fi + 1]
        a_std = float(np.std(win)) + 1e-9
        z = sign * a_now / a_std
        components['accel'] = float(np.tanh(z * 0.5))
    except Exception:
        components['accel'] = 0.0

    # 2. Gauge strength vs p90 (normalized to [-1, +1])
    try:
        g_now = float(ad.gauge_force[fi])
        g_past = ad.gauge_force[max(0, fi - 100):fi + 1]
        g_p90 = float(np.percentile(g_past, 90)) + 1e-9
        components['gauge'] = float(np.clip(2.0 * (g_now / g_p90) - 1.0,
                                             -1.0, 1.0))
    except Exception:
        components['gauge'] = 0.0

    # 3. Friction (low = good) normalized
    try:
        f_now = float(ad.friction[fi])
        f_past = ad.friction[max(0, fi - 100):fi + 1]
        f_med = float(np.median(f_past)) + 1e-9
        ratio = f_now / f_med
        components['friction'] = float(np.clip(2.0 - 2.0 * ratio, -1.0, 1.0))
    except Exception:
        components['friction'] = 0.0

    # 4. dF (free energy change)
    try:
        df_now = float(ad.dF[fi])
        df_past = ad.dF[max(0, fi - 100):fi + 1]
        df_std = float(np.std(df_past)) + 1e-9
        components['dfree'] = float(np.tanh(-sign * df_now / (2.0 * df_std)))
    except Exception:
        components['dfree'] = 0.0

    # 5. dH (entropy change)
    try:
        dh_now = float(ad.dH[fi])
        dh_past = ad.dH[max(0, fi - 100):fi + 1]
        dh_std = float(np.std(dh_past)) + 1e-9
        components['dh'] = float(np.tanh(-sign * dh_now / (2.0 * dh_std)))
    except Exception:
        components['dh'] = 0.0

    # 6. EMA slope
    try:
        if fi >= 50 and fi < len(ad.ema200):
            slope = (float(ad.ema200[fi])
                     - float(ad.ema200[fi - 50])) / 50.0
            components['ema'] = float(np.tanh(sign * slope * 100.0))
        else:
            components['ema'] = 0.0
    except Exception:
        components['ema'] = 0.0

    # 7. Score freshness
    try:
        sc_now = float(ad.score[fi]) if 0 <= fi < len(ad.score) else 0.0
        components['score'] = float(np.tanh(sc_now * 0.3))
    except Exception:
        components['score'] = 0.0

    z_phys = 0.0
    for k, w in weights.items():
        z_phys += w * components[k]

    return float(np.clip(z_phys, -1.0, 1.0)), components


def _rescue_compute_physics_multiplier(ad, fi, action):
    """f_phys = clip(1 + gamma * z_phys, min, max)"""
    try:
        z_phys, _ = _rescue_compute_physics_z(ad, fi, action)
    except Exception:
        return 1.0
    gamma = float(getattr(CFG, 'RESCUE_PHYS_GAMMA', 0.5))
    lo = float(getattr(CFG, 'RESCUE_PHYS_MIN', 0.4))
    hi = float(getattr(CFG, 'RESCUE_PHYS_MAX', 1.6))
    return float(np.clip(1.0 + gamma * z_phys, lo, hi))


def _rescue_compute_drift(ad, fi, action, cfg):
    """
    μ_eff = mean_return(window) + κ_a·sign·accel + κ_g·sign·gauge·sign(dH)
    """
    sign = 1.0 if action == "BUY" else -1.0
    n_hist = int(getattr(cfg, 'RESCUE_DRIFT_HIST_BARS', 20))
    n_hist = max(5, n_hist)

    # Base drift (mean of last N log-returns)
    r_hist = 0.0
    try:
        lo = max(1, fi - n_hist)
        cl = ad.closes[lo:fi + 1]
        if len(cl) >= 2:
            lr = np.diff(np.log(np.maximum(cl, 1e-12)))
            r_hist = float(np.mean(lr)) if len(lr) > 0 else 0.0
    except Exception:
        r_hist = 0.0

    # Accel contribution
    kappa_a = float(getattr(cfg, 'RESCUE_ACCEL_KAPPA', 0.5))
    try:
        accel = float(ad.geodesic_accel[fi]) if fi < len(ad.geodesic_accel) else 0.0
    except Exception:
        accel = 0.0
    mu_accel = kappa_a * sign * accel

    # Gauge contribution
    kappa_g = float(getattr(cfg, 'RESCUE_GAUGE_KAPPA', 0.3))
    try:
        gauge = float(ad.gauge_force[fi]) if fi < len(ad.gauge_force) else 0.0
        dH_now = float(ad.dH[fi]) if fi < len(ad.dH) else 0.0
        dH_sign = 1.0 if dH_now >= 0 else -1.0
    except Exception:
        gauge = 0.0
        dH_sign = 0.0
    mu_gauge = kappa_g * sign * gauge * dH_sign

    mu_eff = r_hist + mu_accel + mu_gauge
    # Guard against zero drift (avoid division by zero)
    if abs(mu_eff) < 1e-9:
        mu_eff = 1e-9 * sign if sign != 0 else 1e-9
    return float(mu_eff)


def _rescue_compute_P_BM(mu, sigma, a, b):
    """
    Classic two-sided barrier Brownian probability:
        P_BM = (1 - exp(-2μb/σ²)) / (1 - exp(-2μ(a+b)/σ²))

    - μ: drift (log-return per bar)
    - σ: volatility (log-return std per bar)
    - a: log distance to entry (positive)
    - b: log distance to SL (positive)
    """
    if sigma <= 1e-9:
        return 0.5
    sv = sigma * sigma
    try:
        z = -2.0 * mu / sv
        na = z * b
        da = z * (a + b)
        # Numerically stable exp for small/large args
        if abs(na) > 40.0:
            num = 1.0 if na > 0 else -1.0
        else:
            num = 1.0 - np.exp(na)
        if abs(da) > 40.0:
            den = 1.0 if da > 0 else -1.0
        else:
            den = 1.0 - np.exp(da)
        if abs(den) < 1e-9:
            P = b / (a + b) if (a + b) > 0 else 0.5
        else:
            P = num / den
        if not np.isfinite(P):
            P = b / (a + b) if (a + b) > 0 else 0.5
        return float(np.clip(P, 0.0, 1.0))
    except Exception:
        return b / (a + b) if (a + b) > 0 else 0.5


def _rescue_compute_P(ad, fi, action, entry, sl, price, bars_held, cfg):
    """
    Unified rescue probability:
        P_rescue = P_BM(μ_eff, σ, a, b) × f_phys × f_time
    Returns dict with all components.
    """
    out = {
        'P': 1.0, 'P_BM': 0.5, 'f_phys': 1.0, 'f_time': 1.0,
        'a': 0.0, 'b': 0.0, 'mu': 0.0, 'sigma': 0.01,
        'L_now_frac': 0.0, 'L_sl_frac': 0.01,
        'threshold': 0.5, 'error': None,
    }
    try:
        if ad is None or fi < 3 or entry <= 0 or sl <= 0 or price <= 0:
            out['error'] = 'invalid_inputs'
            return out

        # Distances in log space
        if action == "BUY":
            a = float(np.log(entry / price))
            b = float(np.log(price / sl))
        else:
            a = float(np.log(price / entry))
            b = float(np.log(sl / price))
        if a <= 0 or b <= 0:
            out['error'] = 'invalid_distances'
            return out
        out['a'] = a
        out['b'] = b

        # Volatility (per bar)
        sigma = float(ad.E_therm[fi]) if 0 <= fi < len(ad.E_therm) else 0.01
        if not np.isfinite(sigma) or sigma <= 1e-6:
            sigma = 0.01
        out['sigma'] = sigma

        # Drift
        mu = _rescue_compute_drift(ad, fi, action, cfg)
        out['mu'] = mu

        # P_BM
        P_BM = _rescue_compute_P_BM(mu, sigma, a, b)
        out['P_BM'] = P_BM

        # Physics multiplier
        f_phys = _rescue_compute_physics_multiplier(ad, fi, action)
        out['f_phys'] = f_phys

        # Time factor
        max_hold = int(getattr(cfg, 'MAX_HOLD_BARS', 2000))
        try:
            max_hold_eff = effective_bars(max_hold)
        except Exception:
            max_hold_eff = max_hold
        t_rem = max(0.0, float(max_hold_eff) - float(bars_held))
        t_need = a / (abs(mu) + 1e-9)
        if t_rem <= 0:
            f_time = 0.0
        elif t_need <= 0:
            f_time = 1.0
        else:
            f_time = float(min(1.0, t_rem / t_need))
        out['f_time'] = f_time

        # Final P
        P = float(np.clip(P_BM * f_phys * f_time, 0.0, 1.0))
        out['P'] = P

        # Loss fractions
        L_now_frac = abs(entry - price) / entry
        L_sl_frac = abs(entry - sl) / entry
        out['L_now_frac'] = float(L_now_frac)
        out['L_sl_frac'] = float(max(L_sl_frac, 1e-9))

        # Threshold
        margin = float(getattr(cfg, 'RESCUE_MARGIN', 0.05))
        floor = float(getattr(cfg, 'RESCUE_FLOOR', 0.15))
        th_math = 1.0 - L_now_frac / max(L_sl_frac, 1e-9) - margin
        th = max(th_math, floor)
        out['threshold'] = float(np.clip(th, 0.0, 1.0))

        return out
    except Exception as e:
        out['error'] = f'exception:{e}'
        return out


def _rescue_check(pos, ad, current_ci, current_fi, bars_held,
                  be_esc_done, cfg):
    """
    Main decision function.
    Returns (should_exit: bool, reason: str, info: dict).
    """
    if not getattr(cfg, 'RESCUE_EXIT_ENABLED', False):
        return False, 'disabled', {}
    if not getattr(cfg, 'RESCUE_ONLY_AFTER_BEESC', True):
        pass  # allow rescue even without BEEsc
    elif not be_esc_done:
        return False, 'beesc_not_done', {}
    if ad is None:
        return False, 'no_data', {}
    if bars_held < int(getattr(cfg, 'RESCUE_MIN_BARS_AFTER_BEESC', 2)):
        return False, 'too_early', {}
    if current_fi < 3 or current_fi >= len(ad.score):
        return False, 'bad_index', {}

    try:
        entry = float(pos.get('entry') if isinstance(pos, dict)
                      else pos.entry_px)
        sl = float(pos.get('sl') if isinstance(pos, dict)
                   else pos.trail_sl)
        action = str(pos.get('action') if isinstance(pos, dict)
                     else pos.signal.action)
        price = float(ad.closes[current_ci])
        tp = float(pos.get('tp1') if isinstance(pos, dict)
                   else pos.signal.tp1)
    except Exception as e:
        return False, f'extract_error:{e}', {}

    info = _rescue_compute_P(ad, current_fi, action, entry, sl, price,
                             bars_held, cfg)
    if info.get('error'):
        return False, f"calc_error:{info['error']}", info

    P = float(info['P'])
    th = float(info['threshold'])
    L_now = info['L_now_frac']
    L_sl = info['L_sl_frac']

    if P < th:
        return True, (f"Rescue(P={P:.2f}<th={th:.2f}, "
                      f"L={L_now*100:.1f}%/{L_sl*100:.1f}%, "
                      f"a={info['a']:.4f}, b={info['b']:.4f}, "
                      f"μ={info['mu']:.4f})"), info

    return False, 'ok', info



def build_signals(assets, mode="backtest"):
    """
    محرك استشعار الإشارات الكمي:
    1. Boltzmann Activation: يمرر القوة والحرارة لحساب احتمال حدوث الاختراق.
    2. Phase-Matched Entry: يضع أمر معلق Limit Maker عند نقطة سكون الهبوط المتوقعة.
    3. Gauge Filter: يفلتر الإشارات بناءً على قوة حقل المقياس.
    """
    sigs = []

    # ══ [GAUGE-FILTER] حساب العتبات العالمية مرة واحدة ══
    _gauge_thr_buy = 0.0
    _gauge_thr_sell = 0.0
    if getattr(CFG, 'GAUGE_FILTER_ENABLED', False):
        _gauge_pool = []
        for _sym, _ad in assets.items():
            try:
                gf = getattr(_ad, 'gauge_force', None)
                if gf is None or len(gf) == 0:
                    continue
                # [PARITY-PATCH v1] Train-slice only (no future test leakage)
                _valid = (gf[:_ad.train_end]
                          if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                          else gf[_ad.train_end:])
                _valid = _valid[_valid > 0]
                if len(_valid) > 0:
                    _gauge_pool.extend(_valid.tolist())
            except Exception:
                continue

        if len(_gauge_pool) >= int(CFG.GAUGE_MIN_SAMPLES):
            _gauge_arr = np.array(_gauge_pool)
            _gauge_thr_buy = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_BUY * 100
            ))
            _gauge_thr_sell = float(np.percentile(
                _gauge_arr, CFG.GAUGE_PERCENTILE_SELL * 100
            ))
            # ══ [SPAM-FIX] اطبع فقط عند تغيّر الـ pool ══
            _pool_size = len(_gauge_pool)
            _last_size = getattr(build_signals, '_last_gauge_pool_size', 0)
            if abs(_pool_size - _last_size) > _pool_size * 0.05:
                log.info(
                    f"[Gauge-Filter] thresholds: "
                    f"BUY>p{int(CFG.GAUGE_PERCENTILE_BUY*100)}="
                    f"{_gauge_thr_buy:.5f}, "
                    f"SELL>p{int(CFG.GAUGE_PERCENTILE_SELL*100)}="
                    f"{_gauge_thr_sell:.5f} "
                    f"(pool={_pool_size})"
                )
                build_signals._last_gauge_pool_size = _pool_size
        else:
            # [RATE-LIMIT] Warn at most once per 5 minutes to avoid log
            # spam when the pool is persistently empty.
            _gw_now = time.time()
            _gw_last = getattr(build_signals, '_last_pool_warn_ts', 0.0)
            if _gw_now - _gw_last >= 300.0:
                log.warning(
                    f"[Gauge-Filter] pool too small ({len(_gauge_pool)}"
                    f"<{CFG.GAUGE_MIN_SAMPLES}) — filter disabled "
                    f"(rate-limited to 1 per 5min)"
                )
                build_signals._last_pool_warn_ts = _gw_now

    for sym, ad in assets.items():
        n = len(ad.score)
        # [PERF-FIX] في live نحتاج قيمة fi واحدة فقط، لا 17,500
        if mode == "backtest":
            fi_range = range(ad.train_end + 1, n)
        else:
            _target_ci = len(ad.closes) - 2
            _target_fi = _target_ci - ad.feat_start
            if _target_fi < ad.train_end + 1 or _target_fi >= n:
                continue
            fi_range = (_target_fi,)

        for fi in fi_range:
            ci = ad.feat_start + fi

            # كسر سجن الزمن
            if mode == "backtest":
                if ci >= len(ad.closes) - 1: continue
            else:
                if ci != len(ad.closes) - 2: continue

            p = ad.closes[ci]
            if p <= 0: continue
            
            geo_accel = float(ad.geodesic_accel[fi])
            fric_val = float(ad.friction[fi]) + 1e-6
            T_info = float(ad.T_info[fi])
            
            # [التعديل ①]: Boltzmann Activation Probability (حل المجاعة المعلوماتية)
            # نعامل القوة الجيوديسية كطاقة تنشيط والحرارة كطاقة حركية للنظام
            force_mag = abs(geo_accel) + 1e-9
            P_activation = np.exp(-fric_val / (force_mag * T_info))
            
            # لا ندخل إلا إذا كان احتمال التفاعل والتغلب على الاحتكاك الحراري أكبر من 35%
            if P_activation < 0.35:
                continue

            # ══ [ABLATION-1] Direction from mean-reversion in σ units ══
            _z_win = ad.closes[max(0, ci - CFG.N): ci]
            if len(_z_win) < 2:
                continue
            _z_mu = float(np.mean(_z_win))
            _z_sd = float(np.std(_z_win))
            if _z_sd <= 1e-12:
                continue
            _z_dev = (p - _z_mu) / _z_sd
            if _z_dev == 0.0:
                continue

            # ═══ [B5] Direction gate: honor SELL_ONLY / BUY_ONLY ═══
            if _z_dev > 0:
                if getattr(CFG, 'BUY_ONLY', False):
                    continue
            else:
                if getattr(CFG, 'SELL_ONLY', False):
                    continue
            # [ABLATION-2c] softer deviation gate
            if abs(_z_dev) < 2.0:
                continue
            action = "BUY" if _z_dev < 0 else "SELL"

            # ══ [SELL-RND] بوابة SELL المستقلة ══
            # BUY لا يُلمَس. SELL فقط يُمرّر عبر هذه البوابة.
            if action == "SELL":
                if not getattr(CFG, 'SELL_ENABLED', False):
                    continue
                if ad.score[fi] < float(getattr(CFG, 'SELL_MIN_SCORE', 3)):
                    continue
                if abs(_z_dev) < float(getattr(CFG, 'SELL_MIN_ZDEV', 1.5)):
                    continue
                # EMA-aligned SELL (only sell into a downtrend)
                if getattr(CFG, 'SELL_REQUIRE_EMA_DOWN', False):
                    _lb_s = 50
                    if ci >= _lb_s:
                        _slope_s = (ad.ema200[ci] -
                                    ad.ema200[ci - _lb_s]) / _lb_s
                        if _slope_s >= 0:
                            continue
                # Liquid pairs only
                if getattr(CFG, 'SELL_MAJOR_ONLY', False):
                    if sym not in getattr(CFG, 'SELL_MAJOR_PAIRS',
                                           ("BTC/USDT", "ETH/USDT",
                                            "SOL/USDT", "BNB/USDT")):
                        continue
                # Volatility gate (higher vol required)
                _atr_frac_s = float(ad.atr14[ci]) / max(float(p), 1e-12) \
                              if ci < len(ad.atr14) else 0.0
                if _atr_frac_s < float(getattr(CFG,
                                                'SELL_MIN_ATR_FRAC', 0.0)):
                    continue

            # ══ [GAUGE-FILTER] ══
            if getattr(CFG, 'GAUGE_FILTER_ENABLED', False):
                # [SELL-RND] BUY uses gauge pool; SELL uses
                # SELL_GAUGE_PCT (independent threshold) when SELL_ENABLED.
                if action == "SELL" and not getattr(CFG, 'SELL_ENABLED',
                                                     False):
                    if getattr(CFG, 'GAUGE_DISABLE_SELL', False):
                        continue
                try:
                    _gf = float(ad.gauge_force[fi])
                    if action == "BUY" and _gf < _gauge_thr_buy:
                        continue
                    if action == "SELL":
                        if getattr(CFG, 'SELL_ENABLED', False):
                            # Recompute percentile-based threshold on the fly
                            _pct_s = float(getattr(CFG, 'SELL_GAUGE_PCT',
                                                    0.95))
                            _thr_s = np.percentile(_gauge_arr, _pct_s * 100) \
                                     if len(_gauge_pool) > 0 else _gauge_thr_sell
                            if _gf < _thr_s:
                                continue
                        else:
                            if _gf < _gauge_thr_sell:
                                continue
                except Exception:
                    pass

            # ══ [FIX 2] Regime filter — reject trending markets ══
            if getattr(CFG, 'REGIME_FILTER_ENABLED', False):
                _lb = int(getattr(CFG, 'REGIME_EMA_LOOKBACK', 50))
                if ci - _lb >= 0 and ci < len(ad.ema200):
                    _slope = (ad.ema200[ci] - ad.ema200[ci - _lb]) / max(_lb, 1)
                    _atr_now = float(ad.atr14[ci]) if ci < len(ad.atr14) else 0.0
                    if _atr_now > 0:
                        _slope_norm = abs(_slope) * _lb / _atr_now
                        _slope_sign = 1.0 if _slope > 0 else -1.0
                        _thr = float(getattr(CFG, 'REGIME_SLOPE_ATR_MAX', 2.0))
                        if _slope_norm > _thr:
                            # Trending — reject regardless of direction.
                            # Mean-reversion should not fight a strong trend.
                            continue

            # ══ [ADAPTIVE FIX #4] dynamic per-asset MIN_SCORE ══
            _min_score = float(CFG.MIN_SCORE)

            if getattr(CFG, 'DYNAMIC_MIN_SCORE_ENABLED', False):
                _min_score = float(getattr(ad, 'score_q95_train',
                                            CFG.MIN_SCORE))
            if ad.score[fi] < _min_score: continue

            # ══ [SR FILTER] SL must be protected by strong support/resistance ══
            # (computed after SL/TP is known — moved below in this version)
            # See the deferred check after SL/TP computation.

            # ══ [MEAN-REVERSION DIP — restores the OLD behavior] ══
            # The dip the market must travel to exhaust its momentum.
            # = friction_cost × 10 = what the market pays in entropy to
            # reverse direction. Empirically:
            #   OLD (friction dip ≈ 2%): fill 18%, 100% TP hit → edge +98
            #   NEW (ATR dip ≈ 0.34%):   fill 46%,  10% TP hit → edge −1
            # The friction dip is the primary signal; ATR is a floor
            # only for very-quiet markets to avoid a near-zero dip.
            # ══ [TF-UNIFIED] friction_drag بوحدة σ_price ══
            # على 1h مع σ≈0.44% و κ=4.0: dip = 1.76% (مطابق للسلوك السابق)
            # على 4h مع σ≈0.91% و κ=4.0: dip = 3.64%
            # على 5m مع σ≈0.09% و κ=4.0: dip = 0.36%
            try:
                _sigma_frac_bs = float(ad.E_therm[fi]) if fi < len(ad.E_therm) else 0.01
                if not np.isfinite(_sigma_frac_bs) or _sigma_frac_bs <= 1e-6:
                    _sigma_frac_bs = 0.01
            except Exception:
                _sigma_frac_bs = 0.01
            _sigma_price_bs = _sigma_frac_bs * p
            _fd_kappa = float(getattr(CFG, 'FRICTION_DIP_KAPPA', 4.0))
            _friction_dip = _fd_kappa * _sigma_price_bs
            _atr_dip = _compute_entry_dip(ad, fi, ci, action, p)
            # Floor: never use a dip smaller than 0.5×ATR
            _entry_dip = max(_friction_dip, 0.5 * _atr_dip)
            if _entry_dip <= 0.0:
                _entry_dip = p * 0.001

            tunnel_entry_p = (p - _entry_dip) if action == "BUY" \
                             else (p + _entry_dip)
            
            # حساب الوقف والهدف بناءً على سعر النفق (Limit Entry)
            sl_dist = compute_geodesic_stop(tunnel_entry_p, ad, fi, CFG)
            sl = tunnel_entry_p - sl_dist if action == "BUY" else tunnel_entry_p + sl_dist
            _tp_mult = float(getattr(CFG, 'TP_MULT', 1.5))
            tp1 = tunnel_entry_p + (sl_dist * _tp_mult) if action == "BUY" else tunnel_entry_p - (sl_dist * _tp_mult)
            

            # حظر الصفقات الهشة التي تكون تكلفتها أكبر من ربحها
            if (sl_dist * 2.0) < (abs(CFG.MAKER_FEE) * tunnel_entry_p): continue

            # ══ [SR FILTER] SL must be protected by strong S/R ══
            _sr_sig = Signal(
                timestamp=ad.timestamps[ci], symbol=sym,
                price=tunnel_entry_p, score=float(ad.score[fi]),
                action=action, sl=sl, tp1=tp1, tp2=0.0, tp3=0.0,
                atr=float(ad.atr14[ci]), lam=0.0, close_idx=ci, feat_idx=fi,
                adv_usd=float(ad.adv_usd[ci]), tri_val=float(ad.tri[fi]),
                dynamic_risk=CFG.MIN_RISK, T_info_val=T_info,
                dyn_sl_factor=sl_dist / tunnel_entry_p,
            )
            _sr_ok, _sr_reason = _sr_filter_check(_sr_sig, ad, ci)
            if not _sr_ok:
                log.debug(f"[SR] {sym} reject @ {ci}: {_sr_reason}")
                continue

            dynamic_risk = compute_geodesic_kelly(ad, fi, CFG)

            # ══ [MFAL] Extract signal features for Quality factor ══
            try:
                _accel_ratio_mfal = abs(geo_accel) / max(fric_val, 1e-9)
                _sl_dist_mfal = abs(tunnel_entry_p - sl)
                _rr_mfal = abs(tp1 - tunnel_entry_p) / max(_sl_dist_mfal, 1e-9)
                _mfal_x = _mfal_signal_features(
                    score=float(ad.score[fi]),
                    p_act=float(P_activation),
                    accel_ratio=float(_accel_ratio_mfal),
                    gauge=float(ad.gauge_force[fi]),
                    z_dev=float(_z_dev),
                    rr=float(_rr_mfal),
                )
            except Exception:
                _mfal_x = None

            # ══ [TRADE FILTER] ══
            _new_sig = Signal(
                timestamp=ad.timestamps[ci], symbol=sym,
                price=tunnel_entry_p,
                score=float(ad.score[fi]), action=action,
                sl=sl, tp1=tp1, tp2=0.0, tp3=0.0,
                atr=float(ad.atr14[ci]), lam=0.0, close_idx=ci, feat_idx=fi,
                adv_usd=float(ad.adv_usd[ci]), tri_val=float(ad.tri[fi]),
                dynamic_risk=dynamic_risk, T_info_val=T_info,
                dyn_sl_factor=sl_dist / tunnel_entry_p,
                entry_ref_price=float(p),
                entry_base_dip=float(_entry_dip),
                mfal_x=_mfal_x,
                mfal_p_act=float(P_activation),
            )

            _FILTER_STATS['total_signals'] += 1

            _rej, _rej_reason = _trade_filter_check(
                _new_sig, ad, fi, ci
            )
            if _rej:
                _FILTER_STATS['rejected'] += 1
                continue

            _FILTER_STATS['kept'] += 1
            sigs.append(_new_sig)
            
    sigs.sort(key=lambda s: (s.timestamp, -s.score))
    return sigs

def deduplicate_signals(sigs):
    """
    TF-aware dedup: groups signals by (symbol, time bucket).
    The bucket is derived from CFG.TF_SECONDS so 1m/5m/1h all work correctly.
    """
    if not sigs:
        return sigs

#    # Determine bucket label from TF_SECONDS
#    tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
#    if tf_sec <= 60:
#        bucket = '1m'
#    elif tf_sec <= 300:
#        bucket = '5m'
#    elif tf_sec <= 900:
#        bucket = '15m'
#    elif tf_sec <= 3600:
#        bucket = '1h'
#    elif tf_sec <= 14400:
#        bucket = '4h'
#    else:
#        bucket = '1d'
    # Determine bucket label from TF_SECONDS.
    # [PANDAS-FIX] 'm' now means month-end in pandas ≥ 2.2.
    # Use 'min' for minutes. Hours/days unchanged.
    tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
    if tf_sec <= 60:
        bucket = '1min'
    elif tf_sec <= 300:
        bucket = '5min'
    elif tf_sec <= 900:
        bucket = '15min'
    elif tf_sec <= 1800:
        bucket = '30min'
    elif tf_sec <= 3600:
        bucket = '1h'
    elif tf_sec <= 14400:
        bucket = '4h'
    elif tf_sec <= 86400:
        bucket = '1D'
    else:
        bucket = '1D'

    groups = defaultdict(list)
    for s in sigs:
        key = (s.symbol, s.timestamp.floor(bucket))
        groups[key].append(s)

    result = []
    for _, grp in groups.items():
        result.append(max(grp, key=lambda s: (s.score, s.lam)))
    result.sort(key=lambda s: s.timestamp)
    return result



# ════════════════════════════════════════════════════════════════
# § 14  مصفوفة الارتباط
# ════════════════════════════════════════════════════════════════

def precompute_correlations(assets) -> Dict[Tuple[str,str], float]:
    syms = list(assets.keys()); cm = {}
    for i,s1 in enumerate(syms):
        for j,s2 in enumerate(syms):
            if i >= j: continue
            c1 = assets[s1].closes[-500:]
            c2 = assets[s2].closes[-500:]
            N  = min(len(c1), len(c2))
            if N < 20: corr = 0.5
            else:
                r1 = np.diff(np.log(np.maximum(c1[-N:],1e-12)))
                r2 = np.diff(np.log(np.maximum(c2[-N:],1e-12)))
                m  = min(len(r1),len(r2))
                corr = float(np.corrcoef(r1[-m:],r2[-m:])[0,1]) if m>10 else 0.5
            cm[(s1,s2)] = corr; cm[(s2,s1)] = corr
    return cm


def _compute_entry_target(sig, ad, side, exchange=None, qty: float = 1.0) -> float:
    """
    [UNIFIED-ENTRY] Single source of truth for entry pricing in BOTH
    backtest and live.

    [OFFSET-SEMANTICS]
      Reference = close[sig.close_idx] (the freshest market snapshot
                  available at signal time).
      Direction = AWAY from reference, in the mean-reversion sense:
          BUY  →  order = reference − offset   (below market, waits for dip)
          SELL →  order = reference + offset   (above market, waits for rally)
      This is the "patience" convention: we wait for the market to
      move a bit further before we get filled.

      Compare with monitor_watch_signals, which uses the "eagerness"
      convention (reference = tunnel, order placed TOWARD market).
      Both are correct in their contexts — they differ in what the
      reference point represents, not in the trading intent.

    Args:
      qty: order quantity in base units. Used by the size-impact term
           of _watch_compute_entry_offset. Pass the FINAL size here
           (before rounding) so the size-impact component is accurate.
    """
    # ── PO_FIXED_PRICE path (identical in backtest and live) ──
    if getattr(CFG, 'PO_FIXED_PRICE', True):
        return float(sig.price)

    # ── --no-fixed-price path ──
    _base = float(sig.price)
    try:
        _ci = int(getattr(sig, 'close_idx', -1))
        if ad is not None and 0 <= _ci < len(ad.closes):
            _base = float(ad.closes[_ci])
    except Exception:
        pass

    _sigma = 0.01
    try:
        _fi = int(getattr(sig, 'feat_idx', -1))
        if ad is not None and 0 <= _fi < len(ad.E_therm):
            _s = float(ad.E_therm[_fi])
            if np.isfinite(_s) and _s > 1e-6:
                _sigma = _s
    except Exception:
        pass

    _adv = 1e8
    try:
        _ci = int(getattr(sig, 'close_idx', -1))
        if ad is not None and 0 <= _ci < len(ad.adv_usd):
            _adv = float(ad.adv_usd[_ci])
    except Exception:
        pass

    # [FIX-2] Use the real qty passed by the caller instead of 1.0
    _off = _watch_compute_entry_offset(
        tunnel_p=_base,
        sigma_bar=_sigma,
        adv_usd=_adv,
        exchange=exchange,
        symbol=(getattr(sig, 'symbol', None)
                if exchange is not None else None),
        qty=float(qty),   # ← was 1.0 (killed the size-impact term)
    )

    # ══ [REV-BETTER-PRICE v1] Deeper target for confirmed sub-bar reversal ══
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
    return float(_base + _off)


def _backtest_entry_target(sig, ad) -> float:
    """[UNIFIED-ENTRY] Delegates to _compute_entry_target (single source)."""
    _side = 'buy' if sig.action == "BUY" else 'sell'
    return _compute_entry_target(sig, ad, _side, exchange=None)

# ════════════════════════════════════════════════════════════════
# § 15  محاكاة المحفظة (التعديلات ①②)
# ════════════════════════════════════════════════════════════════

def _check_confirmation(ad, sig, cfg):
    """
    [CONFIRMATION ENTRY]
    At bar N+1 (one bar after signal), check whether the market moved
    in our direction by at least CONFIRM_KAPPA × σ_bar × close[N].
    Returns (ok, entry_px, entry_ci) or (False, 0.0, -1).
    """
    ci = int(sig.close_idx)
    cf_ci = ci + 1
    if cf_ci >= len(ad.closes):
        return False, 0.0, -1

    close_sig = float(ad.closes[ci])
    close_cf = float(ad.closes[cf_ci])
    if close_sig <= 0 or close_cf <= 0:
        return False, 0.0, -1

    delta = close_cf - close_sig

    fi = ci - ad.feat_start
    if not (0 <= fi < len(ad.E_therm)):
        return False, 0.0, -1
    sigma_bar = float(ad.E_therm[fi])
    if not np.isfinite(sigma_bar) or sigma_bar <= 1e-9:
        sigma_bar = 0.01

    thr = float(cfg.CONFIRM_KAPPA) * sigma_bar * close_sig

    if sig.action == "BUY":
        ok = delta > thr
    else:
        ok = -delta > thr

    if not ok:
        return False, 0.0, -1
    return True, close_cf, cf_ci

# ═══════════════════════════════════════════════════════════════
# [BREAKEVEN ESCAPE] — reversal-confirmed exit at entry price
# ═══════════════════════════════════════════════════════════════


def _ema_slope_against(ad, current_ci: int, action: str,
                        lookback: int = 50) -> bool:
    """True if EMA200 slope is against the position direction."""
    try:
        if ad is None or ad.ema200 is None:
            return False
        n = len(ad.ema200)
        if current_ci < lookback or current_ci >= n:
            return False
        ema_now  = float(ad.ema200[current_ci])
        ema_prev = float(ad.ema200[current_ci - lookback])
        slope = ema_now - ema_prev
        if action == "BUY"  and slope < 0:
            return True
        if action == "SELL" and slope > 0:
            return True
    except Exception:
        pass
    return False


def _should_breakeven_escape(ad, current_ci: int, current_price: float,
                              action: str, entry: float,
                              sl_dist0: float,
                              sig_opp=None, pos=None,
                              mfe_override=None):
    """
    BEEsc trigger — مطابق لنية المالك:
      • LOSS-ONLY (لا يلمس منطقة الربح)
      • MFE-GUARD (لا يُطلق على صفقات كانت رابحة سابقاً)
      • reversal-confirmed (إشارة معاكسة قوية أو هبوط 0.80R)
      • small positive gain عند الخروج
    """
    if not getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False):
        return False, "disabled"
    if entry <= 0 or sl_dist0 <= 0 or current_price <= 0:
        return False, "invalid"

    # ════════════════════════════════════════════════════════════════
    # [LOSS-ONLY-GUARD] — لا يعمل في منطقة الربح
    # ════════════════════════════════════════════════════════════════
    if action == "BUY" and current_price >= entry:
        _pnl_pct = (current_price - entry) / entry * 100.0
        return False, f"in_profit({_pnl_pct:+.2f}%)"
    if action == "SELL" and current_price <= entry:
        _pnl_pct = (entry - current_price) / entry * 100.0
        return False, f"in_profit({_pnl_pct:+.2f}%)"

    # ════════════════════════════════════════════════════════════════
    # [MFE-GUARD] — لا يُطلق إذا كانت الصفقة رابحة سابقاً
    # يدعم كلاً من OpenPosition (backtest) و pos dict (live)
    # ════════════════════════════════════════════════════════════════
    _guard_r = float(getattr(CFG, 'BREAKEVEN_ESCAPE_MFE_GUARD_R', 0.50))
    if _guard_r > 0:
        _mfe_r = None
        try:
            if mfe_override is not None:
                _mfe_r = float(mfe_override)
            elif pos is not None and isinstance(pos, dict):
                # live: compute from _hi/_lo
                _hi = float(pos.get('_hi', entry) or entry)
                _lo = float(pos.get('_lo', entry) or entry)
                if action == "BUY":
                    _mfe_r = (_hi - entry) / sl_dist0
                else:
                    _mfe_r = (entry - _lo) / sl_dist0
            elif pos is not None:
                # backtest: pos.mfe_frac (fraction of entry)
                _mfe_frac = float(getattr(pos, 'mfe_frac', 0.0))
                _mfe_r = (_mfe_frac * entry) / sl_dist0 if entry > 0 else 0.0
        except Exception:
            _mfe_r = None
        if _mfe_r is not None and _mfe_r > _guard_r:
            return False, f"was_profitable(mfe={_mfe_r:.2f}R>{_guard_r:.2f}R)"

    # ════════════════════════════════════════════════════════════════
    # TRIGGER 1 — PRICE: هبوط عميق (0.80R افتراضياً)
    # ════════════════════════════════════════════════════════════════
    price_trig = False
    price_reason = ""
    _min_move = float(getattr(
        CFG, 'BREAKEVEN_ESCAPE_PRICE_MOVE_R', 0.80)) * sl_dist0

    if action == "BUY":
        _adverse = entry - current_price
    else:
        _adverse = current_price - entry

    if _adverse >= _min_move:
        if getattr(CFG, 'BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP', True):
            _lb = int(getattr(CFG, 'BREAKEVEN_ESCAPE_EMA_LOOKBACK', 50))
            if _ema_slope_against(ad, current_ci, action, _lb):
                price_trig = True
                price_reason = f"price+EMA(adv={_adverse/sl_dist0:.2f}R)"
        else:
            price_trig = True
            price_reason = f"price_only(adv={_adverse/sl_dist0:.2f}R)"

    # ════════════════════════════════════════════════════════════════
    # TRIGGER 2 — SIGNAL: إشارة معاكسة قوية حديثة
    # ════════════════════════════════════════════════════════════════
    sig_trig = False
    sig_reason = ""
    if (getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True)
            and sig_opp is not None):
        if sig_opp.action != action:
            _age = current_ci - int(getattr(sig_opp, 'close_idx', current_ci))
            _max_age = int(getattr(
                CFG, 'BREAKEVEN_ESCAPE_SIGNAL_MAX_AGE_BARS', 6))
            if 0 <= _age <= _max_age:
                try:
                    _sc_o = float(getattr(sig_opp, 'score', 0.0) or 0.0)
                    _sc_orig = 0.0
                    if pos is not None:
                        if isinstance(pos, dict):
                            _sc_orig = float(pos.get('_orig_score', 0.0) or 0.0)
                        else:
                            _sc_orig = float(getattr(
                                getattr(pos, 'signal', None), 'score', 0.0) or 0.0)
                    _mult = float(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_SIGNAL_SCORE_MULT', 1.15))
                    if _sc_o > 0 and (_sc_orig <= 0 or _sc_o >= _sc_orig * _mult):
                        sig_trig = True
                        sig_reason = f"opp_signal(age={_age},score={_sc_o:.2f})"
                except Exception:
                    pass

    if price_trig or sig_trig:
        _reasons = [r for r in (price_reason, sig_reason) if r]
        return True, "|".join(_reasons)
    return False, "not_triggered"


def _apply_breakeven_escape(action: str, entry: float, sl_dist0: float,
                              tp_old: float, partial_taken: bool):
    """
    Compute the new TP (entry ± small gain) and validate it.
    Returns new_tp (float) or None (no change).
    """
    if entry <= 0 or sl_dist0 <= 0 or tp_old <= 0:
        return None
    _min_gain = float(getattr(
        CFG, 'BREAKEVEN_ESCAPE_MIN_PROFIT_R', 0.0)) * sl_dist0

    if action == "BUY":
        tp_new = entry + _min_gain
        if tp_new >= tp_old:
            return None
        if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                and not partial_taken
                and getattr(CFG,
                    'BREAKEVEN_ESCAPE_RESPECT_PARTIAL', True)):
            _p_trig = entry + float(CFG.PARTIAL_TP_R) * sl_dist0
            if tp_new <= _p_trig:
                return None
    else:
        tp_new = entry - _min_gain
        if tp_new <= tp_old:
            return None
        if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                and not partial_taken
                and getattr(CFG,
                    'BREAKEVEN_ESCAPE_RESPECT_PARTIAL', True)):
            _p_trig = entry - float(CFG.PARTIAL_TP_R) * sl_dist0
            if tp_new >= _p_trig:
                return None
    return float(tp_new)

# ══ [SIGNAL-SL] Live: track last processed signal close_idx per symbol ══
_SIGNAL_SL_LAST_PROCESSED: Dict[str, int] = {}


def _maybe_update_sl_from_signal(pos, sig, current_price, ad):
    """
    [Signal-SL] Try to raise SL when a new same-direction signal appears
    on a symbol with an open position.

    Ratchet-only: SL moves only in the favorable direction (up for BUY,
    down for SELL). Never widens.

    Works with both OpenPosition dataclass (backtest) and pos dict (live).

    Returns
    -------
    (updated: bool, new_sl: float, reason: str)
        - updated=False → new_sl equals current pos SL (no change).
        - updated=True  → new_sl is the proposed SL; caller must apply it.
    """
    # ── 0. Validate inputs ──
    try:
        if ad is None or sig is None:
            return False, 0.0, "no_data"
        if current_price is None or current_price <= 0:
            return False, 0.0, "invalid_price"
    except Exception as e:
        return False, 0.0, f"input_err:{e}"

    is_dict = isinstance(pos, dict)

    # ── 1. Extract position fields ──
    try:
        if is_dict:
            pos_action = str(pos.get('action', '?'))
            pos_sl_cur = float(pos.get('sl') or 0)
            pos_entry = float(pos.get('entry') or 0)
            pos_score = float(pos.get('_orig_score') or 0)
            pos_sl_dist0 = float(pos.get('sl_dist_initial') or 0)
            be_esc_done = bool(pos.get('_be_esc_done', False))
            sl_above_beesc = bool(pos.get('_signal_sl_above_beesc', False))
        else:
            pos_action = str(pos.signal.action)
            pos_sl_cur = float(pos.trail_sl)
            pos_entry = float(pos.entry_px)
            pos_score = float(pos.signal.score)
            pos_sl_dist0 = float(getattr(pos, 'sl_dist_initial', 0.0))
            be_esc_done = bool(getattr(pos, '_be_esc_done', False))
            sl_above_beesc = bool(getattr(pos, '_signal_sl_above_beesc', False))
    except Exception as e:
        return False, 0.0, f"extract_err:{e}"

    # ── 2. Same-direction guard ──
    if pos_action not in ('BUY', 'SELL'):
        return False, pos_sl_cur, "invalid_pos_action"
    if sig.action != pos_action:
        return False, pos_sl_cur, "opposite_direction"

    # ── 3. Basic validity ──
    if pos_sl_cur <= 0 or pos_entry <= 0:
        return False, pos_sl_cur, "invalid_position"
    if be_esc_done:
        return False, pos_sl_cur, "be_esc_already_done"

    # ── 4. Score filter ──
    score_ratio = float(getattr(CFG, 'SIGNAL_SL_MIN_SCORE_RATIO', 1.5))
    sig_score = float(getattr(sig, 'score', 0.0))
    if pos_score > 0 and sig_score > 0:
        if sig_score < pos_score * score_ratio:
            return False, pos_sl_cur, (
                f"score_below_ratio({sig_score:.2f}<{pos_score * score_ratio:.2f})")

    # ── 5. Signal SL validity ──
    sig_sl = float(getattr(sig, 'sl', 0.0))
    if sig_sl <= 0 or not np.isfinite(sig_sl):
        return False, pos_sl_cur, "invalid_sig_sl"

    # ── 6. Ratchet: only improve ──
    if pos_action == 'BUY':
        if sig_sl <= pos_sl_cur:
            return False, pos_sl_cur, (
                f"ratchet_no_improve(BUY {sig_sl:.6f}<={pos_sl_cur:.6f})")
    else:  # SELL
        if sig_sl >= pos_sl_cur:
            return False, pos_sl_cur, (
                f"ratchet_no_improve(SELL {sig_sl:.6f}>={pos_sl_cur:.6f})")

    # ── 7. Minimum improvement ──
    min_imp = float(getattr(CFG, 'SIGNAL_SL_MIN_IMPROVEMENT', 0.005))
    improvement = abs(sig_sl - pos_sl_cur) / max(abs(pos_sl_cur), 1e-12)
    if improvement < min_imp:
        return False, pos_sl_cur, (
            f"tiny_improvement({improvement*100:.3f}%<{min_imp*100:.3f}%)")

    # ── 8. Protect profit only (optional) ──
    if getattr(CFG, 'SIGNAL_SL_PROTECT_PROFIT_ONLY', False):
        if pos_action == 'BUY' and sig_sl <= pos_entry:
            return False, pos_sl_cur, (
                f"not_protecting_profit(BUY {sig_sl:.6f}<={pos_entry:.6f})")
        if pos_action == 'SELL' and sig_sl >= pos_entry:
            return False, pos_sl_cur, (
                f"not_protecting_profit(SELL {sig_sl:.6f}>={pos_entry:.6f})")

    # ── 9. Safety margin: SL must be away from current price ──
    safety = float(getattr(CFG, 'SIGNAL_SL_SAFETY_MARGIN', 0.001))
    new_sl = sig_sl
    if pos_action == 'BUY':
        max_allowed = current_price * (1.0 - safety)
        if new_sl > max_allowed:
            new_sl = max_allowed
    else:
        min_allowed = current_price * (1.0 + safety)
        if new_sl < min_allowed:
            new_sl = min_allowed

    # Re-check ratchet after safety clamp
    if pos_action == 'BUY' and new_sl <= pos_sl_cur:
        return False, pos_sl_cur, "safety_clamp_no_improve"
    if pos_action == 'SELL' and new_sl >= pos_sl_cur:
        return False, pos_sl_cur, "safety_clamp_no_improve"

    # ── 10. BEEsc interaction ──
    allow_above = bool(getattr(CFG, 'SIGNAL_SL_ALLOW_ABOVE_BEESC', True))
    set_above_flag = False

    if (not be_esc_done
            and not sl_above_beesc
            and getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
            and pos_sl_dist0 > 0):
        kb = float(getattr(CFG, 'BREAKEVEN_ESCAPE_PRICE_MOVE_R', 0.30))
        be_buffer = 0.001
        if pos_action == 'BUY':
            be_level = pos_entry - kb * pos_sl_dist0
            be_max = be_level * (1.0 - be_buffer)
            if new_sl > be_max:
                if allow_above:
                    set_above_flag = True
                else:
                    new_sl = be_max
                    if new_sl <= pos_sl_cur:
                        return False, pos_sl_cur, "beesc_clamp_no_improve"
        else:  # SELL
            be_level = pos_entry + kb * pos_sl_dist0
            be_min = be_level * (1.0 + be_buffer)
            if new_sl < be_min:
                if allow_above:
                    set_above_flag = True
                else:
                    new_sl = be_min
                    if new_sl >= pos_sl_cur:
                        return False, pos_sl_cur, "beesc_clamp_no_improve"

    # ── 11. Apply BEEsc-disable flag (sticky) ──
    if set_above_flag:
        try:
            if is_dict:
                pos['_signal_sl_above_beesc'] = True
            else:
                pos._signal_sl_above_beesc = True
        except Exception:
            pass

    reason = (f"signal_sl {pos_sl_cur:.6f}->{new_sl:.6f} "
              f"(imp={improvement*100:.2f}%")
    if set_above_flag:
        reason += ",beesc_disabled"
    reason += ")"
    return True, new_sl, reason

# ═══════════════════════════════════════════════════════════════



# ════════════════════════════════════════════════════════════════
# § 14.5  Precompute Realistic Entry Fills (Backtest Only)
# ════════════════════════════════════════════════════════════════

_REV_ENTRY_SUB = {}   # [REV-FIX v1] (symbol, close_idx) -> entry sub-bar index inside the entry main bar


def _check_reversal_fill_subbars(ad, sig, target0, cfg,
                                  first_main_ci, deadline_main_ci):
    """
    [REVERSAL-CONFIRM / SUB-BARS] Touch-and-Bounce entry on sub-bars.

    Signal fires at close of main bar `sig.close_idx`.
    Scan sub-bars starting at (sig.close_idx + 1, sub_idx = 0).

    Returns (confirm_main_ci, fill_px) or None.
    """
    if ad.sub_highs is None or ad.sub_closes is None or ad.sub_per_main < 2:
        return None

    action  = sig.action
    sub_pm  = int(ad.sub_per_main)
    start_main = sig.close_idx + 1
    end_main   = min(deadline_main_ci, ad.sub_highs.shape[0])
    if end_main <= start_main:
        return None

    # Flatten sub-bar blocks into single arrays
    sh_flat = ad.sub_highs[start_main:end_main].reshape(-1)
    sl_flat = ad.sub_lows[start_main:end_main].reshape(-1)
    sc_flat = ad.sub_closes[start_main:end_main].reshape(-1)
    n_flat  = sh_flat.size
    if n_flat == 0:
        return None

    touch_win  = max(1, int(getattr(cfg, 'REVERSAL_TOUCH_SUBBARS', 20)))
    bounce_win = max(1, int(getattr(cfg, 'REVERSAL_BOUNCE_SUBBARS', 4)))
    mode = str(getattr(cfg, 'REVERSAL_CONFIRM_MODE', 'close_back'))

    # ── PHASE 1: TOUCH ──
    _touch_limit = min(touch_win, n_flat)
    touch_k = -1
    for k in range(_touch_limit):
        if not np.isfinite(sl_flat[k]) or not np.isfinite(sh_flat[k]):
            continue
        if action == "BUY" and sl_flat[k] <= target0:
            touch_k = k; break
        if action == "SELL" and sh_flat[k] >= target0:
            touch_k = k; break
    if touch_k < 0:
        return None

    # ── PHASE 2: BOUNCE ──
    b0 = touch_k + 1
    b1 = min(b0 + bounce_win, n_flat)
    if b1 <= b0:
        return None

    confirm_k = -1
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
                confirm_k = k; break

#    if confirm_k < 0:
#        return None

##    # [REV-FIX v1] live can only enter AFTER the confirm bar closes:
##    # entry = first sub-bar after the confirm (+ optional latency).
##    _lat = max(0, int(getattr(cfg, 'REV_ENTRY_LATENCY_SUBBARS', 0)))
##    entry_k = confirm_k + 1 + _lat
##    if entry_k >= n_flat:
##        return None
##    confirm_main = start_main + entry_k // sub_pm
##    _entry_sub = entry_k % sub_pm
#
#    # ── PHASE 3: FILL ──
#    fill_mode = str(getattr(cfg, 'REVERSAL_FILL_AT', 'target'))
#    c_conf = float(sc_flat[confirm_k]) if np.isfinite(sc_flat[confirm_k]) else float(target0)
#    if fill_mode == "close":
#        fill_px = c_conf
#    elif fill_mode == "best":
#        fill_px = (min(float(target0), c_conf) if action == "BUY"
#                   else max(float(target0), c_conf))
#    else:
#        fill_px = float(target0)
#
#    _REV_ENTRY_SUB[(str(sig.symbol), int(sig.close_idx))] = int(_entry_sub)
#    return (int(confirm_main), float(fill_px))
    if confirm_k < 0:
        return None

    # ════════════════════════════════════════════════════════════════
    # التعديل الصحيح: تحديد مكان الدخول عند شمعة التأكيد بالضبط بدون تأخير
    # ════════════════════════════════════════════════════════════════
    confirm_main = start_main + (confirm_k // sub_pm)
    _entry_sub = confirm_k % sub_pm

    # ── PHASE 3: FILL ──
    fill_mode = str(getattr(cfg, 'REVERSAL_FILL_AT', 'target'))
    c_conf = float(sc_flat[confirm_k]) if np.isfinite(sc_flat[confirm_k]) else float(target0)
    
    if fill_mode == "close":
        fill_px = c_conf
    elif fill_mode == "best":
        fill_px = (min(float(target0), c_conf) if action == "BUY"
                   else max(float(target0), c_conf))
    else:
        fill_px = float(target0)

    _REV_ENTRY_SUB[(str(sig.symbol), int(sig.close_idx))] = int(_entry_sub)
    return (int(confirm_main), float(fill_px))


# <<REV-FIX v4 wrapper>>
_check_reversal_fill_subbars_core = _check_reversal_fill_subbars


def _check_reversal_fill_subbars(ad, sig, target0, cfg,
                                 first_main_ci, deadline_main_ci):
    """Same decisions as the core function; additionally accounts the cost of the
    touches that would NOT confirm (the price of getting the target fill live)."""
    res = _check_reversal_fill_subbars_core(ad, sig, target0, cfg,
                                            first_main_ci, deadline_main_ci)
    if getattr(cfg, "REV_OPT_STATS", True):
        try:
            _roe_bt_account(ad, sig, target0, cfg, first_main_ci,
                            deadline_main_ci, res)
        except Exception:
            pass
    return res
# <</REV-FIX v4 wrapper>>


def precompute_entry_fills(assets, signals, max_wait_bars, pen_bps,
                           time_decay_enabled=False,
                           time_decay_bars=(5, 10, 15),
                           time_decay_mults=(0.7, 0.5, 0.3),
                           use_time_decay_price=False):
    """
    [UNIFIED] لكل إشارة:
      - Stage 1: حاول ملء Limit عند sig.price خلال UNIFIED_WAIT_BARS_1H.
      - Stage 2: إن فشل Stage 1، افحص شروط Stage 2 على كل شمعة تالية
                 حتى UNIFIED_MAX_AGE_BARS_1H. إن تحققت، ادخل بسعر السوق
                 وأعد بناء SL/TP.

    Returns
    -------
    dict {sig_i: tuple | None}
        ('S1', fill_ci, fill_px)                         — Stage 1
        ('S2', ci, px, sl_new, tp_new, sl_dist_new)      — Stage 2
        None                                              — skip
    """
    by_symbol = defaultdict(list)
    for i, s in enumerate(signals):
        by_symbol[s.symbol].append((i, s))

    pen_frac = pen_bps * 1e-4
    result = {}

    _unified = bool(getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True))
    _stage1_bars = effective_bars(
        int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
    )
    _max_age_bars = effective_bars(
        int(getattr(CFG, 'UNIFIED_MAX_AGE_BARS_1H', 12))
    )

    for sym, sig_list in by_symbol.items():
        if sym not in assets:
            for idx, _ in sig_list:
                result[idx] = None
            continue
        ad = assets[sym]
        n_bars = len(ad.closes)

        for j, (sig_i, sig) in enumerate(sig_list):
            # ══ [SING-TIMING Layer 1] حالة الرنين لهذه الإشارة ══
            _sing_state = "DORMANT"
            _sing_rho = 0.0
            if getattr(CFG, 'SING_TIMING_ENABLED', False):
                try:
                    _sing_state, _sing_rho = _resonance_state_for_direction(
                        ad, int(sig.feat_idx), sig.action, CFG
                    )
                except Exception:
                    _sing_state, _sing_rho = "DORMANT", 0.0

            # DECAYING → رفض الإشارة كلياً (مطابق لـ Live)
            if _sing_state == "DECAYING":
                result[sig_i] = None
                continue

            # ══ [CONFIRMATION ENTRY] ══
            # Bar N+1 must show direction agreement. If not → drop.
            # Uses the existing Stage-2 path for SL/TP rebuild.
            if getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False):
                _cf_ok, _cf_px, _cf_ci = _check_confirmation(ad, sig, CFG)
                if not _cf_ok:
                    result[sig_i] = None
                    continue
                _cf_fi = _cf_ci - ad.feat_start
                if not (0 <= _cf_fi < len(ad.score)):
                    result[sig_i] = None
                    continue
                _geom = _recompute_entry_geometry_at_market(
                    sig, ad, _cf_ci, _cf_fi, CFG
                )
                if _geom is None:
                    result[sig_i] = None
                    continue
                result[sig_i] = (
                    'S2', _cf_ci, _geom['entry_px'],
                    _geom['sl'], _geom['tp1'], _geom['sl_dist_new']
                )
                continue

            # ══ [SING-TIMING Layer 3A] Funding Guard ══
            if getattr(CFG, 'SING_FUNDING_GUARD_ENABLED', False):
                try:
                    _ts = sig.timestamp
                    if _ts.tz is None:
                        _ts = _ts.tz_localize('UTC')
                    else:
                        _ts = _ts.tz_convert('UTC')
                    _minutes_now = int(_ts.hour) * 60 + int(_ts.minute)
                    _funding_hours = tuple(getattr(
                        CFG, 'SING_FUNDING_HOURS_UTC', (0, 8, 16)
                    ))
                    _window = int(getattr(
                        CFG, 'SING_FUNDING_GUARD_MINUTES', 30
                    ))
                    _skip_funding = False
                    for _fh in _funding_hours:
                        _fm = int(_fh) * 60
                        _delta = _fm - _minutes_now
                        if _delta < 0:
                            _delta += 24 * 60
                        if 0 <= _delta <= _window:
                            _skip_funding = True
                            break
                    if _skip_funding:
                        result[sig_i] = None
                        continue
                except Exception:
                    pass

            # ══ [SING-TIMING Layer 2] ACTIVE → marketable فوري ══
            if (_sing_state == "ACTIVE"
                    and getattr(CFG, 'SING_ACTIVE_MARKETABLE', False)):
                try:
                    _geom = _recompute_entry_geometry_at_market(
                        sig, ad, int(sig.close_idx), int(sig.feat_idx), CFG
                    )
                    if _geom is not None:
                        _pen_bps = float(getattr(
                            CFG, 'SING_ACTIVE_PENETRATION_BPS', 3.0
                        ))
                        _pen_frac = _pen_bps * 1e-4
                        _entry_px = float(_geom['entry_px'])
                        if sig.action == "BUY":
                            _mk_px = _entry_px * (1.0 + _pen_frac)
                        else:
                            _mk_px = _entry_px * (1.0 - _pen_frac)
                        result[sig_i] = (
                            'S2', int(sig.close_idx), float(_mk_px),
                            float(_geom['sl']), float(_geom['tp1']),
                            float(_geom['sl_dist_new'])
                        )
                        continue
                except Exception:
                    pass

            # ══ [SING-TIMING Layer 1] تعديل المهلة حسب الحالة ══
            _eff_stage1_bars = _stage1_bars
            if _sing_state == "EMERGING":
                _eff_stage1_bars = effective_bars(int(getattr(
                    CFG, 'SING_PENDING_WAIT_EMERGING', 2
                )))
            elif _sing_state == "ACTIVE":
                _eff_stage1_bars = effective_bars(int(getattr(
                    CFG, 'SING_PENDING_WAIT_ACTIVE', 1
                )))

            # Deadline = min(signal + max_wait, next signal)
            first_bar = sig.close_idx + 1
            stage1_last = first_bar + max(1, _eff_stage1_bars)
            stage2_last = first_bar + max(1, _max_age_bars)
            if j + 1 < len(sig_list):
                next_sig = sig_list[j + 1][1]
                stage1_last = min(stage1_last, next_sig.close_idx)
                stage2_last = min(stage2_last, next_sig.close_idx)
            stage1_last = min(stage1_last, n_bars)
            stage2_last = min(stage2_last, n_bars)

            if first_bar >= stage1_last and first_bar >= stage2_last:
                result[sig_i] = None
                continue

            target0 = _backtest_entry_target(sig, ad)
            ref_px = float(getattr(sig, 'entry_ref_price', 0.0) or 0.0)
            base_dip = float(getattr(sig, 'entry_base_dip', 0.0) or 0.0)

            # ═══ [REVERSAL-CONFIRM] Touch-and-Bounce on SUB-BARS ═══
            if getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False):
                _max_h = float(getattr(CFG, 'REVERSAL_MAX_HOURS', 24.0))
                # [REV-FIX v1] main-bar hours (was sub-bar hours -> 96 bars instead of 6)
                _max_main_bars = max(1, int(np.ceil(
                    _max_h / max(float(CFG.TF_HOURS), 1e-6)
                )))
                _dl = min(sig.close_idx + _max_main_bars + 1, n_bars)
                _rev = _check_reversal_fill_subbars(
                    ad, sig, target0, CFG,
                    sig.close_idx + 1, _dl
                )
                if _rev is None:
                    result[sig_i] = None
                    continue
                _rev_main, _rev_px = _rev
                result[sig_i] = ('S1', int(_rev_main), float(_rev_px))
                continue

            # ══ [PARITY-PATCH v1] Marketable entry at bar-close ══
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                    and not getattr(CFG, 'CONFIRM_ENTRY_ENABLED', False)):
                if first_bar < n_bars:
                    _mk_px = float(ad.closes[sig.close_idx])
                    if _mk_px > 0:
                        result[sig_i] = ('S1', int(first_bar), float(_mk_px))
                        continue
                result[sig_i] = None
                continue

            # ── Stage 1 ──
            stage1_fill = None
            if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                    and not getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                    and float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0) > 0.0
                    and ad.sub_lows is not None and ad.sub_highs is not None
                    and ad.sub_per_main >= 2 and first_bar < n_bars):
                _tf_s_b = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                _sub_s_b = max(1, int(_tf_s_b // max(int(ad.sub_per_main), 1)))
                _n_sub_w = max(1, int(np.ceil(float(CFG.PO_MAX_WAIT_S) / _sub_s_b)))
                _sub_cnt = 0
                for bar in range(first_bar, stage1_last):
                    for _j in range(ad.sub_per_main):
                        if _sub_cnt >= _n_sub_w:
                            break
                        _sub_cnt += 1
                        _sh = ad.sub_highs[bar, _j]
                        _sl = ad.sub_lows[bar, _j]
                        if not (np.isfinite(_sh) and np.isfinite(_sl)):
                            continue
                        if sig.action == "BUY" and _sl <= target0:
                            stage1_fill = (bar, target0)
                            break
                        if sig.action == "SELL" and _sh >= target0:
                            stage1_fill = (bar, target0)
                            break
                    if stage1_fill is not None or _sub_cnt >= _n_sub_w:
                        break
            else:
                for bar in range(first_bar, stage1_last):
                    if (time_decay_enabled and ref_px > 0 and base_dip > 0):
                        bars_elapsed = bar - sig.close_idx
                        if bars_elapsed > int(time_decay_bars[2]):
                            mult = float(time_decay_mults[2])
                        elif bars_elapsed > int(time_decay_bars[1]):
                            mult = float(time_decay_mults[1])
                        elif bars_elapsed > int(time_decay_bars[0]):
                            mult = float(time_decay_mults[0])
                        else:
                            mult = 1.0
                        eff_dip = base_dip * mult
                        eff_target = (ref_px - eff_dip) if sig.action == "BUY" \
                                     else (ref_px + eff_dip)
                    else:
                        eff_target = target0

                    if sig.action == "BUY":
                        if ad.lows[bar] <= eff_target:
                            fill_px = eff_target if use_time_decay_price \
                                      else target0
                            stage1_fill = (bar, fill_px)
                            break
                    else:
                        if ad.highs[bar] >= eff_target:
                            fill_px = eff_target if use_time_decay_price \
                                      else target0
                            stage1_fill = (bar, fill_px)
                            break

            if stage1_fill is not None:
                result[sig_i] = ('S1', stage1_fill[0], stage1_fill[1])
                continue

            # ── Stage 2 ──
            if not _unified:
                result[sig_i] = None
                continue

            stage2_entry = None
            for bar in range(max(first_bar, stage1_last), stage2_last):
                current_fi = bar - ad.feat_start
                if current_fi < 0 or current_fi >= len(ad.score):
                    continue
                ok, reason, p_cur = _check_unified_stage2(
                    sig, ad, bar, current_fi, CFG
                )
                if not ok:
                    continue
                geom = _recompute_entry_geometry_at_market(
                    sig, ad, bar, current_fi, CFG
                )
                if geom is None:
                    continue
                stage2_entry = (
                    'S2', bar, geom['entry_px'],
                    geom['sl'], geom['tp1'], geom['sl_dist_new']
                )
                break

            result[sig_i] = stage2_entry

    return result

# ════════════════════════════════════════════════════════════════
# § 14.55  Watch-Mode Backtest Fill Precompute (Parity with Live)
# ════════════════════════════════════════════════════════════════
#
# يحاكي في الـ backtest نفس ما يفعله monitor_watch_signals في الـ live:
#   1. WATCH: ينتظر أن يقترب السعر من tunnel_entry_p
#   2. TRIGGER: عندما يقترب + SL محمي ببنية، يحسب offset ديناميكي
#      ويضع "أمراً" عند tunnel ± offset
#   3. PENDING: ينتظر أن يلمس السعر الأمر (low ≤ order لـ BUY،
#      high ≥ order لـ SELL)، أو ينتهي timeout
#
# Returns: dict {sig_i: ('S1', fill_ci, fill_px) | None}
# ════════════════════════════════════════════════════════════════

def _precompute_watch_fills(assets, signals):
    """
    Backtest parity for WATCH_MODE_ENABLED live behavior.
    """
    by_symbol = defaultdict(list)
    for i, s in enumerate(signals):
        by_symbol[s.symbol].append((i, s))

    result = {}

    _prox_kappa = float(getattr(CFG, 'WATCH_PROX_KAPPA', 0.5))
    _phase1_timeout = max(3, effective_bars(
        int(getattr(CFG, 'WATCH_PHASE1_TIMEOUT_BARS_1H', 16))
    ))
    _max_age = max(3, effective_bars(
        int(getattr(CFG, 'UNIFIED_MAX_AGE_BARS_1H', 12))
    ))
    _s1_timeout = max(2, effective_bars(
        int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
    ))

    for sym, sig_list in by_symbol.items():
        if sym not in assets:
            for idx, _ in sig_list:
                result[idx] = None
            continue
        ad = assets[sym]
        n_bars = len(ad.closes)

        for j, (sig_i, sig) in enumerate(sig_list):
            # Next signal on same symbol caps this signal's window
            _next_ci = (sig_list[j+1][1].close_idx
                        if j+1 < len(sig_list) else n_bars)

            tunnel_p = float(sig.price)
            sl_orig = float(sig.sl)
            sl_dist_orig = abs(sl_orig - tunnel_p)
            if tunnel_p <= 0 or sl_dist_orig <= 0:
                result[sig_i] = None
                continue

            # ── Bar range for watching ──
            first_bar = int(sig.close_idx) + 1
            watch_last = min(first_bar + _phase1_timeout, _next_ci, n_bars)
            if watch_last <= first_bar:
                result[sig_i] = None
                continue

            triggered = False
            order_px = 0.0
            placed_bar = -1

            # ══════ WATCH PHASE ══════
            for bar in range(first_bar, watch_last):
                fi = bar - ad.feat_start
                if fi < 0 or fi >= len(ad.score):
                    continue

                # Physics collapse → drop
                sc_now = float(ad.score[fi])
                if sc_now < float(getattr(CFG, 'WATCH_PHASE1_ABORT_SCORE', 0.5)) * float(sig.score):
                    break

                try:
                    geo_a = float(ad.geodesic_accel[fi])
                    fric = float(ad.friction[fi]) + 1e-6
                    T_info = float(ad.T_info[fi])
                    P_act = float(np.exp(-fric / ((abs(geo_a) + 1e-9) * T_info)))
                except Exception:
                    P_act = 1.0
                if P_act < float(getattr(CFG, 'WATCH_PHASE1_ABORT_P_ACT', 0.30)):
                    break

                # σ_bar at this bar
                try:
                    sigma_bar = float(ad.E_therm[fi]) if fi < len(ad.E_therm) else 0.01
                    if not np.isfinite(sigma_bar) or sigma_bar <= 1e-6:
                        sigma_bar = 0.01
                except Exception:
                    sigma_bar = 0.01

                # ADV at this bar
                try:
                    adv_now = float(ad.adv_usd[bar]) if bar < len(ad.adv_usd) else 1e8
                except Exception:
                    adv_now = 1e8

                # Proximity (condition a)
                p_now = float(ad.closes[bar])
                if abs(p_now - tunnel_p) > _prox_kappa * sigma_bar * tunnel_p:
                    continue

                # Dynamic offset (no exchange → tick fallback = 0.1 bps)
                offset = _watch_compute_entry_offset(
                    tunnel_p=tunnel_p,
                    sigma_bar=sigma_bar,
                    adv_usd=adv_now,
                    exchange=None,
                    symbol=None,
                    qty=0.0,
                )

                if sig.action == "BUY":
                    expected_entry = tunnel_p + offset
                    effective_sl = expected_entry - sl_dist_orig
                else:
                    expected_entry = tunnel_p - offset
                    effective_sl = expected_entry + sl_dist_orig

                # Structure (condition b)
                if not _watch_sl_structure_ok(
                        ad, sig, effective_sl, tunnel_p, bar):
                    continue

                # ═══ TRIGGER ═══
                triggered = True
                order_px = float(expected_entry)
                placed_bar = bar
                break

            if not triggered:
                result[sig_i] = None
                continue

            # ══════ PENDING PHASE ══════
            fill_ci = -1
            fill_px = 0.0
            pending_last = min(placed_bar + _s1_timeout + 1, _next_ci, n_bars)

            # Check the trigger bar itself (price may have been touched
            # intrabar before we "placed" the order — pessimistic: we
            # require the NEXT bar to touch it).
            for bar in range(placed_bar + 1, pending_last):
                lo = float(ad.lows[bar])
                hi = float(ad.highs[bar])
                if sig.action == "BUY":
                    if lo <= order_px:
                        fill_ci = bar
                        fill_px = order_px
                        break
                else:
                    if hi >= order_px:
                        fill_ci = bar
                        fill_px = order_px
                        break

            if fill_ci < 0:
                # Check the trigger bar's own extremes as last resort
                # (order placed mid-bar; touch may have happened after)
                _tb_lo = float(ad.lows[placed_bar])
                _tb_hi = float(ad.highs[placed_bar])
                if sig.action == "BUY" and _tb_lo <= order_px:
                    fill_ci = placed_bar
                    fill_px = order_px
                elif sig.action == "SELL" and _tb_hi >= order_px:
                    fill_ci = placed_bar
                    fill_px = order_px

            if fill_ci < 0:
                result[sig_i] = None
                continue

            result[sig_i] = ('S1', int(fill_ci), float(fill_px))

    return result

def _ts_to_ci(ad, ts):
    idx = int(np.searchsorted(ad.timestamps.asi8, ts.value, side='right') - 1)
    return max(0, min(idx, len(ad.closes)-1))


def _get_risk_multiplier(drawdown):
    """دائرة الحماية المتدرجة (من v5)"""
    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_70: return CFG.REDUCED_RISK_MULT_70
    if drawdown >= CFG.DRAWDOWN_REDUCE_AT_50: return CFG.REDUCED_RISK_MULT_50
    if drawdown >= CFG.DRAWDOWN_REDUCE_AT:    return CFG.REDUCED_RISK_MULT
    return 1.0

# ════════════════════════════════════════════════════════════════
# § 14.55  Dynamic Trailing Parameters
# ════════════════════════════════════════════════════════════════

def compute_trail_params(ad, entry_fi: int) -> Tuple[float, float]:
    """
    Returns (trail_dist_frac, trail_activate_frac) for a position
    based on the volatility proxy (E_therm) at entry time.

    Falls back to fixed CFG.TRAIL_DISTANCE / CFG.TRAIL_ACTIVATE_MFE if:
      - TRAIL_DYNAMIC is False
      - E_therm is missing or invalid
    """
    if not getattr(CFG, 'TRAIL_DYNAMIC', False):
        return float(CFG.TRAIL_DISTANCE), float(CFG.TRAIL_ACTIVATE_MFE)

    try:
        sigma = float(ad.E_therm[entry_fi]) if 0 <= entry_fi < len(ad.E_therm) else 0.0
        if not np.isfinite(sigma) or sigma <= 0:
            return float(CFG.TRAIL_DISTANCE), float(CFG.TRAIL_ACTIVATE_MFE)

        # ══ [TF-FIX] scale clip bounds by √TF_SCALE (σ ∝ √T) ══
        _sqrt_tf = float(np.sqrt(max(CFG.TF_SCALE, 1e-6)))
        min_d  = CFG.TRAIL_MIN_FRAC / _sqrt_tf
        max_d  = CFG.TRAIL_MAX_FRAC / _sqrt_tf
        min_a  = CFG.TRAIL_ACT_MIN_FRAC / _sqrt_tf
        max_a  = CFG.TRAIL_ACT_MAX_FRAC / _sqrt_tf

        trail_d = float(np.clip(
            CFG.TRAIL_KAPPA * sigma,
            min_d,
            max_d,
        ))
        trail_act = float(np.clip(
            CFG.TRAIL_ACT_KAPPA * sigma,
            min_a,
            max_a,
        ))
        # Activation must be strictly greater than trail distance
        if trail_act <= trail_d:
            trail_act = trail_d * 1.2
        return trail_d, trail_act
    except Exception:
        return float(CFG.TRAIL_DISTANCE), float(CFG.TRAIL_ACTIVATE_MFE)

def _advance(pos, ad, to_ci, partial_cb=None, opp_by_sym_ci=None):
    """
    Walk bars from current_ci+1 to to_ci.

    SUB-BAR MODE (when ad.sub_highs is available):
        The entry bar is iterated from `pos.entry_sub_idx + 1` through
        the last sub-bar. Subsequent bars are iterated fully. This
        resolves the intrabar path ambiguity:
            - If SL touches before TP → real exit
            - If TP touches first         → real exit
            - Both within one sub-bar     → pessimistic (SL first)

    MAIN-BAR MODE (fallback):
        Legacy: skip entry bar entirely. SL is checked before TP
        (pessimistic).
    """
    sig = pos.signal
    trail_sl = pos.trail_sl
    start = pos.current_ci + 1
    end = min(to_ci, len(ad.closes) - 1)

    if start > end:
        return 0., "", -1

    pen_frac = CFG.FILL_PENETRATION_BPS * 1e-4 if CFG.FILL_APPLY_TO_EXITS else 0.0
    _use_sub = (ad.sub_highs is not None
                and ad.sub_lows is not None
                and ad.sub_per_main >= 2)

    def _check_sl_tp(high, low, close_px, fi):
        """Return ('SL'|'TP'|None, price). SL before TP when both hit."""
        if sig.action == "BUY":
            sl_trig = trail_sl * (1.0 - pen_frac)
            tp_trig = sig.tp1 * (1.0 + pen_frac)
            sl_hit = low <= sl_trig
            tp_hit = high >= tp_trig
        else:
            sl_trig = trail_sl * (1.0 + pen_frac)
            tp_trig = sig.tp1 * (1.0 - pen_frac)
            sl_hit = high >= sl_trig
            tp_hit = low <= tp_trig
        if sl_hit and tp_hit:
            return "SL", trail_sl      # pessimistic
        if sl_hit:
            return "SL", trail_sl
        if tp_hit:
            return "TP", sig.tp1
        return None, 0.0

    for cidx in range(start, end+1):
        p = ad.closes[cidx]
        fi = cidx - ad.feat_start

        if not getattr(CFG, 'PARITY_STRICT_BACKTEST', True):
            # ══ [BEEsc-FIX] Price Trigger — يجمع sig_opp من نفس الشمعة ══
            if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                    and not getattr(pos, '_be_esc_done', False)
                    and not getattr(pos, '_signal_sl_above_beesc', False)
                    and pos.sl_dist_initial > 0):
                # ابحث عن إشارة معاكسة صدرت في نفس الشمعة (إن وجدت)
                _sig_opp_here = None
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True)
                        and opp_by_sym_ci is not None):
                    try:
                        for _c_opp in opp_by_sym_ci.get((sig.symbol, cidx), []):
                            if _c_opp.action != sig.action:
                                _sig_opp_here = _c_opp
                                break
                    except Exception:
                        pass
                _be_trig, _be_rsn = _should_breakeven_escape(
                    ad, cidx, float(p), sig.action,
                    pos.entry_px, pos.sl_dist_initial,
                    sig_opp=_sig_opp_here,
                    pos=pos,
                )
                if _be_trig:
                    _tp_new_be = _apply_breakeven_escape(
                        sig.action, pos.entry_px, pos.sl_dist_initial,
                        float(sig.tp1),
                        bool(getattr(pos, 'partial_taken', False))
                    )
                    if _tp_new_be is not None:
                        _tp_old_be = float(sig.tp1)
                        sig.tp1 = _tp_new_be
                        pos._be_esc_done = True
                        pos._be_orig_tp1 = _tp_old_be
                        if sig.action == "BUY":
                            pos._be_low = float(p)
                        else:
                            pos._be_high = float(p)
                        #log.info(
                        #    f"[BEEsc-BT] {sig.symbol} {sig.action} "
                        #    f"TP {_tp_old_be:.6f} → {_tp_new_be:.6f} "
                        #    f"({_be_rsn})"
                        #)

            # ══ [BEEsc-CANCEL] track extremes + cancel on strong bounce ══
            # [BEEsc-Cancel-Close] Optional close-only (no wick)
            # [BEEsc-Cancel-SR] Optional S/R intact check
            # [BEEsc-Cancel-USE-HIGH] كشف الارتداد بـ high/low بدل close
            #   — يمنع race condition حيث close منخفض يخفي ارتداداً حقيقياً
            if (getattr(pos, '_be_esc_done', False)
                    and not getattr(pos, '_be_cancelled', False)
                    and float(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_KAPPA', 0.0)) > 0
                    and hasattr(pos, '_be_orig_tp1')):
                try:
                    _be_use_close = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY', False))
                    _be_sr_check = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_CHECK', False))
                    _use_high_for_bounce = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_USE_HIGH', True))
                    _be_sr_ok = True

                    # ── [SR check] هل الدعم/المقاومة لا يزال سليماً؟ ──
                    if _be_sr_check:
                        _be_lb = int(getattr(
                            CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK', 60))
                        _be_swing = _find_recent_swing(
                            ad, max(0, cidx - _be_lb), cidx, sig.action)
                        if _be_swing is not None:
                            _be_close_now = float(ad.closes[cidx])
                            if (sig.action == 'BUY'
                                    and _be_close_now < _be_swing):
                                _be_sr_ok = False
                                log.debug(
                                    f"[BEEsc-Cancel-SR] {sig.symbol} "
                                    f"BUY skip: support broken "
                                    f"close={_be_close_now:.6f}<"
                                    f"swing={_be_swing:.6f}")
                            elif (sig.action == 'SELL'
                                    and _be_close_now > _be_swing):
                                _be_sr_ok = False
                                log.debug(
                                    f"[BEEsc-Cancel-SR] {sig.symbol} "
                                    f"SELL skip: resistance broken "
                                    f"close={_be_close_now:.6f}>"
                                    f"swing={_be_swing:.6f}")

                    # ── [Bounce check] ارتداد كافٍ من القاع/القمة؟ ──
                    if _be_sr_ok:
                        _sigma_c = (float(ad.E_therm[fi])
                                    if 0 <= fi < len(ad.E_therm) else 0.01)
                        if not np.isfinite(_sigma_c) or _sigma_c <= 1e-9:
                            _sigma_c = 0.01
                        _kappa_c = float(CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA)
                        _thr_c = _kappa_c * _sigma_c * pos.entry_px

                        if sig.action == "BUY":
                            # ① تحديث القاع الأدنى المُسجَّل
                            _low_src = (float(ad.closes[cidx]) if _be_use_close
                                        else float(ad.lows[cidx]))
                            _low_c = min(
                                float(getattr(pos, '_be_low', pos.entry_px)),
                                _low_src,
                            )
                            pos._be_low = _low_c

                            # ② مصدر الارتداد: high (افتراضي) أو close
                            if _be_use_close:
                                _bounce_src = float(ad.closes[cidx])
                            elif _use_high_for_bounce:
                                _bounce_src = float(ad.highs[cidx])
                            else:
                                _bounce_src = float(p)
                            _bounce_c = _bounce_src - _low_c

                            if _bounce_c >= _thr_c:
                                _restore_c = float(pos._be_orig_tp1)
                                sig.tp1 = _restore_c
                                pos._be_cancelled = True
                                log.info(
                                    f"[BEEsc-Cancel-BT] {sig.symbol} "
                                    f"BUY bounce={_bounce_c:.6f} >= "
                                    f"{_thr_c:.6f} -> TP restored to "
                                    f"{_restore_c:.6f} "
                                    f"(mode={'close' if _be_use_close else 'high' if _use_high_for_bounce else 'wick'}, "
                                    f"low={_low_c:.6f}, src={_bounce_src:.6f})"
                                )
                        else:
                            # ① تحديث القمة الأعلى المُسجَّلة
                            _high_src = (float(ad.closes[cidx]) if _be_use_close
                                         else float(ad.highs[cidx]))
                            _high_c = max(
                                float(getattr(pos, '_be_high', pos.entry_px)),
                                _high_src,
                            )
                            pos._be_high = _high_c

                            # ② مصدر الارتداد: low (افتراضي) أو close
                            if _be_use_close:
                                _bounce_src = float(ad.closes[cidx])
                            elif _use_high_for_bounce:
                                _bounce_src = float(ad.lows[cidx])
                            else:
                                _bounce_src = float(p)
                            _bounce_c = _high_c - _bounce_src

                            if _bounce_c >= _thr_c:
                                _restore_c = float(pos._be_orig_tp1)
                                sig.tp1 = _restore_c
                                pos._be_cancelled = True
                                log.info(
                                    f"[BEEsc-Cancel-BT] {sig.symbol} "
                                    f"SELL bounce={_bounce_c:.6f} >= "
                                    f"{_thr_c:.6f} -> TP restored to "
                                    f"{_restore_c:.6f} "
                                    f"(mode={'close' if _be_use_close else 'low' if _use_high_for_bounce else 'wick'}, "
                                    f"high={_high_c:.6f}, src={_bounce_src:.6f})"
                                )
                except Exception as _e_c:
                    log.debug(f"[BEEsc-Cancel-BT] {sig.symbol}: {_e_c}")

        # ── Determine sub-bar iteration range for this bar ──
        if _use_sub and cidx == pos.entry_ci:
            j_start = int(pos.entry_sub_idx) + 1
            j_end = ad.sub_per_main
        elif _use_sub:
            j_start, j_end = 0, ad.sub_per_main
        else:
            j_start, j_end = 0, 0  # main-bar mode

        # ── Process this bar ──
        if _use_sub:
            # Sub-bar iteration
            for j in range(j_start, j_end):
                s_high = ad.sub_highs[cidx, j]
                s_low = ad.sub_lows[cidx, j]
                if not np.isfinite(s_high) or not np.isfinite(s_low):
                    continue

                # MFE update from sub-bar extremes
                if sig.action == "BUY":
                    mfe_cand = (s_high - pos.entry_px) / pos.entry_px
                else:
                    mfe_cand = (pos.entry_px - s_low) / pos.entry_px
                if mfe_cand > pos.mfe_frac:
                    pos.mfe_frac = mfe_cand

                # ══ [BREAKEVEN-SL] نقل SL إلى نقطة الدخول عند +1R ══
                # الهدف: حماية الصفقات التي وصلت MFE ≥ 1R من الانعكاس الكامل.
                # يعمل فقط إذا لم يُفعّل Trailing.
                if not getattr(CFG, 'TRAIL_ENABLED', True) and \
                        getattr(CFG, 'BREAKEVEN_ENABLED', True):
                    _sl_frac_init = (pos.sl_dist_initial / pos.entry_px
                                     if pos.entry_px > 0 and pos.sl_dist_initial > 0
                                     else 0.01)
                    _be_trigger_r = float(getattr(CFG, 'BREAKEVEN_AT_R', 1.0))
                    _be_trigger_frac = _sl_frac_init * _be_trigger_r
                    if pos.mfe_frac >= _be_trigger_frac:
                        if sig.action == "BUY":
                            if pos.entry_px > trail_sl:
                                trail_sl = pos.entry_px
                        else:
                            if pos.entry_px < trail_sl:
                                trail_sl = pos.entry_px

                # Legacy trailing (uses sub-bar high/low as peak candidate)
                _td = pos.trail_dist_frac if pos.trail_dist_frac > 0 else CFG.TRAIL_DISTANCE
                _ta = pos.trail_activate_frac if pos.trail_activate_frac > 0 else CFG.TRAIL_ACTIVATE_MFE
                # ══ [FIX 1] Activation tied to R-multiple, not fixed MFE ══
                _sl_frac_init = (pos.sl_dist_initial / pos.entry_px
                                 if pos.entry_px > 0 and pos.sl_dist_initial > 0
                                 else 0.01)
                _act_at_r = float(getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))
                _ta_eff = _sl_frac_init * _act_at_r
                if CFG.TRAIL_ENABLED and pos.mfe_frac >= _ta_eff:
                    if sig.action == "BUY":
                        peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                        if s_high > peak:
                            peak = s_high; pos.peak_price = peak
                        new_sl = peak * (1.0 - _td)
                        if new_sl > trail_sl * (1.0 + CFG.TRAIL_MIN_STEP):
                            trail_sl = new_sl
                    else:
                        peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                        if s_low < peak or peak == 0:
                            peak = s_low; pos.peak_price = peak
                        new_sl = peak * (1.0 + _td)
                        if new_sl < trail_sl * (1.0 - CFG.TRAIL_MIN_STEP):
                            trail_sl = new_sl

                # ══ [FIX 4] Partial TP trigger ══
                if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                        and not getattr(pos, 'partial_taken', False)
                        and partial_cb is not None
                        and pos.sl_dist_initial > 0):
                    _ptr = float(getattr(CFG, 'PARTIAL_TP_R', 1.0))
                    if sig.action == "BUY":
                        _trig = pos.entry_px + pos.sl_dist_initial * _ptr
                        if s_high >= _trig:
                            pos.partial_taken = True
                            partial_cb(pos, _trig, cidx)
                    else:
                        _trig = pos.entry_px - pos.sl_dist_initial * _ptr
                        if s_low <= _trig:
                            pos.partial_taken = True
                            partial_cb(pos, _trig, cidx)

                # SL / TP check on sub-bar
                res, px = _check_sl_tp(s_high, s_low, p, fi)
                if res == "SL":
                    pos.trail_sl = trail_sl; pos.current_ci = cidx
                    return px, "Emergency SL", cidx
                if res == "TP":
                    pos.trail_sl = trail_sl; pos.current_ci = cidx
                    # [BEEsc-LABEL] ميّز الخروج عند entry (BEEsc) عن TP الأصلي
                    _tp_label = ("BEEsc-breakeven"
                                 if getattr(pos, '_be_esc_done', False)
                                 else "Hard TP")
                    return px, _tp_label, cidx

        else:
            # Main-bar fallback — skip entry bar entirely
            if cidx == pos.entry_ci:
                continue
            high = ad.highs[cidx]
            low  = ad.lows[cidx]

            if sig.action == "BUY":
                mfe_cand = (high - pos.entry_px) / pos.entry_px
            else:
                mfe_cand = (pos.entry_px - low) / pos.entry_px
            if mfe_cand > pos.mfe_frac:
                pos.mfe_frac = mfe_cand

            _td = pos.trail_dist_frac if pos.trail_dist_frac > 0 else CFG.TRAIL_DISTANCE
            _ta = pos.trail_activate_frac if pos.trail_activate_frac > 0 else CFG.TRAIL_ACTIVATE_MFE
            # ══ [FIX 1] Activation tied to R-multiple, not fixed MFE ══
            _sl_frac_init = (pos.sl_dist_initial / pos.entry_px
                             if pos.entry_px > 0 and pos.sl_dist_initial > 0
                             else 0.01)
            _act_at_r = float(getattr(CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))
            _ta_eff = _sl_frac_init * _act_at_r
            if CFG.TRAIL_ENABLED and pos.mfe_frac >= _ta_eff:
                if sig.action == "BUY":
                    peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                    if high > peak:
                        peak = high; pos.peak_price = peak
                    new_sl = peak * (1.0 - _td)
                    if new_sl > trail_sl * (1.0 + CFG.TRAIL_MIN_STEP):
                        trail_sl = new_sl
                else:
                    peak = pos.peak_price if pos.peak_price > 0 else pos.entry_px
                    if low < peak or peak == 0:
                        peak = low; pos.peak_price = peak
                    new_sl = peak * (1.0 + _td)
                    if new_sl < trail_sl * (1.0 - CFG.TRAIL_MIN_STEP):
                        trail_sl = new_sl

            res, px = _check_sl_tp(high, low, p, fi)
            if res == "SL":
                pos.trail_sl = trail_sl; pos.current_ci = cidx
                return px, "Emergency SL", cidx
            if res == "TP":
                pos.trail_sl = trail_sl; pos.current_ci = cidx
                # [BEEsc-LABEL] ميّز الخروج عند entry (BEEsc) عن TP الأصلي
                _tp_label = ("BEEsc-breakeven"
                             if getattr(pos, '_be_esc_done', False)
                             else "Hard TP")
                return px, _tp_label, cidx

        # ══ [PARITY-PATCH v1] Close-based checks ONLY on strictly post-entry bars ══
        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True) and cidx <= pos.entry_ci:
            continue

        if getattr(CFG, 'PARITY_STRICT_BACKTEST', True):
            # ══ [BEEsc-FIX] Price Trigger — يجمع sig_opp من نفس الشمعة ══
            if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                    and not getattr(pos, '_be_esc_done', False)
                    and not getattr(pos, '_signal_sl_above_beesc', False)
                    and pos.sl_dist_initial > 0):
                # ابحث عن إشارة معاكسة صدرت في نفس الشمعة (إن وجدت)
                _sig_opp_here = None
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True)
                        and opp_by_sym_ci is not None):
                    try:
                        for _c_opp in opp_by_sym_ci.get((sig.symbol, cidx), []):
                            if _c_opp.action != sig.action:
                                _sig_opp_here = _c_opp
                                break
                    except Exception:
                        pass
                _be_trig, _be_rsn = _should_breakeven_escape(
                    ad, cidx, float(p), sig.action,
                    pos.entry_px, pos.sl_dist_initial,
                    sig_opp=_sig_opp_here,
                    pos=pos,
                )
                if _be_trig:
                    _tp_new_be = _apply_breakeven_escape(
                        sig.action, pos.entry_px, pos.sl_dist_initial,
                        float(sig.tp1),
                        bool(getattr(pos, 'partial_taken', False))
                    )
                    if _tp_new_be is not None:
                        _tp_old_be = float(sig.tp1)
                        sig.tp1 = _tp_new_be
                        pos._be_esc_done = True
                        pos._be_orig_tp1 = _tp_old_be
                        if sig.action == "BUY":
                            pos._be_low = float(p)
                        else:
                            pos._be_high = float(p)
                        #log.info(
                        #    f"[BEEsc-BT] {sig.symbol} {sig.action} "
                        #    f"TP {_tp_old_be:.6f} → {_tp_new_be:.6f} "
                        #    f"({_be_rsn})"
                        #)

            # ══ [BEEsc-CANCEL] track extremes + cancel on strong bounce ══
            # [BEEsc-Cancel-Close] Optional close-only (no wick)
            # [BEEsc-Cancel-SR] Optional S/R intact check
            # [BEEsc-Cancel-USE-HIGH] كشف الارتداد بـ high/low بدل close
            #   — يمنع race condition حيث close منخفض يخفي ارتداداً حقيقياً
            if (getattr(pos, '_be_esc_done', False)
                    and not getattr(pos, '_be_cancelled', False)
                    and float(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_KAPPA', 0.0)) > 0
                    and hasattr(pos, '_be_orig_tp1')):
                try:
                    _be_use_close = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY', False))
                    _be_sr_check = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_CHECK', False))
                    _use_high_for_bounce = bool(getattr(
                        CFG, 'BREAKEVEN_ESCAPE_CANCEL_USE_HIGH', True))
                    _be_sr_ok = True

                    # ── [SR check] هل الدعم/المقاومة لا يزال سليماً؟ ──
                    if _be_sr_check:
                        _be_lb = int(getattr(
                            CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK', 60))
                        _be_swing = _find_recent_swing(
                            ad, max(0, cidx - _be_lb), cidx, sig.action)
                        if _be_swing is not None:
                            _be_close_now = float(ad.closes[cidx])
                            if (sig.action == 'BUY'
                                    and _be_close_now < _be_swing):
                                _be_sr_ok = False
                                log.debug(
                                    f"[BEEsc-Cancel-SR] {sig.symbol} "
                                    f"BUY skip: support broken "
                                    f"close={_be_close_now:.6f}<"
                                    f"swing={_be_swing:.6f}")
                            elif (sig.action == 'SELL'
                                    and _be_close_now > _be_swing):
                                _be_sr_ok = False
                                log.debug(
                                    f"[BEEsc-Cancel-SR] {sig.symbol} "
                                    f"SELL skip: resistance broken "
                                    f"close={_be_close_now:.6f}>"
                                    f"swing={_be_swing:.6f}")

                    # ── [Bounce check] ارتداد كافٍ من القاع/القمة؟ ──
                    if _be_sr_ok:
                        _sigma_c = (float(ad.E_therm[fi])
                                    if 0 <= fi < len(ad.E_therm) else 0.01)
                        if not np.isfinite(_sigma_c) or _sigma_c <= 1e-9:
                            _sigma_c = 0.01
                        _kappa_c = float(CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA)
                        _thr_c = _kappa_c * _sigma_c * pos.entry_px

                        if sig.action == "BUY":
                            # ① تحديث القاع الأدنى المُسجَّل
                            _low_src = (float(ad.closes[cidx]) if _be_use_close
                                        else float(ad.lows[cidx]))
                            _low_c = min(
                                float(getattr(pos, '_be_low', pos.entry_px)),
                                _low_src,
                            )
                            pos._be_low = _low_c

                            # ② مصدر الارتداد: high (افتراضي) أو close
                            if _be_use_close:
                                _bounce_src = float(ad.closes[cidx])
                            elif _use_high_for_bounce:
                                _bounce_src = float(ad.highs[cidx])
                            else:
                                _bounce_src = float(p)
                            _bounce_c = _bounce_src - _low_c

                            if _bounce_c >= _thr_c:
                                _restore_c = float(pos._be_orig_tp1)
                                sig.tp1 = _restore_c
                                pos._be_cancelled = True
                                log.info(
                                    f"[BEEsc-Cancel-BT] {sig.symbol} "
                                    f"BUY bounce={_bounce_c:.6f} >= "
                                    f"{_thr_c:.6f} -> TP restored to "
                                    f"{_restore_c:.6f} "
                                    f"(mode={'close' if _be_use_close else 'high' if _use_high_for_bounce else 'wick'}, "
                                    f"low={_low_c:.6f}, src={_bounce_src:.6f})"
                                )
                        else:
                            # ① تحديث القمة الأعلى المُسجَّلة
                            _high_src = (float(ad.closes[cidx]) if _be_use_close
                                         else float(ad.highs[cidx]))
                            _high_c = max(
                                float(getattr(pos, '_be_high', pos.entry_px)),
                                _high_src,
                            )
                            pos._be_high = _high_c

                            # ② مصدر الارتداد: low (افتراضي) أو close
                            if _be_use_close:
                                _bounce_src = float(ad.closes[cidx])
                            elif _use_high_for_bounce:
                                _bounce_src = float(ad.lows[cidx])
                            else:
                                _bounce_src = float(p)
                            _bounce_c = _high_c - _bounce_src

                            if _bounce_c >= _thr_c:
                                _restore_c = float(pos._be_orig_tp1)
                                sig.tp1 = _restore_c
                                pos._be_cancelled = True
                                log.info(
                                    f"[BEEsc-Cancel-BT] {sig.symbol} "
                                    f"SELL bounce={_bounce_c:.6f} >= "
                                    f"{_thr_c:.6f} -> TP restored to "
                                    f"{_restore_c:.6f} "
                                    f"(mode={'close' if _be_use_close else 'low' if _use_high_for_bounce else 'wick'}, "
                                    f"high={_high_c:.6f}, src={_bounce_src:.6f})"
                                )
                except Exception as _e_c:
                    log.debug(f"[BEEsc-Cancel-BT] {sig.symbol}: {_e_c}")

        # ── Physics-based exits (close-only, per main bar) ──
        is_apex, apex_rsn = False, ""
        if getattr(CFG, 'APEX_ENABLED', True):
            is_apex, apex_rsn = check_thermodynamic_apex(
                sig.action, pos.entry_px, p, ad, fi
            )
        if is_apex:
            pos.trail_sl = trail_sl; pos.current_ci = cidx
            return p, apex_rsn, cidx


        # ══ [RESCUE EXIT — Backtest] ══
        if getattr(CFG, 'RESCUE_EXIT_ENABLED', False):
            try:
                _bars_held = cidx - pos.entry_ci
                _be_done = bool(getattr(pos, '_be_esc_done', False))
                _rescue_exit, _rescue_rsn, _rescue_info = _rescue_check(
                    {'entry': float(pos.entry_px),
                     'sl': float(trail_sl),
                     'action': str(sig.action),
                     'tp1': float(sig.tp1)},
                    ad, cidx, fi, _bars_held, _be_done, CFG
                )
                if getattr(CFG, 'RESCUE_LOG_VERBOSE', False) and _rescue_info:
                    log.debug(
                        f"[Rescue-BT] {sig.symbol} {sig.action} "
                        f"P={_rescue_info.get('P', 0):.3f} "
                        f"th={_rescue_info.get('threshold', 0):.3f} "
                        f"L={_rescue_info.get('L_now_frac', 0)*100:.2f}% "
                        f"bars={_bars_held} be={_be_done}"
                    )
                if _rescue_exit:
                    pos.trail_sl = trail_sl
                    pos.current_ci = cidx
                    log.info(
                        f"[Rescue-BT] {sig.symbol} {sig.action} EXIT "
                        f"@ {p:.6f} — {_rescue_rsn}"
                    )
                    return p, _rescue_rsn, cidx
            except Exception as _e:
                log.debug(f"[Rescue-BT] error {sig.symbol}: {_e}")

        if 0 < fi < len(ad.V) and cidx > 0:
            V_curr = ad.V[fi]
            V_prev = ad.V[fi - 1] if fi > 0 else V_curr
            div_t = (V_curr - V_prev) / (V_prev + 1e-12)
            dH_curr = ad.dH[fi] if fi < len(ad.dH) else 0.
            if div_t > CFG.TOPO_DIV_THRESHOLD and dH_curr > 0:
                pos.trail_sl = trail_sl; pos.current_ci = cidx
                return p, f"Topo-Div({div_t:.3f})", cidx

        # 3. MaxHold (close-based)
        # ══ [TF-FIX] scale bar-count to preserve real-time duration ══
        if cidx - pos.entry_ci > effective_bars(CFG.MAX_HOLD_BARS):
            pos.trail_sl = trail_sl; pos.current_ci = cidx
            return p, "MaxHold", cidx

        # ══ [FIX 3] Time-based kill — if flat after N bars, cut it ══
        if getattr(CFG, 'TIME_KILL_ENABLED', False):
            _tk_bars = effective_bars(int(getattr(CFG, 'TIME_KILL_BARS', 10)))
            if (cidx - pos.entry_ci) >= _tk_bars:
                # Compute current R-multiple
                if pos.sl_dist_initial > 0:
                    if sig.action == "BUY":
                        _pnl_frac = (p - pos.entry_px) / pos.entry_px
                    else:
                        _pnl_frac = (pos.entry_px - p) / pos.entry_px
                    _sl_frac0 = pos.sl_dist_initial / pos.entry_px
                    _r_now = _pnl_frac / _sl_frac0 if _sl_frac0 > 0 else 0.0
                    _min_r = float(getattr(CFG, 'TIME_KILL_MIN_R', 0.5))
                    if _r_now < _min_r:
                        pos.trail_sl = trail_sl; pos.current_ci = cidx
                        return p, f"TimeKill({_r_now:.2f}R)", cidx

    pos.trail_sl = trail_sl
    pos.current_ci = max(end, pos.current_ci)
    return 0., "", -1

# ════════════════════════════════════════════════════════════════
# § 14.35  Opposite-Signal Adaptive TP
# ════════════════════════════════════════════════════════════════
#
# الفكرة: عندما تظهر إشارة معاكسة على نفس الأصل، نستخدم موقع
# tunnel_entry_p الخاص بها كهدف ربح جديد للمركز الحالي.
#
# القيود:
#   1. الإشارة المعاكسة "قوية" (score ≥ mult × score_entry)
#   2. حديثة (age ≤ max_age_bars)
#   3. TP أحادي الاتجاه (monotonic) — لا يعود للخلف
#   4. لا ينزل تحت حد ربح أدنى (min_profit_R)
#   5. لا يعود بتغيير تافه (min_delta_R)
#   6. لا يتخطى trigger partial TP (إن لم يُفعَّل بعد)
# ════════════════════════════════════════════════════════════════

def _opp_tp_decide(action_pos: str, entry: float, sl_dist0: float,
                   tp_old: float, partial_taken: bool,
                   entry_ci: int,
                   sig_opp, current_ci: int):
    """
    Pure decision function. Returns (new_tp: float | None, reason: str).
    None → no change.
    """
    if not getattr(CFG, 'OPP_TP_ENABLED', False):
        return None, "disabled"

    if action_pos == sig_opp.action:
        return None, "same_direction"

    sc_o = float(getattr(sig_opp, 'score', 0.0) or 0.0)
    age = current_ci - int(getattr(sig_opp, 'close_idx', current_ci))
    if age < 0 or age > int(CFG.OPP_TP_MAX_AGE_BARS):
        return None, f"stale_opp(age={age})"

    if entry <= 0 or sl_dist0 <= 0:
        return None, "invalid_geom"

    p_opp = float(getattr(sig_opp, 'price', 0.0) or 0.0)
    if p_opp <= 0:
        return None, "invalid_opp_price"

    min_gain = float(CFG.OPP_TP_MIN_PROFIT_R) * sl_dist0
    min_delta = float(CFG.OPP_TP_MIN_DELTA_R) * sl_dist0

    if action_pos == "BUY":
        tp_new = min(tp_old, p_opp)
        if tp_new < entry + min_gain:
            return None, f"below_min_gain({tp_new:.6f}<{entry+min_gain:.6f})"
        if tp_old - tp_new < min_delta:
            return None, f"delta_too_small({tp_old-tp_new:.6f}<{min_delta:.6f})"
        if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                and not partial_taken
                and getattr(CFG, 'OPP_TP_RESPECT_PARTIAL', True)):
            _p_trig = entry + float(CFG.PARTIAL_TP_R) * sl_dist0
            if tp_new <= _p_trig:
                return None, f"would_skip_partial(trig={_p_trig:.6f})"
    else:  # SELL
        tp_new = max(tp_old, p_opp)
        if tp_new > entry - min_gain:
            return None, f"below_min_gain({tp_new:.6f}>{entry-min_gain:.6f})"
        if tp_new - tp_old < min_delta:
            return None, f"delta_too_small({tp_new-tp_old:.6f}<{min_delta:.6f})"
        if (getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                and not partial_taken
                and getattr(CFG, 'OPP_TP_RESPECT_PARTIAL', True)):
            _p_trig = entry - float(CFG.PARTIAL_TP_R) * sl_dist0
            if tp_new >= _p_trig:
                return None, f"would_skip_partial(trig={_p_trig:.6f})"

    return float(tp_new), "ok"


def _maybe_adapt_tp_backtest(pos, sig_opp, ad, current_ci: int) -> bool:
    """
    Backtest wrapper for OpenPosition dataclass.
    Modifies pos.signal.tp1 in place.
    """
    try:
        if getattr(pos, 'signal', None) is sig_opp:
            return False
        if int(current_ci) <= int(pos.entry_ci):
            return False

        sc_e = float(pos.signal.score)
        sc_o = float(sig_opp.score)
        if sc_e > 0 and sc_o < float(CFG.OPP_TP_SCORE_MULT) * sc_e:
            return False

        tp_new, reason = _opp_tp_decide(
            action_pos=str(pos.signal.action),
            entry=float(pos.entry_px),
            sl_dist0=float(pos.sl_dist_initial),
            tp_old=float(pos.signal.tp1),
            partial_taken=bool(getattr(pos, 'partial_taken', False)),
            entry_ci=int(pos.entry_ci),
            sig_opp=sig_opp,
            current_ci=int(current_ci),
        )
        if tp_new is None:
            return False

        tp_old = float(pos.signal.tp1)
        pos.signal.tp1 = float(tp_new)
        log.info(f"[OppTP] {pos.symbol} {pos.signal.action} "
                 f"TP {tp_old:.6f} → {tp_new:.6f} "
                 f"(opp score={float(sig_opp.score):.2f} vs {sc_e:.2f})")
        return True
    except Exception as e:
        log.debug(f"[OppTP] backtest adapter failed: {e}")
        return False

# ════════════════════════════════════════════════════════════════
# § 14.7  Portfolio Risk Budget
# ════════════════════════════════════════════════════════════════

def compute_signal_strength(sig, cfg) -> float:
    """
    Map sig.score to a strength in [0, 1].
    Both MR and legacy modes normalized to same scale.
    """
    try:
        score = float(sig.score)
    except Exception:
        return 0.5

    if getattr(cfg, 'MEANREV_MODE', False):
        lo = float(getattr(cfg, 'MR_K', 2.5))
        hi = lo * 2.0
    else:
        lo = float(cfg.MIN_SCORE)
        hi = lo * 2.5

    return float(np.clip((score - lo) / max(hi - lo, 1e-9), 0.0, 1.0))


def compute_portfolio_risk_frac(sig, capital, open_pos_dict, cfg) -> float:
    """
    Coordinated portfolio-aware risk fraction for a new trade.
    Returns fraction of (capital - CAPITAL_FLOOR) to risk.

    Returns 0.0 if no budget available (caller should skip signal).
    """
    if not CFG.BUDGET_ENABLED:
        # Fallback to legacy per-trade risk
        return float(np.clip(sig.dynamic_risk, cfg.MIN_RISK, cfg.MAX_RISK))

    # ── Layer 1: Portfolio heat budget ──
    heat_max = float(cfg.PORTFOLIO_HEAT_MAX)
    heat_used = 0.0
    for pos in open_pos_dict.values():
        try:
            heat_used += float(pos.signal.dynamic_risk)
        except Exception as e:
            log.debug(f"[Budget] heat accumulation failed: {e}")
    heat_available = max(0.0, heat_max - heat_used)
    if heat_available <= 1e-9:
        return 0.0

    # ── Layer 2: Fair share per slot ──
    n_slots = max(int(cfg.MAX_CONCURRENT_ASSETS), 1)
    base_per_slot = heat_max / n_slots

    # ── Layer 3: Weight by signal strength ──
    strength = compute_signal_strength(sig, cfg)
    s_min = float(cfg.RISK_STRENGTH_MIN)
    s_max = float(cfg.RISK_STRENGTH_MAX)
    strength_factor = s_min + (s_max - s_min) * strength
    risk_frac = base_per_slot * strength_factor

    # ── Layer 4: Caps ──
    risk_frac = min(risk_frac, heat_available)
    risk_frac = min(risk_frac, float(cfg.MAX_RISK_PER_TRADE))

    if risk_frac < float(cfg.MIN_RISK_PER_TRADE):
        return 0.0

    return float(risk_frac)

# ════════════════════════════════════════════════════════════════
# § 14.6  Notional Cap (Anti-Compounding)
# ════════════════════════════════════════════════════════════════

def cap_notional(qty: float, price: float) -> float:
    """
    Hard cap on position notional = qty × price.
    Prevents the exponential compounding blowup in backtests.
    """
    if price <= 0 or qty <= 0:
        return qty
    notional = qty * price
    cap = float(CFG.MAX_ABS_NOTIONAL)
    if cap > 0 and notional > cap:
        return cap / price
    return qty

def simulate_portfolio(signals, assets, corr_matrix, mode="backtest"):
    """
    محاكاة المحفظة متعددة المراكز (Backtest Engine):
    - تطبق قانون القوة (Power-Law Scaling) لتعديل المخاطرة ديناميكياً.
    - تقضي على انحياز النظر للمستقبل (Causality Enforcement) بالدخول اللحظي بسعر النفق.
    - تحاكي الوقف والهدف بناءً على حركات ذيول الشموع اللحظية (High/Low).
    """
    capital  = CFG.INITIAL_CAPITAL
    peak_cap = capital
    equity   = [capital]
    trades_out: List[Trade] = []
    open_pos: Dict[str, OpenPosition] = {}
    # ══ [RE-ENTRY COOLDOWN] Track last exit bar per symbol ══
    last_exit_ci: Dict[str, int] = {}
    # ══ [BACKTEST REALISM] Precompute which entries actually fill ══
    # When SIMULATE_LIVE_FAITHFULLY, use the LIVE entry timeout
    # (PO_MAX_WAIT_S seconds converted to bars) instead of the
    # generous backtest window (25 bars).
    _tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
    _sim_live = bool(getattr(CFG, 'SIMULATE_LIVE_FAITHFULLY', False))

    if _sim_live:
        _live_wait_cap_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0) or 0)
        if _live_wait_cap_s > 0:
            _bars_from_seconds = max(1, int(np.ceil(_live_wait_cap_s / _tf_sec)))
        else:
            _bars_from_seconds = effective_bars(CFG.FILL_ENTRY_MAX_WAIT_BARS)
        _effective_wait_bars = min(
            effective_bars(CFG.FILL_ENTRY_MAX_WAIT_BARS),
            _bars_from_seconds,
        )
        _wait_label = (f"live={_live_wait_cap_s:.0f}s "
                       f"→ {_effective_wait_bars} bars")
    else:
        _effective_wait_bars = effective_bars(CFG.FILL_ENTRY_MAX_WAIT_BARS)
        _wait_label = (f"{CFG.FILL_ENTRY_MAX_WAIT_BARS} bars × "
                       f"scale {CFG.TF_SCALE:.2f} = {_effective_wait_bars}")

    # Time-decay: only applied if live-mode is on
    _td_enabled = _sim_live and bool(getattr(CFG, 'ENTRY_TIME_DECAY', False))

    # ══ [PARITY] Watch mode → use _precompute_watch_fills ══
    if (not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False):
        fill_map = _precompute_watch_fills(assets, signals)
        log.info("  [Backtest Watch] using watch-then-trigger parity "
                 "logic (proximity + structure + dynamic offset)")
    else:
        fill_map = precompute_entry_fills(
            assets, signals,
            max_wait_bars=_effective_wait_bars,
            pen_bps=CFG.FILL_PENETRATION_BPS,
            time_decay_enabled=_td_enabled,
            time_decay_bars=(CFG.ENTRY_TIME_DECAY_BARS_1,
                             CFG.ENTRY_TIME_DECAY_BARS_2,
                             CFG.ENTRY_TIME_DECAY_BARS_3),
            time_decay_mults=(CFG.ENTRY_TIME_DECAY_MULT_1,
                              CFG.ENTRY_TIME_DECAY_MULT_2,
                              CFG.ENTRY_TIME_DECAY_MULT_3),
            use_time_decay_price=_td_enabled,
        )
    n_total_sigs = len(signals)
    n_would_fill = sum(1 for v in fill_map.values() if v is not None)
    log.info(f"  [Backtest Realism] Entry fills: "
             f"{n_would_fill:,}/{n_total_sigs:,} "
             f"({100*n_would_fill/max(n_total_sigs,1):.1f}%) "
             f"[pen={CFG.FILL_PENETRATION_BPS}bps, wait={_wait_label}]")

    def _close(pos, ad, exit_px, exit_rsn, exit_ci):
        nonlocal capital, peak_cap
        sig         = pos.signal
        exit_act    = "SELL" if sig.action=="BUY" else "BUY"
        adv_here    = ad.adv_usd[min(exit_ci, len(ad.adv_usd)-1)]

        # ══ [SLIPPAGE] taker exits suffer adverse slippage ══
        _is_taker = _exit_is_taker(exit_rsn)
        exit_eff  = apply_slippage(exit_px, pos.pos_size, adv_here,
                                    exit_act, mode, is_taker=_is_taker)
        slip_x    = abs(exit_eff-exit_px)*pos.pos_size

        if sig.action=="BUY":
            gross = (exit_eff - pos.entry_px) * pos.pos_size
        else:
            gross = (pos.entry_px - exit_eff) * pos.pos_size

        # ══ [FEES / PARITY-PATCH v1] entry fee matches maker vs marketable taker ══
        _entry_fee_rate = (CFG.TAKER_FEE
                           if getattr(pos, 'entry_is_taker', False)
                           else CFG.MAKER_FEE)
        entry_fee = pos.pos_size * pos.entry_px * _entry_fee_rate
        _exit_fee_rate = CFG.TAKER_FEE if _is_taker else CFG.MAKER_FEE
        exit_fee  = pos.pos_size * exit_eff * _exit_fee_rate
        fee       = entry_fee + exit_fee

        # Funding (unchanged)
        hold_bars = exit_ci - pos.entry_ci
        funding_payments = max(0, hold_bars) // CFG.FUNDING_INTERVAL_BARS
        funding_cost = pos.pos_size * pos.entry_px * CFG.FUNDING_RATE_COST * funding_payments

        # [P1.1] partial_pnl already booked into capital in _partial_tp
        # → exclude it from the capital delta
        _partial = float(getattr(pos, 'partial_pnl', 0.0))
        net = gross - fee - funding_cost + _partial   # trade-level PnL (unchanged)
        cap0 = pos.entry_cap
        capital = max(capital + (net - _partial), 0.)
        peak_cap= max(peak_cap, capital)
        equity.append(capital)

        lr = float(np.log((cap0+net)/cap0)) if cap0>0 else 0.
        lw = (pos.pos_size*pos.entry_px) > (adv_here*24*CFG.MAX_ADV_FRACTION)

        trades_out.append(Trade(
            symbol=sig.symbol, action=sig.action,
            entry_price=pos.entry_px, exit_price=exit_eff,
            pos_size=pos.pos_size, gross_pnl=gross, fee=fee+slip_x,
            net_pnl=net, capital_after=capital, log_return=lr,
            entry_time=sig.timestamp, exit_reason=exit_rsn,
            score=sig.score, lam=sig.lam, liq_warn=lw,
            slippage_paid=pos.slip_paid+slip_x,
            entry_optimized=pos.opt_entry, tri_at_entry=pos.tri_entry,
            dynamic_risk_used=sig.dynamic_risk,
            T_info_at_entry=sig.T_info_val,
            mfe_frac=pos.mfe_frac
        ))

        # ══ [Analytics] log trade close event ══
        try:
            _tid = _ANALYTICS.get('trade_id_map', {}).get(id(pos), None)
            if _tid is None and _ANALYTICS.get('enabled'):
                _tid = _analytics_new_trade_id(sig.symbol,
                                                 str(sig.timestamp))
                _ANALYTICS['trade_id_map'][id(pos)] = _tid
            _analytics_log_position_event(
                _tid or '?', sig.symbol, 'closed',
                {'exit_px': float(exit_eff), 'exit_rsn': str(exit_rsn),
                 'net_pnl': float(net), 'log_return': float(lr)}
            )
        except Exception:
            pass
        
        # ══ [TradeLog] تسجيل الصفقة ══
        try:
            _trade_log_from_backtest(
                pos, ad, exit_eff, exit_rsn, exit_ci,
                pos.entry_cap, capital,
                net_pnl=net, log_return=lr
            )
        except Exception as _tle:
            log.debug(f"[TradeLog] backtest hook failed: {_tle}")

        # ══ [MFAL] Record trade outcome ══
        try:
            if _MFAL_ENABLED:
                _entry_px_m = float(pos.entry_px)
                _sl_d0_m = float(getattr(pos, "sl_dist_initial", 0.0))
                if _entry_px_m > 0 and _sl_d0_m > 0:
                    if sig.action == "BUY":
                        _pnl_frac_m = (exit_eff - _entry_px_m) / _entry_px_m
                    else:
                        _pnl_frac_m = (_entry_px_m - exit_eff) / _entry_px_m
                    _sl_frac_m = _sl_d0_m / _entry_px_m
                    _R_m = _pnl_frac_m / _sl_frac_m if _sl_frac_m > 0 else 0.0
                    _mfal_record_trade(sig, float(_R_m), _R_m > 0.5)
        except Exception as _me:
            log.debug(f"[MFAL] backtest record failed: {_me}")

    # ══ [FIX 4] Partial TP callback ══
    def _partial_tp(pos, px, ci):
        """Record a partial take-profit and reduce the position size."""
        nonlocal capital, peak_cap
        sig = pos.signal
        _pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.5))
        _close_qty = pos.pos_size * _pct
        if _close_qty <= 0:
            return
        _ad_p = assets.get(sig.symbol)
        adv_here = (float(_ad_p.adv_usd[min(ci, len(_ad_p.adv_usd) - 1)])
                    if _ad_p is not None and len(_ad_p.adv_usd) > 0
                    else 1e8)
        _exit_act_p = "SELL" if sig.action == "BUY" else "BUY"
        _px_p = (apply_slippage(px, _close_qty, adv_here, _exit_act_p,
                                mode, is_taker=True)
                 if getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                 else px)
        # Compute gross PnL for the partial close
        if sig.action == "BUY":
            _gross = (_px_p - pos.entry_px) * _close_qty
        else:
            _gross = (pos.entry_px - _px_p) * _close_qty
        _entry_fee_rate_p = (CFG.TAKER_FEE
                             if getattr(pos, 'entry_is_taker', False)
                             else CFG.MAKER_FEE)
        _entry_fee = _close_qty * pos.entry_px * _entry_fee_rate_p
        _exit_fee  = _close_qty * _px_p * CFG.TAKER_FEE
        _fee = _entry_fee + _exit_fee
        _net = _gross - _fee
        capital += _net
        peak_cap = max(peak_cap, capital)
        equity.append(capital)
        pos.partial_pnl = pos.partial_pnl + _net
        pos.pos_size -= _close_qty
        log.debug(f"[PartialTP] {sig.symbol} closed {_pct*100:.0f}% "
                  f"@ {px:.6f}  net=${_net:+.4f}  remaining={pos.pos_size:.6f}")
    # ══ [BEEsc-FIX] خريطة إشارات معاكسة لكل (رمز، ci) ══
    # تُستخدم لتفعيل signal-trigger داخل _advance
    _opp_by_sym_ci = defaultdict(list)
    for _s in signals:
        try:
            _opp_by_sym_ci[(_s.symbol, int(_s.close_idx))].append(_s)
        except Exception:
            pass

    # ══ [REV-BETTER-PRICE v1] Chronological confirm-time ordering in reversal mode ══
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
                                   opp_by_sym_ci=_opp_by_sym_ci)
            if ep > 0:
                _close(pos, ad, ep, er, ec)
                to_close.append(sym)
                # ══ [RE-ENTRY COOLDOWN] Record exit bar ══
                last_exit_ci[sym] = int(ec)
        for sym in to_close:
            del open_pos[sym]

        # ══ [Analytics] portfolio snapshot per signal ══
        if _ANALYTICS.get('enabled'):
            try:
                _an_ts = (sig.timestamp.timestamp()
                           if hasattr(sig.timestamp, 'timestamp') else time.time())
                _an_heat = sum(float(p.signal.dynamic_risk)
                                for p in open_pos.values())
                _analytics_portfolio_snapshot(
                    _an_ts, capital, peak_cap,
                    len(open_pos), _an_heat,
                )
            except Exception:
                pass
        
        # ══ [OppTP] نقل TP لمركز مفتوح عند ظهور إشارة معاكسة ══
        if getattr(CFG, 'OPP_TP_ENABLED', False) and sig.symbol in open_pos:
            _maybe_adapt_tp_backtest(
                open_pos[sig.symbol], sig, assets[sig.symbol],
                int(sig.close_idx)
            )

        # ══ [SIGNAL-SL] رفع SL من إشارة جديدة (نفس الاتجاه) ══
        if (getattr(CFG, 'SIGNAL_BASED_SL_ENABLED', False)
                and sig.symbol in open_pos):
            try:
                _ssl_pos = open_pos[sig.symbol]
                _ssl_ad = assets.get(sig.symbol)
                _ssl_ci = int(sig.close_idx)
                if _ssl_ad is not None and 0 <= _ssl_ci < len(_ssl_ad.closes):
                    _ssl_price = float(_ssl_ad.closes[_ssl_ci])
                else:
                    _ssl_price = float(sig.price)
                _ssl_ok, _ssl_new, _ssl_rsn = _maybe_update_sl_from_signal(
                    _ssl_pos, sig, _ssl_price, _ssl_ad
                )
                if _ssl_ok:
                    _ssl_old = float(_ssl_pos.trail_sl)
                    _ssl_pos.trail_sl = _ssl_new
                    log.debug(
                        f"[Signal-SL-BT] {sig.symbol} {sig.action} "
                        f"SL {_ssl_old:.6f}->{_ssl_new:.6f} ({_ssl_rsn})"
                    )
                elif VERBOSE:
                    log.debug(
                        f"[Signal-SL-BT] {sig.symbol} {sig.action} "
                        f"rejected: {_ssl_rsn}"
                    )
            except Exception as _ssl_e:
                log.debug(f"[Signal-SL-BT] {sig.symbol} error: {_ssl_e}")

        # ══ [BREAKEVEN ESCAPE — Signal Trigger] ══
        if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                and sig.symbol in open_pos):
            _be_pos = open_pos[sig.symbol]
            if (not getattr(_be_pos, '_be_esc_done', False)
                    and _be_pos.signal.action != sig.action
                    and _be_pos.sl_dist_initial > 0):
                _be_ad = assets.get(sig.symbol)
                _be_ci = int(sig.close_idx)
                _be_px = (float(_be_ad.closes[_be_ci])
                          if _be_ad is not None
                          and 0 <= _be_ci < len(_be_ad.closes)
                          else float(sig.price))
                _be_trig, _be_rsn = _should_breakeven_escape(
                    _be_ad, _be_ci, _be_px,
                    _be_pos.signal.action,
                    _be_pos.entry_px, _be_pos.sl_dist_initial,
                    sig_opp=sig,
                )
                if _be_trig:
                    _tp_new_be = _apply_breakeven_escape(
                        _be_pos.signal.action, _be_pos.entry_px,
                        _be_pos.sl_dist_initial,
                        float(_be_pos.signal.tp1),
                        bool(getattr(_be_pos, 'partial_taken', False))
                    )
                    if _tp_new_be is not None:
                        _tp_old_be = float(_be_pos.signal.tp1)
                        _be_pos.signal.tp1 = _tp_new_be
                        _be_pos._be_esc_done = True
                        _be_pos._be_orig_tp1 = _tp_old_be
                        if _be_pos.signal.action == "BUY":
                            _be_pos._be_low = float(_be_px)
                        else:
                            _be_pos._be_high = float(_be_px)
                        log.info(
                            f"[BEEsc-BT-Sig] {_be_pos.symbol} "
                            f"{_be_pos.signal.action} "
                            f"TP {_tp_old_be:.6f} → {_tp_new_be:.6f} "
                            f"({_be_rsn})"
                        )

        sym = sig.symbol
        if sym in open_pos: continue
        if capital <= 0: continue

        # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
        if CFG.REENTRY_COOLDOWN_ENABLED:
            _last = last_exit_ci.get(sym, -10**9)
            if (sig.close_idx - _last) < CFG.REENTRY_COOLDOWN_BARS:
                log.debug(f"[Cooldown] {sym} blocked "
                          f"(exit@{_last}, sig@{sig.close_idx}, "
                          f"need≥{CFG.REENTRY_COOLDOWN_BARS})")
                continue

        # تراجع المحفظة (Drawdown Factor)
        drawdown = (peak_cap - capital) / (peak_cap + 1e-12)
        dd_mult  = _get_risk_multiplier(drawdown)

        if len(open_pos) >= CFG.MAX_CONCURRENT_ASSETS: continue

        # تجنب التداخل الطيفي (منع الصفقات المترابطة إحصائياً)
        too_corr = any(
            abs(corr_matrix.get((sym, s), 0.)) > CFG.CORRELATION_THRESHOLD
            for s in open_pos
        )
        if too_corr: continue

        ad = assets[sym]

        # ══ [UNIFIED ENTRY] Look up Stage 1 or Stage 2 ══
        fill_info = fill_map.get(sig_i)
        if fill_info is None:
            continue

        _is_stage2 = False
        _stage2_sl = _stage2_tp = _stage2_sl_dist = None

        if len(fill_info) >= 2 and isinstance(fill_info[0], str):
            if fill_info[0] == 'S1':
                _, opt_ci, opt_px = fill_info
            elif fill_info[0] == 'S2':
                _, opt_ci, opt_px, _stage2_sl, _stage2_tp, _stage2_sl_dist \
                    = fill_info
                _is_stage2 = True
            else:
                continue
        else:
            # توافق مع الصيغة القديمة
            opt_ci, opt_px = fill_info

        opt_ci = int(opt_ci)
        opt_px = float(opt_px)
        opt_entry = False

        # ══ [STAGE 2] أعد كتابة SL/TP على الإشارة قبل أي حساب ══
        if _is_stage2:
            _old_sl = sig.sl
            _old_tp = sig.tp1
            sig.sl = float(_stage2_sl)
            sig.tp1 = float(_stage2_tp)
            log.debug(
                f"[Unified-S2] {sym} entry@{opt_px:.6f} "
                f"old_sl={_old_sl:.6f}→new_sl={sig.sl:.6f} "
                f"old_tp={_old_tp:.6f}→new_tp={sig.tp1:.6f}"
            )

        # ══ [SUB-BARS] Find the sub-bar within the entry bar where
        # the limit was first touched. This is used by _advance to
        # start SL/TP checks AFTER the fill (not before).
        _is_mkt_entry = bool(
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
        opt_sub_idx = -1 if _is_mkt_entry else 0
        if (not _is_mkt_entry
                and ad.sub_highs is not None and ad.sub_lows is not None
                and ad.sub_per_main >= 2
                and 0 <= opt_ci < ad.sub_highs.shape[0]):
            _pen_frac_sb = CFG.FILL_PENETRATION_BPS * 1e-4
            if sig.action == "BUY":
                _need_low = opt_px * (1.0 - _pen_frac_sb)
                _row = ad.sub_lows[opt_ci]
                _idx = np.where(_row <= _need_low)[0]
                if len(_idx) > 0:
                    opt_sub_idx = int(_idx[0])
            else:
                _need_high = opt_px * (1.0 + _pen_frac_sb)
                _row = ad.sub_highs[opt_ci]
                _idx = np.where(_row >= _need_high)[0]
                if len(_idx) > 0:
                    opt_sub_idx = int(_idx[0])

        # [REV-FIX v1] reversal-confirm: SL/TP are evaluated only from the
        # entry sub-bar (after the confirm), never from the touch sub-bar.
        if (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                and isinstance(fill_info, tuple) and fill_info[0] == 'S1'):
            _rk = (str(sym), int(sig.close_idx))
            if _rk in _REV_ENTRY_SUB:
                opt_sub_idx = int(_REV_ENTRY_SUB[_rk])

        # ══ [SL/TP SETUP — works for both fixed and no-fix] ══
        # Design distances from the original signal (preserves R:R intent).
        _design_sl_dist = abs(sig.price - sig.sl)
        _design_tp_dist = abs(sig.tp1 - sig.price)
        if _design_sl_dist <= 1e-12:
            continue

        # Clip SL to max_sl_frac × opt_px (entry-based cap)
        _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))
        if _design_sl_dist > opt_px * _max_sl_frac:
            _rr = _design_tp_dist / max(_design_sl_dist, 1e-12)
            _design_sl_dist = opt_px * _max_sl_frac
            _design_tp_dist = _design_sl_dist * _rr

        # ══ [CRITICAL FIX] Rebuild sig.sl / sig.tp1 from opt_px ══
        # This is what the LIVE code already does in
        # _promote_pending_to_position. Without this, when
        # PO_FIXED_PRICE=False and entry ≠ sig.price, TP ends up
        # BELOW entry (for BUY) → "Hard TP" exits are actually losses.
        if sig.action == "BUY":
            sig.sl  = opt_px - _design_sl_dist
            sig.tp1 = opt_px + _design_tp_dist
        else:
            sig.sl  = opt_px + _design_sl_dist
            sig.tp1 = opt_px - _design_tp_dist

        sl_distance = _design_sl_dist
        tp_distance = _design_tp_dist

        if sig.action == "BUY":
            sl_h = opt_px - sl_distance
        else:
            sl_h = opt_px + sl_distance

        if sig.action == "BUY":
            sl_h = opt_px - sl_distance
        else:
            sl_h = opt_px + sl_distance
            
        delta = abs(opt_px - sl_h)
        if delta < 1e-8: continue

        # ══ [PORTFOLIO RISK BUDGET] ══
        # Portfolio-coordinated sizing: heat budget + fair share + strength weighting
        free_ratio = max(0.0, (capital - CFG.CAPITAL_FLOOR) / capital)
        power_law_scale = np.sqrt(free_ratio)

        risk_frac = compute_portfolio_risk_frac(sig, capital, open_pos, CFG)
        if risk_frac <= 0.0:
            log.debug(f"[Budget] {sym} skipped: no heat budget available")
            continue

        # ══ [SING-TIMING Layer 3B] Resonance Risk Boost ══
        # مطابق تماماً لمنطق Live: يضاعف المخاطرة في ACTIVE.
        if (getattr(CFG, 'SING_RISK_BOOST_ENABLED', False)
                and getattr(CFG, 'SING_TIMING_ENABLED', False)):
            try:
                _rb_state, _rb_rho = _resonance_state_for_direction(
                    ad, int(sig.feat_idx), sig.action, CFG
                )
                if _rb_state == "ACTIVE":
                    _boost = float(getattr(
                        CFG, 'SING_RISK_BOOST_ACTIVE', 1.20
                    ))
                    risk_frac *= _boost
                elif _rb_state == "EMERGING":
                    _boost = float(getattr(
                        CFG, 'SING_RISK_BOOST_EMERGING', 1.00
                    ))
                    risk_frac *= _boost
            except Exception:
                pass

        # Apply drawdown multiplier + floor protection
        risk_frac *= dd_mult * power_law_scale
        risk_frac = float(np.clip(risk_frac,
                                    CFG.MIN_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MIN_RISK,
                                    CFG.MAX_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MAX_RISK))

        equity_base = max(capital - CFG.CAPITAL_FLOOR, 0.0)
        risk_amt = equity_base * risk_frac

        # Required quantity
        qty = risk_amt / delta

        # Leverage cap (MFAL-aware when --mfal is enabled)
        dynamic_leverage = compute_adaptive_leverage(
            symbol=sym,
            sig=sig,
            open_pos_live=open_pos,
            capital=capital,
            peak_capital=peak_cap,
            corr_cache=corr_matrix,
            exchange=None,
            cfg=CFG,
        )

        # ══ [LIVE PARITY] Apply LevCap + LiqGate like live does ══
        # Live uses real MMR from the exchange. Backtest uses the
        # LIQ_FALLBACK_MMR (2%) as a proxy — same as live's fallback.
        if _sim_live and getattr(CFG, 'LIQ_ENABLED', True):
            _mmr = float(CFG.LIQ_FALLBACK_MMR)
            _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))
            _lev_by_liq = compute_max_leverage_by_liq(
                sl_frac_max=_sl_frac_max,
                mmr=_mmr,
                safety_mult=float(CFG.LIQ_SAFETY_MULT),
                symbol=sym,
            )
            if dynamic_leverage > _lev_by_liq:
                dynamic_leverage = max(int(CFG.LEVERAGE_MIN), _lev_by_liq)
            if dynamic_leverage < int(CFG.LEVERAGE_MIN):
                log.debug(f"[LevCap] {sym} leverage below min — skip")
                continue
            # LiqGate: reject if SL too close to Liq
            _liq_px = compute_liquidation_price(
                opt_px, sig.action, dynamic_leverage, _mmr
            )
            _liq_gap = abs(opt_px - _liq_px)
            _sl_gap = abs(opt_px - sl_h)
            if (_liq_gap <= 1e-12 or
                    _sl_gap * float(CFG.LIQ_SAFETY_MULT) > _liq_gap):
                log.debug(f"[LiqGate] {sym} REJECT at backtest entry")
                continue

        max_notional = capital * dynamic_leverage
        qty = min(qty, max_notional / opt_px)

        # ══ [NOTIONAL CAP] ══
        qty = cap_notional(qty, opt_px)

        not_ = qty * opt_px

        if not_ < CFG.MIN_NOTIONAL:
            continue

        # Store risk_frac for heat accounting
        sig.dynamic_risk = float(risk_frac)   # ← critical: heat tracking uses this

        # تنفيذ الانزلاق (Taker عند Marketable/Reversal-Close، و 0 عند Maker)
        eff_px    = apply_slippage(opt_px, qty, sig.adv_usd, sig.action,
                                   mode, is_taker=_is_entry_taker)
        slip_paid = abs(eff_px-opt_px)*qty

        # تعديل إحداثيات الوقف بناءً على سعر الدخول الفعلي بعد انزلاق الشبكة
        if sig.action == "BUY":
            sl_h = eff_px - sl_distance
        else:
            sl_h = eff_px + sl_distance
            
        delta = abs(eff_px - sl_h)
        if delta < 1e-8: continue
        
        # إعادة تقييم حفظ الطاقة وحجم المركز النهائي
        qty = min(risk_amt / delta, max_notional / eff_px)

        # ══ [NOTIONAL CAP] ══
        qty = cap_notional(qty, eff_px)

        not_ = qty * eff_px

        if not_ < CFG.MIN_NOTIONAL: continue

        # ══ [DYNAMIC TRAIL] compute σ-scaled trail params at entry ══
        entry_fi = max(0, min(opt_ci - ad.feat_start,
                              len(ad.E_therm) - 1))
        trail_d, trail_a = compute_trail_params(ad, entry_fi)

        _has_sub_bt = (
            getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
            and ad.sub_highs is not None and ad.sub_lows is not None
            and ad.sub_per_main >= 2
        )
        open_pos[sym] = OpenPosition(
            symbol=sym, signal=sig,
            entry_px=eff_px, pos_size=qty, trail_sl=sl_h,
            entry_cap=capital, entry_ci=opt_ci,
            current_ci=(opt_ci - 1 if _has_sub_bt else opt_ci),
            slip_paid=slip_paid, opt_entry=opt_entry, tri_entry=sig.tri_val,
            trail_dist_frac=trail_d,
            trail_activate_frac=trail_a,
            sl_dist_initial=float(abs(eff_px - sl_h)),
            trail_peak_R=0.0,
            entry_sub_idx=opt_sub_idx,
            entry_is_taker=_is_entry_taker,
        )

    for sym, pos in list(open_pos.items()):
        ad = assets[sym]
        # [N6-FIX] simulate SL/TP/MaxHold on remaining bars before
        # closing at the final price. Matches live broker behaviour.
        _advance(pos, ad, len(ad.closes) - 1, partial_cb=_partial_tp,
                 opp_by_sym_ci=_opp_by_sym_ci)
        ep = ad.closes[-1]
        _close(pos, ad, ep, "EndOfData", len(ad.closes)-1)

    return trades_out, equity


# ════════════════════════════════════════════════════════════════
# § 16  المقاييس الإحصائية
# ════════════════════════════════════════════════════════════════

def compute_metrics(trades, equity, init):
    if not trades: return {'n_trades':0}
    pnls  = [t.net_pnl for t in trades]
    lrs   = [t.log_return for t in trades]
    wins  = [p for p in pnls if p>0]; loss=[p for p in pnls if p<=0]
    lw    = sum(1 for t in trades if t.liq_warn)
    opt   = sum(1 for t in trades if t.entry_optimized)
    tri_x = sum(1 for t in trades if t.exit_reason.startswith("TRI"))
    topo_x= sum(1 for t in trades if t.exit_reason.startswith("Topo"))
    eq    = np.array(equity)
    peak  = np.maximum.accumulate(eq)
    dd    = (peak-eq)/(peak+1e-12)*100
    m_lr  = float(np.mean(lrs)); s_lr=float(np.std(lrs,ddof=1))
    sh    = (m_lr/s_lr*np.sqrt(252)) if s_lr>1e-10 else 0.
    ec: Dict[str,int]={}
    for t in trades:
        k = t.exit_reason.split("=")[0] if "=" in t.exit_reason else \
            t.exit_reason.split("(")[0]
        ec[k] = ec.get(k,0)+1

    # إحصاءات التعديلات الجديدة
    avg_T_info   = float(np.mean([t.T_info_at_entry for t in trades]))
    avg_dyn_risk = float(np.mean([t.dynamic_risk_used for t in trades]))
    sell_count   = sum(1 for t in trades if t.action=="SELL")
    buy_count    = sum(1 for t in trades if t.action=="BUY")

    return {
        'mean_log_return': m_lr, 'median_log_return': float(np.median(lrs)),
        'std_log_return':  s_lr, 'n_trades': len(trades),
        'win_rate':   len(wins)/len(pnls), 'sharpe_ratio': sh,
        'profit_factor': (sum(wins)/abs(sum(loss))) if loss and wins else float('inf'),
        'avg_win':  float(np.mean(wins)) if wins else 0.,
        'avg_loss': float(np.mean(loss)) if loss else 0.,
        'initial_capital': init, 'final_capital': equity[-1],
        'total_return_pct': (equity[-1]-init)/init*100,
        'max_drawdown_pct': float(np.max(dd)),
        'max_drawdown_abs': float(np.max(peak-eq)),
        'liq_warnings': lw, 'liq_warn_pct': lw/len(trades)*100,
        'optimal_entries': opt, 'opt_entry_pct': opt/len(trades)*100,
        'tri_exits': tri_x, 'tri_exit_pct': tri_x/len(trades)*100,
        'topo_exits': topo_x, 'topo_exit_pct': topo_x/len(trades)*100,
        'total_slip': sum(t.slippage_paid for t in trades),
        'exit_distribution': ec,
        'avg_T_info': avg_T_info,
        'avg_dynamic_risk': avg_dyn_risk,
        'buy_count': buy_count, 'sell_count': sell_count,
    }


# ════════════════════════════════════════════════════════════════
# § 17  التقرير والرسوم البيانية
# ════════════════════════════════════════════════════════════════

def print_report(m, mode):
    sep = "═"*72
    print(f"\n{sep}")
    print(f"   📊  محرك التداول الثرموديناميكي الكمي v6.0  [{mode.upper()}]")
    print(f"   🌌  محرك التفرد – Singularity Engine")
    print(sep)
    if not m.get('n_trades'):
        print("   لا توجد صفقات."); return

    print(f"\n▶ المقياس الأساسي (م٦): E[ln(1+fR)] لكل صفقة")
    print(f"   متوسط  : {m['mean_log_return']:+.6f}")
    print(f"   وسيط   : {m['median_log_return']:+.6f}")
    print(f"   انحراف : {m['std_log_return']:.6f}")
    print(f"   → {'✅ حافة إيجابية' if m['mean_log_return']>0 else '❌ حافة سلبية'}")

    print(f"\n▶ إحصاءات الصفقات")
    print(f"   عدد الصفقات      : {m['n_trades']:,}")
    print(f"   شراء / بيع        : {m['buy_count']:,} / {m['sell_count']:,}")
    print(f"   نسبة النجاح      : {m['win_rate']*100:.2f}%")
    print(f"   عامل الربح (PF)  : {m['profit_factor']:.3f}")
    print(f"   متوسط الربح      : ${m['avg_win']:,.4f}")
    print(f"   متوسط الخسارة   : ${m['avg_loss']:,.4f}")
    print(f"   شارب (سنوي)      : {m['sharpe_ratio']:.3f}")
    print(f"   دخول مُحسَّن       : {m['optimal_entries']:,}  ({m['opt_entry_pct']:.1f}%)")

    print(f"\n▶ التعديلات الجديدة (v6.0)")
    print(f"   ① متوسط T_info (حرارة معلوماتية) : {m['avg_T_info']:.4f}")
    print(f"   ① متوسط المخاطرة الديناميكية     : {m['avg_dynamic_risk']*100:.3f}%")
    print(f"   ② خروج توبولوجي (Topo-Div)       : {m['topo_exits']:,}  ({m['topo_exit_pct']:.1f}%)")
    print(f"   خروج TRI مبكر                    : {m['tri_exits']:,}  ({m['tri_exit_pct']:.1f}%)")
    print(f"   انزلاق إجمالي                    : ${m['total_slip']:,.2f}")

    print(f"\n▶ رأس المال (مقياس ثانوي)")
    print(f"   ابتدائي: ${m['initial_capital']:.2f}  →  نهائي: ${m['final_capital']:,.2f}")
    print(f"   العائد الكلي     : {m['total_return_pct']:,.1f}%")
    print(f"   أقصى انخفاض     : {m['max_drawdown_pct']:.2f}%  (${m['max_drawdown_abs']:,.2f})")

    lw_pct = m['liq_warn_pct']
    wrn = "⛔ مرتفع" if lw_pct>20 else ("⚠ ملحوظ" if lw_pct>5 else "✅ معقول")
    print(f"\n▶ تحذير السيولة (م٦): {m['liq_warnings']:,} ({lw_pct:.1f}%)  {wrn}")

    print(f"\n▶ توزيع أسباب الخروج")
    for r,c in sorted(m['exit_distribution'].items(), key=lambda x:-x[1]):
        print(f"   {r:25s}: {c:7,}  ({c/m['n_trades']*100:.1f}%)")

    # ══ [FILTER REPORT] ══
    if CFG.FILTER_ENABLED and _FILTER_STATS['total_signals'] > 0:
        _tot = _FILTER_STATS['total_signals']
        _rej = _FILTER_STATS['rejected']
        _kept = _FILTER_STATS['kept']
        print(f"\n▶ فلتر الدخول (TRADE FILTER)")
        print(f"   إشارات مُنتَجة إجمالاً : {_tot:,}")
        print(f"   مقبولة                 : {_kept:,} "
              f"({_kept/max(_tot,1)*100:.1f}%)")
        print(f"   مرفوضة                 : {_rej:,} "
              f"({_rej/max(_tot,1)*100:.1f}%)")
        print(f"   ── الأصوات المُفعَّلة ──")
        print(f"   action_bias            : "
              f"{'ON' if CFG.FILTER_USE_ACTION_BIAS else 'OFF'}")
        print(f"   ema_slope              : "
              f"{'ON' if CFG.FILTER_USE_EMA_SLOPE else 'OFF'}")
        print(f"   high_atr               : "
              f"{'ON' if CFG.FILTER_USE_HIGH_ATR else 'OFF'}")
        print(f"   friction_drag          : "
              f"{'ON' if CFG.FILTER_USE_FRICTION_DRAG else 'OFF'}")
        print(f"   عدد الأصوات المطلوبة    : {CFG.FILTER_MIN_VOTES}")
        print(f"   ── أعلى أسباب الرفض ──")
        _top = sorted(_FILTER_STATS['vote_counts'].items(),
                       key=lambda x: -x[1])[:5]
        for reason, cnt in _top:
            print(f"   {reason:35s}: {cnt:6,}")
        print(f"   ── الأصوات الفردية ──")
        for vote, cnt in sorted(_FILTER_STATS['vote_singles'].items(),
                                 key=lambda x: -x[1]):
            print(f"   {vote:35s}: {cnt:6,}")

    print(f"\n{sep}\n")
    



def plot_results_v2(trades, equity, m, out="quantum_v6_results_v2.png"):
    """
    [Analytics] 24-panel comprehensive visualization.
    Replaces plot_results when ANALYTICS_EXPANDED_PNG=True.
    """
    if not trades or m.get('n_trades', 0) == 0:
        log.info("[Plot v2] no trades — skipping")
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.gridspec as gridspec
    except Exception as e:
        log.warning(f"[Plot v2] matplotlib unavailable: {e}")
        return
    
    try:
        fig = plt.figure(figsize=(32, 24), facecolor='#0d0d0d')
        gs = gridspec.GridSpec(6, 4, figure=fig, hspace=0.55, wspace=0.35)
        bk, tc, gr = '#111111', '#e0e0e0', '#2a2a2a'
        plt.rcParams.update({
            'text.color': tc, 'axes.labelcolor': tc,
            'xtick.color': tc, 'ytick.color': tc
        })
        eq = np.array(equity) if len(equity) > 0 else np.array([0])
        
        # ── Row 1: Macro ──
        ax = fig.add_subplot(gs[0, :])
        ax.semilogy(eq, c='#00e5ff', lw=0.8, alpha=0.9)
        ax.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1)
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title(
            f"Equity (Log) | {m['n_trades']:,} trades | "
            f"Final=${m.get('final_capital', 0):,.0f} | "
            f"MaxDD={m.get('max_drawdown_pct', 0):.1f}%",
            c='#00e5ff', fontsize=14, fontweight='bold')
        
        # ── Row 2 col 0: Rolling Sharpe ──
        ax = fig.add_subplot(gs[1, 0])
        lrs = [t.log_return for t in trades]
        if len(lrs) > 30:
            w = min(50, len(lrs) // 3)
            rs = pd.Series(lrs).rolling(w).apply(
                lambda x: (x.mean() / (x.std() + 1e-9)) * np.sqrt(252)
                if x.std() > 0 else 0, raw=True)
            ax.plot(rs, c='#66bb6a', lw=1)
            ax.axhline(1, c='white', ls='--', lw=0.8)
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("Rolling Sharpe", c='#66bb6a', fontsize=10)
        
        # ── Row 2 col 1: Monthly Returns ──
        ax = fig.add_subplot(gs[1, 1])
        try:
            if all(hasattr(t, 'entry_time') for t in trades):
                df_t = pd.DataFrame([
                    {'month': pd.Timestamp(t.entry_time).to_period('M'),
                     'pnl': t.net_pnl}
                    for t in trades
                ])
                monthly = df_t.groupby('month')['pnl'].sum()
                if len(monthly) > 0:
                    colors = ['#66bb6a' if x >= 0 else '#ef5350' for x in monthly.values]
                    ax.bar(range(len(monthly)), monthly.values, color=colors)
                    ax.set_xticks(range(0, len(monthly), max(1, len(monthly)//6)))
                    ax.set_xticklabels([str(m_) for m_ in monthly.index[::max(1, len(monthly)//6)]],
                                        rotation=45, fontsize=7)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("Monthly PnL", c=tc, fontsize=10)
        
        # ── Row 2 col 2: Returns Distribution ──
        ax = fig.add_subplot(gs[1, 2])
        ax.hist(lrs, bins=80, color='#ab47bc', alpha=0.7, edgecolor='none')
        ax.axvline(0, c='#ff6b6b', lw=1.5, ls='--')
        ax.axvline(m.get('mean_log_return', 0), c='#00e5ff', lw=1.5,
                    label=f"μ={m.get('mean_log_return', 0):.4f}")
        try:
            from scipy.stats import skew, kurtosis
            sk = skew(lrs); ku = kurtosis(lrs)
            ax.text(0.05, 0.95, f"Skew={sk:.2f}\nKurt={ku:.2f}",
                    transform=ax.transAxes, va='top', fontsize=8,
                    bbox=dict(boxstyle='round', fc='#1e1e1e', alpha=0.8))
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("Returns Distribution", c='#ab47bc', fontsize=10)
        ax.legend(fontsize=7, framealpha=0.3)
        
        # ── Row 2 col 3: Drawdown ──
        ax = fig.add_subplot(gs[1, 3])
        peak = np.maximum.accumulate(eq)
        dd = (peak - eq) / (peak + 1e-12) * 100
        ax.fill_between(range(len(dd)), 0, -dd, color='#ef5350', alpha=0.6)
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title(f"Drawdown (max={m.get('max_drawdown_pct', 0):.1f}%)",
                     c='#ef5350', fontsize=10)
        
        # ── Row 3 col 0: Exit Reasons ──
        ax = fig.add_subplot(gs[2, 0])
        ed = m.get('exit_distribution', {})
        if ed:
            labs = list(ed.keys()); vals = list(ed.values())
            clrs = ['#26c6da','#66bb6a','#ffa726','#ef5350','#ab47bc','#78909c','#ff7043']
            ax.pie(vals, labels=labs, autopct='%1.1f%%',
                    colors=clrs[:len(labs)], textprops={'color': tc, 'fontsize': 7})
        ax.set_title("Exit Reasons", c=tc, fontsize=10)
        
        # ── Row 3 col 1: Exit Reason × R ──
        ax = fig.add_subplot(gs[2, 1])
        try:
            by_reason = {}
            for t in trades:
                reason = t.exit_reason.split("(")[0].split("=")[0].strip()
                by_reason.setdefault(reason, []).append(t.log_return)
            reasons = sorted(by_reason.keys())
            data = [by_reason[r] for r in reasons]
            bp = ax.boxplot(data, labels=[r[:8] for r in reasons], patch_artist=True)
            for patch in bp['boxes']:
                patch.set_facecolor('#26c6da'); patch.set_alpha(0.6)
            ax.tick_params(axis='x', labelsize=7, rotation=30)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("R by Exit Reason", c='#26c6da', fontsize=10)
        
        # ── Row 3 col 2: MFE vs Realized ──
        ax = fig.add_subplot(gs[2, 2])
        try:
            mfes = [t.mfe_frac for t in trades]
            realized = [t.log_return for t in trades]
            colors = ['#66bb6a' if x > 0 else '#ef5350' for x in realized]
            ax.scatter(mfes, realized, c=colors, s=8, alpha=0.5)
            ax.axhline(0, c='white', lw=0.5, ls='--')
            max_r = max(realized) if realized else 0
            ax.plot([0, max(mfes) if mfes else 1],
                    [0, max(mfes) if mfes else 1],
                    c='yellow', lw=1, ls='--', alpha=0.5, label="100% capture")
            ax.legend(fontsize=7, framealpha=0.3)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("MFE vs Realized", c=tc, fontsize=10)
        
        # ── Row 3 col 3: Trade Duration ──
        ax = fig.add_subplot(gs[2, 3])
        try:
            durations = [t.exit_ci - t.entry_ci if hasattr(t, 'exit_ci') else 0
                          for t in trades]
            durations = [d for d in durations if d > 0]
            if durations:
                ax.hist(durations, bins=50, color='#ffa726', alpha=0.7)
                ax.axvline(np.median(durations), c='#00e5ff', lw=1.5,
                            label=f"median={np.median(durations):.0f}")
                ax.legend(fontsize=7, framealpha=0.3)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("Trade Duration (bars)", c='#ffa726', fontsize=10)
        
        # ── Row 4 col 0: PnL by Hour ──
        ax = fig.add_subplot(gs[3, 0])
        try:
            hours = {}
            for t in trades:
                if hasattr(t, 'entry_time'):
                    h = pd.Timestamp(t.entry_time).hour
                    hours.setdefault(h, []).append(t.net_pnl)
            if hours:
                hr_labels = sorted(hours.keys())
                hr_means = [np.mean(hours[h]) for h in hr_labels]
                colors = ['#66bb6a' if x > 0 else '#ef5350' for x in hr_means]
                ax.bar(hr_labels, hr_means, color=colors)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4, axis='y')
        ax.set_title("Mean PnL by Hour (UTC)", c=tc, fontsize=10)
        ax.set_xlabel("Hour", fontsize=8)
        
        # ── Row 4 col 1: PnL by DoW ──
        ax = fig.add_subplot(gs[3, 1])
        try:
            dows = {}
            for t in trades:
                if hasattr(t, 'entry_time'):
                    d = pd.Timestamp(t.entry_time).dayofweek
                    dows.setdefault(d, []).append(t.net_pnl)
            if dows:
                dow_labels = sorted(dows.keys())
                dow_means = [np.mean(dows[d]) for d in dow_labels]
                colors = ['#66bb6a' if x > 0 else '#ef5350' for x in dow_means]
                ax.bar(dow_labels, dow_means, color=colors)
                ax.set_xticks(dow_labels)
                ax.set_xticklabels(['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][:len(dow_labels)],
                                    fontsize=7)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4, axis='y')
        ax.set_title("Mean PnL by DoW", c=tc, fontsize=10)
        
        # ── Row 4 col 2: Win Rate by Score ──
        ax = fig.add_subplot(gs[3, 2])
        try:
            sg = {}
            for t in trades:
                sg.setdefault(int(t.score), []).append(1. if t.net_pnl > 0 else 0.)
            scs = sorted(sg.keys())
            wrs = [np.mean(sg[s]) * 100 for s in scs]
            cnts = [len(sg[s]) for s in scs]
            ax.bar(scs, wrs, color='#26c6da', alpha=0.8)
            for s_, w_, c_ in zip(scs, wrs, cnts):
                ax.text(s_, w_ + 1, str(c_), ha='center', fontsize=6, color=tc)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4, axis='y')
        ax.set_title("Win Rate by Score", c='#26c6da', fontsize=10)
        
        # ── Row 4 col 3: Risk-Return Scatter ──
        ax = fig.add_subplot(gs[3, 3])
        try:
            risks = [t.dynamic_risk_used * 100 for t in trades]
            rets = [t.log_return for t in trades]
            colors = ['#66bb6a' if x > 0 else '#ef5350' for x in rets]
            ax.scatter(risks, rets, c=colors, s=8, alpha=0.4)
            ax.axhline(0, c='white', lw=0.5, ls='--')
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("Risk vs Return", c=tc, fontsize=10)
        ax.set_xlabel("Risk %", fontsize=8)
        
        # ── Row 5 col 0: Top 10 Symbols ──
        ax = fig.add_subplot(gs[4, 0])
        try:
            by_sym = {}
            for t in trades:
                by_sym.setdefault(t.symbol, []).append(t.net_pnl)
            sym_pnl = {s: sum(v) for s, v in by_sym.items()}
            top10 = sorted(sym_pnl.items(), key=lambda x: -x[1])[:10]
            if top10:
                syms = [s.replace('/USDT','') for s, _ in top10]
                pnls = [p for _, p in top10]
                ax.barh(range(len(syms)), pnls, color='#66bb6a')
                ax.set_yticks(range(len(syms)))
                ax.set_yticklabels(syms, fontsize=7)
                ax.invert_yaxis()
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4, axis='x')
        ax.set_title("Top 10 Symbols", c='#66bb6a', fontsize=10)
        
        # ── Row 5 col 1: Bottom 10 Symbols ──
        ax = fig.add_subplot(gs[4, 1])
        try:
            bottom10 = sorted(sym_pnl.items(), key=lambda x: x[1])[:10]
            if bottom10:
                syms = [s.replace('/USDT','') for s, _ in bottom10]
                pnls = [p for _, p in bottom10]
                ax.barh(range(len(syms)), pnls, color='#ef5350')
                ax.set_yticks(range(len(syms)))
                ax.set_yticklabels(syms, fontsize=7)
                ax.invert_yaxis()
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4, axis='x')
        ax.set_title("Bottom 10 Symbols", c='#ef5350', fontsize=10)
        
        # ── Row 5 col 2: BUY vs SELL ──
        ax = fig.add_subplot(gs[4, 2])
        try:
            buy_pnl = [t.net_pnl for t in trades if t.action=="BUY"]
            sell_pnl = [t.net_pnl for t in trades if t.action=="SELL"]
            ax.hist(buy_pnl, bins=40, alpha=0.7, color='#66bb6a',
                    label=f'BUY n={len(buy_pnl)}')
            ax.hist(sell_pnl, bins=40, alpha=0.7, color='#ef5350',
                    label=f'SELL n={len(sell_pnl)}')
            ax.axvline(0, c='white', lw=0.5, ls='--')
            ax.legend(fontsize=7, framealpha=0.3)
        except Exception:
            pass
        ax.set_facecolor(bk); ax.grid(True, c=gr, lw=0.4)
        ax.set_title("BUY vs SELL", c=tc, fontsize=10)
        
        # ── Row 5 col 3: Consecutive Streaks ──
        ax = fig.add_subplot(gs[4, 3])
        try:
            wins_seq = []
            cur_w = cur_l = 0
            max_w = max_l = 0
            for t in trades:
                if t.net_pnl > 0:
                    cur_w += 1; cur_l = 0
                    max_w = max(max_w, cur_w)
                else:
                    cur_l += 1; cur_w = 0
                    max_l = max(max_l, cur_l)
            ax.text(0.5, 0.7, f"Max Win Streak: {max_w}", ha='center',
                    transform=ax.transAxes, fontsize=14, color='#66bb6a')
            ax.text(0.5, 0.4, f"Max Loss Streak: {max_l}", ha='center',
                    transform=ax.transAxes, fontsize=14, color='#ef5350')
            ax.text(0.5, 0.1, f"Total Trades: {len(trades)}", ha='center',
                    transform=ax.transAxes, fontsize=10, color=tc)
            ax.axis('off')
        except Exception:
            pass
        ax.set_title("Streak Analysis", c=tc, fontsize=10)
        
        # ── Row 6: Summary stats ──
        ax = fig.add_subplot(gs[5, :])
        ax.axis('off'); ax.set_facecolor(bk)
        summ = (
            f"═══ PERFORMANCE ═══\n"
            f"E[ln]={m.get('mean_log_return', 0):+.5f}  |  "
            f"Median={m.get('median_log_return', 0):+.5f}  |  "
            f"σ={m.get('std_log_return', 0):.5f}\n"
            f"PF={m.get('profit_factor', 0):.3f}  |  "
            f"Sharpe={m.get('sharpe_ratio', 0):.3f}  |  "
            f"WinRate={m.get('win_rate', 0)*100:.2f}%\n"
            f"Final=${m.get('final_capital', 0):,.0f}  |  "
            f"Return={m.get('total_return_pct', 0):,.0f}%  |  "
            f"MaxDD={m.get('max_drawdown_pct', 0):.2f}%\n"
            f"\n═══ EXITS ═══\n"
            f"{', '.join(f'{k}={v}' for k, v in list(m.get('exit_distribution', {}).items())[:8])}\n"
            f"\n═══ CONTEXT ═══\n"
            f"Avg T_info={m.get('avg_T_info', 0):.3f}  |  "
            f"Avg Risk={m.get('avg_dynamic_risk', 0)*100:.3f}%\n"
            f"BUY={m.get('buy_count', 0)}  |  SELL={m.get('sell_count', 0)}  |  "
            f"LiqWarns={m.get('liq_warnings', 0)} ({m.get('liq_warn_pct', 0):.1f}%)\n"
        )
        ax.text(0.02, 0.98, summ, transform=ax.transAxes, va='top',
                color=tc, fontsize=9, fontfamily='monospace',
                bbox=dict(boxstyle='round', fc='#1e1e1e', alpha=0.9))
        
        fig.suptitle(
            f"QTT Analytics Report — {m.get('n_trades', 0):,} trades | "
            f"E[ln]={m.get('mean_log_return', 0):+.5f} | "
            f"PF={m.get('profit_factor', 0):.2f}",
            color='#00e5ff', fontsize=16, fontweight='bold', y=0.998)
        
        plt.savefig(out, dpi=110, bbox_inches='tight',
                    facecolor='#0d0d0d', edgecolor='none')
        plt.close(fig)
        log.info(f"📊 Analytics PNG v2: {out}")
    except Exception as e:
        log.warning(f"[Plot v2] failed: {e}")
        try:
            plt.close('all')
        except Exception:
            pass

# ═══════════════════════════════════════════════════════════════


def plot_results(trades, equity, m, out="quantum_v6_results.png"):
    if not trades or m.get('n_trades', 0) == 0:
        log.info("[Plot] no trades — skipping plot generation")
        return
    fig = plt.figure(figsize=(20,14), facecolor='#0d0d0d')
    gs  = gridspec.GridSpec(3,4, figure=fig, hspace=0.45, wspace=0.38)
    bk,tc,gr = '#111111','#e0e0e0','#2a2a2a'
    plt.rcParams.update({'text.color':tc,'axes.labelcolor':tc,
                         'xtick.color':tc,'ytick.color':tc})
    eq = np.array(equity)

    # منحنى الأسهم (عرض كامل)
    ax1 = fig.add_subplot(gs[0,:])
    ax1.semilogy(eq, c='#00e5ff', lw=0.7, alpha=0.9)
    ax1.fill_between(range(len(eq)), CFG.INITIAL_CAPITAL, eq,
                     where=eq>=CFG.INITIAL_CAPITAL, color='#00e5ff', alpha=0.08)
    ax1.axhline(CFG.INITIAL_CAPITAL, c='#ff6b6b', ls='--', lw=1.)
    ax1.set_facecolor(bk); ax1.grid(True,c=gr,lw=0.4)
    ax1.set_title(
        f"منحنى الأسهم (Log) | v6.0 Singularity Engine | "
        f"{m['n_trades']:,} صفقة | MaxDD={m['max_drawdown_pct']:.1f}%",
        c='#00e5ff', fontsize=11)

    # توزيع ln(1+fR)
    ax2 = fig.add_subplot(gs[1,0])
    lrs=[t.log_return for t in trades]
    ax2.hist(lrs,bins=80,color='#ab47bc',alpha=0.7,edgecolor='none')
    ax2.axvline(0,c='#ff6b6b',lw=1.5,ls='--')
    ax2.axvline(m['mean_log_return'],c='#00e5ff',lw=1.5,
                label=f"μ={m['mean_log_return']:.5f}")
    ax2.set_facecolor(bk); ax2.grid(True,c=gr,lw=0.4)
    ax2.set_title("توزيع ln(1+fR)",c='#ab47bc',fontsize=10)
    ax2.legend(fontsize=8,framealpha=0.3)

    # Drawdown
    ax3 = fig.add_subplot(gs[1,1])
    peak=np.maximum.accumulate(eq); dd=(peak-eq)/(peak+1e-12)*100
    ax3.fill_between(range(len(dd)),0,-dd,color='#ef5350',alpha=0.6)
    ax3.set_facecolor(bk); ax3.grid(True,c=gr,lw=0.4)
    ax3.set_title(f"Drawdown (max={m['max_drawdown_pct']:.1f}%)",c='#ef5350',fontsize=10)

    # ① توزيع T_info (درجة الحرارة المعلوماتية)
    ax4 = fig.add_subplot(gs[1,2])
    T_wins = [t.T_info_at_entry for t in trades if t.net_pnl>0]
    T_loss = [t.T_info_at_entry for t in trades if t.net_pnl<=0]
    ax4.hist(T_wins, bins=40, alpha=0.7, color='#66bb6a', label='رابحة')
    ax4.hist(T_loss, bins=40, alpha=0.7, color='#ef5350', label='خاسرة')
    ax4.axvline(m['avg_T_info'], c='#00e5ff', lw=1.5, label=f"μ={m['avg_T_info']:.3f}")
    ax4.set_facecolor(bk); ax4.grid(True,c=gr,lw=0.4)
    ax4.set_title("① T_info عند الدخول (Boltzmann)",c='#66bb6a',fontsize=10)
    ax4.legend(fontsize=7,framealpha=0.3)

    # أسباب الخروج
    ax5 = fig.add_subplot(gs[1,3])
    labs=list(m['exit_distribution'].keys()); vals=list(m['exit_distribution'].values())
    clrs=['#26c6da','#66bb6a','#ffa726','#ef5350','#ab47bc','#78909c','#ff7043']
    ax5.pie(vals,labels=labs,autopct='%1.1f%%',colors=clrs[:len(labs)],textprops={'color':tc,'fontsize':8})
    ax5.set_title("② أسباب الخروج",c=tc,fontsize=10)

    # BUY vs SELL
    ax6 = fig.add_subplot(gs[2,0])
    buy_pnl  = [t.net_pnl for t in trades if t.action=="BUY"]
    sell_pnl = [t.net_pnl for t in trades if t.action=="SELL"]
    ax6.hist(buy_pnl,  bins=50, alpha=0.7, color='#66bb6a', label=f'BUY  n={len(buy_pnl)}')
    ax6.hist(sell_pnl, bins=50, alpha=0.7, color='#ef5350', label=f'SELL n={len(sell_pnl)}')
    ax6.axvline(0,c='white',lw=1.,ls='--')
    ax6.set_facecolor(bk); ax6.grid(True,c=gr,lw=0.4)
    ax6.set_title("④ BUY vs SELL (Λ-bias)",c=tc,fontsize=10)
    ax6.legend(fontsize=8,framealpha=0.3)

    # نجاح حسب Score
    ax7 = fig.add_subplot(gs[2,1])
    sg={}
    for t in trades: sg.setdefault(int(t.score),[]).append(1. if t.net_pnl>0 else 0.)
    scs=sorted(sg.keys()); wrs=[np.mean(sg[s])*100 for s in scs]; cnts=[len(sg[s]) for s in scs]
    ax7.bar(scs,wrs,color='#26c6da',alpha=0.8)
    ax7.set_facecolor(bk); ax7.grid(True,c=gr,lw=0.4,axis='y')
    ax7.set_title("نجاح حسب Score",c='#26c6da',fontsize=10)
    for s,w,c in zip(scs,wrs,cnts): ax7.text(s,w+.5,f"{c}",ha='center',fontsize=7,color=tc)

    # توزيع المخاطرة الديناميكية
    ax8 = fig.add_subplot(gs[2,2])
    dr_vals = [t.dynamic_risk_used*100 for t in trades]
    ax8.hist(dr_vals, bins=50, color='#ffa726', alpha=0.8, edgecolor='none')
    ax8.axvline(CFG.BASE_RISK*100, c='#ff6b6b', lw=1.5, ls='--', label=f'Base={CFG.BASE_RISK*100}%')
    ax8.set_facecolor(bk); ax8.grid(True,c=gr,lw=0.4)
    ax8.set_title("① توزيع f*(T) الديناميكي",c='#ffa726',fontsize=10)
    ax8.legend(fontsize=8,framealpha=0.3)

    # ملخص إحصائي
    ax9 = fig.add_subplot(gs[2,3]); ax9.axis('off'); ax9.set_facecolor(bk)
    summ=(f"صفقات: {m['n_trades']:,}\n"
          f"نجاح:  {m['win_rate']*100:.1f}%\n"
          f"PF:    {m['profit_factor']:.2f}\n"
          f"Sharpe:{m['sharpe_ratio']:.2f}\n"
          f"MaxDD: {m['max_drawdown_pct']:.1f}%\n"
          f"Topo:  {m['topo_exit_pct']:.1f}%\n"
          f"TRI:   {m['tri_exit_pct']:.1f}%\n"
          f"Opt:   {m['opt_entry_pct']:.1f}%\n"
          f"T_avg: {m['avg_T_info']:.3f}\n"
          f"r_avg: {m['avg_dynamic_risk']*100:.3f}%\n"
          f"Slip:  ${m['total_slip']:,.0f}")
    ax9.text(0.05,0.95,summ,transform=ax9.transAxes,va='top',color=tc,fontsize=9,
             fontfamily='monospace',
             bbox=dict(boxstyle='round',fc='#1e1e1e',alpha=0.85))
    plt.savefig(out,dpi=150,bbox_inches='tight',facecolor='#0d0d0d',edgecolor='none')
    log.info(f"📊 {out}")


# ════════════════════════════════════════════════════════════════
# § 18  وضع الباك-تيست
# ════════════════════════════════════════════════════════════════

# ════════════════════════════════════════════════════════════════
# § 17.5  Level-1 Performance: Parallelism + AssetData Cache
# ════════════════════════════════════════════════════════════════

_ASSET_CACHE_DIR = "asset_cache"
os.makedirs(_ASSET_CACHE_DIR, exist_ok=True)


def _asset_cache_key(sym: str, timeframe: str, df, cfg) -> Optional[str]:
    """
    Fingerprint: dataset identity + relevant CFG params that affect AssetData.
    If any of these change, the cache is invalidated.
    """
    n = len(df)
    if n == 0:
        return None
    try:
        first_ts = int(df.index[0].value)
        last_ts = int(df.index[-1].value)
        first_c = float(df['Close'].iloc[0])
        last_c = float(df['Close'].iloc[-1])
    except Exception:
        return None

    cfg_sig = (
        f"N={cfg.N}|W={cfg.W}|K={cfg.K}|"
        f"KMIN={cfg.K_MIN}|KMAX={cfg.K_MAX}|"
        f"KQ={cfg.KQUANT_ALPHA}|TRAIN={cfg.TRAIN_FRACTION}|"
        f"LEVBASE={cfg.LEVERAGE_BASE}|LEVMIN={cfg.LEVERAGE_MIN}|"
        f"LEVMAX={cfg.LEVERAGE_MAX}"
    )
    raw = (f"{sym}|{timeframe}|{n}|{first_ts}|{last_ts}|"
           f"{first_c:.6f}|{last_c:.6f}|{cfg_sig}")
    return hashlib.md5(raw.encode()).hexdigest()[:16]


def _asset_cache_path(sym: str, timeframe: str, key: str) -> str:
    safe = sym.replace('/', '_')
    return os.path.join(_ASSET_CACHE_DIR, f"{safe}_{timeframe}_{key}.pkl")


def _load_asset_cache(sym: str, timeframe: str, df, cfg) -> Optional[AssetData]:
    if not cfg.ASSET_CACHE_ENABLED:
        return None
    key = _asset_cache_key(sym, timeframe, df, cfg)
    if key is None:
        return None
    path = _asset_cache_path(sym, timeframe, key)
    if not os.path.exists(path):
        return None
    try:
        with open(path, 'rb') as f:
            ad = pickle.load(f)
        # Light validation
        if not hasattr(ad, 'score') or len(ad.closes) != len(df):
            return None
        return ad
    except Exception as e:
        log.warning(f"[Cache] load failed {sym}: {e}")
        return None


def _save_asset_cache(sym: str, timeframe: str, df, ad, cfg) -> None:
    if not cfg.ASSET_CACHE_ENABLED or ad is None:
        return
    key = _asset_cache_key(sym, timeframe, df, cfg)
    if key is None:
        return
    path = _asset_cache_path(sym, timeframe, key)
    try:
        with open(path, 'wb') as f:
            pickle.dump(ad, f, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as e:
        log.warning(f"[Cache] save failed {sym}: {e}")


def _worker_init(cfg_dict: Dict) -> None:
    """Re-apply CFG overrides in child process (no-op on fork)."""
    failed = 0
    for k, v in cfg_dict.items():
        try:
            setattr(CFG, k, v)
        except Exception as e:
            log.debug(f"[Worker] setattr {k} failed: {e}")
            failed += 1
    if failed > 0:
        log.warning(f"[Worker] {failed}/{len(cfg_dict)} CFG fields not applied")


def _process_asset_worker(args):
    """
    Top-level worker for ProcessPoolExecutor.
    Returns: (sym, AssetData | None, err | None, source ∈ {'cache','computed'})
    """
    # [SUB-BARS] args now carries an optional sub_df (may be None)
    if len(args) == 6:
        sym, df, cap, timeframe, cfg_dict, sub_df = args
    else:
        sym, df, cap, timeframe, cfg_dict = args
        sub_df = None

    # Restore CFG in child (needed for spawn/forkserver; harmless on fork)
    failed = 0
    for k, v in cfg_dict.items():
        try:
            setattr(CFG, k, v)
        except Exception as e:
            log.debug(f"[Worker:{sym}] setattr {k} failed: {e}")
            failed += 1
    if failed > 0:
        log.warning(f"[Worker:{sym}] {failed} CFG fields not applied")

    # 1. Try cache
    ad = _load_asset_cache(sym, timeframe, df, CFG)
    if ad is not None:
        return (sym, ad, None, 'cache')

    # 2. Compute fresh
    try:
        ad = process_asset(sym, df, current_capital=cap, sub_df=sub_df)
    except Exception as e:
        import traceback
        return (sym, None, f"{type(e).__name__}: {e}\n{traceback.format_exc()}", 'error')

    # 3. Save to cache
    if ad is not None:
        _save_asset_cache(sym, timeframe, df, ad, CFG)

    return (sym, ad, None, 'computed')

# ════════════════════════════════════════════════════════════════
# § 17.7  ML Filter (Optional)
# ════════════════════════════════════════════════════════════════

_ML_MODEL = None
_ML_SCALER = None
_ML_FEATURE_NAMES: List[str] = []

def _load_ml_filter() -> bool:
    """Load model from disk. Called once at startup when enabled."""
    global _ML_MODEL, _ML_SCALER, _ML_FEATURE_NAMES
    path = CFG.ML_FILTER_MODEL_PATH
    if not os.path.exists(path):
        log.error(f"[ML] model file not found: {path}")
        return False
    try:
        with open(path, 'rb') as f:
            payload = pickle.load(f)
        _ML_MODEL = payload['model']
        _ML_SCALER = payload['scaler']
        _ML_FEATURE_NAMES = payload.get('features', [])
        # Accept 52 (v5) or 92 (v6, sequence-aware). Set expected count globally.
        global _ML_EXPECTED_N
        n_model = len(_ML_FEATURE_NAMES)
        if n_model not in (52, 92):
            log.error(f"[ML] Unsupported feature count: {n_model} "
                      f"(expected 52 or 92)")
            return False
        _ML_EXPECTED_N = n_model
        log.info(f"[ML] Model expects {_ML_EXPECTED_N} features")

        md = payload.get('metadata', {})
        log.info(f"[ML] Loaded model: AUC_test={md.get('auc_test', '?'):.4f}, "
                 f"threshold={payload.get('threshold', '?'):.3f}, "
                 f"reject_rate(train)={md.get('reject_rate', '?')}")
        # If user didn't override, use model's recommended threshold
        if 'threshold' in payload:
            CFG.ML_FILTER_THRESHOLD = float(payload['threshold'])
        return True
    except Exception as e:
        log.error(f"[ML] load failed: {e}")
        return False


# ══ [Sequence Learning — v6] ══
ML_SEQ_WINDOW = 20
ML_SEQ_CORE = [
    "ret_24h", "rvol_1h", "rvol_24h", "tf_agreement", "trend_1h",
    "candle_body_ratio", "upper_wick_ratio", "volume_z_20",
    "range_position_20", "atr_percentile",
]


def _extract_ml_features_v5(sig, ad) -> np.ndarray:
    """52-feature base extractor (identical to ml_filter_trainer_v5)."""
    ci = sig.close_idx
    fi = sig.feat_idx
    try:
        ts = sig.timestamp
        hour = ts.hour; minute = ts.minute; dow = ts.dayofweek
        hour_sin = float(np.sin(2 * np.pi * hour / 24))
        hour_cos = float(np.cos(2 * np.pi * hour / 24))
        dow_sin = float(np.sin(2 * np.pi * dow / 7))
        dow_cos = float(np.cos(2 * np.pi * dow / 7))
        is_weekend = 1.0 if dow >= 5 else 0.0
        minutes_to_funding = (480 - ((hour * 60 + minute) % 480)) / 480.0

        closes = ad.closes; highs = ad.highs; lows = ad.lows; vols = ad.volumes
        opens_arr = getattr(ad, 'opens', None)
        if opens_arr is None:
            opens_arr = np.empty_like(closes)
            opens_arr[0] = closes[0]; opens_arr[1:] = closes[:-1]

        p_now = float(closes[ci]); o_now = float(opens_arr[ci])
        h_now = float(highs[ci]); l_now = float(lows[ci]); v_now = float(vols[ci])

        ret_24h = (p_now - float(closes[ci-24])) / max(float(closes[ci-24]),1e-12) if ci>=24 else 0.0
        ret_1h  = (p_now - float(closes[ci-1]))  / max(float(closes[ci-1]),1e-12)  if ci>=1  else 0.0

        def _rvol(window):
            if ci < window+1: return 0.0
            w = closes[ci-window: ci+1]
            lr = np.diff(np.log(np.maximum(w, 1e-12)))
            return float(np.std(lr))
        rvol_1h = _rvol(20); rvol_24h = _rvol(100)

        ema200_val = float(ad.ema200[ci]) if ci < len(ad.ema200) else p_now
        dist_ema = (p_now - ema200_val) / max(ema200_val, 1e-12)

        if ci >= 50:
            vw = vols[ci-50: ci+1]
            vm = float(np.mean(vw)); vs = float(np.std(vw)) + 1e-12
            vol_z = (v_now - vm) / vs
        else:
            vol_z = 0.0

        rng = h_now - l_now
        if rng > 1e-12:
            candle_body_ratio = abs(p_now - o_now) / rng
            upper_wick_ratio  = (h_now - max(o_now, p_now)) / rng
            lower_wick_ratio  = (min(o_now, p_now) - l_now) / rng
        else:
            candle_body_ratio = upper_wick_ratio = lower_wick_ratio = 0.0

        consec = 0
        if ci >= 1:
            sgn0 = 1 if p_now > o_now else (-1 if p_now < o_now else 0)
            for k in range(1, min(6, ci+1)):
                c_ = closes[ci-k]; o_ = opens_arr[ci-k]
                sg_ = 1 if c_ > o_ else (-1 if c_ < o_ else 0)
                if sg_ == sgn0 and sgn0 != 0: consec += 1
                else: break
        consecutive_same_dir = float(consec)

        candle_dir_agrees = 1.0 if ((p_now > o_now and sig.action=="BUY") or
                                    (p_now < o_now and sig.action=="SELL")) else 0.0

        # ══ NOTE: Names reflect INTENDED horizons at 1m timeframe ══
        # At 1h (default), these represent: 60h=2.5d, 240h=10d, 1440h=60d.
        # The features are internally consistent (same computation) regardless
        # of the actual timeframe; only the semantic meaning of the names shifts.
        # ═══════════════════════════════════════════════════════════
        trend_1h = np.sign(closes[ci] - closes[ci - 60]) if ci >= 60 else 0.0
        trend_4h = np.sign(closes[ci] - closes[ci - 240]) if ci >= 240 else 0.0
        trend_1d = np.sign(closes[ci] - closes[ci - 1440]) if ci >= 1440 else 0.0
        sig_dir  = 1 if sig.action=="BUY" else -1
        tf_agreement = (float(np.sign(trend_1h)==sig_dir) +
                        float(np.sign(trend_4h)==sig_dir) +
                        float(np.sign(trend_1d)==sig_dir)) / 3.0

        if ci >= 20:
            v20 = vols[ci-20: ci+1]
            vm20 = float(np.mean(v20)); vs20 = float(np.std(v20)) + 1e-12
            volume_z_20 = (v_now - vm20) / vs20
            x = np.arange(len(v20), dtype=np.float64); xm = x.mean(); ym = float(np.mean(v20))
            num = float(np.sum((x-xm)*(v20-ym))); den = float(np.sum((x-xm)**2)) + 1e-12
            volume_slope_20 = num / den / (vm20 + 1e-12)
            if len(v20) >= 3:
                w = closes[ci-20: ci+1]
                absr = np.abs(np.diff(np.log(np.maximum(w, 1e-12))))
                vv = vols[ci-19: ci+1]
                if len(absr)==len(vv) and len(vv)>=3:
                    m1 = absr.mean(); m2 = float(np.mean(vv))
                    num2 = np.sum((absr-m1)*(vv-m2))
                    den2 = np.sqrt(np.sum((absr-m1)**2)*np.sum((vv-m2)**2)) + 1e-12
                    volume_price_corr_20 = float(num2/den2)
                else:
                    volume_price_corr_20 = 0.0
            else:
                volume_price_corr_20 = 0.0
        else:
            volume_z_20 = volume_slope_20 = volume_price_corr_20 = 0.0

        volume_ratio_50 = (v_now / (float(np.mean(vols[ci-50: ci+1])) + 1e-12)
                           if ci>=50 else 1.0)

        if ci >= 20:
            h20 = float(np.max(highs[ci-20: ci+1]))
            l20 = float(np.min(lows[ci-20: ci+1]))
            range_position_20 = (p_now - l20) / (h20 - l20 + 1e-12)
            dist_from_20_high = (p_now - h20) / p_now
            dist_from_20_low  = (p_now - l20) / p_now
        else:
            range_position_20 = 0.5; dist_from_20_high = dist_from_20_low = 0.0

        if ci >= 100:
            atr_window = ad.atr14[ci-100: ci+1]
            atr_percentile = float(np.mean(atr_window <= ad.atr14[ci]))
        else:
            atr_percentile = 0.5

        if ci >= 80:
            sig_w = 20; vovs = []
            for k in range(60):
                ii = ci - k
                if ii - sig_w < 0: break
                ww = closes[ii-sig_w: ii+1]
                lrw = np.diff(np.log(np.maximum(ww, 1e-12)))
                vovs.append(np.std(lrw))
            vol_of_vol = float(np.std(vovs)) if len(vovs) >= 5 else 0.0
        else:
            vol_of_vol = 0.0

        range_expansion = (h_now - l_now) / (float(ad.atr14[ci]) + 1e-12)

        v = np.array([
            float(sig.score), float(np.log1p(max(sig.score, 0.0))),
            float(sig.T_info_val), float(sig.dyn_sl_factor), float(sig.dynamic_risk),
            1.0 if sig.action=="BUY" else 0.0,
            float(ad.geodesic_accel[fi]), float(ad.friction[fi]),
            float(ad.gauge_force[fi]), float(ad.delta_gap[fi]),
            float(np.log1p(max(ad.V[fi], 0.0))), float(-ad.C[fi]),
            float(ad.dH[fi]), float(ad.dF[fi]),
            float(sig.atr / max(sig.price, 1e-12)),
            float(ad.adv_usd[ci] / max(ad.closes[ci], 1e-12)),
            float(hour), float(sig.tri_val),
            hour_sin, hour_cos, float(dow), is_weekend,
            float(ret_24h), float(ret_1h), float(rvol_1h), float(rvol_24h),
            float(dist_ema), float(vol_z),
            float(candle_body_ratio), float(upper_wick_ratio), float(lower_wick_ratio),
            float(consecutive_same_dir), float(candle_dir_agrees),
            float(trend_1h), float(trend_4h), float(trend_1d), float(tf_agreement),
            float(volume_z_20), float(volume_slope_20), float(volume_price_corr_20),
            float(volume_ratio_50),
            hour_sin, hour_cos, dow_sin, dow_cos, float(minutes_to_funding),
            float(range_position_20), float(dist_from_20_high), float(dist_from_20_low),
            float(atr_percentile), float(vol_of_vol), float(range_expansion),
        ], dtype=np.float64)
    except Exception:
        return np.zeros(52, dtype=np.float64)
    if not np.all(np.isfinite(v)):
        v = np.where(np.isfinite(v), v, 0.0)
    return v


def _ml_core_at(ad, sig, name: str, idx: int) -> float:
    """Compute a single core feature at arbitrary candle index `idx`."""
    closes = ad.closes; highs = ad.highs; lows = ad.lows; vols = ad.volumes
    try:
        n = len(closes)
        if idx < 0 or idx >= n: return 0.0
        if name == "ret_24h":
            if idx < 24: return 0.0
            return (closes[idx]-closes[idx-24]) / max(closes[idx-24], 1e-12)
        if name == "rvol_1h":
            if idx < 21: return 0.0
            w = closes[idx-20: idx+1]
            return float(np.std(np.diff(np.log(np.maximum(w, 1e-12)))))
        if name == "rvol_24h":
            if idx < 101: return 0.0
            w = closes[idx-100: idx+1]
            return float(np.std(np.diff(np.log(np.maximum(w, 1e-12)))))
        if name == "trend_1h":
            if idx < 60: return 0.0
            return float(np.sign(closes[idx]-closes[idx-60]))
        if name == "tf_agreement":
            t1  = np.sign(closes[idx]-closes[idx-60])   if idx>=60   else 0
            t4  = np.sign(closes[idx]-closes[idx-240])  if idx>=240  else 0
            t1d = np.sign(closes[idx]-closes[idx-1440]) if idx>=1440 else 0
            sd  = 1 if sig.action=="BUY" else -1
            return (float(np.sign(t1)==sd) + float(np.sign(t4)==sd) +
                    float(np.sign(t1d)==sd)) / 3.0
        if name == "candle_body_ratio":
            rng = highs[idx] - lows[idx]
            if rng < 1e-12: return 0.0
            o_ = closes[idx-1] if idx>0 else closes[idx]
            return abs(closes[idx]-o_) / rng
        if name == "upper_wick_ratio":
            rng = highs[idx] - lows[idx]
            if rng < 1e-12: return 0.0
            o_ = closes[idx-1] if idx>0 else closes[idx]
            return (highs[idx] - max(o_, closes[idx])) / rng
        if name == "volume_z_20":
            if idx < 20: return 0.0
            vw = vols[idx-20: idx+1]
            vm = float(np.mean(vw)); vs = float(np.std(vw)) + 1e-12
            return (float(vols[idx])-vm) / vs
        if name == "range_position_20":
            if idx < 20: return 0.5
            h20 = float(np.max(highs[idx-20: idx+1]))
            l20 = float(np.min(lows[idx-20: idx+1]))
            return (float(closes[idx])-l20) / (h20-l20+1e-12)
        if name == "atr_percentile":
            if idx < 100 or idx >= len(ad.atr14): return 0.5
            w = ad.atr14[idx-100: idx+1]
            return float(np.mean(w <= ad.atr14[idx]))
    except Exception:
        return 0.0
    return 0.0


def _ml_seq_stats(ad, sig, name: str, ci: int, W: int):
    if ci < W:
        return 0.0, 0.0, 0.0, 0.0
    vals = np.array([_ml_core_at(ad, sig, name, ci-k) for k in range(W-1, -1, -1)],
                    dtype=np.float64)
    vals = np.where(np.isfinite(vals), vals, 0.0)
    m = float(np.mean(vals)); sd = float(np.std(vals)); last = float(vals[-1])
    x = np.arange(W, dtype=np.float64); xm = x.mean()
    num = float(np.sum((x-xm)*(vals-m)))
    den = float(np.sum((x-xm)**2)) + 1e-12
    slope = num / den
    return m, sd, slope, last


def _extract_ml_features_v6(sig, ad) -> np.ndarray:
    """92-feature: 52 base + 40 sequence."""
    base = _extract_ml_features_v5(sig, ad)
    ci = sig.close_idx
    parts = []
    for name in ML_SEQ_CORE:
        parts.extend(_ml_seq_stats(ad, sig, name, ci, ML_SEQ_WINDOW))
    seq = np.array(parts, dtype=np.float64)
    v = np.concatenate([base, seq])
    if not np.all(np.isfinite(v)):
        v = np.where(np.isfinite(v), v, 0.0)
    return v


# Global: model's expected feature count (set at load time)
_ML_EXPECTED_N = 52


def _extract_ml_features(sig, ad) -> np.ndarray:
    """Dispatcher: always returns 92. Caller slices to model size."""
    return _extract_ml_features_v6(sig, ad)


# ════════════════════════════════════════════════════════════════
# § 17.75  Rule-Based Filter (no ML)
# ════════════════════════════════════════════════════════════════

_RULE_THRESHOLDS: Dict = {}   # {feature: (q33, q66)} — computed at startup


def compute_rule_thresholds(assets) -> None:
    """
    Compute global quantiles from all signals across all assets.
    Called once before backtest/live starts.
    """
    global _RULE_THRESHOLDS
    if not CFG.RULE_FILTER_ENABLED:
        return

    rvol24_vals = []
    dist_high_vals = []
    tf_std_vals = []
    range_pos_vals = []

    for sym, ad in assets.items():
        # rvol_24h at each valid signal time isn't computable here without sigs.
        # Instead use the whole distribution across the asset's history.
        # This is a proxy; in production use signal-time values.
        try:
            closes = ad.closes
            n = len(closes)
            if n < 120:
                continue
            # [PARITY-PATCH v1] sample strictly from training window (no future leakage)
            _end_ci_rt = n
            if getattr(CFG, 'PARITY_STRICT_BACKTEST', True):
                _t_lim = int(getattr(ad, 'feat_start', 0)) + int(getattr(ad, 'train_end', n))
                if _t_lim >= 120:
                    _end_ci_rt = min(n, _t_lim)
            for ci in range(100, _end_ci_rt, 10):
                w = closes[ci-100: ci+1]
                lr = np.diff(np.log(np.maximum(w, 1e-12)))
                rvol24_vals.append(float(np.std(lr)))
                h20 = float(np.max(ad.highs[ci-20: ci+1]))
                dist_high_vals.append((float(closes[ci]) - h20) / float(closes[ci]))
                # tf_agreement std proxy: rolling std of trend sign over 20 bars
                sigs_20 = []
                for k in range(20):
                    ii = ci - k
                    if ii < 60:
                        break
                    sigs_20.append(np.sign(closes[ii] - closes[ii-60]))
                if len(sigs_20) >= 5:
                    tf_std_vals.append(float(np.std(sigs_20)))
                l20 = float(np.min(ad.lows[ci-20: ci+1]))
                h20b = float(np.max(ad.highs[ci-20: ci+1]))
                range_pos_vals.append((float(closes[ci]) - l20) / (h20b - l20 + 1e-12))
        except Exception:
            continue

    def _q(arr, p):
        if not arr:
            return 0.0
        return float(np.quantile(np.asarray(arr, dtype=np.float64), p))

    _RULE_THRESHOLDS = {
        'rvol24': (_q(rvol24_vals, CFG.RULE_REJECT_RVOL24_PCT), None),
        'dist_high': (None, _q(dist_high_vals, CFG.RULE_REJECT_DIST_HIGH_PCT)),
        'tf_std': (None, _q(tf_std_vals, CFG.RULE_REJECT_TF_STD_PCT)),
        'range_pos': (None, _q(range_pos_vals, CFG.RULE_REJECT_RANGE_POS_PCT)),
    }
    log.info(f"[RuleFilter] thresholds: "
             f"rvol24_q33={_RULE_THRESHOLDS['rvol24'][0]:.5f}, "
             f"dist_high_q66={_RULE_THRESHOLDS['dist_high'][1]:.5f}, "
             f"tf_std_q66={_RULE_THRESHOLDS['tf_std'][1]:.3f}, "
             f"range_pos_q66={_RULE_THRESHOLDS['range_pos'][1]:.3f}")


def _rule_compute_features(sig, ad):
    """Compute the 4 rule-features at signal time."""
    ci = sig.close_idx
    closes = ad.closes; highs = ad.highs; lows = ad.lows
    try:
        # C1: rvol_24h
        if ci < 101:
            rvol24 = 0.0
        else:
            w = closes[ci-100: ci+1]
            rvol24 = float(np.std(np.diff(np.log(np.maximum(w, 1e-12)))))

        # C2: dist from 20-high
        if ci < 20:
            dist_high = 0.0
        else:
            h20 = float(np.max(highs[ci-20: ci+1]))
            dist_high = (float(closes[ci]) - h20) / max(float(closes[ci]), 1e-12)

        # C3: tf_agreement std (over 20 bars)
        sigs_20 = []
        for k in range(20):
            ii = ci - k
            if ii < 60:
                break
            sigs_20.append(np.sign(closes[ii] - closes[ii-60]))
        tf_std = float(np.std(sigs_20)) if len(sigs_20) >= 5 else 0.0

        # C4: range position
        if ci < 20:
            range_pos = 0.5
        else:
            h20b = float(np.max(highs[ci-20: ci+1]))
            l20 = float(np.min(lows[ci-20: ci+1]))
            range_pos = (float(closes[ci]) - l20) / (h20b - l20 + 1e-12)

        return rvol24, dist_high, tf_std, range_pos
    except Exception:
        return 0.0, 0.0, 0.0, 0.5


def _rule_count_matches(sig, ad) -> int:
    """Count how many failure rules match."""
    if not _RULE_THRESHOLDS:
        return 0
    rvol24, dist_high, tf_std, range_pos = _rule_compute_features(sig, ad)
    rvol24_q33 = _RULE_THRESHOLDS['rvol24'][0]
    dist_high_q66 = _RULE_THRESHOLDS['dist_high'][1]
    tf_std_q66 = _RULE_THRESHOLDS['tf_std'][1]
    range_pos_q66 = _RULE_THRESHOLDS['range_pos'][1]

    count = 0
    if rvol24_q33 is not None and rvol24 < rvol24_q33: count += 1
    if dist_high_q66 is not None and dist_high > dist_high_q66: count += 1
    if tf_std_q66 is not None and tf_std > tf_std_q66: count += 1
    if range_pos_q66 is not None and range_pos > range_pos_q66: count += 1
    return count


def filter_signals_rules(signals, assets) -> List:
    """
    Rule-based filter. No ML.
    Rejects signals where >= RULE_MIN_SCORE failure rules match.
    """
    if not CFG.RULE_FILTER_ENABLED or not _RULE_THRESHOLDS:
        return signals

    kept = []
    rejected = 0
    for sig in signals:
        ad = assets.get(sig.symbol)
        if ad is None:
            kept.append(sig)
            continue
        try:
            n_match = _rule_count_matches(sig, ad)
        except Exception:
            kept.append(sig)
            continue
        if n_match >= CFG.RULE_MIN_SCORE:
            rejected += 1
            continue
        kept.append(sig)

    total = len(signals)
    pct = 100.0 * rejected / max(total, 1)
    log.info(f"[RuleFilter] kept={len(kept)}, rejected={rejected} "
             f"({pct:.1f}%) @ min_score={CFG.RULE_MIN_SCORE}")
    return kept

def filter_signals_ml(signals, assets):
    """
    Optional ML filter. If disabled or model missing → no-op (returns all signals).
    Rejects signals with P_win < CFG.ML_FILTER_THRESHOLD.
    """
    if not CFG.ML_FILTER_ENABLED or _ML_MODEL is None or _ML_SCALER is None:
        return signals

    kept, rejected = [], 0
    for sig in signals:
        ad = assets.get(sig.symbol)
        if ad is None:
            kept.append(sig)
            continue
        try:
            feat = _extract_ml_features(sig, ad)[:_ML_EXPECTED_N].reshape(1, -1)
            feat_s = _ML_SCALER.transform(feat)
            p_win = float(_ML_MODEL.predict_proba(feat_s)[0, 1])
        except Exception:
            kept.append(sig)
            continue
        if p_win >= CFG.ML_FILTER_THRESHOLD:
            kept.append(sig)
        else:
            rejected += 1

    total = len(signals)
    pct = 100.0 * rejected / max(total, 1)
    log.info(f"[ML] Filter: kept={len(kept)}, rejected={rejected} "
             f"({pct:.1f}%) @ threshold={CFG.ML_FILTER_THRESHOLD:.3f}")
    return kept


def generate_html_report(trades, equity, m, out="report.html"):
    """
    [Analytics] Generate interactive HTML report using Plotly.
    Falls back to a static placeholder if plotly is unavailable.
    """
    deps = _analytics_check_deps()
    if not deps.get('plotly'):
        _write_html_fallback(trades, equity, m, out)
        return
    
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
        import plotly.io as pio
    except Exception as e:
        log.warning(f"[HTML] plotly import failed: {e}")
        _write_html_fallback(trades, equity, m, out)
        return
    
    try:
        eq = np.array(equity) if len(equity) > 0 else np.array([0])
        n_trades = len(trades)
        
        # ═══ Overview charts ═══
        # 1. Equity curve
        fig_eq = go.Figure()
        fig_eq.add_trace(go.Scatter(
            y=eq.tolist(), mode='lines', name='Equity',
            line=dict(color='#00e5ff', width=1.5)
        ))
        fig_eq.add_hline(y=CFG.INITIAL_CAPITAL, line_dash="dash",
                          line_color="red", opacity=0.6)
        fig_eq.update_layout(
            title="Equity Curve (Log Scale)",
            yaxis_type="log", template="plotly_dark",
            height=400, showlegend=False
        )
        
        # 2. Drawdown
        peak = np.maximum.accumulate(eq)
        dd_pct = (peak - eq) / (peak + 1e-12) * 100
        fig_dd = go.Figure()
        fig_dd.add_trace(go.Scatter(
            y=(-dd_pct).tolist(), fill='tozeroy',
            mode='lines', name='Drawdown',
            line=dict(color='#ef5350', width=1)
        ))
        fig_dd.update_layout(
            title="Drawdown %",
            template="plotly_dark", height=300, showlegend=False
        )
        
        # 3. Returns distribution
        lrs = [t.log_return for t in trades]
        fig_ret = go.Figure()
        fig_ret.add_trace(go.Histogram(
            x=lrs, nbinsx=80, marker_color='#ab47bc', opacity=0.8,
            name='Returns'
        ))
        fig_ret.add_vline(x=0, line_color="red", line_dash="dash")
        fig_ret.add_vline(x=float(np.mean(lrs)) if lrs else 0,
                           line_color="#00e5ff", line_dash="dash")
        fig_ret.update_layout(
            title="Log Return Distribution",
            xaxis_title="Log Return",
            template="plotly_dark", height=300, showlegend=False
        )
        
        # 4. Exit reasons
        ed = m.get('exit_distribution', {})
        fig_exits = go.Figure(data=[go.Pie(
            labels=list(ed.keys()),
            values=list(ed.values()),
            hole=0.4
        )])
        fig_exits.update_layout(
            title="Exit Reasons",
            template="plotly_dark", height=300
        )
        
        # ═══ Trades table ═══
        trade_rows = []
        for t in trades[:5000]:  # cap at 5000 for HTML size
            trade_rows.append({
                'symbol': getattr(t, 'symbol', ''),
                'action': getattr(t, 'action', ''),
                'entry_time': str(getattr(t, 'entry_time', '')),
                'entry_px': round(getattr(t, 'entry_price', 0), 6),
                'exit_px': round(getattr(t, 'exit_price', 0), 6),
                'exit_rsn': getattr(t, 'exit_reason', '')[:40],
                'net_pnl': round(getattr(t, 'net_pnl', 0), 4),
                'log_return': round(getattr(t, 'log_return', 0), 6),
                'mfe_frac': round(getattr(t, 'mfe_frac', 0), 6),
                'score': round(getattr(t, 'score', 0), 2),
                'risk%': round(getattr(t, 'dynamic_risk_used', 0) * 100, 3),
            })
        
        df_trades = pd.DataFrame(trade_rows)
        
        # ═══ Summary stats table ═══
        summary_stats = {
            'E[ln]': f"{m.get('mean_log_return', 0):+.5f}",
            'Median ln': f"{m.get('median_log_return', 0):+.5f}",
            'Std ln': f"{m.get('std_log_return', 0):.5f}",
            'Profit Factor': f"{m.get('profit_factor', 0):.3f}",
            'Sharpe (annual)': f"{m.get('sharpe_ratio', 0):.3f}",
            'Win Rate': f"{m.get('win_rate', 0)*100:.2f}%",
            'N Trades': f"{m.get('n_trades', 0):,}",
            'BUY / SELL': f"{m.get('buy_count', 0)} / {m.get('sell_count', 0)}",
            'Final Capital': f"${m.get('final_capital', 0):,.2f}",
            'Total Return': f"{m.get('total_return_pct', 0):,.1f}%",
            'Max Drawdown': f"{m.get('max_drawdown_pct', 0):.2f}%",
            'Avg Risk/Trade': f"{m.get('avg_dynamic_risk', 0)*100:.3f}%",
            'Avg T_info': f"{m.get('avg_T_info', 0):.3f}",
        }
        
        # ═══ Build HTML ═══
        html_parts = []
        html_parts.append("<!DOCTYPE html>")
        html_parts.append("<html><head>")
        html_parts.append("<meta charset='utf-8'>")
        html_parts.append(f"<title>{getattr(CFG, 'ANALYTICS_HTML_TITLE', 'QTT Report')}</title>")
        html_parts.append("<style>")
        html_parts.append("""
        body { background: #0d0d0d; color: #e0e0e0; font-family: -apple-system, sans-serif; margin: 0; padding: 20px; }
        h1 { color: #00e5ff; border-bottom: 2px solid #00e5ff; padding-bottom: 10px; }
        h2 { color: #66bb6a; margin-top: 30px; }
        .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin: 20px 0; }
        .kpi { background: #1e1e1e; padding: 15px; border-radius: 8px; border-left: 4px solid #00e5ff; }
        .kpi-label { font-size: 11px; color: #999; text-transform: uppercase; }
        .kpi-value { font-size: 22px; font-weight: bold; color: #00e5ff; margin-top: 5px; }
        .kpi-value.positive { color: #66bb6a; }
        .kpi-value.negative { color: #ef5350; }
        .tab-container { margin-top: 20px; }
        .tab-buttons { display: flex; gap: 5px; margin-bottom: 15px; }
        .tab-btn { background: #1e1e1e; color: #999; border: none; padding: 10px 20px; cursor: pointer; border-radius: 4px 4px 0 0; }
        .tab-btn.active { background: #00e5ff; color: #000; font-weight: bold; }
        .tab-panel { display: none; }
        .tab-panel.active { display: block; }
        table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 15px; }
        th { background: #1e1e1e; padding: 8px; text-align: left; border-bottom: 2px solid #333; }
        td { padding: 6px; border-bottom: 1px solid #222; }
        tr:hover { background: #1a1a1a; }
        .pos { color: #66bb6a; }
        .neg { color: #ef5350; }
        """)
        html_parts.append("</style>")
        # Embed plotly.js from CDN (smaller file)
        html_parts.append("<script src='https://cdn.plot.ly/plotly-2.27.0.min.js'></script>")
        html_parts.append("</head><body>")
        
        # Header
        html_parts.append(f"<h1>📊 {getattr(CFG, 'ANALYTICS_HTML_TITLE', 'QTT Report')}</h1>")
        html_parts.append(f"<p>Run ID: <code>{_ANALYTICS.get('run_id', '?')}</code> | "
                          f"Mode: {CFG.mode} | Generated: {datetime.now(timezone.utc).isoformat()}</p>")
        
        # KPI cards
        html_parts.append("<div class='kpi-grid'>")
        _kpis = [
            ('E[ln]', m.get('mean_log_return', 0),
             f"{m.get('mean_log_return', 0):+.5f}",
             'pos' if m.get('mean_log_return', 0) > 0 else 'neg'),
            ('Profit Factor', m.get('profit_factor', 0),
             f"{m.get('profit_factor', 0):.3f}",
             'pos' if m.get('profit_factor', 0) > 1 else 'neg'),
            ('Sharpe', m.get('sharpe_ratio', 0),
             f"{m.get('sharpe_ratio', 0):.3f}",
             'pos' if m.get('sharpe_ratio', 0) > 1 else 'neg'),
            ('Win Rate', m.get('win_rate', 0),
             f"{m.get('win_rate', 0)*100:.1f}%", ''),
            ('Max Drawdown', m.get('max_drawdown_pct', 0),
             f"{m.get('max_drawdown_pct', 0):.1f}%", 'neg'),
            ('Final Capital', m.get('final_capital', 0),
             f"${m.get('final_capital', 0):,.0f}",
             'pos' if m.get('final_capital', 0) > CFG.INITIAL_CAPITAL else 'neg'),
            ('N Trades', m.get('n_trades', 0),
             f"{m.get('n_trades', 0):,}", ''),
            ('Total Return', m.get('total_return_pct', 0),
             f"{m.get('total_return_pct', 0):,.0f}%",
             'pos' if m.get('total_return_pct', 0) > 0 else 'neg'),
        ]
        for label, _, value, cls in _kpis:
            html_parts.append(f"<div class='kpi'><div class='kpi-label'>{label}</div>"
                              f"<div class='kpi-value {cls}'>{value}</div></div>")
        html_parts.append("</div>")
        
        # Tabs
        html_parts.append("<div class='tab-container'>")
        html_parts.append("<div class='tab-buttons'>")
        html_parts.append("<button class='tab-btn active' onclick=\"showTab('overview', this)\">📈 Overview</button>")
        html_parts.append("<button class='tab-btn' onclick=\"showTab('charts', this)\">📊 Charts</button>")
        html_parts.append("<button class='tab-btn' onclick=\"showTab('trades', this)\">📋 Trades</button>")
        html_parts.append("<button class='tab-btn' onclick=\"showTab('summary', this)\">📋 Summary</button>")
        html_parts.append("</div>")
        
        # Tab 1: Overview
        html_parts.append("<div id='tab-overview' class='tab-panel active'>")
        html_parts.append(pio.to_html(fig_eq, include_plotlyjs=False, full_html=False))
        html_parts.append(pio.to_html(fig_dd, include_plotlyjs=False, full_html=False))
        html_parts.append("</div>")
        
        # Tab 2: Charts
        html_parts.append("<div id='tab-charts' class='tab-panel'>")
        html_parts.append(pio.to_html(fig_ret, include_plotlyjs=False, full_html=False))
        html_parts.append(pio.to_html(fig_exits, include_plotlyjs=False, full_html=False))
        html_parts.append("</div>")
        
        # Tab 3: Trades
        html_parts.append("<div id='tab-trades' class='tab-panel'>")
        html_parts.append(f"<p>Showing {len(trade_rows):,} of {n_trades:,} trades</p>")
        html_parts.append("<table><thead><tr>")
        for col in ['symbol', 'action', 'entry_time', 'entry_px', 'exit_px',
                    'exit_rsn', 'net_pnl', 'log_return', 'mfe_frac', 'score', 'risk%']:
            html_parts.append(f"<th>{col}</th>")
        html_parts.append("</tr></thead><tbody>")
        for row in trade_rows:
            cls_pnl = 'pos' if row['net_pnl'] > 0 else 'neg'
            html_parts.append("<tr>")
            html_parts.append(f"<td>{row['symbol']}</td>")
            html_parts.append(f"<td>{row['action']}</td>")
            html_parts.append(f"<td>{row['entry_time'][:19]}</td>")
            html_parts.append(f"<td>{row['entry_px']}</td>")
            html_parts.append(f"<td>{row['exit_px']}</td>")
            html_parts.append(f"<td>{row['exit_rsn']}</td>")
            html_parts.append(f"<td class='{cls_pnl}'>{row['net_pnl']:+.4f}</td>")
            html_parts.append(f"<td class='{cls_pnl}'>{row['log_return']:+.6f}</td>")
            html_parts.append(f"<td>{row['mfe_frac']:.6f}</td>")
            html_parts.append(f"<td>{row['score']:.2f}</td>")
            html_parts.append(f"<td>{row['risk%']:.3f}</td>")
            html_parts.append("</tr>")
        html_parts.append("</tbody></table>")
        html_parts.append("</div>")
        
        # Tab 4: Summary
        html_parts.append("<div id='tab-summary' class='tab-panel'>")
        html_parts.append("<table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>")
        for k, v in summary_stats.items():
            html_parts.append(f"<tr><td>{k}</td><td>{v}</td></tr>")
        html_parts.append("</tbody></table>")
        html_parts.append("</div>")
        
        html_parts.append("</div>")  # tab-container
        
        # JS for tabs
        html_parts.append("""
        <script>
        function showTab(name, btn) {
            document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
            document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
            document.getElementById('tab-' + name).classList.add('active');
            btn.classList.add('active');
        }
        </script>
        """)
        
        html_parts.append("</body></html>")
        
        with open(out, 'w', encoding='utf-8') as f:
            f.write("\n".join(html_parts))
        log.info(f"🌐 HTML report: {out}")
    except Exception as e:
        log.warning(f"[HTML] generation failed: {e}")
        _write_html_fallback(trades, equity, m, out)


def _write_html_fallback(trades, equity, m, out):
    """Fallback HTML without plotly — just tables and text."""
    try:
        rows_html = ""
        for t in trades[:1000]:
            rows_html += (
                f"<tr><td>{getattr(t,'symbol','')}</td>"
                f"<td>{getattr(t,'action','')}</td>"
                f"<td>{getattr(t,'entry_price',0):.6f}</td>"
                f"<td>{getattr(t,'exit_price',0):.6f}</td>"
                f"<td>{getattr(t,'exit_reason','')[:40]}</td>"
                f"<td>{getattr(t,'net_pnl',0):+.4f}</td>"
                f"<td>{getattr(t,'log_return',0):+.6f}</td></tr>"
            )
        html = f"""<!DOCTYPE html>
<html><head><meta charset='utf-8'><title>QTT Report (fallback)</title>
<style>
body {{ background: #0d0d0d; color: #e0e0e0; font-family: monospace; padding: 20px; }}
h1 {{ color: #00e5ff; }}
table {{ border-collapse: collapse; width: 100%; margin-top: 20px; }}
th, td {{ border: 1px solid #333; padding: 6px; text-align: left; }}
th {{ background: #1e1e1e; }}
</style></head><body>
<h1>QTT Report (Static Fallback)</h1>
<p>plotly not available — showing summary and trades table only.</p>
<h2>Summary</h2>
<ul>
<li>E[ln] = {m.get('mean_log_return', 0):+.5f}</li>
<li>PF = {m.get('profit_factor', 0):.3f}</li>
<li>Sharpe = {m.get('sharpe_ratio', 0):.3f}</li>
<li>Win Rate = {m.get('win_rate', 0)*100:.2f}%</li>
<li>N Trades = {m.get('n_trades', 0):,}</li>
<li>Final = ${m.get('final_capital', 0):,.2f}</li>
</ul>
<h2>Trades (first 1000)</h2>
<table>
<thead><tr><th>Symbol</th><th>Action</th><th>Entry</th><th>Exit</th>
<th>Reason</th><th>PnL</th><th>Log Ret</th></tr></thead>
<tbody>{rows_html}</tbody></table>
</body></html>"""
        with open(out, 'w', encoding='utf-8') as f:
            f.write(html)
        log.info(f"🌐 HTML report (fallback): {out}")
    except Exception as e:
        log.warning(f"[HTML fallback] failed: {e}")

# ═══════════════════════════════════════════════════════════════


def run_backtest(cfg):
    try:
        import ccxt
    except ImportError:
        log.error("pip install ccxt"); return

    exchange = ccxt.binance({'enableRateLimit':True,'options':{'defaultType':'future'}})

    # ══ [Analytics] init before backtest ══
    _analytics_init('backtest', cfg)
    _analytics_write_manifest('backtest', cfg)
    
    log.info("§1  مسح أعلى 15 عملة...")
    syms = scan_top_assets(exchange, cfg.n_assets)

    log.info("§2  جلب البيانات (متوازٍ)...")
    # ══ [SUB-BARS] Fetch main + sub together ══
    raw, raw_sub = fetch_all_with_subbars(
        syms, exchange, cfg.timeframe, cfg.history_days, workers=5
    )
    if not raw: log.error("لا بيانات."); return

    # [ccxt 4.x FIX] Prefetch leverage tiers for all symbols
    try:
        prefetch_all_leverage_tiers(exchange, list(raw.keys()))
    except Exception as _e:
        log.warning(f"[LevTiers] backtest prefetch failed: {_e}")

    if raw_sub:
        _sub_tf_used = _get_subbars_tf(cfg.timeframe) or "?"
        log.info(f"  [SubBars] loaded for {len(raw_sub)} symbols at {_sub_tf_used}")
    else:
        log.info("  [SubBars] disabled or unavailable — using main-bar logic")

    log.info("§3  معالجة فضاء الحالة (K ديناميكي)...")
    assets: Dict[str, AssetData] = {}

    # Snapshot CFG (must be pickleable — plain dict of primitives)
    cfg_dict = {k: v for k, v in cfg.__dict__.items()}

    t_start = time.time()

    if cfg.PARALLEL_PROCESSING and len(raw) > 1:
        n_workers = cfg.PARALLEL_WORKERS or min(
            os.cpu_count() or 4, len(raw)
        )
        log.info(f"  [Parallel] {n_workers} workers × {len(raw)} symbols "
                 f"(cache={'on' if cfg.ASSET_CACHE_ENABLED else 'off'})")

        tasks = [
            (sym, df, cfg.INITIAL_CAPITAL, cfg.timeframe, cfg_dict,
             raw_sub.get(sym) if raw_sub else None)
            for sym, df in raw.items()
        ]

        n_cache_hits = 0
        n_computed = 0
        n_errors = 0

        import multiprocessing as mp
        # 'spawn' avoids OpenMP/sklearn fork hazards at the cost of ~0.5s/worker startup
        _mp_ctx = mp.get_context('spawn')

        with ProcessPoolExecutor(
            max_workers=n_workers,
            mp_context=_mp_ctx,
            initializer=_worker_init,
            initargs=(cfg_dict,)
        ) as ex:
            futures = [ex.submit(_process_asset_worker, t) for t in tasks]
            crashed_syms: List[str] = []

            for fut in as_completed(futures):
                sym_guess = None
                try:
                    sym, ad, err, source = fut.result()
                    sym_guess = sym
                except Exception as e:
                    # Future's symbol is not directly accessible — we handle
                    # via the crashed_syms list populated below
                    log.warning(f"  ✗ worker crashed: {e}")
                    n_errors += 1
                    # We can't recover the symbol here; record failure for serial retry pass
                    crashed_syms.append(None)
                    continue

                if err:
                    log.warning(f"  ✗ {sym}: {err.splitlines()[0]}")
                    n_errors += 1
                    continue
                if ad is None:
                    log.warning(f"  ✗ {sym}: process_asset returned None")
                    n_errors += 1
                    continue

                assets[sym] = ad
                if source == 'cache':
                    n_cache_hits += 1
                else:
                    n_computed += 1

                nt = int(np.sum(ad.score[ad.train_end:] >= cfg.MIN_SCORE))
                log.info(f"  ✓ {sym:14s} | K={ad.dynamic_k} | "
                         f"اختبار={nt:5,} | tri_μ={np.mean(ad.tri):.2f} "
                         f"| [{source}]")

        elapsed = time.time() - t_start
        log.info(f"  [Parallel] done in {elapsed:.1f}s  "
                 f"(cache={n_cache_hits}, computed={n_computed}, errors={n_errors})")

    else:
        # Serial path (fallback when parallel disabled or single symbol)
        log.info("  [Serial] processing symbols one-by-one")
        for sym, df in raw.items():
            ad = _load_asset_cache(sym, cfg.timeframe, df, cfg)
            source = 'cache'

            if ad is None:
                _sb = raw_sub.get(sym) if raw_sub else None
                ad = process_asset(sym, df,
                                    current_capital=cfg.INITIAL_CAPITAL,
                                    sub_df=_sb)
                source = 'computed'
                if ad is not None:
                    _save_asset_cache(sym, cfg.timeframe, df, ad, cfg)

            if ad:
                assets[sym] = ad
                nt = int(np.sum(ad.score[ad.train_end:] >= cfg.MIN_SCORE))
                log.info(f"  ✓ {sym:14s} | K={ad.dynamic_k} | "
                         f"اختبار={nt:5,} | tri_μ={np.mean(ad.tri):.2f} "
                         f"| [{source}]")

        elapsed = time.time() - t_start
        log.info(f"  [Serial] done in {elapsed:.1f}s")

    log.info("§4  مصفوفة الارتباط...")
    corr_matrix = precompute_correlations(assets)
    n_pairs = sum(1 for v in corr_matrix.values() if v > cfg.CORRELATION_THRESHOLD)
    log.info(f"  أزواج مرتبطة (ρ>{cfg.CORRELATION_THRESHOLD}): {n_pairs//2}")

    log.info("§5  بناء الإشارات (①②④⑤ مُفعَّلة)...")
    # ══ [FILTER] إعادة تعيين العدّاد قبل البناء ══
    _filter_reset_stats()
    sigs = build_signals(assets)
    sigs = deduplicate_signals(sigs)


    # ══ [SING-TIMING] تقرير حالة الرنين على الإشارات ══
    if getattr(CFG, 'SING_TIMING_ENABLED', False):
        _sng_stats = {"DORMANT": 0, "EMERGING": 0, "ACTIVE": 0,
                       "DECAYING": 0, "INVALID": 0}
        for _s in sigs:
            _ad_s = assets.get(_s.symbol)
            if _ad_s is None:
                continue
            try:
                _st, _ = _resonance_state_for_direction(
                    _ad_s, int(_s.feat_idx), _s.action, CFG
                )
                _sng_stats[_st] = _sng_stats.get(_st, 0) + 1
            except Exception:
                pass
        _tot = sum(_sng_stats.values()) or 1
        log.info(f"  [Sing-Timing] Distribution on signals:")
        for _st_name, _cnt in _sng_stats.items():
            log.info(f"    {_st_name:10s}: {_cnt:5d} "
                     f"({_cnt/_tot*100:.1f}%)")

    # ══ [Rule Filter] ══
    if CFG.RULE_FILTER_ENABLED:
        compute_rule_thresholds(assets)
        sigs = filter_signals_rules(sigs, assets)

    if CFG.ML_FILTER_ENABLED:
        sigs = filter_signals_ml(sigs, assets)

    log.info(f"  ✔ {len(sigs):,} إشارة")

    # إحصاء T_info للإشارات
    T_vals = [s.T_info_val for s in sigs]
    dr_vals = [s.dynamic_risk for s in sigs]
    buy_sigs = sum(1 for s in sigs if s.action=="BUY")
    sell_sigs = sum(1 for s in sigs if s.action=="SELL")
    log.info(f"  T_info: μ={np.mean(T_vals):.3f} | σ={np.std(T_vals):.3f}")
    log.info(f"  risk_dynamic: μ={np.mean(dr_vals)*100:.3f}% | max={max(dr_vals)*100:.2f}%")
    log.info(f"  BUY={buy_sigs:,} | SELL={sell_sigs:,} (Λ={cfg.COSMOLOGICAL_CONSTANT})")

    log.info("§6  محاكاة المحفظة متعددة المراكز...")
    trades, equity = simulate_portfolio(sigs, assets, corr_matrix, "backtest")
    log.info(f"  ✔ {len(trades):,} صفقة")

    m = compute_metrics(trades, equity, cfg.INITIAL_CAPITAL)

    if m.get('n_trades', 0) == 0:
        log.warning("⚠️ No trades generated — check signal filters / config")
        print_report(m, "backtest")
        return

    log.info("§7  انحدار الإنتروبيا...")
    for sym, ad in list(assets.items())[:4]:
        H_t = ad.H[ad.train_end:]
        if len(H_t)>10:
            r = entropy_regression(H_t)
            log.info(f"  {sym:14s}: b={r['slope']:+.5f}  R²={r['r2']:.3f}  [{r['trend']}]")

    print_report(m, "backtest")
    
    # ══ [Analytics] finalize backtest ══
    if _ANALYTICS.get('enabled'):
        if getattr(CFG, 'ANALYTICS_EXPANDED_PNG', True):
            # v2 PNG is generated inside finalize
            _analytics_finalize('backtest', trades, equity, m)
        else:
            plot_results(trades, equity, m)
            _analytics_finalize('backtest', trades, equity, m)
    else:
        plot_results(trades, equity, m)

    # ══ [Cache-Health] تقرير نهائي ══
    if _CACHE_HEALTH['files_scanned'] > 0:
        log.info(
            f"[Cache-Health] Session summary: "
            f"scanned={_CACHE_HEALTH['files_scanned']} files, "
            f"local_fixes={_CACHE_HEALTH['issues_fixed_local']} issues, "
            f"gaps={_CACHE_HEALTH['gaps_found']}, "
            f"bars_refetched={_CACHE_HEALTH['bars_refetched']}, "
            f"files_rewritten={_CACHE_HEALTH['files_saved']}"
        )

    log.info("✅ اكتمل.")
    log.info(f"   E[ln(1+fR)] = {m.get('mean_log_return',0):+.6f}")
    log.info(f"   MaxDrawdown  = {m.get('max_drawdown_pct',0):.2f}%")
    log.info(f"   Topo-Exits   = {m.get('topo_exit_pct',0):.1f}%")
    log.info(f"   AvgRisk      = {m.get('avg_dynamic_risk',0)*100:.3f}%")
    # ══ [MFE Analysis] ══
    if not trades:
        log.info("[MFE] skipped — no trades")
        return
    sl_trades = [t for t in trades if "Emergency SL" in t.exit_reason]
    tp_trades = [t for t in trades if "Hard TP" in t.exit_reason]
    apex_trades = [t for t in trades if "Apex" in t.exit_reason]

    print(f"\n▶ تحليل MFE (أقصى ربح غير مُحقَّق)")
    for label, grp in [("Emergency SL", sl_trades),
                       ("Hard TP",      tp_trades),
                       ("Apex exits",   apex_trades)]:
        if not grp:
            continue
        mfes = [t.mfe_frac for t in grp]
        over_05 = sum(1 for m in mfes if m > 0.005)
        over_10 = sum(1 for m in mfes if m > 0.010)
        over_20 = sum(1 for m in mfes if m > 0.020)
        print(f"   {label:14s} (n={len(grp):4d}) | "
              f"μMFE={np.mean(mfes)*100:5.2f}%  "
              f"max={np.max(mfes)*100:5.2f}%  | "
              f">0.5%: {over_05:4d}  "
              f">1.0%: {over_10:4d}  "
              f">2.0%: {over_20:4d}")
    # ══ [Portfolio Budget Report] ══
    if trades:
        risks = [t.dynamic_risk_used for t in trades]
        print(f"\n▶ ميزانية المخاطرة الكلية")
        print(f"   μ risk/trade : {np.mean(risks)*100:.3f}%")
        print(f"   max risk/trade : {np.max(risks)*100:.3f}%")
        print(f"   min risk/trade : {np.min(risks)*100:.3f}%")

    # ══ [DIAGNOSTIC] Check for close-and-reverse patterns ══
    from collections import defaultdict as _dd
    by_sym_trades = _dd(list)
    for _t in trades:
        by_sym_trades[_t.symbol].append(_t)
    reversals = 0
    for _sym, _lst in by_sym_trades.items():
        _lst.sort(key=lambda x: x.entry_time)
        for _i in range(1, len(_lst)):
            _prev = _lst[_i-1]
            _curr = _lst[_i]
            if (_prev.action != _curr.action
                    and (_curr.entry_time - _prev.entry_time).total_seconds() < 3 * 3600):
                reversals += 1
    log.info(f"[Diagnostic] Close-and-reverse within 3h: {reversals}")
    if reversals > len(trades) * 0.05:
        log.warning(f"[Diagnostic] HIGH REVERSAL RATE: {reversals}/{len(trades)}")

# ════════════════════════════════════════════════════════════════
# § 18.6  Fill Engine v1 Helpers (Adaptive Maker Execution)
# ════════════════════════════════════════════════════════════════

def compute_adaptive_delta(sigma_1m: float, fill_target: float = 0.90,
                            timeout_s: float = 30.0) -> float:
    """
    Solve for delta (fraction) such that:
      P(|price move| > delta within timeout_s) = fill_target.
    Brownian: sigma_T = sigma_1m * sqrt(T/60).
    """
    sigma_T = sigma_1m * np.sqrt(max(timeout_s, 1.0) / 60.0)
    z = -norm.ppf(1.0 - fill_target / 2.0)
    return float(max(z * sigma_T, 1e-6))


def recent_sigma_bps(ad, current_ci: int, window: int = 60) -> float:
    """Recent 1m volatility as a fraction (not bps)."""
    if current_ci < window + 1:
        return 8e-4
    closes = ad.closes[current_ci - window: current_ci]
    if len(closes) < 3:
        return 8e-4
    lr = np.diff(np.log(np.maximum(closes, 1e-12)))
    s = float(np.std(lr))
    if not np.isfinite(s) or s <= 0:
        return 8e-4
    return s


def build_ladder(mid: float, sigma_1m: float, total_qty: float,
                 side: str, spread: float):
    """Split qty into 3 levels at [1-tick, 2-tick, 3-tick] from best side."""
    tick = max(spread / 2.0, mid * 1e-6)
    weights = CFG.FILL_LADDER_WEIGHTS
    levels = []
    for i, w in enumerate(weights):
        price = (mid - (i + 1) * tick) if side == 'buy' else (mid + (i + 1) * tick)
        q = total_qty * w
        if q > 0:
            levels.append({'price': float(price), 'qty': float(q)})
    return levels


def signal_still_valid(ad, sig, current_ci: int, max_age_bars: int = 3):
    """
    Check signal validity by comparing CURRENT market vs ORIGINAL market
    (at signal time), not vs the signal's entry target (which is offset by design).
    """
    # 1. Age check
    if current_ci - sig.close_idx > max_age_bars:
        return False, f"signal_too_old (age={current_ci - sig.close_idx})"

    if current_ci >= len(ad.closes) or sig.close_idx >= len(ad.closes):
        return False, "ci_out_of_range"

    price_now = float(ad.closes[current_ci])
    price_at_sig = float(ad.closes[sig.close_idx])
    if price_at_sig <= 0:
        return False, "invalid_sig_price"

    move_frac = (price_now - price_at_sig) / price_at_sig

    # ══ [TF-FIX] σ-scaled thresholds instead of fixed percentages ══
    # Local per-bar sigma at signal time (from ad.E_therm)
    try:
        _sig_fi = getattr(sig, 'feat_idx', None)
        if _sig_fi is not None and 0 <= _sig_fi < len(ad.E_therm):
            sigma_bar = float(ad.E_therm[_sig_fi])
        else:
            sigma_bar = 0.01
        if not np.isfinite(sigma_bar) or sigma_bar <= 1e-6:
            sigma_bar = 0.01
    except Exception:
        sigma_bar = 0.01

    # κ units (dimensionless) — reproduce 2%/3% on 1h where σ_bar ≈ 1%
    KAPPA_UP = 2.0
    KAPPA_DN = 3.0
    thr_up = KAPPA_UP * sigma_bar
    thr_dn = KAPPA_DN * sigma_bar

    if sig.action == "BUY":
        if move_frac > thr_up:
            return False, (f"rallied {move_frac*100:+.2f}% "
                           f"(> {KAPPA_UP}σ={thr_up*100:.2f}%) — dip unreachable")
        if move_frac < -thr_dn:
            return False, (f"collapsed {move_frac*100:+.2f}% "
                           f"(< -{KAPPA_DN}σ={-thr_dn*100:.2f}%) — momentum broken")
    else:  # SELL
        if move_frac < -thr_up:
            return False, (f"crashed {move_frac*100:+.2f}% "
                           f"(< -{KAPPA_UP}σ={-thr_up*100:.2f}%) — bounce unreachable")
        if move_frac > thr_dn:
            return False, (f"rallied {move_frac*100:+.2f}% "
                           f"(> {KAPPA_DN}σ={thr_dn*100:.2f}%) — momentum broken")

    # 3. Optional MR z-degradation check (only if field exists)
    mr_z = getattr(ad, 'mr_z', None)
    if mr_z is not None and current_ci < len(mr_z) and np.isfinite(mr_z[current_ci]):
        z_now = float(mr_z[current_ci])
        if abs(sig.score) > 0.5 and abs(z_now) < abs(sig.score) * 0.3:
            return False, f"signal_degraded (z={z_now:.2f} vs {sig.score:.2f})"

    return True, "OK"


def verify_fill_sync(exchange, order_id, symbol, timeout_s: float = 2.0):
    """Poll order until closed/canceled or timeout."""
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            o = exchange.fetch_order(order_id, symbol)
            st = o.get('status')
            if st == 'closed':
                return {
                    'filled': True,
                    'qty': float(o.get('filled') or 0.0),
                    'price': float(o.get('average') or o.get('price') or 0.0),
                    'status': 'closed'
                }
            if st in ('canceled', 'expired', 'rejected'):
                return {'filled': False, 'qty': 0.0, 'price': 0.0, 'status': st}
        except Exception as e:
            log.debug(f"[VerifyFill] fetch_order {order_id} failed: {e}")
        time.sleep(0.1)
    return {'filled': False, 'qty': 0.0, 'price': 0.0, 'status': 'timeout'}

# ════════════════════════════════════════════════════════════════
# § 18.65  Microstructure Tracking Layer
# ════════════════════════════════════════════════════════════════

@dataclass
class MicroState:
    ts: float
    mid: float
    micro_price: float
    fair_price: float
    fair_uncertainty: float
    spread: float
    spread_bps: float
    bid: float
    ask: float
    bid_size: float
    ask_size: float
    imbalance: float          # (bid_sz - ask_sz) / (bid_sz + ask_sz)
    ofi: float                # order flow imbalance (book-delta based)
    trade_intensity: float    # trades per second (rolling)
    sigma_fast: float         # bps, very short horizon
    sigma_slow: float         # bps, 1m horizon
    book_pressure: float      # weighted depth ratio bid/ask
    depth_bid_5: float
    depth_ask_5: float
    toxic_score: float        # 0..1, higher = more toxic flow


class MicroTracker:
    """
    Tracks book snapshots and trade prints, computes MicroState online.
    Thread-safe enough for single-threaded run_live loops.
    """
    def __init__(self, alpha_fair: float = 0.15, max_hist: int = 200):
        self.alpha_fair = alpha_fair
        self.max_hist = max_hist
        self._book_hist: List[Dict] = []      # recent book snapshots
        self._trade_hist: List[Tuple[float, float, float]] = []  # (ts, price, qty)
        self._fair_price: Optional[float] = None
        self._fair_var: float = 0.0
        self._last_ts: Optional[float] = None

    def _prune(self, now: float):
        cutoff_book = now - 30.0
        cutoff_trade = now - 30.0
        while self._book_hist and self._book_hist[0]['ts'] < cutoff_book:
            self._book_hist.pop(0)
        while self._trade_hist and self._trade_hist[0][0] < cutoff_trade:
            self._trade_hist.pop(0)

    def update_book(self, ob: Dict, now: Optional[float] = None) -> None:
        now = now or time.time()
        try:
            bids = ob.get('bids') or []
            asks = ob.get('asks') or []
            if not bids or not asks:
                return
            bid, bid_sz = float(bids[0][0]), float(bids[0][1])
            ask, ask_sz = float(asks[0][0]), float(asks[0][1])
            depth_bid_5 = sum(float(x[1]) for x in bids[:5])
            depth_ask_5 = sum(float(x[1]) for x in asks[:5])
            snap = {
                'ts': now, 'bid': bid, 'ask': ask,
                'bid_sz': bid_sz, 'ask_sz': ask_sz,
                'depth_bid_5': depth_bid_5, 'depth_ask_5': depth_ask_5,
            }
            self._book_hist.append(snap)
            if len(self._book_hist) > self.max_hist:
                self._book_hist = self._book_hist[-self.max_hist:]
            self._prune(now)
        except Exception as e:
            log.debug(f"[MicroTracker] update_book failed: {e}")

    def update_trades(self, trades: List[Dict], now: Optional[float] = None) -> None:
        """trades: list of {'price','amount','side' or 'timestamp'}"""
        now = now or time.time()
        for t in trades:
            try:
                ts = float(t.get('timestamp', now)) / 1000.0 if t.get('timestamp') else now
                p = float(t.get('price') or 0)
                q = float(t.get('amount') or 0)
                if p > 0 and q > 0:
                    self._trade_hist.append((ts, p, q))
            except Exception as e:
                log.debug(f"[MicroTracker] update_trades item failed: {e}")
        if len(self._trade_hist) > 5000:
            self._trade_hist = self._trade_hist[-5000:]
        self._prune(now)

    def state(self, now: Optional[float] = None) -> Optional[MicroState]:
        now = now or time.time()
        if not self._book_hist:
            return None
        last = self._book_hist[-1]

        bid, ask = last['bid'], last['ask']
        mid = (bid + ask) / 2.0
        spread = max(ask - bid, 1e-12)

        # Micro-price (Stoikov): weighted by opposite-side size
        bsz, asz = last['bid_sz'], last['ask_sz']
        denom = bsz + asz + 1e-12
        micro_price = (bid * asz + ask * bsz) / denom

        # Imbalance
        imbalance = (bsz - asz) / denom

        # Book pressure over 5 levels
        db5, da5 = last['depth_bid_5'], last['depth_ask_5']
        book_pressure = (db5 - da5) / (db5 + da5 + 1e-12)

        # Order Flow Imbalance: delta in best-level sizes
        ofi = 0.0
        if len(self._book_hist) >= 2:
            prev = self._book_hist[-2]
            ofi = ((last['bid_sz'] - prev['bid_sz']) -
                   (last['ask_sz'] - prev['ask_sz']))

        # Recent trade intensity (last 5s)
        t5 = [t for t in self._trade_hist if t[0] >= now - 5.0]
        trade_intensity = len(t5) / 5.0

        # Fast sigma (last 5s) from trade prices
        sigma_fast = 8.0  # default bps
        if len(t5) >= 3:
            prices = np.array([t[1] for t in t5])
            if len(prices) >= 2:
                lr = np.diff(np.log(prices))
                sigma_fast = float(np.std(lr) * 1e4)

        # Slow sigma (last 60s)
        t60 = [t for t in self._trade_hist if t[0] >= now - 60.0]
        sigma_slow = sigma_fast
        if len(t60) >= 5:
            prices = np.array([t[1] for t in t60])
            lr = np.diff(np.log(prices))
            sigma_slow = max(float(np.std(lr) * 1e4), 1.0)

        # Kalman-lite fair price update
        if self._fair_price is None:
            self._fair_price = micro_price
            self._fair_var = (spread / 2.0) ** 2
        else:
            pred = self._fair_price
            pred_var = self._fair_var + (sigma_fast * mid / 1e4) ** 2
            K = pred_var / (pred_var + (spread / 2.0) ** 2 + 1e-12)
            self._fair_price = pred + K * (micro_price - pred)
            self._fair_var = (1 - K) * pred_var

        # Toxic score: OFI sign vs imbalance sign agreement + magnitude
        # If OFI strongly negative (sellers hitting) AND imbalance negative
        # (bids thinning), that's toxic SELL flow, bad for our BUY quotes.
        norm_ofi = np.tanh(ofi / (bsz + asz + 1e-12) * 5.0)
        toxic_score = float(np.clip(abs(norm_ofi) * (0.5 + 0.5 * abs(imbalance)), 0, 1))

        return MicroState(
            ts=now, mid=mid, micro_price=micro_price,
            fair_price=self._fair_price,
            fair_uncertainty=float(np.sqrt(self._fair_var)),
            spread=spread, spread_bps=spread / mid * 1e4,
            bid=bid, ask=ask, bid_size=bsz, ask_size=asz,
            imbalance=imbalance, ofi=ofi,
            trade_intensity=trade_intensity,
            sigma_fast=sigma_fast, sigma_slow=sigma_slow,
            book_pressure=book_pressure,
            depth_bid_5=db5, depth_ask_5=da5,
            toxic_score=toxic_score
        )


def estimate_queue_position(micro: MicroState, our_price: float,
                             side: str, our_size: float) -> float:
    """
    Estimate our position in the queue at our_price.
    Returns fraction in [0,1]: 0 = front of queue, 1 = back.
    Simplified: assume we join behind all current depth at that price.
    """
    if side == 'buy':
        # If our_price >= bid, we join at the top -> queue behind existing bid_sz
        if our_price >= micro.bid:
            depth_ahead = micro.bid_size
        else:
            # Deeper than best bid — likely deeper depth, assume moderate
            depth_ahead = micro.bid_size * 0.5
    else:
        if our_price <= micro.ask:
            depth_ahead = micro.ask_size
        else:
            depth_ahead = micro.ask_size * 0.5
    total = depth_ahead + our_size + 1e-12
    return float(np.clip(depth_ahead / total, 0.0, 1.0))


def estimate_fill_probability(delta_bps: float, sigma_bps: float,
                              horizon_s: float, queue_pos: float,
                              intensity: float) -> float:
    """
    Fill probability for a maker order at distance delta_bps from fair.
    - Brownian touch: P(touch) = 2*Phi(-delta / sigma_T) - 1  approx
    - Queue penalty: multiply by (1 - queue_pos)
    - Intensity boost: more trades = faster queue consumption
    """
    if delta_bps <= 0:
        return 0.99
    sigma_T = max(sigma_bps, 0.5) * np.sqrt(max(horizon_s, 1.0) / 60.0)
    z = -delta_bps / sigma_T
    touch = 2.0 * norm.cdf(z)
    # Intensity factor: higher trade rate → faster queue consumption
    inten_factor = 1.0 - np.exp(-max(intensity, 0.1) * horizon_s / 5.0)
    # Combined
    p = (1.0 - queue_pos) * touch * (0.5 + 0.5 * inten_factor)
    return float(np.clip(p, 0.0, 0.99))


def urgency_kappa(t_elapsed: float, t_total: float, kappa: float) -> float:
    """Exponential urgency: fast approach to mid as time runs out."""
    if t_total <= 0:
        return 1.0
    frac = t_elapsed / t_total
    return float(1.0 - np.exp(-kappa * frac))

_TICK_SIZE_CACHE: Dict[str, float] = {}

def _get_tick_size(exchange, symbol: str) -> Optional[float]:
    """
    Fetch and cache price tick size for a symbol.

    Priority:
      1. Binance PRICE_FILTER.tickSize (canonical for futures).
      2. ccxt precision['price'] if it's a positive float.

    Returns None if unavailable — caller must fall back to bps math.
    """
    if symbol in _TICK_SIZE_CACHE:
        return _TICK_SIZE_CACHE[symbol]
    try:
        mkt = exchange.market(symbol)
    except Exception:
        return None
    if not mkt:
        return None

    info = mkt.get('info') or {}
    for f in (info.get('filters') or []):
        if isinstance(f, dict) and f.get('filterType') == 'PRICE_FILTER':
            try:
                ts = float(f.get('tickSize', 0))
                if ts > 0 and np.isfinite(ts):
                    _TICK_SIZE_CACHE[symbol] = ts
                    return ts
            except Exception:
                pass

    prec = (mkt.get('precision') or {}).get('price')
    if prec is not None:
        try:
            ts = float(prec)
            if ts > 0 and np.isfinite(ts):
                _TICK_SIZE_CACHE[symbol] = ts
                return ts
        except Exception:
            pass
    return None

# ════════════════════════════════════════════════════════════════
# [LIQ AWARENESS] — MMR fetching + liquidation math
# ════════════════════════════════════════════════════════════════

_MMR_CACHE: Dict[str, float] = {}


# ═════════════════════════════════════════════════════════════════════
# [ccxt 4.x FIX] Per-symbol leverage tier infrastructure
# ═════════════════════════════════════════════════════════════════════
#
# ccxt >= 4.x returns fetch_leverage_tiers() as a DICT keyed by symbol
# (e.g. {"BTC/USDT:USDT": {...}}) instead of the older LIST shape.
# The old code assumed a list (tiers[0]) -> KeyError: 0 on every call.
# Effect: MMR fell through to the conservative 2% fallback, and
# leverage was never snapped to the exchange's actual ladder.
#
# Solution:
#   * _extract_tier_entry() normalizes both list and dict shapes.
#   * _SYMBOL_LEV_TIERS caches (max_lev, [valid_tiers]) per symbol.
#   * All tier-consuming code paths route through _symbol_tiers().
# ═════════════════════════════════════════════════════════════════════

_SYMBOL_LEV_TIERS: Dict[str, Tuple[int, List[int]]] = {}

_STATIC_MAX_LEVERAGE: Dict[str, int] = {
    "BTC/USDT": 125,  "ETH/USDT": 100,  "BNB/USDT": 75,
    "SOL/USDT": 50,   "XRP/USDT": 50,   "DOGE/USDT": 50,
    "ADA/USDT": 50,   "AVAX/USDT": 50,  "LINK/USDT": 50,
    "DOT/USDT": 50,   "LTC/USDT": 50,   "UNI/USDT": 50,
    "ATOM/USDT": 50,  "ETC/USDT": 50,   "TRX/USDT": 50,
    "TON/USDT": 50,   "BCH/USDT": 50,   "NEAR/USDT": 50,
    "APT/USDT": 50,   "HBAR/USDT": 50,  "AAVE/USDT": 50,
    "ARB/USDT": 50,   "OP/USDT": 50,    "SUI/USDT": 50,
    "TIA/USDT": 50,   "SEI/USDT": 50,   "ALGO/USDT": 50,
    "GRT/USDT": 50,   "FET/USDT": 50,   "RENDER/USDT": 50,
    "LDO/USDT": 50,   "KAS/USDT": 50,   "WIF/USDT": 50,
    "THETA/USDT": 50, "SAND/USDT": 50,  "MANA/USDT": 50,
    "AXS/USDT": 50,   "XLM/USDT": 50,   "CHZ/USDT": 50,
    "POL/USDT": 50,   "FIL/USDT": 50,   "QNT/USDT": 50,
    "DASH/USDT": 50,  "STX/USDT": 50,
}


def _extract_tier_entry(tiers_raw, symbol: str) -> Optional[Dict]:
    """
    [ccxt 4.x FIX] Normalize fetch_leverage_tiers output across versions.

    Shapes observed:
      A) list[ {symbol, tiers:[...]}, ... ]        (older ccxt)
      B) dict[ symbol_str, {tiers:[...]} ]         (ccxt >= 4.x, common)
      C) dict[ symbol_str, [tier_dict, ...] ]      (rare third-party)

    Returns a single entry dict with a 'tiers' key, or None on failure.
    """
    if not tiers_raw:
        return None

    def _sym_match(a: str, b: str) -> bool:
        if not a or not b:
            return False
        return a.split(':')[0] == b.split(':')[0]

    def _wrap(v):
        if isinstance(v, dict):
            return v
        if isinstance(v, list):
            return {'symbol': symbol, 'tiers': v}
        return None

    if isinstance(tiers_raw, list):
        if len(tiers_raw) == 0:
            return None
        for entry in tiers_raw:
            if isinstance(entry, dict) and _sym_match(
                    entry.get('symbol', ''), symbol):
                return entry
        first = tiers_raw[0]
        return first if isinstance(first, dict) else None

    if isinstance(tiers_raw, dict):
        if symbol in tiers_raw:
            return _wrap(tiers_raw[symbol])
        for k, v in tiers_raw.items():
            if _sym_match(k, symbol):
                return _wrap(v)
        if len(tiers_raw) > 0:
            k = next(iter(tiers_raw))
            return _wrap(tiers_raw[k])

    return None


def _standard_ladder(max_lev: int) -> List[int]:
    ladder = (1, 2, 3, 5, 10, 20, 25, 50, 75, 100, 125)
    out = [t for t in ladder if t <= int(max_lev)]
    if not out:
        out = [int(max_lev)]
    return out


def _register_leverage_tiers(symbol: str, max_lev: int) -> None:
    max_lev = int(max_lev)
    if max_lev <= 0:
        return
    _SYMBOL_LEV_TIERS[symbol] = (max_lev, _standard_ladder(max_lev))


def _fallback_max_leverage(symbol: str, cfg) -> int:
    if symbol in _STATIC_MAX_LEVERAGE:
        return _STATIC_MAX_LEVERAGE[symbol]
    return int(getattr(cfg, 'LEVERAGE_MAX', 50))


def _symbol_tiers(symbol: Optional[str], cfg) -> List[int]:
    if symbol and symbol in _SYMBOL_LEV_TIERS:
        return list(_SYMBOL_LEV_TIERS[symbol][1])
    if symbol:
        max_lev = _fallback_max_leverage(symbol, cfg)
        return _standard_ladder(max_lev)
    return _standard_ladder(int(getattr(cfg, 'LEVERAGE_MAX', 50)))


def fetch_symbol_leverage_tiers(exchange, symbol: str) -> Optional[int]:
    try:
        tiers_raw = exchange.fetch_leverage_tiers([symbol])
        entry = _extract_tier_entry(tiers_raw, symbol)
        if entry is None:
            return None
        tier_list = entry.get('tiers') or []
        if not tier_list:
            return None
        max_lev = int(tier_list[0].get('maxLeverage', 0))
        return max_lev if max_lev > 0 else None
    except Exception as e:
        log.debug(f"[LevTiers] fetch failed for {symbol}: {e}")
        return None


def prefetch_all_leverage_tiers(exchange, symbols: List[str]) -> int:
    n_ok = 0
    for sym in symbols:
        if sym in _SYMBOL_LEV_TIERS:
            n_ok += 1
            continue
        max_lev = fetch_symbol_leverage_tiers(exchange, sym)
        if max_lev is not None:
            _register_leverage_tiers(sym, max_lev)
            n_ok += 1
        else:
            fb = _fallback_max_leverage(sym, CFG)
            _register_leverage_tiers(sym, fb)
            log.debug(f"[LevTiers] {sym} using fallback max={fb}x")
    log.info(f"[LevTiers] prefetched tiers for {n_ok}/{len(symbols)} symbols")
    return n_ok


# ═════════════════════════════════════════════════════════════════════
# [/ccxt 4.x FIX]
# ═════════════════════════════════════════════════════════════════════


def _get_mmr_for_symbol(exchange, symbol: str) -> float:
    """
    Maintenance margin rate for a symbol.

    [ccxt 4.x FIX] Uses _extract_tier_entry() to handle dict-shaped
    responses. Before the fix, dict responses fell through to the 2%
    fallback, so all LevCap / LiqGate calculations used conservative
    values instead of the true per-symbol MMR.
    """
    if symbol in _MMR_CACHE:
        return _MMR_CACHE[symbol]
    try:
        tiers_raw = exchange.fetch_leverage_tiers([symbol])
        entry = _extract_tier_entry(tiers_raw, symbol)
        if entry is not None:
            tier_list = entry.get('tiers', []) or []
            if tier_list:
                mmr = float(tier_list[0].get('maintenanceMarginRate', 0))
                if mmr > 0:
                    _MMR_CACHE[symbol] = mmr
                    return mmr
    except Exception as e:
        log.debug(f"[MMR] fetch failed for {symbol}: {e}")
    _MMR_CACHE[symbol] = float(getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02))
    return _MMR_CACHE[symbol]


def compute_liquidation_price(entry: float, side: str,
                                leverage: int, mmr: float) -> float:
    """
    Binance isolated-margin liquidation price.

    Derivation (LONG):
        margin + (Liq - Entry) × qty = MMR × Liq × qty
        Entry/L + Liq - Entry = MMR × Liq
        Liq × (1 - MMR) = Entry × (1 - 1/L)
        Liq = Entry × (1 - 1/L) / (1 - MMR)

    SHORT by symmetry:
        Liq = Entry × (1 + 1/L) / (1 + MMR)
    """
    L = max(int(leverage), 1)
    m = max(float(mmr), 0.0)
    if side == "BUY":
        return float(entry * (1.0 - 1.0 / L) / max(1.0 - m, 1e-6))
    else:
        return float(entry * (1.0 + 1.0 / L) / max(1.0 + m, 1e-6))


# Binance USDT-M valid leverage tiers
_BINANCE_LEVERAGE_TIERS = (1, 2, 3, 5, 10, 20, 25, 50, 75, 100, 125)


def compute_max_leverage_by_liq(sl_frac_max: float, mmr: float,
                                  safety_mult: float = 1.5,
                                  symbol: Optional[str] = None) -> int:
    """
    Max leverage such that: sl_gap × safety_mult < liq_gap.

    [ccxt 4.x FIX] When `symbol` is given, snaps to that symbol's
    actual tiers. Prevents -4028 rejections.
    """
    s = max(sl_frac_max * safety_mult, 1e-6)
    m = max(float(mmr), 0.0)
    denom = 1.0 - (1.0 - m) * (1.0 - s)
    if denom <= 1e-9:
        return 1
    _raw = int(np.floor(1.0 / denom))
    try:
        tiers = _symbol_tiers(symbol, CFG)
    except Exception:
        tiers = list(_BINANCE_LEVERAGE_TIERS)
    _candidates = [int(t) for t in tiers if int(t) <= _raw]
    if not _candidates:
        return 1
    return int(_candidates[-1])


def _estimate_liq_for_position(pos: dict, default_leverage: int = 10) -> Optional[float]:
    """
    Best-effort Liq estimate for a position dict. Returns None if not feasible.
    Used when backfilling old positions from state files.
    """
    try:
        entry = float(pos.get('entry') or 0)
        side = pos.get('action') or 'BUY'
        if entry <= 0:
            return None
        lev = int(pos.get('leverage') or default_leverage)
        mmr = float(getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02))
        return compute_liquidation_price(entry, side, lev, mmr)
    except Exception:
        return None

# ════════════════════════════════════════════════════════════════
# [LAYER 7] — Broker-side protective orders (STOP_MARKET + TP)
# ════════════════════════════════════════════════════════════════

_PROTECTIVE_ORDER_TYPES = {"STOP_MARKET", "TAKE_PROFIT_MARKET",
                            "stop_market", "take_profit_market"}


def _is_protective_order(o: Dict) -> bool:
    """
    True if the order is a protective SL/TP placed by this bot.

    [ccxt-NORMALIZATION FIX]
    ccxt maps Binance's STOP_MARKET to unified type='market' and stores
    the truth only in info.orderType / info.algoType.
    """
    try:
        # 1. Unified type (works when ccxt keeps the original)
        t = str(o.get('type') or '').lower()
        if 'stop_market' in t or 'take_profit_market' in t:
            return True
        if t in ('stop', 'take_profit', 'stop_loss'):
            return True

        # 2. ccxt-normalized top-level fields
        if (o.get('triggerPrice')
                or o.get('stopPrice')
                or o.get('stopLossPrice')
                or o.get('takeProfitPrice')):
            return True

        # 3. Raw Binance info fields (source of truth)
        info = o.get('info') or {}
        raw_type = str(
            info.get('orderType') or info.get('type') or ''
        ).lower()
        if 'stop_market' in raw_type or 'take_profit_market' in raw_type:
            return True
        if 'stop' in raw_type or 'take_profit' in raw_type:
            return True

        # 4. Algo Order Service marker
        if str(info.get('algoType') or '').upper() == 'CONDITIONAL':
            return True

        # 5. Last resort: any stop/trigger price in raw info
        if (info.get('stopPrice')
                or info.get('triggerPrice')
                or info.get('stopLossPrice')
                or info.get('takeProfitPrice')):
            return True
    except Exception:
        pass
    return False


def _is_tp_protective(o: Dict) -> bool:
    """
    [FIXED] True if the protective order is a TAKE_PROFIT (vs SL).
    Checks unified trigger fields and raw Binance info fields
    (orderType / type / origType) before falling back to unified type.
    """
    try:
        if o.get('takeProfitPrice'):
            return True
        if o.get('stopLossPrice'):
            return False
        info = o.get('info') or {}
        raw_t = str(
            info.get('orderType')
            or info.get('type')
            or info.get('origType')
            or ''
        ).lower()
        if 'take_profit' in raw_t:
            return True
        if 'stop_market' in raw_t or raw_t == 'stop':
            return False
        # Fallback to unified type
        t = str(o.get('type') or '').lower()
        return 'take_profit' in t
    except Exception:
        return False


def _cancel_all_protective_orders(exchange, sym: str,
                                     max_passes: int = 2) -> int:
    """
    Cancel every STOP_MARKET / TAKE_PROFIT_MARKET on the symbol.

    [ccxt 4.x FIX] Uses _lv_open_orders_all which queries BOTH the
    standard endpoint AND params={'trigger': True}. Before the fix,
    plain fetch_open_orders returned [] for conditional orders on
    Binance Futures (Algo Order service) -> the cancel was a no-op
    and old orders lingered forever.
    """
    n = 0
    for pass_idx in range(max_passes):
        try:
            open_orders = _lv_open_orders_all(exchange, sym)
        except Exception:
            try:
                open_orders = exchange.fetch_open_orders(sym)
            except Exception as e:
                log.debug(f"[Prot] fetch_open_orders {sym} failed: {e}")
                break
        prot_orders = [o for o in open_orders if _is_protective_order(o)]
        if not prot_orders:
            break
        if pass_idx == 0:
            log.info(f"[Prot] {sym} cancelling {len(prot_orders)} "
                     f"stale protective order(s)")
        for o in prot_orders:
            _oid = o['id']
            _cancelled = False
            for _params in ({'trigger': True}, {}):
                try:
                    exchange.cancel_order(_oid, sym, params=_params)
                    _cancelled = True
                    n += 1
                    break
                except Exception as _e:
                    _msg = str(_e).lower()
                    if '-2011' in _msg or 'unknown order' in _msg:
                        _cancelled = True
                        break
                    continue
            if not _cancelled:
                log.warning(f"[Prot] cancel {sym} oid={_oid} failed")
        import time as _t
        _t.sleep(0.3)
    return n


def _lv_check_protective_on_exchange(exchange, sym: str,
                                       sl: float, tp: float
                                       ) -> Tuple[bool, bool]:
    """
    [SMART-CHECK] Returns (has_sl, has_tp) indicating whether the
    exchange already has a protective SL at ~sl and a protective TP
    at ~tp for this symbol.

    Uses price-match with 1 bps tolerance (or 1e-9 absolute minimum).

    A non-TP protective order whose stopPrice matches `sl` counts as SL.
    Any take_profit type whose stopPrice matches `tp` counts as TP.
    """
    try:
        orders = _lv_open_orders_all(exchange, sym)
    except Exception as e:
        log.debug(f"[SmartProt] {sym} fetch orders failed: {e}")
        return False, False
    tol_sl = max(abs(sl) * 1e-4, 1e-9)
    tol_tp = max(abs(tp) * 1e-4, 1e-9)
    has_sl = False
    has_tp = False
    for o in orders:
        _info = o.get('info') or {}
        sp = float(
            o.get('stopPrice')
            or o.get('triggerPrice')
            or _info.get('stopPrice')
            or _info.get('triggerPrice')
            or 0
        )
        if sp <= 0:
            continue
        # [CLASSIFIER-FIX] use raw orderType via helper
        if _is_tp_protective(o):
            if abs(sp - tp) < tol_tp:
                has_tp = True
        else:
            if abs(sp - sl) < tol_sl:
                has_sl = True
    return has_sl, has_tp


def _place_protective_orders(exchange, sym: str, pos: Dict) -> bool:
    """
    Place STOP_MARKET at SL and TAKE_PROFIT_MARKET at TP for the position.

    [SURGICAL-PLACEMENT] This version handles each leg independently:

      1. Fetch current protective orders (via _lv_open_orders_all which
         includes Algo Orders / conditional orders on Binance Futures).
      2. Classify each existing order:
           - SL at pos['sl']           -> kept as-is
           - Full-TP at pos['tp1']     -> kept as-is
           - Partial-TP at partial_px  -> kept as-is
           - anything else             -> STALE -> cancelled
      3. Place ONLY the legs that are missing.

    Never cancels a leg that already exists at the correct price. This
    eliminates the SL-stacking bug that occurred when the SL was a
    closePosition order that fetch_open_orders could not see.

    Returns True on success.
    """
    if not getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        return False
    try:
        action = pos.get('action')
        sl = float(pos.get('sl') or 0)
        tp = float(pos.get('tp1') or 0)
        qty = float(pos.get('qty') or 0)
        if action not in ('BUY', 'SELL') or sl <= 0 or tp <= 0 or qty <= 0:
            return False

        close_side = 'sell' if action == 'BUY' else 'buy'
        wt = str(getattr(CFG, 'PROTECTIVE_WORKING_TYPE', 'MARK_PRICE'))
        max_retries = int(getattr(CFG, 'PROTECTIVE_MAX_RETRIES', 2))

        def _snap_p(px_val):
            try:
                return float(exchange.price_to_precision(sym, float(px_val)))
            except Exception:
                return float(px_val)

        def _snap_q(q_val):
            try:
                return float(exchange.amount_to_precision(sym, float(q_val)))
            except Exception:
                return float(q_val)

        sl = _snap_p(sl)
        tp = _snap_p(tp)
        qty = _snap_q(qty)
        if sl <= 0 or tp <= 0 or qty <= 0:
            return False

        # ── Compute partial-TP target price (needed for stale detection) ──
        _partial_pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.0))
        _partial_enabled = (
            bool(getattr(CFG, 'PARTIAL_TP_ENABLED', False))
            and 0.0 < _partial_pct < 1.0
        )
        _sl_dist0 = float(pos.get('sl_dist_initial') or 0.0)
        _entry_px = float(pos.get('entry') or 0.0)
        _partial_price = 0.0
        if _partial_enabled and _sl_dist0 > 0 and _entry_px > 0:
            _partial_r = float(getattr(CFG, 'PARTIAL_TP_R', 1.5))
            if action == 'BUY':
                _partial_price = _snap_p(_entry_px + _sl_dist0 * _partial_r)
            else:
                _partial_price = _snap_p(_entry_px - _sl_dist0 * _partial_r)
            if action == 'BUY' and _partial_price >= tp:
                _partial_enabled = False
            elif action == 'SELL' and _partial_price <= tp:
                _partial_enabled = False
        if _partial_enabled and _partial_price <= 0:
            _partial_enabled = False
        if pos.get('_partial_taken'):
            _partial_enabled = False

        # ── Fetch existing protective orders ──
        try:
            _existing = _lv_open_orders_all(exchange, sym)
        except Exception as _e:
            log.debug(f"[Prot] {sym} fetch orders failed: {_e}")
            _existing = []
        _prot = [o for o in _existing if _is_protective_order(o)]

        def _px(o):
            _info = o.get('info') or {}
            return float(
                o.get('stopPrice')
                or o.get('triggerPrice')
                or _info.get('stopPrice')
                or _info.get('triggerPrice')
                or 0
            )

        def _is_tp(o):
            # [CLASSIFIER-FIX] delegate to global helper
            return _is_tp_protective(o)

        _tick_sz = _get_tick_size(exchange, sym) or 0.0

        def _same_px(a, b):
            if b <= 0:
                return False
            _t_tol = max(1e-4, (_tick_sz / max(abs(b), 1e-9)) * 0.6)
            return abs(a - b) / max(abs(b), 1e-9) < _t_tol

        _ex_sl = None
        _ex_tp_full = None
        _ex_tp_partial = None
        _stale_ids = []

        for o in _prot:
            p = _px(o)
            if p <= 0:
                continue
            if _is_tp(o):
                if _partial_enabled and _same_px(p, _partial_price):
                    _ex_tp_partial = p
                elif _same_px(p, tp):
                    _ex_tp_full = p
                else:
                    _stale_ids.append(o['id'])
            else:
                if _same_px(p, sl):
                    _ex_sl = p
                else:
                    _stale_ids.append(o['id'])

        # ── Cancel ONLY the stale legs ──
        for _oid in _stale_ids:
            _done = False
            for _prm in ({'trigger': True}, {}):
                try:
                    exchange.cancel_order(_oid, sym, params=_prm)
                    _done = True
                    break
                except Exception as _ce:
                    _m = str(_ce).lower()
                    if '-2011' in _m or 'unknown order' in _m:
                        _done = True
                        break
            if not _done:
                log.warning(f"[Prot] {sym} stale cancel oid={_oid} failed")
        if _stale_ids:
            log.info(f"[Prot] {sym} cancelled {len(_stale_ids)} stale "
                     f"protective order(s) before placement")
            time.sleep(0.4)

        # ── Early return if everything is already in place ──
        if (_ex_sl is not None
                and _ex_tp_full is not None
                and (not _partial_enabled or _ex_tp_partial is not None)):
            log.debug(f"[Prot] {sym} all legs present -- no action")
            pos['_broker_partial'] = bool(_ex_tp_partial is not None)
            return True

        placed = {
            'sl': _ex_sl is not None,
            'tp': _ex_tp_full is not None,
            'partial_tp': _ex_tp_partial is not None,
        }

        # ══════════════════════════════════════════════════════════════
        # SL — place only if missing
        # ══════════════════════════════════════════════════════════════
        _use_sl_limit = bool(getattr(CFG, 'PROTECTIVE_SL_USE_LIMIT', True))
        _sl_buf = float(getattr(CFG, 'PROTECTIVE_SL_LIMIT_BUFFER_FRAC', 0.002))

        if not placed['sl'] and _use_sl_limit:
            # ══ [SL LIMIT] STOP_LIMIT with bounded slippage ══
            if close_side == 'sell':
                _lim_px = sl * (1.0 - _sl_buf)
            else:
                _lim_px = sl * (1.0 + _sl_buf)
            try:
                _lim_px = float(exchange.price_to_precision(sym, _lim_px))
            except Exception:
                pass
            for attempt in range(max_retries):
                try:
                    exchange.create_order(
                        sym, 'STOP', close_side, qty, _lim_px,
                        params={'stopPrice': sl,
                                'reduceOnly': True,
                                'workingType': wt,
                                'timeInForce': 'GTC'})
                    placed['sl'] = True
                    log.info(f"[Prot] {sym} SL STOP_LIMIT "
                             f"trigger={sl:.6f} limit={_lim_px:.6f} "
                             f"(buf={_sl_buf*100:.2f}%)")
                    break
                except Exception as e:
                    log.debug(f"[Prot] {sym} STOP_LIMIT "
                              f"attempt {attempt+1} failed: {e}")
                    # Fallback to STOP_MARKET if STOP_LIMIT rejected
                    if attempt == max_retries - 1:
                        log.warning(f"[Prot] {sym} STOP_LIMIT failed, "
                                    f"falling back to STOP_MARKET")
                        try:
                            exchange.create_order(
                                sym, 'STOP_MARKET', close_side, qty, None,
                                params={'stopPrice': sl,
                                        'reduceOnly': True,
                                        'workingType': wt})
                            placed['sl'] = True
                            log.info(f"[Prot] {sym} SL STOP_MARKET "
                                     f"(fallback) @ {sl:.6f}")
                            break
                        except Exception as e2:
                            log.debug(f"[Prot] {sym} STOP_MARKET "
                                      f"attempt {attempt+1} failed: {e2}")
        elif not placed['sl']:
            # ── Legacy STOP_MARKET path (PROTECTIVE_SL_USE_LIMIT=False) ──
            for attempt in range(max_retries):
                try:
                    exchange.create_order(
                        sym, 'STOP_MARKET', close_side, None, None,
                        params={'stopPrice': sl,
                                'closePosition': True,
                                'workingType': wt})
                    placed['sl'] = True
                    log.info(f"[Prot] {sym} SL placed @ {sl:.6f} "
                             f"(closePosition)")
                    break
                except Exception as e:
                    log.debug(f"[Prot] {sym} SL closePosition "
                              f"attempt {attempt+1} failed: {e}")
                    try:
                        exchange.create_order(
                            sym, 'STOP_MARKET', close_side, qty, None,
                            params={'stopPrice': sl,
                                    'reduceOnly': True,
                                    'workingType': wt})
                        placed['sl'] = True
                        log.info(f"[Prot] {sym} SL placed @ {sl:.6f} "
                                 f"(reduceOnly)")
                        break
                    except Exception as e2:
                        log.debug(f"[Prot] {sym} SL reduceOnly "
                                  f"attempt {attempt+1} failed: {e2}")
        else:
            log.debug(f"[Prot] {sym} SL already present @ "
                      f"{_ex_sl:.6f} -- kept")

        # ══════════════════════════════════════════════════════════════
        # Partial TP — place only if enabled and missing
        # ══════════════════════════════════════════════════════════════
        _partial_qty = _snap_q(qty * _partial_pct) if _partial_enabled else 0.0
        _full_qty = (_snap_q(max(0.0, qty - _partial_qty))
                     if _partial_enabled else qty)
        if _partial_enabled and (_partial_qty <= 0 or _full_qty <= 0):
            _partial_enabled = False
            _partial_qty = 0.0
            _full_qty = qty

        if _partial_enabled and not placed['partial_tp'] and _partial_qty > 0:
            for attempt in range(max_retries):
                try:
                    exchange.create_order(
                        sym, 'TAKE_PROFIT_MARKET', close_side,
                        _partial_qty, None,
                        params={'stopPrice': _partial_price,
                                'reduceOnly': True,
                                'workingType': wt})
                    placed['partial_tp'] = True
                    log.info(f"[Prot] {sym} PARTIAL-TP placed @ "
                             f"{_partial_price:.6f} qty={_partial_qty:.6f} "
                             f"({_partial_pct*100:.0f}%)")
                    break
                except Exception as e:
                    log.debug(f"[Prot] {sym} partial-TP attempt "
                              f"{attempt+1} failed: {e}")
            if not placed['partial_tp']:
                log.warning(f"[Prot] {sym} partial-TP rejected -- "
                            f"falling back to full-qty TP only")
                _partial_enabled = False
        elif _partial_enabled and placed['partial_tp']:
            log.debug(f"[Prot] {sym} PARTIAL-TP already present @ "
                      f"{_ex_tp_partial:.6f} -- kept")

        pos['_broker_partial'] = bool(placed['partial_tp'])

        # ══════════════════════════════════════════════════════════════
        # Full TP — place only if missing
        # ══════════════════════════════════════════════════════════════
        if not placed['tp']:
            _tp_close_pos = (not _partial_enabled)
            _tp_qty = None if _tp_close_pos else _full_qty
            for attempt in range(max_retries):
                try:
                    params_tp = {'stopPrice': tp, 'workingType': wt}
                    if _tp_close_pos:
                        params_tp['closePosition'] = True
                    else:
                        params_tp['reduceOnly'] = True
                    exchange.create_order(
                        sym, 'TAKE_PROFIT_MARKET', close_side,
                        _tp_qty, None, params=params_tp)
                    placed['tp'] = True
                    log.info(f"[Prot] {sym} FULL-TP placed @ {tp:.6f} "
                             f"({'closePosition' if _tp_close_pos else 'reduceOnly'})")
                    break
                except Exception as e:
                    log.debug(f"[Prot] {sym} full-TP attempt "
                              f"{attempt+1} failed: {e}")
        else:
            log.debug(f"[Prot] {sym} FULL-TP already present @ "
                      f"{_ex_tp_full:.6f} -- kept")

        _ok = (placed['sl'] and placed['tp']
               and (placed['partial_tp'] or not _partial_enabled))
        if _ok:
            return True
        log.warning(f"[Prot] {sym} incomplete: sl={placed['sl']} "
                    f"tp={placed['tp']} partial={placed['partial_tp']}")
        return _ok
    except Exception as e:
        log.warning(f"[Prot] {sym} place_protective_orders fatal: {e}")
        return False

def _sync_protective_orders(exchange, sym: str, pos: Dict) -> bool:
    """
    Called from trailing when SL changes. Re-places both orders.
    Returns True if SL/TP now match pos.
    """
    if not getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        return False
    try:
        old_sl = pos.get('_prot_last_sl')
        old_tp = pos.get('_prot_last_tp')
        new_sl = float(pos.get('sl') or 0)
        new_tp = float(pos.get('tp1') or 0)
        if old_sl is None or old_tp is None:
            # Never placed before — place now
            ok = _place_protective_orders(exchange, sym, pos)
            if ok:
                pos['_prot_last_sl'] = new_sl
                pos['_prot_last_tp'] = new_tp
            return ok

        # Resync if EITHER SL or TP moved meaningfully (needed by BEEsc & OppTP)
        step = float(getattr(CFG, 'PROTECTIVE_SYNC_MIN_STEP_FRAC', 0.001))
        _sl_unchanged = (
            new_sl > 0 and old_sl > 0
            and abs(new_sl - old_sl) / max(old_sl, 1e-12) < step
        )
        _tp_unchanged = (
            new_tp > 0 and old_tp > 0
            and abs(new_tp - old_tp) / max(old_tp, 1e-12) < step
        )
        if _sl_unchanged and _tp_unchanged:
            return True
        ok = _place_protective_orders(exchange, sym, pos)
        if ok:
            pos['_prot_last_sl'] = new_sl
            pos['_prot_last_tp'] = new_tp
        return ok
    except Exception as e:
        log.warning(f"[Prot] {sym} sync fatal: {e}")
        return False

def _maybe_adapt_tp_live(pos: Dict, sig_opp, ad, exchange) -> bool:
    """
    Live wrapper for dict-based positions. Syncs protective orders.
    """
    try:
        _act = str(pos.get('action', '?'))
        if _act not in ('BUY', 'SELL'):
            return False
        if _act == sig_opp.action:
            return False

        _entry = float(pos.get('entry', 0.0))
        _sl_d0 = float(pos.get('sl_dist_initial', 0.0) or 0.0)
        if _entry <= 0 or _sl_d0 <= 0:
            return False

        _cur_ci = max(0, len(ad.closes) - 2) if ad is not None else int(
            getattr(sig_opp, 'close_idx', 0)
        )

        _entry_ci = int(pos.get('_entry_ci', 0) or 0)
        if _cur_ci <= _entry_ci:
            return False

        # ══ [_orig_score] رقم صافٍ، آمن عبر JSON ══
        sc_e = float(pos.get('_orig_score', 0.0) or 0.0)
        sc_o = float(getattr(sig_opp, 'score', 0.0) or 0.0)

        _tp_old = float(pos.get('tp1', 0.0))
        if _tp_old <= 0:
            return False

        tp_new, reason = _opp_tp_decide(
            action_pos=_act,
            entry=_entry,
            sl_dist0=_sl_d0,
            tp_old=_tp_old,
            partial_taken=bool(pos.get('_partial_taken', False)),
            entry_ci=_entry_ci,
            sig_opp=sig_opp,
            current_ci=_cur_ci,
        )
        if tp_new is None:
            log.debug(f"[OppTP] {pos.get('_sym','?')} skip: {reason}")
            return False

        pos['tp1'] = float(tp_new)
        log.info(f"[OppTP] {pos.get('_sym','?')} {_act} "
                 f"TP {_tp_old:.6f} → {tp_new:.6f} "
                 f"(opp score={sc_o:.2f} vs {sc_e:.2f})")

        if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
            try:
                _sync_protective_orders(exchange, pos['_sym'], pos)
            except Exception as _e:
                log.warning(f"[OppTP] {pos.get('_sym','?')} "
                            f"prot sync failed: {_e}")
        return True
    except Exception as e:
        log.debug(f"[OppTP] live adapter failed: {e}")
        return False

# ════════════════════════════════════════════════════════════════
# [ADVANCED TRAILING] — 5-layer SL optimizer
# ════════════════════════════════════════════════════════════════

def _classify_regime_local(ad, fi: int, lookback: int) -> str:
    """
    Classify current regime using E_therm (local volatility).
    Compares current σ to its rolling mean over `lookback` bars.
    """
    try:
        if fi < 5 or ad is None:
            return "normal"
        start = max(0, fi - lookback)
        sig_now = float(ad.E_therm[fi])
        sig_mean = float(np.mean(ad.E_therm[start:fi]))
        if sig_mean <= 1e-9 or not np.isfinite(sig_now):
            return "normal"
        ratio = sig_now / sig_mean
        if ratio > 1.6:
            return "explosive"
        elif ratio < 0.7:
            return "ranging"
        else:
            return "trending"
    except Exception:
        return "normal"


def _regime_multiplier(regime: str) -> float:
    """Map regime to trail multiplier."""
    if not getattr(CFG, 'TRAIL_REGIME_ENABLED', True):
        return 1.0
    if regime == "explosive":
        return float(getattr(CFG, 'TRAIL_REGIME_EXPLOSIVE_MULT', 1.4))
    if regime == "trending":
        return float(getattr(CFG, 'TRAIL_REGIME_TRENDING_MULT', 1.2))
    if regime == "ranging":
        return float(getattr(CFG, 'TRAIL_REGIME_RANGING_MULT', 0.7))
    return 1.0


def _physics_trail_modifier(ad, fi: int) -> float:
    """
    Physics-based trail modifier in [clamp_lo, clamp_hi].
    Widen when the system is trending with strong signal.
    Tighten when friction / uncertainty dominate.
    """
    if not getattr(CFG, 'TRAIL_PHYSICS_ENABLED', True) or ad is None:
        return 1.0
    try:
        accel = abs(float(ad.geodesic_accel[fi]))
        fric = float(ad.friction[fi])
        gauge = float(ad.gauge_force[fi])
        V_now = float(ad.V[fi]) if fi < len(ad.V) else 1.0
        V_mean = float(np.mean(ad.V[max(0, fi-100):fi+1])) + 1e-12
        v_ratio = V_now / V_mean

        a_s = float(np.tanh(accel / max(CFG.TRAIL_ACCEL_SCALE, 1e-9)))
        f_s = float(np.tanh(fric / max(CFG.TRAIL_FRICTION_SCALE, 1e-9)))
        g_s = float(np.tanh(gauge / max(CFG.TRAIL_GAUGE_SCALE, 1e-9)))
        u_s = float(np.clip(np.log(max(v_ratio, 1e-6)) / np.log(3.0), -1.0, 1.0))

        widen = 0.4 * a_s + 0.3 * g_s - 0.4 * f_s - 0.3 * u_s
        mod = 1.0 + widen
        lo, hi = CFG.TRAIL_PHYSICS_CLAMP
        return float(np.clip(mod, float(lo), float(hi)))
    except Exception:
        return 1.0


def _lock_R_from_peak(peak_R: float) -> float:
    """Interpolate R-ratchet table → current locked R."""
    levels = getattr(CFG, 'TRAIL_RATCHET_LEVELS', ((0.7, 0.0),))
    lock = 0.0
    for thr, lr in levels:
        if peak_R >= float(thr):
            lock = float(lr)
    return lock


def _find_recent_swing(ad, from_ci: int, to_ci: int,
                        side: str) -> Optional[float]:
    """
    Most recent swing point in [from_ci, to_ci] (exclusive to_ci).
    LONG  → latest swing low  (price makes lower low vs both neighbors)
    SHORT → latest swing high
    """
    if not getattr(CFG, 'TRAIL_STRUCTURE_ENABLED', True) or ad is None:
        return None
    try:
        lo = max(1, from_ci)
        hi = min(len(ad.lows) - 1, to_ci)
        if hi - lo < 3:
            return None
        arr_l = ad.lows[lo:hi]
        arr_h = ad.highs[lo:hi]
        if side == "BUY":
            for j in range(len(arr_l) - 2, 0, -1):
                if (arr_l[j] < arr_l[j-1] and arr_l[j] < arr_l[j+1]):
                    return float(arr_l[j])
        else:
            for j in range(len(arr_h) - 2, 0, -1):
                if (arr_h[j] > arr_h[j-1] and arr_h[j] > arr_h[j+1]):
                    return float(arr_h[j])
    except Exception:
        pass
    return None


def _compute_advanced_trail_core(side, entry, current_sl, sl_dist_initial,
                                    peak_price, price, prev_peak_R,
                                    bars_held, ad, current_ci):
    """
    Primitive-based core of the advanced trailing model.
    Returns (new_sl, new_peak_R, reason). new_sl == current_sl if no change.
    Used by BOTH live (dict) and backtest (OpenPosition).
    """
    try:
        if not getattr(CFG, 'TRAIL_ADVANCED_ENABLED', True):
            return current_sl, prev_peak_R, ""
        if sl_dist_initial <= 1e-9:
            return current_sl, prev_peak_R, ""

        if side == "BUY":
            profit_R = (price - entry) / sl_dist_initial
        else:
            profit_R = (entry - price) / sl_dist_initial
        peak_R = max(prev_peak_R, profit_R)

        # Activation: matches the ORIGINAL behaviour.
        # Original activated when MFE >= 0.4 * sigma_entry.
        # We use current sigma (dynamic) at 0.4 multiplier.
        fi = current_ci - ad.feat_start if ad is not None else -1

        # Activation (see block above)
        _act_mult = float(getattr(CFG, 'TRAIL_ACTIVATE_SIGMA_MULT', 0.40))
        _sig_now = 0.01
        if ad is not None and 0 <= fi < len(ad.E_therm):
            _sn = float(ad.E_therm[fi])
            if np.isfinite(_sn) and _sn > 1e-6:
                _sig_now = _sn
        _act_thr = _act_mult * _sig_now
        if side == "BUY":
            _peak_move = (peak_price - entry) / max(abs(entry), 1e-9)
        else:
            _peak_move = (entry - peak_price) / max(abs(entry), 1e-9)
        if _peak_move < _act_thr:
            return current_sl, peak_R, ""
        

        atr_val = 1e-9
        if ad is not None and 0 <= current_ci < len(ad.atr14):
            atr_val = float(ad.atr14[current_ci])
        if atr_val <= 1e-9 and ad is not None and 0 <= fi < len(ad.E_therm):
            atr_val = float(ad.E_therm[fi]) * entry

        physics_mod = _physics_trail_modifier(ad, fi) if fi >= 0 else 1.0
        regime = (_classify_regime_local(ad, fi,
                    int(getattr(CFG, 'TRAIL_REGIME_LOOKBACK', 100)))
                  if fi >= 0 else "normal")
        regime_mod = _regime_multiplier(regime)

        chand_dist = float(CFG.TRAIL_CHANDELIER_K) * atr_val * physics_mod * regime_mod

        if getattr(CFG, 'TRAIL_TIME_DECAY_ENABLED', True):
            td_thr = int(getattr(CFG, 'TRAIL_TIME_DECAY_BARS', 20))
            if bars_held > td_thr and peak_R < 1.5:
                steps = (bars_held - td_thr) // max(td_thr, 1)
                fac = float(getattr(CFG, 'TRAIL_TIME_DECAY_FACTOR', 0.85)) ** steps
                fac = max(fac, float(getattr(CFG, 'TRAIL_TIME_DECAY_MIN_MULT', 0.5)))
                chand_dist *= fac

        chand_dist = max(chand_dist, float(CFG.TRAIL_MIN_R_FRACTION) * sl_dist_initial)

        if side == "BUY":
            c1 = peak_price - chand_dist
        else:
            c1 = peak_price + chand_dist

        lock_R = _lock_R_from_peak(peak_R)
        if side == "BUY":
            c2 = entry + lock_R * sl_dist_initial
        else:
            c2 = entry - lock_R * sl_dist_initial

        c3 = None
        if ad is not None and getattr(CFG, 'TRAIL_STRUCTURE_ENABLED', True):
            lookback = int(getattr(CFG, 'TRAIL_STRUCTURE_LOOKBACK', 50))
            from_ci = max(current_ci - bars_held, current_ci - lookback)
            swing = _find_recent_swing(ad, from_ci, current_ci + 1, side)
            if swing is not None:
                buf = float(getattr(CFG,
                    'TRAIL_STRUCTURE_BUFFER_SIGMA', 0.3)) * atr_val
                c3 = (swing - buf) if side == "BUY" else (swing + buf)

        # ── Candidate 4: Legacy floor ──
        # Guarantee: never less protective than the old formula
        # (peak × (1 − kappa × σ_current)). This makes the advanced
        # trailing at least as tight as the previous working design,
        # while chandelier/ratchet/structure can only tighten further.
        c4 = None
        if getattr(CFG, 'TRAIL_LEGACY_FLOOR_ENABLED', True):
            try:
                if ad is not None and 0 <= fi < len(ad.E_therm):
                    _sig_now = float(ad.E_therm[fi])
                else:
                    _sig_now = sl_dist_initial / max(entry, 1e-9)
                _leg_dist = float(CFG.TRAIL_KAPPA) * _sig_now * entry
                _leg_dist = max(_leg_dist, 0.001 * entry)
                if side == "BUY":
                    c4 = peak_price - _leg_dist
                else:
                    c4 = peak_price + _leg_dist
            except Exception:
                c4 = None

        # ── Fusion (4 candidates) ──
        if side == "BUY":
            cands = [c1, c2] + ([c3] if c3 is not None else []) \
                             + ([c4] if c4 is not None else [])
            new_sl = max(cands)
            new_sl = min(new_sl, price * 0.9999)
            if new_sl <= current_sl * (1.0 + CFG.TRAIL_MIN_STEP_FRAC):
                return current_sl, peak_R, ""
            bits = []
            if abs(new_sl - c1) < 1e-9: bits.append("chand")
            if abs(new_sl - c2) < 1e-9: bits.append(f"ratchet{lock_R:.1f}R")
            if c3 is not None and abs(new_sl - c3) < 1e-9: bits.append("swing")
            if c4 is not None and abs(new_sl - c4) < 1e-9: bits.append("legacy")
            return float(new_sl), peak_R, "+".join(bits)
        else:
            cands = [c1, c2] + ([c3] if c3 is not None else []) \
                             + ([c4] if c4 is not None else [])
            new_sl = min(cands)
            new_sl = max(new_sl, price * 1.0001)
            if new_sl >= current_sl * (1.0 - CFG.TRAIL_MIN_STEP_FRAC):
                return current_sl, peak_R, ""
            bits = []
            if abs(new_sl - c1) < 1e-9: bits.append("chand")
            if abs(new_sl - c2) < 1e-9: bits.append(f"ratchet{lock_R:.1f}R")
            if c3 is not None and abs(new_sl - c3) < 1e-9: bits.append("swing")
            if c4 is not None and abs(new_sl - c4) < 1e-9: bits.append("legacy")
            return float(new_sl), peak_R, "+".join(bits)
    except Exception as e:
        log.debug(f"[AdvTrail] core compute failed: {e}")
        return current_sl, prev_peak_R, ""


def compute_advanced_trail(pos, ad, price, current_ci):
    """
    Live wrapper — reads from dict, calls core, writes back.
    """
    try:
        entry = float(pos['entry'])
        side = pos['action']
        current_sl = float(pos.get('sl') or 0.0)
        sl_dist0 = float(pos.get('sl_dist_initial') or
                          abs(entry - current_sl) or 1e-9)
        peak_price = float(pos.get('peak_price') or entry)
        peak_R_prev = float(pos.get('_trail_peak_R', 0.0))
        bars_held = int(pos.get('_trail_bars_held', 0))

        new_sl, new_peak_R, reason = _compute_advanced_trail_core(
            side=side, entry=entry, current_sl=current_sl,
            sl_dist_initial=sl_dist0, peak_price=peak_price,
            price=price, prev_peak_R=peak_R_prev,
            bars_held=bars_held, ad=ad, current_ci=current_ci,
        )
        pos['_trail_peak_R'] = new_peak_R
        return new_sl, reason
    except Exception as e:
        log.debug(f"[AdvTrail] live wrapper failed: {e}")
        return float(pos.get('sl') or 0.0), ""

# ════════════════════════════════════════════════════════════════
# § 18.5  بروتوكول مايسنر لمنع الانزلاق (Quantum Chunking)
# ════════════════════════════════════════════════════════════════
def execute_post_only(exchange, symbol: str, side: str, qty: float,
                      penetration_bps: float = None,
                      max_wait_s: int = None,
                      reprice_s: float = None,
                      fallback_market: bool = False,
                      fixed_target: Optional[float] = None,
                      cross_spread: bool = False,
                      reduce_only: bool = False):
    """
    reduce_only=True → attach reduceOnly to every order placed.
    Prevents accidental reverse-position if protective orders fire
    simultaneously. Critical for exits.
    """
    """
    cross_spread=True → Marketable limit: place SELL at best_bid,
    BUY at best_ask. Fills immediately as taker at ~1 spread cost
    (typically 2-5 bps). No GTX post-only parameter.
    """
    """
    Post-Only execution with ATOMIC fill accounting.

    Key invariants:
      - total_filled ALWAYS reflects sum of exchange-confirmed fills.
      - remaining = qty - total_filled ALWAYS.
      - Every cancel is preceded by a fresh fetch_order.
      - Bounded chasing: max PO_MAX_ATTEMPTS cancel/replace cycles.
      - Aborts when drift > PO_MAX_DRIFT_BPS or attempts exhausted.
    """
    pen = (penetration_bps if penetration_bps is not None
           else CFG.PO_PENETRATION_BPS) * 1e-4
    wait = (max_wait_s if max_wait_s is not None
            else CFG.PO_MAX_WAIT_S)
    rep = reprice_s if reprice_s is not None else CFG.PO_REPRICE_S
    drift_bps = CFG.PO_DRIFT_BPS
    max_attempts = int(getattr(CFG, 'PO_MAX_ATTEMPTS', 3))
    max_drift = float(getattr(CFG, 'PO_MAX_DRIFT_BPS', 5.0))

    t0 = time.time()
    active = None
    total_filled = 0.0
    total_cost = 0.0
    remaining = qty
    attempts = 0
    last_bid = 0.0
    last_ask = 0.0

    # ══ [ADAPTIVE FIX #3] Fetch tick size once ══
    _tick = _get_tick_size(exchange, symbol)

    def _refresh_active():
        """Fetch latest order state; update total_filled via DELTA only."""
        nonlocal active, total_filled, total_cost, remaining
        if active is None:
            return
        try:
            st = exchange.fetch_order(active['id'], symbol)
        except Exception:
            return
        status = st.get('status')
        fq = float(st.get('filled') or 0.0)
        fp = float(st.get('average') or st.get('price') or active['price'])

        # ══ DELTA-BASED update: never double-count, never miss ══
        prev_f = float(active.get('counted_fill', 0.0))
        prev_c = float(active.get('counted_cost', 0.0))
        delta_f = fq - prev_f
        if delta_f > 0.0:
            cur_cost = fq * fp
            delta_c = max(0.0, cur_cost - prev_c)
            total_filled += delta_f
            total_cost += delta_c
            active['counted_fill'] = fq
            active['counted_cost'] = cur_cost
            remaining = max(0.0, qty - total_filled)

        if status == 'closed':
            active['terminal'] = True
        elif status in ('canceled', 'expired', 'rejected'):
            active['terminal'] = True

    try:
        while time.time() - t0 < wait:
            # 1. Book
            try:
                ob = exchange.fetch_order_book(symbol, limit=5)
                last_bid = float(ob['bids'][0][0])
                last_ask = float(ob['asks'][0][0])
            except Exception:
                time.sleep(1.0)
                continue

            # 2. Target — v10 semantics exactly:
            #    - caller supplies fixed_target → lock to it
            #    - caller supplies None      → quote from live book at edge
            _fixed = (fixed_target is not None and fixed_target > 0)
            if _fixed:
                target = float(fixed_target)
            elif cross_spread:
                # Marketable limit — cross the spread for immediate fill.
                # SELL exits: at best_bid. BUY exits: at best_ask.
                _base = last_ask if side == 'buy' else last_bid
                target = float(_base)
            else:
                _base = last_bid if side == 'buy' else last_ask
                if (getattr(CFG, 'PO_USE_TICK_PENETRATION', True)
                        and _tick and _tick > 0 and _base > 0):
                    _pen_abs = max(pen * _base, _tick)
                    _pen_ticks = int(np.ceil(_pen_abs / _tick))
                    _pen_abs = _pen_ticks * _tick
                    target = (_base - _pen_abs if side == 'buy'
                              else _base + _pen_abs)
                else:
                    target = (_base * (1.0 - pen) if side == 'buy'
                              else _base * (1.0 + pen))

            # 3. Refresh active state (handles ALL statuses)
            _refresh_active()

            # 4. Handle terminal
            if active is not None and active.get('terminal'):
                if active['counted_fill'] >= active['qty'] * 0.99:
                    active = None
                    break   # complete
                # Was canceled externally → drop and decide below
                active = None

            # 5. Exit conditions
            if remaining <= qty * 0.02:
                break
            if total_filled >= qty * CFG.PO_FILL_THRESHOLD:
                break

            # 6. Drift + cancel/replace decision
            if active is not None and not _fixed:
                drift = abs(active['price'] - target) / max(target, 1e-12) * 1e4
                if drift > drift_bps:
                    # ══ MANDATORY: sweep before cancel ══
                    _refresh_active()
                    # Decide: replace or abort?
                    abort = (
                        attempts >= max_attempts
                        or drift > max_drift
                        or total_filled >= qty * 0.90
                    )
                    if abort:
                        log.info(f"[PostOnly] {symbol} ABORT "
                                 f"(attempts={attempts}, drift={drift:.2f}bps, "
                                 f"filled={total_filled:.6f}/{qty:.6f})")
                        # Cancel + final sweep
                        try:
                            exchange.cancel_order(active['id'], symbol)
                        except Exception as e:
                            log.warning(f"[PostOnly] ABORT cancel {symbol} "
                                        f"oid={active['id']} failed: {e}")
                        active = None
                        break
                    # REPLACE
                    try:
                        exchange.cancel_order(active['id'], symbol)
                    except Exception as e:
                        log.warning(f"[PostOnly] REPLACE cancel {symbol} "
                                    f"oid={active['id']} failed: {e}")
                    time.sleep(0.2)
                    _refresh_active()   # catch fills that arrived during cancel
                    active = None
                    attempts += 1
                    log.debug(f"[PostOnly] {symbol} re-place "
                              f"#{attempts} (drift={drift:.2f}bps, "
                              f"remaining={remaining:.6f})")

            # 7. Place new order (only if there is meaningful remaining)
            if active is None and remaining > 0:
                if total_filled >= qty * 0.90:
                    break
                try:
                    # GTX = post-only (must not cross book). Do NOT use it
                    # for marketable limit — the exchange would reject.
                    _ord_params = {} if cross_spread else {'timeInForce': 'GTX'}
                    if reduce_only:
                        _ord_params['reduceOnly'] = True
                    o = exchange.create_order(
                        symbol, 'limit', side, remaining, target,
                        params=_ord_params
                    )
                    active = {
                        'id': o['id'],
                        'price': target,
                        'qty': remaining,
                        'counted_fill': 0.0,
                        'counted_cost': 0.0,
                        'terminal': False,
                    }
                except Exception as e:
                    log.debug(f"[PostOnly] {symbol} GTX rejected: {e}")
                    time.sleep(0.5)
                    continue

            time.sleep(rep)

        # ── FINAL SWEEP (mandatory) ──
        if active is not None:
            _refresh_active()
            if not active.get('terminal'):
                try:
                    exchange.cancel_order(active['id'], symbol)
                except Exception as e:
                    log.warning(f"[PostOnly] FINAL cancel {symbol} "
                                f"oid={active['id']} failed: {e}")
                time.sleep(0.3)
                _refresh_active()
            active = None

        # ── Result ──
        if total_filled <= 0:
            if fallback_market:
                try:
                    mp = last_ask if side == 'buy' else last_bid
                    _fp = {'reduceOnly': True} if reduce_only else {}
                    o = exchange.create_order(symbol, 'market', side, qty,
                                              None, params=_fp)
                    fp = float(o.get('average') or mp)
                    return {
                        'filled_qty': qty, 'avg_price': fp, 'fill_ratio': 1.0,
                        'reason': 'market_fallback', 'market_price': mp,
                        'attempts': attempts,
                    }
                except Exception as e:
                    log.error(f"[PostOnly] market fallback failed {symbol}: {e}")
            return {'filled_qty': 0.0, 'avg_price': 0.0, 'fill_ratio': 0.0,
                    'reason': 'no_fill',
                    'market_price': last_ask if side == 'buy' else last_bid,
                    'attempts': attempts}

        avg = total_cost / total_filled
        fill_ratio = total_filled / qty
        reason = 'filled' if fill_ratio >= 0.98 else 'partial'

        # Optional market top-up for remainder
        if fill_ratio < 0.98 and fallback_market and remaining > 0:
            try:
                mp = last_ask if side == 'buy' else last_bid
                o = exchange.create_order(symbol, 'market', side, remaining)
                fp = float(o.get('average') or mp)
                total_cost += fp * remaining
                total_filled += remaining
                avg = total_cost / total_filled
                return {
                    'filled_qty': total_filled, 'avg_price': avg,
                    'fill_ratio': total_filled / qty,
                    'reason': 'market_fallback', 'market_price': mp,
                    'attempts': attempts,
                }
            except Exception as e:
                log.warning(f"[PostOnly] partial top-up failed {symbol}: {e}")

        return {
            'filled_qty': total_filled,
            'avg_price': avg,
            'fill_ratio': fill_ratio,
            'reason': reason,
            'market_price': last_ask if side == 'buy' else last_bid,
            'attempts': attempts,
        }

    except Exception as e:
        log.error(f"[PostOnly] {symbol} fatal: {e}")
        # Emergency: sweep whatever we can
        try:
            _refresh_active()
        except Exception:
            pass
        if total_filled > 0:
            return {
                'filled_qty': total_filled,
                'avg_price': total_cost / total_filled,
                'fill_ratio': total_filled / qty,
                'reason': 'partial_error',
                'market_price': last_ask if side == 'buy' else last_bid,
                'attempts': attempts,
            }
        return {'filled_qty': 0.0, 'avg_price': 0.0, 'fill_ratio': 0.0,
                'reason': 'error', 'market_price': 0.0, 'attempts': attempts}

# ════════════════════════════════════════════════════════════════
# § 18.7b  AdaptiveFillEngine — Microstructure-Aware Maker Execution
# ════════════════════════════════════════════════════════════════

class AdaptiveFillEngine:
    """
    Sophisticated maker execution engine:
      - Micro-price & fair-price based quoting
      - Queue-position model
      - Toxic flow cancellation
      - Multi-level ladder with EV maximization
      - Online adaptation of urgency & thresholds
    """

    def __init__(self, exchange, symbol: str):
        self.exchange = exchange
        self.symbol = symbol

        # Runtime state
        self.tracker = MicroTracker(alpha_fair=CFG.FILL_KALMAN_ALPHA)
        self.reprice_times: List[float] = []
        self.fill_history: List[Dict] = []
        self.toxicity_history: List[float] = []
        self.last_state: Optional[MicroState] = None

        # Adaptive parameters
        self.urgency_kappa = CFG.FILL_URGENCY_KAPPA
        self.toxic_threshold = CFG.FILL_TOXIC_THRESHOLD
        self.ladder_skew = 0.0  # >0 favors near levels, <0 favors far

    # ─────────────────────────────────────────────────────────────
    def _rate_limit_ok(self) -> bool:
        now = time.time()
        cutoff = now - 60.0
        self.reprice_times = [t for t in self.reprice_times if t >= cutoff]
        return len(self.reprice_times) < CFG.FILL_MAX_REPRICE_PER_MIN

    def _record_reprice(self):
        self.reprice_times.append(time.time())

    # ─────────────────────────────────────────────────────────────
    def _refresh_micro(self) -> Optional[MicroState]:
        """Fetch book + recent trades, update tracker, return state."""
        try:
            ob = self.exchange.fetch_order_book(self.symbol,
                                                limit=CFG.FILL_BOOK_DEPTH)
            self.tracker.update_book(ob)
        except Exception as e:
            log.warning(f"[AFE] book fetch {self.symbol}: {e}")
            return None
        try:
            trades = self.exchange.fetch_trades(self.symbol, limit=50)
            self.tracker.update_trades(trades)
        except Exception as e:
            log.debug(f"[AFE] fetch_trades {self.symbol} failed "
                      f"(optional): {e}")
        st = self.tracker.state()
        self.last_state = st
        return st

    # ─────────────────────────────────────────────────────────────
    def _should_abort_toxic(self, micro: MicroState, side: str) -> bool:
        """
        Toxic flow gate. For BUY: abort if toxic sell pressure dominates.
        For SELL: abort if toxic buy pressure dominates.
        """
        # Use signed toxicity: OFI + imbalance agreement
        signed = micro.ofi * (1.0 + micro.imbalance)
        if side == 'buy' and signed < -1e-6 and micro.toxic_score > self.toxic_threshold:
            return True
        if side == 'sell' and signed > 1e-6 and micro.toxic_score > self.toxic_threshold:
            return True
        return False

    # ─────────────────────────────────────────────────────────────
    def _build_ladder(self, micro: MicroState, side: str, total_qty: float,
                      target_fill: float, horizon_s: float) -> List[Dict]:
        """
        Choose N levels spaced by sigma_fast; allocate qty by expected EV.
        """
        N = max(2, CFG.FILL_LADDER_LEVELS)
        sigma = max(micro.sigma_fast, 0.5)  # bps
        # Baseline spacing: 1× sigma for nearest, growing outward
        spacings_bps = [sigma * (1.0 + 0.5 * i) for i in range(N)]

        fair = micro.fair_price
        side_sign = 1.0 if side == 'buy' else -1.0

        # EV per level: P_fill * edge - P_fill * adverse_cost
        # edge ≈ spacing (we buy below fair, so edge ~ spacing)
        # adverse_cost ≈ expected adverse selection if filled (fraction of spacing)
        adv_frac = CFG.FILL_ADVERSE_SELECTION_BPS / max(sigma, 0.5)

        candidates = []
        for i, sp in enumerate(spacings_bps):
            price = fair * (1.0 - side_sign * sp * 1e-4)
            qp = estimate_queue_position(micro, price, side, total_qty / N)
            pf = estimate_fill_probability(sp, sigma, horizon_s, qp,
                                            micro.trade_intensity)
            edge = sp - adv_frac * sigma   # bps
            ev = pf * edge
            candidates.append({'price': price, 'spacing_bps': sp,
                                'p_fill': pf, 'ev': ev, 'queue_pos': qp})

        # Normalize EV → weights
        evs = np.array([max(c['ev'], 0.0) for c in candidates])
        if evs.sum() <= 1e-9:
            # Fallback: uniform near levels
            weights = np.linspace(1.0, 0.3, N)
        else:
            weights = evs / evs.sum()

        # Apply skew (adaptation)
        skew = np.exp(np.linspace(-self.ladder_skew, self.ladder_skew, N))
        weights = weights * skew
        weights = weights / weights.sum()

        # Drop levels with p_fill < 0.03 (not worth the API call)
        ladder = []
        for c, w in zip(candidates, weights):
            if c['p_fill'] < 0.03:
                continue
            qty_i = total_qty * w
            if qty_i <= 0:
                continue
            ladder.append({
                'price': float(c['price']),
                'qty': float(qty_i),
                'p_fill': float(c['p_fill']),
                'spacing_bps': float(c['spacing_bps'])
            })
        return ladder

    # ─────────────────────────────────────────────────────────────
    def _place_ladder(self, side: str, ladder: List[Dict]) -> List[Dict]:
        """Send each level as Post-Only. Return list of active orders."""
        active = []
        for lvl in ladder:
            try:
                o = self.exchange.create_order(
                    self.symbol, 'limit', side, lvl['qty'], lvl['price'],
                    params={'timeInForce': 'GTX'}
                )
                active.append({
                    'id': o['id'], 'price': lvl['price'], 'qty': lvl['qty'],
                    'p_fill': lvl['p_fill'], 'placed_at': time.time()
                })
                self._record_reprice()
            except Exception as e:
                # Post-Only rejected → skip silently (may happen near touch)
                log.debug(f"[AFE] {self.symbol} level {lvl['price']:.6f} rejected: {e}")
        return active

    # ─────────────────────────────────────────────────────────────
    def _cancel_all(self, active: List[Dict]):
        for o in active:
            try:
                self.exchange.cancel_order(o['id'], self.symbol)
            except Exception as e:
                log.debug(f"[AFE] cancel {self.symbol} "
                          f"oid={o.get('id')} failed: {e}")

    # ─────────────────────────────────────────────────────────────
    def _sweep_fills(self, active: List[Dict], total_filled: float,
                     total_cost: float):
        """Check status of each order; accumulate fills; drop closed orders."""
        still_active = []
        for o in active:
            try:
                st = self.exchange.fetch_order(o['id'], self.symbol)
                status = st.get('status')
                if status == 'closed':
                    fq = float(st.get('filled') or 0.0)
                    fp = float(st.get('average') or st.get('price') or o['price'])
                    total_filled += fq
                    total_cost += fq * fp
                elif status in ('canceled', 'expired', 'rejected'):
                    log.debug(f"[AFE] sweep: {self.symbol} "
                              f"oid={o.get('id')} terminal status={status}")
                else:
                    still_active.append(o)
            except Exception:
                still_active.append(o)
        return still_active, total_filled, total_cost

    # ─────────────────────────────────────────────────────────────
    def _execute_taker(self, side: str, qty: float):
        try:
            o = self.exchange.create_order(self.symbol, 'market', side, qty)
            v = verify_fill_sync(self.exchange, o['id'], self.symbol, timeout_s=1.5)
            if v['filled']:
                return {'filled_qty': v['qty'], 'avg_price': v['price'],
                        'fill_rate': 1.0, 'mode': 'taker'}
            return None
        except Exception as e:
            log.error(f"[AFE] taker {self.symbol}: {e}")
            return None

    # ─────────────────────────────────────────────────────────────
    def _execute_maker(self, side: str, qty: float, sig, ad, current_ci: int):
        """
        Main smart-maker loop.
        """
        # 1. Initialize
        t0 = time.time()
        total_filled = 0.0
        total_cost = 0.0
        active: List[Dict] = []
        last_micro: Optional[MicroState] = None
        entered = False

        # 2. Main loop
        while time.time() - t0 < CFG.FILL_MAX_WAIT_S:
            micro = self._refresh_micro()
            if micro is None:
                time.sleep(0.5)
                continue
            last_micro = micro

            # 2a. Toxic gate (only before first fill)
            if not entered and self._should_abort_toxic(micro, side):
                log.info(f"[AFE] {self.symbol} toxic flow detected "
                         f"(score={micro.toxic_score:.2f}) — abort")
                self._cancel_all(active)
                return None

            # 2b. Sweep existing fills
            active, total_filled, total_cost = self._sweep_fills(
                active, total_filled, total_cost
            )
            if total_filled > 0:
                entered = True

            # 2c. Exit if filled enough
            remaining = qty - total_filled
            if remaining <= max(qty * 0.02, 1e-12):
                break

            # 2d. Check edge — don't quote if edge too thin
            # Edge = distance from fair to our quote
            fair = micro.fair_price
            if side == 'buy':
                target_near = fair * (1 - 2e-4)  # 2 bps
            else:
                target_near = fair * (1 + 2e-4)

            # 2e. Decide reprice / keep
            elapsed = time.time() - t0
            urgency = urgency_kappa(elapsed, CFG.FILL_MAX_WAIT_S, self.urgency_kappa)
            horizon_left = CFG.FILL_MAX_WAIT_S - elapsed

            # Cancel if rate-limit allows and price drifted
            need_reprice = False
            if not active:
                need_reprice = True
            elif last_micro is not None:
                # Check if fair price moved away from our quotes
                avg_price = np.mean([o['price'] for o in active])
                drift_bps = abs(avg_price - micro.fair_price) / micro.fair_price * 1e4
                if drift_bps > max(micro.sigma_fast * 0.5, 2.0):
                    need_reprice = True
            if urgency > 0.9 and not need_reprice:
                # Force closer at the end
                avg_price = np.mean([o['price'] for o in active]) if active else micro.fair_price
                if side == 'buy' and avg_price < target_near:
                    need_reprice = True
                if side == 'sell' and avg_price > target_near:
                    need_reprice = True

            if need_reprice and self._rate_limit_ok():
                self._cancel_all(active)
                active = []
                # Rebuild ladder with remaining qty and adjusted horizon
                ladder = self._build_ladder(
                    micro, side, remaining,
                    target_fill=CFG.FILL_TARGET,
                    horizon_s=max(horizon_left, 3.0)
                )
                if ladder:
                    active = self._place_ladder(side, ladder)
                else:
                    # No viable ladder → try Taker
                    log.info(f"[AFE] {self.symbol} no viable ladder → taker")
                    return self._execute_taker(side, remaining)

            time.sleep(max(CFG.FILL_RECHECK_MS / 1000.0, 0.2))

        # 3. Timeout or filled — cleanup
        active, total_filled, total_cost = self._sweep_fills(
            active, total_filled, total_cost
        )
        self._cancel_all(active)

        if total_filled <= 0:
            return None

        avg_price = total_cost / total_filled
        fill_rate = total_filled / qty

        # 4. Record for adaptation
        self.fill_history.append({
            'fill_rate': fill_rate, 'avg_price': avg_price,
            'elapsed': time.time() - t0, 'ts': time.time(),
            'side': side
        })
        self._adapt()
        return {'filled_qty': total_filled, 'avg_price': avg_price,
                'fill_rate': fill_rate, 'mode': 'maker'}

    # ─────────────────────────────────────────────────────────────
    def _adapt(self):
        """Adapt urgency and thresholds from recent outcomes."""
        if len(self.fill_history) < CFG.FILL_ADAPT_WINDOW:
            return
        recent = self.fill_history[-CFG.FILL_ADAPT_WINDOW:]
        avg_fill = float(np.mean([r['fill_rate'] for r in recent]))
        avg_time = float(np.mean([r['elapsed'] for r in recent]))

        # If fill rate low → increase urgency (approach mid faster)
        if avg_fill < CFG.FILL_TARGET - 0.15:
            self.urgency_kappa = min(self.urgency_kappa * 1.15, 6.0)
        elif avg_fill > CFG.FILL_TARGET + 0.10:
            self.urgency_kappa = max(self.urgency_kappa * 0.92, 0.5)

        # If taking too long, favor near levels (skew > 0)
        if avg_time > 0.7 * CFG.FILL_MAX_WAIT_S:
            self.ladder_skew = min(self.ladder_skew + 0.1, 1.5)
        elif avg_time < 0.3 * CFG.FILL_MAX_WAIT_S:
            self.ladder_skew = max(self.ladder_skew - 0.05, -0.5)

    # ─────────────────────────────────────────────────────────────
    def execute(self, side: str, qty: float, sig, ad, current_ci: int):
        """Entry point. Called from run_live."""
        ok, reason = signal_still_valid(ad, sig, current_ci)
        if not ok:
            log.info(f"[AFE] {self.symbol} skip: {reason}")
            return None

        mode = CFG.FILL_ENTRY_MODE.lower()

        if mode == "taker":
            return self._execute_taker(side, qty)

        if mode == "maker":
            return self._execute_maker(side, qty, sig, ad, current_ci)

        # hybrid
        result = self._execute_maker(side, qty, sig, ad, current_ci)
        if result is None:
            log.info(f"[AFE] {self.symbol} maker failed → taker")
            return self._execute_taker(side, qty)

        if result['fill_rate'] < 0.60:
            remaining = qty - result['filled_qty']
            if remaining > 0:
                topup = self._execute_taker(side, remaining)
                if topup:
                    tq = result['filled_qty'] + topup['filled_qty']
                    tc = (result['avg_price'] * result['filled_qty'] +
                          topup['avg_price'] * topup['filled_qty'])
                    return {'filled_qty': tq, 'avg_price': tc / max(tq, 1e-12),
                            'fill_rate': tq / qty, 'mode': 'hybrid'}
        return result


# ── Cache ────────────────────────────────────────────────────────
_ADAPTIVE_ENGINES: Dict[str, AdaptiveFillEngine] = {}

def _get_fill_engine(exchange, symbol: str) -> AdaptiveFillEngine:
    if symbol not in _ADAPTIVE_ENGINES:
        _ADAPTIVE_ENGINES[symbol] = AdaptiveFillEngine(exchange, symbol)
    return _ADAPTIVE_ENGINES[symbol]


def check_thermodynamic_apex(pos_action, entry_price, current_price, ad, fi):
    """
    مستشعر الأوج — σ-scaled thresholds when APEX_SIGMA_SCALED=True.

    Thresholds:
      - min_pnl:      κ_pnl × σ_bar  (default κ_pnl = 0.5)
      - energy_thr:   κ_e × σ_bar    (default κ_e = 0.5)
      - accel_thr:    κ_a × σ_bar    (default κ_a = 0.3)

    Falls back to absolute values (0.005, 0.005, 0.003) when flag is off.
    """
    if fi < 3:
        return False, ""

    # ── σ-scaled base ──
    try:
        sigma = float(ad.E_therm[fi]) if fi < len(ad.E_therm) else 0.01
        if not np.isfinite(sigma) or sigma <= 1e-6:
            sigma = 0.01
    except Exception:
        sigma = 0.01

    if getattr(CFG, 'APEX_SIGMA_SCALED', True):
        KAPPA_PNL = float(getattr(CFG, 'APEX_KAPPA_PNL', 0.5))
        KAPPA_E   = float(getattr(CFG, 'APEX_KAPPA_ENERGY', 0.5))
        KAPPA_A   = float(getattr(CFG, 'APEX_KAPPA_ACCEL', 0.3))
        min_pnl    = KAPPA_PNL * sigma
        energy_thr = KAPPA_E   * sigma
        accel_thr  = KAPPA_A   * sigma
    else:
        min_pnl    = 0.005
        energy_thr = 0.005
        accel_thr  = 0.003

    pnl = ((current_price - entry_price) / entry_price
           if pos_action == "BUY"
           else (entry_price - current_price) / entry_price)
    if pnl < min_pnl:
        return False, ""

    dF_window = ad.dF[fi - 2:fi + 1]
    sum_dF = np.sum(dF_window)

    accel_window = ad.geodesic_accel[fi - 2:fi + 1]
    accel_mean = np.mean(accel_window)

    energy_exhausted = (sum_dF > energy_thr)

    if pos_action == "BUY" and energy_exhausted and accel_mean < accel_thr:
        return True, "Apex: Action Integral Exhaustion"
    if pos_action == "SELL" and energy_exhausted and accel_mean > -accel_thr:
        return True, "Apex: Action Integral Exhaustion"

    return False, ""

def reconcile_positions(exchange, open_pos_live: Dict) -> Dict:
    """
    Fetch live positions from exchange, compare with local memory.
    - Positions in exchange but not in memory → add (unknown entry)
    - Positions in memory but not in exchange → remove (manual close / SL hit)
    - Positions with size mismatch → adjust
    """
    try:
        live_positions = exchange.fetch_positions()
    except Exception as e:
        log.error(f"[Reconcile] fetch_positions failed: {e}")
        return open_pos_live

    exchange_map = {}
    for p in live_positions:
        try:
            amt = float(p['info'].get('positionAmt', 0))
            if abs(amt) < 1e-12:
                continue
            sym = p['symbol']
            # ccxt symbol may be "BTC/USDT:USDT" — normalize
            sym_norm = sym.split(':')[0] if ':' in sym else sym
            entry_px = float(p['info'].get('entryPrice', 0) or p.get('entryPrice', 0) or 0)
            side = 'BUY' if amt > 0 else 'SELL'
            exchange_map[sym_norm] = {
                'qty': abs(amt),
                'entry': entry_px,
                'action': side
            }
        except Exception as e:
            log.debug(f"[Reconcile] parse error: {e}")

    # Remove from local any not on exchange
    to_del = []
    for sym in open_pos_live:
        if sym not in exchange_map:
            log.warning(f"[Reconcile] {sym} in memory but not on exchange — removing")
            to_del.append(sym)
    for sym in to_del:
        del open_pos_live[sym]

    # Update local quantities from exchange
    for sym, ex_pos in exchange_map.items():
        if sym in open_pos_live:
            local = open_pos_live[sym]
            if abs(local['qty'] - ex_pos['qty']) / max(ex_pos['qty'], 1e-9) > 0.01:
                log.warning(f"[Reconcile] {sym} qty mismatch: "
                            f"local={local['qty']} exchange={ex_pos['qty']}")
                local['qty'] = ex_pos['qty']
            # Fix entry to actual exchange entry
            if ex_pos['entry'] > 0:
                local['entry'] = ex_pos['entry']
        else:
            # Unknown position — adopt it with conservative defaults
            log.warning(f"[Reconcile] {sym} on exchange but not in memory — adopting")
            open_pos_live[sym] = {
                'action': ex_pos['action'],
                'entry': ex_pos['entry'],
                'qty': ex_pos['qty'],
                'sl': ex_pos['entry'] * (0.985 if ex_pos['action'] == 'BUY' else 1.015),
                'tp1': ex_pos['entry'] * (1.03 if ex_pos['action'] == 'BUY' else 0.97),
                'T_info': 0.0,
                'dyn_risk': 0.01,
                'entry_ts': time.time(),
                'adopted': True,
            }

    return open_pos_live

# ════════════════════════════════════════════════════════════════
# § 18.95  Persistent Symbol Metadata (Leverage / Margin / Setup)
# ════════════════════════════════════════════════════════════════

_SYMBOL_META: Dict[str, Dict] = {}
_SYMBOL_META_PATH: str = ""

# ════════════════════════════════════════════════════════════════
# § 18.94  Rate-Limit Tracker
# ════════════════════════════════════════════════════════════════

_RATE_TRACKER: Dict = {
    'window': [],          # list of (ts, weight)
    'total_this_min': 0.0,
    'rejected_count': 0,
    'last_report_ts': 0.0,
}

# Binance USDT-M defaults
_RATE_LIMIT_WEIGHT_PER_MIN = 2400
_RATE_LIMIT_SOFT_CAP = 0.75   # pause new placements if usage > 75%


def _rate_record(weight: float = 1.0) -> None:
    """Record an API call weight."""
    now = time.time()
    _RATE_TRACKER['window'].append((now, weight))
    # Prune older than 60s
    cutoff = now - 60.0
    _RATE_TRACKER['window'] = [
        (t, w) for (t, w) in _RATE_TRACKER['window'] if t >= cutoff
    ]
    _RATE_TRACKER['total_this_min'] = sum(w for _, w in _RATE_TRACKER['window'])


def _rate_usage() -> float:
    """Current usage fraction [0, 1]."""
    _rate_record(0.0)  # refresh
    return float(_RATE_TRACKER['total_this_min']) / _RATE_LIMIT_WEIGHT_PER_MIN


def _rate_can_place() -> bool:
    """True if rate usage is below soft cap."""
    return _rate_usage() < _RATE_LIMIT_SOFT_CAP


def _rate_report() -> None:
    """Log usage periodically."""
    now = time.time()
    if now - _RATE_TRACKER['last_report_ts'] < 300:
        return
    _RATE_TRACKER['last_report_ts'] = now
    usage = _rate_usage()
    if usage > 0.5:
        log.warning(f"[RateLimit] usage={usage*100:.1f}% "
                    f"(total={_RATE_TRACKER['total_this_min']:.0f}/min) "
                    f"rejected={_RATE_TRACKER['rejected_count']}")
    else:
        log.info(f"[RateLimit] usage={usage*100:.1f}%")

def load_symbol_meta(mode: str) -> Dict[str, Dict]:
    """Load persistent {sym: {leverage, margin_mode, setup_done}} from disk."""
    global _SYMBOL_META, _SYMBOL_META_PATH
    _SYMBOL_META_PATH = f"{CFG.SYMBOL_META_FILE}_{mode}.json"
    if os.path.exists(_SYMBOL_META_PATH):
        try:
            with open(_SYMBOL_META_PATH) as f:
                _SYMBOL_META = json.load(f)
            log.info(f"[Meta] Loaded {len(_SYMBOL_META)} symbols from {_SYMBOL_META_PATH}")
        except Exception as e:
            log.warning(f"[Meta] load failed: {e}")
            _SYMBOL_META = {}
    else:
        _SYMBOL_META = {}
    return _SYMBOL_META


def save_symbol_meta() -> None:
    """Persist symbol metadata atomically."""
    if not _SYMBOL_META_PATH:
        return
    try:
        _json_write_if_changed(_SYMBOL_META_PATH, _SYMBOL_META, indent=2)
    except Exception as e:
        log.warning(f"[Meta] save failed: {e}")


def ensure_symbol_setup(exchange, sym: str, target_leverage: int,
                        margin_mode: str = 'isolated') -> bool:
    """
    Ensure (leverage, margin_mode) is set for sym.
    CRITICAL: NEVER call set_leverage if a position exists — Binance rejects -4046.
    Returns True if leverage is now confirmed at target (or a safe value).
    """
    global _SYMBOL_META

    # ══ [ccxt 4.x FIX] Snap target to the symbol's actual tiers ══
    try:
        if sym not in _SYMBOL_LEV_TIERS:
            _max_lev = fetch_symbol_leverage_tiers(exchange, sym)
            if _max_lev is None:
                _max_lev = _fallback_max_leverage(sym, CFG)
            _register_leverage_tiers(sym, _max_lev)
        _tiers_for_sym = _SYMBOL_LEV_TIERS[sym][1]
        _snapped = [t for t in _tiers_for_sym
                    if int(t) <= int(target_leverage)]
        if _snapped:
            _new_lev = int(_snapped[-1])
        else:
            _new_lev = int(_tiers_for_sym[0]) if _tiers_for_sym else 1
        if _new_lev != int(target_leverage):
            log.info(f"[Setup] {sym} snap {target_leverage}x -> {_new_lev}x "
                     f"(max={_SYMBOL_LEV_TIERS[sym][0]}x)")
            target_leverage = _new_lev
    except Exception as _e:
        log.warning(f"[Setup] {sym} snap failed: {_e}")

    meta = _SYMBOL_META.get(sym, {})

    # Fast path: already set up with matching leverage
    if meta.get('setup_done') and int(meta.get('leverage', 0)) == target_leverage:
        return True

    # 1. Check for existing position
    has_pos = False
    try:
        positions = exchange.fetch_positions([sym])
        for p in positions:
            amt = float(p['info'].get('positionAmt', 0) or 0)
            if abs(amt) > 0:
                has_pos = True
                break
    except Exception as e:
        log.debug(f"[Setup] fetch_positions {sym}: {e}")

    if has_pos:
        # Read current leverage, do NOT change it
        # [ccxt 4.x FIX] Binance Demo returns None from fetch_leverage.
        try:
            lev_info = exchange.fetch_leverage(sym)
            if lev_info is None or not hasattr(lev_info, 'get'):
                cur_lev = target_leverage
            else:
                cur_lev = int(lev_info.get('leverage', target_leverage)
                              or target_leverage)
        except Exception:
            cur_lev = target_leverage
        _SYMBOL_META[sym] = {
            'leverage': cur_lev,
            'margin_mode': margin_mode,
            'setup_done': True,
            'reason': 'position_exists'
        }
        log.info(f"[Setup] {sym} position exists → keeping leverage={cur_lev}x (NOT changing)")
        save_symbol_meta()
        return True

    # 2. No position — safe to set
    try:
        exchange.set_margin_mode(margin_mode, sym)
    except Exception as e:
        msg = str(e).lower()
        if 'no need' not in msg and 'already' not in msg and '-4046' not in msg:
            log.debug(f"[Setup] margin {sym}: {e}")

    try:
        exchange.set_leverage(target_leverage, sym)
    except Exception as e:
        log.warning(f"[Setup] set_leverage {sym}→{target_leverage}x failed: {e}")
        return False

    # 3. Verify
    confirmed = target_leverage
    if CFG.SETUP_VERIFY_LEVERAGE:
        try:
            lev_info = exchange.fetch_leverage(sym)
            if lev_info is None or not hasattr(lev_info, 'get'):
                log.debug(f"[Setup] {sym} leverage verify unavailable on this "
                          f"exchange — assuming {target_leverage}x")
                confirmed = target_leverage
            else:
                confirmed = int(lev_info.get('leverage', target_leverage)
                                or target_leverage)
                if confirmed != target_leverage:
                    log.warning(f"[Setup] {sym} leverage mismatch: "
                                f"got {confirmed}x, wanted {target_leverage}x")
        except Exception as e:
            log.debug(f"[Setup] {sym} fetch_leverage verify failed: {e} "
                      f"(assuming {target_leverage}x)")
            confirmed = target_leverage

    _SYMBOL_META[sym] = {
        'leverage': confirmed,
        'margin_mode': margin_mode,
        'setup_done': True,
        'reason': 'fresh_setup',
        'updated_ts': time.time()
    }
    save_symbol_meta()
    log.info(f"[Setup] {sym} leverage={confirmed}x margin={margin_mode}")
    return True


def verify_fill(exchange, order_id: str, sym: str,
                timeout_s: float = 5.0) -> Optional[Dict]:
    """
    Poll order until terminal state. Returns:
      {'filled': bool, 'qty': float, 'avg_price': float, 'status': str}
    or None if still pending after timeout.
    """
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            o = exchange.fetch_order(order_id, sym)
            status = o.get('status')
            if status == 'closed':
                return {
                    'filled': True,
                    'qty': float(o.get('filled') or 0.0),
                    'avg_price': float(o.get('average') or o.get('price') or 0.0),
                    'status': 'closed'
                }
            if status in ('canceled', 'expired', 'rejected'):
                return {'filled': False, 'qty': 0.0, 'avg_price': 0.0, 'status': status}
        except Exception as e:
            log.debug(f"[VerifyFill] fetch_order {order_id} ({sym}) "
                      f"failed: {e}")
        time.sleep(0.25)
    return None  # still pending


def reconcile_state_machine(exchange, open_pos_live: Dict,
                            symbols: List[str]) -> Dict:
    """
    Full sync between local memory and exchange. Handles:
    - Position exists on exchange but not local → adopt
    - Position exists locally but not exchange → clear
    - Position size mismatch → update
    """
    try:
        live_positions = exchange.fetch_positions(symbols)
    except Exception as e:
        log.warning(f"[Reconcile] fetch_positions failed: {e}")
        return open_pos_live

    exch_map = {}
    for p in live_positions:
        try:
            amt = float(p['info'].get('positionAmt', 0) or 0)
            if abs(amt) < 1e-12:
                continue
            sym_norm = p['symbol'].split(':')[0] if ':' in p['symbol'] else p['symbol']
            exch_map[sym_norm] = {
                'qty': abs(amt),
                'entry': float(p['info'].get('entryPrice', 0) or 0),
                'side': 'BUY' if amt > 0 else 'SELL',
            }
        except Exception:
            continue

    changed = 0

    # Remove local-only positions
    for sym in list(open_pos_live.keys()):
        if sym not in exch_map:
            log.warning(f"[Reconcile] {sym} local-only → removing")
            del open_pos_live[sym]
            changed += 1

    # Adopt / update exchange positions
    for sym, ex in exch_map.items():
        if sym in open_pos_live:
            loc = open_pos_live[sym]
            if abs(loc.get('qty', 0) - ex['qty']) / max(ex['qty'], 1e-9) > 0.01:
                log.warning(f"[Reconcile] {sym} qty: local={loc.get('qty')} → {ex['qty']}")
                loc['qty'] = ex['qty']
                changed += 1
            if ex['entry'] > 0:
                loc['entry'] = ex['entry']
        else:
            log.warning(f"[Reconcile] {sym} exchange-only → adopting")
            # [DUPLICATE-FIX] use pending geometry if available
            _pending_vals = None
            _pending_rec = _PENDING_ORDERS.get(sym)
            if _pending_rec is not None:
                _p_sl_dist = float(_pending_rec.get('orig_sl_dist') or 0)
                _p_tp_dist = float(_pending_rec.get('orig_tp_dist') or 0)
                if _p_sl_dist > 0 and _p_tp_dist > 0:
                    _pending_vals = {
                        'sl_dist': _p_sl_dist,
                        'tp_dist': _p_tp_dist,
                        'T_info': float(_pending_rec.get('T_info') or 0),
                        'dyn_risk': float(_pending_rec.get('dyn_risk') or 0.01),
                    }
                    log.info(
                        f"[Reconcile] {sym} using pending geometry: "
                        f"sl_dist={_p_sl_dist:.6f} tp_dist={_p_tp_dist:.6f}"
                    )

            if _pending_vals is not None:
                if ex['side'] == 'BUY':
                    _adopted_sl = ex['entry'] - _pending_vals['sl_dist']
                    _adopted_tp = ex['entry'] + _pending_vals['tp_dist']
                else:
                    _adopted_sl = ex['entry'] + _pending_vals['sl_dist']
                    _adopted_tp = ex['entry'] - _pending_vals['tp_dist']
                open_pos_live[sym] = {
                    'action': ex['side'],
                    'entry': ex['entry'],
                    'qty': ex['qty'],
                    'sl': _adopted_sl,
                    'tp1': _adopted_tp,
                    'T_info': _pending_vals['T_info'],
                    'dyn_risk': _pending_vals['dyn_risk'],
                    'entry_ts': time.time(),
                    'adopted': True,
                    'sl_dist_initial': _pending_vals['sl_dist'],
                }
                _PENDING_ORDERS.pop(sym, None)
            else:
                open_pos_live[sym] = {
                    'action': ex['side'],
                    'entry': ex['entry'],
                    'qty': ex['qty'],
                    'sl': ex['entry'] * (0.985 if ex['side'] == 'BUY' else 1.015),
                    'tp1': ex['entry'] * (1.03 if ex['side'] == 'BUY' else 0.97),
                    'T_info': 0.0,
                    'dyn_risk': 0.01,
                    'entry_ts': time.time(),
                    'adopted': True,
                }
            changed += 1

    if changed:
        log.info(f"[Reconcile] {changed} changes applied")
    return open_pos_live


# ════════════════════════════════════════════════════════════════
# § 18.97  ML Filter — Live Tracking
# ════════════════════════════════════════════════════════════════

_ML_LIVE_STATS: Dict = {
    'unique_seen': 0,
    'unique_kept': 0,
    'unique_rejected': 0,
    'last_seen': {},      # {(sym, close_idx): 'kept'|'rejected'}
    'last_report_ts': 0.0,
}


def filter_signals_ml_live(signals, assets) -> List:
    """
    Live-mode ML filter with per-(sym, close_idx) memoization.

    Avoids re-evaluating the same signal on every poll. Backtest doesn't
    need this because each signal is evaluated once; Live sees the same
    signal across many polls until a new candle closes.

    Returns signals that pass the filter (or all, if filter disabled).
    """
    if not CFG.ML_FILTER_ENABLED or _ML_MODEL is None or _ML_SCALER is None:
        return signals

    kept = []
    for sig in signals:
        ad = assets.get(sig.symbol)
        if ad is None:
            kept.append(sig)
            continue

        key = (sig.symbol, int(sig.close_idx))

        # Memoization: already evaluated? reuse verdict
        prev = _ML_LIVE_STATS['last_seen'].get(key)
        if prev == 'kept':
            kept.append(sig)
            continue
        if prev == 'rejected':
            continue

        # Fresh evaluation
        try:
            feat = _extract_ml_features(sig, ad)[:_ML_EXPECTED_N].reshape(1, -1)
            feat_s = _ML_SCALER.transform(feat)
            p_win = float(_ML_MODEL.predict_proba(feat_s)[0, 1])
        except Exception as e:
            log.debug(f"[ML-Live] {sig.symbol} feature error: {e}")
            kept.append(sig)
            continue

        _ML_LIVE_STATS['unique_seen'] += 1
        if p_win >= CFG.ML_FILTER_THRESHOLD:
            kept.append(sig)
            _ML_LIVE_STATS['unique_kept'] += 1
            _ML_LIVE_STATS['last_seen'][key] = 'kept'
        else:
            _ML_LIVE_STATS['unique_rejected'] += 1
            _ML_LIVE_STATS['last_seen'][key] = 'rejected'
            # Show top-3 failing pattern indicators
            _feat = feat.flatten()
            _pat = []
            if _feat[28] < 0.2: _pat.append("doji")
            if _feat[29] > 0.6 or _feat[30] > 0.6: _pat.append("wick")
            if _feat[31] >= 3: _pat.append("consec")
            if _feat[35] != 0 and np.sign(_feat[35]) != (1 if sig.action == "BUY" else -1):
                _pat.append("trend_1h_against")
            if _feat[40] < -0.2: _pat.append("vol_price_div")
            if _feat[47] < 0.15 or _feat[47] > 0.85: _pat.append("range_edge")
            if _feat[50] > 0.85: _pat.append("atr_spike")
            _pat_str = ",".join(_pat) if _pat else "none"

            log.info(f"[ML-Live] {sig.symbol} {sig.action} "
                     f"close_idx={sig.close_idx} rejected "
                     f"(p_win={p_win:.3f} < {CFG.ML_FILTER_THRESHOLD:.2f}) "
                     f"[patterns: {_pat_str}]")

    # Prune memo: keep only last 500 entries
    if len(_ML_LIVE_STATS['last_seen']) > 500:
        keys = list(_ML_LIVE_STATS['last_seen'].keys())
        for k in keys[:-200]:
            _ML_LIVE_STATS['last_seen'].pop(k, None)

    return kept


def log_ml_live_stats():
    """Log ML filter stats every ~5 minutes."""
    now = time.time()
    if now - _ML_LIVE_STATS['last_report_ts'] < 300:
        return
    _ML_LIVE_STATS['last_report_ts'] = now

    seen = _ML_LIVE_STATS['unique_seen']
    if seen == 0:
        return

    kept = _ML_LIVE_STATS['unique_kept']
    rej = _ML_LIVE_STATS['unique_rejected']
    rej_pct = 100.0 * rej / seen
    log.info(f"[ML-Live] stats: seen={seen}, kept={kept}, "
             f"rejected={rej} ({rej_pct:.1f}%)")

# ════════════════════════════════════════════════════════════════
# § 18.92  Live AssetData Cache
# ════════════════════════════════════════════════════════════════

_LIVE_ASSET_CACHE: Dict[Tuple[str, str, int], "AssetData"] = {}
_LIVE_KM_CACHE: Dict[str, Dict] = {}   # {sym: {'km', 'k', 'k_req', 'ts'}}
_LIVE_CONSUMED_SIGNALS: Dict[str, float] = {}
_LIVE_CONSUMED_PATH: str = ""
_LIVE_SIG_FAIL_COUNTS: Dict[str, int] = {}


def _live_sig_key(sym: str, sig) -> str:
    try:
        _ts = pd.Timestamp(sig.timestamp)
        if _ts.tz is None:
            _ts = _ts.tz_localize('UTC')
        return f"{sym}|{int(_ts.timestamp())}|{sig.action}"
    except Exception:
        return f"{sym}|{int(getattr(sig, 'close_idx', 0))}|{getattr(sig, 'action', '?')}"


def _load_live_consumed_signals(mode: str) -> None:
    global _LIVE_CONSUMED_SIGNALS, _LIVE_CONSUMED_PATH
    _LIVE_CONSUMED_PATH = f"live_consumed_signals_{mode}.json"
    _LIVE_CONSUMED_SIGNALS = {}
    if os.path.exists(_LIVE_CONSUMED_PATH):
        try:
            with open(_LIVE_CONSUMED_PATH, "r", encoding="utf-8") as _f:
                raw = json.load(_f)
            now = time.time()
            _LIVE_CONSUMED_SIGNALS = {
                str(k): float(v)
                for k, v in raw.items()
                if now - float(v) < 172800.0
            }
            log.info(f"[LiveSig] Restored {len(_LIVE_CONSUMED_SIGNALS)} consumed signal keys")
        except Exception as _e:
            log.warning(f"[LiveSig] load failed: {_e}")
            _LIVE_CONSUMED_SIGNALS = {}


def _save_live_consumed_signals() -> None:
    if not _LIVE_CONSUMED_PATH:
        return
    try:
        now = time.time()
        for _k in [k for k, v in _LIVE_CONSUMED_SIGNALS.items() if now - float(v) >= 172800.0]:
            _LIVE_CONSUMED_SIGNALS.pop(_k, None)
        _json_write_if_changed(_LIVE_CONSUMED_PATH, _LIVE_CONSUMED_SIGNALS, indent=1)
    except Exception as _e:
        log.debug(f"[LiveSig] save failed: {_e}")


def _is_live_signal_consumed(sym: str, sig) -> bool:
    return _live_sig_key(sym, sig) in _LIVE_CONSUMED_SIGNALS


def _mark_live_signal_consumed(sym: str, sig) -> None:
    _k = _live_sig_key(sym, sig)
    _LIVE_CONSUMED_SIGNALS[_k] = time.time()
    _LIVE_SIG_FAIL_COUNTS.pop(_k, None)
_LIVE_ASSET_CACHE_STATS = {
    'hits': 0,
    'misses': 0,
    'evictions': 0,
    'last_report_ts': 0.0,
}
# ══ [DEGENERATE-CACHE] Remember failures per (sym, tf, last_closed_ts) ══
# Prevents reprocessing the same degenerate asset every 5 seconds.
_DEGENERATE_CACHE: Dict[Tuple[str, str, int], float] = {}
# ══ [PERF-FIX] Raised 500 → 5000 ══
# With 40-60 symbols on 1h, ~50 new keys accumulate per hour. 500 was
# self-flushing constantly. 5000 gives 4+ days of headroom.
_DEGENERATE_CACHE_MAX = 5000

# ══ [DEGENERATE-STREAK] Ban chronically failing symbols ══
# MEW-like symbols burn 5-15s per bar on the K-Fallback loop
# (K=25 → 12 → 6 → 3 → 2). After 10 consecutive failures the symbol
# is skipped for the rest of the session.
_DEGENERATE_STREAK: Dict[str, int] = {}
_DEGENERATE_BAN_THRESHOLD: int = 10

# ══ [LAYER 5] LiqProximity trigger counter ══
_LIQ_EMERGENCY_STATS: Dict = {
    'triggers': 0,
    'last_warned_at': 0.0,
}


def _degenerate_get(sym: str, tf: str, last_closed_ts: int) -> bool:
    """True if (sym, tf, bar) was already marked as degenerate."""
    return (sym, tf, last_closed_ts) in _DEGENERATE_CACHE


def _degenerate_put(sym: str, tf: str, last_closed_ts: int) -> None:
    """Mark (sym, tf, bar) as degenerate (auto-evict when cache grows)."""
    _DEGENERATE_CACHE[(sym, tf, last_closed_ts)] = time.time()
    # [PERF-FIX] Track consecutive failures per symbol
    _DEGENERATE_STREAK[sym] = _DEGENERATE_STREAK.get(sym, 0) + 1
    # [REV-FIX v2] bans expire (was: banned for the whole process lifetime)
    if (_DEGENERATE_STREAK[sym] >= _DEGENERATE_BAN_THRESHOLD
            and sym not in _DEGENERATE_BAN_UNTIL):
        _DEGENERATE_BAN_UNTIL[sym] = time.time() + float(
            getattr(CFG, 'DEGENERATE_BAN_TTL_S', 86400.0))
        log.warning(f"[Degenerate-Ban] {sym} banned for "
                    f"{getattr(CFG, 'DEGENERATE_BAN_TTL_S', 86400.0)/3600:.0f}h")
    if len(_DEGENERATE_CACHE) > _DEGENERATE_CACHE_MAX:
        # Drop oldest 100 by insertion order
        for k in list(_DEGENERATE_CACHE.keys())[:100]:
            _DEGENERATE_CACHE.pop(k, None)


def _last_closed_bar_ts(df, tf_seconds: int) -> int:
    """
    Timestamp (as int) of the last CLOSED bar in the dataframe.
    Returns 0 if there is no closed bar.

    In Live, df.iloc[-1] is the currently-forming bar. df.iloc[-2]
    is the last closed bar. Its timestamp is stable until the next
    closed bar arrives (i.e., for tf_seconds).
    """
    if df is None or len(df) < 2:
        return 0
    try:
        return int(df.index[-2].value)
    except Exception:
        return 0


def _live_cache_get(sym: str, tf: str, last_closed_ts: int) -> Optional["AssetData"]:
    if not CFG.LIVE_ASSET_CACHE_ENABLED or last_closed_ts == 0:
        return None
    key = (sym, tf, last_closed_ts)
    ad = _LIVE_ASSET_CACHE.get(key)
    if ad is not None:
        _LIVE_ASSET_CACHE_STATS['hits'] += 1
        return ad
    _LIVE_ASSET_CACHE_STATS['misses'] += 1
    return None


def _live_cache_put(sym: str, tf: str, last_closed_ts: int, ad: "AssetData") -> None:
    if not CFG.LIVE_ASSET_CACHE_ENABLED or last_closed_ts == 0 or ad is None:
        return
    key = (sym, tf, last_closed_ts)
    _LIVE_ASSET_CACHE[key] = ad

    # Eviction: cap size
    if len(_LIVE_ASSET_CACHE) > CFG.LIVE_ASSET_CACHE_MAX:
        # Drop oldest entries (FIFO on insertion order)
        overflow = len(_LIVE_ASSET_CACHE) - CFG.LIVE_ASSET_CACHE_MAX
        for old_key in list(_LIVE_ASSET_CACHE.keys())[:overflow]:
            _LIVE_ASSET_CACHE.pop(old_key, None)
            _LIVE_ASSET_CACHE_STATS['evictions'] += 1


def _live_cache_prune_stale(current_last_closed: Dict[str, int]) -> int:
    """
    Remove entries whose last_closed_ts is older than the current one
    for the same (sym, tf), BUT ONLY when a strictly newer entry exists
    for that (sym, tf).

    [ROBUST-PRUNE] Rationale: if process_asset fails transiently this
    cycle (degenerate KMeans, insufficient bars, etc.), no new entry is
    stored. Deleting the old entry would leave the symbol with no ad,
    making assets[sym] empty and cascading into a total signal blackout.
    Keeping the previous entry alive ensures a working fallback until a
    fresh ad is computed.
    """
    removed = 0
    # Map (sym, tf) -> set of timestamps currently present
    _by_sym: Dict = defaultdict(set)
    for key in list(_LIVE_ASSET_CACHE.keys()):
        _sym, _tf, _ts = key
        _by_sym[(_sym, _tf)].add(_ts)

    for key in list(_LIVE_ASSET_CACHE.keys()):
        sym, tf, ts = key
        cur_ts = current_last_closed.get(sym, ts)
        if ts >= cur_ts:
            continue
        # Prune only if a strictly newer entry exists for the same (sym,tf)
        _newer = [t for t in _by_sym.get((sym, tf), set()) if t > ts]
        if _newer:
            _LIVE_ASSET_CACHE.pop(key, None)
            _by_sym[(sym, tf)].discard(ts)
            removed += 1
    return removed


def _live_cache_log_stats() -> None:
    now = time.time()
    if now - _LIVE_ASSET_CACHE_STATS['last_report_ts'] < 300:
        return
    _LIVE_ASSET_CACHE_STATS['last_report_ts'] = now
    h = _LIVE_ASSET_CACHE_STATS['hits']
    m = _LIVE_ASSET_CACHE_STATS['misses']
    e = _LIVE_ASSET_CACHE_STATS['evictions']
    total = h + m
    if total == 0:
        return
    hit_rate = 100.0 * h / total
    log.info(f"[LiveCache] hits={h}, misses={m} ({hit_rate:.1f}%), "
             f"evictions={e}, entries={len(_LIVE_ASSET_CACHE)}")

# ════════════════════════════════════════════════════════════════
# § 18.93  Pending Orders (Non-Blocking Entry)
# ════════════════════════════════════════════════════════════════

_PENDING_ORDERS: Dict[str, Dict] = {}
_PENDING_ORDERS_PATH: str = ""

# ════════════════════════════════════════════════════════════════
# § 18.94  Watched Signals — Watch-Then-Trigger State
# ════════════════════════════════════════════════════════════════

_WATCHED_SIGNALS: Dict[str, Dict] = {}
_WATCHED_SIGNALS_PATH: str = ""


def load_watched_signals(mode: str) -> Dict[str, Dict]:
    if WATCH_REMOVED:
        return {}
    global _WATCHED_SIGNALS, _WATCHED_SIGNALS_PATH
    _WATCHED_SIGNALS_PATH = f"{CFG.WATCH_FILE_PREFIX}_{mode}.json"
    if os.path.exists(_WATCHED_SIGNALS_PATH):
        try:
            with open(_WATCHED_SIGNALS_PATH) as f:
                _WATCHED_SIGNALS = json.load(f)
            log.info(f"[Watch] Restored {len(_WATCHED_SIGNALS)} "
                     f"watched signals")
        except Exception as e:
            log.warning(f"[Watch] load failed: {e}")
            _WATCHED_SIGNALS = {}
    else:
        _WATCHED_SIGNALS = {}
    return _WATCHED_SIGNALS


def save_watched_signals() -> None:
    if WATCH_REMOVED:
        return None
    if not _WATCHED_SIGNALS_PATH:
        return
    try:
        tmp = _WATCHED_SIGNALS_PATH + ".tmp"
        serializable = {}
        for sym, rec in _WATCHED_SIGNALS.items():
            _r = {}
            for k, v in rec.items():
                if k in ('signal_ref', 'ad_ref'):
                    continue
                if isinstance(v, (np.floating, np.integer)):
                    v = v.item()
                elif isinstance(v, np.ndarray):
                    continue
                _r[k] = v
            serializable[sym] = _r
        with open(tmp, 'w') as f:
            json.dump(serializable, f, indent=2)
        os.replace(tmp, _WATCHED_SIGNALS_PATH)
    except Exception as e:
        log.warning(f"[Watch] save failed: {e}")

# ════════════════════════════════════════════════════════════════
# § 18.95  Watch — Helpers
# ════════════════════════════════════════════════════════════════

def _watch_proximity_ok(p_now: float, tunnel_p: float,
                         sigma_bar: float) -> bool:
    """Condition (a): |p_now − tunnel| ≤ κ · σ_bar · tunnel."""
    if p_now <= 0 or tunnel_p <= 0 or sigma_bar <= 0:
        return False
    dist = abs(p_now - tunnel_p)
    kappa = float(getattr(CFG, 'WATCH_PROX_KAPPA', 0.5))
    return dist <= kappa * sigma_bar * tunnel_p

def _watch_compute_entry_offset(tunnel_p: float, sigma_bar: float,
                                 adv_usd: float,
                                 exchange=None,
                                 symbol: Optional[str] = None,
                                 qty: float = 0.0) -> float:
    """
    Returns the price offset to place beyond tunnel_entry_p,
    in the direction that guarantees fill on touch.

      BUY : order = tunnel + offset
      SELL: order = tunnel − offset

    The offset is:
      max( tick_size,
           κ_vol × σ_bar × tunnel × adv_mult,
           order_size_impact,
           min_bps × tunnel )
      capped at max_bps × tunnel.
    """
    # ── Floor 1: tick size ──
    tick = 0.0
    if exchange is not None and symbol is not None:
        try:
            tick = _get_tick_size(exchange, symbol) or 0.0
        except Exception:
            tick = 0.0
    if tick <= 0:
        tick = tunnel_p * 1e-6   # 0.1 bps fallback

    # ── Floor 2: σ_bar × κ × ADV multiplier ──
    sig = max(float(sigma_bar), 1e-6)
    vol_off = float(CFG.WATCH_OFFSET_VOL_KAPPA) * sig * tunnel_p

    try:
        _adv = float(adv_usd)
    except Exception:
        _adv = 1e8
    adv_mult = 5.0
    for thresh, mult in getattr(CFG, 'WATCH_OFFSET_ADV_TIERS',
                                 ((1e10, 1.0), (1e9, 1.3), (1e8, 1.8),
                                  (1e7, 3.0), (0.0, 5.0))):
        if _adv >= thresh:
            adv_mult = float(mult)
            break
    vol_off *= adv_mult

    # ── Floor 3: order-size impact ──
    size_off = 0.0
    if qty > 0 and _adv > 0:
        hourly_adv = _adv / 24.0
        participation = (qty * tunnel_p) / max(hourly_adv, 1.0)
        size_off = tunnel_p * min(0.0005, participation * 0.005)

    # ── Combine & clamp ──
    min_abs = tunnel_p * float(CFG.WATCH_OFFSET_MIN_BPS) * 1e-4
    max_abs = tunnel_p * float(CFG.WATCH_OFFSET_MAX_BPS) * 1e-4
    off = max(tick, vol_off, size_off, min_abs)
    off = min(off, max_abs)
    return float(off)

def _find_swing_in_window(ad, end_ci: int, lookback: int, kind: str):
    """Most recent swing low/high within [end_ci-lookback, end_ci)."""
    try:
        lo = max(1, int(end_ci) - int(lookback))
        hi = min(int(end_ci), len(ad.lows) - 1)
        if hi - lo < 3:
            return None, -1
        if kind == "low":
            arr = ad.lows
            for j in range(hi - 1, lo, -1):
                if arr[j] < arr[j-1] and arr[j] < arr[j+1]:
                    return float(arr[j]), int(j)
        else:
            arr = ad.highs
            for j in range(hi - 1, lo, -1):
                if arr[j] > arr[j-1] and arr[j] > arr[j+1]:
                    return float(arr[j]), int(j)
    except Exception:
        pass
    return None, -1


def _watch_sl_structure_ok(ad, sig, sl_to_check: float,
                            tunnel_p: float, current_ci: int) -> bool:
    """
    Condition (b): the SL that will actually be used must be protected
    by a recent swing.
      BUY : sl_to_check < swing_low − buffer < tunnel_p
      SELL: tunnel_p < swing_high + buffer < sl_to_check
    """
    try:
        lookback = int(getattr(CFG, 'WATCH_SWING_LOOKBACK', 60))
        buf_mult = float(getattr(CFG, 'WATCH_SWING_BUFFER_MULT', 0.3))
        atr = (float(ad.atr14[current_ci])
               if 0 <= current_ci < len(ad.atr14) else 0.0)
        if atr <= 0:
            atr = max(abs(tunnel_p - sl_to_check) * 0.1, 1e-9)
        buffer = buf_mult * atr

        if sig.action == "BUY":
            sw, _ = _find_swing_in_window(ad, current_ci, lookback, "low")
            if sw is None:
                return False
            return (sl_to_check < sw - buffer) and (sw - buffer < tunnel_p)
        else:
            sw, _ = _find_swing_in_window(ad, current_ci, lookback, "high")
            if sw is None:
                return False
            return (sl_to_check > sw + buffer) and (sw + buffer > tunnel_p)
    except Exception as e:
        log.debug(f"[Watch] sl_structure_ok failed: {e}")
        return False


def _watch_opportunity_alive(ad, sig, current_ci: int,
                              current_fi: int) -> bool:
    """
    Reuses existing physics to test if the signal is still valid.
    Four gates: P_activation, score freshness, accel/friction, delta_gap.
    """
    try:
        if current_fi < 3 or current_fi >= len(ad.score):
            return False

        geo_a = float(ad.geodesic_accel[current_fi])
        fric = float(ad.friction[current_fi]) + 1e-6
        T_info = float(ad.T_info[current_fi])
        force_mag = abs(geo_a) + 1e-9

        # Gate 1 — P_activation
        P_act = float(np.exp(-fric / (force_mag * T_info)))
        if P_act < float(getattr(CFG, 'WATCH_OPP_P_ACT_MIN', 0.35)):
            return False

        # Gate 2 — score freshness
        sc_now = float(ad.score[current_fi])
        sc_orig = float(getattr(sig, 'score', 0.0))
        if sc_orig > 0:
            if sc_now < float(getattr(CFG, 'WATCH_OPP_SCORE_RATIO', 0.85)) * sc_orig:
                return False

        # Gate 3 — accel/friction explosion in the wrong direction
        ratio = abs(geo_a) / max(fric, 1e-9)
        if ratio > float(getattr(CFG, 'WATCH_OPP_ACCEL_RATIO_MAX', 2.0)):
            # BUY: dangerous if accel is strongly downward (negative)
            # SELL: dangerous if accel is strongly upward (positive)
            if sig.action == "BUY" and geo_a < 0:
                return False
            if sig.action == "SELL" and geo_a > 0:
                return False

        # Gate 4 — equilibrium gap
        dgap = (float(ad.delta_gap[current_fi])
                if current_fi < len(ad.delta_gap) else 0.0)
        if dgap > float(getattr(CFG, 'MAX_EQUILIBRIUM_GAP', 0.35)):
            return False

        return True
    except Exception as e:
        log.debug(f"[Watch] opportunity_alive failed: {e}")
        return False


def register_watch_signal(sym: str, sig, ad) -> bool:
    if WATCH_REMOVED:
        return False
    """
    Register a signal for watching (no exchange call).
    Returns True if newly registered, False if duplicate.
    """
    if sym in _WATCHED_SIGNALS:
        log.debug(f"[Watch] {sym} already watched — skip")
        return False
    if sym in _PENDING_ORDERS:
        log.debug(f"[Watch] {sym} has pending order — skip")
        return False

    cur_ci = max(0, len(ad.closes) - 2)
    cur_fi = cur_ci - ad.feat_start
    if cur_fi < 0 or cur_fi >= len(ad.score):
        return False

    try:
        geo_a0 = float(ad.geodesic_accel[sig.feat_idx])
        fric0 = float(ad.friction[sig.feat_idx]) + 1e-6
        T_info0 = float(ad.T_info[sig.feat_idx])
        P_act0 = float(np.exp(-fric0 / ((abs(geo_a0) + 1e-9) * T_info0)))
    except Exception:
        P_act0 = 1.0

    _WATCHED_SIGNALS[sym] = {
        'sym': sym,
        'action': str(sig.action),
        'tunnel_entry_p': float(sig.price),
        'sl': float(sig.sl),
        'tp1': float(sig.tp1),
        'score': float(sig.score),
        'orig_P_act': float(P_act0),
        'close_idx': int(sig.close_idx),
        'feat_idx': int(sig.feat_idx),
        'T_info_val': float(sig.T_info_val),
        'dyn_risk': float(sig.dynamic_risk),
        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0) or sig.price),
        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)),
        'registered_at': time.time(),
        'signal_ref': sig,
        'ad_ref': ad,
    }
    log.info(f"[Watch] {sig.action} {sym} registered @ "
             f"tunnel={sig.price:.6f} sl={sig.sl:.6f} "
             f"score={float(sig.score):.2f}")
    return True


def monitor_watch_signals(exchange, open_pos_live: Dict,
                           assets: Optional[Dict] = None,
                           loop_iter: int = 0) -> None:
    if WATCH_REMOVED:
        return None
    """
    Iterate over watched signals. When (a) proximity + (b) SL-structure
    are both satisfied → hand off to place_pending_entry.
    Timeout / physics collapse → drop.
    """
    if not _WATCHED_SIGNALS:
        return

    _max_age_bars = max(3, effective_bars(
        int(getattr(CFG, 'UNIFIED_MAX_AGE_BARS_1H', 12))
    ))
    _phase1_timeout = max(3, effective_bars(
        int(getattr(CFG, 'WATCH_PHASE1_TIMEOUT_BARS_1H', 16))
    ))
    _triggers_this_cycle = 0
    _max_per_cycle = int(getattr(CFG, 'WATCH_MAX_PER_CYCLE', 5))

    for sym in list(_WATCHED_SIGNALS.keys()):
        rec = _WATCHED_SIGNALS[sym]

        # ── Re-hydrate ad / sig on restart ──
        ad = rec.get('ad_ref')
        if ad is None and assets is not None:
            ad = assets.get(sym)
        if ad is None:
            log.debug(f"[Watch] {sym} no AssetData — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        sig = rec.get('signal_ref')
        if sig is None:
            from types import SimpleNamespace as _SNS
            sig = _SNS(
                symbol=sym,
                action=str(rec.get('action', 'BUY')),
                price=float(rec.get('tunnel_entry_p', 0)),
                sl=float(rec.get('sl', 0)),
                tp1=float(rec.get('tp1', 0)),
                score=float(rec.get('score', 0)),
                close_idx=int(rec.get('close_idx', 0)),
                feat_idx=int(rec.get('feat_idx', 0)),
                T_info_val=float(rec.get('T_info_val', 0)),
                dynamic_risk=float(rec.get('dyn_risk', 0.01)),
                entry_ref_price=float(rec.get('entry_ref_price', 0)),
                entry_base_dip=float(rec.get('entry_base_dip', 0)),
            )
            rec['signal_ref'] = sig

        # ── Current bar / feature index ──
        cur_ci = max(0, len(ad.closes) - 2)
        cur_fi = cur_ci - ad.feat_start
        if cur_fi < 0 or cur_fi >= len(ad.score):
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        bars_elapsed = cur_ci - int(rec['close_idx'])

        # ── Timeouts ──
        if bars_elapsed > _phase1_timeout:
            log.info(f"[Watch] {sym} expired "
                     f"(age={bars_elapsed}>{_phase1_timeout}) — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue
        if bars_elapsed > _max_age_bars:
            log.info(f"[Watch] {sym} signal aged out "
                     f"(age={bars_elapsed}>{_max_age_bars}) — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        # ── Physics collapse → abort ──
        sc_now = float(ad.score[cur_fi])
        if sc_now < float(getattr(CFG, 'WATCH_PHASE1_ABORT_SCORE', 0.5)) * float(rec['score']):
            log.info(f"[Watch] {sym} physics collapsed "
                     f"(score {rec['score']:.2f}→{sc_now:.2f}) — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        try:
            geo_a = float(ad.geodesic_accel[cur_fi])
            fric = float(ad.friction[cur_fi]) + 1e-6
            T_info = float(ad.T_info[cur_fi])
            P_act_now = float(np.exp(-fric / ((abs(geo_a) + 1e-9) * T_info)))
        except Exception:
            P_act_now = 1.0
        if P_act_now < float(getattr(CFG, 'WATCH_PHASE1_ABORT_P_ACT', 0.30)):
            log.info(f"[Watch] {sym} P_activation collapsed "
                     f"(P={P_act_now:.3f}) — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        # ── Condition (a): proximity ──
        p_now = float(ad.closes[cur_ci])
        tunnel_p = float(rec['tunnel_entry_p'])
        try:
            sigma_bar = (float(ad.E_therm[cur_fi])
                         if cur_fi < len(ad.E_therm) else 0.01)
            if not np.isfinite(sigma_bar) or sigma_bar <= 1e-6:
                sigma_bar = 0.01
        except Exception:
            sigma_bar = 0.01

        if not _watch_proximity_ok(p_now, tunnel_p, sigma_bar):
            continue

        # ═══════════════════════════════════════════════════════════
        # [OFFSET-SEMANTICS — Watch convention]
        # ═══════════════════════════════════════════════════════════
        # Reference = tunnel_entry_p (the deep mean-reversion target,
        #             already far below market for BUY).
        # Direction = TOWARD market (the "eager" convention):
        #     BUY  →  order = tunnel + offset   (above tunnel,
        #                                       fills as market descends)
        #     SELL →  order = tunnel − offset   (below tunnel,
        #                                       fills as market ascends)
        #
        # This is the opposite sign of _compute_entry_target, but the
        # trading intent is IDENTICAL: both place the order BETWEEN
        # the theoretical entry and the current market, guaranteeing
        # a maker fill on the way to the target.
        #
        # The difference in sign is purely because the reference point
        # is different: _compute_entry_target anchors at market close
        # (so it moves AWAY from market), while this watch logic
        # anchors at the tunnel (so it moves TOWARD market).
        # ═══════════════════════════════════════════════════════════
        _qty_tmp = float(rec.get('qty', 0.0) or 0.0)
        _adv_now = 1e8
        try:
            if cur_ci < len(ad.adv_usd):
                _adv_now = float(ad.adv_usd[cur_ci])
        except Exception:
            pass

        _offset = _watch_compute_entry_offset(
            tunnel_p=tunnel_p,
            sigma_bar=sigma_bar,
            adv_usd=_adv_now,
            exchange=exchange,
            symbol=sym,
            qty=_qty_tmp,
        )

        # أمرنا يواجه السعر الهابط/الصاعد ليملأ عند أول تلامس
        if sig.action == "BUY":
            _expected_entry = tunnel_p + _offset
            _effective_sl = _expected_entry - abs(
                float(rec['sl']) - tunnel_p
            )
        else:
            _expected_entry = tunnel_p  - _offset
            _effective_sl = _expected_entry + abs(
                float(rec['sl']) - tunnel_p
            )

        # ── Condition (b): SL structure (using effective SL) ──
        if not _watch_sl_structure_ok(
                ad, sig, _effective_sl, tunnel_p, cur_ci):
            log.debug(
                f"[Watch] {sym} proximity OK but effective SL "
                f"{_effective_sl:.6f} not protected — keep watching"
            )
            continue

        # ══════════════════════════════════════════════════════
        # TRIGGER
        # ══════════════════════════════════════════════════════
        if _triggers_this_cycle >= _max_per_cycle:
            log.debug(f"[Watch] cycle cap reached — deferring {sym}")
            break

        if (len(open_pos_live) + len(_PENDING_ORDERS)) >= int(CFG.MAX_CONCURRENT_ASSETS):
            log.info(f"[Watch] {sym} exposure cap — will retry next cycle")
            continue

        _qty = float(rec.get('qty', 0.0) or 0.0)
        _leverage = int(rec.get('leverage', 0) or 0)
        if _qty <= 0 or _leverage <= 0:
            log.warning(f"[Watch] {sym} qty/lev missing — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            continue

        log.info(f"[Watch] {sym} TRIGGERED (proximity+structure)")

        _side = 'buy' if sig.action == 'BUY' else 'sell'
        _tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        _timeout_s = float(_stage1_bars * _tf_sec)

        # ══ [SETUP-AT-TRIGGER] ══
        # ضبط الرافعة/الهامش يحدث الآن فقط، بعد تحقق الشرطين.
        # لو فشل، نُسقط الإشارة بدل إعادة المحاولة كل دورة.
        try:
            if not ensure_symbol_setup(exchange, sym, _leverage,
                                        margin_mode='isolated'):
                log.warning(f"[Watch] {sym} setup failed — dropping")
                _WATCHED_SIGNALS.pop(sym, None)
                save_watched_signals()
                continue
        except Exception as _e:
            log.warning(f"[Watch] {sym} setup exception: {_e} — dropping")
            _WATCHED_SIGNALS.pop(sym, None)
            save_watched_signals()
            continue

        # ══ [WATCH-ENTRY-PRICE] استخدم explicit_target ══
        _order_price = (_expected_entry
                        if sig.action == "BUY"
                        else _expected_entry)
        log.info(f"[Watch] {sym} trigger: tunnel={tunnel_p:.6f} "
                 f"offset={_offset:.6f} "
                 f"({_offset/tunnel_p*1e4:.2f}bps) "
                 f"order_px={_order_price:.6f} "
                 f"effective_sl={_effective_sl:.6f}")

        try:
            ok = place_pending_entry(
                exchange, sym, _side, _qty, sig,
                timeout_s=_timeout_s,
                leverage=_leverage,
                ad=ad,
                explicit_target=float(_order_price),
            )
            if ok is not None:
                _triggers_this_cycle += 1
                log.info(f"[Watch] {sym} → pending placed")
                _WATCHED_SIGNALS.pop(sym, None)
                save_watched_signals()
                save_pending_orders()
            else:
                log.info(f"[Watch] {sym} place rejected — keeping watched")
        except Exception as e:
            log.warning(f"[Watch] {sym} trigger failed: {e}")

#def monitor_reversal_watchers(exchange, open_pos_live: Dict,
#                                assets: Optional[Dict] = None,
#                                cap_now=None, corr_cache=None) -> None:
#    if not getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
#        return
#    if not _REVERSAL_WATCHERS:
#        return
#    now = _t_rev.time()
#    if now < _REV_BACKOFF_UNTIL:
#        return
#    sub_tf, sub_sec = _rev_sub_info()
#    tw = int(getattr(CFG, "REVERSAL_TOUCH_SUBBARS", 20))
#    bw = int(getattr(CFG, "REVERSAL_BOUNCE_SUBBARS", 4))
#    max_fetch = int(_revc("REV_MAX_FETCH_PER_CYCLE", 10))
#    # ══ [BOUNCE-TICKER] live ticker params ══
#    _ticker_throttle = float(_revc("REV_TICKER_THROTTLE_S", 2.0))
#    _thr_sigma_frac  = float(_revc("REV_BOUNCE_SIGMA_FRAC", 0.05))
#    _thr_min_bps     = float(_revc("REV_BOUNCE_MIN_BPS", 4.0))
#    _thr_max_bps     = float(_revc("REV_BOUNCE_MAX_BPS", 15.0))
#    dirty = False
#    starts = 0
#    fetched = 0
#    scan_syms = []
#
#    for sym in list(_REVERSAL_WATCHERS.keys()):
#        w = _REVERSAL_WATCHERS[sym]
#        st = w.get("status", "WAITING_TOUCH")
#        try:
#            if st in ("FILLED", "EXPIRED"):
#                _REVERSAL_WATCHERS.pop(sym, None)
#                dirty = True
#                continue
#            if st == "FILLING":
#                _rev_advance_filling(exchange, sym, w, open_pos_live,
#                                     assets, now)
#                dirty = True
#                continue
#            if st == "READY_TO_FILL":
#                if starts < _REV_MAX_PER_CYCLE:
#                    _rev_handle_ready(exchange, sym, w, open_pos_live, now,
#                                      sub_sec, cap_now, corr_cache)
#                    if w["status"] == "FILLING":
#                        starts += 1
#                        _rev_advance_filling(exchange, sym, w,
#                                             open_pos_live, assets, now)
#                    dirty = True
#                continue
#            # waiting states — time-based hard expiry (never stuck)
#            start_ts = float(w["start_ts"])
#            if now > float(w.get("expire_ts", 0.0)):
#                _rev_expire(w, "max_age")
#                dirty = True
#                continue
#            if st == "WAITING_TOUCH" and \
#                    now > start_ts + (tw + 3) * sub_sec:
#                _rev_expire(w, "touch_window_time")
#                dirty = True
#                continue
#            if st == "WAITING_BOUNCE" and \
#                    now > start_ts + (int(w["touch_k"]) + bw + 4) * sub_sec:
#                _rev_expire(w, "bounce_time")
#                dirty = True
#                continue
#
#            # ═══════════════════════════════════════════════════════════
#            # [BOUNCE-TICKER] Fast bounce detection on the live ticker.
#            # Runs every cycle (throttled per symbol). If detected:
#            #   status -> READY_TO_FILL, ref_px = ticker, and the fill
#            #   flow starts immediately without waiting for a 15m close.
#            # The sub-bar scan below stays as an automatic backup when
#            # the ticker is unavailable or too noisy.
#            # ═══════════════════════════════════════════════════════════
#            if st == "WAITING_BOUNCE":
#                _last_tick_ts = float(w.get("last_ticker_ts", 0.0))
#                if now - _last_tick_ts >= _ticker_throttle:
#                    w["last_ticker_ts"] = now
#                    try:
#                        _tk = _rev_api(exchange.fetch_ticker, sym,
#                                       weight=2.0)
#                        _last_px = float(_tk.get("last") or 0.0)
#                        if _last_px > 0:
#                            _sigma = float(w.get("sigma_bar", 0.01))
#                            _target = float(w["target"])
#                            _action = w["action"]
#                            _thr_bps = _thr_sigma_frac * _sigma * 1e4
#                            _thr_bps = max(_thr_bps, _thr_min_bps)
#                            _thr_bps = min(_thr_bps, _thr_max_bps)
#                            _thr = _thr_bps * 1e-4 * _target
#                            _bounced = False
#                            if _action == "BUY" and _last_px > _target + _thr:
#                                _bounced = True
#                            elif _action == "SELL" and _last_px < _target - _thr:
#                                _bounced = True
#                            if _bounced:
#                                w["status"] = "READY_TO_FILL"
#                                w["ref_px"] = float(_last_px)
#                                w["confirm_close_ts"] = now
#                                w["bounce_source"] = "ticker"
#                                log.info(
#                                    f"[LiveRev] {sym} BOUNCE (ticker) "
#                                    f"@ {_last_px:.6f} "
#                                    f"(target={_target:.6f} "
#                                    f"thr={_thr_bps:.2f}bps "
#                                    f"sigma={_sigma*1e4:.1f}bps)"
#                                )
#                                dirty = True
#                                if starts < _REV_MAX_PER_CYCLE:
#                                    _rev_handle_ready(
#                                        exchange, sym, w, open_pos_live,
#                                        now, sub_sec, cap_now, corr_cache
#                                    )
#                                    if w["status"] == "FILLING":
#                                        starts += 1
#                                        _rev_advance_filling(
#                                            exchange, sym, w,
#                                            open_pos_live, assets, now
#                                        )
#                                continue
#                    except Exception as _te:
#                        log.debug(f"[LiveRev] {sym} ticker error: {_te}")
#
#            if now >= float(w.get("next_fetch_ts", 0.0)):
#                scan_syms.append(sym)
#        except Exception as e:
#            w["err"] = int(w.get("err", 0)) + 1
#            log.warning(f"[LiveRev] {sym} step error #{w['err']}: {e}")
#            if w["err"] >= 20 and w.get("status") not in ("FILLING",):
#                _rev_expire(w, "errors")
#                dirty = True
#
#    scan_syms.sort(key=lambda s: float(
#        _REVERSAL_WATCHERS[s].get("next_fetch_ts", 0.0)))
#    for sym in scan_syms:
#        if fetched >= max_fetch or _t_rev.time() < _REV_BACKOFF_UNTIL:
#            break
#        w = _REVERSAL_WATCHERS.get(sym)
#        if w is None or w.get("status") not in ("WAITING_TOUCH",
#                                                "WAITING_BOUNCE"):
#            continue
#        try:
#            fetched += 1
#            _rev_scan(exchange, sym, w, sub_tf, sub_sec, now)
#            dirty = True
#            if w["status"] == "READY_TO_FILL" and starts < _REV_MAX_PER_CYCLE:
#                _rev_handle_ready(exchange, sym, w, open_pos_live, now,
#                                  sub_sec, cap_now, corr_cache)
#                if w["status"] == "FILLING":
#                    starts += 1
#                    _rev_advance_filling(exchange, sym, w, open_pos_live,
#                                         assets, now)
#        except Exception as e:
#            w["next_fetch_ts"] = now + 5.0
#            w["err"] = int(w.get("err", 0)) + 1
#            log.debug(f"[LiveRev] {sym} scan error #{w['err']}: {e}")
#            if w["err"] >= 40:
#                _rev_expire(w, "errors")
#                dirty = True
#    if dirty:
#        save_reversal_watchers()

def load_pending_orders(mode: str) -> Dict[str, Dict]:
    """Restore pending orders from disk."""
    global _PENDING_ORDERS, _PENDING_ORDERS_PATH
    _PENDING_ORDERS_PATH = f"{CFG.PENDING_FILE_PREFIX}_{mode}.json"
    if os.path.exists(_PENDING_ORDERS_PATH):
        try:
            with open(_PENDING_ORDERS_PATH) as f:
                _PENDING_ORDERS = json.load(f)

            # ══ [DESERIALIZE-GUARD] إسقاط الحقول التي كانت كائنات ══
            # قد تكون نصوصاً من إصدار قديم، أو مفقودة.
            _cleaned = 0
            for _sym in list(_PENDING_ORDERS.keys()):
                _rec = _PENDING_ORDERS[_sym]
                for _k in ('ad_ref', 'signal_ref', '_orig_signal_ref'):
                    if _k in _rec and isinstance(_rec[_k], str):
                        _rec.pop(_k, None)
                        _cleaned += 1
                    elif _k in _rec and not isinstance(_rec[_k], str):
                        # كائن حقيقي غير قابل للبقاء عبر JSON
                        _rec.pop(_k, None)
                        _cleaned += 1

            log.info(f"[Pending] Restored {len(_PENDING_ORDERS)} "
                     f"pending orders (cleaned {_cleaned} stale refs)")
        except Exception as e:
            log.warning(f"[Pending] load failed: {e}")
            _PENDING_ORDERS = {}
    else:
        _PENDING_ORDERS = {}
    return _PENDING_ORDERS


def save_pending_orders() -> None:
    """Persist pending orders atomically."""
    if not _PENDING_ORDERS_PATH:
        return
    try:
        tmp = _PENDING_ORDERS_PATH + ".tmp"

        # ══ [SERIALIZATION-GUARD] استبعاد الكائنات غير القابلة للتسلسل ══
        serializable = {}
        for sym, rec in _PENDING_ORDERS.items():
            _r = {}
            for k, v in rec.items():
                if k in ('ad_ref', 'signal_ref',
                         '_orig_signal_ref'):
                    continue
                if isinstance(v, (np.floating, np.integer)):
                    v = v.item()
                elif isinstance(v, np.ndarray):
                    continue
                _r[k] = v
            serializable[sym] = _r

        _json_write_if_changed(_PENDING_ORDERS_PATH, serializable, indent=2)
    except Exception as e:
        log.warning(f"[Pending] save failed: {e}")


def _pending_drop_stale(max_age_s: float = 3600.0) -> int:
    """Remove pending entries older than max_age_s (safety)."""
    now = time.time()
    removed = 0
    for sym in list(_PENDING_ORDERS.keys()):
        rec = _PENDING_ORDERS[sym]
        if now - float(rec.get('placed_at', 0.0)) > max_age_s:
            oid = rec.get('order_id')
            if oid:
                try:
                    # best-effort cancel
                    pass
                except Exception:
                    pass
            _PENDING_ORDERS.pop(sym, None)
            removed += 1
    return removed


def _sweep_pending_once(exchange, sym: str) -> Optional[Dict]:
    """
    Fetch status of a single pending order and update delta fields.
    Returns the record with possibly-updated 'status', 'filled', 'avg_price'.
    """
    rec = _PENDING_ORDERS.get(sym)
    if rec is None:
        return None
    oid = rec.get('order_id')
    if not oid:
        return rec
    try:
        st = exchange.fetch_order(oid, sym)
    except Exception as e:
        log.debug(f"[Pending] fetch_order {sym} failed: {e}")
        return rec
    status = st.get('status', 'unknown')
    fq = float(st.get('filled') or 0.0)
    fp = float(st.get('average') or st.get('price') or rec.get('price') or 0.0)
    rec['status'] = status
    rec['filled'] = fq
    rec['avg_price'] = fp
    rec['updated_ts'] = time.time()
    return rec


def _promote_pending_to_position(exchange, sym: str, rec: Dict,
                                 open_pos_live: Dict) -> bool:
    """Convert a filled pending order into an open position record."""
    # [FIX-L1] Prevent duplicate promote
    if sym in open_pos_live:
        _existing_qty = float(open_pos_live[sym].get('qty', 0) or 0)
        if _existing_qty > 0:
            log.warning(f"[FIX-L1] {sym} already has position qty={_existing_qty}, skipping duplicate promote")
            return False
    filled_qty = float(rec.get('filled') or 0.0)
    total_qty = float(rec.get('qty') or 0.0)
    entry_price = float(rec.get('avg_price') or rec.get('price') or 0.0)
    if filled_qty <= 0 or entry_price <= 0 or total_qty <= 0:
        return False

    fill_ratio = filled_qty / total_qty

    # Reject too-small partial fills
    min_accept = float(getattr(CFG, 'PO_MIN_ACCEPT_RATIO', 0.50))
    if fill_ratio < min_accept:
        log.warning(
            f"[Pending] {sym} fill {fill_ratio*100:.1f}% < "
            f"{min_accept*100:.0f}% — closing tiny partial"
        )
        try:
            close_side = 'sell' if rec['action'] == 'BUY' else 'buy'
            exchange.create_order(sym, 'market', close_side, filled_qty)
        except Exception as e:
            log.error(f"[Pending] close partial failed {sym}: {e}")
        return False

    # Adapt SL/TP to actual fill, preserving original R/R
    orig_sl_dist = float(rec.get('orig_sl_dist') or 0.0)
    orig_tp_dist = float(rec.get('orig_tp_dist') or 0.0)
    if orig_sl_dist <= 1e-12:
        log.warning(f"[Pending] {sym} invalid SL dist — closing")
        try:
            close_side = 'sell' if rec['action'] == 'BUY' else 'buy'
            exchange.create_order(sym, 'market', close_side, filled_qty)
        except Exception:
            pass
        return False

    rr = orig_tp_dist / orig_sl_dist
    # Cap scales with widening so the loosened SL isn't re-clipped.
    max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, 'SL_WIDEN_MULT', 1.0))
    if orig_sl_dist > entry_price * max_sl_frac:
        orig_sl_dist = entry_price * max_sl_frac
        orig_tp_dist = orig_sl_dist * rr

    if rec['action'] == 'BUY':
        adapted_sl = entry_price - orig_sl_dist
        adapted_tp = entry_price + orig_tp_dist
    else:
        adapted_sl = entry_price + orig_sl_dist
        adapted_tp = entry_price - orig_tp_dist

    # ══ [LIQ-GATE-PROMOTE] Final safety check at actual fill price ══
    _lev = int(rec.get('leverage') or 10)
    _mmr = float(rec.get('mmr_at_placement') or
                 getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02))
    if getattr(CFG, 'LIQ_ENABLED', True) and _lev > 0 and _mmr > 0:
        _liq_px = compute_liquidation_price(entry_price, rec['action'],
                                              _lev, _mmr)
        _liq_gap = abs(entry_price - _liq_px)
        _sl_gap = orig_sl_dist
        _safe_mult = float(getattr(CFG, 'LIQ_SAFETY_MULT', 1.5))
        if _liq_gap <= 1e-12 or _sl_gap * _safe_mult > _liq_gap:
            log.warning(
                f"[LiqGate-Promote] {sym} SL unsafe at fill "
                f"(SL gap={_sl_gap:.6f}, Liq gap={_liq_gap:.6f}, "
                f"mult={_safe_mult}, L={_lev}x, MMR={_mmr*100:.3f}%) "
                f"— closing filled position"
            )
            try:
                close_side = 'sell' if rec['action'] == 'BUY' else 'buy'
                exchange.create_order(sym, 'market', close_side, filled_qty)
                log.info(f"[LiqGate-Promote] {sym} closed filled position")
            except Exception as e:
                log.error(f"[LiqGate-Promote] close failed {sym}: {e}")
            return False

    _liq_estimated = None
    if getattr(CFG, 'LIQ_ENABLED', True) and _lev > 0 and _mmr > 0:
        _liq_estimated = compute_liquidation_price(entry_price, rec['action'],
                                                     _lev, _mmr)

    # σ-scaled trailing params at entry
    trail_d, trail_a = (0.003, 0.004)
    try:
        ad = rec.get('ad_ref')
        entry_fi = int(rec.get('entry_fi') or 0)
        if ad is not None:
            trail_d, trail_a = compute_trail_params(ad, entry_fi)
    except Exception:
        pass

    open_pos_live[sym] = {
        'action': rec['action'],
        'entry': entry_price,
        'qty': filled_qty,
        'sl': adapted_sl,
        'tp1': adapted_tp,
        'T_info': float(rec.get('T_info') or 0.0),
        'dyn_risk': float(rec.get('dyn_risk') or 0.01),
        'entry_ts': time.time(),
        'fill_ratio': fill_ratio,
        'leverage': int(rec.get('leverage') or 1),
        'trail_dist_frac': float(trail_d),
        'trail_activate_frac': float(trail_a),
        'liq_price_estimated': _liq_estimated,
        'mmr': _mmr,
        'sl_dist_initial': float(abs(entry_price - adapted_sl)),
        '_entry_ci': int(rec.get('close_idx') or 0),
        '_trail_bars_held': 0,
        '_trail_peak_R': 0.0,
        '_trail_last_update_ts': 0.0,
        '_hi': float(entry_price),
        '_lo': float(entry_price),
        '_last_sub_ts': 0,
        '_sym': sym,
        '_orig_score': float(rec.get('_orig_score', 0.0)
                             or getattr(rec.get('signal_ref'), 'score', 0.0)),
    }

    # ══ [LAYER 7] Place protective orders on the exchange ══
    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        try:
            _ok = _place_protective_orders(exchange, sym, open_pos_live[sym])
            if _ok:
                open_pos_live[sym]['_prot_last_sl'] = float(adapted_sl)
                open_pos_live[sym]['_prot_last_tp'] = float(adapted_tp)
            else:
                log.warning(f"[Prot] {sym} protective orders not placed — "
                            f"bot will monitor manually")
        except Exception as _e:
            log.warning(f"[Prot] {sym} placement error: {_e}")

    return True


def monitor_pending_orders(exchange, open_pos_live: Dict,
                           loop_iter: int = 0,
                           assets: Optional[Dict] = None) -> None:
    """
    Sweep all pending orders. Promote filled ones, drop canceled/expired,
    cancel timed-out ones. Bounded to PO_MAX_WAIT_S + grace.
    """
    if not getattr(CFG, 'PENDING_ENABLED', True):
        return
    now = time.time()
    use_rest = (loop_iter % max(int(getattr(CFG, 'PENDING_REST_CHECK_EVERY', 2)), 1) == 0)

    for sym in list(_PENDING_ORDERS.keys()):
        rec = _PENDING_ORDERS[sym]

        # Always try stream first, fall back to REST periodically
        if use_rest:
            _sweep_pending_once(exchange, sym)
            rec = _PENDING_ORDERS.get(sym)
            if rec is None:
                continue

        status = str(rec.get('status') or 'open')

        # ══ [SING-TIMING Layer 1 + Layer 2] فحص حالة الرنين الحالية ══
        if getattr(CFG, 'SING_TIMING_ENABLED', False):
            try:
                _ad_curr = None
                if assets is not None:
                    _ad_curr = assets.get(sym)
                if _ad_curr is None:
                    _ad_curr = rec.get('ad_ref')

                if _ad_curr is not None:
                    # آخر شمعة مغلقة
                    _cur_ci = max(0, len(_ad_curr.closes) - 2)
                    _cur_fi = _cur_ci - _ad_curr.feat_start
                    if 0 <= _cur_fi < len(_ad_curr.geodesic_accel):
                        _st_now, _rho_now = _resonance_state_for_direction(
                            _ad_curr, int(_cur_fi),
                            str(rec.get('action', 'BUY')),
                            CFG
                        )

                        # ══════════════════════════════════════════════
                        # Layer 1: DECAYING → cancel + drop
                        # ══════════════════════════════════════════════
                        if _st_now == "DECAYING":
                            _oid = rec.get('order_id')
                            if _oid:
                                try:
                                    exchange.cancel_order(_oid, sym)
                                except Exception:
                                    pass
                                time.sleep(0.2)
                                _sweep_pending_once(exchange, sym)
                                _rec_chk = _PENDING_ORDERS.get(sym)
                                if (_rec_chk is not None
                                        and float(_rec_chk.get(
                                            'filled', 0.0) or 0.0) > 0.0):
                                    pass  # promotion handles it
                                else:
                                    _PENDING_ORDERS.pop(sym, None)
                                    log.info(
                                        f"[Sing-Timing] {sym} DECAYING "
                                        f"(rho={_rho_now:+.3f}) — pending "
                                        f"cancelled"
                                    )
                                    continue
                            else:
                                _PENDING_ORDERS.pop(sym, None)
                                continue

                        # ══════════════════════════════════════════════
                        # Layer 1: EMERGING/ACTIVE → تقصير المهلة
                        # ══════════════════════════════════════════════
                        if _st_now in ("EMERGING", "ACTIVE"):
                            _bars_limit = int(getattr(
                                CFG,
                                'SING_PENDING_WAIT_EMERGING'
                                if _st_now == "EMERGING"
                                else 'SING_PENDING_WAIT_ACTIVE',
                                2
                            ))
                            _tf_sec_u = (CFG.TF_SECONDS
                                          if CFG.TF_SECONDS > 0 else 3600)
                            _new_timeout = float(_bars_limit * _tf_sec_u)
                            _old_timeout = float(rec.get(
                                'timeout_s', 0.0) or 0.0
                            )
                            if (_old_timeout <= 0.0
                                    or _new_timeout < _old_timeout):
                                rec['timeout_s'] = _new_timeout
                                rec['sing_state_current'] = _st_now
                                rec['sing_rho_current'] = float(_rho_now)
                                log.debug(
                                    f"[Sing-Timing] {sym} {_st_now} — "
                                    f"timeout shortened "
                                    f"{_old_timeout:.0f}s → "
                                    f"{_new_timeout:.0f}s"
                                )

                        # ══════════════════════════════════════════════
                        # Layer 2: ترقية GTX إلى Marketable عند ACTIVE
                        # ══════════════════════════════════════════════
                        if (_st_now == "ACTIVE"
                                and getattr(CFG, 'SING_ACTIVE_MARKETABLE',
                                            False)
                                and str(rec.get('execution_mode', 'gtx'))
                                    != "marketable"
                                and float(rec.get('filled', 0.0) or 0.0)
                                    <= 0.0):
                            _oid = rec.get('order_id')
                            if _oid:
                                # 1) cancel (with sweep)
                                try:
                                    exchange.cancel_order(_oid, sym)
                                except Exception as _ce:
                                    log.debug(
                                        f"[Sing-Timing-L2] {sym} "
                                        f"cancel for upgrade failed: {_ce}"
                                    )
                                time.sleep(0.2)
                                _sweep_pending_once(exchange, sym)
                                _rec_chk = _PENDING_ORDERS.get(sym)
                                # 2) if partial fill arrived, let promotion
                                if (_rec_chk is not None
                                        and float(_rec_chk.get(
                                            'filled', 0.0) or 0.0) > 0.0):
                                    log.info(
                                        f"[Sing-Timing-L2] {sym} "
                                        f"partial fill during upgrade — "
                                        f"keeping order"
                                    )
                                    continue

                                # 3) place marketable
                                try:
                                    ob = exchange.fetch_order_book(
                                        sym, limit=5
                                    )
                                    _bb = float(ob['bids'][0][0])
                                    _ba = float(ob['asks'][0][0])
                                    _pen_bps = float(getattr(
                                        CFG,
                                        'SING_ACTIVE_PENETRATION_BPS',
                                        3.0
                                    ))
                                    _pen_frac = _pen_bps * 1e-4
                                    _side = str(rec.get('side', 'buy'))

                                    if _side == 'buy':
                                        _mk_px = _ba * (1.0 + _pen_frac)
                                    else:
                                        _mk_px = _bb * (1.0 - _pen_frac)

                                    # check slip vs original sig.price
                                    _orig_px = float(rec.get(
                                        'price', _mk_px) or _mk_px)
                                    _slip_bps = (abs(_mk_px - _orig_px)
                                                  / max(_orig_px, 1e-12)
                                                  * 1e4)
                                    _max_slip = float(getattr(
                                        CFG,
                                        'SING_ACTIVE_MAX_SLIP_BPS',
                                        15.0
                                    ))
                                    if _slip_bps > _max_slip:
                                        log.info(
                                            f"[Sing-Timing-L2] {sym} "
                                            f"upgrade skip: slip "
                                            f"{_slip_bps:.1f}bps > "
                                            f"{_max_slip:.1f}bps"
                                        )
                                    else:
                                        _qty = float(rec.get('qty', 0.0)
                                                     or 0.0)
                                        _o2 = exchange.create_order(
                                            sym, 'limit', _side, _qty,
                                            _mk_px, params={}
                                        )
                                        rec['order_id'] = str(_o2['id'])
                                        rec['price'] = float(_mk_px)
                                        rec['execution_mode'] = "marketable"
                                        rec['marketable_px'] = float(_mk_px)
                                        rec['sing_state_current'] = "ACTIVE"
                                        rec['sing_rho_current'] = float(
                                            _rho_now
                                        )
                                        log.info(
                                            f"[Sing-Timing-L2] {sym} "
                                            f"upgraded GTX → marketable "
                                            f"@ {_mk_px:.6f} "
                                            f"(slip={_slip_bps:.1f}bps, "
                                            f"rho={_rho_now:+.3f})"
                                        )
                                except Exception as _oe:
                                    log.warning(
                                        f"[Sing-Timing-L2] {sym} "
                                        f"marketable upgrade failed: "
                                        f"{_oe} — keeping previous order "
                                        f"state"
                                    )
            except Exception as _e:
                log.debug(f"[Sing-Timing] monitor hook failed: {_e}")

        status = str(rec.get('status') or 'open')

        # ── Terminal: filled → promote or complete ──
        if status == 'closed':
            filled = float(rec.get('filled') or 0.0)
            total = float(rec.get('qty') or 0.0)
            fill_ratio = filled / max(total, 1e-12)

            if fill_ratio >= 0.98:
                ok = _promote_pending_to_position(exchange, sym, rec,
                                                   open_pos_live)
                if not ok:
                    log.info(f"[Pending] {sym} dropped after full fill")
                _PENDING_ORDERS.pop(sym, None)

            elif fill_ratio >= float(getattr(CFG, 'PO_MIN_ACCEPT_RATIO', 0.10)):
                # ── [PARTIAL-COMPLETION] ──
                _ad = rec.get('ad_ref')
                _sig = rec.get('signal_ref')
                _alive = False
                if _ad is not None and _sig is not None:
                    try:
                        _cur_ci = max(0, len(_ad.closes) - 2)
                        _cur_fi = _cur_ci - _ad.feat_start
                        _alive = _watch_opportunity_alive(
                            _ad, _sig, _cur_ci, _cur_fi
                        )
                    except Exception:
                        _alive = False

                if _alive and fill_ratio < 0.95:
                    # Re-place remainder at same target
                    _remaining = total - filled
                    log.info(f"[Partial] {sym} filled={filled:.6f}/"
                             f"{total:.6f} — opp alive, re-placing "
                             f"remainder {_remaining:.6f}")
                    try:
                        _side_r = rec.get('side', 'buy')
                        _tgt_r = float(rec.get('price') or 0)
                        _o = exchange.create_order(
                            sym, 'limit', _side_r, _remaining, _tgt_r,
                            params={'timeInForce': 'GTX'}
                        )
                        # Persist accumulated fill in a shadow field
                        _prev_filled = float(rec.get('acc_filled', 0.0))
                        _prev_cost = float(rec.get('acc_cost', 0.0))
                        _this_avg = float(rec.get('avg_price') or 0.0)
                        rec['acc_filled'] = _prev_filled + filled
                        rec['acc_cost'] = _prev_cost + _this_avg * filled
                        rec['order_id'] = str(_o['id'])
                        rec['qty'] = _remaining
                        rec['filled'] = 0.0
                        rec['avg_price'] = 0.0
                        rec['status'] = 'open'
                        rec['placed_at'] = time.time()
                        log.info(f"[Partial] {sym} remainder placed "
                                 f"@ {_tgt_r:.6f}")
                        continue
                    except Exception as _e:
                        log.warning(f"[Partial] {sym} re-place failed: "
                                    f"{_e} — promoting what we have")
                        # Fall through to promote partial
                        ok = _promote_pending_to_position(
                            exchange, sym, rec, open_pos_live
                        )
                        _PENDING_ORDERS.pop(sym, None)
                else:
                    # Opportunity dead → keep filled part, drop remainder
                    log.info(f"[Partial] {sym} opp dead — keeping "
                             f"{filled:.6f}, abandoning "
                             f"{total-filled:.6f}")
                    ok = _promote_pending_to_position(exchange, sym, rec,
                                                       open_pos_live)
                    _PENDING_ORDERS.pop(sym, None)

            else:
                # Too small to accept — close tiny partial + drop
                log.warning(f"[Pending] {sym} fill {fill_ratio*100:.1f}% "
                            f"< PO_MIN_ACCEPT_RATIO — closing tiny partial")
                try:
                    _side_c = 'sell' if rec.get('action') == 'BUY' else 'buy'
                    exchange.create_order(sym, 'market', _side_c, filled)
                except Exception as e:
                    log.error(f"[Pending] close partial failed {sym}: {e}")
                _PENDING_ORDERS.pop(sym, None)

            continue

        # ── Terminal: canceled/expired/rejected → drop ──
        if status in ('canceled', 'expired', 'rejected'):
            log.info(f"[Pending] {sym} {rec.get('action')} → {status}")
            _PENDING_ORDERS.pop(sym, None)
            continue

        # ══ [GAP-JUMP] — price broke through tunnel without filling ══
        if (getattr(CFG, 'GAP_JUMP_ENABLED', False)
                and float(rec.get('filled') or 0.0) <= 1e-12
                and status == 'open'):
            _ad = rec.get('ad_ref')
            _sig = rec.get('signal_ref')
            if _ad is not None and _sig is not None:
                _cur_ci = max(0, len(_ad.closes) - 2)
                _cur_fi = _cur_ci - _ad.feat_start
                _tunnel = float(rec.get('tunnel_entry_p')
                                or rec.get('price') or 0)
                _p_now = (float(_ad.closes[_cur_ci])
                          if _cur_ci < len(_ad.closes) else 0)
                _side_j = rec.get('side', 'buy')

                if _tunnel > 0 and _p_now > 0:
                    # BUY: expects price BELOW tunnel. If price now >0.5% above → jumped.
                    # SELL: expects price ABOVE tunnel. If price now <-0.5% → jumped.
                    _jumped = False
                    if _side_j == 'buy' and _p_now > _tunnel * 1.005:
                        _jumped = True
                    elif _side_j == 'sell' and _p_now < _tunnel * 0.995:
                        _jumped = True

                    if _jumped and 0 <= _cur_fi < len(_ad.score):
                        _alive_j = _watch_opportunity_alive(
                            _ad, _sig, _cur_ci, _cur_fi
                        )
                        if _alive_j:
                            log.info(f"[Gap-Jump] {sym} jumped "
                                     f"(tunnel={_tunnel:.6f}, "
                                     f"now={_p_now:.6f}) — opp alive, "
                                     f"re-pricing")
                            _oid = rec.get('order_id')
                            if _oid:
                                try:
                                    exchange.cancel_order(_oid, sym)
                                except Exception:
                                    pass
                                time.sleep(0.2)
                                _sweep_pending_once(exchange, sym)
                                _chk = _PENDING_ORDERS.get(sym)
                                if (_chk and
                                        float(_chk.get('filled') or 0) > 0):
                                    continue  # partial arrived
                            try:
                                _pen = float(CFG.PO_PENETRATION_BPS) * 1e-4
                                _new_tgt = (_p_now * (1 - _pen) if _side_j == 'buy'
                                            else _p_now * (1 + _pen))
                                _rem = float(rec.get('qty') or 0) - float(rec.get('filled') or 0)
                                _o2 = exchange.create_order(
                                    sym, 'limit', _side_j, _rem, _new_tgt,
                                    params={'timeInForce': 'GTX'}
                                )
                                rec['order_id'] = str(_o2['id'])
                                rec['price'] = float(_new_tgt)
                                rec['gap_repriced'] = int(rec.get('gap_repriced', 0)) + 1
                                log.info(f"[Gap-Jump] {sym} re-priced "
                                         f"→ {_new_tgt:.6f}")
                            except Exception as _e:
                                log.warning(f"[Gap-Jump] {sym} re-price "
                                            f"failed: {_e}")
                        else:
                            log.info(f"[Gap-Jump] {sym} jumped & opp dead "
                                     f"— cancel + drop")
                            _oid = rec.get('order_id')
                            if _oid:
                                try:
                                    exchange.cancel_order(_oid, sym)
                                except Exception:
                                    pass
                            _PENDING_ORDERS.pop(sym, None)
                        continue

        # ══ [TIME-DECAY REPRICE] Progressively bring the order closer ══
        # Applied when: no fills yet, order still open.
        # Stage 0 → 1 → 2 → 3 (each reduces the dip by a fixed factor).
        # Stage 4 = cancel (handled by the timeout block below).
        if (getattr(CFG, 'ENTRY_TIME_DECAY', True)
                and float(rec.get('filled') or 0.0) <= 0.0):
            _tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            _elapsed_bars = (now - float(rec.get('placed_at') or now)) \
                            / max(_tf_sec, 1)
            _stage = int(rec.get('decay_stage') or 0)

            _target_stage = 0
            if _elapsed_bars > CFG.ENTRY_TIME_DECAY_BARS_3:
                _target_stage = 3
            elif _elapsed_bars > CFG.ENTRY_TIME_DECAY_BARS_2:
                _target_stage = 2
            elif _elapsed_bars > CFG.ENTRY_TIME_DECAY_BARS_1:
                _target_stage = 1

            if _target_stage > _stage:
                _ref_px = float(rec.get('entry_ref_price') or 0.0)
                _base_dip = float(rec.get('entry_base_dip') or 0.0)
                _side = rec.get('side', 'buy')
                _qty = float(rec.get('qty') or 0.0)

                if (_ref_px > 0 and _base_dip > 0 and _qty > 0):
                    _mult_map = {
                        1: float(CFG.ENTRY_TIME_DECAY_MULT_1),
                        2: float(CFG.ENTRY_TIME_DECAY_MULT_2),
                        3: float(CFG.ENTRY_TIME_DECAY_MULT_3),
                    }
                    _mult = _mult_map.get(_target_stage, 1.0)
                    _new_dip = _base_dip * _mult
                    if _side == 'buy':
                        _new_target = _ref_px - _new_dip
                    else:
                        _new_target = _ref_px + _new_dip

                    # Cancel current order (with sweep)
                    _oid = rec.get('order_id')
                    if _oid:
                        try:
                            exchange.cancel_order(_oid, sym)
                        except Exception as _e:
                            log.debug(f"[TimeDecay] {sym} cancel failed: {_e}")
                        time.sleep(0.15)
                        _sweep_pending_once(exchange, sym)
                        _rec_chk = _PENDING_ORDERS.get(sym)
                        if _rec_chk is None:
                            continue
                        if float(_rec_chk.get('filled') or 0.0) > 0.0:
                            # Fill arrived during cancel — let promotion handle it
                            continue

                    # Place new order at reduced dip
                    try:
                        _o = exchange.create_order(
                            sym, 'limit', _side, _qty, _new_target,
                            params={'timeInForce': 'GTX'}
                        )
                        rec['order_id'] = str(_o['id'])
                        rec['price'] = float(_new_target)
                        rec['decay_stage'] = int(_target_stage)
                        log.info(
                            f"[TimeDecay] {sym} stage={_target_stage} "
                            f"dip {_base_dip:.6f}→{_new_dip:.6f} "
                            f"({_mult*100:.0f}%) target={_new_target:.6f}"
                        )
                    except Exception as _e:
                        log.debug(f"[TimeDecay] {sym} reprice failed: {_e}")
                        # If reprice fails, keep old order — safer than nothing
                        rec['decay_stage'] = int(_target_stage)
                    # Fall through (don't continue) — timeout check below
                    # may still fire if we've passed stage 4.

        # ── Timeout → Stage 2 (إن مُفعَّل) أو cancel + drop ──
        timeout_s = float(rec.get('timeout_s') or CFG.PO_MAX_WAIT_S)
        elapsed = now - float(rec.get('placed_at') or now)

        if elapsed > timeout_s:
            # ══ [UNIFIED STAGE 2] ══
            _did_stage2 = False
            if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
                try:
                    _ad = rec.get('ad_ref')
                    _filled = float(rec.get('filled') or 0.0)
                    if _ad is not None and _filled <= 0.0:
                        _current_ci = len(_ad.closes) - 2  # آخر شمعة مغلقة
                        _current_fi = _current_ci - _ad.feat_start
                        if 0 <= _current_fi < len(_ad.score):
                            _sig = rec.get('signal_ref')
                            if _sig is None:
                                # إعادة بناء الإشارة من القاموس
                                from types import SimpleNamespace as _SNS
                                _sig = _SNS(
                                    symbol=sym,
                                    action=rec.get('action'),
                                    price=float(rec.get('price') or 0),
                                    sl=float(rec.get('price') or 0)
                                       - float(rec.get('orig_sl_dist') or 0)
                                       if rec.get('action') == 'BUY'
                                       else float(rec.get('price') or 0)
                                       + float(rec.get('orig_sl_dist') or 0),
                                    tp1=float(rec.get('price') or 0)
                                        + float(rec.get('orig_tp_dist') or 0)
                                        if rec.get('action') == 'BUY'
                                        else float(rec.get('price') or 0)
                                        - float(rec.get('orig_tp_dist') or 0),
                                    score=float(rec.get('score_ref') or 0),
                                    close_idx=int(rec.get('close_idx') or 0),
                                    feat_idx=int(rec.get('entry_fi') or 0),
                                )

                            _ok, _reason, _p_cur = _check_unified_stage2(
                                _sig, _ad, _current_ci, _current_fi, CFG
                            )
                            if _ok:
                                _geom = _recompute_entry_geometry_at_market(
                                    _sig, _ad, _current_ci, _current_fi, CFG
                                )
                                if _geom is not None:
                                    # 1) ألغِ الأمر المعلّق
                                    _oid = rec.get('order_id')
                                    if _oid:
                                        try:
                                            exchange.cancel_order(_oid, sym)
                                        except Exception:
                                            pass
                                        time.sleep(0.15)
                                        _sweep_pending_once(exchange, sym)
                                        # تحقق من عدم وجود fill جزئي
                                        _rec_chk = _PENDING_ORDERS.get(sym)
                                        if _rec_chk and \
                                           float(_rec_chk.get('filled') or 0.0) > 0.0:
                                            # fill جزئي وصل أثناء الإلغاء،
                                            # اترك _promote_pending_to_position
                                            # يتولى الأمر
                                            _did_stage2 = True
                                            continue

                                    # 2) نفّذ market order
                                    _qty_m = float(rec.get('qty') or 0)
                                    _side_m = 'buy' if rec.get('action') == 'BUY' \
                                              else 'sell'
                                    try:
                                        _mo = exchange.create_order(
                                            sym, 'market', _side_m, _qty_m,
                                            None,
                                            params={'reduceOnly': False},
                                        )
                                        _fv = verify_fill(
                                            exchange, _mo['id'], sym,
                                            timeout_s=3.0
                                        )
                                        if not (_fv and _fv.get('filled')):
                                            log.warning(
                                                f"[Unified-S2] {sym} market "
                                                f"order failed to fill"
                                            )
                                            _PENDING_ORDERS.pop(sym, None)
                                            continue
                                        _entry_px = float(_fv.get('avg_price')
                                                          or _p_cur)
                                        _actual_qty = float(_fv.get('qty')
                                                            or _qty_m)
                                    except Exception as _e:
                                        log.error(
                                            f"[Unified-S2] {sym} market "
                                            f"order exception: {_e}"
                                        )
                                        _PENDING_ORDERS.pop(sym, None)
                                        continue

                                    # 3) احسب المخاطرة الفعلية
                                    if rec.get('action') == 'BUY':
                                        _actual_risk = _entry_px - _geom['sl']
                                    else:
                                        _actual_risk = _geom['sl'] - _entry_px
                                    if _actual_risk <= 1e-12:
                                        log.warning(
                                            f"[Unified-S2] {sym} invalid "
                                            f"actual_risk after fill"
                                        )
                                        # أغلق فوراً
                                        try:
                                            _side_close = 'sell' \
                                                if rec.get('action') == 'BUY' \
                                                else 'buy'
                                            exchange.create_order(
                                                sym, 'market', _side_close,
                                                _actual_qty
                                            )
                                        except Exception:
                                            pass
                                        _PENDING_ORDERS.pop(sym, None)
                                        continue

                                    # 4) احسب الحجم مع مراعاة المخاطرة الفعلية
                                    _risk_frac = float(rec.get('dyn_risk')
                                                       or 0.01)
                                    _cap_now = float(rec.get('capital_at_placement')
                                                     or 0)
                                    if _cap_now <= 0:
                                        _fixed_c2 = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0))
                                        if _fixed_c2 > 0:
                                            _cap_now = _fixed_c2
                                        else:
                                            try:
                                                _bal = exchange.fetch_balance()
                                                _free_b = float(_bal['USDT'].get('free') or 0.0)
                                                _cap_now = _lv_wallet_usdt(_bal, fallback=_free_b)
                                            except Exception:
                                                _cap_now = 0.0
                                    if _cap_now > 0:
                                        _equity_base = max(
                                            _cap_now - CFG.CAPITAL_FLOOR, 0.0
                                        )
                                        _risk_amt = _equity_base * _risk_frac
                                        _new_qty = min(
                                            _risk_amt / _actual_risk,
                                            _actual_qty
                                        )
                                        if _new_qty < _actual_qty * 0.95:
                                            _excess = _actual_qty - _new_qty
                                            try:
                                                _side_close = 'sell' \
                                                    if rec.get('action') == 'BUY' \
                                                    else 'buy'
                                                exchange.create_order(
                                                    sym, 'market', _side_close,
                                                    _excess
                                                )
                                                _actual_qty = _new_qty
                                            except Exception:
                                                pass

                                    # 5) احفظ المركز الجديد
                                    _trail_d, _trail_a = compute_trail_params(
                                        _ad, _current_fi
                                    )
                                    open_pos_live[sym] = {
                                        'action': rec.get('action'),
                                        'entry': _entry_px,
                                        'qty': _actual_qty,
                                        'sl': float(_geom['sl']),
                                        'tp1': float(_geom['tp1']),
                                        'T_info': float(rec.get('T_info')
                                                        or 0.0),
                                        'dyn_risk': _risk_frac,
                                        'entry_ts': time.time(),
                                        'fill_ratio': 1.0,
                                        'leverage': int(rec.get('leverage')
                                                        or 1),
                                        'trail_dist_frac': float(_trail_d),
                                        'trail_activate_frac': float(_trail_a),
                                        'sl_dist_initial': float(
                                            abs(_entry_px - _geom['sl'])
                                        ),
                                        'stage': 'S2',
                                    }

                                    log.info(
                                        f"✅ [Unified-S2] {sym} "
                                        f"{rec.get('action')} @ {_entry_px:.6f} "
                                        f"qty={_actual_qty:.6f} "
                                        f"sl={_geom['sl']:.6f} "
                                        f"tp={_geom['tp1']:.6f} "
                                        f"reason={_reason}"
                                    )

                                    # 6) ضع أوامر واقية
                                    try:
                                        _place_protective_orders(
                                            exchange, sym, open_pos_live[sym]
                                        )
                                        open_pos_live[sym]['_prot_last_sl'] \
                                            = float(_geom['sl'])
                                        open_pos_live[sym]['_prot_last_tp'] \
                                            = float(_geom['tp1'])
                                    except Exception as _e:
                                        log.warning(
                                            f"[Unified-S2] {sym} protective "
                                            f"orders failed: {_e}"
                                        )

                                    _PENDING_ORDERS.pop(sym, None)
                                    _did_stage2 = True
                                    continue
                except Exception as _e:
                    log.debug(f"[Unified-S2] {sym} exception: {_e}")

            if _did_stage2:
                continue

            # ── Cancel + drop (السلوك الأصلي) ──
            oid = rec.get('order_id')
            if oid:
                try:
                    exchange.cancel_order(oid, sym)
                except Exception:
                    pass
                time.sleep(0.2)
                _sweep_pending_once(exchange, sym)
                rec2 = _PENDING_ORDERS.get(sym)
                if rec2 and str(rec2.get('status')) == 'closed':
                    _promote_pending_to_position(exchange, sym, rec2, open_pos_live)
            log.info(f"[Pending] {sym} {rec.get('action')} timeout "
                     f"({elapsed:.0f}s > {timeout_s:.0f}s) — dropped")
            _PENDING_ORDERS.pop(sym, None)
            continue


def place_pending_entry(exchange, sym: str, side: str, qty: float,
                        sig, timeout_s: float, leverage: int,
                        ad=None,
                        explicit_target: Optional[float] = None
                        ) -> Optional[Dict]:
    """
    Place a single Post-Only order and register it as pending (non-blocking).
    Returns the pending record or None on failure.
    """
    # ══ [SING-TIMING] حساب حالة الرنين مرة واحدة، واستخدامها في
    # كل من Layer 1 (timeout) و Layer 2 (marketable). ══
    _sing_state = "DORMANT"
    _sing_rho = 0.0
    _sing_timeout_reason = "default"
    try:
        if (getattr(CFG, 'SING_TIMING_ENABLED', False)
                and ad is not None):
            _sing_state, _sing_rho = _resonance_state_for_direction(
                ad, int(sig.feat_idx), sig.action, CFG
            )
    except Exception as _e:
        log.debug(f"[Sing-Timing] pre-compute state failed: {_e}")

    # ══ [SING-TIMING Layer 3A] Funding Guard ══
    # الغرض: تجنّب الدخول في نافذة N دقيقة قبل موعد التمويل.
    # السبب: الدخول قبل التمويل يعني دفع ~0.01% فوراً (لأن أول
    # دورة تمويل تحسب على أي مركز مفتوح عند اللحظة).
    # هذا يوفر على المدى الطويل ما يعادل ~5-10% من الرسوم.
    if (getattr(CFG, 'SING_FUNDING_GUARD_ENABLED', False)
            and _sing_state not in ("DECAYING", "INVALID")):
        try:
            _min_to_funding = _minutes_to_next_funding_utc(CFG)
            _window = int(getattr(
                CFG, 'SING_FUNDING_GUARD_MINUTES', 30
            ))
            if 0 <= _min_to_funding <= _window:
                log.info(
                    f"[Sing-Timing-L3A] {sym} {sig.action} "
                    f"rejected: funding in {_min_to_funding} min "
                    f"(≤ {_window})"
                )
                return None
        except Exception as _e:
            log.debug(f"[Sing-Timing-L3A] funding guard failed: {_e}")

    # ══ إذا كانت الحالة DECAYING، لا نضع أي أمر إطلاقاً ══
    if _sing_state == "DECAYING":
        log.info(
            f"[Sing-Timing] {sym} {sig.action} DECAYING "
            f"(rho={_sing_rho:+.3f}) — refusing pending order at source"
        )
        return None

    # ══ [RateLimit] skip if soft cap reached ══
    if not _rate_can_place():
        _RATE_TRACKER['rejected_count'] += 1
        log.debug(f"[RateLimit] {sym} placement skipped — usage high")
        return None

    # ═══ [B2] Snap qty to exchange precision ═══
    try:
        qty = float(_snap_qty(exchange, sym, qty))
        if qty <= 0:
            log.warning(f"[Pending] {sym} qty after precision = 0 — skip")
            return None
    except Exception:
        pass

    # ══ [OFFSET-DELEGATION] ══
    # The offset is computed INSIDE _compute_entry_target (unified
    # source of truth). We must NOT recompute it here — doing so was
    # dead code that only produced a misleading log line.
    #
    # We still need `pen` for the emergency fallback path below, when
    # _compute_entry_target raises.
    pen = float(CFG.PO_PENETRATION_BPS) * 1e-4

    # احسب ADV و σ_bar مرة واحدة
    _adv_for_off = 1e8
    try:
        if ad is not None and hasattr(ad, 'adv_usd'):
            _ci_a = int(getattr(sig, 'close_idx', -1))
            if 0 <= _ci_a < len(ad.adv_usd):
                _adv_for_off = float(ad.adv_usd[_ci_a])
    except Exception:
        pass

    _sig_for_off = 0.01
    try:
        _fi_o = int(getattr(sig, 'feat_idx', -1))
        if ad is not None and 0 <= _fi_o < len(ad.E_therm):
            _s = float(ad.E_therm[_fi_o])
            if np.isfinite(_s) and _s > 1e-6:
                _sig_for_off = _s
    except Exception:
        pass

    _dyn_offset = _watch_compute_entry_offset(
        tunnel_p=float(sig.price),
        sigma_bar=_sig_for_off,
        adv_usd=_adv_for_off,
        exchange=exchange,
        symbol=sym,
        qty=qty,
    )

    # ══ [UNIFIED-ENTRY] Target via _compute_entry_target ══
    # Same function used by the backtest -> no divergence.
    if explicit_target is not None and explicit_target > 0:
        # Watch mode passes the price ready-made
        target = float(explicit_target)
    else:
        try:
            target = _compute_entry_target(sig, ad, side,
                                            exchange=exchange,
                                            qty=float(qty))
        except Exception as e:
            log.warning(
                f"[Pending] {sym} unified target computation failed: "
                f"{e} — falling back to sig.price ± fixed pen"
            )
            _fallback_pen = max(pen, 1e-5)
            target = (float(sig.price) * (1.0 - _fallback_pen)
                      if side == 'buy'
                      else float(sig.price) * (1.0 + _fallback_pen))

        # Sanity gate + capture top-of-book to detect already-crossed targets.
        _ob_bid = 0.0
        _ob_ask = 0.0
        try:
            ob = exchange.fetch_order_book(sym, limit=5)
            _ob_bid = float(ob['bids'][0][0])
            _ob_ask = float(ob['asks'][0][0])
            _mid = (_ob_bid + _ob_ask) / 2.0
            if (not getattr(CFG, 'PO_FIXED_PRICE', True)) and _mid > 0:
                _gap_bps = abs(target - _mid) / _mid * 1e4
                _gap_sig_mult = float(getattr(CFG, 'LIVE_MAX_ENTRY_GAP_SIGMA', 3.0))
                if _gap_sig_mult > 0:
                    _max_gap = max(
                        float(getattr(CFG, 'PO_MAX_DRIFT_BPS', 5.0)) * 4.0,
                        _gap_sig_mult * _sig_for_off * 1e4,
                    )
                    if _gap_bps > _max_gap:
                        log.info(
                            f"[Pending] {sym} target {target:.6f} "
                            f"is {_gap_bps:.1f}bps from mid "
                            f"(> {_max_gap:.1f}) — skip"
                        )
                        return None
        except Exception:
            pass

    # ══ Log القرار ══
    log.debug(f"[Pending] {sym} base={'tunnel' if explicit_target is None else 'watch'} "
              f"offset={_dyn_offset:.6f} ({_dyn_offset/max(float(sig.price),1e-12)*1e4:.2f}bps) "
              f"target={target:.6f}")

    # ══ [SING-TIMING Layer 2] القرار: GTX أم Marketable ══
    # المنطق:
    #   - إذا SING_TIMING_ENABLED=False → GTX عادي (لا شيء يتغير).
    #   - إذا SING_TIMING_ENABLED=True و SING_ACTIVE_MARKETABLE=False
    #     → GTX عادي (Layer 1 فقط يعمل).
    #   - إذا SING_TIMING_ENABLED=True و SING_ACTIVE_MARKETABLE=True
    #     و _sing_state == "ACTIVE" → Marketable Limit.
    #   - غير ذلك → GTX عادي.
    _exec_mode = "gtx"
    _marketable_px = None

    if (getattr(CFG, 'SING_TIMING_ENABLED', False)
            and getattr(CFG, 'SING_ACTIVE_MARKETABLE', False)
            and _sing_state == "ACTIVE"):
        try:
            ob = exchange.fetch_order_book(sym, limit=5)
            _best_bid = float(ob['bids'][0][0])
            _best_ask = float(ob['asks'][0][0])
            _mid = (_best_bid + _best_ask) / 2.0
            _pen_bps = float(getattr(
                CFG, 'SING_ACTIVE_PENETRATION_BPS', 3.0
            ))
            _pen_frac = _pen_bps * 1e-4

            # BUY يقتحم ask صعوداً، SELL يقتحم bid هبوطاً
            if side == 'buy':
                _marketable_px = _best_ask * (1.0 + _pen_frac)
            else:
                _marketable_px = _best_bid * (1.0 - _pen_frac)

            # فحص الانزلاق: كم يبعد الـ marketable عن sig.price؟
            _slip_bps = (abs(_marketable_px - sig.price)
                          / max(sig.price, 1e-12) * 1e4)
            _max_slip = float(getattr(
                CFG, 'SING_ACTIVE_MAX_SLIP_BPS', 15.0
            ))

            if _slip_bps > _max_slip:
                log.info(
                    f"[Sing-Timing-L2] {sym} {sig.action} ACTIVE "
                    f"but slip {_slip_bps:.1f}bps > {_max_slip:.1f}bps "
                    f"— fallback to GTX"
                )
            else:
                o = exchange.create_order(
                    sym, 'limit', side, qty, _marketable_px,
                    params={}  # بدون GTX → يقطع السبريد كـ taker
                )
                _exec_mode = "marketable"
                target = _marketable_px
                log.info(
                    f"[Sing-Timing-L2] {sym} {sig.action} ACTIVE "
                    f"(rho={_sing_rho:+.3f}) → marketable @ "
                    f"{_marketable_px:.6f} (slip={_slip_bps:.1f}bps, "
                    f"mid={_mid:.6f})"
                )
        except Exception as _e:
            log.warning(
                f"[Sing-Timing-L2] {sym} marketable failed: {_e} "
                f"— falling back to GTX"
            )
            _exec_mode = "gtx"

    # ══ وضع الأمر النهائي ══
    if _exec_mode == "gtx":
        _use_mkt = bool(getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True))
        if not _use_mkt:
            # Pure GTX Post-Only Maker path (matches --entry-exec maker)
            try:
                _t_snap = float(exchange.price_to_precision(sym, target))
                o = exchange.create_order(
                    sym, 'limit', side, qty, _t_snap,
                    params={'timeInForce': 'GTX'}
                )
                target = _t_snap
                log.info(
                    f"[Pending] {sym} {sig.action} GTX-Maker "
                    f"@ {target:.6f} qty={qty:.6f}"
                )
            except Exception as e:
                log.info(f"[Pending] {sym} GTX-Maker rejected @ {target:.6f}: {e}")
                return None
        else:
            _allow_crossed = bool(getattr(CFG, 'LIVE_ALLOW_CROSSED_LIMIT', True))
            _already_crossed = _allow_crossed and (
                (side == 'buy' and _ob_ask > 0 and target >= _ob_ask)
                or (side == 'sell' and _ob_bid > 0 and target <= _ob_bid)
            )
            if _already_crossed:
                try:
                    o = exchange.create_order(
                        sym, 'limit', side, qty, target, params={}
                    )
                    _exec_mode = "limit_capped"
                    log.info(
                        f"[Pending] {sym} market already at target "
                        f"(bid={_ob_bid:.6f}, ask={_ob_ask:.6f}) -> "
                        f"Limit @ {target:.6f}"
                    )
                except Exception as e:
                    log.debug(f"[Pending] {sym} capped limit failed @ {target:.6f}: {e}")
                    return None
            else:
                try:
                    _mkt_buf_bps = float(getattr(CFG, 'ENTRY_MARKETABLE_BUFFER_BPS', 150.0))
                    _mkt_px = None
                    _best_bid = 0.0
                    _best_ask = 0.0
                    try:
                        _ob_entry = exchange.fetch_order_book(sym, limit=5)
                        if _ob_entry and _ob_entry.get('bids') and _ob_entry.get('asks'):
                            _best_bid = float(_ob_entry['bids'][0][0])
                            _best_ask = float(_ob_entry['asks'][0][0])
                            if side == 'buy':
                                _mkt_px = _best_ask * (1.0 + _mkt_buf_bps * 1e-4)
                            else:
                                _mkt_px = _best_bid * (1.0 - _mkt_buf_bps * 1e-4)
                            try:
                                _mkt_px = float(exchange.price_to_precision(sym, _mkt_px))
                            except Exception:
                                pass
                    except Exception as _ob_err:
                        log.debug(f"[Pending] {sym} orderbook fetch failed: {_ob_err}")
                        _mkt_px = None

                    if _mkt_px is not None and _mkt_px > 0:
                        o = exchange.create_order(
                            sym, 'limit', side, qty, _mkt_px, params={}
                        )
                        _exec_mode = "marketable"
                        log.info(
                            f"[Pending] {sym} {sig.action} Marketable-Limit "
                            f"@ {_mkt_px:.6f} (buf={_mkt_buf_bps:.0f}bps, "
                            f"bid={_best_bid:.6f}, ask={_best_ask:.6f}, "
                            f"qty={qty:.6f})"
                        )
                    else:
                        o = exchange.create_order(sym, 'market', side, qty)
                        _exec_mode = "market"
                        log.info(
                            f"[Pending] {sym} {sig.action} Market-Fallback "
                            f"(no book) qty={qty:.6f}"
                        )
                except Exception as e:
                    _emsg = str(e)
                    log.debug(f"[Pending] {sym} marketable-limit failed: {_emsg}")
                    try:
                        o = exchange.create_order(sym, 'market', side, qty)
                        _exec_mode = "market"
                        log.info(
                            f"[Pending] {sym} {sig.action} Market-Fallback "
                            f"(marketable failed: {_emsg[:60]}) qty={qty:.6f}"
                        )
                    except Exception as e2:
                        log.warning(
                            f"[Pending] {sym} market fallback ALSO failed: {e2}"
                        )
                        return None

    entry_fi = 0
    try:
        if ad is not None:
            entry_fi = max(0, min(sig.feat_idx, len(ad.E_therm) - 1))
    except Exception:
        entry_fi = 0

    # ══ [UNIFIED / PARITY-PATCH v1] Respect PO_MAX_WAIT_S cap ══
    if getattr(CFG, 'UNIFIED_ENTRY_ENABLED', True):
        _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        _stage1_bars_u = effective_bars(
            int(getattr(CFG, 'UNIFIED_WAIT_BARS_1H', 8))
        )
        _unified_t = float(_stage1_bars_u * _tf_sec_u)
        _cap_t = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
        timeout_s = min(_unified_t, _cap_t) if _cap_t > 0.0 else _unified_t

    # ══ [SING-TIMING Layer 1] تعديل المهلة حسب الحالة ══
    # (نستخدم _sing_state المحسوبة في بداية الدالة)
    if getattr(CFG, 'SING_TIMING_ENABLED', False):
        try:
            _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            if _sing_state == "EMERGING":
                _bars = int(getattr(
                    CFG, 'SING_PENDING_WAIT_EMERGING', 2
                ))
                timeout_s = float(_bars * _tf_sec_u)
                _sing_timeout_reason = f"emerging({_bars}bars)"
                log.info(
                    f"[Sing-Timing] {sym} {sig.action} EMERGING "
                    f"(rho={_sing_rho:+.3f}) — timeout → "
                    f"{_bars} bars ({timeout_s:.0f}s)"
                )
            elif _sing_state == "ACTIVE":
                _bars = int(getattr(
                    CFG, 'SING_PENDING_WAIT_ACTIVE', 1
                ))
                timeout_s = float(_bars * _tf_sec_u)
                _sing_timeout_reason = f"active({_bars}bars)"
                log.debug(
                    f"[Sing-Timing] {sym} {sig.action} ACTIVE "
                    f"(rho={_sing_rho:+.3f}) — timeout → "
                    f"{_bars} bars ({timeout_s:.0f}s)"
                )
        except Exception as _e:
            log.debug(f"[Sing-Timing] L1 timeout hook failed: {_e}")

    # ══ [SING-TIMING Layer 1] فحص حالة الرنين عند وضع الأمر ══
    # الغرض: تعديل المهلة ديناميكياً حسب حالة الرنين.
    #   - DORMANT   → المهلة الافتراضية (8 شموع)
    #   - EMERGING  → 2 شموع (تسريع الانتظار)
    #   - ACTIVE    → 1 شمعة
    #   - DECAYING  → رفض الأمر نهائياً
    #   - INVALID   → المهلة الافتراضية
    _sing_state = "DORMANT"
    _sing_rho = 0.0
    _sing_timeout_reason = "default"
    try:
        if getattr(CFG, 'SING_TIMING_ENABLED', False) and ad is not None:
            _sing_state, _sing_rho = _resonance_state_for_direction(
                ad, int(sig.feat_idx), sig.action, CFG
            )
            _tf_sec_u = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600

            if _sing_state == "DECAYING":
                log.info(
                    f"[Sing-Timing] {sym} {sig.action} DECAYING "
                    f"(rho={_sing_rho:+.3f}) — refusing pending order"
                )
                return None

            if _sing_state == "EMERGING":
                _bars = int(getattr(
                    CFG, 'SING_PENDING_WAIT_EMERGING', 2
                ))
                timeout_s = float(_bars * _tf_sec_u)
                _sing_timeout_reason = f"emerging({_bars}bars)"
                log.info(
                    f"[Sing-Timing] {sym} {sig.action} EMERGING "
                    f"(rho={_sing_rho:+.3f}) — timeout → "
                    f"{_bars} bars ({timeout_s:.0f}s)"
                )
            elif _sing_state == "ACTIVE":
                _bars = int(getattr(
                    CFG, 'SING_PENDING_WAIT_ACTIVE', 1
                ))
                timeout_s = float(_bars * _tf_sec_u)
                _sing_timeout_reason = f"active({_bars}bars)"
                log.info(
                    f"[Sing-Timing] {sym} {sig.action} ACTIVE "
                    f"(rho={_sing_rho:+.3f}) — timeout → "
                    f"{_bars} bars ({timeout_s:.0f}s)"
                )
    except Exception as _e:
        log.debug(f"[Sing-Timing] place_pending hook failed: {_e}")

    rec = {
        'order_id': str(o['id']),
        'sym': sym,
        'side': side,
        'action': sig.action,
        'qty': float(qty),
        'price': target,
        'orig_sl_dist': float(abs(sig.price - sig.sl)),
        'orig_tp_dist': float(abs(sig.tp1 - sig.price)),
        'T_info': float(sig.T_info_val),
        'dyn_risk': float(sig.dynamic_risk),
        'leverage': int(leverage),
        'entry_fi': int(entry_fi),
        'placed_at': time.time(),
        'timeout_s': float(timeout_s),
        'status': 'open',
        'filled': 0.0,
        'avg_price': 0.0,
        'signal_ref': sig,
        '_orig_score': float(getattr(sig, 'score', 0.0)),
        'score_ref': float(sig.score),
        'capital_at_placement': 0.0, # يُملأ لاحقاً إن أردت
        'mmr_at_placement': float(
            _get_mmr_for_symbol(exchange, sym)
        ),
        # ══ [TIME-DECAY] Reference state for repricing ══
        'entry_ref_price': float(getattr(sig, 'entry_ref_price', 0.0)
                                  or sig.price),
        'entry_base_dip': float(getattr(sig, 'entry_base_dip', 0.0)
                                 or abs(target - sig.price)),
        'decay_stage': 0,
        'ad_ref': ad,
        # ══ [SING-TIMING Layer 1] لقطة حالة الرنين عند الوضع ══
        'sing_state_at_placement': str(_sing_state),
        'sing_rho_at_placement': float(_sing_rho),
        'sing_timeout_reason': str(_sing_timeout_reason),
        # ══ [SING-TIMING Layer 2] نمط التنفيذ ══
        'execution_mode': str(_exec_mode),
        'marketable_px': (float(_marketable_px)
                           if _marketable_px is not None else 0.0),
    }
    _PENDING_ORDERS[sym] = rec
    log.info(f"[Pending] {sig.action} {sym} @ {target:.6f} qty={qty:.6f} "
             f"id={rec['order_id']} (timeout={timeout_s:.0f}s)")
    return rec

# ════════════════════════════════════════════════════════════════
# § 18.98  Kill Switch (HMAC-authenticated)
# ════════════════════════════════════════════════════════════════

import hmac as _hmac
import hashlib as _hashlib

_KILL_SWITCH_STATE: Dict = {
    'state': 'ARMED',
    'reason': '',
    'triggered_at': 0.0,
    'last_file_mtime': 0.0,
}


def _kill_sign(reason: str, secret: str) -> str:
    """Compute HMAC-SHA256 token for a given reason."""
    if not secret:
        return ""
    return _hmac.new(secret.encode(), reason.encode(), _hashlib.sha256).hexdigest()


def _kill_verify(reason: str, token: str, secret: str) -> bool:
    """Constant-time verify."""
    if not secret or not token:
        return False
    expected = _kill_sign(reason, secret)
    try:
        return _hmac.compare_digest(expected, token)
    except Exception:
        return False


def _kill_switch_check_file(path: str, secret: str) -> Tuple[bool, str]:
    """
    Read kill switch file. Format:
        {"state": "TRIGGERED", "reason": "...", "token": "..."}
    Returns (should_trigger, reason). Verifies HMAC.
    """
    if not secret:
        return False, ""
    if not os.path.exists(path):
        return False, ""
    try:
        mtime = os.path.getmtime(path)
        # Skip if file not modified since last check
        if mtime <= _KILL_SWITCH_STATE.get('last_file_mtime', 0.0):
            return False, ""
        _KILL_SWITCH_STATE['last_file_mtime'] = mtime

        with open(path) as f:
            data = json.load(f)
        state = str(data.get('state') or 'ARMED')
        reason = str(data.get('reason') or '')
        token = str(data.get('token') or '')

        if state != 'TRIGGERED':
            return False, ""
        if not _kill_verify(reason, token, secret):
            log.warning(f"[KillSwitch] invalid HMAC for reason='{reason}' — ignoring")
            return False, ""
        return True, reason
    except Exception as e:
        log.debug(f"[KillSwitch] file check failed: {e}")
        return False, ""


def _kill_switch_check_auto(cap_live: float, cap_peak: float,
                             daily_loss: float, consec_losses: int
                             ) -> Tuple[bool, str]:
    """
    Automatic triggers (no HMAC needed — internal).
    """
    try:
        # Drawdown from peak
        if cap_peak > 0:
            dd = (cap_peak - cap_live) / cap_peak
            if dd >= float(CFG.MAX_DRAWDOWN_HALT) and CFG.MAX_DRAWDOWN_HALT < 1.0:
                return True, f"drawdown_{dd*100:.1f}%"

        # Consecutive losses (very loose default)
        if consec_losses >= 6:
            return True, f"consec_losses={consec_losses}"

        # Daily loss (only if tracked)
        if daily_loss <= -0.05:
            return True, f"daily_loss={daily_loss*100:.1f}%"

        return False, ""
    except Exception as e:
        log.debug(f"[KillSwitch] auto check failed: {e}")
        return False, ""


def _kill_switch_trigger(reason: str, exchange,
                          open_pos_live: Dict, state_file: str) -> None:
    """
    Emergency: flatten all positions and stop.
    """
    log.critical(f"[KillSwitch] TRIGGERED: {reason}")
    _KILL_SWITCH_STATE['state'] = 'TRIGGERED'
    _KILL_SWITCH_STATE['reason'] = reason
    _KILL_SWITCH_STATE['triggered_at'] = time.time()

    for _lv_s in list(_PENDING_ORDERS.keys()):
        try:
            _lv_o = _PENDING_ORDERS[_lv_s].get('order_id')
            if _lv_o:
                exchange.cancel_order(_lv_o, _lv_s)
        except Exception:
            pass
    # Flatten every open position
    for sym in list(open_pos_live.keys()):
        try:
            pos = open_pos_live[sym]
            close_side = 'sell' if pos['action'] == 'BUY' else 'buy'
            o = exchange.create_order(sym, 'market', close_side, pos['qty'],
                                      None, params={'reduceOnly': True})
            v = verify_fill(exchange, o['id'], sym, timeout_s=3.0)
            px = v['avg_price'] if v and v['filled'] else 0.0
            log.critical(f"[KillSwitch] flattened {sym} @ {px:.6f}")
            try:
                _cancel_all_protective_orders(exchange, sym)
            except Exception:
                pass
            del open_pos_live[sym]
        except Exception as e:
            log.error(f"[KillSwitch] flatten {sym} failed: {e}")

    # Cancel all pending
    for sym in list(_PENDING_ORDERS.keys()):
        rec = _PENDING_ORDERS[sym]
        oid = rec.get('order_id')
        if oid:
            try:
                exchange.cancel_order(oid, sym)
            except Exception:
                pass
        _PENDING_ORDERS.pop(sym, None)

    try:
        _lv_kill_flatten_all(exchange)
    except Exception as _e:
        log.error(f"[KillSwitch] second pass failed: {_e}")
    # Persist state
    try:
        _lv_save_state(state_file, open_pos_live)
    except Exception:
        pass
    save_pending_orders()

# ════════════════════════════════════════════════════════════════
# § 18.96  Extended Reconciliation (_SYMBOL_META ↔ Exchange)
# ════════════════════════════════════════════════════════════════

def reconcile_symbol_meta(exchange, symbols: List[str]) -> int:
    """
    For each symbol in _SYMBOL_META, verify leverage/margin match exchange.
    Fix mismatches when no position exists.
    Returns count of fixed entries.
    """
    global _SYMBOL_META
    fixed = 0
    for sym in list(_SYMBOL_META.keys()):
        if sym not in symbols:
            continue
        meta = _SYMBOL_META[sym]
        if not meta.get('setup_done'):
            continue

        # Check for existing position
        has_pos = False
        try:
            positions = exchange.fetch_positions([sym])
            for p in positions:
                amt = float(p['info'].get('positionAmt', 0) or 0)
                if abs(amt) > 0:
                    has_pos = True
                    break
        except Exception as e:
            log.debug(f"[ReconcileMeta] fetch_positions {sym}: {e}")
            continue

        # Verify current leverage
        try:
            lev_info = exchange.fetch_leverage(sym)
            cur_lev = int(lev_info.get('leverage', 0))
        except Exception as e:
            log.debug(f"[ReconcileMeta] fetch_leverage {sym}: {e}")
            continue

        cached_lev = int(meta.get('leverage', 0))
        if cur_lev != cached_lev:
            if has_pos:
                log.warning(
                    f"[ReconcileMeta] {sym} cached_lev={cached_lev}x "
                    f"but exchange={cur_lev}x (position open — updating cache)"
                )
                meta['leverage'] = cur_lev
            else:
                log.warning(
                    f"[ReconcileMeta] {sym} cached_lev={cached_lev}x "
                    f"but exchange={cur_lev}x (no position — updating cache)"
                )
                meta['leverage'] = cur_lev
            meta['updated_ts'] = time.time()
            fixed += 1

    if fixed > 0:
        save_symbol_meta()
        log.info(f"[ReconcileMeta] {fixed} symbols updated")
    return fixed

# ════════════════════════════════════════════════════════════════
# § 19  وضع Live / Testnet
# ════════════════════════════════════════════════════════════════

# ════════════════════════════════════════════════════════════════
# § 19  وضع Live / Testnet (النسخة المحسنة عالية السرعة - HFT)
# ════════════════════════════════════════════════════════════════

# ════════════════════════════════════════════════════════════════
# [LIVE-PARITY v1] — lifecycle hardening so LIVE follows the BACKTEST
# ----------------------------------------------------------------
# Inserted by apply_live_fixes.py. Everything here is additive:
#   * new helpers (prefix _lv_)
#   * wrappers that re-bind existing functions (originals kept as
#     _lv_orig_*; rollback = delete this whole block + undo the
#     small in-loop edits, see docs/LIVE_LIFECYCLE.md §ROLLBACK)
# No physics constant / entropy window / K parameter is touched.
# ════════════════════════════════════════════════════════════════

_LV_LAST_EXIT: Dict[str, float] = {}     # sym -> ts of last exit seen by reconcile / cleanup
_LV_ASSETS: Dict = {}                    # last built assets (set every cycle by run_live)
_LV_STATE: Dict = {'recon_immediate': True}


def _lv_cfg(name, default):
    return getattr(CFG, name, default)


def _lv_atomic_json(path, obj) -> None:
    # write-then-rename (crash-safe) and [REV-FIX v2] skipped when unchanged
    _json_write_if_changed(path, obj, indent=2, fsync=True)


def _lv_save_state(path, obj) -> None:
    try:
        _lv_atomic_json(path, obj)
    except Exception as e:
        log.warning(f"[State] atomic save failed: {e}")


def _lv_fetch_positions(exchange, symbols=None):
    # returns {sym: {'qty','entry','side','liq'}} or None when the API call failed
    # (None must never be interpreted as "no positions")
    try:
        _rate_record(5.0)
        raw = exchange.fetch_positions(list(symbols)) if symbols else exchange.fetch_positions()
    except Exception as e:
        log.debug(f"[LV] fetch_positions failed: {e}")
        return None
    out = {}
    for p in raw or []:
        try:
            info = p.get('info') or {}
            amt = float(info.get('positionAmt', 0) or 0)
            if abs(amt) < 1e-12:
                continue
            s = str(p.get('symbol') or '')
            s = s.split(':')[0] if ':' in s else s
            out[s] = {
                'qty': abs(amt),
                'entry': float(info.get('entryPrice', 0) or p.get('entryPrice', 0) or 0),
                'side': 'BUY' if amt > 0 else 'SELL',
                'liq': float(info.get('liquidationPrice', 0) or 0),
            }
        except Exception:
            continue
    return out


def _lv_amount_prec(exchange, sym, qty) -> float:
    try:
        return float(exchange.amount_to_precision(sym, qty))
    except Exception:
        return float(qty)


def _lv_min_amount(exchange, sym) -> float:
    try:
        m = exchange.market(sym)
        v = ((m.get('limits') or {}).get('amount') or {}).get('min')
        return float(v) if v else 0.0
    except Exception:
        return 0.0


def _lv_est_net(pos, exit_px, qty, taker: bool, entry_fee: bool = True) -> float:
    # same arithmetic as simulate_portfolio._close / _partial_tp:
    # gross - entry maker fee - exit fee (taker or maker)
    entry = float(pos.get('entry') or 0.0)
    qty = float(qty)
    if pos.get('action') == 'BUY':
        gross = (float(exit_px) - entry) * qty
    else:
        gross = (entry - float(exit_px)) * qty
    fee = qty * float(exit_px) * (CFG.TAKER_FEE if taker else CFG.MAKER_FEE)
    if entry_fee:
        fee += qty * entry * CFG.MAKER_FEE
    return gross - fee


def _lv_est_funding(pos, now=None) -> float:
    # mirrors backtest funding model (hold_bars // FUNDING_INTERVAL_BARS)
    try:
        now = now or time.time()
        tf = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
        hold_bars = max(0.0, (now - float(pos.get('entry_ts') or now)) / tf)
        n = int(hold_bars) // max(int(CFG.FUNDING_INTERVAL_BARS), 1)
        return float(pos.get('qty') or 0) * float(pos.get('entry') or 0) * CFG.FUNDING_RATE_COST * n
    except Exception:
        return 0.0


def _lv_exit_from_trades(exchange, sym, pos):
    # exact exit info from the user's own fills (1 call per closed position, weight ~5)
    try:
        since = int((float(pos.get('entry_ts') or 0) - 120.0) * 1000)
        _rate_record(5.0)
        trs = exchange.fetch_my_trades(sym, since=since, limit=100)
    except Exception as e:
        log.debug(f"[LV] fetch_my_trades {sym} failed: {e}")
        return None
    close_side = 'sell' if pos.get('action') == 'BUY' else 'buy'
    q = c = fee_all = realized = 0.0
    for t in trs or []:
        try:
            if int(t.get('timestamp') or 0) < since:
                continue
            f = t.get('fee') or {}
            fee_all += float(f.get('cost') or 0.0)
            if t.get('side') != close_side:
                continue
            a = float(t.get('amount') or 0.0)
            px = float(t.get('price') or 0.0)
            q += a
            c += a * px
            realized += float((t.get('info') or {}).get('realizedPnl') or 0.0)
        except Exception:
            continue
    if q <= 0:
        return None
    return {'qty': q, 'avg_price': c / q, 'net': realized - fee_all}


def _lv_on_exchange_closed(exchange, sym, pos, rsn_hint="ExchangeClosed") -> None:
    # position vanished on the exchange (broker SL/TP/liq/manual): log it, clean orders
    info = _lv_exit_from_trades(exchange, sym, pos)
    px, net, src = 0.0, None, 'estimate'
    if info is not None:
        px, net, src = float(info['avg_price']), float(info['net']), 'trades'
    else:
        try:
            px = float(exchange.fetch_ticker(sym).get('last') or 0.0)
        except Exception:
            px = float(pos.get('entry') or 0.0)
        qty = float(pos.get('qty') or 0.0)
        net = _lv_est_net(pos, px, qty, taker=True) + float(pos.get('_partial_pnl', 0.0)) \
            - _lv_est_funding(pos)
    tp = float(pos.get('tp1') or 0.0)
    sl = float(pos.get('sl') or 0.0)
    cls = rsn_hint
    if px > 0 and pos.get('action') in ('BUY', 'SELL'):
        if tp > 0 and ((pos['action'] == 'BUY' and px >= tp * 0.999)
                       or (pos['action'] == 'SELL' and px <= tp * 1.001)):
            cls = "BEEsc-breakeven" if pos.get('_be_esc_done') else "Hard TP"
        elif sl > 0 and ((pos['action'] == 'BUY' and px <= sl * 1.001)
                         or (pos['action'] == 'SELL' and px >= sl * 0.999)):
            cls = "Emergency SL"
    reason = f"{cls} (exchange-protective|{src})"
    log.info(f"[Exit-Cleanup] {sym} closed on exchange px={px:.6f} "
             f"net=${(net or 0.0):+.4f} src={src} reason={cls}")
    try:
        _trade_log_from_live(pos, px, reason, ad=_LV_ASSETS.get(sym), net_pnl=net)
    except Exception as e:
        log.debug(f"[TradeLog] exchange-closed hook failed: {e}")
    try:
        _cancel_all_protective_orders(exchange, sym)
    except Exception:
        pass
    _LV_LAST_EXIT[sym] = time.time()


def _lv_finalize_position(exchange, sym, pos, ad=None) -> None:
    # make sure every live position record carries all fields the manager relies on
    try:
        pos.setdefault('_sym', sym)
        entry = float(pos.get('entry') or 0.0)
        if not pos.get('sl_dist_initial') and entry > 0 and pos.get('sl'):
            pos['sl_dist_initial'] = float(abs(entry - float(pos['sl'])))
        lev = int(pos.get('leverage') or _SYMBOL_META.get(sym, {}).get('leverage') or 0)
        if lev > 0:
            pos['leverage'] = lev
        if not pos.get('mmr'):
            try:
                pos['mmr'] = float(_get_mmr_for_symbol(exchange, sym))
            except Exception:
                pos['mmr'] = float(_lv_cfg('LIQ_FALLBACK_MMR', 0.02))
        if (pos.get('liq_price_estimated') is None and lev > 0 and entry > 0
                and pos.get('action') in ('BUY', 'SELL')):
            pos['liq_price_estimated'] = compute_liquidation_price(
                entry, pos['action'], lev, float(pos['mmr']))
        if ad is not None:
            if not pos.get('_entry_ci'):
                pos['_entry_ci'] = int(max(0, len(ad.closes) - 2))
            if 'trail_dist_frac' not in pos:
                try:
                    fi = max(0, min(len(ad.E_therm) - 1, len(ad.closes) - 2 - ad.feat_start))
                    td, ta = compute_trail_params(ad, fi)
                    pos['trail_dist_frac'], pos['trail_activate_frac'] = float(td), float(ta)
                except Exception:
                    pass
        if entry > 0:
            pos.setdefault('peak_price', entry)
            pos.setdefault('_hi', entry)
            pos.setdefault('_lo', entry)
            pos.setdefault('_last_sub_ts', 0)
    except Exception as e:
        log.debug(f"[LV] finalize {sym} failed: {e}")


def _lv_adopt(exchange, sym, ex, assets=None, state_hint=None):
    # build a complete local record for an exchange-only position and PROTECT it now
    entry, side, qty = float(ex['entry']), ex['side'], float(ex['qty'])
    max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(_lv_cfg('SL_WIDEN_MULT', 1.0))
    tp_mult = float(_lv_cfg('TP_MULT', 1.5))
    sl_dist = tp_dist = 0.0
    src = 'fallback'
    T_info, dyn_risk = 0.0, 0.01

    # ══ [ORPHAN-STATE] Prefer state-file SL/TP values if valid ══
    # The user requirement: if an orphan position has SL/TP recorded
    # in the state file, place THOSE on the exchange as-is, instead
    # of recomputing them from physics. Fall back to physics only
    # when the state has no valid record for this symbol.
    if state_hint is not None:
        try:
            _st_sl = float(state_hint.get('sl') or 0)
            _st_tp = float(state_hint.get('tp1') or 0)
        except Exception:
            _st_sl = _st_tp = 0.0
        if _st_sl > 0 and _st_tp > 0:
            _sl_side_ok = ((side == 'BUY' and _st_sl < entry) or
                           (side == 'SELL' and _st_sl > entry))
            _tp_side_ok = ((side == 'BUY' and _st_tp > entry) or
                           (side == 'SELL' and _st_tp < entry))
            if _sl_side_ok and _tp_side_ok:
                sl_dist = abs(entry - _st_sl)
                tp_dist = abs(_st_tp - entry)
                src = 'state'
                T_info = float(state_hint.get('T_info') or 0.0)
                dyn_risk = float(state_hint.get('dyn_risk') or 0.01)
                log.info(
                    f"[Reconcile] {sym} orphan: using state SL="
                    f"{_st_sl:.6f} TP={_st_tp:.6f}"
                )
            else:
                log.info(
                    f"[Reconcile] {sym} orphan: state SL={_st_sl:.6f} "
                    f"TP={_st_tp:.6f} invalid side -- using physics"
                )

    prec = _PENDING_ORDERS.get(sym)
    if sl_dist <= 0 and prec is not None:
        sd0 = float(prec.get('orig_sl_dist') or 0.0)
        td0 = float(prec.get('orig_tp_dist') or 0.0)
        if sd0 > 0 and td0 > 0:
            sl_dist, tp_dist, src = sd0, td0, 'pending'
            T_info = float(prec.get('T_info') or 0.0)
            dyn_risk = float(prec.get('dyn_risk') or 0.01)
    ad = (assets or {}).get(sym)
    if sl_dist <= 0 and ad is not None:
        try:
            ci = len(ad.closes) - 2
            fi = max(0, min(ci - ad.feat_start, len(ad.E_therm) - 1))
            sl_dist = float(compute_geodesic_stop(entry, ad, fi, CFG))
            tp_dist = sl_dist * tp_mult
            src = 'physics'
        except Exception:
            sl_dist = 0.0
    if sl_dist <= 0 or not np.isfinite(sl_dist):
        sl_dist = entry * 0.015
        tp_dist = sl_dist * tp_mult
        src = 'fallback'
    if sl_dist > entry * max_sl_frac:
        rr = tp_dist / max(sl_dist, 1e-12)
        sl_dist = entry * max_sl_frac
        tp_dist = sl_dist * rr
    if side == 'BUY':
        sl, tp = entry - sl_dist, entry + tp_dist
    else:
        sl, tp = entry + sl_dist, entry - tp_dist
    pos = {
        'action': side, 'entry': entry, 'qty': qty, 'sl': sl, 'tp1': tp,
        'T_info': T_info, 'dyn_risk': dyn_risk, 'entry_ts': time.time(),
        'adopted': True, 'adopt_geometry': src, 'sl_dist_initial': float(sl_dist),
        '_sym': sym, '_trail_bars_held': 0, '_trail_peak_R': 0.0,
        '_trail_last_update_ts': 0.0,
    }
    if prec is not None:
        # an entry order may still be resting on the exchange: cancel it so qty cannot grow
        try:
            oid = prec.get('order_id')
            if oid:
                exchange.cancel_order(oid, sym)
        except Exception:
            pass
        _PENDING_ORDERS.pop(sym, None)
    _lv_finalize_position(exchange, sym, pos, ad)
    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        try:
            if _place_protective_orders(exchange, sym, pos):
                pos['_prot_last_sl'] = float(pos['sl'])
                pos['_prot_last_tp'] = float(pos['tp1'])
        except Exception as e:
            log.warning(f"[Reconcile] {sym} protection on adopt failed: {e}")
    log.warning(f"[Reconcile] ADOPTED {sym} {side} qty={qty} entry={entry:.6f} "
                f"sl={sl:.6f} tp={tp:.6f} geometry={src} "
                f"protected={'yes' if pos.get('_prot_last_sl') else 'NO'}")
    return pos


def _lv_mark_partial_taken(pos, new_qty, src='sync') -> None:
    old = float(pos.get('qty') or 0.0)
    closed = max(0.0, old - float(new_qty))
    px = float(pos.get('_broker_partial_px') or 0.0)
    if px <= 0:
        d0 = float(pos.get('sl_dist_initial') or 0.0)
        r = float(_lv_cfg('PARTIAL_TP_R', 1.0))
        px = float(pos['entry']) + (d0 * r if pos['action'] == 'BUY' else -d0 * r)
    pos['_partial_pnl'] = float(pos.get('_partial_pnl', 0.0)) + _lv_est_net(pos, px, closed, taker=True)
    pos['qty'] = float(new_qty)
    pos['_partial_taken'] = True
    pos['_partial_src'] = src
    pos['_prot_last_sl'] = None      # force protective re-sync with the new qty
    log.info(f"[PartialTP] {pos.get('_sym', '?')} broker partial detected ({src}) "
             f"closed={closed:.6f} px≈{px:.6f} remaining={pos['qty']:.6f}")


def _lv_sync_with_exchange(exchange, sym, pos) -> str:
    # 'ok' | 'error' | 'missing' (first miss) | 'closed' (confirmed)
    ex = _lv_fetch_positions(exchange, [sym])
    if ex is None:
        return 'error'
    now = time.time()
    if sym not in ex:
        first = float(pos.get('_missing_ts') or 0.0)
        if first <= 0:
            pos['_missing_ts'] = now
            return 'missing'
        if now - first >= float(_lv_cfg('LIVE_MISSING_CONFIRM_S', 20.0)):
            return 'closed'
        return 'missing'
    pos.pop('_missing_ts', None)
    e = ex[sym]
    local = float(pos.get('qty') or 0.0)
    if local > 0 and e['qty'] < local * 0.98:
        if (pos.get('_broker_partial') and not pos.get('_partial_taken')
                and e['qty'] <= local * (1.0 - float(_lv_cfg('PARTIAL_TP_PCT', 0.5)) * 0.8)):
            _lv_mark_partial_taken(pos, e['qty'], 'sync')
        else:
            log.warning(f"[Sync] {sym} qty {local} -> {e['qty']} (exchange)")
            pos['qty'] = e['qty']
            pos['_prot_last_sl'] = None
    elif local > 0 and e['qty'] > local * 1.02:
        log.warning(f"[Sync] {sym} qty grew {local} -> {e['qty']} (late fill?) — re-protecting")
        pos['qty'] = e['qty']
        pos['_prot_last_sl'] = None
    if e['entry'] > 0:
        pos['entry'] = e['entry']
    return 'ok'


def _lv_update_extremes(exchange, sym, pos, price, now) -> None:
    """
    Update _hi/_lo for trailing SL.

    Two modes:
      • Default (TRAIL_USE_SUBBARS_ONLY=False):
          ticker (5s) + 1m candles (15s). Fast but not parity.

      • [SUB-BAR PARITY MODE] (TRAIL_USE_SUBBARS_ONLY=True):
          CLOSED sub-bars only. Uses OHLCV of sub_tf (e.g., 15m),
          EXCLUDING the currently-forming bar. Matches backtest
          ad.sub_highs/ad.sub_lows exactly.

    Only _hi/_lo (peak tracking) is affected.
    SL/TP hit detection remains ticker-based for safety.
    """
    try:
        entry = float(pos.get('entry') or 0.0)
        if entry <= 0:
            return

        # ══ [SUB-BAR PARITY MODE] ══
        if getattr(CFG, 'TRAIL_USE_SUBBARS_ONLY', False):
            _sub_tf = _get_subbars_tf(CFG.timeframe) or CFG.timeframe
            try:
                import ccxt as _cc
                _sub_sec = int(_cc.binance().parse_timeframe(_sub_tf))
            except Exception:
                _sub_sec = 900  # 15m fallback

            _now_ms = int(now * 1000)
            _last_ts = int(pos.get('_last_sub_ts', 0))
            _entry_ts_ms = int(float(pos.get('entry_ts', 0)) * 1000)
            if _entry_ts_ms <= 0:
                _entry_ts_ms = _now_ms - (24 * 60 * 60 * 1000)

            if _last_ts <= 0:
                _last_ts = _entry_ts_ms
                _max_lookback_ms = _now_ms - (7 * 24 * 60 * 60 * 1000)
                if _last_ts < _max_lookback_ms:
                    _last_ts = _max_lookback_ms
                    log.debug(f"[SubBar-Parity] {sym} capped lookback at 7 days")

            _current_open_ms = (_now_ms // (_sub_sec * 1000)) * (_sub_sec * 1000)
            _last_closed_open_ms = _current_open_ms - (_sub_sec * 1000)

            if _last_ts >= _last_closed_open_ms:
                return

            _all_candles = []
            _loop_since = _last_ts
            for _ in range(20):
                try:
                    _rate_record(2.0)
                    _chunk = exchange.fetch_ohlcv(
                        sym, _sub_tf, since=_loop_since, limit=500
                    )
                except Exception as _e:
                    log.debug(f"[SubBar-Parity] {sym} fetch failed: {_e}")
                    break
                if not _chunk:
                    break
                _all_candles.extend(_chunk)
                _last_chunk_ts = int(_chunk[-1][0])
                if _last_chunk_ts + _sub_sec * 1000 > _now_ms:
                    break
                if _last_chunk_ts <= _loop_since:
                    break
                _loop_since = _last_chunk_ts + _sub_sec * 1000

            if not _all_candles:
                return

            _new_bar_count = 0
            for _c in _all_candles:
                _ts = int(_c[0])
                if _ts + _sub_sec * 1000 > _now_ms:
                    break
                if _ts <= int(pos.get('_last_sub_ts', 0)):
                    continue
                _high = float(_c[2])
                _low = float(_c[3])
                pos['_hi'] = max(float(pos.get('_hi', entry)), _high)
                pos['_lo'] = min(float(pos.get('_lo', entry)), _low)
                pos['_last_sub_ts'] = _ts
                _new_bar_count += 1

            if _new_bar_count > 0:
                log.debug(
                    f"[SubBar-Parity] {sym} {_new_bar_count} new "
                    f"{_sub_tf} bar(s) closed: hi={pos['_hi']:.6f} "
                    f"lo={pos['_lo']:.6f}"
                )
            return

        # ══ [LEGACY MODE] Current ticker-based behavior ══
        hi = max(float(pos.get('_hi', entry)), float(price))
        lo = min(float(pos.get('_lo', entry)), float(price))
        if now - float(pos.get('_ext_ts', 0.0)) >= float(_lv_cfg('LIVE_MFE_POLL_S', 15.0)):
            pos['_ext_ts'] = now
            try:
                _rate_record(1.0)
                t0 = float(pos.get('entry_ts') or now) * 1000.0
                for c in exchange.fetch_ohlcv(sym, '1m', limit=3) or []:
                    if float(c[0]) > t0:
                        hi = max(hi, float(c[2]))
                        lo = min(lo, float(c[3]))
            except Exception as e:
                log.debug(f"[LV] 1m extremes {sym} failed: {e}")
        pos['_hi'], pos['_lo'] = hi, lo
    except Exception as e:
        log.debug(f"[LV] update_extremes {sym} failed: {e}")


def _lv_open_orders_all(exchange, sym):
    # Binance moved conditional orders (STOP_MARKET / TAKE_PROFIT_MARKET) to the "Algo Order" service.
    # Depending on the ccxt version they are listed by fetch_open_orders(sym) or only with
    # params={'trigger': True}. Ask both and merge by id.
    seen, out = set(), []
    for prm in (None, {'trigger': True}):
        try:
            lst = exchange.fetch_open_orders(sym) if prm is None else exchange.fetch_open_orders(sym, params=prm)
        except Exception:
            continue
        for o in lst or []:
            k = str(o.get('id'))
            if k not in seen:
                seen.add(k)
                out.append(o)
    return out


def _lv_calibrate_visibility(exchange, sym) -> None:
    # right after a SUCCESSFUL protective placement the STOP must be listable. If it is not, our
    # verification / duplicate-cancel logic is blind (old ccxt vs Binance algo orders): say so loudly
    # and stop the verification loop instead of re-placing orders forever.
    try:
        vis = any(_is_protective_order(o) for o in _lv_open_orders_all(exchange, sym))
    except Exception:
        return
    _LV_STATE['prot_visible'] = bool(vis)
    if not vis:
        log.critical("[Prot] protective orders were accepted but are NOT visible in fetch_open_orders — "
                     "upgrade ccxt / check Binance Algo-Order migration (params={'trigger': True}). "
                     "Verification disabled; duplicates may accumulate. See LIVE_LIFECYCLE.md §L6.")


def _lv_ensure_protection(exchange, sym, pos, now) -> None:
    # (re)place broker-side SL/TP whenever they are missing, stale vs pos['sl'],
    # or (every 5 min) not found on the exchange
    if not getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        return
    last = pos.get('_prot_last_sl')
    last_tp = pos.get('_prot_last_tp')
    stale = (
        (last is None)
        or (last_tp is None)
        or abs(float(pos.get('sl') or 0.0) - float(last)) > 1e-9 * max(float(pos.get('sl') or 1.0), 1.0)
        or abs(float(pos.get('tp1') or 0.0) - float(last_tp)) > 1e-9 * max(float(pos.get('tp1') or 1.0), 1.0)
    )
    if ((not stale) and _LV_STATE.get('prot_visible') is not False
            and now - float(pos.get('_prot_chk_ts', 0.0)) >= float(_lv_cfg('LIVE_PROT_VERIFY_S', 300.0))):
        pos['_prot_chk_ts'] = now
        try:
            _rate_record(2.0)
            orders = _lv_open_orders_all(exchange, sym)
            # [CLASSIFIER-FIX] helper-based check (ccxt normalizes type)
            prot_orders = [o for o in orders if _is_protective_order(o)]
            has_sl = any(not _is_tp_protective(o) for o in prot_orders)
            if not has_sl:
                log.critical(
                    f"[Prot] {sym} STOP order NOT FOUND on exchange "
                    f"-- re-placing"
                )
                stale = True
        except Exception as e:
            log.debug(f"[LV] verify protection {sym} failed: {e}")
    if not stale:
        return
    if now - float(pos.get('_prot_try_ts', 0.0)) < float(_lv_cfg('LIVE_PROT_RETRY_S', 20.0)):
        return
    pos['_prot_try_ts'] = now
    if pos.get('_broker_partial') and not pos.get('_partial_taken'):
        # the partial leg may already have fired: re-placing it would take a SECOND partial
        _lv_sync_with_exchange(exchange, sym, pos)
        pos['_sync_ts'] = now
    try:
        ok = _place_protective_orders(exchange, sym, pos)
    except Exception as e:
        log.warning(f"[Prot] {sym} re-place error: {e}")
        ok = False
    if ok:
        pos['_prot_last_sl'] = float(pos['sl'])
        pos['_prot_last_tp'] = float(pos['tp1'])
        pos['_prot_fail'] = 0
        if _LV_STATE.get('prot_visible') is None:
            _lv_calibrate_visibility(exchange, sym)
    else:
        pos['_prot_fail'] = int(pos.get('_prot_fail', 0)) + 1
        if pos['_prot_fail'] >= 3:
            log.critical(f"[Prot] {sym} UNPROTECTED on exchange after {pos['_prot_fail']} attempts "
                         f"— bot-side monitor is the only guard")


def _lv_get_exchange_sl(exchange, sym, pos):
    """
    [SMART-BE] Return the price of the current SL order on the exchange
    for this position, or None if no SL exists on the exchange.

    Non-TP protective orders only.
    """
    try:
        orders = _lv_open_orders_all(exchange, sym)
    except Exception as e:
        log.debug(f"[SmartBE] {sym} fetch orders failed: {e}")
        return None
    for o in orders:
        if not _is_protective_order(o):
            continue
        # [CLASSIFIER-FIX] use helper for TP detection
        if _is_tp_protective(o):
            continue
        _info = o.get('info') or {}
        sp = float(
            o.get('stopPrice')
            or o.get('triggerPrice')
            or _info.get('stopPrice')
            or _info.get('triggerPrice')
            or 0
        )
        if sp > 0:
            return sp
    return None


def _lv_breakeven(exchange, sym, pos, now) -> None:
    """
    Live twin of the backtest BREAKEVEN-SL.

    [SMART-BE] The exchange SL is read first. Behaviour:
      * Exchange SL at the same price as our target → NO-OP (do nothing)
      * Exchange SL at a different price            → cancel it, then
                                                      place the new SL
      * No exchange SL                              → place the new SL
    """
    if getattr(CFG, 'TRAIL_ENABLED', True) or not getattr(CFG, 'BREAKEVEN_ENABLED', True):
        return
    if pos.get('_be_done'):
        return
    entry = float(pos.get('entry') or 0.0)
    d0 = float(pos.get('sl_dist_initial') or 0.0)
    if entry <= 0 or d0 <= 0:
        return
    r = float(_lv_cfg('BREAKEVEN_AT_R', 1.0))
    mfe = (float(pos.get('_hi', entry)) - entry) if pos['action'] == 'BUY' \
          else (entry - float(pos.get('_lo', entry)))
    if mfe < d0 * r:
        return
    cur = float(pos['sl'])
    better = (entry > cur) if pos['action'] == 'BUY' else (entry < cur)
    pos['_be_done'] = True
    if not better:
        return

    _target_sl = entry

    # ══ [SMART-BE] Read the actual SL that's on the exchange ══
    _exch_sl = _lv_get_exchange_sl(exchange, sym, pos)

    if _exch_sl is not None:
        _same = abs(_exch_sl - _target_sl) / max(abs(_target_sl), 1e-9) < 1e-4
        if _same:
            # Same price -> no-op, just record it as placed
            pos['sl'] = _target_sl
            pos['_prot_last_sl'] = _exch_sl
            pos['_be_ts'] = now
            log.info(
                f"[Breakeven] {sym} exchange SL already at "
                f"{_exch_sl:.6f} -- no-op"
            )
            return
        # Different price -> cancel the existing SL first (explicit replace)
        log.info(
            f"[Breakeven] {sym} replacing exchange SL "
            f"{_exch_sl:.6f} -> {_target_sl:.6f}"
        )
        try:
            _cancel_all_protective_orders(exchange, sym)
            time.sleep(0.5)
        except Exception as _e:
            log.warning(f"[Breakeven] {sym} cancel before replace failed: {_e}")
        # ══ [BREAKEVEN-FIX] Force _lv_ensure_protection to re-place
        # immediately, bypassing the LIVE_PROT_RETRY_S cooldown.
        # Without this line, if _prot_try_ts was set < 20s ago (which
        # happens right after ANY protective placement), the position
        # stays NAKED until the cooldown expires. This closes the window.
        pos['_prot_try_ts'] = 0

    pos['sl'] = _target_sl
    pos['_be_ts'] = now
    pos['_prot_last_sl'] = None
    log.info(
        f"[Breakeven] {sym} {pos['action']} MFE={mfe:.6f} >= {r}R "
        f"({d0 * r:.6f}) -> SL moved to {_target_sl:.6f}"
    )


def _lv_manage_position(exchange, sym, pos, price, ad, state_file, open_pos_live, last_exit_time) -> str:
    now = time.time()
    try:
        if now - float(pos.get('_sync_ts', 0.0)) >= float(_lv_cfg('LIVE_POS_SYNC_S', 60.0)):
            pos['_sync_ts'] = now
            st = _lv_sync_with_exchange(exchange, sym, pos)
            if st == 'closed':
                _lv_on_exchange_closed(exchange, sym, pos)
                open_pos_live.pop(sym, None)
                last_exit_time[sym] = now
                _lv_save_state(state_file, open_pos_live)
                return 'closed'
        _lv_upgrade_adopted(exchange, sym, pos, ad)
        _lv_update_extremes(exchange, sym, pos, price, now)
        _lv_breakeven(exchange, sym, pos, now)
        _lv_ensure_protection(exchange, sym, pos, now)
    except Exception as e:
        log.warning(f"[LV] manage {sym} failed: {e}")
    return 'ok'


# ── reconcile (re-bound) ─────────────────────────────────────────
_lv_orig_reconcile_state_machine = reconcile_state_machine


def _lv_reconcile_state_machine(exchange, open_pos_live: Dict, symbols=None) -> Dict:
    # full exchange<->local sync. symbols=None → ALL positions (orphan scan).
    # * API failure never wipes local state
    # * local-only positions are removed only after a confirmation delay (except at startup)
    # * removed positions are LOGGED (exact net from fills when possible) + cooldown
    # * adopted positions get full fields + protective orders immediately
    ex = _lv_fetch_positions(exchange, symbols)
    if ex is None:
        return open_pos_live
    now = time.time()
    changed = 0
    confirm = float(_lv_cfg('LIVE_MISSING_CONFIRM_S', 20.0))
    # ══ [ORPHAN-STATE] Snapshot the state file BEFORE any removal, so
    # that _lv_adopt can read the recorded SL/TP values for any symbol
    # that exists on the exchange but not in local memory.
    _state_snapshot = dict(open_pos_live)
    for sym in list(open_pos_live.keys()):
        if symbols and sym not in symbols:
            continue
        if sym in ex:
            open_pos_live[sym].pop('_missing_ts', None)
            continue
        pos = open_pos_live[sym]
        first = float(pos.get('_missing_ts') or 0.0)
        if (not _LV_STATE.get('recon_immediate')) and (first <= 0 or now - first < confirm):
            if first <= 0:
                pos['_missing_ts'] = now
            continue
        log.warning(f"[Reconcile] {sym} local-only → removing (closed on exchange)")
        _lv_on_exchange_closed(exchange, sym, pos, 'Reconcile-Closed')
        del open_pos_live[sym]
        changed += 1
    for sym, e in ex.items():
        if sym in open_pos_live:
            loc = open_pos_live[sym]
            lq = float(loc.get('qty') or 0.0)
            if lq > 0 and abs(lq - e['qty']) / max(e['qty'], 1e-9) > 0.01:
                if (e['qty'] < lq and loc.get('_broker_partial') and not loc.get('_partial_taken')
                        and e['qty'] <= lq * (1.0 - float(_lv_cfg('PARTIAL_TP_PCT', 0.5)) * 0.8)):
                    _lv_mark_partial_taken(loc, e['qty'], 'reconcile')
                else:
                    log.warning(f"[Reconcile] {sym} qty: local={lq} → {e['qty']}")
                    loc['qty'] = e['qty']
                    loc['_prot_last_sl'] = None
                changed += 1
            if e['entry'] > 0:
                loc['entry'] = e['entry']
        else:
            prec = _PENDING_ORDERS.get(sym)
            if prec is not None and str(prec.get('status') or 'open') in ('open', 'partially_filled', 'new'):
                age = now - float(prec.get('placed_at') or now)
                if age <= float(prec.get('timeout_s') or 0.0) + float(_lv_cfg('LIVE_PENDING_GRACE_S', 600.0)):
                    continue        # monitor_pending_orders owns this fill (partial-completion logic)
            log.warning(f"[Reconcile] {sym} exchange-only → adopting")
            open_pos_live[sym] = _lv_adopt(
                exchange, sym, e, _LV_ASSETS,
                state_hint=_state_snapshot.get(sym),
            )
            changed += 1
    if changed:
        log.info(f"[Reconcile] {changed} changes applied")
    return open_pos_live


reconcile_state_machine = _lv_reconcile_state_machine


def _lv_reconcile_positions(exchange, open_pos_live: Dict) -> Dict:
    return _lv_reconcile_state_machine(exchange, open_pos_live, None)


reconcile_positions = _lv_reconcile_positions       # old hard-coded-SL/TP adopter retired


# ── pending-order lifecycle (re-bound wrappers) ──────────────────
_lv_orig_sweep_pending_once = _sweep_pending_once
_lv_orig_promote_pending = _promote_pending_to_position
_lv_orig_monitor_pending = monitor_pending_orders
_lv_orig_place_pending_entry = place_pending_entry


def _lv_sweep_pending_once(exchange, sym):
    rec = _lv_orig_sweep_pending_once(exchange, sym)
    if rec is None:
        return rec
    try:
        filled = float(rec.get('filled') or 0.0)
        qty = float(rec.get('qty') or 0.0)
        st = str(rec.get('status'))
        # A GTX entry that is PARTIALLY filled while still resting = a real, UNPROTECTED position.
        # The backtest only knows "filled / not filled"; give the rest LIVE_PARTIAL_WAIT_S to complete,
        # then cancel the remainder and accept what we hold (promotion places SL/TP).
        if filled > 0.0 and st in ('open', 'new', 'partially_filled') and qty > 0 and filled < qty * 0.999:
            ts = rec.setdefault('_partial_seen_ts', time.time())
            if time.time() - float(ts) >= float(_lv_cfg('LIVE_PARTIAL_WAIT_S', 20.0)):
                log.warning(f"[Pending] {sym} partially filled {filled}/{qty} for "
                            f"{time.time() - float(ts):.0f}s — cancelling remainder, keeping the fill")
                try:
                    if rec.get('order_id'):
                        exchange.cancel_order(rec['order_id'], sym)
                except Exception:
                    pass
                rec = _lv_orig_sweep_pending_once(exchange, sym) or rec
                filled = float(rec.get('filled') or 0.0)
                st = str(rec.get('status'))
        # canceled/expired/rejected WITH fills = filled position (old code dropped it → orphan)
        if st in ('canceled', 'expired', 'rejected') and filled > 0.0:
            log.warning(f"[Pending] {sym} status={st} but filled={filled} → treating as CLOSED (promote)")
            rec['status'] = 'closed'
            st = 'closed'
        # partially-filled terminal order: always promote the held part (no "re-place remainder" while
        # an unprotected position exists)
        if st == 'closed' and qty > 0 and 0.0 < filled < qty * 0.98:
            rec['signal_ref'] = None
    except Exception as e:
        log.debug(f"[LV] sweep wrapper failed: {e}")
    return rec


_sweep_pending_once = _lv_sweep_pending_once


def _lv_place_pending_entry(*a, **kw):
    rec = _lv_orig_place_pending_entry(*a, **kw)
    if rec is not None:
        try:
            sig = kw.get('sig') if 'sig' in kw else a[4]
            rec['sig_ts'] = int(pd.Timestamp(sig.timestamp).value)
            rec['close_idx'] = int(sig.close_idx)
            rec['tunnel_entry_p'] = float(sig.price)
            rec['sig_price'] = float(sig.price)
            rec['sig_sl'] = float(sig.sl)
            rec['sig_tp1'] = float(sig.tp1)
            rec['sig_score'] = float(sig.score)
            rec['sig_atr'] = float(getattr(sig, 'atr', 0.0))
            rec['sig_adv'] = float(getattr(sig, 'adv_usd', 0.0))
            rec['sig_tri'] = float(getattr(sig, 'tri_val', 0.0))
            rec['sig_ref_px'] = float(getattr(sig, 'entry_ref_price', 0.0) or 0.0)
            rec['sig_base_dip'] = float(getattr(sig, 'entry_base_dip', 0.0) or 0.0)
            try:
                _mx = getattr(sig, 'mfal_x', None)
                rec['sig_mfal_x'] = (
                    _mx.tolist() if _mx is not None else None)
            except Exception:
                rec['sig_mfal_x'] = None
            rec['sig_mfal_p_act'] = float(getattr(sig, 'mfal_p_act', 0.0))
        except Exception as e:
            log.debug(f"[LV] pending extras failed: {e}")
    return rec


place_pending_entry = _lv_place_pending_entry


def _lv_refresh_pending_refs(assets) -> None:
    # ad_ref / signal_ref stored at placement time are frozen snapshots: indices drift as the live
    # tail rolls and "age in bars" never grows. Re-anchor them to the CURRENT AssetData by timestamp.
    from types import SimpleNamespace as _SNS
    for sym, rec in list(_PENDING_ORDERS.items()):
        ad = (assets or {}).get(sym)
        if ad is None:
            continue
        try:
            rec['ad_ref'] = ad
            ts = rec.get('sig_ts')
            if not ts:
                continue
            ts = int(ts)
            tidx = pd.DatetimeIndex(ad.timestamps)
            t_ts = pd.Timestamp(ts, tz='UTC')            # unit-safe (pandas>=3 DatetimeIndex is not always ns)
            if tidx.tz is None:
                t_ts = t_ts.tz_localize(None)
            ci = int(tidx.searchsorted(t_ts, side='right') - 1)
            if not (0 <= ci < len(ad.closes)) or tidx[ci] != t_ts:
                continue
            fi = ci - ad.feat_start
            rec['close_idx'] = ci
            rec['entry_fi'] = max(0, fi)
            sig = rec.get('signal_ref')
            if sig is None:
                sig = _SNS(
                    symbol=sym, action=rec.get('action'),
                    price=float(rec.get('sig_price') or rec.get('price') or 0.0),
                    sl=float(rec.get('sig_sl') or 0.0), tp1=float(rec.get('sig_tp1') or 0.0),
                    tp2=0.0, tp3=0.0, score=float(rec.get('sig_score') or rec.get('score_ref') or 0.0),
                    atr=float(rec.get('sig_atr') or 0.0), lam=0.0, adv_usd=float(rec.get('sig_adv') or 0.0),
                    tri_val=float(rec.get('sig_tri') or 0.0), dynamic_risk=float(rec.get('dyn_risk') or 0.01),
                    T_info_val=float(rec.get('T_info') or 0.0), dyn_sl_factor=0.1,
                    entry_ref_price=float(rec.get('sig_ref_px') or 0.0),
                    entry_base_dip=float(rec.get('sig_base_dip') or 0.0),
                    timestamp=pd.Timestamp(ts, tz='UTC'), close_idx=ci, feat_idx=max(0, fi),
                )
                rec['signal_ref'] = sig
            else:
                sig.close_idx = ci
                sig.feat_idx = max(0, fi)
        except Exception as e:
            log.debug(f"[LV] refresh pending {sym} failed: {e}")


def _lv_monitor_pending_orders(exchange, open_pos_live, loop_iter=0, assets=None):
    if assets:
        _lv_refresh_pending_refs(assets)
    before = set(open_pos_live.keys())
    _lv_orig_monitor_pending(exchange, open_pos_live, loop_iter, assets=assets)
    for sym in set(open_pos_live.keys()) - before:
        _lv_finalize_position(exchange, sym, open_pos_live[sym], (assets or {}).get(sym))
        open_pos_live[sym].pop('_missing_ts', None)


monitor_pending_orders = _lv_monitor_pending_orders


def _lv_promote_pending_to_position(exchange, sym, rec, open_pos_live) -> bool:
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
    return ok


_promote_pending_to_position = _lv_promote_pending_to_position


def _lv_pending_drop_stale(exchange, max_age_s: float = 600.0) -> int:
    # startup: drop only orders older than THEIR OWN timeout (+grace) and cancel them on the exchange.
    # (the old code dropped everything older than 1h without cancelling → orphan fills)
    now = time.time()
    removed = 0
    for sym, rec in list(_PENDING_ORDERS.items()):
        age = now - float(rec.get('placed_at', 0.0))
        limit = float(rec.get('timeout_s') or 0.0) + max_age_s
        if age <= limit:
            continue
        try:
            if rec.get('order_id'):
                exchange.cancel_order(rec['order_id'], sym)
        except Exception:
            pass
        try:
            _sweep_pending_once(exchange, sym)
        except Exception:
            pass
        r2 = _PENDING_ORDERS.get(sym)
        if r2 is not None and float(r2.get('filled') or 0.0) > 0.0:
            log.warning(f"[Pending] {sym} stale but has fills — kept for promotion")
            continue
        _PENDING_ORDERS.pop(sym, None)
        removed += 1
    return removed


def _lv_startup_order_cleanup(exchange, open_pos_live, symbols=None) -> None:
    # cancel entry orders nobody tracks, and protective orders of symbols with no position
    if not bool(_lv_cfg('LIVE_STARTUP_CANCEL_UNTRACKED', True)):
        return
    tracked = {str(r.get('order_id')) for r in _PENDING_ORDERS.values()}
    orders_all = []
    try:
        _rate_record(40.0)
        orders_all = exchange.fetch_open_orders() if not symbols else []
    except Exception as e:
        log.debug(f"[LV] startup fetch_open_orders(all) failed: {e}")
    if symbols:
        for sym in list(symbols):
            try:
                _rate_record(1.0)
                orders_all += exchange.fetch_open_orders(sym)
            except Exception:
                continue
    n_entry = n_prot = 0
    for o in orders_all or []:
        try:
            sym = str(o.get('symbol') or '')
            sym = sym.split(':')[0] if ':' in sym else sym
            is_prot = _is_protective_order(o)
            if is_prot and sym not in open_pos_live:
                exchange.cancel_order(o['id'], o.get('symbol') or sym)
                n_prot += 1
            elif (not is_prot) and str(o['id']) not in tracked and not o.get('reduceOnly'):
                exchange.cancel_order(o['id'], o.get('symbol') or sym)
                n_entry += 1
        except Exception:
            pass
    if n_entry or n_prot:
        log.warning(f"[Startup-Cleanup] cancelled {n_entry} untracked entry + {n_prot} orphan protective order(s)")


def _lv_exit_partial_remainder(exchange, sym, pos, result, rsn):
    # exit order filled only part of the position: keep the remainder tracked AND protected
    # (old code deleted the record + cancelled protective orders → naked position)
    filled = float(result.get('filled_qty') or 0.0)
    total = float(pos.get('qty') or 0.0)
    left = total - filled
    if total <= 0 or left <= 0:
        return False
    thr = max(_lv_min_amount(exchange, sym), total * 0.02)
    if left < thr:
        return False
    px = float(result.get('avg_price') or 0.0)
    pos['_partial_pnl'] = float(pos.get('_partial_pnl', 0.0)) + _lv_est_net(
        pos, px, filled, taker=_exit_is_taker(rsn))
    pos['qty'] = left
    pos['_partial_taken'] = True
    pos['_prot_last_sl'] = None
    log.warning(f"⚠️ [Exit] {sym} PARTIAL exit fill {filled}/{total} → remainder {left} stays "
                f"open and protected; retrying next cycle")
    return True


def _lv_exit_net(pos, exec_price, exit_reason) -> float:
    qty = float(pos.get('qty') or 0.0)
    return (_lv_est_net(pos, float(exec_price or 0.0), qty, taker=_exit_is_taker(exit_reason))
            + float(pos.get('_partial_pnl', 0.0)) - _lv_est_funding(pos))
def _lv_wallet_usdt(bal, fallback=0.0) -> float:
    # realized wallet balance (excludes unrealized PnL) ≙ backtest `capital` (realized equity)
    try:
        info = bal.get('info') or {}
        for a in info.get('assets') or []:
            if str(a.get('asset')) == 'USDT':
                v = float(a.get('walletBalance') or 0.0)
                if v > 0:
                    return v
        v = float(info.get('totalWalletBalance') or 0.0)
        if v > 0:
            return v
        v = float((bal.get('USDT') or {}).get('total') or 0.0)
        if v > 0:
            return v
    except Exception:
        pass
    return float(fallback)


def _lv_peak_path(mode) -> str:
    return f"live_peak_{mode}.json"


def _lv_load_peak(mode) -> float:
    try:
        with open(_lv_peak_path(mode)) as f:
            return float(json.load(f).get('peak') or 0.0)
    except Exception:
        return 0.0


def _lv_save_peak(mode, peak) -> None:
    _lv_save_state(_lv_peak_path(mode), {'peak': float(peak), 'ts': time.time()})


def _lv_exit_precheck(exchange, sym, pos) -> str:
    # before sending an exit order: ask the exchange whether the position still exists.
    # 'closed' only after TWO consecutive successful empty answers (1 s apart);
    # 'ok' syncs pos['qty']; 'error' → caller still attempts the (reduceOnly) exit.
    ex = _lv_fetch_positions(exchange, [sym])
    if ex is None:
        return 'error'
    if sym in ex:
        local = float(pos.get('qty') or 0.0)
        if local > 0 and abs(ex[sym]['qty'] - local) / local > 0.02:
            if (pos.get('_broker_partial') and not pos.get('_partial_taken')
                    and ex[sym]['qty'] < local):
                _lv_mark_partial_taken(pos, ex[sym]['qty'], 'precheck')
            else:
                log.info(f"[Exit-Cleanup] {sym} qty sync local={local:.6f} -> exch={ex[sym]['qty']:.6f}")
                pos['qty'] = ex[sym]['qty']
        return 'ok'
    time.sleep(float(_lv_cfg('LIVE_FLAT_RECHECK_S', 1.0)))
    ex2 = _lv_fetch_positions(exchange, [sym])
    if ex2 is None:
        return 'error'
    if sym in ex2:
        pos['qty'] = ex2[sym]['qty']
        return 'ok'
    return 'closed'


def _lv_clip_sl(sig, sym='?') -> None:
    # backtest clips SL (and TP, keeping R:R) to max_sl_frac BEFORE sizing; live did it after.
    try:
        frac = 0.015 * float(_lv_cfg('SL_WIDEN_MULT', 1.0))
        px = float(sig.price)
        d = abs(px - float(sig.sl))
        if px > 0 and d > px * frac:
            rr = abs(float(sig.tp1) - px) / max(d, 1e-12)
            nd = px * frac
            if sig.action == 'BUY':
                sig.sl, sig.tp1 = px - nd, px + nd * rr
            else:
                sig.sl, sig.tp1 = px + nd, px - nd * rr
            log.info(f"[SL-Clip-Live] {sym} SL clipped {d:.6f} -> {nd:.6f} (before sizing)")
    except Exception as e:
        log.debug(f"[LV] clip failed: {e}")


def _lv_kill_flatten_all(exchange) -> None:
    # kill switch: flatten EVERYTHING the exchange reports (not only what local state knows)
    ex = _lv_fetch_positions(exchange, None) or {}
    for sym, e in ex.items():
        try:
            side = 'sell' if e['side'] == 'BUY' else 'buy'
            exchange.create_order(sym, 'market', side, e['qty'], None, params={'reduceOnly': True})
            log.critical(f"[KillSwitch] exchange-side flatten {sym} qty={e['qty']}")
        except Exception as err:
            log.error(f"[KillSwitch] exchange-side flatten {sym} failed: {err}")
    for sym in list(ex.keys()):
        try:
            _cancel_all_protective_orders(exchange, sym)
        except Exception:
            pass
def _lv_upgrade_adopted(exchange, sym, pos, ad) -> None:
    # a position adopted at startup (before market data existed) got the 1.5% fallback geometry.
    # Once AssetData is available, re-derive SL/TP from the physics (same as backtest) — once,
    # and only while the SL has not been moved by breakeven.
    if pos.get('adopt_geometry') != 'fallback' or ad is None or pos.get('_be_done'):
        return
    try:
        entry = float(pos['entry'])
        ci = len(ad.closes) - 2
        fi = max(0, min(ci - ad.feat_start, len(ad.E_therm) - 1))
        sd = float(compute_geodesic_stop(entry, ad, fi, CFG))
        if not np.isfinite(sd) or sd <= 0:
            return
        frac = 0.015 * float(_lv_cfg('SL_WIDEN_MULT', 1.0))
        sd = min(sd, entry * frac)
        td = sd * float(_lv_cfg('TP_MULT', 1.5))
        if pos['action'] == 'BUY':
            pos['sl'], pos['tp1'] = entry - sd, entry + td
        else:
            pos['sl'], pos['tp1'] = entry + sd, entry - td
        pos['sl_dist_initial'] = float(sd)
        pos['adopt_geometry'] = 'physics'
        pos['_prot_last_sl'] = None
        log.info(f"[Reconcile] {sym} adopted geometry upgraded fallback -> physics sl={pos['sl']:.6f} tp={pos['tp1']:.6f}")
    except Exception as e:
        log.debug(f"[LV] upgrade adopted {sym} failed: {e}")
# [/LIVE-PARITY v1]



# ═══════════════════════════════════════════════════════════════
# [LIVE REVERSAL] [REV-FIX v1] Touch-and-Bounce on sub-bars (non-blocking)
#   WAITING_TOUCH -> WAITING_BOUNCE -> READY_TO_FILL -> FILLING
#                                                    -> FILLED | EXPIRED
#   * no blocking loops (one REST step per watcher per cycle)
#   * parity with _check_reversal_fill_subbars (touch window, bounce
#     window, scan origin = first sub-bar of the bar AFTER the signal)
#   * once-per-signal ledger, fill-time slot gate, stale-confirm guard
#   * clientOrderId idempotency + crash-safe resume of FILLING watchers
# ═══════════════════════════════════════════════════════════════
import time as _t_rev
import hashlib as _hl_rev
from decimal import Decimal as _Dec_rev, ROUND_FLOOR as _RF_rev, ROUND_CEILING as _RC_rev


_REVERSAL_WATCHERS: Dict[str, Dict] = {}
_REVERSAL_WATCHERS_PATH: str = ""
_REV_LEDGER: Dict[str, float] = {}
_REV_LEDGER_PATH: str = ""
_REV_STATE_FILE: str = ""
_REV_BACKOFF_UNTIL: float = 0.0
_REV_BACKOFF_STEP: float = 0.0
_REV_MAX_PER_CYCLE: int = 3
_REV_TERMINAL = ("closed", "canceled", "cancelled", "expired", "rejected")


def _revc(name: str, default):
    return getattr(CFG, name, default)


def _sub_tf_seconds(sub_tf: str) -> int:
    try:
        import ccxt as _cc
        return int(_cc.binance().parse_timeframe(sub_tf))
    except Exception:
        return {"1m": 60, "5m": 300, "15m": 900,
                "30m": 1800, "1h": 3600, "4h": 14400}.get(sub_tf, 900)


def _rev_sub_info():
    sub_tf = _get_subbars_tf(CFG.timeframe) or "15m"
    return sub_tf, int(_sub_tf_seconds(sub_tf))


def _rev_main_sec() -> int:
    _s = int(getattr(CFG, "TF_SECONDS", 0) or 0)
    return _s if _s > 0 else int(_sub_tf_seconds(CFG.timeframe))


# ───────────────────────── persistence ─────────────────────────
def _rev_atomic_dump(path: str, obj) -> None:
    _json_write_if_changed(path, obj, indent=1)   # [REV-FIX v2]


def load_reversal_watchers(mode: str) -> Dict[str, Dict]:
    global _REVERSAL_WATCHERS, _REVERSAL_WATCHERS_PATH
    global _REV_LEDGER, _REV_LEDGER_PATH, _REV_STATE_FILE
    _REVERSAL_WATCHERS_PATH = f"reversal_watchers_{mode}.json"
    _REV_LEDGER_PATH = f"reversal_ledger_{mode}.json"
    _REV_STATE_FILE = f"live_state_{mode}.json"
    _REVERSAL_WATCHERS = {}
    _REV_LEDGER = {}
    if os.path.exists(_REVERSAL_WATCHERS_PATH):
        try:
            with open(_REVERSAL_WATCHERS_PATH) as f:
                raw = json.load(f)
            for _sym, _w in raw.items():
                _w.pop("signal_ref", None)
            _REVERSAL_WATCHERS = raw
            log.info(f"[LiveRev] Restored {len(_REVERSAL_WATCHERS)} watchers")
        except Exception as e:
            log.warning(f"[LiveRev] load failed: {e}")
            _REVERSAL_WATCHERS = {}
    if os.path.exists(_REV_LEDGER_PATH):
        try:
            with open(_REV_LEDGER_PATH) as f:
                _REV_LEDGER = {str(k): float(v)
                               for k, v in json.load(f).items()}
        except Exception as e:
            log.warning(f"[LiveRev] ledger load failed: {e}")
            _REV_LEDGER = {}
    _rev_ledger_purge()
    return _REVERSAL_WATCHERS


def save_reversal_watchers() -> None:
    if not _REVERSAL_WATCHERS_PATH:
        return
    try:
        ser = {}
        for sym, w in _REVERSAL_WATCHERS.items():
            ser[sym] = {k: v for k, v in w.items() if k != "signal_ref"}
        _rev_atomic_dump(_REVERSAL_WATCHERS_PATH, ser)
    except Exception as e:
        log.warning(f"[LiveRev] save failed: {e}")


def _rev_ledger_purge() -> None:
    ttl = float(_revc("REV_LEDGER_TTL_S", 172800.0))
    now = _t_rev.time()
    for k in [k for k, v in _REV_LEDGER.items() if now - v > ttl]:
        _REV_LEDGER.pop(k, None)


def _rev_ledger_save() -> None:
    if not _REV_LEDGER_PATH:
        return
    try:
        _rev_atomic_dump(_REV_LEDGER_PATH, _REV_LEDGER)
    except Exception as e:
        log.warning(f"[LiveRev] ledger save failed: {e}")


# ───────────────────── exchange helpers (rate-aware) ─────────────────────
def _rev_api(fn, *args, weight: float = 1.0, **kwargs):
    """REST wrapper: records weight, arms exponential back-off on 429/418."""
    global _REV_BACKOFF_UNTIL, _REV_BACKOFF_STEP
    try:
        _rate_record(float(weight))
    except Exception:
        pass
    try:
        out = fn(*args, **kwargs)
        _REV_BACKOFF_STEP = 0.0
        return out
    except Exception as e:
        s = str(e)
        n = type(e).__name__
        if ("429" in s or "418" in s or "RateLimit" in n
                or "DDoS" in n or "Too many requests" in s):
            step = min(120.0, max(2.0, _REV_BACKOFF_STEP * 2.0))
            if "418" in s:
                step = max(step, 60.0)
            _REV_BACKOFF_STEP = step
            _REV_BACKOFF_UNTIL = _t_rev.time() + step
            log.warning(f"[LiveRev] rate-limit ({n}) — back-off {step:.0f}s")
        raise


def _rev_is_not_found(e: Exception) -> bool:
    s = str(e)
    return (type(e).__name__ == "OrderNotFound" or "-2013" in s
            or "Unknown order" in s or "Order does not exist" in s)


def _rev_tick(exchange, sym: str):
    try:
        import ccxt as _cc
        p = (exchange.market(sym).get("precision") or {}).get("price")
        if p is None:
            return None
        p = float(p)
        mode = getattr(exchange, "precisionMode", None)
        if mode == getattr(_cc, "TICK_SIZE", 4):
            return p if p > 0 else None
        if mode == getattr(_cc, "DECIMAL_PLACES", 2):
            return 10.0 ** (-int(p))
    except Exception:
        pass
    return None


def _rev_snap_price(exchange, sym: str, px: float, side: str) -> float:
    """Directional tick snap: BUY floors, SELL ceils (never crosses book)."""
    tick = _rev_tick(exchange, sym)
    if tick and tick > 0:
        d = _Dec_rev(str(px))
        t = _Dec_rev(str(tick))
        mode = _RF_rev if side == "buy" else _RC_rev
        return float((d / t).to_integral_value(rounding=mode) * t)
    try:
        return float(exchange.price_to_precision(sym, px))
    except Exception:
        return float(px)


def _snap_qty(exchange, sym: str, qty: float) -> float:
    """[REV-FIX] was referenced but never defined (NameError)."""
    q = float(qty)
    try:
        q = float(exchange.amount_to_precision(sym, q))
    except Exception:
        pass
    try:
        mn = _lv_min_amount(exchange, sym)
        if mn and q < mn:
            return 0.0
    except Exception:
        pass
    return q


def _rev_cid(sym: str, sig_epoch: float, attempt: int) -> str:
    h = _hl_rev.md5(sym.encode()).hexdigest()[:8]
    return f"rev{int(sig_epoch)}x{h}x{int(attempt)}"[:36]


def _rev_exch_position(exchange, sym: str):
    """-> dict {'qty','entry','side'} | {} (flat) | None (API failure)."""
    res = _lv_fetch_positions(exchange, [sym])
    if res is None:
        return None
    return res.get(sym.split(":")[0]) or {}


def _rev_find_order(exchange, sym: str, cid: str, order_id=None):
    """Order dict | None (does not exist). Raises on transient API errors."""
    if order_id:
        try:
            return _rev_api(exchange.fetch_order, order_id, sym)
        except Exception as e:
            if not _rev_is_not_found(e):
                raise
    try:
        for o in _rev_api(exchange.fetch_open_orders, sym) or []:
            oc = str(o.get("clientOrderId")
                     or (o.get("info") or {}).get("clientOrderId") or "")
            if oc == cid:
                return o
    except Exception as e:
        if not _rev_is_not_found(e):
            raise
    try:
        return _rev_api(exchange.fetch_order, None, sym,
                        params={"origClientOrderId": cid})
    except Exception as e:
        if _rev_is_not_found(e):
            return None
        raise


def _rev_cur_from_order(w: Dict, o: Dict) -> None:
    f = float(o.get("filled") or 0.0)
    a = o.get("average")
    try:
        a = float(a) if a else 0.0
    except Exception:
        a = 0.0
    if a <= 0:
        a = float(o.get("price") or w.get("order_px") or w.get("target") or 0.0)
    w["cur_filled"] = f
    w["cur_avg"] = a


def _rev_bank(w: Dict) -> None:
    f = float(w.get("cur_filled") or 0.0)
    a = float(w.get("cur_avg") or 0.0)
    if f > 0 and a > 0:
        w["banked_qty"] = float(w.get("banked_qty", 0.0)) + f
        w["banked_cost"] = float(w.get("banked_cost", 0.0)) + f * a
    w["cur_filled"] = 0.0
    w["cur_avg"] = 0.0


def _rev_clear_order(w: Dict) -> None:
    w["cid"] = None
    w["order_id"] = None
    w["cid_sent"] = False
    w["order_px"] = 0.0
    w["cancel_req"] = False


def _rev_cancel_and_confirm(exchange, sym: str, w: Dict) -> bool:
    """Cancel the live entry order; True only once it is TERMINAL."""
    try:
        if w.get("order_id"):
            _rev_api(exchange.cancel_order, w["order_id"], sym)
        else:
            _rev_api(exchange.cancel_order, None, sym,
                     params={"origClientOrderId": w["cid"]})
    except Exception as e:
        if not _rev_is_not_found(e):
            log.debug(f"[LiveRev] {sym} cancel error: {e}")
    try:
        o = _rev_find_order(exchange, sym, w["cid"], w.get("order_id"))
    except Exception as e:
        log.debug(f"[LiveRev] {sym} cancel verify error: {e}")
        return False
    if o is None:
        _rev_bank(w)
        _rev_clear_order(w)
        return True
    _rev_cur_from_order(w, o)
    if str(o.get("status") or "open") in _REV_TERMINAL:
        _rev_bank(w)
        _rev_clear_order(w)
        return True
    return False


def _rev_best_px(exchange, sym: str, action: str):
    ob = _rev_api(exchange.fetch_order_book, sym, 5, weight=2.0)
    bids = ob.get("bids") or []
    asks = ob.get("asks") or []
    if action == "BUY":
        if not bids:
            return None
        return _rev_snap_price(exchange, sym, float(bids[0][0]), "buy")
    if not asks:
        return None
    return _rev_snap_price(exchange, sym, float(asks[0][0]), "sell")


def _rev_beyond_chase(action: str, px: float, ref_px: float,
                      chase: float) -> bool:
    return (px > ref_px + chase) if action == "BUY" else (px < ref_px - chase)


def _rev_expire(w: Dict, reason: str) -> None:
    if w.get("status") not in ("EXPIRED", "FILLED"):
        w["status"] = "EXPIRED"
        w["reason"] = str(reason)
        log.info(f"[LiveRev] {w.get('sym')} EXPIRED ({reason})")


# ───────────────────────── bounce rule ─────────────────────────
def _bar_confirms_bounce(w: Dict, close: float) -> bool:
    action = w["action"]
    target = float(w["target"])
    mode = str(CFG.REVERSAL_CONFIRM_MODE)

    if mode == "close_back":
        return (action == "BUY" and close > target) or \
               (action == "SELL" and close < target)

    if mode == "sigma_bounce":
        kappa = float(CFG.REVERSAL_CONFIRM_KAPPA)
        sigma = float(w.get("sigma_bar", 0.01))
        thr = kappa * sigma * target
        if action == "BUY":
            return (close - target) > thr
        return (target - close) > thr

    if mode == "bar_color":
        # prev_close is maintained by the scanner for EVERY sub-bar
        prev = w.get("prev_close")
        if prev is None:
            return False
        return (action == "BUY" and close > float(prev)) or \
               (action == "SELL" and close < float(prev))

    if mode == "two_bar":
        ok = (close > target) if action == "BUY" else (close < target)
        w["two_bar_count"] = (int(w.get("two_bar_count", 0)) + 1) if ok else 0
        return w["two_bar_count"] >= 2

    return False


# ───────────────────────── registration ─────────────────────────
def _register_reversal_watcher(exchange, sym: str, side: str,
                                qty: float, sig, leverage: int,
                                ad=None, cap_ref=None) -> bool:
    if sym in _REVERSAL_WATCHERS:
        return False
    if sym in _PENDING_ORDERS:
        return False
    if len(_REVERSAL_WATCHERS) >= int(_revc("REV_WATCHER_CAP", 50)):
        return False

    ts = pd.Timestamp(sig.timestamp)
    if ts.tz is None:
        ts = ts.tz_localize("UTC")
    sig_epoch = float(ts.timestamp())            # bar OPEN time
    key = f"{sym}|{int(sig_epoch)}|{sig.action}"
    if key in _REV_LEDGER:
        return False                             # once per signal

    sub_tf, sub_sec = _rev_sub_info()
    main_sec = _rev_main_sec()
    tw = int(getattr(CFG, "REVERSAL_TOUCH_SUBBARS", 20))
    bw = int(getattr(CFG, "REVERSAL_BOUNCE_SUBBARS", 4))
    lat = int(_revc("REV_ENTRY_LATENCY_SUBBARS", 0))
    start_ts = sig_epoch + main_sec              # first sub-bar of bar N+1
    expire_ts = start_ts + (tw + bw + lat + 2) * sub_sec

    _REV_LEDGER[key] = _t_rev.time()
    _rev_ledger_save()
    if _t_rev.time() >= expire_ts:
        log.debug(f"[LiveRev] {sym} signal already outside window — skip")
        return False

    sigma_bar = 0.01
    friction_v, accel_v, gauge_v = 0.2, 0.05, 0.1
    if ad is not None:
        try:
            fi = int(sig.feat_idx)
            if 0 <= fi < len(ad.E_therm):
                _s = float(ad.E_therm[fi])
                if np.isfinite(_s) and _s > 1e-9:
                    sigma_bar = _s
            if 0 <= fi < len(ad.friction):
                friction_v = float(ad.friction[fi])
            if 0 <= fi < len(ad.geodesic_accel):
                accel_v = float(ad.geodesic_accel[fi])
            if 0 <= fi < len(ad.gauge_force):
                gauge_v = float(ad.gauge_force[fi])
        except Exception:
            pass

    try:
        _mmr = float(_get_mmr_for_symbol(exchange, sym))
    except Exception:
        _mmr = float(getattr(CFG, "LIQ_FALLBACK_MMR", 0.02))

    try:
        _bt_target = float(_backtest_entry_target(sig, ad))
    except Exception:
        _bt_target = float(sig.price)

    # ════════════════════════════════════════════════════════════════
    # [IMMEDIATE TOUCH BYPASS] فكرة المستخدم العبقرية
    # إذا كان السعر الحالي قد تجاوز الهدف بالفعل، انتقل فوراً لانتظار الارتداد
    # ════════════════════════════════════════════════════════════════
    _orig_sig_close = (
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

    w = {
        "sym": sym,
        "side": side,
        "side_ccxt": "buy" if sig.action == "BUY" else "sell",
        "action": sig.action,
        "target": _bt_target,
        "qty": float(qty),
        "cap_ref": (float(cap_ref) if cap_ref else None),
        "leverage": int(leverage),
        "mmr": _mmr,
        "dyn_risk": float(sig.dynamic_risk),
        "T_info": float(sig.T_info_val),
        "score": float(getattr(sig, "score", 0.0) or 0.0),
        "sigma_bar": float(sigma_bar),
        "friction": float(friction_v),
        "accel": float(accel_v),
        "gauge_force": float(gauge_v),
        "close_idx": int(sig.close_idx),
        "sig_epoch": sig_epoch,
        "start_ts": start_ts,
        "expire_ts": expire_ts,
        "created_at": _t_rev.time(),
        "status": initial_status,
        "touch_k": initial_touch_k,
        "last_scan_ts": start_ts - 1.0,
        "next_fetch_ts": start_ts + sub_sec + 2.0,
        "sig_ts": str(sig.timestamp),
        "sig_price": float(sig.price),
        "orig_sig_close": float(_orig_sig_close),
        "sig_sl": float(sig.sl),
        "sig_tp1": float(sig.tp1),
        "orig_sl_dist": float(abs(sig.price - sig.sl)),
        "orig_tp_dist": float(abs(sig.tp1 - sig.price)),
        "two_bar_count": 0,
        "prev_close": None,
        "banked_qty": 0.0, "banked_cost": 0.0,
        "cur_filled": 0.0, "cur_avg": 0.0,
        "attempt": 0, "rejects": 0, "err": 0,
        "cid": None, "order_id": None, "cid_sent": False,
        "order_px": 0.0, "cancel_req": False,
    }
    _REVERSAL_WATCHERS[sym] = w
    log.info(f"[LiveRev] {sig.action} {sym} registered — "
             f"target={_bt_target:.6f} (curr={current_px:.6f}) "
             f"status={initial_status} "
             f"sl={sig.sl:.6f} tp={sig.tp1:.6f}")
    return True


# ───────────────────────── scanning ─────────────────────────
def _rev_scan(exchange, sym: str, w: Dict, sub_tf: str, sub_sec: int,
              now: float) -> None:
    tw = int(getattr(CFG, "REVERSAL_TOUCH_SUBBARS", 20))
    bw = int(getattr(CFG, "REVERSAL_BOUNCE_SUBBARS", 4))
    start_ts = float(w["start_ts"])
    last = float(w["last_scan_ts"])
    need = int((now - last) / sub_sec) + 3
    limit = int(min(max(need, 5), 300))
    raw = _rev_api(exchange.fetch_ohlcv, sym, sub_tf,
                   int((last + 1.0) * 1000), limit,
                   weight=(1.0 if limit < 100 else 2.0))
    bars = {}
    for r in raw or []:
        ts = float(r[0]) / 1000.0
        if ts <= last or ts + sub_sec > now - 1.0:
            continue                       # already seen / still forming
        bars[ts] = (float(r[2]), float(r[3]), float(r[4]))   # H, L, C
    action = w["action"]
    target = float(w["target"])
    for ts in sorted(bars):
        h, l, c = bars[ts]
        k = int(round((ts - start_ts) / sub_sec))
        if k < 0:
            w["last_scan_ts"] = ts
            continue
        st = w["status"]
        if st == "WAITING_TOUCH":
            if k >= tw:
                _rev_expire(w, "touch_window")
                w["last_scan_ts"] = ts
                break
            if np.isfinite(h) and np.isfinite(l):
                if ((action == "BUY" and l <= target)
                        or (action == "SELL" and h >= target)):
                    w["status"] = "WAITING_BOUNCE"
                    w["touch_k"] = k
                    log.info(f"[LiveRev] {sym} TOUCH k={k} "
                             f"@ {pd.Timestamp(ts, unit='s', tz='UTC')}")
        # ── BOUNCE & FAST-FAIL ──
        elif st == "WAITING_BOUNCE":
            # 1. صمام الأمان السعري (Fast-Fail) - فكرتك العبقرية
            # إذا ابتعد السعر عن الهدف في الاتجاه المعاكس بمقدار 1σ، لا تنتظر الزمن!
            sigma_bar = float(w.get("sigma_bar", 0.01))
            target_px = float(w["target"])
            escape_dist = sigma_bar * target_px * float(getattr(CFG, 'REV_ABORT_KAPPA', 1.0))  # [REV-FIX v4]
            
            is_broken = ((action == "BUY" and c < target_px - escape_dist) or
                         (action == "SELL" and c > target_px + escape_dist))
            
#            if is_broken:
#                _rev_expire(w, "price_break_1sigma")
#                w["last_scan_ts"] = ts
#                break
            
            # 2. مؤقت الزمن (Backstop)
            if k > int(w["touch_k"]) + bw:
                _rev_expire(w, "bounce_timeout")
                w["last_scan_ts"] = ts
                break
                
            # 3. التأكيد (Bounce Confirm) + بوابة السعر الأفضل
            if np.isfinite(c) and _bar_confirms_bounce(w, c):
                _p_orig = float(w.get("orig_sig_close") or 0.0)
                _buf_bp = float(getattr(CFG, "REV_BETTER_PRICE_BUFFER_BPS", 5.0)) * 1e-4
                _better_ok = True
                if getattr(CFG, "REV_REQUIRE_BETTER_PRICE", True) and _p_orig > 0:
                    _better_ok = ((action == "BUY" and c <= _p_orig * (1.0 - _buf_bp))
                                  or (action == "SELL" and c >= _p_orig * (1.0 + _buf_bp)))
                if not _better_ok:
                    log.info(f"[LiveRev] {sym} bounce @ {c:.6f} NOT better than "
                             f"orig={_p_orig:.6f} — waiting")
                    w["prev_close"] = c
                    w["last_scan_ts"] = ts
                    continue
                w["status"] = "READY_TO_FILL"
                w["confirm_k"] = k
                w["ref_px"] = float(c)
                w["confirm_close_ts"] = ts + sub_sec
                w["prev_close"] = c
                w["last_scan_ts"] = ts
                # ══ [SUB-BAR ENTRY] حفظ سعر إغلاق شمعة التأكيد ══
                w["confirm_close_px"] = float(c)
                w["confirm_bar_close_ts"] = float(ts + sub_sec)
                log.info(f"[LiveRev] {sym} BOUNCE confirmed k={k} close={c:.6f}")
                break
        w["prev_close"] = c
        w["last_scan_ts"] = ts
    if w["status"] in ("WAITING_TOUCH", "WAITING_BOUNCE"):
        nb_open = (int(float(w["last_scan_ts"]) // sub_sec) + 1) * sub_sec
        w["next_fetch_ts"] = nb_open + sub_sec + 2.0


# ───────────────────────── fill gate ─────────────────────────
def _rev_handle_ready(exchange, sym: str, w: Dict, open_pos_live: Dict,
                      now: float, sub_sec: int, cap_now, corr_cache) -> None:
    if getattr(CFG, "REV_ROE_ENABLED", False):            # [REV-FIX v4] before the stale/slot gates:
        if _rev_roe_on_ready(exchange, sym, w, open_pos_live, None, now) == "handled":
            return                                         # a provisional position must never be dropped as stale
    max_age = float(_revc("REV_MAX_CONFIRM_AGE_SUBBARS", 2)) * sub_sec
    if now - float(w.get("confirm_close_ts", 0.0)) > max_age:
        _rev_expire(w, "stale_confirm")
        return
    if sym in open_pos_live and not w.get("qp_pos"):     # [REV-FIX v3] QP-owned position is ours
        _rev_expire(w, "pos_open")
        return
    n_infl = _rev_inflight_other(sym, open_pos_live)
    if (len(open_pos_live) - (1 if w.get("qp_pos") else 0) + n_infl
            >= int(CFG.MAX_CONCURRENT_ASSETS)):
        _rev_expire(w, "slots_full")
        return
    if corr_cache is not None and open_pos_live:
        try:
            thr = CFG.CORRELATION_THRESHOLD * (
                (0.85 ** len(open_pos_live))
                if getattr(CFG, "LIVE_ADAPTIVE_CORR", False) else 1.0)
            if any(abs(corr_cache.get((sym, s), 0.0)) > thr
                   for s in open_pos_live):
                _rev_expire(w, "corr_guard")
                return
        except Exception:
            pass
    qty = float(w["qty"])
    if (_revc("REV_RESIZE_AT_FILL", True) and cap_now
            and w.get("cap_ref")):
        ratio = float(np.clip(float(cap_now) / float(w["cap_ref"]),
                              0.25, 1.25))
        qty *= ratio
    w["qty_eff"] = qty
    w["status"] = "FILLING"
    w["fill_started"] = now
    w["fill_deadline"] = now + float(_revc("REV_FILL_MAX_WAIT_S", 90.0))
    w["last_reprice"] = 0.0
    # ══ [SUB-BAR ENTRY] اختيار نمط التنفيذ ══
    _subbar_mode = bool(getattr(CFG, 'REV_SUBBAR_ENTRY_ENABLED', True))
    _confirm_px = w.get("confirm_close_px")
    if _subbar_mode and _confirm_px:
        w["entry_mode"] = "subbar_close"
        w["target_entry_px"] = float(_confirm_px)
        log.info(f"[LiveRev] {sym} FILLING qty={qty:.6f} "
                 f"entry_mode=subbar_close target={_confirm_px:.6f}")
    else:
        w["entry_mode"] = "marketable"
        log.info(f"[LiveRev] {sym} FILLING qty={qty:.6f} "
                 f"entry_mode=marketable ref={w['ref_px']:.6f}")


# ───────────────────────── fill engine (non-blocking) ─────────────────────────
def _rev_advance_filling(exchange, sym: str, w: Dict, open_pos_live: Dict,
                         assets, now: float) -> None:
    action = w["action"]
    side = w["side_ccxt"]
    qty_target = float(w.get("qty_eff") or w["qty"])
    ref_px = float(w.get("ref_px") or w["target"])
    sigma = float(w.get("sigma_bar", 0.01))
    chase = float(_revc("REV_MAX_CHASE_KAPPA", 0.15)) * sigma * ref_px

    if not w.get("setup_done"):
        try:
            ensure_symbol_setup(exchange, sym, int(w["leverage"]),
                                margin_mode="isolated")
            w["setup_done"] = True
        except Exception as e:
            w["setup_fail"] = int(w.get("setup_fail", 0)) + 1
            log.warning(f"[LiveRev] setup {sym}: {e}")
            if w["setup_fail"] >= 3:
                _rev_expire(w, "setup_failed")
            return

    if getattr(CFG, "REV_LADDER_ENABLED", False):        # [REV-FIX v3]
        return _rev_ladder_advance(exchange, sym, w, open_pos_live, assets, now)

    # ── 1) an entry order may exist (possibly after a restart) ──
    if w.get("cid"):
        try:
            o = _rev_find_order(exchange, sym, w["cid"], w.get("order_id"))
        except Exception as e:
            log.debug(f"[LiveRev] {sym} order lookup failed: {e}")
            return                      # unsure -> never place a new one
        if o is None:
            _rev_clear_order(w)         # create never reached the exchange
        else:
            w["order_id"] = str(o.get("id") or w.get("order_id") or "")
            _rev_cur_from_order(w, o)
            if str(o.get("status") or "open") in _REV_TERMINAL:
                _rev_bank(w)
                _rev_clear_order(w)
            else:
                if now >= float(w["fill_deadline"]) or w.get("cancel_req"):
                    if not _rev_cancel_and_confirm(exchange, sym, w):
                        return
                elif now - float(w.get("last_reprice", 0.0)) >= float(
                        _revc("REV_REPRICE_S", 5.0)):
                    w["last_reprice"] = now
                    try:
                        px = _rev_best_px(exchange, sym, action)
                    except Exception as e:
                        log.debug(f"[LiveRev] {sym} book error: {e}")
                        return
                    if px is None:
                        return
                    if _rev_beyond_chase(action, px, ref_px, chase):
                        w["stop_reason"] = "chase_cap"
                        if not _rev_cancel_and_confirm(exchange, sym, w):
                            w["cancel_req"] = True
                            return
                    elif abs(_rev_marketable_px(exchange, sym, w, action, side, px, ref_px)
                             - float(w.get("order_px", 0.0))) > 0.0:   # [REV-FIX v3]
                        if not _rev_cancel_and_confirm(exchange, sym, w):
                            w["cancel_req"] = True
                            return
                    else:
                        return
                else:
                    return
    if w.get("cid"):
        return                          # cancel not yet confirmed

    # ── 2) decide: finish or (re)place ──
    banked = float(w.get("banked_qty", 0.0))
    remaining = qty_target - banked
    min_notional = float(getattr(CFG, "MIN_NOTIONAL", 5.0))
    stop = w.get("stop_reason")
    if (stop or now >= float(w["fill_deadline"])
            or remaining * ref_px < min_notional
            or int(w.get("rejects", 0)) >= int(_revc("REV_MAX_REJECTS", 30))):
        _rev_finish(exchange, sym, w, open_pos_live, assets,
                    stop or ("filled" if remaining * ref_px < min_notional
                             else "fill_timeout"))
        return
    try:
        px = _rev_best_px(exchange, sym, action)
    except Exception as e:
        log.debug(f"[LiveRev] {sym} book error: {e}")
        return
    if px is None:
        return
    if _rev_beyond_chase(action, px, ref_px, chase):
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
                return
    q = _snap_qty(exchange, sym, remaining)
    if q <= 0:
        _rev_finish(exchange, sym, w, open_pos_live, assets, "qty_below_min")
        return
    if not _rate_can_place():
        return
        
    w["attempt"] = int(w.get("attempt", 0)) + 1
    cid = _rev_cid(sym, float(w["sig_epoch"]), int(w["attempt"]))
    w["cid"] = cid
    w["cid_sent"] = True
    
    # ════════════════════════════════════════════════════════════════
    # [SUB-BAR ENTRY] مسار الدخول عند إغلاق شمعة التأكيد
    # ════════════════════════════════════════════════════════════════
    _entry_mode = w.get("entry_mode", "marketable")
    if _entry_mode == "subbar_close" and w.get("target_entry_px"):
        _subbar_px = float(w["target_entry_px"])
        _pen_bps = float(getattr(CFG, 'REV_SUBBAR_ENTRY_PEN_BPS', 2.0))
        _pen_frac = _pen_bps * 1e-4
        _marketable_override = bool(getattr(CFG, 'REV_SUBBAR_ENTRY_MARKETABLE', False))
        _max_drift = float(getattr(CFG, 'REV_SUBBAR_ENTRY_MAX_DRIFT_BPS', 15.0))
        
        # drift = |best_px - subbar_close| / subbar_close
        _drift_bps = abs(px - _subbar_px) / max(_subbar_px, 1e-12) * 1e4
        
        if _drift_bps > _max_drift:
            log.info(f"[LiveRev-SubBar] {sym} drifted "
                     f"{_drift_bps:.1f}bps > {_max_drift:.1f}bps "
                     f"-> falling back to marketable")
            w["entry_mode"] = "marketable"
        else:
            # سعر الأمر: subbar_close ± pen
            if action == "BUY":
                entry_px = _subbar_px * (1.0 + _pen_frac)
            else:
                entry_px = _subbar_px * (1.0 - _pen_frac)
            entry_px = _rev_snap_price(exchange, sym, entry_px, side)
            
            if _marketable_override:
                # Limit crosses the spread (taker)
                _ord_params = {"clientOrderId": cid}
                _ord_desc = "Marketable-SubBar"
            else:
                # Post-Only GTX (maker)
                _ord_params = {"clientOrderId": cid, "timeInForce": "GTX"}
                _ord_desc = "PostOnly-SubBar"
            
            w["order_px"] = entry_px
            w["last_reprice"] = now
            save_reversal_watchers()
            
            try:
                o = _rev_api(exchange.create_order, sym, "limit",
                             side, q, entry_px, params=_ord_params)
                w["order_id"] = str(o.get("id") or "")
                w["cid_sent"] = False
                log.info(f"[LiveRev-SubBar] {sym} {_ord_desc} {side} {q} "
                         f"@ {entry_px:.6f} "
                         f"(subbar_close={_subbar_px:.6f}, "
                         f"drift={_drift_bps:.1f}bps, "
                         f"best_px={px:.6f})")
                return
            except Exception as e:
                msg = str(e)
                if ("-5022" in msg or "Post Only" in msg
                        or "post only" in msg
                        or "immediately match" in msg):
                    log.info(f"[LiveRev-SubBar] {sym} GTX rejected "
                             f"(price moved) -> retry marketable: {msg[:100]}")
                    w["entry_mode"] = "marketable"
                    _rev_clear_order(w)
                    save_reversal_watchers()
                    return
                elif any(c in msg for c in ("-2019", "-4164", "-1111", "-4003",
                                            "-2027", "-4028")):
                    _rev_clear_order(w)
                    log.warning(f"[LiveRev-SubBar] {sym} order refused: {msg[:160]}")
                    _rev_finish(exchange, sym, w, open_pos_live, assets,
                                "order_refused")
                    save_reversal_watchers()
                    return
                else:
                    log.warning(f"[LiveRev-SubBar] {sym} ambiguous: {msg[:160]}")
                    save_reversal_watchers()
                    return
    
    # ════════════════════════════════════════════════════════════════
    # [SMART EXECUTION v2] Marketable Limit (الأصلي — fallback)
    # ════════════════════════════════════════════════════════════════
    orig_sl_dist = float(w.get("orig_sl_dist", ref_px * 0.015))
    max_slip_allowed = orig_sl_dist * 0.15 
    
    if action == "BUY":
        marketable_px = px + max_slip_allowed
    else:
        marketable_px = px - max_slip_allowed
        
    marketable_px = _rev_snap_price(exchange, sym, marketable_px, side)
    
    w["order_px"] = marketable_px
    w["last_reprice"] = now
    save_reversal_watchers()
    
    try:
        o = _rev_api(exchange.create_order, sym, "limit", side, q, marketable_px,
                     params={"clientOrderId": cid})
        w["order_id"] = str(o.get("id") or "")
        w["cid_sent"] = False
        log.info(f"[LiveRev-Smart] {sym} Marketable Limit {side} {q} @ {marketable_px:.6f} (Current Ask/Bid: {px:.6f})")
    except Exception as e:
        msg = str(e)
        if ("-5022" in msg or "Post Only" in msg or "post only" in msg
                or "immediately match" in msg):
            w["rejects"] = int(w.get("rejects", 0)) + 1
            _rev_clear_order(w)
            log.info(f"[LiveRev] {sym} GTX rejected (retry): {msg[:120]}")
        elif any(c in msg for c in ("-2019", "-4164", "-1111", "-4003",
                                    "-2027", "-4028")):
            _rev_clear_order(w)
            log.warning(f"[LiveRev] {sym} order refused: {msg[:160]}")
            _rev_finish(exchange, sym, w, open_pos_live, assets,
                        "order_refused")
        else:
            log.warning(f"[LiveRev] {sym} create_order ambiguous: {msg[:160]}")
    save_reversal_watchers()


def _rev_finish(exchange, sym: str, w: Dict, open_pos_live: Dict, assets,
                reason: str) -> None:
    """No more orders: finalise a position if one exists, else expire."""
    if float(w.get("banked_qty", 0.0)) > 0 or int(w.get("attempt", 0)) > 0:
        _rev_finalize(exchange, sym, w, open_pos_live, assets, reason)
    else:
        _rev_expire(w, reason)


def _rev_finalize(exchange, sym: str, w: Dict, open_pos_live: Dict, assets,
                  reason: str) -> None:
    action = w["action"]
    filled = float(w.get("banked_qty", 0.0))
    cost = float(w.get("banked_cost", 0.0))
    entry_px = (cost / filled) if (filled > 0 and cost > 0) else 0.0

    ex = None
    try:
        ex = _rev_exch_position(exchange, sym)
    except Exception:
        ex = None
    if ex is not None:                      # exchange is the source of truth
        if not ex or ex.get("side") != action:
            if filled > 0:
                log.warning(f"[LiveRev] {sym} fills={filled} but exchange "
                            f"shows no {action} position")
            _rev_expire(w, f"{reason}:no_position")
            return
        ex_qty = float(ex["qty"])
        if filled <= 0 or abs(ex_qty - filled) > max(1e-9, 0.02 * filled):
            log.warning(f"[LiveRev] {sym} qty mismatch local={filled} "
                        f"exchange={ex_qty} — adopting exchange")
            filled = ex_qty
            if float(ex.get("entry") or 0.0) > 0:
                entry_px = float(ex["entry"])
    if filled <= 0 or entry_px <= 0:
        _rev_expire(w, f"{reason}:no_fill")
        return

    min_ratio = float(_revc("REV_MIN_FILL_RATIO", 0.0))
    qty_target = float(w.get("qty_eff") or w["qty"])
    if min_ratio > 0 and filled / max(qty_target, 1e-12) < min_ratio:
        try:
            _rev_api(exchange.create_order, sym, "market",
                     "sell" if action == "BUY" else "buy", filled, None,
                     params={"reduceOnly": True})
            log.warning(f"[LiveRev] {sym} fill ratio below "
                        f"{min_ratio:.2f} — flattened")
            _rev_expire(w, f"{reason}:fill_ratio_flatten")
            return
        except Exception as e:
            log.error(f"[LiveRev] {sym} flatten failed: {e}")

    orig_sl_dist = float(w["orig_sl_dist"])
    orig_tp_dist = float(w["orig_tp_dist"])
    if orig_sl_dist <= 1e-12:
        orig_sl_dist = entry_px * 0.015
        orig_tp_dist = orig_sl_dist * float(getattr(CFG, "TP_MULT", 2.0))
    _max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(getattr(CFG, "SL_WIDEN_MULT", 1.0))
    if orig_sl_dist > entry_px * _max_sl_frac:
        _rr = orig_tp_dist / max(orig_sl_dist, 1e-12)
        orig_sl_dist = entry_px * _max_sl_frac
        orig_tp_dist = orig_sl_dist * _rr
    if action == "BUY":
        new_sl = entry_px - orig_sl_dist
        new_tp = entry_px + orig_tp_dist
    else:
        new_sl = entry_px + orig_sl_dist
        new_tp = entry_px - orig_tp_dist

    _sb = float(w.get("sigma_bar", 0.01))
    _td = float(np.clip(CFG.TRAIL_KAPPA * _sb,
                        CFG.TRAIL_MIN_FRAC, CFG.TRAIL_MAX_FRAC))
    _ta = float(np.clip(CFG.TRAIL_ACT_KAPPA * _sb,
                        CFG.TRAIL_ACT_MIN_FRAC, CFG.TRAIL_ACT_MAX_FRAC))
    if _ta <= _td:
        _ta = _td * 1.2

    _lev = int(w["leverage"])
    _mmr = float(w.get("mmr", getattr(CFG, "LIQ_FALLBACK_MMR", 0.02)))
    _liq = None
    if getattr(CFG, "LIQ_ENABLED", True):
        try:
            _liq = compute_liquidation_price(entry_px, action, _lev, _mmr)
        except Exception:
            _liq = None

    _ad = assets.get(sym) if isinstance(assets, dict) else None
    _ci_now = (len(_ad.closes) - 2) if _ad is not None else 0
    _entry_ci = int(max(int(w.get("close_idx", 0)), _ci_now))

    open_pos_live[sym] = {
        "action": action,
        "entry": entry_px,
        "qty": filled,
        "sl": new_sl,
        "tp1": new_tp,
        "T_info": float(w.get("T_info", 0.0)),
        "dyn_risk": float(w.get("dyn_risk", 0.01)),
        "entry_ts": _t_rev.time(),
        "fill_ratio": filled / max(qty_target, 1e-9),
        "leverage": _lev,
        "trail_dist_frac": _td,
        "trail_activate_frac": _ta,
        "liq_price_estimated": _liq,
        "mmr": _mmr,
        "sl_dist_initial": float(abs(entry_px - new_sl)),
        "_entry_ci": _entry_ci,
        "_trail_bars_held": 0,
        "_trail_peak_R": 0.0,
        "_trail_last_update_ts": 0.0,
        "_sym": sym,
        "_orig_score": float(w.get("score", 0.0)),
        "stage": "REVERSAL",
    }
    if _REV_STATE_FILE:                      # persist IMMEDIATELY
        _lv_save_state(_REV_STATE_FILE, open_pos_live)

    if getattr(CFG, "PROTECTIVE_ORDERS_ENABLED", True):
        ok = False
        retries = int(_revc("REV_PROTECT_RETRIES", 3))
        for k in range(max(1, retries)):
            try:
                ok = bool(_place_protective_orders(exchange, sym,
                                                   open_pos_live[sym]))
            except Exception as e:
                log.warning(f"[LiveRev] prot {sym} try{k + 1}: {e}")
                ok = False
            if ok:
                break
            _t_rev.sleep(0.5 * (k + 1))
        if ok:
            open_pos_live[sym]["_prot_last_sl"] = float(new_sl)
            open_pos_live[sym]["_prot_last_tp"] = float(new_tp)
        elif _revc("REV_FLATTEN_ON_UNPROTECTED", True):
            log.error(f"[LiveRev] {sym} UNPROTECTED after {retries} tries "
                      f"— emergency flatten")
            try:
                _rev_api(exchange.create_order, sym, "market",
                         "sell" if action == "BUY" else "buy",
                         _snap_qty(exchange, sym, filled) or filled, None,
                         params={"reduceOnly": True})
                open_pos_live.pop(sym, None)
                if _REV_STATE_FILE:
                    _lv_save_state(_REV_STATE_FILE, open_pos_live)
                _rev_expire(w, "unprotected_flatten")
                return
            except Exception as e:
                log.error(f"[LiveRev] {sym} emergency flatten FAILED: {e}")
        if _REV_STATE_FILE:
            _lv_save_state(_REV_STATE_FILE, open_pos_live)

    log.info(f"✅ [LiveRev] {action} {sym} @ {entry_px:.6f} "
             f"qty={filled:.6f}/{qty_target:.6f} sl={new_sl:.6f} "
             f"tp={new_tp:.6f} ({reason})")
    w["status"] = "FILLED"
    w["entry"] = entry_px


# ───────────────────────── startup recovery ─────────────────────────
def _rev_startup_recover(exchange, open_pos_live: Dict) -> None:
    now = _t_rev.time()
    dropped = 0
    for sym in list(_REVERSAL_WATCHERS.keys()):
        w = _REVERSAL_WATCHERS[sym]
        st = w.get("status")
        legacy = "start_ts" not in w
        if legacy or (st in ("FILLED", "EXPIRED")
                      and not (st == "EXPIRED" and w.get("qp"))):   # [REV-FIX v4] cleanup still owed
            _REVERSAL_WATCHERS.pop(sym, None)
            dropped += 1
            continue
        if st in ("WAITING_TOUCH", "WAITING_BOUNCE") \
                and now > float(w.get("expire_ts", 0.0)):
            if w.get("qp"):                                # [REV-FIX v4] resting order / provisional position
                _rev_expire(w, "restart_window_over")      # -> monitor cleanup cancels / flattens
            else:
                _REVERSAL_WATCHERS.pop(sym, None)
                dropped += 1
            continue
        if st == "FILLING" and sym in open_pos_live and not w.get("ladder"):
            # crash between position persist and watcher save
            try:
                if w.get("cid"):
                    _rev_cancel_and_confirm(exchange, sym, w)
            except Exception:
                pass
            _REVERSAL_WATCHERS.pop(sym, None)
            dropped += 1
    # orphan 'rev*' entry orders with no owning watcher
    _opt = getattr(exchange, "options", None)
    _old_warn = None
    try:
        if isinstance(_opt, dict):
            _old_warn = _opt.get("warnOnFetchOpenOrdersWithoutSymbol")
            _opt["warnOnFetchOpenOrdersWithoutSymbol"] = False
        known = _rev_known_cids()      # [REV-FIX v3] includes ladder / queue-priority cids
        n_orph = 0
        for o in _rev_api(exchange.fetch_open_orders, weight=40.0) or []:
            cid = str(o.get("clientOrderId")
                      or (o.get("info") or {}).get("clientOrderId") or "")
            if not cid.startswith("rev") or cid in known:
                continue
            if o.get("reduceOnly"):
                continue
            try:
                _rev_api(exchange.cancel_order, o.get("id"), o.get("symbol"))
                n_orph += 1
            except Exception as e:
                log.warning(f"[LiveRev] orphan cancel failed {cid}: {e}")
        if n_orph:
            log.warning(f"[LiveRev] cancelled {n_orph} orphan entry orders")
    except Exception as e:
        log.warning(f"[LiveRev] orphan sweep skipped: {e}")
    finally:
        if isinstance(_opt, dict):
            if _old_warn is None:
                _opt.pop("warnOnFetchOpenOrdersWithoutSymbol", None)
            else:
                _opt["warnOnFetchOpenOrdersWithoutSymbol"] = _old_warn
    if dropped:
        log.info(f"[LiveRev] dropped {dropped} stale/legacy watchers on startup")
    save_reversal_watchers()


# ───────────────────────── main monitor ─────────────────────────
def monitor_reversal_watchers(exchange, open_pos_live: Dict,
                                assets: Optional[Dict] = None,
                                cap_now=None, corr_cache=None) -> None:
    if not getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
        return
    if not _REVERSAL_WATCHERS:
        return
    now = _t_rev.time()
    if now < _REV_BACKOFF_UNTIL:
        return
    sub_tf, sub_sec = _rev_sub_info()
    tw = int(getattr(CFG, "REVERSAL_TOUCH_SUBBARS", 20))
    bw = int(getattr(CFG, "REVERSAL_BOUNCE_SUBBARS", 4))
    max_fetch = int(_revc("REV_MAX_FETCH_PER_CYCLE", 10))
    dirty = False
    starts = 0
    fetched = 0
    scan_syms = []

    for sym in list(_REVERSAL_WATCHERS.keys()):
        w = _REVERSAL_WATCHERS[sym]
        st = w.get("status", "WAITING_TOUCH")
        try:
            if st in ("FILLED", "EXPIRED"):
                if _rev_ladder_cleanup(exchange, sym, w, open_pos_live):   # [REV-FIX v3]
                    _REVERSAL_WATCHERS.pop(sym, None)
                dirty = True
                continue
            if st == "FILLING":
                _rev_advance_filling(exchange, sym, w, open_pos_live,
                                     assets, now)
                dirty = True
                continue
            if st == "READY_TO_FILL":
                if starts < _REV_MAX_PER_CYCLE:
                    _rev_handle_ready(exchange, sym, w, open_pos_live, now,
                                      sub_sec, cap_now, corr_cache)
                    if w["status"] == "FILLING":
                        starts += 1
                        _rev_advance_filling(exchange, sym, w,
                                             open_pos_live, assets, now)
                    dirty = True
                continue
            if getattr(CFG, "REV_ROE_ENABLED", False):          # [REV-FIX v4]
                _rev_roe_step(exchange, sym, w, open_pos_live, assets, now)
                if w.get("status") == "EXPIRED":
                    dirty = True
                    continue
            elif getattr(CFG, "REV_LADDER_ENABLED", False):     # [REV-FIX v3]
                _rev_qp_step(exchange, sym, w, open_pos_live, assets, now)
                if w.get("status") == "EXPIRED":
                    dirty = True
                    continue
            # waiting states — time-based hard expiry (never stuck)
            start_ts = float(w["start_ts"])
            if now > float(w.get("expire_ts", 0.0)):
                _rev_expire(w, "max_age")
                dirty = True
                continue
            if st == "WAITING_TOUCH" and \
                    now > start_ts + (tw + 3) * sub_sec:
                _rev_expire(w, "touch_window_time")
                dirty = True
                continue
            if st == "WAITING_BOUNCE" and \
                    now > start_ts + (int(w["touch_k"]) + bw + 4) * sub_sec:
                _rev_expire(w, "bounce_time")
                dirty = True
                continue
            if now >= float(w.get("next_fetch_ts", 0.0)):
                scan_syms.append(sym)
        except Exception as e:
            w["err"] = int(w.get("err", 0)) + 1
            log.warning(f"[LiveRev] {sym} step error #{w['err']}: {e}")
            if w["err"] >= 20 and w.get("status") not in ("FILLING",):
                _rev_expire(w, "errors")
                dirty = True

    scan_syms.sort(key=lambda s: float(
        _REVERSAL_WATCHERS[s].get("next_fetch_ts", 0.0)))
    for sym in scan_syms:
        if fetched >= max_fetch or _t_rev.time() < _REV_BACKOFF_UNTIL:
            break
        w = _REVERSAL_WATCHERS.get(sym)
        if w is None or w.get("status") not in ("WAITING_TOUCH",
                                                "WAITING_BOUNCE"):
            continue
        try:
            fetched += 1
            _rev_scan(exchange, sym, w, sub_tf, sub_sec, now)
            dirty = True
            if w["status"] == "READY_TO_FILL" and starts < _REV_MAX_PER_CYCLE:
                _rev_handle_ready(exchange, sym, w, open_pos_live, now,
                                  sub_sec, cap_now, corr_cache)
                if w["status"] == "FILLING":
                    starts += 1
                    _rev_advance_filling(exchange, sym, w, open_pos_live,
                                         assets, now)
        except Exception as e:
            w["next_fetch_ts"] = now + 5.0
            w["err"] = int(w.get("err", 0)) + 1
            log.debug(f"[LiveRev] {sym} scan error #{w['err']}: {e}")
            if w["err"] >= 40:
                _rev_expire(w, "errors")
                dirty = True
    if dirty:
        save_reversal_watchers()


# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# [REV-FIX v2] Long-run hardening
#   1 loop-error escalation + heartbeat + alerts   5 degenerate-ban TTL
#   2 periodic time sync (+ -1021 recovery)        6 rotating logs (module top)
#   3 no multi-minute blackouts (keepalive +       7 write-only-if-changed JSON
#     background universe refresh)                 8 gap-aware candle refresh
#   4 periodic markets reload
# ═══════════════════════════════════════════════════════════════
import threading as _th2
import traceback as _tb2
import urllib.request as _ur2
import hashlib as _hl2

_LOOP_ERR: Dict = {"streak": 0, "total": 0, "last": "", "last_ts": 0.0,
                   "alerted": False}
_HK: Dict = {"tsync": time.time(), "mkts": time.time(), "hb": 0.0}
_GAP_BUDGET: Dict = {"n": 0}
_GAP_ATTEMPTED: set = set()
_DEGENERATE_BAN_UNTIL: Dict[str, float] = {}
_JSON_LAST: Dict[str, Tuple[str, float]] = {}
_KEEPALIVE_LAST: Dict = {"t": 0.0}


def _cfg2(name: str, default):
    return getattr(CFG, name, default)


# ───────────────────────── 7) JSON: write only if changed ─────────────────────────
def _json_write_if_changed(path: str, obj, indent: int = 2,
                           fsync: bool = False) -> bool:
    """Atomic write that is skipped when the serialized content is unchanged
    (a forced rewrite still happens every JSON_FORCE_WRITE_S seconds)."""
    s = json.dumps(obj, indent=indent, default=str)
    h = _hl2.md5(s.encode("utf-8")).hexdigest()
    now = time.time()
    force = float(_cfg2("JSON_FORCE_WRITE_S", 300.0))
    last = _JSON_LAST.get(path)
    if (last is not None and last[0] == h and now - last[1] < force
            and os.path.exists(path)):
        return False
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        f.write(s)
        f.flush()
        if fsync:
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
    os.replace(tmp, path)
    _JSON_LAST[path] = (h, now)
    return True


# ───────────────────────── 1) alerts / heartbeat / loop errors ─────────────────────────
def _send_alert(level: str, msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{level}] {msg}"
    try:
        with open(f"alerts_{CFG.mode}.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    url = os.environ.get("QTT_ALERT_WEBHOOK", "").strip()
    if not url:
        return

    def _post():
        try:
            data = json.dumps({"text": line}).encode("utf-8")
            req = _ur2.Request(url, data=data,
                               headers={"Content-Type": "application/json"})
            _ur2.urlopen(req, timeout=5).read()
        except Exception as e:
            log.debug(f"[Alert] webhook failed: {e}")
    _th2.Thread(target=_post, daemon=True, name="alert-post").start()


def _heartbeat(extra: Optional[Dict] = None, force: bool = False) -> None:
    now = time.time()
    if not force and now - _HK["hb"] < float(_cfg2("HEARTBEAT_EVERY_S", 10.0)):
        return
    _HK["hb"] = now
    payload = {"ts": now, "iso": time.strftime("%Y-%m-%d %H:%M:%S"),
               "pid": os.getpid(), "err_streak": _LOOP_ERR["streak"],
               "err_total": _LOOP_ERR["total"], "last_error": _LOOP_ERR["last"]}
    if extra:
        payload.update(extra)
    try:
        path = f"heartbeat_{CFG.mode}.json"
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, default=str)
        os.replace(tmp, path)
    except Exception:
        pass


def _loop_ok(loop_iter: int, open_pos_live: Optional[Dict] = None) -> None:
    recovered = _LOOP_ERR["streak"] > 0
    _LOOP_ERR["streak"] = 0
    _LOOP_ERR["alerted"] = False
    if recovered:
        log.info("[LoopError] recovered — loop cycle completed normally")
    _heartbeat({"state": "ok", "loop_iter": int(loop_iter),
                "open_positions": len(open_pos_live or {}),
                "watchers": len(_REVERSAL_WATCHERS)}, force=recovered)


def _loop_error_handler(exchange, e: Exception, open_pos_live=None,
                        state_file=None) -> None:
    """Called from the main-loop except block. Escalates persistent errors:
    full traceback at ERROR, alert, then (optionally) exit non-zero so a
    supervisor restarts the bot instead of it idling silently."""
    st = _LOOP_ERR
    now = time.time()
    if now - st["last_ts"] > float(_cfg2("LOOP_ERR_RESET_AFTER_S", 900.0)):
        st["streak"] = 0
        st["alerted"] = False
    st["streak"] += 1
    st["total"] += 1
    st["last"] = f"{type(e).__name__}: {e}"[:300]
    st["last_ts"] = now
    n = st["streak"]
    msg = str(e)
    if ("-1021" in msg or "recvWindow" in msg
            or "Timestamp for this request" in msg):
        _time_resync(exchange, "error -1021")
    if n <= 3 or n % 10 == 0:
        log.error(f"[LoopError #{n}] {st['last']}\n{_tb2.format_exc()}")
    else:
        log.error(f"[LoopError #{n}] {st['last']}")
    warn_at = int(_cfg2("LOOP_WARN_ERRORS", 5))
    max_n = int(_cfg2("LOOP_MAX_CONSEC_ERRORS", 30))
    if n >= warn_at and not st["alerted"]:
        st["alerted"] = True
        _send_alert("WARN", f"{n} consecutive loop errors: {st['last']}")
    _heartbeat({"state": "error"}, force=True)
    if n >= max_n:
        _send_alert("CRITICAL",
                    f"{n} consecutive loop errors — giving up: {st['last']}")
        try:
            if state_file is not None and open_pos_live is not None:
                _lv_save_state(state_file, open_pos_live)
        except Exception:
            pass
        if _cfg2("LOOP_EXIT_ON_ERRORS", True):
            log.critical("[LoopError] exiting (code 3) so the supervisor can "
                         "restart; exchange-side SL/TP orders remain active")
            raise SystemExit(3)


# ───────────────────────── 2) time sync / 4) markets / housekeeping ─────────────────────────
def _time_resync(exchange, reason: str = "periodic") -> None:
    try:
        if hasattr(exchange, "load_time_difference"):
            exchange.load_time_difference()
        td = (getattr(exchange, "options", None) or {}).get("timeDifference")
        log.info(f"[TimeSync] resync ({reason}) timeDifference={td}ms")
    except Exception as e:
        log.warning(f"[TimeSync] resync failed ({reason}): {e}")
    try:
        _check_time_sync(exchange, float(_cfg2("TIMESYNC_WARN_DRIFT_S", 5.0)))
    except Exception:
        pass


def _refresh_markets(exchange, open_pos_live=None) -> None:
    try:
        before = set((getattr(exchange, "markets", None) or {}).keys())
        exchange.load_markets(True)
        mk = exchange.markets or {}
        after = set(mk.keys())
        _TICK_SIZE_CACHE.clear()
        _MMR_CACHE.clear()
        _SYMBOL_LEV_TIERS.clear()
        log.info(f"[Markets] reloaded: {len(after)} markets "
                 f"(+{len(after - before)} / -{len(before - after)}); "
                 f"tick/MMR/leverage caches cleared")
        for s in list(open_pos_live or {}):
            m = mk.get(s)
            if m is None or m.get("active") is False:
                log.error(f"[Markets] held symbol {s} is delisted/inactive")
                _send_alert("CRITICAL", f"held symbol {s} delisted/inactive")
    except Exception as e:
        log.warning(f"[Markets] reload failed: {e}")


def _live_housekeeping(exchange, open_pos_live=None) -> None:
    now = time.time()
    _GAP_BUDGET["n"] = 0
    if now - _HK["tsync"] >= float(_cfg2("TIMESYNC_EVERY_S", 3600.0)):
        _HK["tsync"] = now
        _time_resync(exchange, "periodic")
    if now - _HK["mkts"] >= float(_cfg2("MARKETS_REFRESH_S", 21600.0)):
        _HK["mkts"] = now
        _refresh_markets(exchange, open_pos_live)


# ───────────────────────── 5) degenerate-symbol ban with TTL ─────────────────────────
def _degenerate_banned(sym: str) -> bool:
    until = _DEGENERATE_BAN_UNTIL.get(sym)
    if until is not None:
        if time.time() >= until:
            _DEGENERATE_BAN_UNTIL.pop(sym, None)
            _DEGENERATE_STREAK.pop(sym, None)
            log.info(f"[Degenerate-Ban] {sym} ban expired — retrying")
            return False
        return True
    if _DEGENERATE_STREAK.get(sym, 0) >= _DEGENERATE_BAN_THRESHOLD:
        _DEGENERATE_BAN_UNTIL[sym] = time.time() + float(
            _cfg2("DEGENERATE_BAN_TTL_S", 86400.0))
        return True
    return False


# ───────────────────────── 8) gap-aware candle refresh ─────────────────────────
_OHLCV_COLS = ["ts", "Open", "High", "Low", "Close", "Volume"]


def _live_fetch_candles(exchange, sym: str, tf: str, df, tf_sec: int):
    """Normally the last 3 candles (unchanged behaviour). If bars were missed
    (outage / blocked loop) fetch everything since the last cached bar."""
    now = time.time()
    limit, since = 3, None
    try:
        if df is not None and len(df):
            last_ts = float(df.index[-1].timestamp())
            missing = int((now - last_ts) // max(int(tf_sec), 1)) + 2
            if missing > 3:
                limit = int(min(missing, int(_cfg2("LIVE_FETCH_MAX_BARS", 1000))))
                since = int(last_ts * 1000)
    except Exception:
        limit, since = 3, None
    try:
        _rate_record(1.0 if limit < 100 else (2.0 if limit < 500 else 5.0))
    except Exception:
        pass
    if since is None:
        return exchange.fetch_ohlcv(sym, tf, limit=limit)
    return exchange.fetch_ohlcv(sym, tf, since, limit)


def _find_first_gap(df, tf_sec: int, lookback: int):
    """Open-time (epoch s) of the last bar BEFORE the first gap, or None."""
    if df is None or len(df) < 3:
        return None
    idx = df.index[-int(lookback):]
    d = idx.to_series().diff().dt.total_seconds().to_numpy()[1:]
    bad = np.nonzero(d > 1.5 * float(tf_sec))[0]
    if len(bad) == 0:
        return None
    return float(idx[int(bad[0])].timestamp())


def _live_heal_gaps(exchange, sym: str, tf: str, df, tf_sec: int):
    if (not _cfg2("LIVE_GAP_HEAL_ENABLED", True) or df is None or len(df) < 3):
        return df
    if _GAP_BUDGET["n"] >= int(_cfg2("LIVE_GAP_HEAL_PER_CYCLE", 5)):
        return df
    g = _find_first_gap(df, tf_sec, int(_cfg2("LIVE_GAP_LOOKBACK_BARS", 600)))
    if g is None:
        return df
    key = (sym, int(g))
    if key in _GAP_ATTEMPTED:
        return df                       # dead gap: tried once, never again
    if len(_GAP_ATTEMPTED) > 5000:
        _GAP_ATTEMPTED.clear()
    _GAP_ATTEMPTED.add(key)
    _GAP_BUDGET["n"] += 1
    try:
        now = time.time()
        limit = int(min(1000, max(5, int((now - g) // max(int(tf_sec), 1)) + 2)))
        _rate_record(2.0 if limit < 500 else 5.0)
        raw = exchange.fetch_ohlcv(sym, tf, int(g * 1000), limit)
        if not raw:
            return df
        dn = pd.DataFrame(raw, columns=_OHLCV_COLS)
        dn["ts"] = pd.to_datetime(dn["ts"], unit="ms", utc=True)
        dn = dn.set_index("ts").astype(float)
        before = len(df)
        keep = int(_cfg2("LIVE_TAIL_BARS", 8000))
        m = pd.concat([df, dn])
        m = m[~m.index.duplicated(keep="last")].sort_index().tail(keep)
        log.warning(f"[GapHeal] {sym}: gap after "
                    f"{pd.Timestamp(g, unit='s', tz='UTC')} -> "
                    f"{len(m) - before:+d} bars")
        return m
    except Exception as e:
        log.debug(f"[GapHeal] {sym} failed: {e}")
        return df


# ───────────────────────── 3) no blackouts ─────────────────────────


def _ka_check_positions(exchange, open_pos_live: Dict) -> None:
    """
    [PERF-FIX] Minimal SL/TP check during retrain.
    Fetches ticker for each open position, checks if SL or TP hit.
    If hit, force-closes with a market order (safety net).
    """
    if not open_pos_live:
        return
    for sym in list(open_pos_live.keys()):
        pos = open_pos_live.get(sym)
        if pos is None:
            continue
        try:
            _rate_record(float(getattr(CFG, 'LIVE_PRICE_RATE_WEIGHT', 2.0)))
            _tk = exchange.fetch_ticker(sym)
            _price = float(_tk.get('last') or 0)
            if _price <= 0:
                continue
            _action = pos.get('action', 'BUY')
            _sl = float(pos.get('sl') or 0)
            _tp = float(pos.get('tp1') or 0)
            _hit = None
            if _action == 'BUY':
                if _sl > 0 and _price <= _sl:
                    _hit = 'Emergency SL (keepalive)'
                elif _tp > 0 and _price >= _tp:
                    _hit = 'Hard TP (keepalive)'
            else:
                if _sl > 0 and _price >= _sl:
                    _hit = 'Emergency SL (keepalive)'
                elif _tp > 0 and _price <= _tp:
                    _hit = 'Hard TP (keepalive)'
            if _hit:
                log.critical(
                    f"[KeepAlive] {sym} {_hit} @ {_price:.6f} — "
                    f"forcing close during retrain"
                )
                try:
                    _side = 'sell' if _action == 'BUY' else 'buy'
                    _qty = float(pos.get('qty', 0))
                    exchange.create_order(
                        sym, 'market', _side, _qty, None,
                        params={'reduceOnly': True}
                    )
                    try:
                        _trade_log_from_live(pos, _price, _hit)
                    except Exception:
                        pass
                    open_pos_live.pop(sym, None)
                except Exception as _e:
                    log.error(f"[KeepAlive] {sym} close failed: {_e}")
        except Exception as e:
            log.debug(f"[KeepAlive] {sym} ticker failed: {e}")


def _live_keepalive(exchange, open_pos_live, assets, cap_live,
                    corr_cache) -> None:
    """Called between retrain items so watchers / heartbeat keep running."""
    now = time.time()
    if now - _KEEPALIVE_LAST["t"] < float(_cfg2("LIVE_KEEPALIVE_S", 5.0)):
        return
    _KEEPALIVE_LAST["t"] = now
    try:
        if getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
            monitor_reversal_watchers(exchange, open_pos_live, assets=assets,
                                      cap_now=cap_live, corr_cache=corr_cache)
    except Exception as e:
        log.debug(f"[KeepAlive] monitor error: {e}")
    # ══ [PERF-FIX] Monitor open positions during retrain ══
    try:
        _ka_check_positions(exchange, open_pos_live)
    except Exception as e:
        log.debug(f"[KeepAlive] position check error: {e}")
    _heartbeat({"state": "retrain", "watchers": len(_REVERSAL_WATCHERS),
                "positions": len(open_pos_live)})


class _UniverseRefresher:
    """4-hourly universe + deep-history refresh in a background thread; the
    main loop swaps the result in atomically (no multi-minute blackout)."""

    def __init__(self):
        self.th = None
        self.res = None
        self.err = None
        self.retry_at = 0.0
        self.lock = _th2.Lock()

    def maybe_start(self, exchange, cfg, open_pos_live, last_scan_time) -> bool:
        now = time.time()
        if self.th is not None:
            return False
        if (now - last_scan_time < float(_cfg2("UNIVERSE_REFRESH_S", 14400.0))
                or now < self.retry_at):
            return False
        held = list(open_pos_live.keys())
        days = int(_cfg2("LIVE_HISTORY_DAYS", 365))
        tf = cfg.timeframe
        self.res, self.err = None, None

        def _job():
            try:
                syms = list(scan_top_assets(exchange))
                syms += [s for s in held if s not in syms]
                data = fetch_all(syms, exchange, tf, days=days, workers=5)
                with self.lock:
                    self.res, self.err = (syms, data), None
            except Exception as e:
                with self.lock:
                    self.err = e

        self.th = _th2.Thread(target=_job, daemon=True, name="universe-refresh")
        self.th.start()
        log.info("🔄 [Universe] background refresh started")
        return True

    def poll(self, open_pos_live, cached_data):
        if self.th is None or self.th.is_alive():
            return None
        self.th = None
        with self.lock:
            res, err = self.res, self.err
            self.res = None
        if err is not None or not res:
            self.retry_at = time.time() + float(_cfg2("UNIVERSE_RETRY_S", 600.0))
            log.warning(f"[Universe] refresh failed ({err}); retry later")
            return None
        syms, data = res
        keep = int(_cfg2("LIVE_TAIL_BARS", 8000))
        merged: Dict = {}
        for s, df in data.items():
            if df is None or not len(df):
                continue
            old = cached_data.get(s)
            if old is not None and len(old):
                newer = old[old.index > df.index[-1]]   # bars appended meanwhile
                if len(newer):
                    df = pd.concat([df, newer])
                    df = df[~df.index.duplicated(keep="last")].sort_index()
            merged[s] = df.tail(keep)
        top = [s for s in syms if s in merged]
        for s in open_pos_live:                         # never drop held symbols
            if s not in merged and s in cached_data:
                merged[s] = cached_data[s]
            if s in merged and s not in top:
                top.append(s)
        if not top:
            self.retry_at = time.time() + float(_cfg2("UNIVERSE_RETRY_S", 600.0))
            return None
        log.info(f"[Universe] swapped in {len(top)} symbols")
        return top, merged


_UNIV = _UniverseRefresher()


# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# [REV-FIX v3] Maker Ladder — Phase 1 (opt-in, default OFF)
#   * post-bounce ladder: 3 post-only (GTX) levels  mu, mu-0.3s, mu-0.6s
#     weights 40/35/25 (BUY; mirrored above mu for SELL), s = sigma_bar*target
#   * optional "queue priority" order (default 5% of qty, taken out of L0)
#     resting AT target from registration (pre-touch)
#   * every level is its own GTX order (clientOrderId idempotent, crash-safe)
#   * position is created at the FIRST fill and grown on every later fill
#     (SL/TP re-anchored on the VWAP, protective legs refreshed)
#   * a symbol with resting orders RESERVES one MAX_CONCURRENT slot, so the
#     asynchronous fills can never exceed the open-position cap
#   * hard deadline (REV_LADDER_MAX_WAIT_S): everything cancelled
#   * ladder_stats_<mode>.csv: one row per ladder for the testnet evaluation
# NOT possible on Binance USDT-M futures: icebergQty (spot only) -> not built.
# ═══════════════════════════════════════════════════════════════
import csv as _csv3


def _cfg3(name: str, default):
    return getattr(CFG, name, default)


def _rev_marketable_px(exchange, sym: str, w: Dict, action: str, side: str,
                       px: float, ref_px: float) -> float:
    """Price the 'Smart Execution' marketable limit uses (best bid/ask +- 15%
    of the original SL distance) - the reprice check must compare THIS value,
    not the raw best bid/ask (it used to cancel/replace a resting order every
    reprice tick)."""
    sl_d = float(w.get("orig_sl_dist", ref_px * 0.015))
    m = (px + sl_d * 0.15) if action == "BUY" else (px - sl_d * 0.15)
    return _rev_snap_price(exchange, sym, m, side)


# ───────────────────────── ladder primitives ─────────────────────────
def _lad_levels():
    offs = list(_cfg3("REV_LADDER_OFFSETS_SIGMA", (0.0, 0.3, 0.6)))
    wts = list(_cfg3("REV_LADDER_WEIGHTS", (0.40, 0.35, 0.25)))
    n = min(len(offs), len(wts))
    offs, wts = offs[:n], wts[:n]
    tot = float(sum(wts)) or 1.0
    return [(float(o), float(x) / tot) for o, x in zip(offs, wts)]


def _lad_px(exchange, sym: str, w: Dict, off_sigma: float) -> float:
    tgt = float(w["target"])
    sp = float(w.get("sigma_bar", 0.01)) * tgt
    if w["action"] == "BUY":
        return _rev_snap_price(exchange, sym, tgt - off_sigma * sp, "buy")
    return _rev_snap_price(exchange, sym, tgt + off_sigma * sp, "sell")


def _lad_cid(sym: str, w: Dict, tag: str, attempt: int) -> str:
    h = _hl_rev.md5(sym.encode()).hexdigest()[:8]
    return f"rev{int(w['sig_epoch'])}x{h}x{tag}{int(attempt)}"[:36]


def _lad_new_rec(name: str, px: float, qty: float) -> Dict:
    return {"name": name, "cid": None, "order_id": None, "cid_sent": False,
            "px": float(px), "qty": float(qty), "filled": 0.0, "avg": 0.0,
            "status": "new", "rejects": 0, "attempt": 0}


def _lad_all_recs(w: Dict) -> List[Dict]:
    return ([w["qp"]] if w.get("qp") else []) + list(w.get("ladder") or [])


def _lad_totals(w: Dict):
    q = c = 0.0
    for r in _lad_all_recs(w):
        f = float(r.get("filled") or 0.0)
        q += f
        c += f * float(r.get("avg") or 0.0)
    return q, c


def _rev_known_cids() -> set:
    s = set()
    for w in _REVERSAL_WATCHERS.values():
        if w.get("cid"):
            s.add(str(w["cid"]))
        for r in _lad_all_recs(w):
            if r.get("cid"):
                s.add(str(r["cid"]))
    return s


def _rev_inflight_other(sym: str, open_pos_live: Dict) -> int:
    """Symbols (other than `sym`) that hold or reserve a slot WITHOUT being in
    open_pos_live yet: FILLING watchers and resting queue-priority orders."""
    n = 0
    for s2, w2 in _REVERSAL_WATCHERS.items():
        if s2 == sym or s2 in open_pos_live:
            continue
        qp = w2.get("qp")
        if w2.get("status") == "FILLING" or (qp and qp.get("status") == "open"):
            n += 1
    return n


def _lad_book(exchange, sym: str):
    try:
        ob = _rev_api(exchange.fetch_order_book, sym, 5, weight=2.0)
        bids, asks = ob.get("bids") or [], ob.get("asks") or []
        if not bids or not asks:
            return None, None
        return float(bids[0][0]), float(asks[0][0])
    except Exception as e:
        log.debug(f"[Ladder] {sym} book error: {e}")
        return None, None


def _lad_apply(r: Dict, o: Dict) -> None:
    r["filled"] = float(o.get("filled") or 0.0)
    a = o.get("average")
    try:
        a = float(a) if a else 0.0
    except Exception:
        a = 0.0
    r["avg"] = a if a > 0 else float(o.get("price") or r["px"])
    r["order_id"] = str(o.get("id") or r.get("order_id") or "")
    if str(o.get("status") or "open") in _REV_TERMINAL:
        r["status"] = "done"


def _lad_place(exchange, sym: str, w: Dict, rec: Dict, bid, ask,
               clamp: bool = True) -> str:
    side = w["side_ccxt"]
    px = float(rec["px"])
    if clamp:                       # never cross the book (post-only)
        if side == "buy" and bid is not None:
            px = min(px, bid)
        if side == "sell" and ask is not None:
            px = max(px, ask)
        px = _rev_snap_price(exchange, sym, px, side)
    rec["attempt"] = int(rec.get("attempt", 0)) + 1
    cid = _lad_cid(sym, w, rec["name"], rec["attempt"])
    rec.update(cid=cid, cid_sent=True, px=px, status="open")
    save_reversal_watchers()        # persist BEFORE the order exists
    try:
        o = _rev_api(exchange.create_order, sym, "limit", side, rec["qty"], px,
                     params={"timeInForce": "GTX", "clientOrderId": cid})
        rec["order_id"] = str(o.get("id") or "")
        rec["cid_sent"] = False
        log.info(f"[Ladder] {sym} {rec['name']} GTX {side} {rec['qty']} @ {px} "
                 f"cid={cid}")
        return "placed"
    except Exception as e:
        msg = str(e)
        if ("-5022" in msg or "Post Only" in msg or "post only" in msg
                or "immediately match" in msg):
            rec["rejects"] = int(rec.get("rejects", 0)) + 1
            rec.update(cid=None, cid_sent=False, status="new")
            if rec["rejects"] >= int(_revc("REV_MAX_REJECTS", 30)):
                rec["status"] = "done"
            return "reject"
        if any(c in msg for c in ("-2019", "-4164", "-1111", "-4003",
                                  "-2027", "-4028")):
            rec.update(cid=None, cid_sent=False, status="done")
            log.warning(f"[Ladder] {sym} {rec['name']} refused: {msg[:140]}")
            return "fatal"
        log.warning(f"[Ladder] {sym} {rec['name']} create ambiguous: {msg[:140]}")
        return "ambiguous"          # stays 'open' with cid; poll resolves it


def _lad_poll(exchange, sym: str, recs: List[Dict]) -> None:
    live = [r for r in recs if r.get("status") == "open" and r.get("cid")]
    if not live:
        return
    try:
        open_list = _rev_api(exchange.fetch_open_orders, sym) or []
    except Exception as e:
        log.debug(f"[Ladder] {sym} open-orders error: {e}")
        return
    by_cid = {}
    for o in open_list:
        k = str(o.get("clientOrderId")
                or (o.get("info") or {}).get("clientOrderId") or "")
        by_cid[k] = o
    for r in live:
        o = by_cid.get(r["cid"])
        if o is None:
            try:
                o = _rev_find_order(exchange, sym, r["cid"], r.get("order_id"))
            except Exception as e:
                log.debug(f"[Ladder] {sym} lookup error: {e}")
                continue
            if o is None:           # create never reached the exchange
                r.update(cid=None, order_id=None, cid_sent=False, status="new")
                continue
        _lad_apply(r, o)


def _lad_cancel(exchange, sym: str, rec: Dict) -> bool:
    """True once the record is TERMINAL (no live order left)."""
    if rec.get("status") == "new":
        rec["status"] = "done"
        return True
    if rec.get("status") != "open" or not rec.get("cid"):
        return True
    try:
        if rec.get("order_id"):
            _rev_api(exchange.cancel_order, rec["order_id"], sym)
        else:
            _rev_api(exchange.cancel_order, None, sym,
                     params={"origClientOrderId": rec["cid"]})
    except Exception as e:
        if not _rev_is_not_found(e):
            log.debug(f"[Ladder] {sym} cancel error: {e}")
    try:
        o = _rev_find_order(exchange, sym, rec["cid"], rec.get("order_id"))
    except Exception:
        return False
    if o is None:
        rec["status"] = "done"
        return True
    _lad_apply(rec, o)
    return rec["status"] == "done"


# ───────────────────────── position creation / growth ─────────────────────────
def _lad_sl_tp(w: Dict, entry_px: float):
    osd = float(w["orig_sl_dist"])
    otd = float(w["orig_tp_dist"])
    if osd <= 1e-12:
        osd = entry_px * 0.015
        otd = osd * float(getattr(CFG, "TP_MULT", 2.0))
    mx = 0.015 * float(getattr(CFG, "SL_WIDEN_MULT", 1.0))
    if osd > entry_px * mx:
        rr = otd / max(osd, 1e-12)
        osd = entry_px * mx
        otd = osd * rr
    if w["action"] == "BUY":
        return entry_px - osd, entry_px + otd, osd
    return entry_px + osd, entry_px - otd, osd


def _lad_liq(w: Dict, entry_px: float):
    if not getattr(CFG, "LIQ_ENABLED", True):
        return None
    try:
        return compute_liquidation_price(entry_px, w["action"],
                                         int(w["leverage"]),
                                         float(w.get("mmr", 0.02)))
    except Exception:
        return None


def _lad_new_pos(sym: str, w: Dict, entry_px: float, qty: float, assets) -> Dict:
    sl, tp, osd = _lad_sl_tp(w, entry_px)
    sb = float(w.get("sigma_bar", 0.01))
    td = float(np.clip(CFG.TRAIL_KAPPA * sb, CFG.TRAIL_MIN_FRAC, CFG.TRAIL_MAX_FRAC))
    ta = float(np.clip(CFG.TRAIL_ACT_KAPPA * sb, CFG.TRAIL_ACT_MIN_FRAC,
                       CFG.TRAIL_ACT_MAX_FRAC))
    if ta <= td:
        ta = td * 1.2
    _ad = assets.get(sym) if isinstance(assets, dict) else None
    ci_now = (len(_ad.closes) - 2) if _ad is not None else 0
    qt = float(w.get("qty_eff") or w["qty"])
    return {
        "action": w["action"], "entry": entry_px, "qty": qty, "sl": sl,
        "tp1": tp, "T_info": float(w.get("T_info", 0.0)),
        "dyn_risk": float(w.get("dyn_risk", 0.01)), "entry_ts": _t_rev.time(),
        "fill_ratio": qty / max(qt, 1e-9), "leverage": int(w["leverage"]),
        "trail_dist_frac": td, "trail_activate_frac": ta,
        "liq_price_estimated": _lad_liq(w, entry_px),
        "mmr": float(w.get("mmr", 0.02)), "sl_dist_initial": float(osd),
        "_entry_ci": int(max(int(w.get("close_idx", 0)), ci_now)),
        "_trail_bars_held": 0, "_trail_peak_R": 0.0,
        "_trail_last_update_ts": 0.0, "_sym": sym,
        "_orig_score": float(w.get("score", 0.0)), "stage": "REVERSAL",
    }


def _lad_flatten(exchange, sym: str, action: str, qty: float) -> bool:
    try:
        ex = _rev_exch_position(exchange, sym)
        if ex:
            qty = float(ex.get("qty") or qty)
    except Exception:
        pass
    try:
        _fo = _rev_api(exchange.create_order, sym, "market",
                       "sell" if action == "BUY" else "buy",
                       _snap_qty(exchange, sym, qty) or qty, None,
                       params={"reduceOnly": True})
        try:                                               # [REV-FIX v4] exit price for the stats
            _fp = float((_fo or {}).get("average") or (_fo or {}).get("price") or 0.0)
            if _fp > 0:
                _LAST_FLATTEN[sym] = _fp
        except Exception:
            pass
    except Exception as e:
        log.error(f"[Ladder] {sym} flatten FAILED: {e}")
        return False
    try:
        _cancel_all_protective_orders(exchange, sym)
    except Exception:
        pass
    return True


def _lad_protect(exchange, sym: str, pos: Dict, grown: bool) -> bool:
    if not getattr(CFG, "PROTECTIVE_ORDERS_ENABLED", True):
        return True
    if grown:                       # leg quantities changed -> rebuild the legs
        try:
            _cancel_all_protective_orders(exchange, sym)
        except Exception as e:
            log.debug(f"[Ladder] {sym} protective cancel error: {e}")
    retries = int(_revc("REV_PROTECT_RETRIES", 3))
    for k in range(max(1, retries)):
        try:
            if _place_protective_orders(exchange, sym, pos):
                pos["_prot_last_sl"] = float(pos["sl"])
                pos["_prot_last_tp"] = float(pos["tp1"])
                return True
        except Exception as e:
            log.warning(f"[Ladder] prot {sym} try{k + 1}: {e}")
        _t_rev.sleep(0.5 * (k + 1))
    return False


def _lad_sync_position(exchange, sym: str, w: Dict, open_pos_live: Dict,
                       assets, filled: float, cost: float) -> str:
    """Create the position at the first fill, grow it on later fills.
    Returns noop | created | grown | flattened."""
    sq = float(w.get("pos_synced_qty", 0.0))
    sc = float(w.get("pos_synced_cost", 0.0))
    dq = filled - sq
    if dq <= 1e-12:
        return "noop"
    dc = cost - sc
    pos = open_pos_live.get(sym)
    grown = pos is not None
    if pos is None:
        pos = _lad_new_pos(sym, w, dc / dq, dq, assets)
        open_pos_live[sym] = pos
    else:
        nq = float(pos["qty"]) + dq
        ne = (float(pos["entry"]) * float(pos["qty"]) + dc) / nq
        sl, tp, osd = _lad_sl_tp(w, ne)
        pos.update(qty=nq, entry=ne, sl=sl, tp1=tp, sl_dist_initial=float(osd),
                   liq_price_estimated=_lad_liq(w, ne))
        pos["fill_ratio"] = nq / max(float(w.get("qty_eff") or w["qty"]), 1e-9)
    w["pos_synced_qty"], w["pos_synced_cost"] = filled, cost
    if _REV_STATE_FILE:
        _lv_save_state(_REV_STATE_FILE, open_pos_live)
    if not _lad_protect(exchange, sym, pos, grown):
        if _revc("REV_FLATTEN_ON_UNPROTECTED", True):
            log.error(f"[Ladder] {sym} UNPROTECTED — emergency flatten")
            if _lad_flatten(exchange, sym, w["action"], float(pos["qty"])):
                open_pos_live.pop(sym, None)
                if _REV_STATE_FILE:
                    _lv_save_state(_REV_STATE_FILE, open_pos_live)
                return "flattened"
    elif _REV_STATE_FILE:
        _lv_save_state(_REV_STATE_FILE, open_pos_live)
    log.info(f"[Ladder] {sym} position {'grown' if grown else 'created'}: "
             f"qty={pos['qty']:.6f} entry={pos['entry']:.6f} "
             f"sl={pos['sl']:.6f} tp={pos['tp1']:.6f}")
    return "grown" if grown else "created"


# ───────────────────────── queue-priority order (pre-touch) ─────────────────────────
def _rev_qp_step(exchange, sym: str, w: Dict, open_pos_live: Dict, assets,
                 now: float) -> None:
    if not _cfg3("REV_LADDER_ENABLED", False):
        return
    qp = w.get("qp")
    if qp is None:
        if w.get("qp_tried") or w.get("status") != "WAITING_TOUCH":
            return
        w["qp_tried"] = True
        pct = float(_cfg3("REV_LADDER_QP_PCT", 0.05))
        if pct <= 0:
            return
        if len(open_pos_live) + _rev_inflight_other(sym, open_pos_live) \
                >= int(CFG.MAX_CONCURRENT_ASSETS):
            log.debug(f"[Ladder] {sym} no free slot for queue-priority order")
            return
        if not _rate_can_place():
            w["qp_tried"] = False
            return
        bid, ask = _lad_book(exchange, sym)
        if bid is None:
            w["qp_tried"] = False
            return
        tgt = float(w["target"])
        side = w["side_ccxt"]
        if (side == "buy" and tgt >= ask) or (side == "sell" and tgt <= bid):
            log.debug(f"[Ladder] {sym} target not resting-side of the book "
                      f"— no queue-priority order")
            return
        q = _snap_qty(exchange, sym, float(w["qty"]) * pct)
        if q <= 0:
            return
        rec = _lad_new_rec("Q", _rev_snap_price(exchange, sym, tgt, side), q)
        w["qp"] = rec
        if _lad_place(exchange, sym, w, rec, bid, ask, clamp=False) in (
                "reject", "fatal"):
            w["qp"] = None
        return
    if qp.get("status") != "open":
        return
    if now - float(w.get("qp_last_poll", 0.0)) < float(
            _cfg3("REV_LADDER_POLL_S", 10.0)):
        return
    w["qp_last_poll"] = now
    _lad_poll(exchange, sym, [qp])
    f, c = _lad_totals(w)
    if f > 0:
        res = _lad_sync_position(exchange, sym, w, open_pos_live, assets, f, c)
        if res in ("created", "grown"):
            w["qp_pos"] = True
        elif res == "flattened":
            w["qp_pos"] = False
            _rev_expire(w, "qp_unprotected")


# ───────────────────────── the ladder (post-bounce) ─────────────────────────
def _lad_stats(w: Dict, reason: str) -> None:
    try:
        f, c = _lad_totals(w)
        qt = float(w.get("qty_eff") or w["qty"])
        vwap = (c / f) if f > 0 else 0.0
        tgt = float(w["target"])
        sign = 1.0 if w["action"] == "BUY" else -1.0
        slip = ((vwap - tgt) / tgt * 1e4 * sign) if f > 0 else 0.0
        lv = ";".join(f"{r['name']}:{r.get('filled', 0.0):.6g}/{r['qty']:.6g}"
                      for r in _lad_all_recs(w))
        path = f"ladder_stats_{CFG.mode}.csv"
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as fh:
            wr = _csv3.writer(fh)
            if new:
                wr.writerow(["iso", "sym", "action", "target", "ref_px",
                             "qty_target", "filled", "fill_ratio", "vwap",
                             "slip_bps_vs_target(+worse)", "levels", "qp_pos",
                             "duration_s", "reason"])
            wr.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), w["sym"],
                         w["action"], tgt, w.get("ref_px"), qt, f,
                         round(f / max(qt, 1e-12), 4), vwap, round(slip, 2),
                         lv, bool(w.get("qp_pos")),
                         round(time.time() - float(w.get("ladder_t0", time.time())), 1),
                         reason])
    except Exception as e:
        log.debug(f"[Ladder] stats write failed: {e}")


def _lad_finish(exchange, sym: str, w: Dict, open_pos_live: Dict,
                reason: str) -> None:
    f, c = _lad_totals(w)
    qt = float(w.get("qty_eff") or w["qty"])
    _lad_stats(w, reason)
    if f <= 0:
        _rev_expire(w, f"ladder:{reason}")
        return
    min_ratio = float(_cfg3("REV_LADDER_MIN_FILL_RATIO", 0.0))
    if min_ratio > 0 and f / max(qt, 1e-12) < min_ratio:
        pos = open_pos_live.get(sym)
        if pos is not None and _lad_flatten(exchange, sym, w["action"],
                                            float(pos["qty"])):
            open_pos_live.pop(sym, None)
            if _REV_STATE_FILE:
                _lv_save_state(_REV_STATE_FILE, open_pos_live)
            _rev_expire(w, "ladder:min_fill_flatten")
            return
    w["status"] = "FILLED"
    w["entry"] = c / f
    log.info(f"✅ [Ladder] {sym} done ({reason}): fill {f:.6f}/{qt:.6f} "
             f"vwap={c / f:.6f}")


def _rev_ladder_advance(exchange, sym: str, w: Dict, open_pos_live: Dict,
                        assets, now: float) -> None:
    qty_target = float(w.get("qty_eff") or w["qty"])
    side = w["side_ccxt"]
    min_notional = float(getattr(CFG, "MIN_NOTIONAL", 5.0))

    if w.get("ladder") is None:                     # build once
        qp_qty = float(w["qp"]["qty"]) if w.get("qp") else 0.0
        recs: List[Dict] = []
        for i, (off, wt) in enumerate(_lad_levels()):
            q = max(qty_target * wt - (qp_qty if i == 0 else 0.0), 0.0)
            q = _snap_qty(exchange, sym, q) if q > 0 else 0.0
            px = _lad_px(exchange, sym, w, off)
            if q <= 0:
                continue
            if q * px < min_notional and recs:      # too small -> merge into prev
                recs[-1]["qty"] = _snap_qty(exchange, sym, recs[-1]["qty"] + q)
                continue
            recs.append(_lad_new_rec(f"L{i}", px, q))
        w["ladder"] = recs
        w["ladder_started"] = True
        w["ladder_t0"] = now
        w["ladder_deadline"] = now + float(_cfg3("REV_LADDER_MAX_WAIT_S", 21600.0))
        log.info(f"[Ladder] {sym} built {len(recs)} levels "
                 f"{[(r['name'], r['px'], r['qty']) for r in recs]} "
                 f"qp={qp_qty}")
        save_reversal_watchers()
        if not recs and not w.get("qp"):
            _rev_expire(w, "ladder:no_levels")
            return

    recs = w["ladder"]
    pending = [r for r in recs if r["status"] == "new"]
    if pending and _rate_can_place():
        bid, ask = _lad_book(exchange, sym)
        if bid is not None:
            for r in pending[:3]:
                _lad_place(exchange, sym, w, r, bid, ask, clamp=True)

    _lad_poll(exchange, sym, _lad_all_recs(w))

    f, c = _lad_totals(w)
    res = _lad_sync_position(exchange, sym, w, open_pos_live, assets, f, c)
    if res == "flattened":
        for r in _lad_all_recs(w):
            _lad_cancel(exchange, sym, r)
        _lad_stats(w, "unprotected_flatten")
        _rev_expire(w, "ladder:unprotected_flatten")
        return

    allrecs = _lad_all_recs(w)
    all_done = all(r["status"] == "done" for r in allrecs)
    if all_done or now >= float(w["ladder_deadline"]):
        if not all_done:
            ok = True
            for r in allrecs:
                if r["status"] in ("open", "new") and not _lad_cancel(
                        exchange, sym, r):
                    ok = False
            if not ok:
                return                       # retry next cycle
            f, c = _lad_totals(w)            # late fills while cancelling
            _lad_sync_position(exchange, sym, w, open_pos_live, assets, f, c)
        _lad_finish(exchange, sym, w, open_pos_live,
                    "complete" if all_done else "deadline")


def _rev_ladder_cleanup(exchange, sym: str, w: Dict,
                        open_pos_live: Dict) -> bool:
    """Called before a FILLED/EXPIRED watcher is dropped: no resting order may
    survive, and an UNCONFIRMED queue-priority fill is flattened."""
    recs = _lad_all_recs(w)
    if not recs and not w.get("qp_pos"):
        return True
    _roe_cleanup_hook(w)                                  # [REV-FIX v4] stats for never-filled expiries
    ok = True
    for r in recs:
        if r.get("status") in ("open", "new") and not _lad_cancel(exchange, sym, r):
            ok = False
    if not ok:
        w["cleanup_tries"] = int(w.get("cleanup_tries", 0)) + 1
        if w["cleanup_tries"] >= 30:
            log.error(f"[Ladder] {sym} cleanup gave up — resting order may remain")
            _send_alert("CRITICAL", f"{sym}: ladder cleanup failed, check open orders")
            return True
        return False
    if (w.get("status") == "EXPIRED" and sym in open_pos_live
            and w.get("qp_pos") and not w.get("ladder_started")):   # [REV-FIX v4] only OUR provisional fill
        pos = open_pos_live.get(sym)
        log.warning(f"[Ladder] {sym} bounce never confirmed — flattening the "
                    f"queue-priority fill ({w.get('reason')})")
        if _lad_flatten(exchange, sym, w["action"], float((pos or {}).get("qty", 0.0))):
            open_pos_live.pop(sym, None)
            _roe_stats_abort(w, pos)                       # [REV-FIX v4] what the abort cost
            if _REV_STATE_FILE:
                _lv_save_state(_REV_STATE_FILE, open_pos_live)
        else:
            w["cleanup_tries"] = int(w.get("cleanup_tries", 0)) + 1
            return w["cleanup_tries"] >= 30
    return True


# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# [REV-FIX v4] Resting-Option Execution (ROE) + option-cost estimator
#
# WHY: backtest REVERSAL_FILL_AT="target" fills at the TOUCH price but only for
# touches that later CONFIRM. A live order can only get that price by already
# resting at target when price touches - i.e. BEFORE the bounce is known.
# ROE therefore does exactly that, and pays for it explicitly:
#   register  -> rest a post-only bid at target (front of queue, maker fee)
#   fill      -> PROVISIONAL position (SL/TP anchored at target, as backtest)
#   confirm   -> promote to a normal position  (== the backtest trade)
#   no confirm-> ABORT: flatten at once (== the cost the backtest never pays)
# roe_stats_<mode>.csv records every outcome; the backtest side prints the
# expected option cost (R per confirmed trade) with the same rules.
# ═══════════════════════════════════════════════════════════════
import atexit as _atexit4

_LAST_FLATTEN: Dict[str, float] = {}


def _cfg4(name: str, default):
    return getattr(CFG, name, default)


def _roe_limit_syms() -> int:
    n = int(_cfg4("REV_ROE_MAX_SYMBOLS", 0))
    return n if n > 0 else int(CFG.MAX_CONCURRENT_ASSETS)


# ───────────────────────── live: statistics ─────────────────────────
def _roe_stats_row(w: Dict, outcome: str, exit_px=None) -> None:
    try:
        f, c = _lad_totals(w)
        entry = (c / f) if f > 0 else None
        qt = float(w.get("qty_eff") or w["qty"])
        osd = float(w.get("orig_sl_dist") or 0.0)
        sign = 1.0 if w["action"] == "BUY" else -1.0
        loss_r = loss_bps = ""
        if entry and exit_px and osd > 0:
            loss_r = round((entry - float(exit_px)) * sign / osd, 4)
            loss_bps = round((entry - float(exit_px)) * sign / entry * 1e4, 2)
        t_prov = ""
        if w.get("roe_fill_ts"):
            t_prov = round(_t_rev.time() - float(w["roe_fill_ts"]), 1)
        path = f"roe_stats_{CFG.mode}.csv"
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as fh:
            wr = _csv3.writer(fh)
            if new:
                wr.writerow(["iso", "sym", "action", "target", "qty_target",
                             "filled", "fill_ratio", "entry", "exit", "outcome",
                             "loss_R(+=loss)", "loss_bps(+=loss)",
                             "t_provisional_s", "sig_ts"])
            wr.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), w["sym"],
                         w["action"], w["target"], qt, f,
                         round(f / max(qt, 1e-12), 4),
                         entry if entry else "", exit_px if exit_px else "",
                         outcome, loss_r, loss_bps, t_prov, w.get("sig_ts", "")])
    except Exception as e:
        log.debug(f"[ROE] stats write failed: {e}")


def _roe_stats_abort(w: Dict, pos: Optional[Dict]) -> None:
    px = _LAST_FLATTEN.pop(w.get("sym", ""), None)
    _roe_stats_row(w, f"aborted:{w.get('reason')}", exit_px=px)
    w["roe_stat_done"] = True


def _roe_cleanup_hook(w: Dict) -> None:
    """Cleanup start: a watcher that EXPIRED without ever filling."""
    if (_cfg4("REV_ROE_ENABLED", False) and w.get("qp")
            and w.get("status") == "EXPIRED" and not w.get("roe_stat_done")):
        f, _ = _lad_totals(w)
        if f <= 0:
            _roe_stats_row(w, f"expired_no_fill:{w.get('reason')}")
            w["roe_stat_done"] = True


# ───────────────────────── live: resting order + provisional position ─────────────────────────
def _rev_roe_step(exchange, sym: str, w: Dict, open_pos_live: Dict, assets,
                  now: float) -> None:
    if not _cfg4("REV_ROE_ENABLED", False):
        return
    qp = w.get("qp")
    if qp is None:
        if w.get("qp_tried") or w.get("status") not in ("WAITING_TOUCH",
                                                       "WAITING_BOUNCE"):
            return
        w["qp_tried"] = True
        frac = float(_cfg4("REV_ROE_FRAC", 1.0))
        if frac <= 0:
            return
        if len(open_pos_live) + _rev_inflight_other(sym, open_pos_live) \
                >= _roe_limit_syms():
            log.debug(f"[ROE] {sym} no free slot for the resting order")
            return
        if not _rate_can_place():
            w["qp_tried"] = False
            return
        bid, ask = _lad_book(exchange, sym)
        if bid is None:
            w["qp_tried"] = False
            return
        tgt = float(w["target"])
        side = w["side_ccxt"]
        tick = _rev_tick(exchange, sym) or 0.0
        off = int(_cfg4("REV_ROE_OFFSET_TICKS", 0)) * tick
        if side == "buy":
            px = tgt + off
            if px >= ask:           # market already at/below target: rest at the bid
                px = bid
        else:
            px = tgt - off
            if px <= bid:
                px = ask
        px = _rev_snap_price(exchange, sym, px, side)
        q = _snap_qty(exchange, sym, float(w["qty"]) * frac)
        if q <= 0:
            return
        rec = _lad_new_rec("Q", px, q)
        w["qp"] = rec
        w["roe_t0"] = now
        if _lad_place(exchange, sym, w, rec, bid, ask, clamp=False) in (
                "reject", "fatal"):
            w["qp"] = None
        return
    if qp.get("status") != "open":
        return
    _lad_poll(exchange, sym, [qp])                 # every cycle: short naked window
    f, c = _lad_totals(w)
    if f <= float(w.get("pos_synced_qty", 0.0)) + 1e-12:
        return
    if (sym not in open_pos_live
            and len(open_pos_live) >= int(CFG.MAX_CONCURRENT_ASSETS)):
        log.warning(f"[ROE] {sym} filled but all slots are taken — flattening")
        for r in _lad_all_recs(w):
            _lad_cancel(exchange, sym, r)
        f2, _ = _lad_totals(w)
        _lad_flatten(exchange, sym, w["action"], f2 or f)
        _roe_stats_row(w, "slot_overflow", exit_px=_LAST_FLATTEN.pop(sym, None))
        w["roe_stat_done"] = True
        _rev_expire(w, "roe:slot_overflow")
        return
    res = _lad_sync_position(exchange, sym, w, open_pos_live, assets, f, c)
    if res in ("created", "grown"):
        w["qp_pos"] = True
        w.setdefault("roe_fill_ts", now)
        pos = open_pos_live.get(sym)
        if pos is not None and not w.get("roe_confirmed"):
            pos["_provisional"] = True
            if _REV_STATE_FILE:
                _lv_save_state(_REV_STATE_FILE, open_pos_live)
        log.info(f"[ROE] {sym} PROVISIONAL position @ {c / f:.6f} "
                 f"(target {w['target']:.6f}) — awaiting bounce")
    elif res == "flattened":
        w["qp_pos"] = False
        w["roe_stat_done"] = True
        _rev_expire(w, "roe:unprotected")


def _rev_roe_on_ready(exchange, sym: str, w: Dict, open_pos_live: Dict, assets,
                      now: float) -> str:
    """Bounce confirmed. Returns 'handled' | 'pass' (fall through to the
    normal marketable fill)."""
    if not _cfg4("REV_ROE_ENABLED", False):
        return "pass"
    for r in _lad_all_recs(w):                       # remainder can no longer fill at target
        if r.get("status") in ("open", "new") and not _lad_cancel(exchange, sym, r):
            return "handled"                         # retry next cycle (stay READY)
    f, c = _lad_totals(w)
    if f > 0:
        res = _lad_sync_position(exchange, sym, w, open_pos_live, assets, f, c)
        if res == "flattened":
            w["roe_stat_done"] = True
            _rev_expire(w, "roe:unprotected")
            return "handled"
        pos = open_pos_live.get(sym)
        if pos is not None:
            pos["_provisional"] = False
            if _REV_STATE_FILE:
                _lv_save_state(_REV_STATE_FILE, open_pos_live)
        w["roe_confirmed"] = True
        w["entry"] = c / f
        _roe_stats_row(w, "confirmed")
        w["roe_stat_done"] = True
        w["status"] = "FILLED"
        log.info(f"✅ [ROE] {sym} CONFIRMED @ {c / f:.6f} "
                 f"(target {w['target']:.6f}) qty={f:.6f}")
        return "handled"
    _roe_stats_row(w, "confirmed_no_fill")
    w["roe_stat_done"] = True
    if str(_cfg4("REV_ROE_FALLBACK", "skip")) == "marketable":
        w["qp"] = None                               # normal marketable path takes over
        return "pass"
    _rev_expire(w, "roe:no_fill_skip")
    return "handled"


# ───────────────────────── backtest: option-cost estimator ─────────────────────────
_ROE_BT: Dict = {"n": 0, "no_touch": 0, "touched": 0, "confirmed": 0,
                 "aborted": 0, "ab_window": 0, "ab_fastfail": 0, "ab_sl": 0,
                 "loss_R": 0.0, "fee_R": 0.0, "lost_by_fastfail": 0,
                 "prov_dd_R": 0.0, "prov_dd_n": 0, "prov_dd_ge1": 0}


def _roe_bt_account(ad, sig, target0, cfg, first_main_ci, deadline_main_ci,
                    res) -> None:
    """Pure bookkeeping (never changes a backtest decision): for every touch
    that does NOT confirm, what would the ROE abort have cost - same rules
    the live ROE uses."""
    if ad.sub_highs is None or ad.sub_closes is None or ad.sub_per_main < 2:
        return
    action = sig.action
    sub_pm = int(ad.sub_per_main)
    start_main = sig.close_idx + 1
    end_main = min(deadline_main_ci, ad.sub_highs.shape[0])
    if end_main <= start_main:
        return
    sh = ad.sub_highs[start_main:end_main].reshape(-1)
    sl = ad.sub_lows[start_main:end_main].reshape(-1)
    sc = ad.sub_closes[start_main:end_main].reshape(-1)
    n = sh.size
    if n == 0:
        return
    tw = max(1, int(getattr(cfg, "REVERSAL_TOUCH_SUBBARS", 20)))
    bw = max(1, int(getattr(cfg, "REVERSAL_BOUNCE_SUBBARS", 4)))
    S = _ROE_BT
    S["n"] += 1
    tk = -1
    for k in range(min(tw, n)):
        if not np.isfinite(sl[k]) or not np.isfinite(sh[k]):
            continue
        if (action == "BUY" and sl[k] <= target0) or (
                action == "SELL" and sh[k] >= target0):
            tk = k
            break
    if tk < 0:
        S["no_touch"] += 1
        return
    sl_dist = abs(float(sig.price) - float(sig.sl))
    if sl_dist <= 0 or tk + 1 >= n:
        return
    S["touched"] += 1
    sign = 1.0 if action == "BUY" else -1.0
    sigma_bar = 0.01
    try:
        fi = int(sig.feat_idx)
        if 0 <= fi < len(ad.E_therm):
            _s = float(ad.E_therm[fi])
            if np.isfinite(_s) and _s > 1e-9:
                sigma_bar = _s
    except Exception:
        pass
    kappa = float(getattr(cfg, "REV_ABORT_KAPPA", 1.0))
    brk = target0 - sign * kappa * sigma_bar * target0     # fast-fail level

    def _broken(c):
        return (c < brk) if action == "BUY" else (c > brk)

    if res is not None:                                    # CONFIRMED trade
        S["confirmed"] += 1
        try:
            ek = (int(res[0]) - start_main) * sub_pm + int(
                _REV_ENTRY_SUB.get((str(sig.symbol), int(sig.close_idx)), 0))
        except Exception:
            ek = tk + 1
        ek = max(min(ek, n - 1), tk + 1)
        seg_low = sl[tk:ek + 1] if action == "BUY" else sh[tk:ek + 1]
        seg_low = seg_low[np.isfinite(seg_low)]
        if seg_low.size:
            exc = ((target0 - float(seg_low.min())) if action == "BUY"
                   else (float(seg_low.max()) - target0)) / sl_dist
            exc = max(exc, 0.0)
            S["prov_dd_R"] += exc
            S["prov_dd_n"] += 1
            S["prov_dd_ge1"] += 1 if exc >= 1.0 else 0
        for k in range(tk + 1, ek + 1):                    # winners the fast-fail would kill
            if np.isfinite(sc[k]) and _broken(sc[k]):
                S["lost_by_fastfail"] += 1
                break
        return
    k_end = min(tk + bw, n - 1)                            # window ends after bar tk+bw
    if k_end <= tk:
        return
    exit_k, why = k_end, "window"
    for k in range(tk + 1, k_end + 1):
        if np.isfinite(sc[k]) and _broken(sc[k]):
            exit_k, why = k, "fastfail"
            break
    sl_px = target0 - sign * sl_dist
    exit_px = float(sc[exit_k])
    for k in range(tk, exit_k + 1):
        lo = sl[k] if action == "BUY" else sh[k]
        if np.isfinite(lo) and ((action == "BUY" and lo <= sl_px)
                                or (action == "SELL" and lo >= sl_px)):
            exit_px, why = sl_px, "sl"
            break
    if not np.isfinite(exit_px):
        return
    loss = (target0 - exit_px) * sign                      # >0 = loss
    S["aborted"] += 1
    S["ab_" + ("fastfail" if why == "fastfail" else "sl" if why == "sl" else "window")] += 1
    S["loss_R"] += loss / sl_dist
    fee = (abs(float(getattr(CFG, "MAKER_FEE", 0.0002)))
           + float(getattr(CFG, "TAKER_FEE", 0.0005))) * target0
    S["fee_R"] += fee / sl_dist


def _roe_bt_report() -> None:
    S = _ROE_BT
    if S["n"] <= 0 or not getattr(CFG, "REV_OPT_REPORT", True):
        return
    t, cf, ab = S["touched"], S["confirmed"], S["aborted"]
    pc = cf / t * 100 if t else 0.0
    cost = S["loss_R"] + S["fee_R"]
    per_conf = cost / cf if cf else float("nan")
    pdn = max(S["prov_dd_n"], 1)
    print("\n" + "═" * 70)
    print("[ROE-Estimator] cost of obtaining the TARGET price live "
          "(resting order + abort)")
    print(f"  signals={S['n']}  touched={t} ({t / S['n'] * 100:.1f}%)  "
          f"confirmed={cf} (p_confirm={pc:.1f}%)  aborted={ab}")
    print(f"  aborts: window={S['ab_window']}  fast-fail={S['ab_fastfail']}  "
          f"sl={S['ab_sl']}")
    print(f"  abort loss = {S['loss_R']:.2f}R  fees = {S['fee_R']:.2f}R  "
          f"=> option cost = {cost:.2f}R  = {per_conf:.3f}R per CONFIRMED trade")
    print(f"  => the backtest's average R per trade must EXCEED "
          f"{per_conf:.3f}R for the target-fill result to survive live")
    print(f"  winners the fast-fail would have killed: {S['lost_by_fastfail']}  |  "
          f"provisional adverse excursion before confirm: "
          f"avg {S['prov_dd_R'] / pdn:.2f}R, >=1R in {S['prov_dd_ge1']} trades")
    print("═" * 70 + "\n")


_atexit4.register(_roe_bt_report)


# ═══════════════════════════════════════════════════════════════


def run_live(cfg, exchange):
    """
    محرك التداول الحي والـ Testnet عالي التردد (HFT):
    - يلتزم بميكانيكا التكميم والسببية المستمرة ومعدل استقصاء 5 ثوانٍ.
    - يقرأ مستشعر الأوج للتكامل الحركي (Action Integral) في الوقت الفعلي.
    - يطبق قانون القوة لـ بئر دريخليه (10$ لحماية رأس المال المجهري).
    """
    log.info(f"🔴 [{cfg.mode.upper()}] بدء التشغيل (State Machine v2)")
    
    # ══ [Analytics] init before live ══
    _analytics_init(cfg.mode, cfg)
    _analytics_write_manifest(cfg.mode, cfg)
    
    state_file = f"live_state_{cfg.mode}.json"
    open_pos_live: Dict[str, Dict] = {}

    # ══ [State] Load persistent positions ══
    if os.path.exists(state_file):
        try:
            with open(state_file) as f:
                open_pos_live = json.load(f)
            log.info(f"  [State] Restored {len(open_pos_live)} positions from {state_file}")

            # ══ [LIQ-BACKFILL] Ensure every loaded position has a Liq estimate ══
            _backfilled = 0
            for _sym_bf, _pos_bf in open_pos_live.items():
                if _pos_bf.get('liq_price_estimated') is None:
                    _est = _estimate_liq_for_position(_pos_bf)
                    if _est is not None:
                        _pos_bf['liq_price_estimated'] = _est
                        _backfilled += 1
            if _backfilled > 0:
                log.info(f"  [State] Backfilled liq_price_estimated for "
                         f"{_backfilled} positions (fallback MMR)")
        except Exception as e:
            log.warning(f"  [State] load failed: {e}")

    # ═══════════════════════════════════════════════════════════════
    # [BEEsc-MIGRATION] ترحيل آمن للصفقات القديمة التي أُغلقت BEEsc
    # خاطئ. يعيد TP الأصلي فقط إذا:
    #   1. MFE > guard (كانت رابحة سابقاً)
    #   2. السعر الحالي لم يصل إلى TP الأصلي بعد (آمن)
    # ═══════════════════════════════════════════════════════════════
    _besc_migrated = 0
    for _sym_mig, _pos_mig in list(open_pos_live.items()):
        if not _pos_mig.get('_be_esc_done', False):
            continue
        _orig_tp = _pos_mig.get('_be_orig_tp1')
        if _orig_tp is None or float(_orig_tp) <= 0:
            continue
        _entry_mig = float(_pos_mig.get('entry', 0) or 0)
        _sd0_mig = float(_pos_mig.get('sl_dist_initial', 0) or 0)
        if _entry_mig <= 0 or _sd0_mig <= 0:
            continue
        _hi_mig = float(_pos_mig.get('_hi', _entry_mig) or _entry_mig)
        _lo_mig = float(_pos_mig.get('_lo', _entry_mig) or _entry_mig)
        if _pos_mig.get('action') == 'BUY':
            _mfe_r_mig = (_hi_mig - _entry_mig) / _sd0_mig
        else:
            _mfe_r_mig = (_entry_mig - _lo_mig) / _sd0_mig
        _guard_mig = float(getattr(CFG, 'BREAKEVEN_ESCAPE_MFE_GUARD_R', 0.50))
        if _mfe_r_mig <= _guard_mig:
            continue  # BEEsc شرعي، احتفظ به
        # فحص أمان: السعر الحالي لم يصل TP الأصلي
        try:
            _tk_mig = exchange.fetch_ticker(_sym_mig)
            _p_mig = float(_tk_mig.get('last') or 0)
        except Exception:
            _p_mig = 0.0
        if _p_mig <= 0:
            log.debug(f"[BEEsc-Migration] {_sym_mig} skipped (no price)")
            continue
        if (_pos_mig.get('action') == 'BUY' and _p_mig >= float(_orig_tp)):
            log.info(f"[BEEsc-Migration] {_sym_mig} skipped "
                     f"(price {_p_mig:.6f} >= orig TP {_orig_tp:.6f})")
            continue
        if (_pos_mig.get('action') == 'SELL' and _p_mig <= float(_orig_tp)):
            log.info(f"[BEEsc-Migration] {_sym_mig} skipped "
                     f"(price {_p_mig:.6f} <= orig TP {_orig_tp:.6f})")
            continue
        _old_tp_mig = _pos_mig.get('tp1')
        _pos_mig['tp1'] = float(_orig_tp)
        _pos_mig['_be_esc_done'] = False
        _pos_mig.pop('_be_orig_tp1', None)
        _besc_migrated += 1
        log.info(
            f"[BEEsc-Migration] {_sym_mig} {_pos_mig.get('action')} "
            f"TP {_old_tp_mig} -> {_orig_tp} "
            f"(MFE={_mfe_r_mig:.2f}R>{_guard_mig}R, price={_p_mig:.6f})"
        )
        try:
            if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                _sync_protective_orders(exchange, _sym_mig, _pos_mig)
        except Exception as _e:
            log.warning(f"[BEEsc-Migration] {_sym_mig} sync: {_e}")
    if _besc_migrated > 0:
        log.info(f"[BEEsc-Migration] Migrated {_besc_migrated} positions")
        try:
            _lv_save_state(state_file, open_pos_live)
        except Exception:
            pass

    # ══ [State] Load persistent symbol metadata (leverage/margin/setup) ══
    load_symbol_meta(cfg.mode)
    # ══ [Pending] Load persisted pending orders ══
    load_pending_orders(cfg.mode)
    _load_live_consumed_signals(cfg.mode)
    # ══ [LiveRev] Load persisted reversal watchers ══
    load_reversal_watchers(cfg.mode)
    log.info(f"  [LiveRev] Active watchers: "
             f"{len(_REVERSAL_WATCHERS)}")

    # ══ [Watch] Load persisted watched signals ══
    load_watched_signals(cfg.mode)
    log.info(f"  [Watch] Active watched signals: {len(_WATCHED_SIGNALS)}")

    # ══ [LiveRev] [REV-FIX v1] startup recovery: stale/legacy watchers, orphan entry orders ══
    if getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
        try:
            _rev_startup_recover(exchange, open_pos_live)
        except Exception as _e:
            log.warning(f"[LiveRev] startup recovery failed: {_e}")

    _stale = _lv_pending_drop_stale(exchange, max_age_s=float(getattr(CFG, 'LIVE_PENDING_GRACE_S', 600.0)))
    if _stale > 0:
        log.info(f"[Pending] Dropped {_stale} stale entries on startup")
    log.info(f"  [Pending] Active pending orders: {len(_PENDING_ORDERS)}")

    # ══ [State] Initial reconciliation with exchange ══
    # [LV02] symbols=None -> full scan: positions on ANY symbol are found, adopted and protected
    open_pos_live = reconcile_state_machine(exchange, open_pos_live, None)
    for _pos_init in open_pos_live.values():
        _pos_init['_needs_restart_c1'] = True
    _LV_STATE['_post_restart_validated'] = (len(open_pos_live) == 0)
    log.info(f"  [State] After initial sync: {len(open_pos_live)} positions")
    try:
        _lv_startup_order_cleanup(exchange, open_pos_live, None)
    except Exception as _e:
        log.warning(f"[Startup-Cleanup] failed: {_e}")

    # ══ [LAYER 7] Ensure every restored position has fresh protective orders ══
    # [DUPLICATE-FIX] defer if pending exists — لأن الترقية ستضعها
    # بشكل صحيح، ووضعها الآن يسبب تكراراً على البورصة.
    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
        _prot_ok = 0
        _prot_fail = 0
        _prot_deferred = 0
        _prot_dropped_pending = 0
        for _sym_p, _pos_p in list(open_pos_live.items()):
            _pending_rec = _PENDING_ORDERS.get(_sym_p)
            if _pending_rec is not None:
                # جلب الحالة الحديثة
                _status = str(_pending_rec.get('status') or 'open')
                try:
                    _sweep_pending_once(exchange, _sym_p)
                    _pending_rec = _PENDING_ORDERS.get(_sym_p)
                    if _pending_rec is not None:
                        _status = str(_pending_rec.get('status') or 'open')
                except Exception as _e:
                    log.debug(f"[Prot] sweep {_sym_p} failed: {_e}")

                if _status == 'closed':
                    log.info(
                        f"[Prot] {_sym_p} pending already closed — "
                        f"dropping record, placing protection now"
                    )
                    _PENDING_ORDERS.pop(_sym_p, None)
                    _prot_dropped_pending += 1
                    # continue to place protection below
                else:
                    log.info(
                        f"[Prot] {_sym_p} pending status={_status} — "
                        f"deferring protective placement"
                    )
                    _prot_deferred += 1
                    continue

            _pos_p.pop('_prot_last_sl', None)
            _pos_p.pop('_prot_last_tp', None)
            try:
                if _place_protective_orders(exchange, _sym_p, _pos_p):
                    _pos_p['_prot_last_sl'] = float(_pos_p.get('sl') or 0)
                    _pos_p['_prot_last_tp'] = float(_pos_p.get('tp1') or 0)
                    _prot_ok += 1
                else:
                    _prot_fail += 1
            except Exception as _e:
                log.warning(f"[Prot] restore {_sym_p} failed: {_e}")
                _prot_fail += 1
        log.info(f"  [Prot] restored={_prot_ok} "
                 f"deferred={_prot_deferred} "
                 f"dropped={_prot_dropped_pending} "
                 f"failed={_prot_fail}")

    # ══ [RE-ENTRY COOLDOWN] track last exit time per symbol ══
    last_exit_time: Dict[str, float] = {}

    corr_cache: Dict = {}

    log.info("⏳ جلب الزمكان المالي التاريخي (هذه العملية تحدث مرة واحدة فقط)...")
    top_syms = scan_top_assets(exchange)

    # ══ [DATA-LENGTH-FIX] Live needs real history, not 60 days ══
    # Backtest uses 730 days; live used 60 → KMeans collapsed (H_train ≈ 0.2).
    # 365 days on 1h ≈ 8760 bars — enough for stable K=11 clustering.
    # Startup cost: ~5–8 minutes for 50 symbols. One-time only.
    _live_history_days = int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365))
    cached_data = fetch_all(top_syms, exchange, cfg.timeframe,
                        days=int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365)),
                        workers=5)

    # [ccxt 4.x FIX] Prefetch leverage tiers for all live symbols
    try:
        prefetch_all_leverage_tiers(exchange, list(cached_data.keys()))
    except Exception as _e:
        log.warning(f"[LevTiers] live prefetch failed: {_e}")

    # ══ [HELD SYMBOLS] Ensure open positions are always tracked ══
    _held = list(open_pos_live.keys())
    _missing = [s for s in _held if s not in top_syms]
    if _missing:
        log.info(f"[State] {len(_missing)} held symbols not in universe — adding")
        top_syms = list(top_syms) + _missing
        _extra_data = fetch_all(_missing, exchange, cfg.timeframe, days=_live_history_days, workers=3)
        cached_data.update(_extra_data)
        log.info(f"[State] Added: {_missing}")

    last_scan_time = time.time()
    peak_cap_live = cfg.INITIAL_CAPITAL    
    # ══ [Cap persistence] last known good cap_live ══
    _last_known_cap = float(cfg.INITIAL_CAPITAL)
    if not cached_data:
        log.error("فشل في تحميل التاريخ الأولي، تأكد من الاتصال بالأنترنت.")
        return


    log.info("🚀 تم بناء الذاكرة التاريخية. بدء حلقة التداول اللحظي...")

    loop_iter = 0
    while True:
        try:
            t0 = time.time()
            # ══ [REV-FIX v2] hourly time sync / 6-hourly markets reload ══
            try:
                _live_housekeeping(exchange, open_pos_live)
            except Exception as _e:
                log.warning(f"[Housekeeping] failed: {_e}")
            # ══ [RateLimit] periodic report ══
            _rate_report()
            # ══ [MFAL] periodic stats ══
            _mfal_log_stats()
            # ══ [KILL SWITCH] check every cycle ══
            if getattr(CFG, 'KILL_SWITCH_ENABLED', True):
                # File-based HMAC trigger
                _should_kill, _kill_reason = _kill_switch_check_file(
                    CFG.KILL_SWITCH_FILE, CFG.KILL_SWITCH_SECRET
                )
                if _should_kill:
                    _kill_switch_trigger(_kill_reason, exchange,
                                          open_pos_live, state_file)
                    return
                # Automatic triggers (drawdown etc.)
                _auto_kill, _auto_reason = _kill_switch_check_auto(
                    cap_live=cap_live if 'cap_live' in dir() else cfg.INITIAL_CAPITAL,
                    cap_peak=peak_cap_live,
                    daily_loss=0.0,
                    consec_losses=0,
                )
                if _auto_kill:
                    _kill_switch_trigger(_auto_reason, exchange,
                                          open_pos_live, state_file)
                    return
            loop_iter += 1
            _LV_STATE['recon_immediate'] = False

            # ══ [WATCH-THEN-TRIGGER] Check watched signals ══
            try:
                monitor_watch_signals(
                    exchange, open_pos_live,
                    assets=assets if 'assets' in dir() else None,
                    loop_iter=loop_iter
                )
            except Exception as _e:
                log.warning(f"[Watch] monitor error: {_e}")


            # ══ [Pending] Sweep pending orders every cycle ══
            # [Sing-Timing] نمرّر assets ليتمكن الفحص من قراءة الرنين الحالي.
            try:
                monitor_pending_orders(
                    exchange, open_pos_live, loop_iter,
                    assets=assets if 'assets' in dir() else None
                )
            except Exception as _e:
                log.warning(f"[Pending] monitor error: {_e}")
            try:
                monitor_reversal_watchers(
                    exchange, open_pos_live,
                    assets=assets if 'assets' in dir() else None,
                    cap_now=(cap_live if 'cap_live' in dir() else None),
                    corr_cache=(corr_cache if 'corr_cache' in dir() else None)
                )
            except Exception as _e:
                log.warning(f"[LiveRev] monitor error: {_e}")
            
            # ══ [ReconcileMeta] verify symbol metadata rarely ══
            # [PERF-FIX] 1) Init to NOW (was 0.0 → ran immediately on first loop
            #              with 50 symbols = 100 API calls = 30-60s freeze)
            #            2) Only held symbols
            #            3) Every 6 hours (was 30 min)
            if not hasattr(run_live, '_last_meta_reconcile'):
                run_live._last_meta_reconcile = time.time()
            _meta_syms = list(set(open_pos_live.keys())
                              | set(_PENDING_ORDERS.keys()))
            if (_meta_syms
                    and time.time() - run_live._last_meta_reconcile > 21600):
                try:
                    reconcile_symbol_meta(exchange, _meta_syms)
                except Exception as e:
                    log.warning(f"[ReconcileMeta] failed: {e}")
                run_live._last_meta_reconcile = time.time()

            # تحديث دوري لقائمة الأزواج لتجنب جمود السيولة
            # [REV-FIX v2] background refresh + atomic swap (no multi-minute blackout)
            if getattr(CFG, 'REV_UNIV_BACKGROUND', True):
                _UNIV.maybe_start(exchange, cfg, open_pos_live, last_scan_time)
                _uswap = _UNIV.poll(open_pos_live, cached_data)
                if _uswap is not None:
                    top_syms, cached_data = _uswap
                    last_scan_time = time.time()
                    corr_cache.clear()
            elif time.time() - last_scan_time > 4 * 3600:
                log.info("🔄 تحديث قائمة الأصول ومزامنة التاريخ العميق...")
                _new_syms = scan_top_assets(exchange)
                # Preserve held symbols
                _held_now = list(open_pos_live.keys())
                _add_back = [s for s in _held_now if s not in _new_syms]
                if _add_back:
                    log.info(f"[State] Preserving {len(_add_back)} held symbols: {_add_back}")
                    _new_syms = list(_new_syms) + _add_back
                top_syms = _new_syms
                cached_data = fetch_all(top_syms, exchange, cfg.timeframe,
                        days=int(getattr(CFG, 'LIVE_HISTORY_DAYS', 365)),
                        workers=5)
                last_scan_time = time.time()
                corr_cache.clear()

            try:
                bal = exchange.fetch_balance()
                # ══ [LIVE-CAPITAL] استخدم LIVE_TRADING_CAPITAL إن كان مضبوطاً.
                _bal_free = float(bal['USDT'].get('free') or 0)
                _bal_total = float(bal['USDT'].get('total') or 0)
                _fixed_cap = float(getattr(CFG, 'LIVE_TRADING_CAPITAL', 0.0))
                if _fixed_cap > 0:
                    cap_live = _fixed_cap
                else:
                    # [LV03] backtest capital = realized equity. free margin shrinks with every
                    # open position and faked a drawdown (and a smaller size) in live.
                    if str(getattr(CFG, 'LIVE_CAP_BASIS', 'wallet')) == 'free':
                        cap_live = _bal_free
                    else:
                        cap_live = _lv_wallet_usdt(bal, fallback=_bal_free)
                _LV_STATE['free'] = _bal_free
                _LV_STATE['bal_ok'] = True
                _last_known_cap = cap_live
                # [FIX-C5] Track wallet separately for peak
                _wallet_now = _bal_total if _bal_total > 0 else _bal_free
                _LV_STATE['_wallet_now'] = _wallet_now
                # [FIX-C5] Warn if --live-capital > wallet
                if _fixed_cap > 0 and _bal_total > 0 and _fixed_cap > _bal_total * 1.1:
                    log.warning(f"[FIX-C5] --live-capital (${_fixed_cap:.2f}) > wallet (${_bal_total:.2f}) x1.1 — over-risk!")
            except Exception as e:
                log.warning(f"[Balance] fetch failed: {e}; "
                            f"using last known ${_last_known_cap:.2f}")
                cap_live = _last_known_cap

            # [FIX-C5] Peak uses wallet basis (not fixed cap_live)
            _pk_basis = float(_LV_STATE.get('_wallet_now', cap_live))
            if _pk_basis <= 0:
                _pk_basis = cap_live
            if _LV_STATE.get('bal_ok') and not _LV_STATE.get('peak_init'):
                peak_cap_live = max(_lv_load_peak(cfg.mode), _pk_basis)
                _LV_STATE['peak_init'] = True
                _lv_save_peak(cfg.mode, peak_cap_live)
            _lv_pk_prev = peak_cap_live
            peak_cap_live = max(peak_cap_live, _pk_basis)
            if _LV_STATE.get('peak_init') and peak_cap_live > _lv_pk_prev + 1e-9:
                _lv_save_peak(cfg.mode, peak_cap_live)
            # [PERF-FIX] كان int(time.time()/60)%5 ينفَّذ لكل دورة داخل الدقيقة
            if not hasattr(run_live, '_last_pos_reconcile'):
                run_live._last_pos_reconcile = time.time()
            if (time.time() - run_live._last_pos_reconcile > 1800
                    and len(open_pos_live) > 0):
                try:
                    open_pos_live = reconcile_positions(exchange, open_pos_live)
                except Exception as _e:
                    log.warning(f"[Reconcile] positions failed: {_e}")
                run_live._last_pos_reconcile = time.time()
            assets = {}
            # ══ [LIVE CACHE] track last_closed per symbol ══
            _current_last_closed: Dict[str, int] = {}

            _tf_sec_local = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
            _smart = getattr(CFG, 'SMART_OHLCV_ENABLED', True)
            _ohlcv_fetched = 0
            _ohlcv_skipped = 0

            # ══ [PERF-FIX] Two-phase: serial OHLCV + parallel process_asset ══
            # Phase 1 (serial): rate-limited OHLCV fetch + cache lookups.
            #   The exchange throttles, so parallelizing this adds no value.
            #   Fast: ~200ms per symbol even on cache miss.
            # Phase 2 (parallel): process_asset for all cache misses.
            #   This is 95% of the block (KMeans + kernels). sklearn KMeans
            #   releases the GIL → 3-4x speedup with 4 workers.
            _to_retrain = []
            _need_fetch_syms = []
            for sym in top_syms:
                if sym not in cached_data: continue
                if _smart and not _needs_ohlcv_refresh(cached_data[sym], _tf_sec_local):
                    _ohlcv_skipped += 1
                    _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)
                    _current_last_closed[sym] = _lc_ts
                    ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)
                    if ad is not None:
                        assets[sym] = ad
                        continue
                    if _degenerate_get(sym, cfg.timeframe, _lc_ts):
                        continue
                    if _degenerate_banned(sym):
                        continue
                    _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
                    if len(cached_data[sym]) < _min_bars:
                        log.debug(f"[Warmup] {sym} has "
                                  f"{len(cached_data[sym])} bars "
                                  f"(< {_min_bars}) — skip")
                        continue
                    _to_retrain.append((sym, _lc_ts))
                else:
                    _need_fetch_syms.append(sym)

            # ══ [PHASE 1] Parallel OHLCV fetch on candle-close cycles ══
            if _need_fetch_syms:
                _t_oh = time.time()
                _fetched_map = {}
                _par_ohlcv = bool(getattr(CFG, 'LIVE_PARALLEL_OHLCV', True))
                _oh_workers = min(
                    max(1, int(getattr(CFG, 'LIVE_OHLCV_WORKERS', 8))),
                    len(_need_fetch_syms),
                ) if _par_ohlcv else 1

                def _fetch_sym_ohlcv(_s):
                    try:
                        _nc = _live_fetch_candles(
                            exchange, _s, cfg.timeframe, cached_data[_s], _tf_sec_local
                        )
                        return (_s, _nc, None)
                    except Exception as _fe:
                        return (_s, None, _fe)

                if _oh_workers > 1:
                    with ThreadPoolExecutor(max_workers=_oh_workers) as _ox:
                        for _res in _ox.map(_fetch_sym_ohlcv, _need_fetch_syms):
                            _fetched_map[_res[0]] = (_res[1], _res[2])
                else:
                    for _s in _need_fetch_syms:
                        _r = _fetch_sym_ohlcv(_s)
                        _fetched_map[_r[0]] = (_r[1], _r[2])

                _defer_heal = (len(_need_fetch_syms) > 10)
                _keep = int(getattr(CFG, 'LIVE_TAIL_BARS', 8000))
                _min_bars = int(getattr(CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
                for sym in _need_fetch_syms:
                    new_candles, _ferr = _fetched_map.get(sym, (None, None))
                    if _ferr is not None or not new_candles:
                        if _ferr is not None:
                            log.warning(f"فشل التحديث اللحظي لـ {sym}: {_ferr}")
                        continue
                    try:
                        _ohlcv_fetched += 1
                        df_new = pd.DataFrame(new_candles, columns=['ts','Open','High','Low','Close','Volume'])
                        df_new['ts'] = pd.to_datetime(df_new['ts'], unit='ms', utc=True)
                        df_new = df_new.set_index('ts').astype(float)
                        df_combined = pd.concat([cached_data[sym], df_new])
                        cached_data[sym] = (df_combined[
                            ~df_combined.index.duplicated(keep='last')
                        ].sort_index().tail(_keep))
                        if not _defer_heal:
                            cached_data[sym] = _live_heal_gaps(
                                exchange, sym, cfg.timeframe, cached_data[sym], _tf_sec_local)

                        _lc_ts = _last_closed_bar_ts(cached_data[sym], _tf_sec_local)
                        _current_last_closed[sym] = _lc_ts

                        ad = _live_cache_get(sym, cfg.timeframe, _lc_ts)
                        if ad is not None:
                            assets[sym] = ad
                            continue
                        if _degenerate_get(sym, cfg.timeframe, _lc_ts):
                            continue
                        if _degenerate_banned(sym):
                            log.debug(f"[Degenerate-Ban] {sym} skipped "
                                      f"(streak={_DEGENERATE_STREAK.get(sym, 0)})")
                            continue
                        if len(cached_data[sym]) < _min_bars:
                            log.debug(f"[Warmup] {sym} has "
                                      f"{len(cached_data[sym])} bars "
                                      f"(< {_min_bars}) — skip")
                            continue
                        _to_retrain.append((sym, _lc_ts))
                    except Exception as e:
                        log.warning(f"فشل التحديث اللحظي لـ {sym}: {e}")
                if len(_need_fetch_syms) > 5:
                    log.info(f"[ParallelOHLCV] {_ohlcv_fetched}/{len(_need_fetch_syms)} "
                             f"fetched in {time.time()-_t_oh:.2f}s (workers={_oh_workers})")

            # ══ [PHASE 2] Parallel retrain with KMeans model reuse ══
            if _to_retrain:
                _use_par = bool(getattr(CFG, 'LIVE_PARALLEL_RETRAIN', True))
                _cpu_n = os.cpu_count() or 4
                _max_w = max(
                    int(getattr(CFG, 'LIVE_PARALLEL_WORKERS', 4)),
                    min(12, _cpu_n),
                )
                _n_w = min(_max_w, len(_to_retrain)) if _use_par else 1
                _km_ttl = float(getattr(CFG, 'LIVE_KM_CACHE_HOURS', 12.0)) * 3600.0
                _now_km = time.time()
                _km_snap = {}
                for _s, _ in _to_retrain:
                    _ke = _LIVE_KM_CACHE.get(_s)
                    if _ke is not None and (_now_km - float(_ke.get('ts', 0.0))) < _km_ttl:
                        _km_snap[_s] = _ke.get('km')

                def _run_retrain_one(_sym, _df_s, _km_cached):
                    _used_cached = False
                    if _km_cached is not None:
                        _ad = process_asset(
                            _sym, _df_s,
                            km_ext=_km_cached,
                            current_capital=cap_live,
                        )
                        if _ad is not None:
                            _used_cached = True
                            return _ad, _used_cached
                    _ad = process_asset(
                        _sym, _df_s,
                        current_capital=cap_live,
                    )
                    return _ad, False

                if _n_w > 1:
                    _t_rt = time.time()
                    _cache_snap = {s: cached_data[s] for s, _ in _to_retrain}

                    def _do_retrain(_sym, _lc_ts):
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, _cache_snap[_sym], _km_snap.get(_sym)
                            )
                            return (_sym, _lc_ts, _ad, _used_c, None)
                        except Exception as _e:
                            return (_sym, _lc_ts, None, False, str(_e))

                    log.info(f"[ParallelRetrain] {len(_to_retrain)} "
                             f"symbols, {_n_w} workers (km_cached={len(_km_snap)})")
                    with ThreadPoolExecutor(max_workers=_n_w) as _ex:
                        _futs = [_ex.submit(_do_retrain, s, lc)
                                 for s, lc in _to_retrain]
                        for _f in as_completed(_futs):
                            _live_keepalive(exchange, open_pos_live, assets,
                                            cap_live, corr_cache)
                            try:
                                _sym, _lc_ts, _ad, _used_c, _err = _f.result()
                            except Exception as _e:
                                log.warning(
                                    f"[ParallelRetrain] future failed: {_e}")
                                continue
                            if _err:
                                log.warning(
                                    f"[ParallelRetrain] {_sym}: {_err}")
                                continue
                            if _ad is not None:
                                _live_cache_put(_sym, cfg.timeframe,
                                                _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[_sym] = {
                                        'km': _ad.km,
                                        'k': int(_ad.dynamic_k),
                                        'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, cfg.timeframe, _lc_ts)
                    _el = time.time() - _t_rt
                    log.info(f"[ParallelRetrain] done in {_el:.1f}s "
                             f"({_el/max(len(_to_retrain),1):.2f}s/sym)")
                else:
                    for _sym, _lc_ts in _to_retrain:
                        _live_keepalive(exchange, open_pos_live, assets,
                                        cap_live, corr_cache)
                        try:
                            _ad, _used_c = _run_retrain_one(
                                _sym, cached_data[_sym], _km_snap.get(_sym)
                            )
                            if _ad is not None:
                                _live_cache_put(_sym, cfg.timeframe,
                                                _lc_ts, _ad)
                                if not _used_c and getattr(_ad, 'km', None) is not None:
                                    _LIVE_KM_CACHE[_sym] = {
                                        'km': _ad.km,
                                        'k': int(_ad.dynamic_k),
                                        'ts': time.time(),
                                    }
                                _DEGENERATE_STREAK.pop(_sym, None)
                                assets[_sym] = _ad
                            else:
                                _degenerate_put(_sym, cfg.timeframe, _lc_ts)
                        except Exception as _e:
                            log.warning(f"فشل retrain {_sym}: {_e}")

            # ══ [DIAG] Loudly report when assets ends up empty ══
            # Helps debug the "pool too small" cascade in one line.
            if (not assets) and top_syms:
                _diag_now = time.time()
                _diag_last = getattr(run_live, '_last_empty_diag_ts', 0.0)
                if _diag_now - _diag_last >= 300.0:
                    run_live._last_empty_diag_ts = _diag_now
                    _n_cached = sum(
                        1 for s in top_syms if s in cached_data)
                    _n_min = int(getattr(
                        CFG, 'LIVE_MIN_BARS_FOR_PROCESS', 2000))
                    _n_small = sum(
                        1 for s in top_syms
                        if s in cached_data
                        and len(cached_data[s]) < _n_min
                    )
                    _n_deg = len(_DEGENERATE_CACHE)
                    log.critical(
                        f"[DIAG] assets empty for {len(top_syms)} symbols "
                        f"(cached={_n_cached}, too_small={_n_small}, "
                        f"min_needed={_n_min}, degenerate_marked={_n_deg}). "
                        f"Likely cause: process_asset returned None. "
                        f"Check 'K-Fallback' lines above."
                    )

            # ══ [LIVE CACHE] prune stale + report stats ══
            if _current_last_closed:
                _removed = _live_cache_prune_stale(_current_last_closed)
                if _removed > 0:
                    log.debug(f"[LiveCache] pruned {_removed} stale entries")
                _live_cache_log_stats()

            if not corr_cache: 
                corr_cache = precompute_correlations(assets)

            _LV_ASSETS.clear()
            _LV_ASSETS.update(assets)
            # [FIX-C1/C3] Post-restart validation (ONLY for startup-restored positions)
            for _sym_v, _pos_v in list(open_pos_live.items()):
                if not _pos_v.get('_needs_restart_c1', False):
                    continue
                _ad_v = assets.get(_sym_v)
                if _ad_v is None:
                    continue
                _pos_v.pop('_needs_restart_c1', None)
                try:
                    _ts_v = float(_pos_v.get('entry_ts', 0) or 0)
                    _entry_v = float(_pos_v.get('entry', 0) or 0)
                    if _ts_v <= 0 or _entry_v <= 0:
                        continue
                    _tidx_v = pd.DatetimeIndex(_ad_v.timestamps)
                    _t_entry_v = pd.Timestamp(_ts_v, unit='s', tz='UTC')
                    if _tidx_v.tz is None:
                        _t_entry_v = _t_entry_v.tz_localize(None)
                    # Strictly bars that opened AFTER entry_ts (never pre-entry candles)
                    _post_ci = int(_tidx_v.searchsorted(_t_entry_v, side='right'))
                    _ci_old = int(_pos_v.get('_entry_ci', -1))
                    _entry_bar_ci = max(0, min(_post_ci - 1, len(_ad_v.closes) - 1))
                    if _ci_old < 0 or _ci_old >= len(_ad_v.closes):
                        _pos_v['_entry_ci'] = _entry_bar_ci
                        log.warning(f"[FIX-C3] {_sym_v} _entry_ci {_ci_old} -> {_entry_bar_ci}")
                    if _post_ci < len(_ad_v.closes):
                        _action_v = str(_pos_v.get('action', 'BUY'))
                        _hi_r = float(np.max(_ad_v.highs[_post_ci:]))
                        _lo_r = float(np.min(_ad_v.lows[_post_ci:]))
                        if _action_v == 'BUY':
                            _old_pk = float(_pos_v.get('peak_price') or _entry_v)
                            _new_pk = max(_old_pk, _hi_r)
                            if _new_pk > _old_pk:
                                log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                _pos_v['peak_price'] = _new_pk
                            _pos_v['_hi'] = max(float(_pos_v.get('_hi') or _entry_v), _hi_r)
                            _pos_v['_lo'] = min(float(_pos_v.get('_lo') or _entry_v), _lo_r)
                        else:
                            _old_pk = float(_pos_v.get('peak_price') or _entry_v)
                            _new_pk = min(_old_pk, _lo_r)
                            if _new_pk < _old_pk:
                                log.info(f"[FIX-C1] {_sym_v} peak {_old_pk:.6f} -> {_new_pk:.6f}")
                                _pos_v['peak_price'] = _new_pk
                            _pos_v['_lo'] = min(float(_pos_v.get('_lo') or _entry_v), _lo_r)
                            _pos_v['_hi'] = max(float(_pos_v.get('_hi') or _entry_v), _hi_r)
                except Exception as _e_v:
                    log.debug(f"[FIX-C1] {_sym_v} reconstruct failed: {_e_v}")
            # 1. مراقبة وإغلاق المراكز الحية
            for sym in list(open_pos_live.keys()):
                pos = open_pos_live[sym]

                # ══ [MON-FALLBACK] Monitor even if `ad` unavailable ══
                # Physics-based exits (Apex, Topo-Div) require `ad`.
                # SL/TP/Liq/MaxHold/Trailing work without it (ticker only).
                ad = assets.get(sym)

                # ══ [LAYER 4] Always prefer live ticker for SL/TP/Liq ══
                # ad.closes[-1] is only refreshed when a new bar opens.
                # On 15m/1h/4h, it can be stale for many minutes. The ticker
                # is fresh every poll. Cost: weight 2 per symbol per cycle.
                price = None
                _live_src = "none"
                if getattr(CFG, 'LIVE_PRICE_ENABLED', True):
                    try:
                        _tk = exchange.fetch_ticker(sym)
                        _rate_record(float(getattr(CFG,
                            'LIVE_PRICE_RATE_WEIGHT', 2.0)))
                        _p = float(_tk.get('last') or 0)
                        if _p > 0:
                            price = _p
                            _live_src = "ticker"
                    except Exception as _e:
                        log.debug(f"[LivePrice] {sym} ticker failed: {_e}")

                # Fallback: stale close from ad if ticker failed
                if (price is None
                        and getattr(CFG, 'LIVE_PRICE_FALLBACK_TO_STALE', True)
                        and ad is not None):
                    try:
                        price = float(ad.closes[-1])
                        _live_src = "stale_close"
                    except Exception:
                        price = None

                if price is None or price <= 0:
                    log.debug(f"[LivePrice] {sym} no price source — skip")
                    continue

                # fi is only needed for physics-based checks
                # [APEX-PARITY] Use last CLOSED bar, not the forming bar.
                # Backtest uses ad.closes[cidx] (a closed bar), so live
                # must match. len(ad.score)-1 = forming bar; -2 = last closed.
                fi = (len(ad.score) - 2) if ad is not None else -1
                entry_ts = pos.get('entry_ts', 0)      # [LV05/N2] always defined before use
                if _lv_manage_position(exchange, sym, pos, price, ad, state_file,
                                       open_pos_live, last_exit_time) == 'closed':
                    continue

                # Helper: closed bar opened strictly after position entry_ts
                _bar_post_entry = False
                if ad is not None and entry_ts > 0 and 0 <= (len(ad.closes) - 2) < len(ad.timestamps):
                    try:
                        _bts = pd.Timestamp(ad.timestamps[len(ad.closes) - 2])
                        if _bts.tz is None:
                            _bts = _bts.tz_localize('UTC')
                        _bar_post_entry = (float(_bts.timestamp()) > float(entry_ts))
                    except Exception:
                        _bar_post_entry = False

                # ══ [BREAKEVEN ESCAPE — Price Trigger — Live] ══
                _be_live_in_loss = (
                    (pos['action'] == 'BUY' and float(price) < float(pos['entry']))
                    or (pos['action'] == 'SELL' and float(price) > float(pos['entry']))
                )
                if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                        and _bar_post_entry
                        and _be_live_in_loss
                        and not pos.get('_be_esc_done', False)
                        and not pos.get('_signal_sl_above_beesc', False)
                        and float(pos.get('sl_dist_initial', 0)) > 0):
                    _sl_d0_be = float(pos['sl_dist_initial'])
                    _ci_now_be = max(0, len(ad.closes) - 2)
                    # [PARITY] use last CLOSED bar close to match backtest.
                    # Ticker would trigger BEEsc more often than backtest.
                    _be_price = float(ad.closes[_ci_now_be])
                    _be_trig, _be_rsn = _should_breakeven_escape(
                        ad, _ci_now_be, _be_price,
                        pos['action'], float(pos['entry']),
                        _sl_d0_be, sig_opp=None,
                        pos=pos,   # ← يُمكّن MFE-guard من _hi/_lo
                    )
                    if _be_trig:
                        _tp_new_be = _apply_breakeven_escape(
                            pos['action'], float(pos['entry']), _sl_d0_be,
                            float(pos['tp1']),
                            bool(pos.get('_partial_taken', False))
                        )
                        if _tp_new_be is not None:
                            _old_tp_be = float(pos['tp1'])
                            pos['tp1'] = _tp_new_be
                            pos['_be_esc_done'] = True
                            pos['_be_orig_tp1'] = _old_tp_be
                            if pos['action'] == "BUY":
                                pos['_be_low'] = float(price)
                            else:
                                pos['_be_high'] = float(price)
                            log.info(
                                f"[BEEsc-LV] {sym} {pos['action']} "
                                f"TP {_old_tp_be:.6f} → {_tp_new_be:.6f} "
                                f"({_be_rsn})"
                            )
                            try:
                                if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                    _sync_protective_orders(exchange, sym, pos)
                            except Exception as _e:
                                log.debug(f"[BEEsc-LV] {sym} prot sync: {_e}")
                            try:
                                _lv_save_state(state_file, open_pos_live)
                            except Exception:
                                pass

                # ══ [BEEsc-CANCEL-Live] track extremes + cancel ══
                # [BEEsc-Cancel-Close] Optional close-only (no ticker)
                # [BEEsc-Cancel-SR] Optional S/R intact check
                if (pos.get('_be_esc_done', False)
                        and not pos.get('_be_cancelled', False)
                        and float(getattr(CFG, 'BREAKEVEN_ESCAPE_CANCEL_KAPPA', 0.0)) > 0
                        and '_be_orig_tp1' in pos):
                    try:
                        _be_use_close = bool(getattr(
                            CFG, 'BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY', False))
                        _be_sr_check = bool(getattr(
                            CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_CHECK', False))
                        _be_sr_ok = True
                        _be_ci = (len(ad.closes) - 2) if ad is not None else -1
                        if _be_sr_check and ad is not None and _be_ci > 0:
                            _be_lb = int(getattr(
                                CFG, 'BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK', 60))
                            _be_swing = _find_recent_swing(
                                ad, max(0, _be_ci - _be_lb), _be_ci, pos['action'])
                            if _be_swing is not None:
                                _be_close_now = float(ad.closes[_be_ci])
                                if (pos['action'] == 'BUY'
                                        and _be_close_now < _be_swing):
                                    _be_sr_ok = False
                                    log.debug(
                                        f"[BEEsc-Cancel-SR] {sym} "
                                        f"BUY skip: support broken "
                                        f"close={_be_close_now:.6f}<"
                                        f"swing={_be_swing:.6f}")
                                elif (pos['action'] == 'SELL'
                                        and _be_close_now > _be_swing):
                                    _be_sr_ok = False
                                    log.debug(
                                        f"[BEEsc-Cancel-SR] {sym} "
                                        f"SELL skip: resistance broken "
                                        f"close={_be_close_now:.6f}>"
                                        f"swing={_be_swing:.6f}")
                        if _be_sr_ok:
                            _sigma_c = 0.01
                            if ad is not None:
                                _fi_c = (len(ad.closes) - 2 - ad.feat_start)
                                if 0 <= _fi_c < len(ad.E_therm):
                                    _sigma_c = float(ad.E_therm[_fi_c])
                            if not np.isfinite(_sigma_c) or _sigma_c <= 1e-9:
                                _sigma_c = 0.01
                            _kappa_c = float(CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA)
                            _thr_c = _kappa_c * _sigma_c * float(pos['entry'])
                            if _be_use_close and ad is not None and _be_ci > 0:
                                _be_price_c = float(ad.closes[_be_ci])
                            else:
                                _be_price_c = float(price)
                            if pos['action'] == "BUY":
                                _low_c = min(
                                    float(pos.get('_be_low', float(pos['entry']))),
                                    _be_price_c,
                                )
                                pos['_be_low'] = _low_c
                                _bounce_c = _be_price_c - _low_c
                                if _bounce_c >= _thr_c:
                                    _restore_c = float(pos['_be_orig_tp1'])
                                    pos['tp1'] = _restore_c
                                    pos['_be_cancelled'] = True
                                    log.info(
                                        f"[BEEsc-Cancel-LV] {sym} BUY "
                                        f"bounce={_bounce_c:.6f} ≥ "
                                        f"{_thr_c:.6f} → TP restored to "
                                        f"{_restore_c:.6f} "
                                        f"(mode={'close' if _be_use_close else 'ticker'})"
                                    )
                                    try:
                                        if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                            _sync_protective_orders(exchange, sym, pos)
                                    except Exception:
                                        pass
                                    try:
                                        _lv_save_state(state_file, open_pos_live)
                                    except Exception:
                                        pass
                            else:
                                _high_c = max(
                                    float(pos.get('_be_high', float(pos['entry']))),
                                    _be_price_c,
                                )
                                pos['_be_high'] = _high_c
                                _bounce_c = _high_c - _be_price_c
                                if _bounce_c >= _thr_c:
                                    _restore_c = float(pos['_be_orig_tp1'])
                                    pos['tp1'] = _restore_c
                                    pos['_be_cancelled'] = True
                                    log.info(
                                        f"[BEEsc-Cancel-LV] {sym} SELL "
                                        f"bounce={_bounce_c:.6f} ≥ "
                                        f"{_thr_c:.6f} → TP restored to "
                                        f"{_restore_c:.6f} "
                                        f"(mode={'close' if _be_use_close else 'ticker'})"
                                    )
                                    try:
                                        if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                            _sync_protective_orders(exchange, sym, pos)
                                    except Exception:
                                        pass
                                    try:
                                        _lv_save_state(state_file, open_pos_live)
                                    except Exception:
                                        pass
                    except Exception as _e_c:
                        log.debug(f"[BEEsc-Cancel-LV] {sym}: {_e_c}")

                ex = False
                rsn = ""

                # ── Physics-based exits (require ad & strictly post-entry closed bar) ──
                # [APEX-PARITY] Physics checks use the CLOSED bar's price
                # to match the backtest exactly. SL/TP/Liq still use the
                # live ticker (price) — only Apex/TopoDiv need parity.
                if ad is not None and _bar_post_entry:
                    _apex_ci = fi + ad.feat_start
                    _apex_price = (float(ad.closes[_apex_ci])
                                   if 0 <= _apex_ci < len(ad.closes)
                                   else float(price))
                    # Apex
                    is_apex, apex_rsn = False, ""
                    if getattr(CFG, 'APEX_ENABLED', True):
                        is_apex, apex_rsn = check_thermodynamic_apex(
                            pos['action'], pos['entry'], _apex_price, ad, fi
                        )
                    if is_apex:
                        ex = True; rsn = apex_rsn

                    # Topo-Div (single check, post-entry bar only)
                    if not ex and fi > 0:
                        div_t = (ad.V[fi] - ad.V[fi-1]) / (ad.V[fi-1] + 1e-12)
                        if div_t > cfg.TOPO_DIV_THRESHOLD and ad.dH[fi] > 0:
                            ex = True; rsn = f"Topo-Div({div_t:.3f})"

                # ── MaxHold ──
                if not ex:
                    entry_ts = pos.get('entry_ts', 0)
                    if entry_ts > 0:
                        tf_sec = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        bars_held = (time.time() - entry_ts) / tf_sec
                        if bars_held > effective_bars(cfg.MAX_HOLD_BARS):
                            ex = True
                            rsn = f"MaxHold({int(bars_held)}bars)"

                # ── [FIX 3] Time-based kill ──
                if (not ex
                        and getattr(CFG, 'TIME_KILL_ENABLED', False)
                        and entry_ts > 0):
                    _tk_bars = effective_bars(int(getattr(CFG, 'TIME_KILL_BARS', 10)))
                    _bars_now = (time.time() - entry_ts) / (
                        CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600)
                    if _bars_now >= _tk_bars:
                        _entry_px = float(pos['entry'])
                        _sl_d0 = float(pos.get('sl_dist_initial', 0) or 0)
                        if _sl_d0 > 0 and _entry_px > 0:
                            if pos['action'] == "BUY":
                                _pnl_f = (price - _entry_px) / _entry_px
                            else:
                                _pnl_f = (_entry_px - price) / _entry_px
                            _sl_f0 = _sl_d0 / _entry_px
                            _r_now = _pnl_f / _sl_f0 if _sl_f0 > 0 else 0.0
                            _min_r = float(getattr(CFG, 'TIME_KILL_MIN_R', 0.5))
                            if _r_now < _min_r:
                                ex = True
                                rsn = f"TimeKill({_r_now:.2f}R)"

                # ── Trailing SL (dynamic σ-scaled) ──
                # [GATE] يُشغّل Trailing فقط إذا كان TRAIL_ENABLED=True.
                # [SUB-BAR-GATE] عند TRAIL_USE_SUBBARS_ONLY=True:
                #   • SL يُحدَّث فقط عند إغلاق sub-bar جديد
                #   • peak يُحسب من _hi/_lo (sub-bar) فقط، بلا ticker
                #   • مطابق تماماً لسلوك الـ backtest
                if not ex and getattr(CFG, 'TRAIL_ENABLED', True):
                    _use_subbars_trail = bool(getattr(
                        CFG, 'TRAIL_USE_SUBBARS_ONLY', False))
                    _allow_trail_update = True
                    _cur_sub_ts_t = 0
                    if _use_subbars_trail:
                        _cur_sub_ts_t = int(pos.get('_last_sub_ts', 0))
                        _last_upd_ts_t = int(
                            pos.get('_trail_last_update_sub_ts', -1))
                        if _cur_sub_ts_t == 0 or _cur_sub_ts_t <= _last_upd_ts_t:
                            _allow_trail_update = False
                    
                    if _allow_trail_update:
                        entry_px = float(pos['entry'])
                        _sl_before = float(pos['sl'])
                        _td = float(pos.get('trail_dist_frac',
                                            CFG.TRAIL_DISTANCE))
                        _sl_dist_init = float(
                            pos.get('sl_dist_initial', 0) or 0)
                        _sl_frac_init = (_sl_dist_init / entry_px
                                         if entry_px > 0 and _sl_dist_init > 0
                                         else 0.01)
                        _act_at_r = float(getattr(
                            CFG, 'TRAIL_ACTIVATE_AT_R', 1.0))
                        _ta = _sl_frac_init * _act_at_r
                        
                        if pos['action'] == "BUY":
                            cur_peak = float(pos.get('peak_price', entry_px))
                            if _use_subbars_trail:
                                _cand_peak = float(
                                    pos.get('_hi', entry_px) or entry_px)
                            else:
                                _cand_peak = max(
                                    float(price),
                                    float(pos.get('_hi', entry_px)),
                                )
                            if _cand_peak > cur_peak:
                                pos['peak_price'] = _cand_peak
                                cur_peak = _cand_peak
                            _mfe = (cur_peak - entry_px) / entry_px
                        else:
                            cur_peak = float(pos.get('peak_price', entry_px))
                            if _use_subbars_trail:
                                _cand_peak = float(
                                    pos.get('_lo', entry_px) or entry_px)
                            else:
                                _cand_peak = min(
                                    float(price),
                                    float(pos.get('_lo', entry_px) or price),
                                )
                            if _cand_peak < cur_peak or cur_peak == entry_px:
                                pos['peak_price'] = _cand_peak
                                cur_peak = _cand_peak
                            _mfe = (entry_px - cur_peak) / entry_px
                        
                        if _mfe >= _ta:
                            if pos['action'] == "BUY":
                                new_sl = cur_peak * (1.0 - _td)
                                if new_sl > pos['sl'] * (1.0 + CFG.TRAIL_MIN_STEP):
                                    pos['sl'] = new_sl
                            else:
                                new_sl = cur_peak * (1.0 + _td)
                                if new_sl < pos['sl'] * (1.0 - CFG.TRAIL_MIN_STEP):
                                    pos['sl'] = new_sl

                        _sl_valid_for_exch = (
                            (pos['action'] == "BUY" and float(pos['sl']) < float(price))
                            or (pos['action'] == "SELL" and float(pos['sl']) > float(price))
                        )
                        if (getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True)
                                and _sl_valid_for_exch
                                and abs(float(pos['sl']) - _sl_before) > 1e-12):
                            try:
                                _sync_protective_orders(exchange, sym, pos)
                            except Exception as _e:
                                log.debug(f"[Prot] {sym} sync error: {_e}")
                        
                        if _use_subbars_trail:
                            pos['_trail_last_update_sub_ts'] = _cur_sub_ts_t

                # ── [FIX 4] Partial TP ──
                if (not ex
                        and getattr(CFG, 'PARTIAL_TP_ENABLED', False)
                        and not pos.get('_broker_partial', False)
                        and not pos.get('_partial_taken', False)):
                    _entry_px_p = float(pos['entry'])
                    _sl_d0_p = float(pos.get('sl_dist_initial', 0) or 0)
                    if _sl_d0_p > 0 and _entry_px_p > 0:
                        _ptr = float(getattr(CFG, 'PARTIAL_TP_R', 1.0))
                        _pct = float(getattr(CFG, 'PARTIAL_TP_PCT', 0.5))
                        if pos['action'] == "BUY":
                            _trig_p = _entry_px_p + _sl_d0_p * _ptr
                            _hit_p = price >= _trig_p
                        else:
                            _trig_p = _entry_px_p - _sl_d0_p * _ptr
                            _hit_p = price <= _trig_p
                        if _hit_p:
                            _qty_close = float(pos['qty']) * _pct
                            try:
                                _s_p = 'sell' if pos['action'] == 'BUY' else 'buy'
                                _res_p = execute_post_only(
                                    exchange, sym, _s_p, _qty_close,
                                    max_wait_s=int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4)),
                                    fallback_market=True,
                                    cross_spread=True,
                                    reduce_only=True,
                                )
                                if (_res_p.get('filled_qty') or 0) > 0:
                                    _filled_q = float(_res_p['filled_qty'])
                                    _avg_px = float(_res_p['avg_price'])
                                    # ══ [FIX] احسب ربح الجزء المُغلق ══
                                    _partial_net = _lv_est_net(pos, _avg_px, _filled_q, taker=True)
                                    pos['_partial_pnl'] = float(pos.get('_partial_pnl', 0.0)) + _partial_net
                                    pos['qty'] = float(pos['qty']) - _filled_q
                                    pos['_partial_taken'] = True
                                    pos['_prot_last_sl'] = None
                                    log.info(f"[PartialTP] {sym} closed "
                                             f"{_pct*100:.0f}% @ {_avg_px:.6f} "
                                             f"net=${_partial_net:+.4f} "
                                             f"remaining={pos['qty']:.6f}")
                                    # Persist state
                                    try:
                                        _lv_save_state(state_file, open_pos_live)
                                    except Exception:
                                        pass
                            except Exception as _e:
                                log.warning(f"[PartialTP] {sym} failed: {_e}")

                # ══ [RESCUE EXIT — Live] ══
                if (not ex
                        and getattr(CFG, 'RESCUE_EXIT_ENABLED', False)
                        and ad is not None
                        and fi is not None and fi >= 3):
                    try:
                        _cur_fi_resc = fi
                        _be_done_resc = bool(pos.get('_be_esc_done', False))
                        _entry_ci_resc = int(pos.get('_entry_ci', 0) or 0)
                        _bars_held_resc = max(0, _cur_fi_resc
                                              - max(0, _entry_ci_resc - ad.feat_start))
                        _resc_exit, _resc_rsn, _resc_info = _rescue_check(
                            {'entry': float(pos.get('entry') or 0),
                             'sl': float(pos.get('sl') or 0),
                             'action': str(pos.get('action') or 'BUY'),
                             'tp1': float(pos.get('tp1') or 0)},
                            ad, len(ad.closes) - 2, _cur_fi_resc,
                            _bars_held_resc, _be_done_resc, CFG
                        )
                        if (getattr(CFG, 'RESCUE_LOG_VERBOSE', False)
                                and _resc_info):
                            log.debug(
                                f"[Rescue-LV] {sym} {pos.get('action')} "
                                f"P={_resc_info.get('P', 0):.3f} "
                                f"th={_resc_info.get('threshold', 0):.3f} "
                                f"L={_resc_info.get('L_now_frac', 0)*100:.2f}% "
                                f"bars={_bars_held_resc} "
                                f"be={_be_done_resc}"
                            )
                        if _resc_exit:
                            ex = True
                            rsn = _resc_rsn
                            log.info(
                                f"[Rescue-LV] {sym} {pos.get('action')} "
                                f"triggered: {_resc_rsn}"
                            )
                    except Exception as _resc_e:
                        log.debug(f"[Rescue-LV] {sym} error: {_resc_e}")

                # ── SL / TP ──
                if not ex:
                    # [BEEsc-LABEL] التمييز بين BEEsc-exit و TP الأصلي
                    _tp_label_lv = ("BEEsc-breakeven"
                                    if pos.get('_be_esc_done')
                                    else "Hard TP")
                    if pos['action'] == "BUY":
                        if price <= pos['sl']:
                            ex = True; rsn = "Emergency SL"
                        elif price >= pos.get('tp1', 1e18):
                            ex = True; rsn = _tp_label_lv
                    else:
                        if price >= pos['sl']:
                            ex = True; rsn = "Emergency SL"
                        elif price <= pos.get('tp1', 0.):
                            ex = True; rsn = _tp_label_lv

                # ── [LAYER 5] LiqProximity with exchange-verified Liq ──
                if not ex and getattr(CFG, 'LIQ_EMERGENCY_ENABLED', True):
                    _entry_px = float(pos.get('entry') or 0)
                    _liq_px = pos.get('liq_price_estimated')

                    # Step 1: compute progress with current estimate
                    _progress = 0.0
                    if (_liq_px is not None and _liq_px > 0
                            and _entry_px > 0):
                        _gap = abs(_entry_px - float(_liq_px))
                        if _gap > 1e-12:
                            if pos['action'] == "BUY":
                                _progress = (_entry_px - price) / _gap
                            else:
                                _progress = (price - _entry_px) / _gap

                    # Step 2: if progress high, refresh Liq from exchange
                    _refresh_thr = float(getattr(CFG,
                        'LIQ_EMERGENCY_REFRESH_AT', 0.40))
                    _cooldown = int(getattr(CFG,
                        'LIQ_EMERGENCY_REFRESH_COOLDOWN_S', 30))
                    _now_ts = time.time()
                    _last_refresh = float(pos.get('_liq_last_refresh_ts', 0.0))

                    if (_progress > _refresh_thr
                            and (_now_ts - _last_refresh) > _cooldown):
                        try:
                            _rate_record(5.0)
                            _pos_list = exchange.fetch_positions([sym])
                            for _p in _pos_list:
                                _amt = float(_p['info'].get(
                                    'positionAmt', 0) or 0)
                                if abs(_amt) > 0:
                                    _exch_liq = float(_p['info'].get(
                                        'liquidationPrice', 0) or 0)
                                    if _exch_liq > 0:
                                        # Use whichever is closer to entry
                                        # (more conservative for our check)
                                        if pos['action'] == "BUY":
                                            _cand = max(float(_liq_px or 0),
                                                        _exch_liq)
                                        else:
                                            _cand = min(float(_liq_px or 1e18),
                                                        _exch_liq)
                                        pos['liq_price_estimated'] = _cand
                                        pos['_liq_source'] = 'exchange'
                                        _liq_px = _cand
                                        # Recompute progress with new Liq
                                        _g2 = abs(_entry_px - _cand)
                                        if _g2 > 1e-12:
                                            if pos['action'] == "BUY":
                                                _progress = ((_entry_px - price)
                                                             / _g2)
                                            else:
                                                _progress = ((price - _entry_px)
                                                             / _g2)
                                    break
                        except Exception as _e:
                            log.debug(f"[Liq5] {sym} exchange Liq fetch "
                                      f"failed: {_e}")
                        pos['_liq_last_refresh_ts'] = _now_ts

                    # Step 3: trigger emergency if threshold crossed
                    _thr = float(getattr(CFG, 'LIQ_EMERGENCY_PROGRESS', 0.7))
                    if _progress >= _thr:
                        ex = True
                        rsn = f"Emergency LiqProximity({_progress*100:.0f}%)"
                        _liq_source = pos.get('_liq_source', 'estimated')
                        log.warning(
                            f"[Liq5] {sym} EMERGENCY: progress={_progress*100:.0f}% "
                            f"entry={_entry_px:.6f} liq={float(_liq_px or 0):.6f} "
                            f"price={price:.6f} source={_liq_source}"
                        )
                        # Update warning counter
                        _LIQ_EMERGENCY_STATS['triggers'] += 1

                if not ex:
                    continue

                # ══ [LV08/A1] exit was triggered: does the position still exist on the exchange? ══
                # 'closed' needs two consecutive successful empty answers; an API error never means flat.
                _lv_pc = _lv_exit_precheck(exchange, sym, pos)
                if _lv_pc == 'closed':
                    log.info(f"[Exit-Cleanup] {sym} already closed on exchange (protective order) "
                             f"— reason={rsn}")
                    _lv_on_exchange_closed(exchange, sym, pos, 'ExchangeClosed')
                    open_pos_live.pop(sym, None)
                    last_exit_time[sym] = time.time()
                    _lv_save_state(state_file, open_pos_live)
                    continue

                # ── Execute exit ──
                # ══ [ORDER-OF-OPERATIONS] Design principle ══
                # 1. Exit attempt FIRST (with reduceOnly=True internally)
                # 2. Only cancel protective orders AFTER exit confirms
                # 3. On failure: DO NOT touch protective orders
                # Reason: the exchange's closePosition=True auto-cancels the
                # protective bracket when the position closes. So we don't
                # need to cancel them ourselves. If the exit fails, the
                # protective orders remain and continue to protect.
                try:
                    s = 'sell' if pos['action'] == 'BUY' else 'buy'

                    # [APEX-PARITY] Apex/Topo-Div urgent when enabled
                    _apex_urgent_lv = bool(getattr(
                        CFG, 'PO_EXIT_APEX_URGENT', True))
                    _urgent = (
                        'Emergency' in rsn
                        or 'Hard TP' in rsn
                        or 'BEEsc-breakeven' in rsn   # ← NEW
                        or 'LiqProximity' in rsn
                        or (_apex_urgent_lv and (
                            ('Apex' in rsn) or ('Topo-Div' in rsn)))
                    )

                    _exit_ok = False
                    exec_price = 0.0
                    exit_reason = ""

                    if 'Emergency LiqProximity' in rsn:
                        # Absolute last resort — market (Liq is imminent)
                        try:
                            # reduceOnly ensures no reverse-position risk
                            o = exchange.create_order(
                                sym, 'market', s, pos['qty'], None,
                                params={'reduceOnly': True},
                            )
                            v = verify_fill(exchange, o['id'], sym, timeout_s=1.5)
                            exec_price = v['avg_price'] if v and v['filled'] else price
                            exit_reason = f"{rsn} (market)"
                            _exit_ok = True
                        except Exception as e:
                            log.error(f"[Exit] market failed {sym}: {e}")
                    else:
                        _cross = bool(_urgent and
                                      getattr(CFG, 'PO_EXIT_URGENT_CROSS_SPREAD', True))
                        _wait = (
                            int(getattr(CFG, 'PO_EXIT_URGENT_WAIT_S', 4))
                            if _urgent
                            else int(CFG.PO_EXIT_MAX_WAIT_S)
                        )
                        # [APEX-PARITY + SL-SAFETY] Market fallback for Apex/Topo-Div & Emergency SL
                        _apex_fallback = (
                            bool(getattr(CFG,
                                'PO_EXIT_APEX_MARKET_FALLBACK', True))
                            and (('Apex' in rsn) or ('Topo-Div' in rsn))
                        )
                        _sl_fallback = (
                            bool(getattr(CFG, 'PO_EXIT_FALLBACK_MARKET', True))
                            and ('Emergency' in rsn)
                        )
                        result = execute_post_only(
                            exchange, sym, s, pos['qty'],
                            max_wait_s=_wait,
                            fallback_market=(_apex_fallback or _sl_fallback),
                            cross_spread=_cross,
                            reduce_only=True,
                        )

                        if not result['filled_qty'] or result['filled_qty'] <= 0:
                            log.warning(
                                f"⚠️ [Exit] {sym} no fill "
                                f"({result['reason']}) — position stays, "
                                f"protective orders INTACT on exchange"
                            )
                            # NO cancel. NO restore. Orders were never touched.
                            continue
                        exec_price = result['avg_price']
                        exit_reason = f"{rsn} ({result['reason']})"
                        _exit_ok = True

                    if not _exit_ok:
                        continue

                    if ('Emergency LiqProximity' not in rsn
                            and _lv_exit_partial_remainder(exchange, sym, pos, result, rsn)):
                        _lv_save_state(state_file, open_pos_live)
                        continue

                    # ══ Position now closed. Clean any leftover protective
                    # orders. With closePosition=True, Binance auto-cancels
                    # them; this is defensive for edge cases (partial fills,
                    # exchange lag). ══
                    try:
                        _leftovers = _cancel_all_protective_orders(exchange, sym)
                        if _leftovers > 0:
                            log.debug(f"[Prot] {sym} cleaned "
                                      f"{_leftovers} leftover order(s)")
                    except Exception as _e:
                        log.debug(f"[Prot] {sym} post-exit cleanup: {_e}")

                    # ══ [TradeLog] سجّل الصفقة قبل الحذف ══
                    try:
                        # احسب net_pnl من الدخول/الخروج/الكمية + الربح الجزئي
                        _entry_px_lg = float(pos.get('entry') or 0)
                        _exit_px_lg  = float(exec_price or 0)
                        _qty_lg      = float(pos.get('qty') or 0)
                        _net_pnl_lg = _lv_exit_net(pos, _exit_px_lg, exit_reason)
                        _trade_log_from_live(
                            pos, exec_price, exit_reason,
                            ad=assets.get(sym),
                            net_pnl=float(_net_pnl_lg),
                        )
                    except Exception as _tle:
                        log.debug(f"[TradeLog] live hook failed: {_tle}")

                    # ══ [MFAL] Record trade outcome ══
                    try:
                        _entry_px_m = float(pos.get('entry') or 0)
                        _sl_d0_m = float(pos.get('sl_dist_initial') or 0)
                        if _entry_px_m > 0 and _sl_d0_m > 0:
                            _exit_px_m = float(exec_price or 0)
                            if pos.get('action') == 'BUY':
                                _pnl_frac_m = (
                                    _exit_px_m - _entry_px_m) / _entry_px_m
                            else:
                                _pnl_frac_m = (
                                    _entry_px_m - _exit_px_m) / _entry_px_m
                            _sl_frac_m = _sl_d0_m / _entry_px_m
                            _R_m = _pnl_frac_m / _sl_frac_m \
                                    if _sl_frac_m > 0 else 0.0
                            _mfal_record_trade(pos, float(_R_m), _R_m > 0.5)
                    except Exception as _me:
                        log.debug(f"[MFAL] record failed: {_me}")

                    del open_pos_live[sym]
                    last_exit_time[sym] = time.time()
                    _LV_LAST_EXIT[sym] = last_exit_time[sym]
                    _lv_save_state(state_file, open_pos_live)
                    log.info(f"⬛ [Exit] {sym} @ {exec_price:.6f} [{exit_reason}]")
                except Exception as e:
                    log.error(f"خطأ أثناء الإغلاق لـ {sym}: {e}")

            # ══ [OppTP] Always-on: adapt existing positions' TP ══
            # يُستدعى حتى لو كان open_pos_live ممتلئًا، لأن الهدف
            # هو إدارة المراكز القائمة لا فتح جديدة.
            if (getattr(CFG, 'OPP_TP_ENABLED', False)
                    and open_pos_live
                    and 'assets' in dir()
                    and assets):
                try:
                    _opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )
                    for _sig_o in _opp_sigs:
                        if _sig_o.symbol not in open_pos_live:
                            continue
                        _pos_o = open_pos_live[_sig_o.symbol]
                        if _pos_o.get('action') == _sig_o.action:
                            continue
                        _ad_o = assets.get(_sig_o.symbol)
                        if _ad_o is None:
                            continue
                        _maybe_adapt_tp_live(
                            _pos_o, _sig_o, _ad_o, exchange
                        )
                except Exception as _e:
                    log.debug(f"[OppTP] cycle hook error: {_e}")

            # ══ [BREAKEVEN ESCAPE — Always-On Signal Trigger — Live] ══
            if (getattr(CFG, 'BREAKEVEN_ESCAPE_ENABLED', False)
                    and getattr(CFG, 'BREAKEVEN_ESCAPE_SIGNAL_ENABLED', True)
                    and open_pos_live
                    and 'assets' in dir()
                    and assets):
                try:
                    _be_opp_sigs = deduplicate_signals(
                        build_signals(assets, mode=cfg.mode)
                    )
                    for _sig_be in _be_opp_sigs:
                        _be_sym = _sig_be.symbol
                        if _be_sym not in open_pos_live:
                            continue
                        _pos_be = open_pos_live[_be_sym]
                        if _pos_be.get('action') == _sig_be.action:
                            continue
                        if _pos_be.get('_be_esc_done') or _pos_be.get('_signal_sl_above_beesc'):
                            continue
                        _sl_d0_be = float(_pos_be.get('sl_dist_initial', 0) or 0)
                        if _sl_d0_be <= 0:
                            continue
                        _ad_be = assets.get(_be_sym)
                        if _ad_be is None or len(_ad_be.closes) < 2:
                            continue
                        _ci_be = len(_ad_be.closes) - 2
                        _ets_be = float(_pos_be.get('entry_ts', 0) or 0)
                        try:
                            _bts_be = pd.Timestamp(_ad_be.timestamps[_ci_be])
                            if _bts_be.tz is None:
                                _bts_be = _bts_be.tz_localize('UTC')
                            if _ets_be <= 0 or float(_bts_be.timestamp()) <= _ets_be:
                                continue
                        except Exception:
                            continue
                        try:
                            _tk_be = exchange.fetch_ticker(_be_sym)
                            _live_px_be = float(_tk_be.get('last') or 0)
                        except Exception:
                            _live_px_be = 0.0
                        if _live_px_be > 0:
                            if ((_pos_be['action'] == 'BUY' and _live_px_be >= float(_pos_be['entry']))
                                    or (_pos_be['action'] == 'SELL' and _live_px_be <= float(_pos_be['entry']))):
                                continue
                        _p_be = float(_ad_be.closes[_ci_be])
                        _be_trig, _be_rsn = _should_breakeven_escape(
                            _ad_be, _ci_be, _p_be,
                            _pos_be['action'], float(_pos_be['entry']),
                            _sl_d0_be, sig_opp=_sig_be,
                            pos=_pos_be,
                        )
                        if _be_trig:
                            _tp_new_be = _apply_breakeven_escape(
                                _pos_be['action'], float(_pos_be['entry']),
                                _sl_d0_be, float(_pos_be['tp1']),
                                bool(_pos_be.get('_partial_taken', False))
                            )
                            if _tp_new_be is not None:
                                _old_be = float(_pos_be['tp1'])
                                _pos_be['tp1'] = _tp_new_be
                                _pos_be['_be_esc_done'] = True
                                _pos_be['_be_orig_tp1'] = _old_be
                                if _pos_be['action'] == "BUY":
                                    _pos_be['_be_low'] = float(_p_be)
                                else:
                                    _pos_be['_be_high'] = float(_p_be)
                                log.info(
                                    f"[BEEsc-LV-Sig] {_be_sym} "
                                    f"{_pos_be['action']} "
                                    f"TP {_old_be:.6f} → {_tp_new_be:.6f} "
                                    f"({_be_rsn})"
                                )
                                try:
                                    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                        _sync_protective_orders(
                                            exchange, _be_sym, _pos_be)
                                except Exception:
                                    pass
                                try:
                                    _lv_save_state(state_file, open_pos_live)
                                except Exception:
                                    pass
                except Exception as _e:
                    log.debug(f"[BEEsc-LV-Sig] always-on hook error: {_e}")

            # 2. اقتناص ودخول صفقات جديدة
            # ══ [SAFETY-FIX] Continuous concurrency scaling + recovery floor ══
            # السبب: العتبات الثابتة السابقة (0.05/0.10) أنشأت حلقة مغلقة:
            # عند dd>10% تصبح effective_max=2. إذا كان مركزان مفتوحان،
            # لا يُستدعى build_signals → لا إشارات جديدة → لا تعافٍ.
            #
            # المنهجية الجديدة:
            #   1. تحويل العتبات الحادة إلى منحنى متصل.
            #   2. ضمان أنه إذا كان n_open < MAX، يبقى هناك دائماً
            #      مقعد واحد متاح على الأقل (للتعافي التدريجي).
            _n_open = len(open_pos_live)
            # [FIX-C5] dd_live uses wallet basis (primary)
            _dd_basis = float(_LV_STATE.get('_wallet_now', cap_live))
            if _dd_basis <= 0:
                _dd_basis = cap_live
            dd_live = (peak_cap_live - _dd_basis) / (peak_cap_live + 1e-12)

            # منحنى متصل: 1.0 عند dd≤5% → 0.20 عند dd≥50%
            if dd_live <= 0.05:
                _soft_scale = 1.0
            else:
                _soft_scale = 1.0 - (dd_live - 0.05) * (0.80 / 0.45)
                _soft_scale = max(0.20, min(1.0, _soft_scale))

            _soft_cap = int(cfg.MAX_CONCURRENT_ASSETS * _soft_scale + 0.5)
            _soft_cap = max(2, _soft_cap)   # أدنى ناعم: مقعدان

            # ══ ضمان فتحة تعافٍ واحدة على الأقل ══
            # إذا كان n_open < MAX، يبقى دائماً مقعد واحد متاح على الأقل،
            # بغض النظر عن شدة الـ drawdown.
            effective_max = min(
                cfg.MAX_CONCURRENT_ASSETS,
                max(_soft_cap, _n_open + 1)
            )
            # [REV-FIX v1] parity: the backtest gates on the flat MAX_CONCURRENT_ASSETS
            if (getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                    and getattr(CFG, 'REV_PARITY_NO_SOFTCAP', True)):
                effective_max = int(cfg.MAX_CONCURRENT_ASSETS)

            # سجل تشخيص كل 5 دقائق (لمعرفة السبب فوراً في المرة القادمة)
            _now_ts_eff = time.time()
            if _now_ts_eff - getattr(run_live, '_last_eff_max_log', 0.0) > 300:
                run_live._last_eff_max_log = _now_ts_eff
                log.info(
                    f"[Concurrency] dd={dd_live*100:.1f}% "
                    f"cap=${cap_live:.2f} peak=${peak_cap_live:.2f} "
                    f"n_open={_n_open} soft_cap={_soft_cap} "
                    f"effective_max={effective_max}"
                )

            # [REV-FIX v1] reversal mode: keep scanning/registering even when all slots
            # are taken - slots are enforced at FILL time (like the backtest)
            # ══ [PARITY-PATCH v1] Track latest closed bar across assets ══
            _latest_bar_key = None
            try:
                _max_bar_ep = 0
                for _ad_ep in assets.values():
                    if _ad_ep is not None and len(_ad_ep.timestamps) >= 2:
                        _ts_ep = pd.Timestamp(_ad_ep.timestamps[-2])
                        if _ts_ep.tz is None:
                            _ts_ep = _ts_ep.tz_localize('UTC')
                        _ep_i = int(_ts_ep.timestamp())
                        if _ep_i > _max_bar_ep:
                            _max_bar_ep = _ep_i
                if _max_bar_ep > 0:
                    _latest_bar_key = f"__BAR__|{_max_bar_ep}"
            except Exception:
                _latest_bar_key = None

            # If slots are ALREADY full when a closed bar arrives, lock that bar
            # so later early exits don't re-enter stale signals mid-candle.
            if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                    and _latest_bar_key is not None
                    and len(open_pos_live) >= effective_max
                    and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                if _latest_bar_key not in _LIVE_CONSUMED_SIGNALS:
                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                    _save_live_consumed_signals()

            if (len(open_pos_live) < effective_max
                    or getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                # توليد الإشارة يمرر وضعية التداول اللحظية لكسر وهم الزمن
                # [Filter] إعادة التعيين في كل دورة live (عدّاد دوري)
                _filter_reset_stats()
                sigs = deduplicate_signals(build_signals(assets, mode=cfg.mode))

                # ══ [Rule Filter — Live] ══
                if CFG.RULE_FILTER_ENABLED:
                    if not _RULE_THRESHOLDS:
                        compute_rule_thresholds(assets)
                    sigs = filter_signals_rules(sigs, assets)

                # ══ [ML Filter — Live] ══
                if CFG.ML_FILTER_ENABLED:
                    sigs = filter_signals_ml_live(sigs, assets)
                    log_ml_live_stats()

                # ══ [OppTP] Adapt open positions' TP to opposite signals ══
                # يعمل على open_pos_live فقط. لا يتفاعل مع _WATCHED_SIGNALS
                # ولا مع _PENDING_ORDERS — لأن OPP-TP مفهوم يخص المراكز
                # الفعلية، لا الإشارات المُراقبة أو الأوامر المعلّقة.
                if getattr(CFG, 'OPP_TP_ENABLED', False) and open_pos_live:
                    for _sig_o in sigs:
                        if _sig_o.symbol not in open_pos_live:
                            continue
                        _pos_o = open_pos_live[_sig_o.symbol]
                        if _pos_o.get('action') == _sig_o.action:
                            continue
                        _ad_o = assets.get(_sig_o.symbol)
                        if _ad_o is None:
                            continue
                        _maybe_adapt_tp_live(_pos_o, _sig_o, _ad_o, exchange)

                # [BEEsc-LV-Sig] handled above (always-on)

                # ══ [SIGNAL-SL] رفع SL من إشارة جديدة (نفس الاتجاه) ══
                if (getattr(CFG, 'SIGNAL_BASED_SL_ENABLED', False)
                        and 'assets' in dir() and assets):
                    for _ssl_sig in sigs:
                        _ssl_sym = _ssl_sig.symbol
                        if _ssl_sym not in open_pos_live:
                            continue
                        _ssl_key = int(_ssl_sig.close_idx)
                        if _ssl_key <= _SIGNAL_SL_LAST_PROCESSED.get(_ssl_sym, -1):
                            continue
                        _ssl_pos = open_pos_live[_ssl_sym]
                        _ssl_ad = assets.get(_ssl_sym)
                        if _ssl_ad is None:
                            continue
                        _SIGNAL_SL_LAST_PROCESSED[_ssl_sym] = _ssl_key
                        try:
                            _ssl_ci_now = max(0, len(_ssl_ad.closes) - 2)
                            _ssl_price = (
                                float(_ssl_ad.closes[_ssl_ci_now])
                                if 0 <= _ssl_ci_now < len(_ssl_ad.closes)
                                else float(_ssl_sig.price))
                            _ssl_ok, _ssl_new, _ssl_rsn = _maybe_update_sl_from_signal(
                                _ssl_pos, _ssl_sig, _ssl_price, _ssl_ad
                            )
                            if _ssl_ok:
                                _ssl_old = float(_ssl_pos.get('sl', 0))
                                _ssl_pos['sl'] = _ssl_new
                                _ssl_pos['_signal_sl_last_reason'] = _ssl_rsn
                                log.info(
                                    f"[Signal-SL-LV] {_ssl_sym} "
                                    f"{_ssl_sig.action} SL "
                                    f"{_ssl_old:.6f}->{_ssl_new:.6f} "
                                    f"({_ssl_rsn})"
                                )
                                try:
                                    if getattr(CFG, 'PROTECTIVE_ORDERS_ENABLED', True):
                                        _sync_protective_orders(
                                            exchange, _ssl_sym, _ssl_pos)
                                except Exception as _ssl_e:
                                    log.debug(
                                        f"[Signal-SL-LV] {_ssl_sym} "
                                        f"prot sync: {_ssl_e}")
                                try:
                                    _lv_save_state(state_file, open_pos_live)
                                except Exception:
                                    pass
                            elif VERBOSE:
                                log.debug(
                                    f"[Signal-SL-LV] {_ssl_sym} "
                                    f"{_ssl_sig.action} rejected: {_ssl_rsn}")
                        except Exception as _ssl_e:
                            log.debug(
                                f"[Signal-SL-LV] {_ssl_sym} error: {_ssl_e}")

                _cycle_exch_positions = None
                if sigs:
                    _cycle_exch_positions = _lv_fetch_positions(exchange, None)

                _ordered_sigs = sorted(
                    sigs,
                    key=lambda s: (s.timestamp, s.score),
                    reverse=True,
                )
                _bar_already_done = (
                    getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                    and _latest_bar_key is not None
                    and _latest_bar_key in _LIVE_CONSUMED_SIGNALS
                )
                if _bar_already_done:
                    _ordered_sigs = []

                for sig in _ordered_sigs:
                    sym = sig.symbol
                    if sym in open_pos_live: continue
                    if _is_live_signal_consumed(sym, sig):
                        continue

                    # ══ [PARITY-PATCH v1] Bar-close staleness gate ══
                    try:
                        _tf_sec_sg = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _sig_ts_u = pd.Timestamp(sig.timestamp)
                        if _sig_ts_u.tz is None:
                            _sig_ts_u = _sig_ts_u.tz_localize('UTC')
                        _bar_close_ep = float(_sig_ts_u.timestamp()) + float(_tf_sec_sg)
                        _max_age_s = float(getattr(CFG, 'LIVE_SIGNAL_MAX_AGE_S', 0.0) or 0.0)
                        if _max_age_s <= 0.0:
                            _po_w_s = float(getattr(CFG, 'PO_MAX_WAIT_S', 0.0) or 0.0)
                            if _po_w_s > 0.0:
                                _max_age_s = _po_w_s
                            elif getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True):
                                _max_age_s = 300.0
                            else:
                                _max_age_s = float(_tf_sec_sg)
                        _sig_age_s = time.time() - _bar_close_ep
                        if _sig_age_s > _max_age_s:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} stale "
                                     f"({_sig_age_s:.0f}s > {_max_age_s:.0f}s) — skipped")
                            continue
                    except Exception:
                        pass

                    # ══ [EARLY-SKIP] قبل أي حساب فيزيائي ══
                    if sym in _WATCHED_SIGNALS:
                        log.debug(f"[Watch] {sym} already watched — skip")
                        continue
                    if sym in _PENDING_ORDERS:
                        log.debug(f"[Pending] {sym} already has active "
                                  f"pending — skip signal")
                        continue

                    # احتساب التعرّض الإجمالي (مراكز + معلّقات + مُراقَبة)
                    _total_exposure = (len(open_pos_live)
                                       + len(_PENDING_ORDERS)
                                       + len(_WATCHED_SIGNALS))
                    if (_total_exposure >= int(cfg.MAX_CONCURRENT_ASSETS)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)):
                        if getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True):
                            for _rem_sig in _ordered_sigs:
                                if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                                    _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                            if _latest_bar_key is not None:
                                _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                            _save_live_consumed_signals()
                        log.debug(f"[Watch] exposure cap reached "
                                  f"({_total_exposure}≥"
                                  f"{cfg.MAX_CONCURRENT_ASSETS}) — "
                                  f"consumed bar & stopping scan")
                        break

                    # ══ [RE-ENTRY COOLDOWN] Block re-entry too soon after exit ══
                    if CFG.REENTRY_COOLDOWN_ENABLED:
                        _last_t = max(last_exit_time.get(sym, -1e18), _LV_LAST_EXIT.get(sym, -1e18))
                        _tf_sec_cd = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                        _cd_secs = CFG.REENTRY_COOLDOWN_BARS * _tf_sec_cd
                        _elapsed = time.time() - _last_t
                        if _elapsed < _cd_secs:
                            log.debug(f"[Cooldown] {sym} blocked "
                                      f"({_elapsed:.0f}s < {_cd_secs}s)")
                            continue
                    
                    # ══ [SAFETY] Adaptive correlation threshold ══
                    n_open = len(open_pos_live)
                    # أكثر مراكز → عتبة ارتباط أصرم
                    corr_thresh = cfg.CORRELATION_THRESHOLD * (
                        (0.85 ** n_open) if getattr(CFG, 'LIVE_ADAPTIVE_CORR', False) else 1.0)
                    if any(abs(corr_cache.get((sym, s), 0.0)) > corr_thresh
                           for s in open_pos_live):
                        log.debug(f"[CorrGuard] {sym} rejected "
                                  f"(threshold={corr_thresh:.3f})")
                        continue
                        
                    ad = assets[sym]

                    # ══ [PARITY-PATCH v1] Direction/momentum drift guard ══
                    if (getattr(CFG, 'PARITY_STRICT_BACKTEST', True)
                            and getattr(CFG, 'LIVE_ENTRY_MARKETABLE', True)
                            and not getattr(CFG, 'REVERSAL_CONFIRM_ENABLED', False)
                            and len(ad.closes) >= 2):
                        _sv_ok, _sv_rsn = signal_still_valid(
                            ad, sig, len(ad.closes) - 1, max_age_bars=2
                        )
                        if not _sv_ok:
                            _mark_live_signal_consumed(sym, sig)
                            _save_live_consumed_signals()
                            log.info(f"[Parity] {sym} {sig.action} drifted: {_sv_rsn}")
                            continue

                    _lv_clip_sl(sig, sym)
                    lmt = sig.price 
                    delta = abs(lmt - sig.sl)
                    if delta < 1e-8: continue
                    if cap_live <= cfg.CAPITAL_FLOOR + 0.1: continue

                    # ══ [SR FILTER — Live] ══
                    _live_ci = max(0, len(ad.closes) - 2)
                    _sr_ok, _sr_reason = _sr_filter_check(sig, ad, _live_ci)
                    if not _sr_ok:
                        log.info(f"[SR] {sym} rejected: {_sr_reason}")
                        continue
                    
                    # ══ [SAFETY] Drawdown-aware risk reduction ══
                    # نحتاج peak_cap — نضيفه كمتغير خارجي
                    if 'peak_cap_live' not in dir():
                        pass  # placeholder
                    # [FIX-C5] dd_live uses wallet basis (entry)
                    _dd_basis_e = float(_LV_STATE.get('_wallet_now', cap_live))
                    if _dd_basis_e <= 0:
                        _dd_basis_e = cap_live
                    dd_live = (peak_cap_live - _dd_basis_e) / (peak_cap_live + 1e-12)
                    dd_mult = _get_risk_multiplier(dd_live)

                    # ══ [PORTFOLIO RISK BUDGET] ══
                    free_ratio_live = max(0.0, (cap_live - cfg.CAPITAL_FLOOR) / cap_live)
                    power_law_scale = np.sqrt(free_ratio_live)

                    # Note: build open_pos_for_budget from live positions
                    # Since live dict is different from OpenPosition objects,
                    # we wrap them in a lightweight namespace for the helper.
                    _open_for_budget = {}
                    for _sym, _p in open_pos_live.items():
                        try:
                            _open_for_budget[_sym] = type('P', (), {
                                'signal': type('S', (), {
                                    'dynamic_risk': float(_p.get('dyn_risk', 0.01))
                                })()
                            })()
                        except Exception:
                            pass

                    risk_frac = compute_portfolio_risk_frac(sig, cap_live, _open_for_budget, CFG)
                    if risk_frac <= 0.0:
                        log.debug(f"[Budget] {sym} skipped: no heat budget")
                        continue

                    # ══ [SING-TIMING Layer 3B] Resonance Risk Boost ══
                    # الغرض: رفع المخاطرة × N عندما تكون الإشارة في
                    # حالة رنين ACTIVE (أقوى إشارة ممكنة). هذا يستغل
                    # الـ Singularity لزيادة حجم المركز على أفضل الفرص.
                    # تعمل فقط إذا SING_RISK_BOOST_ENABLED=True.
                    if (getattr(CFG, 'SING_RISK_BOOST_ENABLED', False)
                            and getattr(CFG, 'SING_TIMING_ENABLED', False)):
                        try:
                            _cur_ci_rb = max(0, len(ad.closes) - 2)
                            _cur_fi_rb = _cur_ci_rb - ad.feat_start
                            if 0 <= _cur_fi_rb < len(ad.geodesic_accel):
                                _rb_state, _rb_rho = \
                                    _resonance_state_for_direction(
                                        ad, int(_cur_fi_rb),
                                        sig.action, CFG
                                    )
                                _boost = 1.0
                                if _rb_state == "ACTIVE":
                                    _boost = float(getattr(
                                        CFG, 'SING_RISK_BOOST_ACTIVE', 1.20
                                    ))
                                elif _rb_state == "EMERGING":
                                    _boost = float(getattr(
                                        CFG, 'SING_RISK_BOOST_EMERGING', 1.00
                                    ))
                                if _boost != 1.0:
                                    risk_frac *= _boost
                                    log.info(
                                        f"[Sing-Timing-L3B] {sym} "
                                        f"{sig.action} {_rb_state} "
                                        f"(rho={_rb_rho:+.3f}) — risk "
                                        f"boost ×{_boost:.2f}"
                                    )
                        except Exception as _e:
                            log.debug(
                                f"[Sing-Timing-L3B] boost failed: {_e}"
                            )

                    risk_frac *= power_law_scale * (
                        dd_mult if getattr(CFG, 'LIVE_APPLY_DD_MULT', True) else 1.0)
                    risk_frac = float(np.clip(risk_frac,
                                                CFG.MIN_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MIN_RISK,
                                                CFG.MAX_RISK_PER_TRADE if CFG.BUDGET_ENABLED else CFG.MAX_RISK))

                    equity_base = max(cap_live - cfg.CAPITAL_FLOOR, 0.0)
                    risk_amt = equity_base * risk_frac

                    qty_risk_based = risk_amt / delta

                    dynamic_leverage = compute_adaptive_leverage(
                        symbol=sym,
                        sig=sig,
                        open_pos_live=open_pos_live,
                        capital=cap_live,
                        peak_capital=peak_cap_live,
                        corr_cache=corr_cache,
                        exchange=exchange,
                        cfg=cfg,
                    )

                    # ══ [LIQ-CAP] Cap leverage so SL is safely inside Liq ══
                    _mmr_sig = None
                    if getattr(CFG, 'LIQ_ENABLED', True):
                        _mmr_sig = _get_mmr_for_symbol(exchange, sym)
                        # Keep this in sync with SL_WIDEN_MULT so LevCap
                        # accounts for the wider actual SL.
                        _sl_frac_max = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(
                            getattr(CFG, 'SL_WIDEN_MULT', 1.0)
                        )
                        _lev_by_liq = compute_max_leverage_by_liq(
                            sl_frac_max=_sl_frac_max,
                            mmr=_mmr_sig,
                            safety_mult=float(getattr(CFG, 'LIQ_SAFETY_MULT', 1.5)),
                            symbol=sym,
                        )
                        if dynamic_leverage > _lev_by_liq:
                            log.info(
                                f"[LevCap] {sym} capping "
                                f"{dynamic_leverage}x → {_lev_by_liq}x "
                                f"(MMR={_mmr_sig*100:.3f}%)"
                            )
                            dynamic_leverage = max(
                                int(cfg.LEVERAGE_MIN), _lev_by_liq
                            )

                    if dynamic_leverage < int(cfg.LEVERAGE_MIN):
                        log.info(
                            f"[LevCap] {sym} leverage {dynamic_leverage}x "
                            f"< LEVERAGE_MIN={cfg.LEVERAGE_MIN}x — skip signal"
                        )
                        continue

                    max_notional = min(cap_live, float(_LV_STATE.get('free', cap_live))) * dynamic_leverage
                    qty_leverage_based = max_notional / lmt

                    qty = min(qty_risk_based, qty_leverage_based)

                    # ══ [NOTIONAL CAP] ══
                    qty = cap_notional(qty, lmt)

                    if qty * lmt < cfg.MIN_NOTIONAL:
                        continue

                    # Store effective risk for heat tracking
                    sig.dynamic_risk = float(risk_frac)

                    # ══ [WATCH-REGISTRATION-EARLY] ══
                    # التسجيل يحدث قبل STEP 1/STEP 2/Entry.
                    # السبب: STEP 1 قد يفشل (fetch_positions glitch) ويُخرجنا
                    # من الحلقة قبل التسجيل → إعادة معالجة كاملة كل دورة.
                    # التسجيل المبكّر يضمن التقاط الإشارة من أول مرة.
                    if ((not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False)
                            and getattr(CFG, 'PENDING_ENABLED', True)):
                        _ad_w = assets.get(sym)
                        if _ad_w is None:
                            continue
                        if register_watch_signal(sym, sig, _ad_w):
                            _WATCHED_SIGNALS[sym]['qty'] = float(qty)
                            _WATCHED_SIGNALS[sym]['leverage'] = int(
                                dynamic_leverage
                            )
                            _WATCHED_SIGNALS[sym]['mmr'] = float(
                                _mmr_sig or
                                getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02)
                            )
                            save_watched_signals()
                        continue

                    try:
                        sd = 'buy' if sig.action == 'BUY' else 'sell'

                        # ══════════════════════════════════════════════════
                        # STEP 1 — PRE-SETUP CLEANUP (runs BEFORE set_leverage)
                        # ══════════════════════════════════════════════════
                        # Ordering matters:
                        #   set_leverage can fail with -4046 if the exchange
                        #   sees an orphan position OR a protective bracket
                        #   from a prior session. Cleaning first removes that
                        #   risk, so setup is guaranteed a clean symbol.
                        #
                        # Safety:
                        #   - Verify no exchange-side position exists before
                        #     cancelling protective orders. If an orphan
                        #     position IS found → skip entry entirely and let
                        #     reconcile adopt it next cycle.
                        #   - On fetch failure, assume position exists
                        #     (fail-safe, not fail-open).
                        _has_exch_pos = False
                        if _cycle_exch_positions is not None:
                            _has_exch_pos = (sym in _cycle_exch_positions)
                        else:
                            try:
                                _rate_record(5.0)
                                for _p in exchange.fetch_positions([sym]):
                                    _amt = float(
                                        _p['info'].get('positionAmt', 0) or 0
                                    )
                                    if abs(_amt) > 0:
                                        _has_exch_pos = True
                                        break
                            except Exception as _e:
                                log.debug(f"[Entry-Cleanup] {sym} position "
                                          f"check failed: {_e}")
                                _has_exch_pos = True

                        if _has_exch_pos:
                            log.warning(
                                f"[Entry-Cleanup] {sym} exchange has an "
                                f"open position not in local state — "
                                f"skipping entry. Next reconcile will "
                                f"adopt it."
                            )
                            continue

                        # No position → all orders on this symbol are stale.
                        try:
                            _cancelled_entries = 0
                            _cancelled_prot = 0
                            for o in exchange.fetch_open_orders(sym):
                                _is_prot = _is_protective_order(o)
                                _is_same_entry = (
                                    (not _is_prot)
                                    and o.get('side') == sd
                                )
                                if not (_is_prot or _is_same_entry):
                                    continue
                                try:
                                    exchange.cancel_order(o['id'], sym)
                                    if _is_prot:
                                        _cancelled_prot += 1
                                        log.info(
                                            f"[Entry-Cleanup] {sym} "
                                            f"cancelled stale "
                                            f"{o.get('type','?')} "
                                            f"id={o['id']} "
                                            f"trigger="
                                            f"{o.get('stopPrice') or o.get('price')}"
                                        )
                                    else:
                                        _cancelled_entries += 1
                                        log.debug(
                                            f"[Entry-Cleanup] {sym} "
                                            f"cancelled same-side entry "
                                            f"id={o['id']}"
                                        )
                                except Exception as _e:
                                    log.warning(
                                        f"[Entry-Cleanup] {sym} cancel "
                                        f"{o['id']} failed: {_e}"
                                    )
                            if _cancelled_prot > 0 or _cancelled_entries > 0:
                                log.info(
                                    f"[Entry-Cleanup] {sym} removed "
                                    f"{_cancelled_entries} entry + "
                                    f"{_cancelled_prot} protective "
                                    f"order(s) before new entry"
                                )
                                time.sleep(0.2)
                        except Exception as _e:
                            log.warning(
                                f"[Entry-Cleanup] {sym} "
                                f"fetch_open_orders failed: {_e}"
                            )

                        # ══════════════════════════════════════════════════
                        # STEP 2 — LEVERAGE / MARGIN SETUP (clean symbol now)
                        # ══════════════════════════════════════════════════
                        if not ensure_symbol_setup(exchange, sym, dynamic_leverage,
                                                    margin_mode='isolated'):
                            log.warning(f"[Entry] {sym} setup failed — skip")
                            continue

                        # ══ [SL-CLIP-LIVE] قصّ SL ليطابق الباكتيست ══
                        # الباكتيست يقصّ SL إلى max_sl_frac قبل LiqGate.
                        # اللايف يفعل نفس الشيء. فحص LiqGate يتم في STEP 3
                        # بعد هذا القص (الترتيب مقصود: قصّ أولاً، ثم فحص).
                        _max_sl_frac_live = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(
                            getattr(CFG, 'SL_WIDEN_MULT', 1.0)
                        )
                        _sl_dist_now = abs(float(sig.price) - float(sig.sl))
                        if _sl_dist_now > float(sig.price) * _max_sl_frac_live:
                            _tp_dist_now = abs(float(sig.tp1) - float(sig.price))
                            _rr_now = (_tp_dist_now / max(_sl_dist_now, 1e-12))
                            _new_sl_dist = float(sig.price) * _max_sl_frac_live
                            _new_tp_dist = _new_sl_dist * _rr_now
                            if sig.action == "BUY":
                                sig.sl = float(sig.price) - _new_sl_dist
                                sig.tp1 = float(sig.price) + _new_tp_dist
                            else:
                                sig.sl = float(sig.price) + _new_sl_dist
                                sig.tp1 = float(sig.price) - _new_tp_dist
                            log.info(
                                f"[SL-Clip-Live] {sym} SL clipped "
                                f"{_sl_dist_now:.6f} → {_new_sl_dist:.6f} "
                                f"({_max_sl_frac_live*100:.1f}% cap)"
                            )

                        # ══ 3. Entry — Watch mode (or legacy pending) ══
                        if getattr(CFG, 'PENDING_ENABLED', True):
                            if getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
                                # [REV-FIX v1] watchers NEVER consume position slots
                                _total_exposure = len(_REVERSAL_WATCHERS)
                                _exp_cap = int(getattr(CFG, 'REV_WATCHER_CAP', 50))
                            else:
                                _total_exposure = (len(_PENDING_ORDERS)
                                                   + len(open_pos_live)
                                                   + len(_WATCHED_SIGNALS))
                                _exp_cap = int(CFG.MAX_CONCURRENT_ASSETS)
                            if _total_exposure >= _exp_cap:
                                log.debug(
                                    f"[Watch] exposure cap "
                                    f"({_total_exposure}≥{_exp_cap}) "
                                    f"— skip {sym}"
                                )
                                continue

                            # ══ [WATCH-THEN-TRIGGER] ══
                            if (not WATCH_REMOVED) and getattr(CFG, 'WATCH_MODE_ENABLED', False):
                                _ok = register_watch_signal(
                                    sym, sig, assets[sym]
                                )
                                if _ok:
                                    _WATCHED_SIGNALS[sym]['qty'] = float(qty)
                                    _WATCHED_SIGNALS[sym]['leverage'] = int(dynamic_leverage)
                                    _WATCHED_SIGNALS[sym]['mmr'] = float(
                                        _mmr_sig or
                                        getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02)
                                    )
                                    save_watched_signals()
                                continue

                            # ══ [LiveRev] register watcher instead ══
                            if getattr(CFG, "REVERSAL_CONFIRM_ENABLED", False):
                                _ok = _register_reversal_watcher(
                                    exchange, sym, sd, qty, sig,
                                    int(dynamic_leverage), assets[sym],
                                    cap_ref=(cap_live if 'cap_live' in dir() else None)
                                )
                                if _ok:
                                    try:
                                        save_reversal_watchers()
                                    except Exception:
                                        pass
                                continue

                            # ── Legacy immediate placement ──
                            _tf_sec_w = CFG.TF_SECONDS if CFG.TF_SECONDS > 0 else 3600
                            _bars_wait = int(effective_bars(CFG.FILL_ENTRY_MAX_WAIT_BARS))
                            _timeout_s = float(_bars_wait * _tf_sec_w)
                            _cap = float(getattr(CFG, 'PO_MAX_WAIT_S', 0))
                            if _cap > 0:
                                _timeout_s = min(_timeout_s, _cap)

                            rec = place_pending_entry(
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
                            continue
                        else:
                            # Legacy blocking path (fallback)
                            _fixed_target = None
                            if getattr(CFG, 'PO_FIXED_PRICE', True):
                                _fixed_target = float(sig.price)
                            result = execute_post_only(
                                exchange, sym, sd, qty,
                                fallback_market=False,
                                fixed_target=_fixed_target,
                            )
                            if not result.get('filled_qty') or result['filled_qty'] <= 0:
                                continue

                        entry_price = result['avg_price']
                        actual_qty = result['filled_qty']
                        fill_ratio = result['fill_ratio']

                        # ══ [ATOMIC] Reject too-small partial fills ══
                        _min_accept = float(getattr(CFG, 'PO_MIN_ACCEPT_RATIO', 0.50))
                        if fill_ratio < _min_accept:
                            log.warning(
                                f"[PostOnly] {sym} rejecting partial "
                                f"{fill_ratio*100:.1f}% < {_min_accept*100:.0f}% "
                                f"(qty={actual_qty:.6f})"
                            )
                            # Close the tiny partial position
                            try:
                                _s_close = 'sell' if sig.action == 'BUY' else 'buy'
                                exchange.create_order(sym, 'market', _s_close, actual_qty)
                                log.info(f"[PostOnly] closed tiny partial {sym}")
                            except Exception as _e:
                                log.error(f"[PostOnly] failed to close partial: {_e}")
                            continue

                        # ══ 4. Verify fill via fetch_order (safety) ══
                        if entry_price <= 0:
                            log.warning(f"[Entry] {sym} fill reported but price=0 — closing")
                            try:
                                s_close = 'sell' if sig.action == 'BUY' else 'buy'
                                exchange.create_order(sym, 'market', s_close, actual_qty)
                            except Exception:
                                pass
                            continue

                        # ══ 5. Adapt SL/TP to actual fill ══
                        orig_sl_dist = abs(sig.price - sig.sl)
                        orig_tp_dist = abs(sig.tp1 - sig.price)
                        if orig_sl_dist <= 1e-12:
                            log.warning(f"[Entry] {sym} invalid SL dist — closing")
                            try:
                                s_close = 'sell' if sig.action == 'BUY' else 'buy'
                                exchange.create_order(sym, 'market', s_close, actual_qty)
                            except Exception:
                                pass
                            continue

                        rr_ratio = orig_tp_dist / orig_sl_dist
                        # [SL-CLIP-CONSISTENCY] Scale with SL_WIDEN_MULT
                        # so the widened SL isn't re-clipped back to 1.5%.
                        max_sl_frac = float(getattr(CFG, 'MAX_SL_FRAC', 0.015)) * float(
                            getattr(CFG, 'SL_WIDEN_MULT', 1.0)
                        )
                        if orig_sl_dist > entry_price * max_sl_frac:
                            orig_sl_dist = entry_price * max_sl_frac
                            orig_tp_dist = orig_sl_dist * rr_ratio

                        if sig.action == "BUY":
                            adapted_sl = entry_price - orig_sl_dist
                            adapted_tp = entry_price + orig_tp_dist
                        else:
                            adapted_sl = entry_price + orig_sl_dist
                            adapted_tp = entry_price - orig_tp_dist

                        # ══ [DYNAMIC TRAIL] compute σ-scaled params at entry ══
                        entry_fi = max(0, min(sig.feat_idx,
                                              len(assets[sym].E_therm) - 1))
                        trail_d, trail_a = compute_trail_params(assets[sym], entry_fi)

                        # ══ 6. Register position ══
                        _lev_reg = int(_SYMBOL_META.get(sym, {}).get('leverage',
                                                                       dynamic_leverage))
                        _mmr_reg = float(_mmr_sig or
                                          getattr(CFG, 'LIQ_FALLBACK_MMR', 0.02))
                        _liq_est = None
                        if getattr(CFG, 'LIQ_ENABLED', True):
                            _liq_est = compute_liquidation_price(
                                entry_price, sig.action, _lev_reg, _mmr_reg
                            )
                        open_pos_live[sym] = {
                            'action': sig.action,
                            'entry': entry_price,
                            'qty': actual_qty,
                            'sl': adapted_sl,
                            'tp1': adapted_tp,
                            'T_info': sig.T_info_val,
                            'dyn_risk': sig.dynamic_risk,
                            'entry_ts': time.time(),
                            'fill_ratio': fill_ratio,
                            'leverage': _lev_reg,
                            'trail_dist_frac': trail_d,
                            'trail_activate_frac': trail_a,
                            'liq_price_estimated': _liq_est,
                            'mmr': _mmr_reg,
                            'sl_dist_initial': float(abs(entry_price - adapted_sl)),
                            '_entry_ci': int(sig.close_idx),
                            '_trail_bars_held': 0,
                            '_trail_peak_R': 0.0,
                            '_trail_last_update_ts': 0.0,
                            '_sym': sym,
                            '_orig_score': float(sig.score),
                        }

                        log.info(f"✅ [Entry] {sig.action} {sym} @ {entry_price:.6f} "
                                 f"qty={actual_qty:.6f} (fill={fill_ratio*100:.1f}%) "
                                 f"sl={adapted_sl:.6f} tp={adapted_tp:.6f} "
                                 f"lev={_SYMBOL_META.get(sym, {}).get('leverage', '?')}x")

                        # ══ 7. Persist immediately ══
                        try:
                            _lv_save_state(state_file, open_pos_live)
                        except Exception as e:
                            log.warning(f"[State] save after entry {sym} "
                                        f"failed: {e}")

                    except Exception as e:
                        log.error(f"[Entry] {sym} exception: {e}")

                # ══ [PARITY-PATCH v1] Mark bar completed after single evaluation pass ══
                if (getattr(CFG, 'LIVE_SINGLE_PASS_PER_BAR', True)
                        and _ordered_sigs
                        and _latest_bar_key is not None
                        and _latest_bar_key not in _LIVE_CONSUMED_SIGNALS):
                    for _rem_sig in _ordered_sigs:
                        if not _is_live_signal_consumed(_rem_sig.symbol, _rem_sig):
                            _mark_live_signal_consumed(_rem_sig.symbol, _rem_sig)
                    _LIVE_CONSUMED_SIGNALS[_latest_bar_key] = time.time()
                    _save_live_consumed_signals()

            # ══ Periodic reconcile ══
            # [PERF-FIX] 1) Init to NOW (not 0.0) — skip on first loop
            #            2) Only held/pending symbols (not all 50)
            if not hasattr(run_live, '_last_reconcile'):
                run_live._last_reconcile = time.time()
            if (time.time() - run_live._last_reconcile
                    > float(getattr(CFG, 'LIVE_ORPHAN_SCAN_S', 120.0))):
                try:
                    open_pos_live = reconcile_state_machine(
                        exchange, open_pos_live, None
                    )
                except Exception as _e:
                    log.warning(f"[Reconcile] state machine failed: {_e}")
                run_live._last_reconcile = time.time()

            # ══ [LAYER 5] Warn if LiqProximity triggers too often ══
            _warn_at = int(getattr(CFG, 'LIQ_EMERGENCY_WARN_AT', 5))
            _trig = _LIQ_EMERGENCY_STATS['triggers']
            if (_trig >= _warn_at
                    and time.time() - _LIQ_EMERGENCY_STATS['last_warned_at']
                        > 600):
                log.warning(
                    f"[Liq5] WARNING: {_trig} emergency LiqProximity exits "
                    f"triggered this session. Leverage on some assets may be "
                    f"too aggressive. Consider reducing MAX_CONCURRENT_ASSETS "
                    f"or checking MMR values."
                )
                _LIQ_EMERGENCY_STATS['last_warned_at'] = time.time()

            # ══ [Analytics] live portfolio snapshot ══
            if _ANALYTICS.get('enabled'):
                try:
                    _an_heat = sum(float(p.get('dyn_risk', 0))
                                    for p in open_pos_live.values())
                    _analytics_portfolio_snapshot(
                        time.time(), cap_live, peak_cap_live,
                        len(open_pos_live), _an_heat,
                    )
                    _analytics_market_snapshot(
                        time.time(),
                        assets if 'assets' in dir() else {},
                        open_pos_live,
                    )
                except Exception:
                    pass
            
            # ══ Persist state ══
            try:
                _lv_save_state(state_file, open_pos_live)
            except Exception as e:
                log.warning(f"[State] end-of-cycle save failed: {e}")
            save_pending_orders()
            save_reversal_watchers()
            save_watched_signals()
            save_symbol_meta()
            
            # استرخاء المحرك للمزامنة الزمنية
            _loop_ok(loop_iter, open_pos_live)   # [REV-FIX v2] resets error streak + heartbeat
            sleep_time = max(0.0, cfg.LIVE_POLL_SECS - (time.time() - t0))
            if getattr(CFG, 'LIVE_WAKE_ON_CLOSE', True) and _tf_sec_local >= 60:
                _now_w = time.time()
                _next_close_w = ((int(_now_w) // _tf_sec_local) + 1) * _tf_sec_local + 0.4
                _to_close_w = _next_close_w - _now_w
                if 0.0 < _to_close_w < sleep_time:
                    sleep_time = _to_close_w
            time.sleep(sleep_time)
            
        except KeyboardInterrupt: 
            log.info("تم إيقاف الروبوت يدوياً.")
            break
        except Exception as e: 
            # [REV-FIX v2] escalate persistent failures (traceback at ERROR, alert, exit)
            _loop_error_handler(
                exchange, e,
                open_pos_live if 'open_pos_live' in dir() else None,
                state_file if 'state_file' in dir() else None)
            time.sleep(10)

# ════════════════════════════════════════════════════════════════
# § 19.5  Time-Sync Guard
# ════════════════════════════════════════════════════════════════

def _check_time_sync(exchange, warn_threshold_s: float = 30.0) -> bool:
    """
    Compare exchange server time with local time.
    Warn if drift > threshold. Returns True if OK, False if drift.
    """
    try:
        server_ms = exchange.fetch_time()
        server_s = float(server_ms) / 1000.0
        local_s = time.time()
        drift = abs(local_s - server_s)
        if drift > warn_threshold_s:
            log.warning(f"[TimeSync] local drift = {drift:.1f}s "
                        f"(> {warn_threshold_s}s) — enable NTP")
            return False
        else:
            log.info(f"[TimeSync] drift = {drift:.2f}s — OK")
            return True
    except Exception as e:
        log.debug(f"[TimeSync] check failed: {e}")
        return True  # fail open

# ════════════════════════════════════════════════════════════════
# § 20  نقطة الدخول
# ════════════════════════════════════════════════════════════════

def main():
    p = argparse.ArgumentParser(description="Quantum Thermo Trader v6.0 – Singularity Engine")
    p.add_argument("--mode",        default=os.environ.get("MODE", "backtest"), choices=["backtest","testnet","live"])
    p.add_argument("--api-key",     default=os.environ.get("BINANCE_API_KEY",""))
    p.add_argument("--api-secret",  default=os.environ.get("BINANCE_API_SECRET",""))
    p.add_argument("--capital",     type=float, default=None)
    p.add_argument("--live-capital", type=float, default=None,
                   help="Fixed trading capital for live/testnet sizing (overrides exchange free balance)")
    p.add_argument("--base-risk",   type=float, default=None)
    p.add_argument("--max-risk",    type=float, default=None)
    p.add_argument("--min-risk",    type=float, default=None)
    p.add_argument("--lambda-k",    type=float, default=None)
    p.add_argument("--leverage",    type=int,   default=None)
    p.add_argument("--sl-factor",   type=float, default=None)
    p.add_argument("--min-score",   type=int,   default=None)
    p.add_argument("--max-hold",    type=int,   default=None)
    p.add_argument("--topo-div",    type=float, default=None)
    p.add_argument("--cosm-const",  type=float, default=None)
    p.add_argument("--k-min",       type=int,   default=None)
    p.add_argument("--k-max",       type=int,   default=None)
    p.add_argument("--timeframe",
                   choices=["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
                   default="4h")
    p.add_argument("--history-days",       type=int,   default=None)
    p.add_argument("--end-date", type=str, default=None,
                   help="Backtest end date YYYY-MM-DD for reproducibility")
    p.add_argument("--no-numba", action="store_true",
                   help="Disable Numba kernels and use pure-Python fallback")
    p.add_argument("--nassets",       type=int,   default=15)
    p.add_argument("--maxcon",       type=int,   default=2)
    p.add_argument("--fill-mode",   choices=["maker", "taker", "hybrid"], default=None,
                   help="Entry execution mode (default: hybrid)")
    p.add_argument("--fill-target", type=float, default=None,
                   help="Target fill rate (0.0–1.0, default 0.90)")
    p.add_argument("--no-fill-engine", action="store_true",
                   help="Disable FillEngine and use legacy execution")
    p.add_argument("--no-parallel", action="store_true",
                   help="Disable multiprocessing (serial processing)")
    p.add_argument("--workers", type=int, default=0,
                   help="Number of parallel workers (0 = auto)")
    p.add_argument("--no-cache", action="store_true",
                   help="Disable AssetData disk cache")
    p.add_argument("--clear-cache", action="store_true",
                   help="Clear asset cache before running")
    p.add_argument("--po-pen-bps", type=float, default=None,
                   help="Post-Only penetration beyond touch (default 1.0)")
    p.add_argument("--po-wait-s", type=int, default=None,
                   help="Post-Only entry wait time (default 30s)")

    p.add_argument("--heat-max", type=float, default=None,
                   help="Portfolio heat budget (default 0.10 = 10%%)")
    p.add_argument("--no-budget", action="store_true",
                   help="Disable portfolio risk budget (legacy per-trade sizing)")
    p.add_argument("--ml-filter", action="store_true",
                   help="Enable ML signal filter (default: OFF)")
    p.add_argument("--ml-model", type=str, default=None,
                   help="Path to trained model (default: ml_filter.pkl)")
    p.add_argument("--ml-threshold", type=float, default=None,
                   help="Override ML threshold (0-1)")
    p.add_argument("--rule-filter", action="store_true",
                   help="Enable rule-based failure-pattern filter (no ML)")
    p.add_argument("--rule-min-score", type=int, default=None,
                   help="Reject if #failure-rules matched >= this (default 2)")
    p.add_argument("--max-notional", type=float, default=None,
                   help="Absolute notional cap in USD (default 100000)")
    p.add_argument("--no-dynamic-trail", action="store_true",
                   help="Use fixed TRAIL_DISTANCE instead of σ-scaled trailing")
    p.add_argument("--no-trailing", action="store_true",
                   help="Disable Trailing Stop Loss entirely (SL stays fixed)")
    p.add_argument("--trailing", action="store_true",
                   help="Force-enable Trailing Stop Loss (overrides config)")
    p.add_argument("--trail-sync-to-subbars", action="store_true",
                   help="Update peak/SL ONLY on sub-bar close (e.g., 15m) "
                        "— matches backtest exactly. No ticker, no 1m forming bar.")
    p.add_argument("--trail-kappa", type=float, default=None,
                   help="Trail multiplier on σ (default 1.5)")
    p.add_argument("--reentry-cooldown", type=int, default=None,
                   help="Bars to wait after exit before re-entry (default 3)")
    p.add_argument("--no-reentry-cooldown", action="store_true",
                   help="Disable re-entry cooldown (allow immediate re-entry)")
    p.add_argument("--no-live-cache", action="store_true",
                   help="Disable Live AssetData cache (always recompute)")
    p.add_argument("--live-cache-size", type=int, default=None,
                   help="Max Live cache entries (default 40)")
    p.add_argument("--no-fixed-price", action="store_true",
                   help="Disable fixed-price entry (allow reprice chasing)")
    # ══ [REVERSAL-CONFIRM] Touch-and-Bounce on sub-bars ══
    p.add_argument("--reversal-confirm", action="store_true",
                   help="Enable Touch-and-Bounce entry on sub-bars")
    p.add_argument("--reversal-touch-subbars", type=int, default=None,
                   help="Max sub-bars to wait for target touch (default 20)")
    p.add_argument("--reversal-bounce-subbars", type=int, default=None,
                   help="Max sub-bars after touch to confirm (default 4)")
    p.add_argument("--reversal-max-hours", type=float, default=None,
                   help="Signal validity window in hours (default 24)")
    p.add_argument("--reversal-mode", type=str, default=None,
                   choices=["close_back","two_bar",
                            "sigma_bounce","bar_color"],
                   help="Confirmation mode (default close_back)")
    p.add_argument("--reversal-kappa", type=float, default=None,
                   help="sigma multiplier for sigma_bounce (default 0.20)")
    p.add_argument("--reversal-fill", type=str, default=None,
                   choices=["target","close","best"],
                   help="Fill price source (default target)")
    # ══ [SUB-BAR ENTRY] ══
    p.add_argument("--rev-subbar-entry", action="store_true", default=None,
                   help="[SubBar Entry] الدخول عند إغلاق شمعة التأكيد "
                        "(Limit maker بدل marketable). مطابق للـ backtest.")
    p.add_argument("--no-rev-subbar-entry", action="store_true",
                   help="[SubBar Entry] تعطيل الدخول عند إغلاق شمعة التأكيد")
    p.add_argument("--rev-subbar-entry-pen-bps", type=float, default=None,
                   help="[SubBar Entry] انزلاق نحو السوق (default 2.0 bps)")
    p.add_argument("--rev-subbar-entry-max-drift-bps", type=float, default=None,
                   help="[SubBar Entry] أقصى drift قبل التحول لـ marketable "
                        "(default 15.0 bps)")
    p.add_argument("--rev-subbar-entry-marketable", action="store_true",
                   help="[SubBar Entry] استخدم Limit عند subbar_close مع "
                        "تقاطع السبريد (taker) بدل Post-Only GTX (maker)")
    # ══ [REV-FIX v3] Maker Ladder (Phase 1) ══
    p.add_argument("--rev-ladder", action="store_true",
                   help="Post-bounce 3-level maker ladder (40/35/25 at mu, mu-0.3s, mu-0.6s) instead of the single marketable limit")
    p.add_argument("--rev-ladder-qp", type=float, default=None,
                   help="Queue-priority share resting at target from registration (default 0.05, 0=off)")
    p.add_argument("--rev-ladder-wait-h", type=float, default=None,
                   help="Hours the ladder may rest after the bounce confirms (default 6)")
    # ══ [REV-FIX v4] Resting-Option Execution ══
    p.add_argument("--rev-roe", action="store_true",
                   help="Rest a post-only bid AT target before the touch; provisional position; abort if the bounce never confirms")
    p.add_argument("--rev-roe-frac", type=float, default=None,
                   help="Share of the size resting at target pre-touch (default 1.0)")
    p.add_argument("--rev-roe-offset-ticks", type=int, default=None,
                   help="Rest N ticks above target (BUY) for a higher fill probability (default 0)")
    p.add_argument("--rev-roe-fallback", type=str, default=None, choices=["skip", "marketable"],
                   help="Bounce confirmed but the resting order never filled (default skip)")
    p.add_argument("--rev-roe-max-symbols", type=int, default=None,
                   help="Symbols allowed to rest/hold provisional exposure (default = --maxcon)")
    p.add_argument("--rev-abort-kappa", type=float, default=None,
                   help="Abort level in sigma_bar*target beyond target (default 1.0; also used by the estimator)")
    p.add_argument("--confirm-entry", action="store_true",
                   help="[NEW] Enable 1-bar confirmation filter: "
                        "skip signal unless bar N+1 moves in our "
                        "direction by ≥ κ × σ_bar")
    p.add_argument("--confirm-kappa", type=float, default=None,
                   help="[NEW] Confirmation threshold (× σ_bar). "
                        "Default 0.20. Try 0.1 / 0.2 / 0.3 / 0.5.")
    p.add_argument("--po-max-attempts", type=int, default=None,
                   help="Max cancel/replace cycles (default 3)")
    p.add_argument("--po-max-drift-bps", type=float, default=None,
                   help="Abort if drift exceeds this (default 5.0)")
    p.add_argument("--po-min-accept", type=float, default=None,
                   help="Min fill ratio to accept partial (default 0.50)")
    p.add_argument("--no-pending", action="store_true",
                   help="Disable non-blocking pending orders (use legacy blocking)")
    p.add_argument("--no-smart-ohlcv", action="store_true",
                   help="Disable smart OHLCV fetch (always fetch every cycle)")
    p.add_argument("--sr-filter", action="store_true",
                   help="Enable support/resistance filter (default OFF)")
    p.add_argument("--sr-strength", type=float, default=None,
                   help="S/R strength threshold (default 1.0)")
    p.add_argument("--sr-proximity", type=float, default=None,
                   help="SL-to-level proximity (default 0.006)")
    p.add_argument("--kill-secret", type=str,
                   default=os.environ.get("KILL_SWITCH_SECRET", ""),
                   help="HMAC secret for kill switch (or KILL_SWITCH_SECRET env)")
    p.add_argument("--trade-log", type=str, default=None,
                   help="Path to trade log file (JSONL). "
                        "Default: trades_log_{mode}.jsonl")
    p.add_argument("--analytics", action="store_true",
                   help="[Analytics] Enable comprehensive output system "
                        "(manifest, extended trades, portfolio ts, market context, "
                        "24-panel PNG, HTML report)")
    p.add_argument("--analytics-dir", type=str, default=None,
                   help="[Analytics] Output directory (default: analytics)")
    p.add_argument("--analytics-no-signals", action="store_true",
                   help="[Analytics] Disable signals_candidates logging")
    p.add_argument("--analytics-no-portfolio-ts", action="store_true",
                   help="[Analytics] Disable portfolio timeseries")
    p.add_argument("--analytics-no-market-context", action="store_true",
                   help="[Analytics] Disable market context")
    p.add_argument("--analytics-no-events", action="store_true",
                   help="[Analytics] Disable position events")
    p.add_argument("--analytics-no-html", action="store_true",
                   help="[Analytics] Disable HTML report")
    p.add_argument("--analytics-no-png-v2", action="store_true",
                   help="[Analytics] Use old PNG instead of 24-panel v2")
    # ══ [SINGULARITY TIMING] ══
    p.add_argument("--sing-timing", action="store_true",
                   help="Enable Singularity timing layer (Layer 1: "
                        "EMERGING) — adjusts pending window dynamically")
    p.add_argument("--sing-active", action="store_true",
                   help="Enable Singularity timing Layer 2 (ACTIVE) — "
                        "upgrades GTX to marketable limit when resonance "
                        "is ACTIVE. Requires --sing-timing")
    p.add_argument("--sing-funding-guard", action="store_true",
                   help="Enable Singularity Layer 3A: skip entries within "
                        "30 minutes before funding time. Requires "
                        "--sing-timing")
    p.add_argument("--sing-risk-boost", action="store_true",
                   help="Enable Singularity Layer 3B: boost risk × 1.2 "
                        "when resonance is ACTIVE. Requires --sing-timing")
    # ══ [TRADE FILTER] ══
    p.add_argument("--filter", action="store_true",
                   help="Enable pre-entry trade filter (multi-signal)")
    p.add_argument("--filter-action-bias", action="store_true",
                   help="[CAUTION] Include action_buy as a rejection vote "
                        "(regime-bias risk)")
    p.add_argument("--filter-no-ema", action="store_true",
                   help="Disable ema_slope vote")
    p.add_argument("--filter-no-atr", action="store_true",
                   help="Disable high_atr vote")
    p.add_argument("--filter-no-friction", action="store_true",
                   help="Disable friction_drag vote")
    p.add_argument("--filter-min-votes", type=int, default=None,
                   help="Minimum votes to reject (default 2)")
    p.add_argument("--filter-atr-max", type=float, default=None,
                   help="Max ATR fraction (default 0.024)")
    p.add_argument("--filter-friction-max", type=float, default=None,
                   help="Max friction_drag/sl_dist (default 2.5)")
    p.add_argument("--filter-log", action="store_true",
                   help="Log every rejection at DEBUG level")
    p.add_argument("--no-kill-switch", action="store_true",
                   help="Disable kill switch")
    p.add_argument("--no-watch", action="store_true",
                   help="Disable watch-then-trigger mode "
                        "(place orders immediately, legacy behavior)")
    p.add_argument("--gauge-filter", action="store_true",
                   help="Enable Gauge filter (BUY>p60, SELL>p85)")
    p.add_argument("--gauge-buy-pct", type=float, default=None,
                   help="BUY percentile threshold (default 0.60)")
    p.add_argument("--gauge-sell-pct", type=float, default=None,
                   help="SELL percentile threshold (default 0.85)")
    p.add_argument("--gauge-disable-sell", action="store_true",
                   help="[DEPRECATED] SELL already disabled by default")

    # [ABLATION-FLAGS]
    p.add_argument("--no-apex", action="store_true",
                   help="Disable Apex exit")
    p.add_argument("--no-partial", action="store_true",
                   help="Disable Partial TP")
    p.add_argument("--no-breakeven", action="store_true",
                   help="Disable Breakeven SL")
    # ══ [BREAKEVEN ESCAPE] ══
    p.add_argument("--be-escape", action="store_true",
                   help="Force-enable breakeven-escape (reversal-"
                        "confirmed exit at entry price)")
    p.add_argument("--no-be-escape", action="store_true",
                   help="Disable breakeven-escape")
    p.add_argument("--be-escape-move-r", type=float, default=None,
                   help="Adverse move in R units to trigger escape "
                        "(default 0.30)")
    p.add_argument("--be-escape-min-profit-r", type=float, default=None,
                   help="Small profit at exit in R units (default 0.0 "
                        "= pure breakeven)")
    p.add_argument("--be-escape-ema-lookback", type=int, default=None,
                   help="EMA-200 slope lookback for confirmation "
                        "(default 50)")
    p.add_argument("--no-be-escape-ema", action="store_true",
                   help="Disable EMA-flip requirement (pure price as "
                        "trigger — RISKIER)")
    p.add_argument("--no-apex-parity", action="store_true",
                   help="Disable Apex/Topo-Div parity fix (reverts "
                        "to post-only GTX exits — NOT recommended: "
                        "live may fail to exit Apex signals)")
    p.add_argument("--be-escape-cancel-kappa", type=float, default=None,
                   help="Cancel BEEsc when bounce from extreme ≥ "
                        "κ × σ_bar × entry BEFORE touching entry. "
                        "TP is restored to its original target. "
                        "0.0 = disabled (default)")
    p.add_argument("--be-cancel-close-only", action="store_true",
                   help="BEEsc-Cancel uses CLOSED bar close for "
                        "extreme tracking + bounce (no wick, no ticker)")
    p.add_argument("--be-cancel-sr-check", action="store_true",
                   help="BEEsc-Cancel skipped if nearest swing "
                        "support/resistance was BROKEN by close")
    p.add_argument("--tp-mult", type=float, default=None,
                   help="Override TP_MULT")
    p.add_argument("--partial-tp-r", type=float, default=None,
                   help="Override PARTIAL_TP_R")
    p.add_argument("--sl-widen-mult", type=float, default=None,
                   help="Override SL_WIDEN_MULT")
    p.add_argument("--sell-only", action="store_true",
                   help="SELL-only mode")
    p.add_argument("--enable-sell", action="store_true",
                   help="Re-enable SELL signals (default: BUY-only)")
    # [SELL-RND] SELL tuning flags
    p.add_argument("--sell-min-score", type=int, default=None)
    p.add_argument("--sell-min-zdev", type=float, default=None)
    p.add_argument("--sell-gauge-pct", type=float, default=None)
    p.add_argument("--sell-require-ema-down", action="store_true")
    p.add_argument("--sell-major-only", action="store_true")
    p.add_argument("--sell-min-atr-frac", type=float, default=None)
    p.add_argument("--opp-tp", action="store_true",
                   help="Enable adaptive TP: when an opposite signal "
                        "appears on the same symbol, move the open "
                        "position's TP to the opposite's tunnel entry")
    p.add_argument("--opp-tp-score-mult", type=float, default=None,
                   help="Min score ratio (opp/entry) to trigger TP move "
                        "(default 1.20)")
    p.add_argument("--opp-tp-min-profit-r", type=float, default=None,
                   help="Minimum guaranteed profit in R units "
                        "(default 0.5)")
    p.add_argument("--opp-tp-min-delta-r", type=float, default=None,
                   help="Minimum TP improvement in R units to fire "
                        "(default 0.3)")
    p.add_argument("--opp-tp-max-age-bars", type=int, default=None,
                   help="Max age of opposite signal in bars (default 4)")
    p.add_argument("--signal-based-sl", action="store_true",
                   help="[Signal-SL] Raise SL when a same-direction new signal "
                        "appears on an open position (ratchet-only, never widens)")
    p.add_argument("--signal-sl-score-ratio", type=float, default=None,
                   help="[Signal-SL] New signal score must be >= this × original "
                        "score (default 1.5)")
    p.add_argument("--signal-sl-min-improvement", type=float, default=None,
                   help="[Signal-SL] Minimum SL improvement ratio "
                        "(default 0.005 = 0.5%%)")
    p.add_argument("--signal-sl-protect-profit", action="store_true",
                   help="[Signal-SL] Only accept SL updates that move above "
                        "entry (BUY) / below entry (SELL)")
    p.add_argument("--signal-sl-clamp-beesc", action="store_true",
                   help="[Signal-SL] Clamp SL below BEEsc level (default: "
                        "allow crossing — BEEsc disabled when crossed)")
    p.add_argument("--rescue-exit", type=str, nargs="?", const="conservative",
                   default=None,
                   choices=["conservative", "moderate", "aggressive"],
                   help="[Rescue] Enable state-based rescue exit in loss zone "
                        "(default: conservative)")
    p.add_argument("--rescue-margin", type=float, default=None,
                   help="[Rescue] Safety margin (default: 0.05)")
    p.add_argument("--rescue-floor", type=float, default=None,
                   help="[Rescue] Absolute P_floor (default: 0.15)")
    p.add_argument("--rescue-accel-kappa", type=float, default=None,
                   help="[Rescue] Accel drift coefficient (default: 0.5)")
    p.add_argument("--rescue-gauge-kappa", type=float, default=None,
                   help="[Rescue] Gauge drift coefficient (default: 0.3)")
    p.add_argument("--rescue-log-verbose", action="store_true",
                   help="[Rescue] Log every rescue check at DEBUG level")
    p.add_argument("--kmeans-n-init", type=int, default=None,
                   help="[PERF] KMeans n_init (default: 1 for speed, "
                        "use 3 for quality)")
    p.add_argument("--kmeans-max-iter", type=int, default=None,
                   help="[PERF] KMeans max_iter (default: 50 for speed, "
                        "use 100 for quality)")
    # ══ [MFAL] CLI args ══
    p.add_argument("--mfal", action="store_true",
                   help="Enable Multi-Factor Adaptive Leverage")
    p.add_argument("--mfal-no-micro", action="store_true",
                   help="Disable micro-structure factor M")
    p.add_argument("--mfal-no-time", action="store_true",
                   help="Disable time-of-day factor T")
    p.add_argument("--mfal-no-learn", action="store_true",
                   help="Disable online learning")
    p.add_argument("--mfal-weights", type=str, default=None,
                   help="Path to MFAL weights JSON")
    p.add_argument("--entry-exec", choices=["marketable", "maker"], default=None,
                   help="[Parity] Entry execution mode for BOTH backtest & live "
                        "(default: marketable)")
    p.add_argument("--no-strict-parity", action="store_true",
                   help="[Parity] Disable strict backtest/live parity fixes")
    p.add_argument("--allow-bar-cascade", action="store_true",
                   help="[Parity] Allow live to cascade into next signals of same bar")
    p.add_argument("--live-signal-max-age-s", type=float, default=None,
                   help="[Parity] Max age in seconds after bar close to accept live signal")
    p.add_argument("--rev-dip-sigma", type=float, default=None,
                   help="[RevBetter] Target dip in sigma_bar units (default 1.0)")
    p.add_argument("--rev-dip-atr-mult", type=float, default=None,
                   help="[RevBetter] Min target dip in ATR units (default 0.25)")
    p.add_argument("--rev-better-bps", type=float, default=None,
                   help="[RevBetter] Min bps improvement over original signal close (default 5.0)")
    p.add_argument("--no-rev-better-price", action="store_true",
                   help="[RevBetter] Disable better-than-signal-close gate")
    args = p.parse_args()

    # ══ [MFAL] CLI wiring ══
    try:
        if args.mfal:
            globals()['_MFAL_ENABLED'] = True
            if args.mfal_no_micro:
                globals()['_MFAL_USE_MICRO'] = False
            if args.mfal_no_time:
                globals()['_MFAL_USE_TIME'] = False
            if args.mfal_no_learn:
                globals()['_MFAL_USE_LEARNING'] = False
            if args.mfal_weights:
                globals()['_MFAL_WEIGHTS_PATH'] = str(args.mfal_weights)
            _mfal_load_weights()
            log.info(
                "[MFAL] ENABLED  "
                f"micro={_MFAL_USE_MICRO} "
                f"time={_MFAL_USE_TIME} "
                f"learn={_MFAL_USE_LEARNING}"
            )
        else:
            log.info("[MFAL] Disabled (use --mfal to enable)")
    except Exception as _e:
        log.warning(f"[MFAL] CLI wiring failed: {_e}")

    CFG.mode = args.mode
    CFG.api_key = args.api_key
    CFG.api_secret = args.api_secret
    # ══ [DOTENV] startup info (no secrets logged) ══
    try:
        if _DOTENV_LOADED > 0:
            log.info(f"[Env] Loaded {_DOTENV_LOADED} variable(s) from .env")
        else:
            log.info("[Env] No .env file found (using CLI args or shell env)")
        log.info(
            f"[Env] mode={CFG.mode}  "
            f"api_key={'SET' if CFG.api_key else 'EMPTY'}  "
            f"api_secret={'SET' if CFG.api_secret else 'EMPTY'}"
        )
    except Exception:
        pass
    if args.capital   is not None: CFG.INITIAL_CAPITAL = args.capital
    if args.live_capital is not None: CFG.LIVE_TRADING_CAPITAL = float(args.live_capital)
    if args.base_risk is not None: CFG.BASE_RISK = args.base_risk; CFG.MIN_RISK_PER_TRADE = args.base_risk
    if args.max_risk  is not None: CFG.MAX_RISK  = args.max_risk
    if args.min_risk  is not None: CFG.MIN_RISK  = args.min_risk
    if args.lambda_k  is not None: CFG.LAMBDA_KELLY = args.lambda_k
    if args.leverage  is not None: CFG.LEVERAGE  = args.leverage
    if args.sl_factor is not None: CFG.SL_FACTOR = args.sl_factor
    if args.min_score is not None: CFG.MIN_SCORE = args.min_score
    if args.max_hold  is not None: CFG.MAX_HOLD_BARS = args.max_hold
    if args.topo_div  is not None: CFG.TOPO_DIV_THRESHOLD = args.topo_div
    if args.cosm_const is not None: CFG.COSMOLOGICAL_CONSTANT = args.cosm_const
    if args.k_min     is not None: CFG.K_MIN = args.k_min
    if args.k_max     is not None: CFG.K_MAX = args.k_max
    if args.timeframe     is not None: CFG.timeframe = args.timeframe
    if args.history_days     is not None: CFG.history_days = args.history_days
    if getattr(args, "end_date", None) is not None:
        CFG.BACKTEST_END_DATE = str(args.end_date)
        log.info(f"[Backtest] end-date pinned to {args.end_date}")
    if args.po_pen_bps is not None:  CFG.PO_PENETRATION_BPS = args.po_pen_bps
    if args.po_wait_s is not None:   CFG.PO_MAX_WAIT_S = args.po_wait_s
    if args.heat_max is not None: CFG.PORTFOLIO_HEAT_MAX = args.heat_max
    if args.no_numba: CFG.NUMBA_ENABLED = False

    # ══ [RESCUE EXIT] ══
    if getattr(args, "rescue_exit", None) is not None:
        CFG.RESCUE_EXIT_ENABLED = True
        CFG.RESCUE_EXIT_MODE = str(args.rescue_exit)
        _mode = CFG.RESCUE_EXIT_MODE
        if _mode == "conservative":
            CFG.RESCUE_MARGIN = 0.05
            CFG.RESCUE_FLOOR = 0.15
            CFG.RESCUE_MIN_BARS_AFTER_BEESC = 2
        elif _mode == "moderate":
            CFG.RESCUE_MARGIN = 0.03
            CFG.RESCUE_FLOOR = 0.12
            CFG.RESCUE_MIN_BARS_AFTER_BEESC = 2
        elif _mode == "aggressive":
            CFG.RESCUE_MARGIN = 0.02
            CFG.RESCUE_FLOOR = 0.10
            CFG.RESCUE_MIN_BARS_AFTER_BEESC = 1
        log.info(
            f"[Rescue] ENABLED mode={_mode} "
            f"margin={CFG.RESCUE_MARGIN} "
            f"floor={CFG.RESCUE_FLOOR} "
            f"min_bars={CFG.RESCUE_MIN_BARS_AFTER_BEESC}"
        )
    # Per-parameter overrides
    if getattr(args, "rescue_margin", None) is not None:
        CFG.RESCUE_MARGIN = float(args.rescue_margin)
    if getattr(args, "rescue_floor", None) is not None:
        CFG.RESCUE_FLOOR = float(args.rescue_floor)
    if getattr(args, "rescue_accel_kappa", None) is not None:
        CFG.RESCUE_ACCEL_KAPPA = float(args.rescue_accel_kappa)
    if getattr(args, "rescue_gauge_kappa", None) is not None:
        CFG.RESCUE_GAUGE_KAPPA = float(args.rescue_gauge_kappa)
    if getattr(args, "rescue_log_verbose", False):
        CFG.RESCUE_LOG_VERBOSE = True
    if not getattr(args, "rescue_exit", None):
        log.info("[Rescue] DISABLED (use --rescue-exit to enable)")

    # ══ [PERF] KMeans parameter overrides ══
    if getattr(args, "kmeans_n_init", None) is not None:
        CFG.KMEANS_N_INIT = int(args.kmeans_n_init)
        log.info(f"[Perf] KMEANS_N_INIT = {CFG.KMEANS_N_INIT}")
    if getattr(args, "kmeans_max_iter", None) is not None:
        CFG.KMEANS_MAX_ITER = int(args.kmeans_max_iter)
        log.info(f"[Perf] KMEANS_MAX_ITER = {CFG.KMEANS_MAX_ITER}")

    # ══ [Level-2] Compile Numba kernels before starting ══
    _warmup_numba_kernels()
    if args.nassets     is not None: CFG.n_assets = args.nassets
    # ══ [Cache sizing] ensure capacity ≥ n_assets + safety margin ══
    _min_cache = max(50, int(CFG.n_assets * 1.5))
    if CFG.LIVE_ASSET_CACHE_MAX < _min_cache:
        CFG.LIVE_ASSET_CACHE_MAX = _min_cache
        log.info(f"[Cache] LIVE_ASSET_CACHE_MAX adjusted to {_min_cache}")
    if args.maxcon     is not None: CFG.MAX_CONCURRENT_ASSETS = args.maxcon
    if args.fill_mode is not None: CFG.FILL_ENTRY_MODE = args.fill_mode
    if args.fill_target is not None: CFG.FILL_TARGET = float(args.fill_target)
    if args.no_parallel:  CFG.PARALLEL_PROCESSING = False
    if args.workers:      CFG.PARALLEL_WORKERS = args.workers
    if args.no_cache:     CFG.ASSET_CACHE_ENABLED = False
    if args.clear_cache:
        import shutil
        # 1. Clear AssetData pickle cache
        if os.path.exists(CFG.ASSET_CACHE_DIR):
            shutil.rmtree(CFG.ASSET_CACHE_DIR)
            log.info(f"[Cache] cleared {CFG.ASSET_CACHE_DIR}")
        os.makedirs(CFG.ASSET_CACHE_DIR, exist_ok=True)
        # 2. Clear market OHLCV parquet cache
        if os.path.exists(CACHE_DIR):
            shutil.rmtree(CACHE_DIR)
            log.info(f"[Cache] cleared {CACHE_DIR}")
            os.makedirs(CACHE_DIR, exist_ok=True)
        # 3. Clear persistent state files (positions, pendings, meta, kill)
        _state_files = [
            "live_state_live.json", "live_state_testnet.json",
            "pending_orders_live.json", "pending_orders_testnet.json",
            "symbol_meta_live.json", "symbol_meta_testnet.json",
            "reversal_watchers_live.json",
            "reversal_watchers_testnet.json",
            "reversal_ledger_live.json",
            "reversal_ledger_testnet.json",
            "cache_dead_gaps.json",
            "kill_switch.json",
        ]
        for _f in _state_files:
            if os.path.exists(_f):
                try:
                    os.remove(_f)
                    log.info(f"[Clean] removed {_f}")
                except Exception as _e:
                    log.warning(f"[Clean] failed to remove {_f}: {_e}")
        # 4. Clear __pycache__ of this file's directory (safety)
        _pc = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "__pycache__")
        if os.path.exists(_pc):
            try:
                shutil.rmtree(_pc)
                log.info(f"[Clean] removed {_pc}")
            except Exception as _e:
                log.debug(f"[Clean] __pycache__ removal skipped: {_e}")
    if args.no_fill_engine: CFG.FILL_ENGINE_ENABLED = False
    if args.no_budget: CFG.BUDGET_ENABLED = False
    # ══ [TIMEFRAME SCALE] initialize before any data fetch ══
    try:
        import ccxt as _ccxt_probe
        _probe = _ccxt_probe.binance()
        CFG.TF_SCALE, CFG.TF_SECONDS, CFG.TF_HOURS = compute_tf_scale(_probe, CFG.timeframe)
    except Exception:
        CFG.TF_SCALE, CFG.TF_SECONDS, CFG.TF_HOURS = compute_tf_scale(None, CFG.timeframe)
    log.info(f"[TF] timeframe={CFG.timeframe} "
             f"TF_SCALE={CFG.TF_SCALE:.4f} "
             f"TF_SECONDS={CFG.TF_SECONDS} "
             f"TF_HOURS={CFG.TF_HOURS:.3f}")

    # ══ [TF-UNIFIED WINDOWS] اشتقاق N/W/L/ADV_BARS من الساعات ══
    # النوافذ المُعايَرة على 1h: N=24, W=20, L=10 شمعة = 24h, 20h, 10h.
    # على الأُطر الأصغر، نزيد عدد الشموع للحفاظ على نفس المدة الحقيقية.
    # على الأُطر الأكبر، نبقي العدد كما هو (لأن 24 شمعة على 4h = 96 ساعة
    # وهو كافٍ إحصائياً).
    _tf_h = max(float(CFG.TF_HOURS), 1e-6)
    _tf_scale_u = 1.0 / _tf_h   # 1h → 1.0, 4h → 0.25, 5m → 12.0

    # N/W/L: زد العدد فقط إذا كانت النافذة الحالية أقصر من المطلوب.
    _n_min = int(np.ceil(float(getattr(CFG, 'N_HOURS', 24.0)) / _tf_h))
    _w_min = int(np.ceil(float(getattr(CFG, 'W_HOURS', 20.0)) / _tf_h))
    _l_min = int(np.ceil(float(getattr(CFG, 'L_HOURS', 10.0)) / _tf_h))

    if CFG.N < _n_min:
        log.info(f"[TF-Unified] N: {CFG.N} → {_n_min} "
                 f"(لتغطية {CFG.N_HOURS:.1f}h على {CFG.timeframe})")
        CFG.N = _n_min
    if CFG.W < _w_min:
        log.info(f"[TF-Unified] W: {CFG.W} → {_w_min}")
        CFG.W = _w_min
    if CFG.L < _l_min:
        log.info(f"[TF-Unified] L: {CFG.L} → {_l_min}")
        CFG.L = _l_min

    # ADV_BARS: اضبطه على 24 ساعة بالضبط
    _adv_h = float(getattr(CFG, 'ADV_HOURS', 24.0))
    CFG.ADV_BARS = max(1, int(round(_adv_h / _tf_h)))
    log.info(f"[TF-Unified] N={CFG.N} W={CFG.W} L={CFG.L} "
             f"ADV_BARS={CFG.ADV_BARS} (σ≈{CFG.TF_SCALE:.2f}× 1h)")

    # ══ [SMART DATA AUTO-CONFIG] ══
    # Applies to BOTH backtest and live/testnet. Backtest prioritizes
    # statistical power (max history); live/testnet prioritize lightness.
    # User override via --history-days is respected but physically clamped.
    _user_hd = args.history_days if args.history_days is not None else None
    _hd, _tb, _mb, _src, _qual = _resolve_data_params(
        CFG, CFG.mode, CFG.TF_HOURS, user_history_days=_user_hd
    )

    if CFG.mode == "backtest":
        CFG.history_days = int(_hd)
        log.info(f"[Data] mode=backtest | tf={CFG.timeframe} | "
                 f"history={_hd}d ({_tb} bars/symbol) | "
                 f"quality={_qual} | source={_src}")
    else:
        CFG.LIVE_HISTORY_DAYS         = int(_hd)
        CFG.LIVE_TAIL_BARS            = int(_tb)
        CFG.LIVE_MIN_BARS_FOR_PROCESS = int(_mb)
        log.info(f"[Data] mode={CFG.mode} | tf={CFG.timeframe} | "
                 f"history={_hd}d | tail={_tb} bars/sym | "
                 f"min_for_process={_mb} bars | "
                 f"quality={_qual} | source={_src}")

    # Quality indicators
    _strict = 2 * int(CFG.K_MAX) * int(getattr(CFG, 'K_MIN_TRAIN_POINTS_PER_CLUSTER', 100)) + int(CFG.N)
    if _qual == "full":
        log.info(f"[Data] K can reach K_MAX={CFG.K_MAX} "
                 f"(tail ≥ strict_min={_strict}).")
    elif _qual == "reduced":
        _k_est = max(int(CFG.K_MIN), _tb // 2 // int(getattr(CFG, 'K_MIN_TRAIN_POINTS_PER_CLUSTER', 100)))
        _k_est = min(_k_est, int(CFG.K_MAX))
        log.info(f"[Data] K will be capped near {_k_est} "
                 f"(tail < strict_min={_strict}). "
                 f"Normal for large TFs (4h, 1d) or low --history-days.")
    else:  # degraded
        log.warning(
            f"[Data] degraded quality: tail={_tb} < strict_min/2={_strict//2}. "
            f"Many assets may be skipped by degenerate detection. "
            f"Recommended minimum for {CFG.timeframe}: "
            f"--history-days {int(np.ceil(_strict * 1.4 * CFG.TF_HOURS / 24))}."
        )

    if args.ml_filter:
        CFG.ML_FILTER_ENABLED = True
        if args.ml_model:
            CFG.ML_FILTER_MODEL_PATH = args.ml_model
        if args.ml_threshold is not None:
            CFG.ML_FILTER_THRESHOLD = float(args.ml_threshold)

        if not _load_ml_filter():
            log.error("[ML] failed to load model — disabling filter")
            CFG.ML_FILTER_ENABLED = False
        else:
            # ══ [ML Live Tracking] reset counters ══
            _ML_LIVE_STATS['unique_seen'] = 0
            _ML_LIVE_STATS['unique_kept'] = 0
            _ML_LIVE_STATS['unique_rejected'] = 0
            _ML_LIVE_STATS['last_seen'] = {}
            log.info(f"[ML] Filter enabled @ threshold={CFG.ML_FILTER_THRESHOLD:.3f}")
    if args.rule_filter:
        CFG.RULE_FILTER_ENABLED = True
    if args.rule_min_score is not None:
        CFG.RULE_MIN_SCORE = int(args.rule_min_score)
    if args.max_notional is not None:
        CFG.MAX_ABS_NOTIONAL = float(args.max_notional)
    if getattr(args, "no_strict_parity", False):
        CFG.PARITY_STRICT_BACKTEST = False
        log.warning("[Parity] PARITY_STRICT_BACKTEST DISABLED")
    if getattr(args, "allow_bar_cascade", False):
        CFG.LIVE_SINGLE_PASS_PER_BAR = False
        log.warning("[Parity] LIVE_SINGLE_PASS_PER_BAR DISABLED (cascade allowed)")
    if getattr(args, "entry_exec", None) is not None:
        CFG.LIVE_ENTRY_MARKETABLE = (args.entry_exec == "marketable")
    if getattr(args, "live_signal_max_age_s", None) is not None:
        CFG.LIVE_SIGNAL_MAX_AGE_S = float(args.live_signal_max_age_s)
    log.info(f"[Parity] strict={CFG.PARITY_STRICT_BACKTEST} "
             f"entry_exec={'marketable' if CFG.LIVE_ENTRY_MARKETABLE else 'maker'} "
             f"single_pass_bar={CFG.LIVE_SINGLE_PASS_PER_BAR}")

    if args.no_dynamic_trail:
        CFG.TRAIL_DYNAMIC = False
        # [SUB-BAR-GATE] Auto-enable sub-bar-only trailing in live/testnet
        # so live matches backtest (SL updates once per sub-bar close).
        if CFG.mode in ('live', 'testnet') and not CFG.TRAIL_USE_SUBBARS_ONLY:
            CFG.TRAIL_USE_SUBBARS_ONLY = True
            CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC = min(
                float(CFG.PROTECTIVE_SYNC_MIN_STEP_FRAC),
                float(CFG.TRAIL_MIN_STEP),
            )
            log.info(
                "[Trail] --no-dynamic-trail in live → "
                "TRAIL_USE_SUBBARS_ONLY=True (SL updates only on "
                "sub-bar close, parity with backtest)"
            )
    if args.no_trailing:
        CFG.TRAIL_ENABLED = False
        log.info("[Trail] Trailing Stop Loss DISABLED — SL is fixed")
    elif args.trailing:
        CFG.TRAIL_ENABLED = True
        log.info("[Trail] Trailing Stop Loss FORCED ON")
    if getattr(args, "trail_sync_to_subbars", False):
        CFG.TRAIL_USE_SUBBARS_ONLY = True
        _sub_tf_for_log = _get_subbars_tf(CFG.timeframe) or CFG.timeframe
        log.info(
            f"[Trail] SUB-BAR PARITY ON: peak/SL update only on "
            f"sub-bar close ({_sub_tf_for_log}). "
            f"No ticker, no 1m forming bar. Matches backtest exactly."
        )
    if args.trail_kappa is not None:
        CFG.TRAIL_KAPPA = float(args.trail_kappa)
    if args.reentry_cooldown is not None:
        CFG.REENTRY_COOLDOWN_BARS = int(args.reentry_cooldown)
    if args.no_reentry_cooldown:
        CFG.REENTRY_COOLDOWN_ENABLED = False
    if args.no_live_cache:
        CFG.LIVE_ASSET_CACHE_ENABLED = False
    if args.live_cache_size is not None:
        CFG.LIVE_ASSET_CACHE_MAX = int(args.live_cache_size)
    if args.no_fixed_price:
        CFG.PO_FIXED_PRICE = False
        log.info("[Backtest] --no-fixed-price: entry target will be derived "
                 "from close[sig.close_idx] × (1 ± PO_PENETRATION_BPS)")
    # ══ [REVERSAL-CONFIRM] wiring ══
    if getattr(args, "reversal_confirm", False):
        CFG.REVERSAL_CONFIRM_ENABLED = True
    if getattr(args, "reversal_touch_subbars", None) is not None:
        CFG.REVERSAL_TOUCH_SUBBARS = int(args.reversal_touch_subbars)
    if getattr(args, "reversal_bounce_subbars", None) is not None:
        CFG.REVERSAL_BOUNCE_SUBBARS = int(args.reversal_bounce_subbars)
    if getattr(args, "reversal_max_hours", None) is not None:
        CFG.REVERSAL_MAX_HOURS = float(args.reversal_max_hours)
    if getattr(args, "reversal_mode", None) is not None:
        CFG.REVERSAL_CONFIRM_MODE = str(args.reversal_mode)
    if getattr(args, "reversal_kappa", None) is not None:
        CFG.REVERSAL_CONFIRM_KAPPA = float(args.reversal_kappa)
    if getattr(args, "reversal_fill", None) is not None:
        CFG.REVERSAL_FILL_AT = str(args.reversal_fill)
    # ══ [SUB-BAR ENTRY] wiring ══
    if getattr(args, "no_rev_subbar_entry", False):
        CFG.REV_SUBBAR_ENTRY_ENABLED = False
        log.info("[SubBar-Entry] DISABLED (using marketable)")
    elif getattr(args, "rev_subbar_entry", None):
        CFG.REV_SUBBAR_ENTRY_ENABLED = True
        log.info("[SubBar-Entry] ENABLED (limit at confirm bar close)")
    if getattr(args, "rev_subbar_entry_pen_bps", None) is not None:
        CFG.REV_SUBBAR_ENTRY_PEN_BPS = float(args.rev_subbar_entry_pen_bps)
    if getattr(args, "rev_subbar_entry_max_drift_bps", None) is not None:
        CFG.REV_SUBBAR_ENTRY_MAX_DRIFT_BPS = float(
            args.rev_subbar_entry_max_drift_bps
        )
    if getattr(args, "rev_subbar_entry_marketable", False):
        CFG.REV_SUBBAR_ENTRY_MARKETABLE = True
    if CFG.REV_SUBBAR_ENTRY_ENABLED:
        _mkt = 'marketable (taker)' if CFG.REV_SUBBAR_ENTRY_MARKETABLE else 'Post-Only (maker)'
        log.info(f"[SubBar-Entry] pen={CFG.REV_SUBBAR_ENTRY_PEN_BPS:.1f}bps "
                 f"max_drift={CFG.REV_SUBBAR_ENTRY_MAX_DRIFT_BPS:.1f}bps "
                 f"mode={_mkt}")
    # ══ [REV-FIX v3] Maker Ladder wiring ══
    if getattr(args, "rev_ladder", False):
        CFG.REV_LADDER_ENABLED = True
    if getattr(args, "rev_ladder_qp", None) is not None:
        CFG.REV_LADDER_QP_PCT = float(args.rev_ladder_qp)
    if getattr(args, "rev_ladder_wait_h", None) is not None:
        CFG.REV_LADDER_MAX_WAIT_S = float(args.rev_ladder_wait_h) * 3600.0
    if CFG.REV_LADDER_ENABLED:
        if not CFG.REVERSAL_CONFIRM_ENABLED:
            log.warning("[Ladder] --rev-ladder needs --reversal-confirm; ladder disabled")
            CFG.REV_LADDER_ENABLED = False
        else:
            log.info(f"[Ladder] ENABLED levels={CFG.REV_LADDER_OFFSETS_SIGMA} "
                     f"weights={CFG.REV_LADDER_WEIGHTS} qp={CFG.REV_LADDER_QP_PCT} "
                     f"wait={CFG.REV_LADDER_MAX_WAIT_S/3600:.1f}h  "
                     f"NOTE: backtest does not model the ladder; evaluate ladder_stats_<mode>.csv")
    # ══ [REV-FIX v4] ROE wiring ══
    if getattr(args, "rev_roe", False):
        CFG.REV_ROE_ENABLED = True
    if getattr(args, "rev_roe_frac", None) is not None:
        CFG.REV_ROE_FRAC = float(args.rev_roe_frac)
    if getattr(args, "rev_roe_offset_ticks", None) is not None:
        CFG.REV_ROE_OFFSET_TICKS = int(args.rev_roe_offset_ticks)
    if getattr(args, "rev_roe_fallback", None) is not None:
        CFG.REV_ROE_FALLBACK = str(args.rev_roe_fallback)
    if getattr(args, "rev_roe_max_symbols", None) is not None:
        CFG.REV_ROE_MAX_SYMBOLS = int(args.rev_roe_max_symbols)
    if getattr(args, "rev_abort_kappa", None) is not None:
        CFG.REV_ABORT_KAPPA = float(args.rev_abort_kappa)
    if CFG.REV_ROE_ENABLED:
        if not CFG.REVERSAL_CONFIRM_ENABLED:
            log.warning("[ROE] --rev-roe needs --reversal-confirm; ROE disabled")
            CFG.REV_ROE_ENABLED = False
        else:
            if CFG.REV_LADDER_ENABLED:
                log.warning("[ROE] ROE and the ladder are mutually exclusive: ladder disabled")
                CFG.REV_LADDER_ENABLED = False
            log.info(f"[ROE] ENABLED frac={CFG.REV_ROE_FRAC} offset={CFG.REV_ROE_OFFSET_TICKS}tk "
                     f"fallback={CFG.REV_ROE_FALLBACK} abort_kappa={CFG.REV_ABORT_KAPPA} "
                     f"max_symbols={CFG.REV_ROE_MAX_SYMBOLS or CFG.MAX_CONCURRENT_ASSETS}  "
                     f"NOTE: unconfirmed touches are flattened - see roe_stats_<mode>.csv")
    if getattr(args, "rev_dip_sigma", None) is not None:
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
                 f"({CFG.REV_BETTER_PRICE_BUFFER_BPS:.1f}bps)")

    if getattr(args, "confirm_entry", False):
        CFG.CONFIRM_ENTRY_ENABLED = True
        log.info("[Confirm] 1-bar confirmation entry ENABLED")
    if getattr(args, "confirm_kappa", None) is not None:
        CFG.CONFIRM_KAPPA = float(args.confirm_kappa)
        log.info(f"[Confirm] CONFIRM_KAPPA = {CFG.CONFIRM_KAPPA}")

    if args.po_max_attempts is not None:
        CFG.PO_MAX_ATTEMPTS = int(args.po_max_attempts)
    if args.po_max_drift_bps is not None:
        CFG.PO_MAX_DRIFT_BPS = float(args.po_max_drift_bps)
    if args.po_min_accept is not None:
        CFG.PO_MIN_ACCEPT_RATIO = float(args.po_min_accept)
    if args.no_pending:
        CFG.PENDING_ENABLED = False
    if args.no_smart_ohlcv:
        CFG.SMART_OHLCV_ENABLED = False
    if args.sr_filter:
        CFG.SR_FILTER_ENABLED = True
    if args.sr_strength is not None:
        CFG.SR_STRENGTH_THRESHOLD = float(args.sr_strength)
    if args.sr_proximity is not None:
        CFG.SR_SL_PROXIMITY = float(args.sr_proximity)
    if args.kill_secret:
        CFG.KILL_SWITCH_SECRET = args.kill_secret
    if args.no_kill_switch:
        CFG.KILL_SWITCH_ENABLED = False
    if args.no_watch:
        CFG.WATCH_MODE_ENABLED = False
        log.info("[Watch] Watch-then-trigger DISABLED — legacy immediate placement")
    else:
        if CFG.WATCH_MODE_ENABLED:
            log.info("[Watch] Watch-then-trigger ENABLED "
                     f"(κ_prox={CFG.WATCH_PROX_KAPPA}, "
                     f"swing_lookback={CFG.WATCH_SWING_LOOKBACK}, "
                     f"phase1_timeout={CFG.WATCH_PHASE1_TIMEOUT_BARS_1H}h)")
        else:
            log.info("[Watch] Watch-then-trigger DISABLED (Config default) — "
                     f"legacy immediate placement")

    if args.gauge_filter:
        CFG.GAUGE_FILTER_ENABLED = True
        log.info("[Gauge] Filter ENABLED")
    if args.gauge_buy_pct is not None:
        CFG.GAUGE_PERCENTILE_BUY = float(args.gauge_buy_pct)
    if args.gauge_sell_pct is not None:
        CFG.GAUGE_PERCENTILE_SELL = float(args.gauge_sell_pct)
    if args.gauge_disable_sell:
        CFG.GAUGE_DISABLE_SELL = True
        log.info("[Gauge] SELL DISABLED — BUY-only mode")
    # [ABLATION-FLAGS]
    if getattr(args, "no_apex", False):
        CFG.APEX_ENABLED = False
        log.info("[Ablation] APEX DISABLED")
    if getattr(args, "no_partial", False):
        CFG.PARTIAL_TP_ENABLED = False
        log.info("[Ablation] PARTIAL_TP DISABLED")
    if getattr(args, "no_breakeven", False):
        CFG.BREAKEVEN_ENABLED = False
        log.info("[Ablation] BREAKEVEN DISABLED")
    if getattr(args, "tp_mult", None) is not None:
        CFG.TP_MULT = float(args.tp_mult)
        log.info(f"[Ablation] TP_MULT = {CFG.TP_MULT}")
    if getattr(args, "partial_tp_r", None) is not None:
        CFG.PARTIAL_TP_R = float(args.partial_tp_r)
        log.info(f"[Ablation] PARTIAL_TP_R = {CFG.PARTIAL_TP_R}")
    if getattr(args, "sl_widen_mult", None) is not None:
        CFG.SL_WIDEN_MULT = float(args.sl_widen_mult)
        log.info(f"[Ablation] SL_WIDEN_MULT = {CFG.SL_WIDEN_MULT}")
    if getattr(args, "sell_only", False):
        CFG.SELL_ONLY = True
        CFG.GAUGE_DISABLE_BUY = True
        log.info("[Ablation] SELL_ONLY — BUY signals rejected")
    # ═══ [ABLATION-FLAGS] ═══
    if getattr(args, "no_apex", False):
        CFG.APEX_ENABLED = False
        log.info("[Ablation] APEX DISABLED")
    if getattr(args, "no_partial", False):
        CFG.PARTIAL_TP_ENABLED = False
        log.info("[Ablation] PARTIAL_TP DISABLED")
    if getattr(args, "no_breakeven", False):
        CFG.BREAKEVEN_ENABLED = False
        log.info("[Ablation] BREAKEVEN DISABLED")
    if getattr(args, "tp_mult", None) is not None:
        CFG.TP_MULT = float(args.tp_mult)
        log.info(f"[Ablation] TP_MULT = {CFG.TP_MULT}")
    if getattr(args, "partial_tp_r", None) is not None:
        CFG.PARTIAL_TP_R = float(args.partial_tp_r)
        log.info(f"[Ablation] PARTIAL_TP_R = {CFG.PARTIAL_TP_R}")
    if getattr(args, "sl_widen_mult", None) is not None:
        CFG.SL_WIDEN_MULT = float(args.sl_widen_mult)
        log.info(f"[Ablation] SL_WIDEN_MULT = {CFG.SL_WIDEN_MULT}")
    if getattr(args, "sell_only", False):
        CFG.GAUGE_DISABLE_BUY = True
        log.info("[Ablation] BUY DISABLED — SELL-only mode")
    if getattr(args, "enable_sell", False):
        CFG.GAUGE_DISABLE_SELL = False
        CFG.SELL_ENABLED = True
        log.info("[Gauge] SELL RE-ENABLED — experimental mode")
    # [SELL-RND] wiring
    if args.sell_min_score is not None:
        CFG.SELL_MIN_SCORE = int(args.sell_min_score)
    if args.sell_min_zdev is not None:
        CFG.SELL_MIN_ZDEV = float(args.sell_min_zdev)
    if args.sell_gauge_pct is not None:
        CFG.SELL_GAUGE_PCT = float(args.sell_gauge_pct)
    if args.sell_require_ema_down:
        CFG.SELL_REQUIRE_EMA_DOWN = True
    if args.sell_major_only:
        CFG.SELL_MAJOR_ONLY = True
    if args.sell_min_atr_frac is not None:
        CFG.SELL_MIN_ATR_FRAC = float(args.sell_min_atr_frac)

    # ══ [BREAKEVEN ESCAPE] ══
    if getattr(args, "no_be_escape", False):
        CFG.BREAKEVEN_ESCAPE_ENABLED = False
        log.info("[BEEsc] DISABLED via --no-be-escape")
    elif getattr(args, "be_escape", False):
        CFG.BREAKEVEN_ESCAPE_ENABLED = True
        log.info("[BEEsc] ENABLED via --be-escape")
    if getattr(args, "be_escape_move_r", None) is not None:
        CFG.BREAKEVEN_ESCAPE_PRICE_MOVE_R = float(args.be_escape_move_r)
    if getattr(args, "be_escape_min_profit_r", None) is not None:
        CFG.BREAKEVEN_ESCAPE_MIN_PROFIT_R = float(
            args.be_escape_min_profit_r)
    if getattr(args, "be_escape_ema_lookback", None) is not None:
        CFG.BREAKEVEN_ESCAPE_EMA_LOOKBACK = int(
            args.be_escape_ema_lookback)
    if getattr(args, "no_be_escape_ema", False):
        CFG.BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP = False
        log.warning("[BEEsc] EMA-flip requirement DISABLED — "
                    "HIGHER risk of premature exit")
    if getattr(args, "be_escape_cancel_kappa", None) is not None:
        CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA = float(
            args.be_escape_cancel_kappa)
    if getattr(args, "be_cancel_close_only", False):
        CFG.BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY = True
    if getattr(args, "be_cancel_sr_check", False):
        CFG.BREAKEVEN_ESCAPE_CANCEL_SR_CHECK = True
    if CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA > 0:
        log.info(
            f"[BEEsc] CANCEL enabled: κ="
            f"{CFG.BREAKEVEN_ESCAPE_CANCEL_KAPPA} × σ_bar — "
            f"BEEsc will be undone if bounce from extreme exceeds "
            f"this threshold before touching entry"
        )
        log.info(
            f"[BEEsc] CANCEL mode: close_only="
            f"{CFG.BREAKEVEN_ESCAPE_CANCEL_CLOSE_ONLY} "
            f"sr_check={CFG.BREAKEVEN_ESCAPE_CANCEL_SR_CHECK} "
            f"sr_lookback={CFG.BREAKEVEN_ESCAPE_CANCEL_SR_LOOKBACK}"
        )
    if CFG.BREAKEVEN_ESCAPE_ENABLED:
        log.info(
            f"[BEEsc] ENABLED | move_R="
            f"{CFG.BREAKEVEN_ESCAPE_PRICE_MOVE_R} "
            f"min_profit_R={CFG.BREAKEVEN_ESCAPE_MIN_PROFIT_R} "
            f"require_ema={CFG.BREAKEVEN_ESCAPE_REQUIRE_EMA_FLIP} "
            f"ema_lookback={CFG.BREAKEVEN_ESCAPE_EMA_LOOKBACK}"
        )
    # ══ [APEX-PARITY] wiring ══
    if getattr(args, "no_apex_parity", False):
        CFG.PO_EXIT_APEX_URGENT = False
        CFG.PO_EXIT_APEX_MARKET_FALLBACK = False
        log.warning("[Apex-Parity] DISABLED via --no-apex-parity "
                    "(NOT recommended: live may fail to exit Apex)")
    else:
        log.info(
            f"[Apex-Parity] ENABLED | urgent="
            f"{CFG.PO_EXIT_APEX_URGENT} "
            f"market_fallback={CFG.PO_EXIT_APEX_MARKET_FALLBACK} "
            f"(Apex/Topo-Div → taker exits in backtest, "
            f"marketable+fallback in live)"
        )

    # ══ [OppTP] Opposite-Signal Adaptive TP ══
    if args.opp_tp:
        CFG.OPP_TP_ENABLED = True
        if args.opp_tp_score_mult is not None:
            CFG.OPP_TP_SCORE_MULT = float(args.opp_tp_score_mult)
        if args.opp_tp_min_profit_r is not None:
            CFG.OPP_TP_MIN_PROFIT_R = float(args.opp_tp_min_profit_r)
        if args.opp_tp_min_delta_r is not None:
            CFG.OPP_TP_MIN_DELTA_R = float(args.opp_tp_min_delta_r)
        if args.opp_tp_max_age_bars is not None:
            CFG.OPP_TP_MAX_AGE_BARS = int(args.opp_tp_max_age_bars)
        log.info("[OppTP] Opposite-Signal Adaptive TP ENABLED")
        log.info(f"[OppTP]  score_mult={CFG.OPP_TP_SCORE_MULT}, "
                 f"min_profit_R={CFG.OPP_TP_MIN_PROFIT_R}, "
                 f"min_delta_R={CFG.OPP_TP_MIN_DELTA_R}, "
                 f"max_age={CFG.OPP_TP_MAX_AGE_BARS}")
    else:
        log.info("[OppTP] Opposite-Signal Adaptive TP DISABLED")

    if getattr(args, "signal_based_sl", False):
        CFG.SIGNAL_BASED_SL_ENABLED = True
        log.info("[Signal-SL] ENABLED — same-direction signals may raise SL "
                 "(ratchet-only, event-driven)")
        if args.signal_sl_score_ratio is not None:
            CFG.SIGNAL_SL_MIN_SCORE_RATIO = float(args.signal_sl_score_ratio)
            log.info(f"[Signal-SL] score_ratio = {CFG.SIGNAL_SL_MIN_SCORE_RATIO}")
        if args.signal_sl_min_improvement is not None:
            CFG.SIGNAL_SL_MIN_IMPROVEMENT = float(args.signal_sl_min_improvement)
            log.info(f"[Signal-SL] min_improvement = "
                     f"{CFG.SIGNAL_SL_MIN_IMPROVEMENT*100:.2f}%")
        if args.signal_sl_protect_profit:
            CFG.SIGNAL_SL_PROTECT_PROFIT_ONLY = True
            log.info("[Signal-SL] protect_profit = ON")
        if args.signal_sl_clamp_beesc:
            CFG.SIGNAL_SL_ALLOW_ABOVE_BEESC = False
            log.info("[Signal-SL] BEEsc clamp = ON (SL cannot cross BEEsc)")
        else:
            log.info("[Signal-SL] BEEsc clamp = OFF "
                     "(SL may cross BEEsc → BEEsc disabled for that trade)")
    else:
        log.info("[Signal-SL] Disabled (use --signal-based-sl to enable)")
    # ══ [TRADE FILTER] ══
    if args.filter:
        CFG.FILTER_ENABLED = True
        log.info("[Filter] Trade filter ENABLED")
    if args.filter_action_bias:
        CFG.FILTER_USE_ACTION_BIAS = True
        log.warning("[Filter] action_bias vote ENABLED — regime-bias risk!")
    if args.filter_no_ema:
        CFG.FILTER_USE_EMA_SLOPE = False
    if args.filter_no_atr:
        CFG.FILTER_USE_HIGH_ATR = False
    if args.filter_no_friction:
        CFG.FILTER_USE_FRICTION_DRAG = False
    if args.filter_min_votes is not None:
        CFG.FILTER_MIN_VOTES = int(args.filter_min_votes)
    if args.filter_atr_max is not None:
        CFG.FILTER_ATR_FRAC_MAX = float(args.filter_atr_max)
    if args.filter_friction_max is not None:
        CFG.FILTER_FRICTION_DRAG_MAX = float(args.filter_friction_max)
    if args.filter_log:
        CFG.FILTER_LOG_REJECTIONS = True
    # ══ [SINGULARITY TIMING] ══
    if args.sing_timing:
        CFG.SING_TIMING_ENABLED = True
        log.info("[Sing-Timing] Layer 1 (EMERGING) ENABLED")
        log.info("[Sing-Timing] - DORMANT  → default timeout")
        log.info("[Sing-Timing] - EMERGING → shortened timeout")
        log.info("[Sing-Timing] - ACTIVE   → minimal timeout")
        log.info("[Sing-Timing] - DECAYING → order cancelled")
        # ══ [PARITY-CHECK] التحقق من أن الباكتيست والـ Live
        # سيستخدمان نفس المنطق.
        if CFG.mode == "backtest":
            log.info("[Sing-Timing] Backtest simulation ENABLED "
                     "(precompute_entry_fills + simulate_portfolio)")
    if args.sing_active:
        if not args.sing_timing:
            log.warning(
                "[Sing-Timing] --sing-active requires --sing-timing — "
                "enabling both"
            )
            CFG.SING_TIMING_ENABLED = True
        CFG.SING_ACTIVE_MARKETABLE = True
        log.info("[Sing-Timing] Layer 2 (ACTIVE → Marketable) ENABLED")
        log.info("[Sing-Timing] - ACTIVE + slip ≤ 15bps → marketable limit")
        log.info("[Sing-Timing] - ACTIVE + slip > 15bps → fallback to GTX")
        log.info("[Sing-Timing] - Taker fee applies to marketable fills")

    if args.sing_funding_guard:
        if not args.sing_timing:
            log.warning(
                "[Sing-Timing] --sing-funding-guard requires "
                "--sing-timing — enabling it"
            )
            CFG.SING_TIMING_ENABLED = True
        CFG.SING_FUNDING_GUARD_ENABLED = True
        log.info("[Sing-Timing] Layer 3A (Funding Guard) ENABLED")
        log.info(
            f"[Sing-Timing] - Skip entries within "
            f"{CFG.SING_FUNDING_GUARD_MINUTES} min of funding "
            f"({CFG.SING_FUNDING_HOURS_UTC} UTC)"
        )
    if args.sing_risk_boost:
        if not args.sing_timing:
            log.warning(
                "[Sing-Timing] --sing-risk-boost requires "
                "--sing-timing — enabling it"
            )
            CFG.SING_TIMING_ENABLED = True
        CFG.SING_RISK_BOOST_ENABLED = True
        log.info("[Sing-Timing] Layer 3B (Resonance Risk Boost) ENABLED")
        log.info(
            f"[Sing-Timing] - ACTIVE → risk × "
            f"{CFG.SING_RISK_BOOST_ACTIVE}"
        )
        log.info(
            f"[Sing-Timing] - EMERGING → risk × "
            f"{CFG.SING_RISK_BOOST_EMERGING}"
        )


    print("╔"+"═"*70+"╗")
    print(f"  [Level-1] Parallel: {CFG.PARALLEL_PROCESSING}  "
          f"Cache: {CFG.ASSET_CACHE_ENABLED}")
    print(f"  [Level-2] Numba: {_NUMBA_AVAILABLE and CFG.NUMBA_ENABLED}\n")
    print(f"║  محرك التداول الثرموديناميكي الكمي v6.0 – Singularity Engine     ║")
    print(f"║  الوضع: {CFG.mode.upper():10s}  |  رأس المال: ${CFG.INITIAL_CAPITAL:.2f}              ║")
    print("╠"+"═"*70+"╣")
    print(f"║  ① Boltzmann Kelly: BASE={CFG.BASE_RISK*100:.1f}%  λ={CFG.LAMBDA_KELLY}  [{CFG.MIN_RISK*100:.1f}%–{CFG.MAX_RISK*100:.1f}%]  ║")
    print(f"║  ② Topo-Divergence: ε={CFG.TOPO_DIV_THRESHOLD}  (حتمية هندسية)              ║")
    print(f"║  ③ Dynamic-K:       [{CFG.K_MIN}–{CFG.K_MAX}]  (SNR ∝ 1/m)                     ║")
    print(f"║  ④ Cosmological Λ:  {CFG.COSMOLOGICAL_CONSTANT}  (De Sitter drift)                  ║")
    print(f"║  ⑤ T_sync EMA-accel: فلتر التشابك عبر المقاييس                  ║")
    print("╚"+"═"*70+"╝\n")

    # ══ [Cache-Health] Reset stats ══
    _CACHE_HEALTH['files_scanned'] = 0
    _CACHE_HEALTH['issues_fixed_local'] = 0
    _CACHE_HEALTH['gaps_found'] = 0
    _CACHE_HEALTH['bars_refetched'] = 0
    _CACHE_HEALTH['files_saved'] = 0

    # ══ [TradeLog] تهيئة تسجيل الصفقات ══
    _trade_log_init(CFG.mode, args.trade_log)
    
    # ══ [Analytics] CLI wiring ══
    if getattr(args, "analytics", False):
        CFG.ANALYTICS_ENABLED = True
        if args.analytics_dir:
            CFG.ANALYTICS_OUTPUT_DIR = str(args.analytics_dir)
        if getattr(args, "analytics_no_signals", False):
            CFG.ANALYTICS_LOG_SIGNALS = False
        if getattr(args, "analytics_no_portfolio_ts", False):
            CFG.ANALYTICS_LOG_PORTFOLIO_TS = False
        if getattr(args, "analytics_no_market_context", False):
            CFG.ANALYTICS_LOG_MARKET_CONTEXT = False
        if getattr(args, "analytics_no_events", False):
            CFG.ANALYTICS_LOG_POSITION_EVENTS = False
        if getattr(args, "analytics_no_html", False):
            CFG.ANALYTICS_HTML_REPORT = False
        if getattr(args, "analytics_no_png_v2", False):
            CFG.ANALYTICS_EXPANDED_PNG = False
        log.info(f"[Analytics] ENABLED — output: {CFG.ANALYTICS_OUTPUT_DIR}/<run_id>/")
    else:
        log.info("[Analytics] Disabled (use --analytics to enable)")

    # 1. وضع الباك-تيست
    if CFG.mode == "backtest":
        run_backtest(CFG)
        return

    # 2. وضع Live أو Testnet
    try:
        import ccxt
    except ImportError:
        log.error("pip install ccxt")
        return

    if not CFG.api_key or not CFG.api_secret:
        log.error("--api-key و --api-secret مطلوبان للتداول الحي")
        return

    exchange = ccxt.binance({
        'apiKey': CFG.api_key,
        'secret': CFG.api_secret,
        'enableRateLimit': True,
        'options': {'defaultType': 'future',
                    'adjustForTimeDifference': True,   # [REV-FIX v2]
                    'recvWindow': 20000}
    })
    # ══ [TimeSync] verify before run ══
    _check_time_sync(exchange)

    if CFG.mode == "testnet":
        # تم تحديث الدالة لتدعم خوادم Demo Trading الجديدة الخاصة بـ Binance
        exchange.enable_demo_trading(True) 

    run_live(CFG, exchange)

if __name__=="__main__":
    main()

# to run the project use the command 
# trading_published_pro_1h_fixed_LV_v4.py --nassets 100 --timeframe 4h --enable-sell --sell-gauge-pct 100 --tp-mult 7 --sl-widen-mult 0.8 --partial-tp-r 3 --maxcon 4 --workers 4 --history-days 730 --po-wait-s 300 --be-escape --be-escape-move-r 0.3 --be-escape-min-profit-r 0.1 --no-be-escape-ema --no-dynamic-trail --heat-max 0.05 --capital 14.14 --rule-filter --rule-min-score 3  --history-days 185 --timeframe 1h --analytics

# [LIVE-PARITY-FIXES] applied
# [LIVE-BEESC-FIX-APPLIED]
# [LIVE-PARITY-SPEED-APPLIED]
# [LIVE-SIGNAL-ONCE-APPLIED]
# [LIVE-PRIORITY-SL-FALLBACK-APPLIED]
# [LIVE-TRAIL-PROT-FIX-APPLIED]
# [LIVE-EXITS-PARITY-FIX-APPLIED]
