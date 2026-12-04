# EventHedge — Solana Perps × Prediction Market Liquidation Shield

**EventHedge** connects live **Phoenix Trade perpetual futures** (the Solana on-chain orderbook powering **Solflare Perps**) with live **Polymarket & Kalshi price-threshold prediction markets** so leveraged Solana traders can measure market-implied liquidation probability and size an exact binary hedge before an event wipes out their margin.

- **Live Zero-Key Terminal:** https://nikhilbharti284.github.io/eventhedge/
- **Hackathon:** Solana Foundation *Perps & Prediction Markets* Hackathon (Dec 1–8, 2026)

## Why This Matters for Solana Traders
When a trader opens a 10x isolated long on `SOL-PERP` via Solflare / Phoenix Trade, the trade form shows a static liquidation price — not the live probability that price gets hit during an upcoming macro or volatility window. Meanwhile, active prediction markets price the exact risk-neutral touch probability for that strike. **EventHedge** bridges both venues in one deterministic `Decimal` risk engine:

1. **Live Cross-Market Risk Matrix:** Pulls live Phoenix Trade `SOL`, `BTC`, and `ETH` mark/oracle prices, hourly & annualized funding, L2 orderbook bids/asks, and on-chain `marketPubkey` verification via Solana Mainnet RPC (`getSlot` + `getAccountInfo`), then maps each market's 10x liquidation price onto live prediction-market strike ladders.
2. **Interactive Solflare / Phoenix Hedge Builder (1-to-1 Python Engine Parity):** Computes isolated liquidation price (including Phoenix taker fee + projected hourly funding drag), L2 orderbook sweep slippage (bps), interpolated liquidation probability, optimal binary hedge spend (`ROUND_DOWN`), and an **Unhedged vs. Hedged Payoff Waterfall**.
3. **Live Phoenix Wallet Position Inspector:** Queries `GET https://perp-api.phoenix.trade/v1/users/{pubkey}/positions` directly from the browser for any Solana wallet address (zero API key, zero signing).

## Quickstart
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src pytest -v
PYTHONPATH=src python3 -m eventhedge.collector
```

## Screenshots
### Live Perps × Prediction Matrix
![Live Perps x Prediction Risk Matrix](docs/screenshots/01-risk-matrix.png)

### Interactive Hedge Builder & Payoff Waterfall
![Interactive Hedge Builder & Payoff Waterfall](docs/screenshots/02-hedge-builder.png)

## Live Data Sources & Architecture
- **Phoenix Trade Public REST API:** `/v1/view/exchange/market/{sym}`, `/v1/market/{sym}/stats/latest`, `/v1/view/orderbook/{sym}`, `/v1/users/{pubkey}/positions`
- **Prediction Markets:** Polymarket Gamma API (2026 SOL/BTC/ETH price-hit strike ladders) & Kalshi Public v2 API (`KXSOLE`, `KXBTCD`, `KXETH`)
- **Solana Mainnet RPC:** On-chain `marketPubkey` verification + Solscan links
- **Testing:** 10/10 deterministic `Decimal` unit & boundary tests in `tests/test_engine.py`
