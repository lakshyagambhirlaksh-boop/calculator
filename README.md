# Calendar Spread Calculator

Read-only Streamlit dashboard for Delta Exchange India. Browse live option chains, select call or put calendar pairs, and compare payoff, breakevens, and estimated max profit and loss. Each pair adds two legs. The payoff combines all selected pairs and excludes fees.

The calculator saves your selected market, expiries, strikes, and quantities locally in `.calendar-strategy.json` and restores them after a refresh or restart.

Set `CALCULATOR_PUBLIC=1` for a public deployment. Public mode skips Delta account access and keeps strategy selections in each browser session.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m streamlit run calendar_dashboard.py --server.address 127.0.0.1
```

The option chain and payoff use public market data. The left sidebar shows market and account connection status and the public IPv4 of the machine running the dashboard. To load the Open option positions table, copy `.env.example` to `.env` and enter your Delta India API key and secret locally. Use a key with read access and whitelist the IP shown in the sidebar. Git ignores `.env`. The table displays mark P&L and estimated exit P&L.
