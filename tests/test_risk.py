"""Tests for terminalq.analytics.risk — metric math and date alignment."""

import math
import statistics

import pytest

from terminalq.analytics import risk


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_cache_dir):
    pass


# --- Pure metric functions -------------------------------------------------


def test_daily_returns():
    assert risk._daily_returns([100, 110, 99]) == pytest.approx([0.10, -0.10])
    assert risk._daily_returns([100]) == []


def test_dated_returns_sorts_and_keys_by_date():
    bars = [("2026-01-03", 99.0), ("2026-01-01", 100.0), ("2026-01-02", 110.0)]
    assert risk._dated_returns(bars) == pytest.approx({"2026-01-02": 0.10, "2026-01-03": -0.10})


def test_sharpe_matches_definition():
    rets = [0.01, -0.005, 0.002, 0.007, -0.003]
    rf = 0.0001
    excess = [r - rf for r in rets]
    expected = statistics.mean(excess) / statistics.stdev(excess) * math.sqrt(252)
    assert risk._sharpe_ratio(rets, rf) == pytest.approx(expected, abs=1e-4)


def test_sharpe_none_for_constant_returns():
    assert risk._sharpe_ratio([0.01] * 10, 0.0) is None


def test_sortino_uses_all_periods_in_downside_deviation():
    # 4 days, 2 losses. Correct DD = sqrt((0.01^2 + 0.02^2) / 4), not / 2.
    rets = [0.03, -0.01, 0.02, -0.02]
    dd = math.sqrt((0.01**2 + 0.02**2) / 4)
    expected = statistics.mean(rets) / dd * math.sqrt(252)
    assert risk._sortino_ratio(rets, 0.0) == pytest.approx(expected, abs=1e-4)


def test_sortino_single_loss_is_defined():
    # The old formula required >= 2 losing days; one loss is enough.
    assert risk._sortino_ratio([0.02, 0.01, -0.01], 0.0) is not None


def test_sortino_none_without_downside():
    assert risk._sortino_ratio([0.01, 0.02, 0.03], 0.0) is None


def test_max_drawdown():
    assert risk._max_drawdown([100, 120, 90, 130, 104]) == pytest.approx(0.25)
    assert risk._max_drawdown([1, 2, 3]) == 0.0
    assert risk._max_drawdown([1]) is None


def test_var_and_cvar_historical():
    rets = [i / 1000 for i in range(-10, 90)]  # 100 returns, worst -0.010
    # 5% tail = 5 worst returns: -0.010 .. -0.006
    assert risk._var(rets, 0.95) == pytest.approx(-0.006)
    assert risk._cvar(rets, 0.95) == pytest.approx(-0.008)
    assert risk._var_95(rets) == risk._var(rets, 0.95)


def test_var_requires_min_observations():
    assert risk._var([0.01] * 5) is None
    assert risk._cvar([0.01] * 5) is None


def test_beta_of_scaled_series():
    bench = [0.01 * math.sin(i) for i in range(60)]
    port = [1.5 * b for b in bench]
    assert risk._beta(port, bench) == pytest.approx(1.5, abs=1e-4)


def test_beta_none_for_flat_benchmark():
    assert risk._beta([0.01] * 30, [0.0] * 30) is None


# --- Date alignment ---------------------------------------------------------


def test_portfolio_returns_align_by_date_not_position():
    # B starts trading a day later. Position-based alignment would pair
    # A's day-2 return with B's day-3 return.
    a = {"d2": 0.10, "d3": 0.00, "d4": 0.00}
    b = {"d3": -0.50, "d4": 0.20}
    dates, rets = risk._portfolio_returns({"A": a, "B": b}, {"A": 0.5, "B": 0.5})
    assert dates == ["d2", "d3", "d4"]
    # d2: only A traded -> renormalized to A's return
    assert rets == pytest.approx([0.10, -0.25, 0.10])


# --- End-to-end with mocked providers ----------------------------------------


def _bars(start_price: float, daily: list[float], dates: list[str]) -> list[dict]:
    prices = [start_price]
    for r in daily:
        prices.append(prices[-1] * (1 + r))
    return [{"date": d, "close": p} for d, p in zip(dates, prices)]


@pytest.fixture
def mock_market(monkeypatch):
    dates = [f"2026-{m:02d}-{d:02d}" for m in (1, 2, 3) for d in range(1, 29)]  # 84 dates
    spy_daily = [0.01 * math.sin(i / 3) for i in range(len(dates) - 1)]
    histories = {
        "SPY": _bars(500, spy_daily, dates),
        # AAA moves 2x SPY on the same dates, newest-first to test ordering
        "AAA": list(reversed(_bars(50, [2 * r for r in spy_daily], dates))),
        # NEW only has the last 40 dates and zero returns
        "NEW": _bars(10, [0.0] * 39, dates[-40:]),
    }
    holdings = [
        {"symbol": "AAA", "market_value": 6000},
        {"symbol": "AAA", "market_value": 2000},  # second account, aggregated
        {"symbol": "NEW", "market_value": 2000},
        {"symbol": "CASH", "market_value": 5000},  # excluded
        {"symbol": "GONE", "market_value": 0},  # ignored
    ]

    async def fake_hist(symbol, period="1y", interval="1d"):
        if symbol in histories:
            return {"symbol": symbol, "prices": histories[symbol]}
        return {"error": "not found", "symbol": symbol}

    async def fake_series(series_id, limit=12):
        return {"series_id": series_id, "latest_value": 4.0, "latest_date": "2026-03-27"}

    monkeypatch.setattr(risk.portfolio, "load_portfolio", lambda: holdings)
    monkeypatch.setattr(risk.historical, "get_historical", fake_hist)
    monkeypatch.setattr(risk.fred, "get_series", fake_series)
    return dates


async def test_compute_portfolio_risk_end_to_end(mock_market):
    result = await risk.compute_portfolio_risk("3mo")
    assert "error" not in result, result
    assert result["symbols_analyzed"] == 2
    assert result["missing_symbols"] == []
    assert result["data_points"] == len(mock_market) - 1
    assert result["start_date"] == mock_market[1]
    assert result["end_date"] == mock_market[-1]
    assert result["risk_free_rate"] == 0.04
    assert result["risk_free_source"].startswith("FRED DTB3")
    # Before NEW trades the portfolio is 100% AAA (beta 2); after, 80% AAA (beta 1.6).
    assert 1.6 <= result["beta_vs_spy"] <= 2.0
    assert result["beta_observations"] == len(mock_market) - 1
    assert result["var_95"] is not None
    assert result["cvar_95"] <= result["var_95"]  # expected shortfall is at least as bad
    assert 0 <= result["max_drawdown"] < 1


async def test_risk_free_falls_back_to_default(mock_market, monkeypatch):
    async def failing_series(series_id, limit=12):
        return {"error": "HTTP 500", "source": "fred"}

    monkeypatch.setattr(risk.fred, "get_series", failing_series)
    result = await risk.compute_portfolio_risk("3mo")
    assert result["risk_free_rate"] == risk.RISK_FREE_RATE_DEFAULT
    assert result["risk_free_source"] == "default"


async def test_no_holdings(monkeypatch):
    monkeypatch.setattr(risk.portfolio, "load_portfolio", lambda: [])
    result = await risk.compute_portfolio_risk()
    assert result["error"] == "No portfolio holdings found"


async def test_cash_only_portfolio(monkeypatch):
    monkeypatch.setattr(risk.portfolio, "load_portfolio", lambda: [{"symbol": "CASH", "market_value": 100}])
    result = await risk.compute_portfolio_risk()
    assert result["error"] == "Portfolio has no equity value"
