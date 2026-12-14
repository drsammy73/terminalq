---
name: tq-risk
description: Compute portfolio risk metrics (Sharpe, Sortino, drawdown, VaR, beta)
arguments:
  - name: period
    description: "Analysis period: 6mo, 1y, 2y (default 1y)"
    required: false
---

Use `terminalq_get_risk_metrics` with the specified period (default "1y").

Present the risk report showing:

- **Return**: Total and annualized return over the window (`start_date` to `end_date`)
- **Volatility**: Annualized standard deviation of daily returns
- **Sharpe Ratio**: Excess return per unit of volatility (>1 good, >2 excellent)
- **Sortino Ratio**: Excess return per unit of downside deviation
- **Max Drawdown**: Worst peak-to-trough decline
- **VaR (95%)**: One-day loss not exceeded on 19 of 20 days (`var_95`, a negative return)
- **CVaR (95%)**: Average loss on the worst 5% of days (`cvar_95`)
- **Beta vs SPY**: Market sensitivity (1.0 = market, <1 defensive, >1 aggressive)
- **Risk-free rate**: The rate used and its source (`risk_free_source`)

State data quality: if `missing_symbols` is non-empty or `weight_analyzed_pct` is below 100,
say which holdings were left out and what share of the portfolio was analyzed.

End with a 2-3 sentence risk assessment of the portfolio.
