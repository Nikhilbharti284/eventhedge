# EventHedge v2.0 — Phoenix / Solflare Perps × Prediction Market Shield

**EventHedge** helps leveraged **Phoenix Trade & Solflare Perps** traders decide *when a prediction-market binary hedge actually beats adding isolated margin* — and *when it does not* — using live Phoenix Trade L2 orderbooks, real OTM Polymarket/Kalshi strike ladders, and a 4-outcome basis-risk payoff matrix.

- **Live Zero-Key Terminal:** https://nikhilbharti284.github.io/eventhedge/
- **Hackathon:** Solana Foundation *Perps & Prediction Markets* Hackathon (Dec 1–8, 2026)

## What Makes v2.0 Useful to Real Solana Traders
1. **Economic Sanity Gate (`HEDGE_VIABLE` vs `ADD_MARGIN_CHEAPER` vs `NO_ELIGIBLE_CONTRACT`):** Never prices synthetic interpolated contracts or fake priors. On live Mainnet data, `BTC-PERP` 10x long matches a `4.00%` OTM Kalshi downside strike (`$20.84` spend to protect `$500` → `HEDGE_VIABLE`), while `SOL-PERP` 10x long flags `ADD_MARGIN_CHEAPER` because depositing that cash into Phoenix isolated margin drops liquidation to `$52.45` with `$0` upside drag.
2. **4-Outcome Basis-Risk Payoff Matrix:** Explicitly models (1) Liquidated + Contract Pays, (2) Liquidated + Contract Misses (oracle/settlement basis risk), (3) No Liquidation +10% Rally (premium drag), and (4) Add Equivalent Margin to Phoenix Alternative.
3. **Live Solflare / Phoenix Wallet Integration:** 1-click Solflare/Phantom connect + live browser queries to `GET https://perp-api.phoenix.trade/v1/users/{pubkey}/positions?traderPdaIndex=0` (`data.data`), plus live browser refresh of Phoenix mark/funding/orderbooks.
4. **Cent-to-Cent Python ↔ JS Parity:** Verified automatically via Playwright against `docs/snapshot.json` (`0.00` drift across SOL, BTC, and ETH).

## Quickstart
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src pytest -v
PYTHONPATH=src python3 -m eventhedge.collector
```

## Screenshots
### Live Perps × Prediction Matrix
![Live Perps x Prediction Matrix](docs/screenshots/01-risk-matrix.png)

### Interactive 4-Outcome Basis-Risk Hedge Builder
![Interactive 4-Outcome Basis-Risk Hedge Builder](docs/screenshots/02-hedge-builder.png)
