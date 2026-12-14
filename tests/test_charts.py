"""Tests for terminalq.charts — pure text renderers."""

import pytest

from terminalq import charts


def test_sparkline_scales_min_to_max():
    line = charts.sparkline([1, 2, 3, 4, 5, 6, 7, 8])
    assert line[0] == "▁" and line[-1] == "█"
    assert len(line) == 8


@pytest.mark.parametrize(
    "data, expected",
    [([], "(no data)"), ([3.14159], "3.14"), ([5, 5, 5], "▅▅▅")],
)
def test_sparkline_edge_cases(data, expected):
    assert charts.sparkline(data) == expected


def test_sparkline_label():
    assert charts.sparkline([1, 2], label="SPY").startswith("SPY  ")


def test_downsample_keeps_endpoints_and_length():
    data = list(range(250))
    out = charts._downsample(data, 60)
    assert len(out) == 60
    assert out[0] == 0 and out[-1] == 249


def test_downsample_short_input_unchanged():
    assert charts._downsample([1, 2, 3], 60) == [1, 2, 3]


def test_line_chart_last_label_is_last_date():
    """Regression: labels were downsampled differently from data, so a 1-year
    chart's x-axis ended ~13 trading days early."""
    data = [100 + i * 0.1 for i in range(250)]
    labels = [f"D{i:03d}" for i in range(250)]
    out = charts.line_chart(data, labels=labels, title="T")
    axis = out.splitlines()[-1]
    assert axis.rstrip().endswith("D249")
    assert "D000" in axis


def test_line_chart_empty():
    assert charts.line_chart([], title="T") == "T\n(no data)"


def test_candlestick_renders_or_falls_back():
    bars = [
        {"date": f"2026-01-{d:02d}", "open": 100 + d, "high": 102 + d, "low": 99 + d, "close": 101 + d}
        for d in range(1, 21)
    ]
    out = charts.candlestick_chart(bars, title="AAPL")
    assert out and "\x1b[" not in out  # no ANSI codes leak into the MCP response


def test_candlestick_empty():
    assert charts.candlestick_chart([]) == "(no data)"


def test_bar_chart_scales_and_signs():
    out = charts.bar_chart(["A", "B"], [10.0, -5.0], width=10)
    a, b = out.splitlines()
    assert a.count("█") == 10
    assert b.count("█") == 5 and " -" in b


def test_bar_chart_all_zero_does_not_divide_by_zero():
    assert "0.00" in charts.bar_chart(["A"], [0.0])


def test_comparison_chart_normalizes_to_percent():
    out = charts.comparison_chart({"SPY": [100, 110], "QQQ": [200, 180]})
    assert "SPY (+10.0%)" in out
    assert "QQQ (-10.0%)" in out


def test_comparison_chart_zero_base_is_safe():
    out = charts.comparison_chart({"BAD": [0, 5], "OK": [1, 2]})
    assert "OK (+100.0%)" in out


def test_comparison_chart_end_label_matches_last_point():
    labels = [f"D{i:03d}" for i in range(250)]
    out = charts.comparison_chart({"A": list(range(1, 251))}, labels=labels)
    assert out.splitlines()[-1].rstrip().endswith("D249")


def test_yield_curve_normal_and_inverted():
    normal = charts.yield_curve_chart(["3M", "2Y", "10Y"], [4.0, 4.2, 4.6])
    assert "INVERTED" not in normal and "+0.60%" in normal
    inverted = charts.yield_curve_chart(["3M", "2Y", "10Y"], [5.0, 4.5, 4.2])
    assert "*** INVERTED ***" in inverted and "-0.80%" in inverted


def test_yield_curve_mid_curve_inversion():
    out = charts.yield_curve_chart(["3M", "2Y", "5Y", "10Y"], [4.0, 4.8, 3.9, 4.3])
    assert "Mid-curve inversion detected: peak at 2Y" in out


def test_allocation_pie_percentages_and_total():
    out = charts.allocation_pie({"Stocks": 7500.0, "Bonds": 2500.0}, title="Alloc")
    assert "75.0%" in out and "25.0%" in out
    assert "$   10,000.00" in out
    assert out.index("Stocks") < out.index("Bonds")  # sorted descending


@pytest.mark.parametrize("cats, msg", [({}, "(no data)"), ({"A": 0.0}, "total is $0")])
def test_allocation_pie_empty(cats, msg):
    assert msg in charts.allocation_pie(cats)


def test_heatmap_sorted_best_to_worst():
    out = charts.heatmap({"Tech": 2.5, "Energy": -1.2, "Utilities": 0.0}, title="Sectors")
    lines = out.splitlines()[2:]
    assert "Tech" in lines[0] and "Utilities" in lines[1] and "Energy" in lines[2]
    assert "+2.50%" in lines[0] and "-1.20%" in lines[2]


def test_heatmap_empty():
    assert charts.heatmap({}) == "(no data)"
