"""Portfolio risk analytics — Sharpe, Sortino, max drawdown, VaR/CVaR, beta.

Uses only stdlib math/statistics. Price histories come from the historical
provider and holdings from the portfolio provider.

Methodology (all statistics on daily simple returns):

- Returns are aligned by calendar date. Each symbol's return on a date is its
  close that day over its previous close. The portfolio return on a date is the
  weighted average of the symbols that traded that day, with weights
  renormalized over those symbols (current-weights backtest; no rebalancing
  drift).
- Sharpe: mean daily excess return / stdev of daily excess return, x sqrt(252).
- Sortino: mean daily excess return / target downside deviation, x sqrt(252).
  Downside deviation = sqrt(sum(min(0, excess)^2) / N) over ALL N days
  (Sortino & Price, 1994), not only the losing days.
- VaR/CVaR: historical, one-day, at VAR_CONFIDENCE. Reported as returns
  (negative = loss). CVaR is the mean return of the days at or beyond VaR.
- Beta: cov(portfolio, benchmark) / var(benchmark) over dates both traded.
- Risk-free rate: latest FRED 3-month T-bill (DTB3); falls back to
  RISK_FREE_RATE_DEFAULT.
"""

import asyncio
import math
import statistics

from terminalq import cache
from terminalq.config import (
    CACHE_TTL_RISK,
    CASH_SYMBOLS,
    PORTFOLIO_DIR,
    RISK_BENCHMARK,
    RISK_FREE_RATE_DEFAULT,
    RISK_FREE_SERIES,
    RISK_MIN_OBSERVATIONS,
    TRADING_DAYS_PER_YEAR,
    VAR_CONFIDENCE,
)
from terminalq.logging_config import log
from terminalq.providers import fred, historical, portfolio

# Kept for backward compatibility with callers that imported these names.
RISK_FREE_RATE = RISK_FREE_RATE_DEFAULT
TRADING_DAYS = TRADING_DAYS_PER_YEAR


def _daily_returns(prices: list[float]) -> list[float]:
    """Compute simple daily returns from closing prices (oldest first)."""
    if len(prices) < 2:
        return []
    return [(prices[i] / prices[i - 1]) - 1.0 for i in range(1, len(prices)) if prices[i - 1] != 0]


def _dated_returns(bars: list[tuple[str, float]]) -> dict[str, float]:
    """Map date -> simple return from (date, close) bars in any order."""
    ordered = sorted((d, c) for d, c in bars if c is not None)
    out: dict[str, float] = {}
    for (_, prev), (date, close) in zip(ordered, ordered[1:]):
        if prev:
            out[date] = close / prev - 1.0
    return out


def _portfolio_returns(
    symbol_returns: dict[str, dict[str, float]], weights: dict[str, float]
) -> tuple[list[str], list[float]]:
    """Weighted portfolio return per date, renormalizing over symbols that traded.

    Returns (dates ascending, returns).
    """
    all_dates = sorted({d for rets in symbol_returns.values() for d in rets})
    dates: list[str] = []
    returns: list[float] = []
    for d in all_dates:
        num = 0.0
        den = 0.0
        for sym, rets in symbol_returns.items():
            r = rets.get(d)
            if r is not None:
                w = weights.get(sym, 0.0)
                num += w * r
                den += w
        if den > 0:
            dates.append(d)
            returns.append(num / den)
    return dates, returns


def _sharpe_ratio(returns: list[float], risk_free_daily: float) -> float | None:
    """Annualized Sharpe ratio."""
    if len(returns) < 2:
        return None
    excess = [r - risk_free_daily for r in returns]
    std = statistics.stdev(excess)
    if std == 0:
        return None
    return round(statistics.mean(excess) / std * math.sqrt(TRADING_DAYS_PER_YEAR), 4)


def _sortino_ratio(returns: list[float], risk_free_daily: float) -> float | None:
    """Annualized Sortino ratio using target downside deviation over all periods.

    Returns None when there are fewer than two returns or no downside at all
    (the ratio is unbounded).
    """
    if len(returns) < 2:
        return None
    excess = [r - risk_free_daily for r in returns]
    downside_sq = sum(min(0.0, e) ** 2 for e in excess)
    if downside_sq == 0:
        return None
    downside_dev = math.sqrt(downside_sq / len(excess))
    return round(statistics.mean(excess) / downside_dev * math.sqrt(TRADING_DAYS_PER_YEAR), 4)


