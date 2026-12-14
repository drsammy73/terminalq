"""Tests for server chart tools that post-process analytics output."""

from terminalq import server


async def test_chart_allocation_renders_dollar_values(monkeypatch):
    alloc = {
        "total_value": 10000.0,
        "by_asset_class": {"US Equity": 60.0, "Fixed Income": 40.0},
        "holdings": [
            {"symbol": "VTI", "market_value": 4000.0, "asset_class": "US Equity"},
            {"symbol": "VOO", "market_value": 2000.0, "asset_class": "US Equity"},
            {"symbol": "BND", "market_value": 4000.0, "asset_class": "Fixed Income"},
        ],
        "source": "analytics",
    }
    monkeypatch.setattr(server.allocation, "compute_allocation", lambda: alloc)
    tool = getattr(server.terminalq_chart_allocation, "fn", server.terminalq_chart_allocation)

    out = await tool()

    assert "US Equity" in out and "Fixed Income" in out
    assert "60.0%" in out and "40.0%" in out
    assert "$    6,000.00" in out and "$    4,000.00" in out


async def test_chart_allocation_passes_errors_through(monkeypatch):
    monkeypatch.setattr(server.allocation, "compute_allocation", lambda: {"error": "No portfolio holdings found"})
    tool = getattr(server.terminalq_chart_allocation, "fn", server.terminalq_chart_allocation)

    out = await tool()

    assert "No portfolio holdings found" in out
