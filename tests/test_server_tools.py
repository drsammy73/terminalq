"""Tests for the MCP tool layer in terminalq.server.

Providers are replaced with fakes, so these tests cover the server's own
logic: argument handling, aggregation, chart wiring, error passthrough and
the audit decorator. Provider behaviour is tested in the provider test files.
"""

import json

import pytest

from terminalq import audit, server, usage_tracker

TOOL_NAMES = sorted(n for n in dir(server) if n.startswith("terminalq_"))


def _bars(closes, start_day=1, month=1, year=2026):
    return [
        {
            "date": f"{year}-{month:02d}-{start_day + i:02d}",
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 1000,
        }
        for i, c in enumerate(closes)
    ]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch, tmp_cache_dir):
    """Keep the audit trail and usage counters out of the real data directory."""
    monkeypatch.setattr(audit, "AUDIT_DIR", tmp_path / "audit")
    monkeypatch.setattr(usage_tracker, "_USAGE_DIR", tmp_path / "usage")


def call(name, **kwargs):
    fn = getattr(server, name)
    return getattr(fn, "fn", fn)(**kwargs)


def patch_async(monkeypatch, target, attr, value):
    async def fake(*args, **kwargs):
        return value(*args, **kwargs) if callable(value) else value

    monkeypatch.setattr(target, attr, fake)


HOLDINGS = [
    {"symbol": "CASH", "name": "Cash", "shares": 500.0, "cost_basis": 0.0, "market_value": 500.0,
     "unrealized_gl": 0.0, "account": "Brokerage"},
    {"symbol": "VTI", "name": "Total Market", "shares": 10.0, "cost_basis": 2500.0, "market_value": 3000.0,
     "unrealized_gl": 500.0, "account": "Brokerage"},
    {"symbol": "VTI", "name": "Total Market", "shares": 5.0, "cost_basis": 1200.0, "market_value": 1500.0,
     "unrealized_gl": 300.0, "account": "IRA"},
    {"symbol": "BND", "name": "Bonds", "shares": 20.0, "cost_basis": 1500.0, "market_value": 1400.0,
     "unrealized_gl": -100.0, "account": "IRA"},
]  # fmt: skip


@pytest.fixture
def holdings(monkeypatch):
    monkeypatch.setattr(server.portfolio, "load_portfolio", lambda: HOLDINGS)
    monkeypatch.setattr(server.portfolio, "get_portfolio_as_of", lambda: "Dec 1, 2026")
    monkeypatch.setattr(server.portfolio, "get_unique_symbols", lambda: ["CASH", "VTI", "BND"])
    return HOLDINGS


# --- Registration ----------------------------------------------------------


def test_all_tools_registered():
    assert len(TOOL_NAMES) == 32


async def test_mcp_lists_every_tool():
    listed = {t.name for t in await server.mcp.list_tools()}
    assert listed == set(TOOL_NAMES)


# --- Pass-through tools: upper-casing, list parsing, JSON output -------------

PASSTHROUGH = [
    ("terminalq_get_quote", {"symbol": "aapl"}, server.finnhub, "get_quote", ("AAPL",)),
    ("terminalq_get_company_profile", {"symbol": "aapl"}, server.finnhub, "get_company_profile", ("AAPL",)),
    ("terminalq_get_news", {"symbol": "aapl", "days": 3}, server.finnhub, "get_company_news", ("AAPL", 3)),
    ("terminalq_get_earnings", {"symbol": "msft"}, server.finnhub, "get_earnings", ("MSFT",)),
    ("terminalq_get_analyst_ratings", {"symbol": "nvda"}, server.finnhub, "get_analyst_ratings", ("NVDA",)),
    ("terminalq_get_economic_calendar", {"days": 5}, server.finnhub, "get_economic_calendar", (5,)),
    ("terminalq_get_historical", {"symbol": "spy", "period": "1mo"}, server.historical, "get_historical",
     ("SPY", "1mo", "1d")),
    ("terminalq_get_dividends", {"symbol": "vti", "years": 2}, server.historical, "get_dividends", ("VTI", 2)),
    ("terminalq_get_financials", {"symbol": "aapl"}, server.edgar, "get_financials", ("AAPL", "income", 4)),
    ("terminalq_get_filings", {"symbol": "aapl", "filing_type": "10-K", "limit": 2}, server.edgar, "get_filings",
     ("AAPL", "10-K", 2)),
    ("terminalq_get_economic_indicator", {"indicator": "cpi", "limit": 3}, server.fred, "get_series", ("cpi", 3)),
    ("terminalq_get_macro_dashboard", {}, server.fred, "get_economic_dashboard", ()),
    ("terminalq_get_technicals", {"symbol": "aapl"}, server.technical, "get_full_technicals", ("AAPL",)),
    ("terminalq_get_crypto", {"symbol": "btc"}, server.coingecko, "get_crypto_quote", ("btc",)),
    ("terminalq_get_risk_metrics", {"period": "6mo"}, server.risk, "compute_portfolio_risk", ("6mo",)),
]  # fmt: skip


