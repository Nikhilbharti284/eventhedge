import json, os, re, sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
import httpx

from eventhedge.engine import evaluate_perp_hedge

PHOENIX_API = "https://perp-api.phoenix.trade"
POLY_API = "https://gamma-api.polymarket.com"
KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
SOLANA_RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")

POLY_SLUGS = {
    "SOL": "what-price-will-solana-hit-before-2027",
    "BTC": "what-price-will-bitcoin-hit-before-2027",
    "ETH": "what-price-will-ethereum-hit-before-2027",
}
KALSHI_SERIES = {"SOL": "KXSOLE", "BTC": "KXBTCD", "ETH": "KXETH"}


def _days_until(iso_str: str, now_dt: datetime) -> int:
    if not iso_str:
        return 30
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return max(1, int((dt - now_dt).total_seconds() // 86400) + 1)
    except Exception:
        return 30


def filter_otm_kalshi_markets(
    raw_markets: List[Dict[str, Any]], symbol: str, series: str, mark_price: float, now_dt: datetime
) -> List[Dict[str, Any]]:
    """Parse Kalshi markets strictly enforcing OTM direction invariants relative to mark_price."""
    out = []
    for m in raw_markets:
        sub = m.get("yes_sub_title") or ""
        num_m = re.search(r"\$([\d,]+(?:\.\d+)?)", sub)
        if not num_m:
            continue
        strike = float(num_m.group(1).replace(",", ""))
        yes_bid = float(m.get("yes_bid_dollars") or 0)
        yes_ask = float(m.get("yes_ask_dollars") or 0)
        no_ask = float(m.get("no_ask_dollars") or (round(1.0 - yes_bid, 4) if yes_bid > 0 else 0))
        is_below_contract = "below" in sub.lower()
        if strike < mark_price:
            # Downside OTM: buy YES if "below" contract, else buy NO at no_ask (1 - yes_bid)
            prob = yes_ask if is_below_contract else no_ask
            side_lbl = f"YES: {sub}" if is_below_contract else f"NO on '{sub}'"
            direction = "down"
        elif strike > mark_price:
            # Upside OTM: buy NO if "below" contract, else buy YES at yes_ask
            prob = no_ask if is_below_contract else yes_ask
            side_lbl = f"NO on '{sub}'" if is_below_contract else f"YES: {sub}"
            direction = "up"
        else:
            continue

        if prob < 0.02 or prob > 0.98:
            continue

        close_iso = m.get("close_time") or ""
        out.append({
            "venue": "Kalshi Public v2 (Indicative Ask)",
            "ticker": m.get("ticker"),
            "title": f"{symbol} {side_lbl} ({close_iso[:10]})",
            "strike": strike,
            "direction": direction,
            "yes_prob": round(prob, 4),
            "volume_usd": round(float(m.get("volume_fp") or 0), 2),
            "days_to_expiry": _days_until(close_iso, now_dt),
            "settlement_rule": "Kalshi CF Benchmarks expiry threshold (not continuous touch)",
            "url": f"https://kalshi.com/markets/{series.lower()}",
        })
    out.sort(key=lambda x: abs(x["strike"] - mark_price))
    return out[:8]


def parse_poly_strikes(client: httpx.Client, symbol: str, mark_price: float, now_dt: datetime) -> List[Dict[str, Any]]:
    slug = POLY_SLUGS[symbol]
    r = client.get(f"{POLY_API}/events", params={"slug": slug}).json()
    if not r:
        return []
    out = []
    for m in r[0].get("markets", []):
        title = m.get("groupItemTitle") or m.get("question") or ""
        probs_raw = m.get("outcomePrices")
        if not probs_raw:
            continue
        probs = json.loads(probs_raw) if isinstance(probs_raw, str) else probs_raw
        if not probs:
            continue
        best_ask = float(m.get("bestAsk") or 0)
        yes_p = best_ask if 0.02 <= best_ask <= 0.98 else float(probs[0])
        if yes_p < 0.02 or yes_p > 0.98:
            continue
        num_match = re.search(r"([\d,]+(?:\.\d+)?)", title)
        if not num_match:
            continue
        strike = float(num_match.group(1).replace(",", ""))
        direction = "down" if ("↓" in title or "below" in title.lower() or "dip" in title.lower()) else "up"
        # Strict OTM guard
        if direction == "down" and strike >= mark_price:
            continue
        if direction == "up" and strike <= mark_price:
            continue
        end_iso = m.get("endDate") or r[0].get("endDate") or "2026-12-31T23:59:59Z"
        out.append({
            "venue": "Polymarket",
            "ticker": m.get("slug") or slug,
            "title": f"{symbol} {title} (by {end_iso[:10]})",
            "strike": strike,
            "direction": direction,
            "yes_prob": round(yes_p, 4),
            "volume_usd": round(float(m.get("volumeNum") or 0), 2),
            "days_to_expiry": _days_until(end_iso, now_dt),
            "settlement_rule": "Binance 1m candle touch (basis risk vs Phoenix mark)",
            "url": f"https://polymarket.com/event/{slug}",
        })
    out.sort(key=lambda x: x["strike"])
    return out


def verify_solana_account(client: httpx.Client, pubkey: str) -> Dict[str, Any]:
    acc_res = client.post(SOLANA_RPC, json={
        "jsonrpc": "2.0", "id": 1, "method": "getAccountInfo",
        "params": [pubkey, {"encoding": "base64"}]
    }).json()
    res = acc_res.get("result") or {}
    val = res.get("value")
    ctx_slot = (res.get("context") or {}).get("slot")
    owner = val.get("owner") if val else None
    return {
        "context_slot": ctx_slot,
        "exists_onchain": val is not None,
        "owner": owner,
        "lamports": val.get("lamports") if val else 0,
    }


def collect_snapshot() -> Dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    markets_out = []
    rpc_slot = None

    with httpx.Client(timeout=20, headers={"User-Agent": "EventHedge/2.0"}) as client:
        for sym in ("SOL", "BTC", "ETH"):
            mkt = client.get(f"{PHOENIX_API}/v1/view/exchange/market/{sym}").json()
            stats = client.get(f"{PHOENIX_API}/v1/market/{sym}/stats/latest").json()
            book = client.get(f"{PHOENIX_API}/v1/view/orderbook/{sym}").json()

            mark = float(stats["mark_price"])
            oracle = float(stats["oracle_price"])
            funding_hr = float(stats.get("current_funding_rate") or 0) / 100.0
            taker_fee = float(mkt.get("takerFee") or 0.00035)
            tiers = mkt.get("leverageTiers") or []
            max_lev = float(tiers[0].get("maxLeverage", 25.0)) if tiers and isinstance(tiers[0], dict) else 25.0
            mmr = round(1.0 / (2.0 * max_lev), 4)
            market_pk = mkt.get("marketPubkey") or ""

            rpc_info = verify_solana_account(client, market_pk) if market_pk else {"context_slot": None, "exists_onchain": False, "owner": None}
            rpc_slot = rpc_info.get("context_slot") or rpc_slot

            poly_strikes = parse_poly_strikes(client, sym, mark, now_dt)
            kalshi_raw = client.get(f"{KALSHI_API}/markets", params={"status": "open", "limit": 50, "series_ticker": KALSHI_SERIES[sym]}).json().get("markets", [])
            kalshi_strikes = filter_otm_kalshi_markets(kalshi_raw, sym, KALSHI_SERIES[sym], mark, now_dt)
            all_strikes = poly_strikes + kalshi_strikes

            # Baseline: 10x LONG $1,000 collateral; exit book for LONG liquidation is BIDS
            default_eval = evaluate_perp_hedge(
                symbol=sym,
                side="LONG",
                collateral_usd=1000.0,
                leverage=10.0,
                mark_price=mark,
                hourly_funding_rate=funding_hr,
                taker_fee_rate=taker_fee,
                maintenance_margin_rate=mmr,
                max_leverage=max_lev,
                hold_hours=72,
                hedge_coverage_pct=50.0,
                exit_book_levels=book.get("bids", [])[:15],
                prediction_strikes=all_strikes,
            )

            markets_out.append({
                "symbol": sym,
                "market_pubkey": market_pk,
                "onchain_verified": rpc_info["exists_onchain"] and bool(rpc_info.get("owner")),
                "onchain_owner": rpc_info.get("owner"),
                "rpc_context_slot": rpc_info.get("context_slot"),
                "orderbook_slot": book.get("slot"),
                "mark_price": mark,
                "oracle_price": oracle,
                "open_interest_usd": round(float(stats.get("open_interest") or 0) * mark, 2),
                "day_volume_usd": float(stats.get("day_volume_usd") or 0),
                "hourly_funding_rate": funding_hr,
                "taker_fee": taker_fee,
                "max_leverage": max_lev,
                "maintenance_margin_rate": mmr,
                "bids_top15": book.get("bids", [])[:15],
                "asks_top15": book.get("asks", [])[:15],
                "prediction_strikes": all_strikes,
                "default_engine_result": default_eval,
            })

    snap = {
        "project": "EventHedge",
        "version": "2.0.0",
        "captured_at_iso": now_iso,
        "rpc_slot": rpc_slot,
        "markets": markets_out,
    }
    Path("docs").mkdir(exist_ok=True)
    Path("docs/snapshot.json").write_text(json.dumps(snap, indent=2))
    return snap


if __name__ == "__main__":
    s = collect_snapshot()
    print(f"Captured RPC context slot {s['rpc_slot']} at {s['captured_at_iso']}")
    for m in s["markets"]:
        r = m["default_engine_result"]
        print(f"  {m['symbol']}-PERP | maxLev={int(m['max_leverage'])}x | mark=${m['mark_price']} | Liq=${r['liquidation_price']} | P={r['contract_price_prob_pct']}% | Spend=${r['hedge_spend_usd']} | AltLiq=${r['add_margin_alt_liq_price']} | {r['recommendation']}")
