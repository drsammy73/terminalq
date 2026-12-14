"""Tests for terminalq.analytics.allocation."""

import pytest

from terminalq.analytics import allocation

CLASSIFICATIONS = """# ETF Classifications

| Symbol | Name | Asset Class | Region | Sub-Class |
|--------|------|-------------|--------|-----------|
| VTI | Total Market | US Equity | US | Total Market |
| VXUS | Intl | International Equity | Ex-US | Total Market |
| BND | Bonds | Fixed Income | US | Aggregate |
"""


@pytest.fixture
def portfolio_dir(tmp_path, tmp_cache_dir, monkeypatch):
    (tmp_path / "etf-classifications.md").write_text(CLASSIFICATIONS)
    (tmp_path / "portfolio-holdings.md").write_text("placeholder")
    monkeypatch.setattr(allocation, "PORTFOLIO_DIR", tmp_path)
    return tmp_path


def _set_holdings(monkeypatch, holdings):
    monkeypatch.setattr(allocation.portfolio, "load_portfolio", lambda: holdings)


def test_parse_classifications(portfolio_dir):
    parsed = allocation._parse_etf_classifications()
    assert parsed["VTI"]["asset_class"] == "US Equity"
    assert parsed["VXUS"]["region"] == "Ex-US"
    assert parsed["BND"]["sub_class"] == "Aggregate"


def test_allocation_groups_and_aggregates(portfolio_dir, monkeypatch):
    _set_holdings(
        monkeypatch,
        [
            {"symbol": "VTI", "market_value": 5000, "name": "Total Market"},
            {"symbol": "VTI", "market_value": 1000},  # second account
            {"symbol": "VXUS", "market_value": 2000},
            {"symbol": "BND", "market_value": 2000},
        ],
    )
    result = allocation.compute_allocation()
    assert result["total_value"] == 10000
    assert result["num_holdings"] == 3
    assert result["by_asset_class"] == {"US Equity": 60.0, "International Equity": 20.0, "Fixed Income": 20.0}
    assert result["by_region"] == {"US": 80.0, "Ex-US": 20.0}
    assert result["unclassified"] == []
    assert result["holdings"][0]["symbol"] == "VTI"


def test_group_totals_are_not_built_from_rounded_parts(portfolio_dir, monkeypatch):
    # Three equal US Equity holdings plus one tiny one: rounding each to 2dp
    # first would make the group total drift from the true weight.
    _set_holdings(
        monkeypatch,
        [{"symbol": s, "market_value": 1} for s in ("AAA", "BBB", "CCC")] + [{"symbol": "VTI", "market_value": 0}],
    )
    result = allocation.compute_allocation()
    assert result["by_asset_class"]["Unclassified"] == 100.0
    assert sum(result["by_asset_class"].values()) == pytest.approx(100.0, abs=0.01)


def test_unclassified_reported(portfolio_dir, monkeypatch):
    _set_holdings(monkeypatch, [{"symbol": "ZZZ", "market_value": 100}])
    result = allocation.compute_allocation()
    assert result["unclassified"] == ["ZZZ"]
    assert result["by_asset_class"] == {"Unclassified": 100.0}


def test_cache_refreshes_when_holdings_file_changes(portfolio_dir, monkeypatch):
    import os

    _set_holdings(monkeypatch, [{"symbol": "VTI", "market_value": 100}])
    first = allocation.compute_allocation()
    assert first["by_asset_class"] == {"US Equity": 100.0}

    _set_holdings(monkeypatch, [{"symbol": "BND", "market_value": 100}])
    holdings_file = portfolio_dir / "portfolio-holdings.md"
    holdings_file.write_text("edited holdings, different size")
    st = holdings_file.stat()
    os.utime(holdings_file, (st.st_atime, st.st_mtime + 10))

    second = allocation.compute_allocation()
    assert second["by_asset_class"] == {"Fixed Income": 100.0}


def test_empty_portfolio(portfolio_dir, monkeypatch):
    _set_holdings(monkeypatch, [])
    assert allocation.compute_allocation()["error"] == "No portfolio holdings found"