@pytest.mark.parametrize("tool, kwargs, module, attr, expected_args", PASSTHROUGH, ids=[p[0] for p in PASSTHROUGH])
async def test_passthrough_tools(monkeypatch, tool, kwargs, module, attr, expected_args):
    seen = {}

    async def fake(*args, **kw):
        seen["args"] = args
        return {"ok": True, "source": "fake"}

    monkeypatch.setattr(module, attr, fake)
    out = json.loads(await call(tool, **kwargs))
    assert out == {"ok": True, "source": "fake"}
    assert seen["args"] == expected_args


@pytest.mark.parametrize(
    "tool, module, attr",
    [
        ("terminalq_get_quotes_batch", server.finnhub, "get_quotes_batch"),
        ("terminalq_get_crypto_batch", server.coingecko, "get_crypto_batch"),
    ],
)
async def test_batch_tools_parse_symbol_lists(monkeypatch, tool, module, attr):
    seen = {}

    async def fake(symbols):
        seen["symbols"] = symbols
        return [{"symbol": s} for s in symbols]

    monkeypatch.setattr(module, attr, fake)
    out = json.loads(await call(tool, symbols=" aapl, msft ,,vti "))
    assert seen["symbols"] == ["AAPL", "MSFT", "VTI"]
    assert [q["symbol"] for q in out] == ["AAPL", "MSFT", "VTI"]


async def test_screen_stocks_forwards_filters(monkeypatch):
    seen = {}

    async def fake(**kw):
        seen.update(kw)
        return {"results": []}

    monkeypatch.setattr(server.screener, "screen_stocks", fake)
    await call("terminalq_screen_stocks", sector="Tech", min_market_cap=1000, limit=5)
    assert seen == {"sector": "Tech", "min_market_cap": 1000, "max_market_cap": 0, "limit": 5}


async def test_web_search_caps_count(monkeypatch):
    seen = {}

    async def fake(query, count):
        seen["count"] = count
        return {"results": []}

    monkeypatch.setattr(server.search, "web_search", fake)
    await call("terminalq_web_search", query="fed", count=500)
    assert seen["count"] == 20


async def test_provider_errors_pass_through(monkeypatch):
    patch_async(monkeypatch, server.finnhub, "get_quote", {"error": "HTTP 401", "symbol": "SPY", "source": "finnhub"})
    out = json.loads(await call("terminalq_get_quote", symbol="spy"))
    assert out["error"] == "HTTP 401"


# --- Portfolio ---------------------------------------------------------------


async def test_get_portfolio_totals_and_grouping(holdings):
    out = json.loads(await call("terminalq_get_portfolio"))
    assert out["total_market_value"] == 6400.0
    assert out["total_cost_basis"] == 5200.0
    assert out["total_unrealized_gl"] == 700.0
    assert out["accounts"]["Brokerage"]["account_value"] == 3500.0
    assert out["accounts"]["IRA"]["account_value"] == 2900.0
    assert out["as_of"].startswith("Dec 1, 2026")


async def test_get_portfolio_empty(monkeypatch):
    monkeypatch.setattr(server.portfolio, "load_portfolio", lambda: [])
    assert "error" in json.loads(await call("terminalq_get_portfolio"))