def _max_drawdown(prices: list[float]) -> float | None:
    """Maximum peak-to-trough decline as a positive fraction (oldest first)."""
    if len(prices) < 2:
        return None
    peak = prices[0]
    max_dd = 0.0
    for price in prices:
        peak = max(peak, price)
        if peak > 0:
            max_dd = max(max_dd, (peak - price) / peak)
    return round(max_dd, 4)


def _tail(returns: list[float], confidence: float) -> list[float]:
    """Worst (1 - confidence) share of returns, at least one observation."""
    # round() guards against float error: 100 * (1 - 0.95) == 5.000000000000004
    k = max(1, math.ceil(round(len(returns) * (1.0 - confidence), 9)))
    return sorted(returns)[:k]


def _var(returns: list[float], confidence: float = VAR_CONFIDENCE) -> float | None:
    """Historical one-day Value at Risk as a return (negative = loss)."""
    if len(returns) < RISK_MIN_OBSERVATIONS:
        return None
    return round(_tail(returns, confidence)[-1], 4)


def _cvar(returns: list[float], confidence: float = VAR_CONFIDENCE) -> float | None:
    """Historical one-day Conditional VaR (expected shortfall) as a return."""
    if len(returns) < RISK_MIN_OBSERVATIONS:
        return None
    return round(statistics.mean(_tail(returns, confidence)), 4)


def _var_95(returns: list[float]) -> float | None:
    """Historical one-day VaR at 95% (kept for backward compatibility)."""
    return _var(returns, 0.95)


def _beta(portfolio_returns: list[float], benchmark_returns: list[float]) -> float | None:
    """Beta of portfolio vs benchmark; inputs must already be date-aligned."""
    n = min(len(portfolio_returns), len(benchmark_returns))
    if n < RISK_MIN_OBSERVATIONS:
        return None
    pr = portfolio_returns[:n]
    br = benchmark_returns[:n]
    var_br = statistics.variance(br)
    if var_br == 0:
        return None
    mean_pr = statistics.mean(pr)
    mean_br = statistics.mean(br)
    cov = sum((p - mean_pr) * (b - mean_br) for p, b in zip(pr, br)) / (n - 1)
    return round(cov / var_br, 4)


async def _risk_free_rate() -> tuple[float, str]:
    """Latest annualized 3-month T-bill rate, or the configured default."""
    try:
        result = await fred.get_series(RISK_FREE_SERIES, limit=1)
    except Exception as e:  # providers should not raise, but never fail risk on this
        log.warning("Risk-free rate fetch raised: %s", e)
        result = {"error": str(e)}
    value = result.get("latest_value") if isinstance(result, dict) else None
    if isinstance(value, (int, float)) and 0 <= value < 25:
        return round(value / 100.0, 5), f"FRED {RISK_FREE_SERIES} ({result.get('latest_date')})"
    return RISK_FREE_RATE_DEFAULT, "default"


def _holdings_fingerprint() -> str:
    """Changes whenever the holdings file changes, so cached results refresh."""
    path = PORTFOLIO_DIR / "portfolio-holdings.md"
    try:
        stat = path.stat()
    except OSError:
        return "none"
    return f"{int(stat.st_mtime)}_{stat.st_size}"


