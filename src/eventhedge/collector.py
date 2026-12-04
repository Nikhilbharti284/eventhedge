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


def parse_poly_strikes(client: httpx.Client, symbol: str) -> List[Dict[str, Any]]:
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
        yes_p = float(probs[0])
        if yes_p <= 0.005 or yes_p >= 0.995:
            continue
        num_match = re.search(r"([\d,]+(?:\.\d+)?)", title)
        if not num_match:
            continue
        strike = float(num_match.group(1).replace(",", ""))
        direction = "down" if ("↓" in title or "below" in title.lower() or "dip" in title.lower()) else "up"
        out.append({
            "venue": "Polymarket",
            "ticker": m.get("slug") or slug,
            "title": f"{symbol} {title} (2026)",
            "strike": strike,
            "direction": direction,
            "yes_prob": round(yes_p, 4),
            "volume_usd": round(float(m.get("volumeNum") or 0), 2),
            "url": f"https://polymarket.com/event/{slug}",
        })
    out.sort(key=lambda x: x["strike"])
    return out


def fetch_kalshi_nearest(client: httpx.Client, symbol: str, mark_price: float) -> List[Dict[str, Any]]:
    series = KALSHI_SERIES[symbol]
    try:
        ms = client.get(f"{KALSHI_API}/markets", params={"status": "open", "limit": 40, "series_ticker": series}).json().get("markets", [])
    except Exception:
        return []
    out = []
    for m in ms:
        sub = m.get("yes_sub_title") or ""
        num_m = re.search(r"\$([\d,]+(?:\.\d+)?)", sub)
        if not num_m:
            continue
        strike = float(num_m.group(1).replace(",", ""))
        bid = float(m.get("yes_bid_dollars") or 0)
        ask = float(m.get("yes_ask_dollars") or 0)
        last = float(m.get("last_price_dollars") or 0)
        prob = round((bid + ask) / 2, 4) if (bid > 0 and ask > 0) else (last if last > 0 else ask)
        if prob <= 0.01 or prob >= 0.99:
            continue
        direction = "down" if "below" in sub.lower() else "up"
        out.append({
            "venue": "Kalshi (DFlow Solana)",
            "ticker": m.get("ticker"),
            "title": f"{m.get('title')} ({sub})",
            "strike": strike,
            "direction": direction,
            "yes_prob": round(prob, 4),
            "volume_usd": round(float(m.get("volume_fp") or 0), 2),
            "url": f"https://kalshi.com/markets/{series.lower()}",
        })
    out.sort(key=lambda x: abs(x["strike"] - mark_price))
    return out[:6]


def verify_solana_account(client: httpx.Client, pubkey: str) -> Dict[str, Any]:
    slot_res = client.post(SOLANA_RPC, json={"jsonrpc": "2.0", "id": 1, "method": "getSlot"}).json()
    acc_res = client.post(SOLANA_RPC, json={
        "jsonrpc": "2.0", "id": 2, "method": "getAccountInfo",
        "params": [pubkey, {"encoding": "base64"}]
    }).json()
    val = (acc_res.get("result") or {}).get("value")
    return {
        "slot": slot_res.get("result"),
        "exists_onchain": val is not None,
        "owner": val.get("owner") if val else None,
        "lamports": val.get("lamports") if val else 0,
    }


def collect_snapshot() -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    markets_out = []
    rpc_slot = None

    with httpx.Client(timeout=20, headers={"User-Agent": "EventHedge/1.0"}) as client:
        for sym, default_lev in [("SOL", 10), ("BTC", 10), ("ETH", 10)]:
            mkt = client.get(f"{PHOENIX_API}/v1/view/exchange/market/{sym}").json()
            stats = client.get(f"{PHOENIX_API}/v1/market/{sym}/stats/latest").json()
            book = client.get(f"{PHOENIX_API}/v1/view/orderbook/{sym}").json()

            mark = float(stats["mark_price"])
            oracle = float(stats["oracle_price"])
            funding_hr = float(stats.get("current_funding_rate") or 0) / 100.0
            taker_fee = float(mkt.get("takerFee") or 0.00085)
            tiers = mkt.get("leverageTiers") or []
            max_lev = float(tiers[0].get("maxLeverage", 20.0)) if tiers and isinstance(tiers[0], dict) else 20.0
            mmr = round(1.0 / (2.0 * max_lev), 4)
            market_pk = mkt.get("marketPubkey") or ""

            rpc_info = verify_solana_account(client, market_pk) if market_pk else {"slot": None, "exists_onchain": False}
            rpc_slot = rpc_info.get("slot") or rpc_slot

            poly_strikes = parse_poly_strikes(client, sym)
            kalshi_strikes = fetch_kalshi_nearest(client, sym, mark)
            all_strikes = poly_strikes + kalshi_strikes

            # Precompute default 10x LONG $1,000 collateral scenario with Python Decimal engine
            default_eval = evaluate_perp_hedge(
                symbol=sym,
                side="LONG",
                collateral_usd=1000.0,
                leverage=float(default_lev),
                mark_price=mark,
                hourly_funding_rate=funding_hr,
                taker_fee_rate=taker_fee,
                maintenance_margin_rate=mmr,
                hold_hours=72,
                hedge_coverage_pct=50.0,
                orderbook_levels=book.get("asks", [])[:15],
                prediction_strikes=all_strikes,
            )

            markets_out.append({
                "symbol": sym,
                "market_pubkey": market_pk,
                "onchain_verified": rpc_info["exists_onchain"],
                "onchain_owner": rpc_info.get("owner"),
                "orderbook_slot": book.get("slot"),
                "mark_price": mark,
                "oracle_price": oracle,
                "prev_day_mark_price": float(stats.get("prev_day_mark_price") or mark),
                "open_interest_base": float(stats.get("open_interest") or 0),
                "open_interest_usd": round(float(stats.get("open_interest") or 0) * mark, 2),
                "day_volume_usd": float(stats.get("day_volume_usd") or 0),
                "hourly_funding_rate": funding_hr,
                "taker_fee": taker_fee,
                "maintenance_margin_rate": mmr,
                "bids_top15": book.get("bids", [])[:15],
                "asks_top15": book.get("asks", [])[:15],
                "prediction_strikes": all_strikes,
                "default_engine_result": default_eval,
            })

    snap = {
        "project": "EventHedge",
        "version": "1.0.0",
        "captured_at_iso": now_iso,
        "rpc_slot": rpc_slot,
        "markets": markets_out,
    }

    Path("docs").mkdir(exist_ok=True)
    Path("docs/snapshot.json").write_text(json.dumps(snap, indent=2))

    Path("data").mkdir(exist_ok=True)
    conn = sqlite3.connect("data/eventhedge.db")
    conn.execute("CREATE TABLE IF NOT EXISTS snapshots (captured_at TEXT, rpc_slot INTEGER, payload TEXT)")
    conn.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_iso, rpc_slot or 0, json.dumps(snap)))
    conn.commit()
    conn.close()
    return snap


if __name__ == "__main__":
    s = collect_snapshot()
    print(f"Captured RPC slot {s['rpc_slot']} at {s['captured_at_iso']}")
    for m in s["markets"]:
        r = m["default_engine_result"]
        print(f"  {m['symbol']}-PERP | mark=${m['mark_price']} | onchain={m['onchain_verified']} | strikes={len(m['prediction_strikes'])} | 10x Long Liq=${r['liquidation_price']} | P(liq)={r['implied_liq_prob_pct']}% | Hedge=${r['hedge_spend_usd']} | {r['risk_regime']}")