async def test_portfolio_live_prices_and_daily_change(holdings, monkeypatch):
    seen = {}

    async def quotes(symbols):
        seen["symbols"] = symbols
        return [
            {"symbol": "VTI", "current_price": 310.0, "change": 2.0, "percent_change": 0.65},
            {"symbol": "BND", "error": "HTTP 429"},
        ]

    monkeypatch.setattr(server.finnhub, "get_quotes_batch", quotes)
    out = json.loads(await call("terminalq_get_portfolio_live"))

    assert seen["symbols"] == ["VTI", "BND"]  # cash is never quoted
    by = {(h["symbol"], h["account"]): h for h in out["holdings"]}
    assert by[("VTI", "Brokerage")]["live_value"] == 3100.0
    assert by[("VTI", "IRA")]["daily_change"] == 10.0
    assert by[("BND", "IRA")]["price_source"] == "stale_reference"
    assert by[("CASH", "Brokerage")]["price_source"] == "cash"
    assert out["stale_holdings_count"] == 1  # only BND; cash is not a stale quote
    assert out["total_live_value"] == 500 + 3100 + 1550 + 1400
    assert out["total_daily_change"] == 30.0


async def test_watchlist_merges_quotes(monkeypatch):
    monkeypatch.setattr(server.portfolio, "load_watchlist", lambda: [{"symbol": "AAPL"}, {"symbol": "ZZZ"}])
    patch_async(
        monkeypatch,
        server.finnhub,
        "get_quotes_batch",
        [{"symbol": "AAPL", "current_price": 200.0, "change": 1.0, "percent_change": 0.5}],
    )
    out = json.loads(await call("terminalq_get_watchlist"))
    assert out["watchlist"][0]["current_price"] == 200.0
    assert out["watchlist"][1]["current_price"] is None


async def test_rsu_schedule(monkeypatch):
    monkeypatch.setattr(server.portfolio, "load_rsu_schedule", lambda: [{"date": "May 15, 2027"}])
    assert json.loads(await call("terminalq_get_rsu_schedule"))["rsu_schedule"][0]["date"] == "May 15, 2027"
    monkeypatch.setattr(server.portfolio, "load_rsu_schedule", lambda: [])
    assert "error" in json.loads(await call("terminalq_get_rsu_schedule"))


async def test_get_allocation(monkeypatch):
    monkeypatch.setattr(server.allocation, "compute_allocation", lambda: {"by_asset_class": {"US Equity": 100.0}})
    assert json.loads(await call("terminalq_get_allocation"))["by_asset_class"] == {"US Equity": 100.0}


# --- Charts ------------------------------------------------------------------


async def test_chart_price_line_summary(monkeypatch):
    patch_async(monkeypatch, server.historical, "get_historical", {"prices": _bars([100, 105, 110])})
    out = await call("terminalq_chart_price", symbol="spy", period="1mo")
    assert out.startswith("SPY — $110.00 (+10.0% over 1mo)")
    assert "High: $111.10" in out and "Low: $99.00" in out
    assert "01-01" in out  # MM-DD labels within a year


async def test_chart_price_long_period_labels_include_year(monkeypatch):
    bars = _bars([100.0] * 3, year=2024) + _bars([120.0] * 3, year=2026)
    patch_async(monkeypatch, server.historical, "get_historical", {"prices": bars})
    out = await call("terminalq_chart_price", symbol="spy", period="2y")
    assert "2024-01-01" in out


async def test_chart_price_candlestick(monkeypatch):
    patch_async(monkeypatch, server.historical, "get_historical", {"prices": _bars([100 + i for i in range(10)])})
    out = await call("terminalq_chart_price", symbol="spy", chart_type="candlestick")
    assert out.startswith("SPY — $109.00")
    assert "```" in out


async def test_chart_price_errors(monkeypatch):
    patch_async(monkeypatch, server.historical, "get_historical", {"error": "not found", "symbol": "ZZZ"})
    assert json.loads(await call("terminalq_chart_price", symbol="zzz"))["error"] == "not found"
    patch_async(monkeypatch, server.historical, "get_historical", {"prices": []})
    assert json.loads(await call("terminalq_chart_price", symbol="zzz"))["error"] == "No price data"


async def test_chart_comparison_aligns_on_common_dates(monkeypatch):
    """Regression: series were paired by position, so a symbol with a shorter
    history was compared over a different window."""
    histories = {
        "SPY": {"prices": _bars([100, 100, 100, 110], start_day=1)},  # Jan 1-4
        "NEW": {"prices": _bars([50, 55], start_day=3)},  # Jan 3-4 only
    }
    patch_async(monkeypatch, server.historical, "get_historical", lambda sym, *a: histories[sym])
    out = await call("terminalq_chart_comparison", symbols="spy,new", period="1mo")
    assert "2026-01-03 to 2026-01-04" in out
    assert "SPY (+10.0%)" in out  # Jan 3 -> Jan 4, not Jan 1 -> Jan 2 (0%)
    assert "NEW (+10.0%)" in out