async def compute_portfolio_risk(period: str = "1y") -> dict:
    """Compute portfolio risk metrics.

    Args:
        period: Historical period for analysis (default "1y").

    Returns:
        Dict with annual return/volatility, Sharpe, Sortino, max drawdown,
        one-day VaR and CVaR, beta vs the benchmark, and data-quality fields.
    """
    cache_key = f"risk_metrics_{period}_{_holdings_fingerprint()}"
    cached = cache.get(cache_key)
    if cached:
        log.debug("Cache hit: %s", cache_key)
        return cached

    holdings = portfolio.load_portfolio()
    if not holdings:
        return {"error": "No portfolio holdings found", "source": "analytics"}

    symbol_values: dict[str, float] = {}
    for h in holdings:
        sym = h["symbol"]
        val = h.get("market_value", 0) or 0
        if sym in CASH_SYMBOLS or val <= 0:
            continue
        symbol_values[sym] = symbol_values.get(sym, 0.0) + val

    total_value = sum(symbol_values.values())
    if total_value <= 0:
        return {"error": "Portfolio has no equity value", "source": "analytics"}

    weights = {sym: val / total_value for sym, val in symbol_values.items()}
    equity_symbols = list(symbol_values)
    all_symbols = equity_symbols + ([RISK_BENCHMARK] if RISK_BENCHMARK not in symbol_values else [])
    log.info("Fetching historical data for %d symbols for risk analysis", len(all_symbols))

    hist_results, (rf_annual, rf_source) = await asyncio.gather(
        asyncio.gather(
            *[historical.get_historical(sym, period=period, interval="1d") for sym in all_symbols],
            return_exceptions=True,
        ),
        _risk_free_rate(),
    )

    symbol_returns: dict[str, dict[str, float]] = {}
    for sym, result in zip(all_symbols, hist_results):
        if isinstance(result, BaseException):
            log.warning("Failed to fetch historical for %s: %s", sym, result)
            continue
        if not isinstance(result, dict) or "error" in result:
            continue
        bars = [(p["date"], p["close"]) for p in result.get("prices", []) if "date" in p and "close" in p]
        rets = _dated_returns(bars)
        if rets:
            symbol_returns[sym] = rets

    held = {s: symbol_returns[s] for s in equity_symbols if s in symbol_returns}
    if not held:
        return {"error": "No historical return data for portfolio symbols", "source": "analytics"}

    dates, port_returns = _portfolio_returns(held, weights)
    if len(port_returns) < RISK_MIN_OBSERVATIONS:
        return {"error": "Insufficient data points for risk calculation", "source": "analytics"}

    risk_free_daily = rf_annual / TRADING_DAYS_PER_YEAR

    equity_curve = [1.0]
    for r in port_returns:
        equity_curve.append(equity_curve[-1] * (1.0 + r))

    days = len(port_returns)
    total_return = equity_curve[-1] - 1.0
    annual_return = (1.0 + total_return) ** (TRADING_DAYS_PER_YEAR / days) - 1.0
    annual_volatility = statistics.stdev(port_returns) * math.sqrt(TRADING_DAYS_PER_YEAR)

    bench = symbol_returns.get(RISK_BENCHMARK, {})
    paired = [(r, bench[d]) for d, r in zip(dates, port_returns) if d in bench]
    beta = _beta([p for p, _ in paired], [b for _, b in paired]) if paired else None

    analyzed_weight = sum(weights[s] for s in held)
    result = {
        "period": period,
        "start_date": dates[0],
        "end_date": dates[-1],
        "data_points": days,
        "symbols_analyzed": len(held),
        "total_symbols": len(equity_symbols),
        "missing_symbols": sorted(set(equity_symbols) - set(held)),
        "weight_analyzed_pct": round(analyzed_weight * 100, 2),
        "total_return": round(total_return, 4),
        "annual_return": round(annual_return, 4),
        "annual_volatility": round(annual_volatility, 4),
        "sharpe_ratio": _sharpe_ratio(port_returns, risk_free_daily),
        "sortino_ratio": _sortino_ratio(port_returns, risk_free_daily),
        "max_drawdown": _max_drawdown(equity_curve),
        "var_95": _var(port_returns, 0.95),
        "cvar_95": _cvar(port_returns, 0.95),
        "beta_vs_spy": beta,
        "benchmark": RISK_BENCHMARK,
        "beta_observations": len(paired),
        "risk_free_rate": rf_annual,
        "risk_free_source": rf_source,
        "methodology": (
            "Daily simple returns aligned by date; current weights; Sortino uses downside deviation over "
            "all days; VaR/CVaR are historical one-day returns (negative = loss)."
        ),
        "source": "analytics",
    }
    cache.set(cache_key, result, CACHE_TTL_RISK)
    return result
