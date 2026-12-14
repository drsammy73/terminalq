"""Yahoo Finance historical data provider — price history and dividends.

Uses yfinance as the primary source with Polygon.io as a fallback when
yfinance fails or returns empty data.
"""

import asyncio

import pandas as pd
import yfinance

from terminalq import cache
from terminalq.config import CACHE_TTL_DIVIDENDS, CACHE_TTL_HISTORY, POLYGON_API_KEY
from terminalq.logging_config import log

# ---------------------------------------------------------------------------
# Internal helpers — yfinance fetches
# ---------------------------------------------------------------------------


async def _fetch_yfinance_historical(symbol: str, period: str, interval: str) -> dict:
    """Attempt to fetch historical data from yfinance.

    Returns a result dict on success, or a dict with an ``"error"`` key on
    failure.
    """
    ticker = yfinance.Ticker(symbol)
    df = await asyncio.to_thread(ticker.history, period=period, interval=interval)

    if df.empty:
        return {
            "error": "No historical data available",
            "symbol": symbol,
            "source": "yahoo_finance",
        }

    prices = []
    for idx, row in df.iterrows():
        prices.append(
            {
                "date": idx.strftime("%Y-%m-%d"),
                "open": round(float(row["Open"]), 2),
                "high": round(float(row["High"]), 2),
                "low": round(float(row["Low"]), 2),
                "close": round(float(row["Close"]), 2),
                "volume": int(row["Volume"]),
            }
        )

    return {
        "symbol": symbol,
        "period": period,
        "interval": interval,
        "data_points": len(prices),
        "prices": prices,
        "source": "yahoo_finance",
    }