@pytest.mark.parametrize(
    "symbols, histories, error",
    [
        ("spy", {}, "Provide at least 2 symbols"),
        ("spy,zzz", {"SPY": {"prices": _bars([1, 2])}, "ZZZ": {"error": "x"}}, "Need at least 2 symbols"),
        (
            "a,b",
            {"A": {"prices": _bars([1, 2], start_day=1)}, "B": {"prices": _bars([1, 2], start_day=10)}},
            "no overlapping",
        ),
    ],
)
async def test_chart_comparison_errors(monkeypatch, symbols, histories, error):
    patch_async(monkeypatch, server.historical, "get_historical", lambda sym, *a: histories[sym])
    assert error in json.loads(await call("terminalq_chart_comparison", symbols=symbols))["error"]


async def test_chart_yield_curve(monkeypatch):
    yields = {"DGS1MO": 4.3, "DGS3MO": 4.25, "DGS2": 4.0, "DGS10": 4.5, "DGS30": 4.8}

    async def series(sid, limit=12):
        return {"latest_value": yields[sid]} if sid in yields else {"error": "HTTP 500"}

    monkeypatch.setattr(server.fred, "get_series", series)
    out = await call("terminalq_chart_yield_curve")
    assert "Spread: +0.50%" in out and "1mo" in out and "30Y" in out


async def test_chart_yield_curve_insufficient(monkeypatch):
    patch_async(monkeypatch, server.fred, "get_series", {"error": "HTTP 500"})
    assert "Insufficient" in json.loads(await call("terminalq_chart_yield_curve"))["error"]


async def test_chart_sector_heatmap(monkeypatch):
    def hist(etf, *a):
        return {"prices": _bars([100, 105])} if etf == "XLK" else {"prices": _bars([100, 98])}

    patch_async(monkeypatch, server.historical, "get_historical", hist)
    out = await call("terminalq_chart_sector_heatmap")
    lines = [ln for ln in out.splitlines() if "%" in ln]
    assert "Technology" in lines[0] and "+5.00%" in lines[0]
    assert len(lines) == 11


# --- Forex -----------------------------------------------------------------------


async def test_forex_dashboard_reports_errors_per_pair(monkeypatch):
    async def forex(pair, limit=30):
        if pair == "usdjpy":
            return {"error": "HTTP 500"}
        return {"latest_rate": 1.1, "change": 0.01, "change_pct": 0.9, "latest_date": "2026-12-10"}

    monkeypatch.setattr(server.fred, "get_forex", forex)
    out = json.loads(await call("terminalq_get_forex"))["forex_rates"]
    assert out["USDJPY"] == {"error": "HTTP 500"}
    assert out["EURUSD"]["rate"] == 1.1
    assert len(out) == len(server.fred.FOREX_SERIES_MAP)


async def test_forex_single_pair(monkeypatch):
    patch_async(monkeypatch, server.fred, "get_forex", {"pair": "EURUSD", "latest_rate": 1.08})
    assert json.loads(await call("terminalq_get_forex", pair="eurusd"))["latest_rate"] == 1.08


# --- Audit decorator and introspection tools ----------------------------------


async def test_audited_tools_write_audit_trail_and_usage(monkeypatch):
    patch_async(monkeypatch, server.finnhub, "get_quote", {"symbol": "SPY", "current_price": 1.0, "source": "finnhub"})
    await call("terminalq_get_quote", symbol="spy")
    await call("terminalq_get_quote", symbol="qqq")

    log = json.loads(await call("terminalq_get_audit_log"))
    assert log["total_entries"] == 2
    assert log["entries"][-1]["tool"] == "terminalq_get_quote"
    assert log["entries"][-1]["args"] == {"symbol": "qqq"}

    usage = json.loads(await call("terminalq_get_usage_stats"))
    assert usage["today"]["tool_calls"] == 2
    assert usage["today"]["payload_bytes"] > 0


async def test_introspection_tools_do_not_audit_themselves():
    await call("terminalq_get_audit_log")
    await call("terminalq_get_usage_stats")
    assert json.loads(await call("terminalq_get_audit_log"))["total_entries"] == 0
