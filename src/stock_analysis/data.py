"""股價資料：yfinance 抓取（台股、美股、指數），抓不到時可用示範資料。"""

from __future__ import annotations

import logging
import zlib

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

FIELDS = ["Open", "High", "Low", "Close", "Volume"]

# 示範資料的起始價位（只是讓畫面看起來合理）
_DEMO_LEVEL = {
    "^GSPC": 6000, "^IXIC": 20000, "^DJI": 44000, "^SOX": 5500, "^TWII": 23000,
    "^VIX": 16, "^TNX": 4.2, "TWD=X": 31.5, "CL=F": 70, "GC=F": 2600,
    "2330.TW": 1100, "NVDA": 150, "TSM": 200, "AAPL": 230, "MU": 110, "0050.TW": 190,
}


def normalize_symbol(symbol: str) -> str:
    """台股代號自動補上 .TW，例如 '2330' -> '2330.TW'；其餘轉大寫。"""
    symbol = symbol.strip().upper()
    if symbol.isdigit():
        return f"{symbol}.TW"
    return symbol


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[[c for c in FIELDS if c in df.columns]].copy()
    df = df.dropna(subset=["Close"])
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df.index = pd.to_datetime(df.index).normalize()
    return df[~df.index.duplicated(keep="last")].sort_index()


def fetch_many(symbols: list[str], period: str | None = "1y", start: str | None = None) -> dict[str, pd.DataFrame]:
    """一次抓多檔股票，回傳 {代號: DataFrame}；抓不到的代號不會出現在結果裡。"""
    import yfinance as yf

    symbols = sorted({normalize_symbol(s) for s in symbols})
    if not symbols:
        return {}
    kwargs = {"start": start} if start else {"period": period}
    raw = yf.download(
        symbols, group_by="ticker", auto_adjust=True, threads=True, progress=False, **kwargs
    )
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    for sym in symbols:
        try:
            df = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
            df = _clean(df)
            if len(df):
                out[sym] = df
        except KeyError:
            continue
    return out


def demo_history(symbol: str, days: int = 400, end: pd.Timestamp | None = None) -> pd.DataFrame:
    """產生示範用的模擬股價（隨機漫步，同一代號每次結果相同）。"""
    seed = zlib.crc32(symbol.encode())
    rng = np.random.default_rng(seed)
    end = (end or pd.Timestamp.today()).normalize()
    idx = pd.bdate_range(end=end, periods=days)
    level = _DEMO_LEVEL.get(symbol, 50 + seed % 450)
    vol = 0.03 if symbol == "^VIX" else 0.015
    rets = rng.normal(0.0004, vol, days)
    close = level * np.exp(np.cumsum(rets) - np.sum(rets))  # 讓最後一天接近 level
    high = close * (1 + np.abs(rng.normal(0, vol / 2, days)))
    low = close * (1 - np.abs(rng.normal(0, vol / 2, days)))
    open_ = np.r_[close[0], close[:-1]]
    volume = rng.integers(1_000_000, 50_000_000, days)
    return pd.DataFrame(
        {"Open": open_, "High": high, "Low": low, "Close": close, "Volume": volume}, index=idx
    )


CACHE_KEEP_BARS = 260  # 每檔快取保留約一年日線（SMA60/MACD 暖機綽綽有餘）


def _df_to_cache(df: pd.DataFrame) -> dict:
    df = df.tail(CACHE_KEEP_BARS)
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in df.index],
        **{f: [None if pd.isna(v) else float(v) for v in df[f]] if f in df else [] for f in FIELDS},
    }


def _df_from_cache(entry: dict) -> pd.DataFrame | None:
    try:
        dates = entry["dates"]
        if not dates:
            return None
        data = {f: entry.get(f) or [None] * len(dates) for f in FIELDS}
        df = pd.DataFrame(data, index=pd.to_datetime(dates))
        return _clean(df)
    except (KeyError, TypeError, ValueError):
        return None


def _merge_bars(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    if old is None or old.empty:
        return new.tail(CACHE_KEEP_BARS)
    merged = pd.concat([old, new])
    return _clean(merged).tail(CACHE_KEEP_BARS)


def load_prices(
    symbols: list[str], period: str = "1y", start: str | None = None, demo: bool = False,
    store=None, fetcher=None,
) -> tuple[dict[str, pd.DataFrame], bool]:
    """抓股價；demo=True 或網路抓不到時用示範資料。回傳 (資料, 是否為示範資料)。

    store 有給且非 start 模式（每小時流程）時用價格快取：每檔存最近 260 根，
    每小時只抓最近 7 天 append 合併，快取缺的代號才抓 280 天。
    fetcher 可注入假抓取函式（測試用），簽名同 fetch_many。
    """
    symbols = sorted({normalize_symbol(s) for s in symbols})
    fetch = fetcher or fetch_many
    if not demo:
        try:
            if store is not None and not start:
                data = _load_with_cache(symbols, store, fetch)
            else:
                data = fetch(symbols, period=period, start=start)
            if data:
                missing = set(symbols) - set(data)
                if missing:
                    log.warning("以下代號抓不到資料：%s", ", ".join(sorted(missing)))
                return data, False
            log.warning("股價全部抓取失敗，改用示範資料")
        except Exception as e:  # 網路錯誤、套件錯誤
            log.warning("股價抓取錯誤（%s），改用示範資料", e)
    days = 400
    if start:
        days = max(60, len(pd.bdate_range(start=start, end=pd.Timestamp.today())))
    return {s: demo_history(s, days=days) for s in symbols}, True


def _load_with_cache(symbols: list[str], store, fetch) -> dict[str, pd.DataFrame]:
    cache = store.load_state("prices_cache", {"symbols": {}})
    entries = cache.get("symbols", {}) if isinstance(cache, dict) else {}
    cached: dict[str, pd.DataFrame] = {}
    for s in symbols:
        if s in entries:
            df = _df_from_cache(entries[s])
            if df is not None and len(df) >= 30:
                cached[s] = df
    today = pd.Timestamp.today().normalize()
    need_full = [s for s in symbols if s not in cached]
    out: dict[str, pd.DataFrame] = {}
    if cached:
        fresh = fetch(sorted(cached), start=(today - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
        for s, old in cached.items():
            out[s] = _merge_bars(old, fresh[s]) if s in fresh else old
    if need_full:
        full = fetch(need_full, start=(today - pd.Timedelta(days=280)).strftime("%Y-%m-%d"))
        for s, df in full.items():
            out[s] = df.tail(CACHE_KEEP_BARS)
    if out:
        store.save_state("prices_cache", {"symbols": {s: _df_to_cache(df) for s, df in out.items()}})
    return out