def _payout_frequency(dates: list) -> str:
    """Classify payout frequency from the median gap between payments."""
    if len(dates) < 2:
        return "irregular" if not dates else "annual"
    gaps = sorted((b - a).days for a, b in zip(dates, dates[1:]))
    median = gaps[len(gaps) // 2] if len(gaps) % 2 else (gaps[len(gaps) // 2 - 1] + gaps[len(gaps) // 2]) / 2
    if median <= 45:
        return "monthly"
    if median <= 135:
        return "quarterly"
    if median <= 270:
        return "semi-annual"
    if median <= 450:
        return "annual"
    return "irregular"


async def _fetch_yfinance_dividends(symbol: str, years: int) -> dict:
    """Attempt to fetch dividend data from yfinance.

    Returns a result dict on success, or a dict with an ``"error"`` key on
    failure.
    """
    ticker = yfinance.Ticker(symbol)
    div_series = await asyncio.to_thread(lambda: ticker.dividends)

    if div_series.empty:
        return {
            "symbol": symbol,
            "dividends": [],
            "annual_dividend": 0.0,
            "dividend_yield": None,
            "payout_frequency": "none",
            "source": "yahoo_finance",
        }

    # Filter to last N years. yfinance returns exchange-local tz-aware dates;
    # build the cutoff in the index's own timezone (None for naive indexes).
    now = pd.Timestamp.now(tz=div_series.index.tz)
    div_series = div_series[div_series.index >= now - pd.Timedelta(days=years * 365)]

    dividends = [
        {
            "date": idx.strftime("%Y-%m-%d"),
            "amount": round(float(amount), 4),
        }
        for idx, amount in div_series.items()
    ]

    # Trailing-twelve-month (TTM) dividend: payments in the last 365 days.
    ttm = div_series[div_series.index > now - pd.Timedelta(days=365)]
    annual_dividend = round(float(ttm.sum()), 4)
    payout_frequency = _payout_frequency(list(div_series.index))

    # Calculate dividend yield using current price
    current_price = None
    dividend_yield = None
    try:
        info = await asyncio.to_thread(lambda: ticker.fast_info)
        current_price = float(info["lastPrice"])
        if current_price > 0:
            dividend_yield = round(annual_dividend / current_price, 4)
    except Exception:
        log.debug("Could not fetch current price for yield calc: %s", symbol)

    return {
        "symbol": symbol,
        "dividends": dividends,
        "annual_dividend": annual_dividend,
        "dividend_yield": dividend_yield,
        "payout_frequency": payout_frequency,
        "source": "yahoo_finance",
    }


# ---------------------------------------------------------------------------
# Public API — with Polygon.io fallback
# ---------------------------------------------------------------------------


async def get_historical(symbol: str, period: str = "1y", interval: str = "1d") -> dict:
    """Get historical price data for a symbol.

    Tries yfinance first; falls back to Polygon.io when yfinance fails or
    returns empty data and ``POLYGON_API_KEY`` is configured.
    """
    cache_key = f"yahoo_history_{symbol}_{period}_{interval}"
    cached = cache.get(cache_key)
    if cached:
        log.debug("Cache hit: %s", cache_key)
        return cached

    # --- Primary: yfinance ---
    yf_error = None
    try:
        result = await _fetch_yfinance_historical(symbol, period, interval)
        if "error" not in result:
            cache.set(cache_key, result, CACHE_TTL_HISTORY)
            return result
        yf_error = result.get("error", "Unknown yfinance error")
        log.warning("yfinance returned error for %s: %s", symbol, yf_error)
    except Exception as e:
        yf_error = str(e)
        log.error("yfinance exception for %s: %s", symbol, e)

    # --- Fallback: Polygon.io ---
    if POLYGON_API_KEY:
        log.info("Falling back to Polygon.io for %s historical data", symbol)
        try:
            from terminalq.providers.polygon import get_historical as polygon_historical

            result = await polygon_historical(symbol, period, interval)
            if "error" not in result:
                result["source"] = "polygon.io (fallback)"
                cache.set(cache_key, result, CACHE_TTL_HISTORY)
                return result
            log.warning("Polygon.io also failed for %s: %s", symbol, result.get("error"))
        except Exception as e:
            log.error("Polygon.io exception for %s: %s", symbol, e)

    # --- Both sources failed ---
    return {
        "error": f"All data sources failed. yfinance: {yf_error}",
        "symbol": symbol,
        "source": "all_failed",
    }


async def get_dividends(symbol: str, years: int = 5) -> dict:
    """Get dividend history and metrics for a symbol.

    Tries yfinance first; falls back to Polygon.io when yfinance fails or
    returns an error and ``POLYGON_API_KEY`` is configured.
    """
    cache_key = f"yahoo_dividends_{symbol}_{years}"
    cached = cache.get(cache_key)
    if cached:
        log.debug("Cache hit: %s", cache_key)
        return cached

    # --- Primary: yfinance ---
    yf_error = None
    try:
        result = await _fetch_yfinance_dividends(symbol, years)
        if "error" not in result:
            cache.set(cache_key, result, CACHE_TTL_DIVIDENDS)
            return result
        yf_error = result.get("error", "Unknown yfinance error")
        log.warning("yfinance dividends returned error for %s: %s", symbol, yf_error)
    except Exception as e:
        yf_error = str(e)
        log.error("yfinance dividends exception for %s: %s", symbol, e)

    # --- Fallback: Polygon.io ---
    if POLYGON_API_KEY:
        log.info("Falling back to Polygon.io for %s dividend data", symbol)
        try:
            from terminalq.providers.polygon import get_dividends as polygon_dividends

            result = await polygon_dividends(symbol, years)
            if "error" not in result:
                result["source"] = "polygon.io (fallback)"
                cache.set(cache_key, result, CACHE_TTL_DIVIDENDS)
                return result
            log.warning("Polygon.io dividends also failed for %s: %s", symbol, result.get("error"))
        except Exception as e:
            log.error("Polygon.io dividends exception for %s: %s", symbol, e)

    # --- Both sources failed ---
    return {
        "error": f"All data sources failed. yfinance: {yf_error}",
        "symbol": symbol,
        "source": "all_failed",
    }
