import argparse
import asyncio
import math
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import aiohttp
import numpy as np
import pandas as pd
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeRemainingColumn
from rich.table import Table

# ==============================================================================
# 1. الإعدادات العامة (Configuration)
# ==============================================================================
FAPI_BASE_URL = "https://fapi.binance.com"

TIMEFRAME_MINUTES: Dict[str, int] = {
    "1m": 1,
    "3m": 3,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "2h": 120,
    "4h": 240,
    "6h": 360,
    "12h": 720,
    "1d": 1440,
}

RESAMPLE_RULES: Dict[str, str] = {
    "1m": "1min",
    "3m": "3min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
    "2h": "2h",
    "4h": "4h",
    "6h": "6h",
    "12h": "12h",
    "1d": "1D",
}


@dataclass
class Config:
    data_dir: str = "futures_data_csv"
    top_n_symbols: int = 120          # أكثر من 100 أصل حسب السيولة
    initial_days: int = 14            # عدد الأيام عند أول تحميل لبيانات الدقيقة
    timeframes: Tuple[str, ...] = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h")
    min_domino_score: float = 55.0    # الحد الأدنى لقوة الفرصة للعرض
    max_bars_per_tf: int = 220        # نافذة التحليل لكل فريم
    live_interval_sec: int = 45       # فترة التحديث في الوضع الحي (بالثواني)
    max_concurrency: int = 12         # عدد الطلبات المتزامنة الآمن
    weight_limit_soft: int = 1850     # حد الأمان لوزن الطلبات في الدقيقة (الحد الرسمي 2400)


# ==============================================================================
# 2. هياكل البيانات (Data Structures)
# ==============================================================================
@dataclass
class Pivot:
    idx: int
    ts: int
    price: float
    kind: int  # 1 = Peak (قمة), -1 = Valley (قاع)
    provisional: bool = False


@dataclass
class Pattern:
    symbol: str
    timeframe: str
    tf_minutes: int
    pattern_type: str      # DT, DB, HS, IHS
    direction: str         # BEARISH, BULLISH
    state: str             # COILING (يكاد ينكسر), BREAKING (بدأ الكسر للتو)
    clarity_score: float   # 0 - 100
    imminence_score: float # 0 - 100
    neckline_now: float
    target_price: float
    current_price: float
    distance_pct: float    # المسافة المئوية لخط العنق (موجبة قبل الكسر، سالبة بعده)
    atr: float
    start_ts: int
    mid_ts: int            # منتصف النموذج (V1 أو H) للتحقق من الاحتواء الزمني
    end_ts: int
    has_divergence: bool
    vol_confirmed: bool


@dataclass
class DominoOpportunity:
    symbol: str
    direction: str
    domino_score: float
    chain: List[Pattern]   # مرتبة من الفريم الأصغر للأكبر
    current_price: float
    lead_state: str
    updated_at: str


# ==============================================================================
# 3. طبقة جلب البيانات والتخزين الذكي في CSV (Incremental Data Engine)
# ==============================================================================
class RateLimiter:
    """مراقب وزن طلبات Binance لتجنب الحظر تماماً."""
    def __init__(self, soft_limit: int = 1850):
        self.soft_limit = soft_limit
        self.used_weight = 0
        self.lock = asyncio.Lock()
        self.cooldown_until = 0.0

    async def check_and_wait(self):
        while True:
            async with self.lock:
                now = time.time()
                if now < self.cooldown_until:
                    wait_s = self.cooldown_until - now
                elif self.used_weight >= self.soft_limit:
                    # انتظار حتى بداية الدقيقة التالية تقريباً لتفريغ الوزن
                    wait_s = 60.0 - (now % 60.0) + 1.5
                    self.cooldown_until = now + wait_s
                else:
                    return
            await asyncio.sleep(min(wait_s, 10.0))

    async def update_from_headers(self, headers: aiohttp.typedefs.CIMultiDictProxy, status: int):
        async with self.lock:
            w = headers.get("X-MBX-USED-WEIGHT-1M")
            if w is not None:
                try:
                    self.used_weight = int(w)
                except ValueError:
                    pass
            if status in (429, 418):
                retry_after = int(headers.get("Retry-After", "30"))
                self.cooldown_until = max(self.cooldown_until, time.time() + retry_after + 2)


