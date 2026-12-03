# Calendar Spread Calculator

Read-only Streamlit dashboard for Delta Exchange India. Browse live option chains, select call or put calendar pairs, and compare combined payoff, breakevens, and estimated max profit and loss. Each pair adds two legs. The combined payoff is available from four legs and excludes fees.

The calculator saves your selected market, expiries, strikes, and quantities locally in `.calendar-strategy.json` and restores them after a refresh or restart.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m streamlit run calendar_dashboard.py --server.address 127.0.0.1
```

The option chain and payoff use public market data. To view open positions, copy `.env.example` to `.env` and enter your Delta India API key and secret locally. Use a key with read access and whitelist the public IP of the machine running the dashboard. Git ignores `.env`. The dashboard displays mark P&L and estimated exit P&L and has no order controls.