class BinanceFuturesDataEngine:
    def __init__(self, cfg: Config, console: Console):
        self.cfg = cfg
        self.console = console
        self.limiter = RateLimiter(cfg.weight_limit_soft)
        self.sem = asyncio.Semaphore(cfg.max_concurrency)
        self.dfs: Dict[str, pd.DataFrame] = {}
        os.makedirs(self.cfg.data_dir, exist_ok=True)

    def _csv_path(self, symbol: str) -> str:
        return os.path.join(self.cfg.data_dir, f"{symbol}.csv")

    async def _get_json(self, session: aiohttp.ClientSession, path: str, params: Optional[dict] = None):
        url = f"{FAPI_BASE_URL}{path}"
        for attempt in range(5):
            await self.limiter.check_and_wait()
            async with self.sem:
                try:
                    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        await self.limiter.update_from_headers(resp.headers, resp.status)
                        if resp.status == 200:
                            return await resp.json()
                        if resp.status in (429, 418):
                            await asyncio.sleep(5 + attempt * 5)
                            continue
                        if resp.status >= 500:
                            await asyncio.sleep(1 + attempt * 2)
                            continue
                        text = await resp.text()
                        raise RuntimeError(f"HTTP {resp.status} for {path}: {text[:200]}")
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    await asyncio.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Failed to fetch {path} after retries.")

    async def get_top_perpetual_symbols(self, session: aiohttp.ClientSession) -> List[str]:
        """جلب أعلى العقود الآجلة الدائمة USDT حسب حجم التداول خلال 24 ساعة."""
        ex_info, tickers = await asyncio.gather(
            self._get_json(session, "/fapi/v1/exchangeInfo"),
            self._get_json(session, "/fapi/v1/ticker/24hr"),
        )
        valid_perps = {
            s["symbol"]
            for s in ex_info.get("symbols", [])
            if s.get("contractType") == "PERPETUAL"
            and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING"
        }
        ranked = [
            (t["symbol"], float(t.get("quoteVolume", 0.0)))
            for t in tickers
            if t.get("symbol") in valid_perps
        ]
        ranked.sort(key=lambda x: x[1], reverse=True)
        return [sym for sym, _ in ranked[: self.cfg.top_n_symbols]]

    def _load_local_csv(self, symbol: str) -> Optional[pd.DataFrame]:
        path = self._csv_path(symbol)
        if not os.path.exists(path):
            return None
        try:
            df = pd.read_csv(
                path,
                dtype={
                    "open_time": "int64",
                    "open": "float64",
                    "high": "float64",
                    "low": "float64",
                    "close": "float64",
                    "volume": "float64",
                },
            )
            if df.empty:
                return None
            df = df.drop_duplicates(subset=["open_time"], keep="last").sort_values("open_time").reset_index(drop=True)
            return df
        except Exception:
            return None

    def _save_local_csv(self, symbol: str, df: pd.DataFrame) -> None:
        path = self._csv_path(symbol)
        tmp_path = f"{path}.tmp"
        df.to_csv(tmp_path, index=False)
        os.replace(tmp_path, path)

    async def _fetch_klines_range(
        self, session: aiohttp.ClientSession, symbol: str, start_ms: int, end_ms: int
    ) -> List[list]:
        rows: List[list] = []
        cursor = start_ms
        while cursor <= end_ms:
            est_bars = max(1, int((end_ms - cursor) / 60_000) + 2)
            # اختيار limit ذكي لتقليل وزن الطلب في Binance (<=100 وزنه 1، <=500 وزنه 2، <=1000 وزنه 5، <=1500 وزنه 10)
            if est_bars <= 95:
                limit = 100
            elif est_bars <= 480:
                limit = 500
            elif est_bars <= 980:
                limit = 1000
            else:
                limit = 1500

            params = {
                "symbol": symbol,
                "interval": "1m",
                "startTime": cursor,
                "endTime": end_ms,
                "limit": limit,
            }
            data = await self._get_json(session, "/fapi/v1/klines", params=params)
            if not data:
                break
            rows.extend(data)
            last_open = int(data[-1][0])
            if last_open < cursor or len(data) < limit:
                break
            cursor = last_open + 60_000
        return rows

    async def sync_symbol(self, session: aiohttp.ClientSession, symbol: str, now_ms: int) -> bool:
        """تحديث تزايدي لبيانات الدقيقة وحفظها في CSV."""
        df = self.dfs.get(symbol)
        if df is None:
            df = self._load_local_csv(symbol)

        if df is not None and not df.empty:
            last_ts = int(df["open_time"].iloc[-1])
            # حذف آخر شمعة لأنها قد تكون غير مكتملة عند الحفظ السابق
            df_base = df.iloc[:-1] if len(df) > 1 else df.iloc[0:0]
            fetch_start = last_ts
        else:
            df_base = pd.DataFrame(columns=["open_time", "open", "high", "low", "close", "volume"])
            fetch_start = now_ms - (self.cfg.initial_days * 86_400_000)
            # تقريب لبداية الدقيقة
            fetch_start = (fetch_start // 60_000) * 60_000

        if fetch_start > now_ms:
            if df is not None:
                self.dfs[symbol] = df
            return False

        raw = await self._fetch_klines_range(session, symbol, fetch_start, now_ms)
        if not raw:
            if df is not None:
                self.dfs[symbol] = df
            return False

        new_df = pd.DataFrame(
            [
                (int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                for r in raw
            ],
            columns=["open_time", "open", "high", "low", "close", "volume"],
        )

        if df_base.empty:
            merged = new_df
        else:
            merged = pd.concat([df_base, new_df], ignore_index=True)

        merged = (
            merged.drop_duplicates(subset=["open_time"], keep="last")
            .sort_values("open_time")
            .reset_index(drop=True)
        )

        self.dfs[symbol] = merged
        self._save_local_csv(symbol, merged)
        return True

    async def sync_all(self, session: aiohttp.ClientSession, symbols: List[str], show_progress: bool = True):
        now_ms = int(time.time() * 1000)
        if show_progress:
            with Progress(
                SpinnerColumn(),
                TextColumn("[bold cyan]{task.description}"),
                BarColumn(),
                TextColumn("{task.completed}/{task.total}"),
                TimeRemainingColumn(),
                console=self.console,
                transient=True,
            ) as progress:
                task = progress.add_task("مزامنة بيانات الدقيقة (CSV)...", total=len(symbols))

                async def _runner(sym: str):
                    try:
                        await self.sync_symbol(session, sym, now_ms)
                    except Exception as e:
                        self.console.log(f"[yellow]تحذير أثناء تحديث {sym}: {e}[/yellow]")
                    finally:
                        progress.advance(task)

                await asyncio.gather(*(_runner(s) for s in symbols))
        else:
            async def _runner_quiet(sym: str):
                try:
                    await self.sync_symbol(session, sym, now_ms)
                except Exception:
                    pass

            await asyncio.gather(*(_runner_quiet(s) for s in symbols))


# ==============================================================================
# 4. طبقة توليد الفريمات والمؤشرات (Resampling & Indicators)
# ==============================================================================
def resample_from_1m(df_1m: pd.DataFrame, timeframes: Tuple[str, ...], max_bars: int) -> Dict[str, pd.DataFrame]:
    """تكوين كافة الفريمات المطلوبة محلياً من بيانات الدقيقة بدقة توقيت Binance UTC."""
    if df_1m.empty:
        return {}

    # اقتصاص آخر نافذة تكفي أكبر فريم لتسريع الحسابات
    max_tf_min = max(TIMEFRAME_MINUTES[tf] for tf in timeframes)
    needed_1m_bars = min(len(df_1m), (max_bars + 5) * max_tf_min)
    sub = df_1m.iloc[-needed_1m_bars:].copy()

    dt_index = pd.to_datetime(sub["open_time"], unit="ms", utc=True)
    sub = sub.set_index(dt_index)

    out: Dict[str, pd.DataFrame] = {}
    for tf in timeframes:
        if tf == "1m":
            tf_df = sub.iloc[-max_bars:].reset_index(drop=True)
        else:
            rule = RESAMPLE_RULES[tf]
            agg = (
                sub.resample(rule, origin="epoch", label="left", closed="left")
                .agg(
                    {
                        "open_time": "first",
                        "open": "first",
                        "high": "max",
                        "low": "min",
                        "close": "last",
                        "volume": "sum",
                    }
                )
                .dropna(subset=["open", "high", "low", "close"])
            )
            tf_df = agg.iloc[-max_bars:].reset_index(drop=True)
            tf_df["open_time"] = tf_df["open_time"].astype("int64")

        if len(tf_df) >= 35:
            out[tf] = tf_df
    return out


def compute_atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    prev_c = close[:-1]
    tr[1:] = np.maximum(
        high[1:] - low[1:],
        np.maximum(np.abs(high[1:] - prev_c), np.abs(low[1:] - prev_c)),
    )
    atr = np.empty(n, dtype=np.float64)
    atr[:period] = np.mean(tr[:period]) if n >= period else np.mean(tr)
    alpha = 1.0 / period
    for i in range(period, n):
        atr[i] = atr[i - 1] * (1.0 - alpha) + tr[i] * alpha
    return atr


def compute_rsi(close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    rsi = np.full(n, 50.0, dtype=np.float64)
    if n <= period + 1:
        return rsi
    delta = np.diff(close)
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)

    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    for i in range(period, len(delta)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss <= 1e-12:
            rsi[i + 1] = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi[i + 1] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


# ==============================================================================
# 5. طبقة استخلاص القمم والقيعان وكشف النماذج المرنة (Fuzzy Pattern Engine)
# ==============================================================================
def extract_atr_zigzag(
    ts: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    atr: np.ndarray,
    mult: float = 1.6,
) -> List[Pivot]:
    """
    خوارزمية ZigZag تكيفية تعتمد على ATR لتجريد السعر من الضوضاء،
    مع إضافة القمة/القاع النشط الأخير (Provisional Pivot) لاكتشاف النماذج قبل الكسر.
    """
    n = len(close)
    if n < 15:
        return []

    pivots: List[Pivot] = []
    # تحديد الاتجاه المبدئي من أول 10 شموع
    init_hi_idx = int(np.argmax(high[:10]))
    init_lo_idx = int(np.argmin(low[:10]))

    if init_lo_idx < init_hi_idx:
        direction = 1
        ext_idx = init_hi_idx
        ext_price = high[init_hi_idx]
        pivots.append(Pivot(init_lo_idx, int(ts[init_lo_idx]), float(low[init_lo_idx]), -1))
    else:
        direction = -1
        ext_idx = init_lo_idx
        ext_price = low[init_lo_idx]
        pivots.append(Pivot(init_hi_idx, int(ts[init_hi_idx]), float(high[init_hi_idx]), 1))

    start_i = max(init_hi_idx, init_lo_idx) + 1
    for i in range(start_i, n):
        thresh = max(atr[i] * mult, close[i] * 0.0005)
        if direction == 1:
            if high[i] >= ext_price:
                ext_price = high[i]
                ext_idx = i
            elif ext_price - low[i] >= thresh:
                pivots.append(Pivot(ext_idx, int(ts[ext_idx]), float(ext_price), 1))
                direction = -1
                ext_idx = i
                ext_price = low[i]
        else:
            if low[i] <= ext_price:
                ext_price = low[i]
                ext_idx = i
            elif high[i] - ext_price >= thresh:
                pivots.append(Pivot(ext_idx, int(ts[ext_idx]), float(ext_price), -1))
                direction = 1
                ext_idx = i
                ext_price = high[i]

    # إضافة نقطة الارتكاز النشطة (القمة الثانية أو الكتف الأيمن الذي يتشكل الآن)
    last_idx = n - 1
    if ext_idx < last_idx:
        if direction == 1 and close[last_idx] < ext_price:
            pivots.append(Pivot(ext_idx, int(ts[ext_idx]), float(ext_price), 1, provisional=True))
        elif direction == -1 and close[last_idx] > ext_price:
            pivots.append(Pivot(ext_idx, int(ts[ext_idx]), float(ext_price), -1, provisional=True))

    return pivots


def _check_prior_trend(close: np.ndarray, idx: int, direction: str, min_move_atr: float, atr_val: float) -> bool:
    lookback = max(5, min(25, idx))
    if idx < 4:
        return True
    window = close[idx - lookback : idx + 1]
    if direction == "BEARISH":
        return (close[idx] - np.min(window)) >= 0.8 * atr_val
    return (np.max(window) - close[idx]) >= 0.8 * atr_val


def _eval_state_and_imminence(
    direction: str,
    current_price: float,
    neckline: float,
    pattern_height: float,
    atr_now: float,
    last_pivot_price: float,
    max_invalid_price: float,
) -> Optional[Tuple[str, float, float]]:
    """
    تقييم هل النموذج في حالة 'يكاد ينكسر' (COILING) أو 'كسر للتو' (BREAKING).
    """
    if pattern_height <= 1e-12 or atr_now <= 1e-12:
        return None

    if direction == "BEARISH":
        # إبطال النموذج إذا صعد السعر بقوة فوق القمة
        if current_price > max_invalid_price + 0.45 * atr_now:
            return None
        dist_pct = ((current_price - neckline) / neckline) * 100.0
        dist_atr = (current_price - neckline) / atr_now

        # كسر للتو (Breaking)
        if neckline - 0.32 * pattern_height <= current_price < neckline:
            # كلما كان أقرب لخط العنق (كسر طازج) كلما ارتفع التقييم
            penetration = (neckline - current_price) / (0.32 * pattern_height)
            imm = max(65.0, 100.0 - penetration * 35.0)
            return "BREAKING", imm, dist_pct

        # يكاد ينكسر (Coiling)
        if current_price >= neckline:
            # يجب أن يكون السعر قد ارتد فعلياً من القمة الثانية نحو خط العنق
            retrace_from_top = (last_pivot_price - current_price) / max(1e-12, (last_pivot_price - neckline))
            if retrace_from_top < 0.22:
                return None
            if dist_atr <= 1.6 or (current_price - neckline) <= 0.48 * pattern_height:
                imm = max(35.0, 96.0 - max(0.0, dist_atr) * 32.0)
                return "COILING", imm, dist_pct
        return None

    else:  # BULLISH
        if current_price < max_invalid_price - 0.45 * atr_now:
            return None
        dist_pct = ((neckline - current_price) / neckline) * 100.0
        dist_atr = (neckline - current_price) / atr_now

        if neckline < current_price <= neckline + 0.32 * pattern_height:
            penetration = (current_price - neckline) / (0.32 * pattern_height)
            imm = max(65.0, 100.0 - penetration * 35.0)
            return "BREAKING", imm, dist_pct

        if current_price <= neckline:
            retrace_from_bot = (current_price - last_pivot_price) / max(1e-12, (neckline - last_pivot_price))
            if retrace_from_bot < 0.22:
                return None
            if dist_atr <= 1.6 or (neckline - current_price) <= 0.48 * pattern_height:
                imm = max(35.0, 96.0 - max(0.0, dist_atr) * 32.0)
                return "COILING", imm, dist_pct
        return None


def detect_patterns_on_tf(
    symbol: str,
    tf: str,
    df: pd.DataFrame,
) -> List[Pattern]:
    """كشف نماذج DT / DB / HS / IHS بمستويات حساسية متعددة لاستيعاب النماذج غير الواضحة."""
    ts = df["open_time"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    close = df["close"].to_numpy()
    vol = df["volume"].to_numpy()
    n = len(close)

    atr = compute_atr(high, low, close, 14)
    rsi = compute_rsi(close, 14)
    atr_now = float(atr[-1])
    current_price = float(close[-1])
    idx_now = n - 1
    tf_min = TIMEFRAME_MINUTES[tf]

    if atr_now <= 1e-12:
        return []

    candidates: List[Pattern] = []
    # مستويان من حساسية ZigZag لالتقاط النماذج الدقيقة والكبيرة على نفس الفريم
    for mult in (1.35, 2.05):
        pivots = extract_atr_zigzag(ts, high, low, close, atr, mult=mult)
        if len(pivots) < 3:
            continue

        # نفحص فقط آخر بضع نقاط ارتكاز لأننا نهتم بالنماذج النشطة حالياً
        recent_p = pivots[-8:]
        m = len(recent_p)

        # ------------------------------------------------------------------
        # 1) فحص Double Top & Double Bottom (3 نقاط: P1 - V1 - P2)
        # ------------------------------------------------------------------
        for i in range(max(0, m - 4), m - 2):
            a, b, c = recent_p[i], recent_p[i + 1], recent_p[i + 2]
            # منع النماذج القديمة جداً التي ابتعد عنها الزمن طويلاً
            if (idx_now - c.idx) > 45:
                continue
            if (b.idx - a.idx) < 2 or (c.idx - b.idx) < 2 or (c.idx - a.idx) > 130:
                continue

            dur_ratio = (c.idx - b.idx) / max(1, (b.idx - a.idx))
            if dur_ratio < 0.2 or dur_ratio > 5.0:
                continue

            # Double Top
            if a.kind == 1 and b.kind == -1 and c.kind == 1:
                h1 = a.price - b.price
                h2 = c.price - b.price
                avg_h = 0.5 * (h1 + h2)
                if avg_h < 1.35 * atr[c.idx]:
                    continue

                peak_diff_ratio = abs(a.price - c.price) / avg_h
                if peak_diff_ratio > 0.24:
                    continue
                if not _check_prior_trend(close, a.idx, "BEARISH", 0.8, atr[a.idx]):
                    continue

                neckline = b.price
                res = _eval_state_and_imminence(
                    "BEARISH", current_price, neckline, avg_h, atr_now, c.price, max(a.price, c.price)
                )
                if res is None:
                    continue
                state, imm, dist_pct = res

                has_div = bool(rsi[c.idx] < rsi[a.idx] - 1.5)
                vol_conf = bool(
                    np.mean(vol[max(0, c.idx - 2) : c.idx + 1]) < np.mean(vol[max(0, a.idx - 2) : a.idx + 1])
                    or vol[-1] > np.mean(vol[max(0, n - 10) : n])
                )
                clarity = (
                    62.0
                    + max(0.0, (0.24 - peak_diff_ratio) / 0.24) * 23.0
                    + (8.0 if has_div else 0.0)
                    + (7.0 if vol_conf else 0.0)
                )

                candidates.append(
                    Pattern(
                        symbol=symbol,
                        timeframe=tf,
                        tf_minutes=tf_min,
                        pattern_type="DT",
                        direction="BEARISH",
                        state=state,
                        clarity_score=min(100.0, clarity),
                        imminence_score=imm,
                        neckline_now=neckline,
                        target_price=neckline - avg_h,
                        current_price=current_price,
                        distance_pct=dist_pct,
                        atr=atr_now,
                        start_ts=a.ts,
                        mid_ts=b.ts,
                        end_ts=c.ts,
                        has_divergence=has_div,
                        vol_confirmed=vol_conf,
                    )
                )

            # Double Bottom
            elif a.kind == -1 and b.kind == 1 and c.kind == -1:
                h1 = b.price - a.price
                h2 = b.price - c.price
                avg_h = 0.5 * (h1 + h2)
                if avg_h < 1.35 * atr[c.idx]:
                    continue

                trough_diff_ratio = abs(a.price - c.price) / avg_h
                if trough_diff_ratio > 0.24:
                    continue
                if not _check_prior_trend(close, a.idx, "BULLISH", 0.8, atr[a.idx]):
                    continue

                neckline = b.price
                res = _eval_state_and_imminence(
                    "BULLISH", current_price, neckline, avg_h, atr_now, c.price, min(a.price, c.price)
                )
                if res is None:
                    continue
                state, imm, dist_pct = res

                has_div = bool(rsi[c.idx] > rsi[a.idx] + 1.5)
                vol_conf = bool(
                    np.mean(vol[max(0, c.idx - 2) : c.idx + 1]) < np.mean(vol[max(0, a.idx - 2) : a.idx + 1])
                    or vol[-1] > np.mean(vol[max(0, n - 10) : n])
                )
                clarity = (
                    62.0
                    + max(0.0, (0.24 - trough_diff_ratio) / 0.24) * 23.0
                    + (8.0 if has_div else 0.0)
                    + (7.0 if vol_conf else 0.0)
                )

                candidates.append(
                    Pattern(
                        symbol=symbol,
                        timeframe=tf,
                        tf_minutes=tf_min,
                        pattern_type="DB",
                        direction="BULLISH",
                        state=state,
                        clarity_score=min(100.0, clarity),
                        imminence_score=imm,
                        neckline_now=neckline,
                        target_price=neckline + avg_h,
                        current_price=current_price,
                        distance_pct=dist_pct,
                        atr=atr_now,
                        start_ts=a.ts,
                        mid_ts=b.ts,
                        end_ts=c.ts,
                        has_divergence=has_div,
                        vol_confirmed=vol_conf,
                    )
                )

        # ------------------------------------------------------------------
        # 2) فحص Head & Shoulders / Inverse H&S (5 نقاط: LS - V1 - H - V2 - RS)
        # ------------------------------------------------------------------
        if m >= 5:
            for i in range(max(0, m - 6), m - 4):
                ls, v1, hd, v2, rs = recent_p[i], recent_p[i + 1], recent_p[i + 2], recent_p[i + 3], recent_p[i + 4]
                if (idx_now - rs.idx) > 45:
                    continue
                if v2.idx <= v1.idx or (rs.idx - ls.idx) > 160:
                    continue

                # Head & Shoulders (Bearish)
                if ls.kind == 1 and v1.kind == -1 and hd.kind == 1 and v2.kind == -1 and rs.kind == 1:
                    if hd.price <= max(ls.price, rs.price) + 0.25 * atr[hd.idx]:
                        continue
                    slope = (v2.price - v1.price) / (v2.idx - v1.idx)
                    neck_at_hd = v1.price + slope * (hd.idx - v1.idx)
                    neck_now = v1.price + slope * (idx_now - v1.idx)
                    pat_h = hd.price - neck_at_hd
                    if pat_h < 1.6 * atr[hd.idx]:
                        continue
                    if rs.price <= neck_now:
                        continue

                    neck_tilt = abs(v1.price - v2.price) / pat_h
                    sh_diff = abs(ls.price - rs.price) / pat_h
                    if neck_tilt > 0.35 or sh_diff > 0.30:
                        continue
                    if not _check_prior_trend(close, ls.idx, "BEARISH", 0.8, atr[ls.idx]):
                        continue

                    res = _eval_state_and_imminence(
                        "BEARISH", current_price, neck_now, pat_h, atr_now, rs.price, rs.price
                    )
                    if res is None:
                        continue
                    state, imm, dist_pct = res

                    has_div = bool(rsi[rs.idx] < rsi[hd.idx] - 1.5 or rsi[hd.idx] < rsi[ls.idx] - 1.5)
                    vol_conf = bool(
                        np.mean(vol[max(0, rs.idx - 2) : rs.idx + 1]) < np.mean(vol[max(0, hd.idx - 2) : hd.idx + 1])
                    )
                    clarity = (
                        64.0
                        + max(0.0, (0.30 - sh_diff) / 0.30) * 14.0
                        + max(0.0, (0.35 - neck_tilt) / 0.35) * 8.0
                        + (8.0 if has_div else 0.0)
                        + (6.0 if vol_conf else 0.0)
                    )

                    candidates.append(
                        Pattern(
                            symbol=symbol,
                            timeframe=tf,
                            tf_minutes=tf_min,
                            pattern_type="HS",
                            direction="BEARISH",
                            state=state,
                            clarity_score=min(100.0, clarity),
                            imminence_score=imm,
                            neckline_now=neck_now,
                            target_price=neck_now - pat_h,
                            current_price=current_price,
                            distance_pct=dist_pct,
                            atr=atr_now,
                            start_ts=ls.ts,
                            mid_ts=hd.ts,
                            end_ts=rs.ts,
                            has_divergence=has_div,
                            vol_confirmed=vol_conf,
                        )
                    )

                # Inverse Head & Shoulders (Bullish)
                elif ls.kind == -1 and v1.kind == 1 and hd.kind == -1 and v2.kind == 1 and rs.kind == -1:
                    if hd.price >= min(ls.price, rs.price) - 0.25 * atr[hd.idx]:
                        continue
                    slope = (v2.price - v1.price) / (v2.idx - v1.idx)
                    neck_at_hd = v1.price + slope * (hd.idx - v1.idx)
                    neck_now = v1.price + slope * (idx_now - v1.idx)
                    pat_h = neck_at_hd - hd.price
                    if pat_h < 1.6 * atr[hd.idx]:
                        continue
                    if rs.price >= neck_now:
                        continue

                    neck_tilt = abs(v1.price - v2.price) / pat_h
                    sh_diff = abs(ls.price - rs.price) / pat_h
                    if neck_tilt > 0.35 or sh_diff > 0.30:
                        continue
                    if not _check_prior_trend(close, ls.idx, "BULLISH", 0.8, atr[ls.idx]):
                        continue

                    res = _eval_state_and_imminence(
                        "BULLISH", current_price, neck_now, pat_h, atr_now, rs.price, rs.price
                    )
                    if res is None:
                        continue
                    state, imm, dist_pct = res

                    has_div = bool(rsi[rs.idx] > rsi[hd.idx] + 1.5 or rsi[hd.idx] > rsi[ls.idx] + 1.5)
                    vol_conf = bool(
                        np.mean(vol[max(0, rs.idx - 2) : rs.idx + 1]) < np.mean(vol[max(0, hd.idx - 2) : hd.idx + 1])
                    )
                    clarity = (
                        64.0
                        + max(0.0, (0.30 - sh_diff) / 0.30) * 14.0
                        + max(0.0, (0.35 - neck_tilt) / 0.35) * 8.0
                        + (8.0 if has_div else 0.0)
                        + (6.0 if vol_conf else 0.0)
                    )

                    candidates.append(
                        Pattern(
                            symbol=symbol,
                            timeframe=tf,
                            tf_minutes=tf_min,
                            pattern_type="IHS",
                            direction="BULLISH",
                            state=state,
                            clarity_score=min(100.0, clarity),
                            imminence_score=imm,
                            neckline_now=neck_now,
                            target_price=neck_now + pat_h,
                            current_price=current_price,
                            distance_pct=dist_pct,
                            atr=atr_now,
                            start_ts=ls.ts,
                            mid_ts=hd.ts,
                            end_ts=rs.ts,
                            has_divergence=has_div,
                            vol_confirmed=vol_conf,
                        )
                    )

    # إزالة التكرارات لنفس النوع والاتجاه على نفس الفريم والاحتفاظ بالأفضل تقييماً
    dedup: Dict[Tuple[str, str], Pattern] = {}
    for p in candidates:
        key = (p.direction, p.pattern_type)
        prev = dedup.get(key)
        score_p = p.clarity_score * 0.5 + p.imminence_score * 0.5
        if prev is None or score_p > (prev.clarity_score * 0.5 + prev.imminence_score * 0.5):
            dedup[key] = p
    return list(dedup.values())


# ==============================================================================
# 6. محرك اكتشاف تأثير الدومينو متعدد الفريمات (Domino Engine)
# ==============================================================================
def _can_cascade(p_small: Pattern, p_large: Pattern) -> Tuple[bool, float]:
    """
    التحقق من شروط الدومينو بين فريم أصغر وفريم أكبر:
    1. توافق الاتجاه.
    2. الاحتواء الزمني والمكاني داخل الضلع الأخير للفريم الأكبر.
    3. قابلية وصول هدف الفريم الأصغر إلى خط عنق الفريم الأكبر.
    """
    if p_small.direction != p_large.direction:
        return False, 0.0
    if p_small.tf_minutes >= p_large.tf_minutes:
        return False, 0.0

    large_bar_ms = p_large.tf_minutes * 60_000
    # يجب أن يكون النموذج الصغير متشكلاً ضمن النصف الثاني (الضلع الأخير) من النموذج الكبير
    if p_small.start_ts < (p_large.mid_ts - large_bar_ms):
        return False, 0.0
    if p_small.end_ts > (p_large.end_ts + 2 * large_bar_ms):
        # مقبول أيضاً إذا كان النموذج الصغير يتشكل الآن بعد آخر قمة قريبة جداً من النهاية
        now_approx = p_large.end_ts + 6 * large_bar_ms
        if p_small.end_ts > now_approx:
            return False, 0.0

    small_move = abs(p_small.neckline_now - p_small.target_price)
    if small_move <= 1e-12:
        return False, 0.0

    if p_small.direction == "BEARISH":
        # خط عنق الصغير أعلى أو مقارب جداً لخط عنق الكبير
        if p_small.neckline_now < p_large.neckline_now - 0.20 * p_large.atr:
            return False, 0.0
        # هدف الصغير يصل إلى خط عنق الكبير (أو يقترب منه بمسافة طفيفة جداً)
        if p_small.target_price > p_large.neckline_now + 0.25 * small_move:
            return False, 0.0
        gap = max(0.0, p_small.neckline_now - p_large.neckline_now)
    else:
        if p_small.neckline_now > p_large.neckline_now + 0.20 * p_large.atr:
            return False, 0.0
        if p_small.target_price < p_large.neckline_now - 0.25 * small_move:
            return False, 0.0
        gap = max(0.0, p_large.neckline_now - p_small.neckline_now)

    # حساب قوة التداخل (Overlap Score): كلما غطى هدف الصغير المسافة نحو عنق الكبير بسهولة كان أفضل
    reach_ratio = gap / small_move
    overlap_score = max(45.0, min(100.0, 100.0 - reach_ratio * 40.0))
    return True, overlap_score


def _score_chain(chain: List[Pattern], overlap_scores: List[float]) -> float:
    depth = len(chain)
    # 1. وزن طول السلسلة + وجود فريمات كبيرة
    base_depth = {2: 48.0, 3: 74.0, 4: 90.0}.get(depth, 100.0)
    max_tf_min = chain[-1].tf_minutes
    if max_tf_min >= 60:
        base_depth = min(100.0, base_depth + 8.0)

    # 2. درجة الاقتراب من الشرارة الأولى (الفريم الأصغر)
    imminence = chain[0].imminence_score * 0.70 + (sum(p.imminence_score for p in chain) / depth) * 0.30

    # 3. جودة التداخل بين الفريمات
    avg_overlap = sum(overlap_scores) / max(1, len(overlap_scores))

    # 4. وضوح النماذج وتأكيدات الفوليوم والدايفرجنس
    avg_clarity = sum(p.clarity_score for p in chain) / depth

    total = (
        base_depth * 0.35
        + imminence * 0.30
        + avg_overlap * 0.20
        + avg_clarity * 0.15
    )
    return round(total, 1)


def find_best_domino_for_symbol(
    symbol: str,
    tf_patterns: Dict[str, List[Pattern]],
    min_score: float,
) -> Optional[DominoOpportunity]:
    """البحث عن أقوى سلسلة دومينو عبر أي عدد من الفريمات باستخدام البرمجة الديناميكية."""
    best_opp: Optional[DominoOpportunity] = None

    for direction in ("BEARISH", "BULLISH"):
        nodes: List[Pattern] = []
        for tf, plist in tf_patterns.items():
            for p in plist:
                if p.direction == direction:
                    nodes.append(p)

        nodes.sort(key=lambda x: x.tf_minutes)
        if len(nodes) < 2:
            continue

        # استكشاف جميع السلاسل الصالحة (طول >= 2) عبر بحث ذكي (DFS)
        best_chain_score = -1.0
        best_chain: List[Pattern] = []

        def dfs(idx: int, curr_chain: List[Pattern], curr_overlaps: List[float]):
            nonlocal best_chain_score, best_chain
            if len(curr_chain) >= 2:
                sc = _score_chain(curr_chain, curr_overlaps)
                if sc > best_chain_score:
                    best_chain_score = sc
                    best_chain = list(curr_chain)

            last_p = curr_chain[-1]
            for nxt in range(idx + 1, len(nodes)):
                cand = nodes[nxt]
                if cand.tf_minutes == last_p.tf_minutes:
                    continue
                ok, ov_score = _can_cascade(last_p, cand)
                if ok:
                    curr_chain.append(cand)
                    curr_overlaps.append(ov_score)
                    dfs(nxt, curr_chain, curr_overlaps)
                    curr_overlaps.pop()
                    curr_chain.pop()

        for start_i in range(len(nodes)):
            dfs(start_i, [nodes[start_i]], [])

        if best_chain and best_chain_score >= min_score:
            opp = DominoOpportunity(
                symbol=symbol,
                direction=direction,
                domino_score=best_chain_score,
                chain=best_chain,
                current_price=best_chain[0].current_price,
                lead_state=best_chain[0].state,
                updated_at=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
            )
            if best_opp is None or opp.domino_score > best_opp.domino_score:
                best_opp = opp

    return best_opp


def scan_symbol(symbol: str, df_1m: pd.DataFrame, cfg: Config) -> Optional[DominoOpportunity]:
    if df_1m is None or len(df_1m) < 120:
        return None
    tf_dfs = resample_from_1m(df_1m, cfg.timeframes, cfg.max_bars_per_tf)
    tf_patterns: Dict[str, List[Pattern]] = {}
    for tf, tf_df in tf_dfs.items():
        pats = detect_patterns_on_tf(symbol, tf, tf_df)
        if pats:
            tf_patterns[tf] = pats

    if len(tf_patterns) < 2:
        return None
    return find_best_domino_for_symbol(symbol, tf_patterns, cfg.min_domino_score)


# ==============================================================================
# 7. واجهة العرض والمراقبة الحية (Live Dashboard & Alerting)
# ==============================================================================
def format_price(val: float) -> str:
    if val >= 1000:
        return f"{val:,.2f}"
    if val >= 1:
        return f"{val:.4f}"
    return f"{val:.6f}"


def render_results_table(
    opps: List[DominoOpportunity],
    total_symbols: int,
    scan_duration: float,
    cycle_num: int,
    is_live: bool,
    new_alerts: List[str],
) -> Table:
    mode_label = "LIVE MONITORING (مراقبة حية)" if is_live else "SINGLE SCAN"
    title = (
        f"[bold white]Binance Futures Domino Scanner[/bold white] | "
        f"[cyan]{mode_label}[/cyan] | Cycle #{cycle_num} | "
        f"Scanned: {total_symbols} pairs in {scan_duration:.2f}s | "
        f"Time: {datetime.now().strftime('%H:%M:%S')}"
    )

    table = Table(title=title, box=box.ROUNDED, show_lines=True, header_style="bold magenta")
    table.add_column("#", justify="right", width=3)
    table.add_column("الرمز (Symbol)", style="bold white", width=13)
    table.add_column("الاتجاه", justify="center", width=10)
    table.add_column("القوة (Score)", justify="center", width=10)
    table.add_column("السعر الحالي", justify="right", width=12)
    table.add_column("سلسلة الفريمات (Domino Chain)", min_width=48)
    table.add_column("هدف الشرارة -> هدف الكبير", justify="right", width=22)

    for idx, opp in enumerate(opps, 1):
        is_new = opp.symbol in new_alerts
        sym_str = f"🔔 {opp.symbol}" if is_new else opp.symbol
        dir_str = "[bold red]▼ SHORT[/bold red]" if opp.direction == "BEARISH" else "[bold green]▲ LONG[/bold green]"

        score_color = "bold yellow" if opp.domino_score >= 80 else ("cyan" if opp.domino_score >= 68 else "white")
        score_str = f"[{score_color}]{opp.domino_score:.1f}%[/{score_color}]"

        chain_parts = []
        for p in opp.chain:
            st_badge = "[bold red]BREAK[/bold red]" if p.state == "BREAKING" else "[yellow]COIL[/yellow]"
            dist_txt = f"{p.distance_pct:+.2f}%"
            div_txt = "⚡" if p.has_divergence else ""
            chain_parts.append(
                f"[bold]{p.timeframe}[/bold]({p.pattern_type}{div_txt}:{st_badge} @ {format_price(p.neckline_now)} [{dist_txt}])"
            )
        chain_str = " ➔ ".join(chain_parts)

        t_small = format_price(opp.chain[0].target_price)
        t_large = format_price(opp.chain[-1].target_price)
        targets_str = f"{t_small} ➔ {t_large}"

        table.add_row(
            str(idx),
            sym_str,
            dir_str,
            score_str,
            format_price(opp.current_price),
            chain_str,
            targets_str,
        )

    return table


async def run_scanner(cfg: Config, live: bool):
    console = Console()
    engine = BinanceFuturesDataEngine(cfg, console)
    previous_alerts: Dict[str, Tuple[str, str]] = {}  # symbol -> (direction, lead_state)
    cycle = 0

    connector = aiohttp.TCPConnector(limit=30)
    async with aiohttp.ClientSession(connector=connector) as session:
        console.print(f"[cyan]جاري جلب قائمة أعلى {cfg.top_n_symbols} عقد آجل (USDT-M) حسب السيولة...[/cyan]")
        symbols = await engine.get_top_perpetual_symbols(session)
        console.print(f"[green]تم تحديد {len(symbols)} عملة نشطة. بدء المزامنة الأولية لبيانات الدقيقة...[/green]")

        while True:
            cycle += 1
            t0 = time.perf_counter()

            await engine.sync_all(session, symbols, show_progress=(cycle == 1))

            opps: List[DominoOpportunity] = []
            for sym in symbols:
                opp = scan_symbol(sym, engine.dfs.get(sym), cfg)
                if opp is not None:
                    opps.append(opp)

            opps.sort(key=lambda o: o.domino_score, reverse=True)
            duration = time.perf_counter() - t0

            # رصد الفرص الجديدة أو التي انتقلت إلى مرحلة الكسر الفعلي
            new_alert_symbols: List[str] = []
            current_map: Dict[str, Tuple[str, str]] = {}
            for o in opps:
                sig = (o.direction, o.lead_state)
                current_map[o.symbol] = sig
                if o.symbol not in previous_alerts or previous_alerts[o.symbol] != sig:
                    new_alert_symbols.append(o.symbol)
            previous_alerts = current_map

            if live:
                console.clear()

            if opps:
                table = render_results_table(opps[:25], len(symbols), duration, cycle, live, new_alert_symbols)
                console.print(table)
                if new_alert_symbols and live:
                    # تنبيه صوتي لطيف في الطرفية عند ظهور فرصة جديدة أو كسر جديد
                    sys.stdout.write("\a")
                    sys.stdout.flush()
                    console.print(
                        Panel(
                            f"[bold yellow]تنبيه فوري:[/bold yellow] فرص جديدة / كسر طازج على: [bold white]{', '.join(new_alert_symbols)}[/bold white]",
                            border_style="yellow",
                        )
                    )
            else:
                console.print(
                    Panel(
                        f"[yellow]الدورة #{cycle} ({datetime.now().strftime('%H:%M:%S')}):[/yellow] "
                        f"تم فحص {len(symbols)} عملة في {duration:.2f}s — لا توجد سلاسل دومينو تطابق الحد الأدنى ({cfg.min_domino_score}%) حالياً.",
                        border_style="blue",
                    )
                )

            if not live:
                break

            console.print(f"[dim]الوضع الحي نشط... التحديث القادم خلال {cfg.live_interval_sec} ثانية (اضغط Ctrl+C للإيقاف).[/dim]")
            await asyncio.sleep(cfg.live_interval_sec)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Binance Futures Multi-Timeframe Domino Pattern Scanner")
    parser.add_argument("--mode", choices=["live", "once"], default="live", help="وضع التشغيل: live للمراقبة المستمرة أو once لفحص مرة واحدة")
    parser.add_argument("--symbols", type=int, default=120, help="عدد العملات الأعلى سيولة للفحص (الافتراضي 120)")
    parser.add_argument("--days", type=int, default=14, help="عدد أيام التاريخ عند أول تحميل لبيانات الدقيقة")
    parser.add_argument("--tfs", type=str, default="1m,3m,5m,15m,30m,1h,2h,4h", help="الفريمات مفصولة بفاصلة")
    parser.add_argument("--min-score", type=float, default=55.0, help="الحد الأدنى لتقييم الدومينو (0-100)")
    parser.add_argument("--interval", type=int, default=45, help="الفاصل الزمني بالثواني بين كل فحص في وضع live")
    parser.add_argument("--data-dir", type=str, default="futures_data_csv", help="مجلد حفظ ملفات الـ CSV")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    tfs_tuple = tuple(tf.strip() for tf in args.tfs.split(",") if tf.strip() in TIMEFRAME_MINUTES)
    if len(tfs_tuple) < 2:
        raise SystemExit("يجب تحديد فريمين صحيحين على الأقل (مثال: 1m,5m,15m,1h)")

    config = Config(
        data_dir=args.data_dir,
        top_n_symbols=max(10, args.symbols),
        initial_days=max(2, args.days),
        timeframes=tfs_tuple,
        min_domino_score=args.min_score,
        live_interval_sec=max(15, args.interval),
    )

    try:
        asyncio.run(run_scanner(config, live=(args.mode == "live")))
    except KeyboardInterrupt:
        print("\nتم إيقاف الماسح بنجاح.")
