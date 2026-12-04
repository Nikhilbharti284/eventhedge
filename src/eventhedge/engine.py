from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from typing import Any, Dict, List, Optional

D = lambda x: Decimal(str(x))
Q2 = lambda x: x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
Q4 = lambda x: x.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
QDOWN2 = lambda x: x.quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def estimate_orderbook_impact_bps(
    levels: List[List[float]], notional_usd: Decimal, mark_price: Decimal
) -> Decimal:
    """Walk Phoenix L2 bids/asks to compute VWAP execution slippage in bps."""
    if not levels or notional_usd <= 0 or mark_price <= 0:
        return D(0)
    rem_usd = notional_usd
    total_qty = D(0)
    total_cost = D(0)
    for px_raw, qty_raw in levels:
        px, qty = D(px_raw), D(qty_raw)
        if px <= 0 or qty <= 0:
            continue
        lvl_usd = px * qty
        take_usd = min(rem_usd, lvl_usd)
        take_qty = take_usd / px
        total_qty += take_qty
        total_cost += take_usd
        rem_usd -= take_usd
        if rem_usd <= 0:
            break
    if total_qty <= 0:
        return D(0)
    vwap = total_cost / total_qty
    impact = abs(vwap - mark_price) / mark_price * D(10000)
    if rem_usd > 0:
        impact += (rem_usd / notional_usd) * D(250)
    return Q2(impact)


def interpolate_touch_probability(
    strikes: List[Dict[str, Any]], target_price: Decimal, direction: str
) -> Dict[str, Any]:
    """
    Estimate risk-neutral probability of touching target_price from live prediction strikes.
    direction: 'down' (for long liquidation) or 'up' (for short liquidation).
    """
    pts = [
        (D(s["strike"]), D(s["yes_prob"]), s)
        for s in strikes
        if s.get("direction") == direction
        and s.get("strike") is not None
        and D("0.005") <= D(s["yes_prob"]) <= D("0.995")
    ]
    if not pts:
        return {"prob": D("0.15"), "source_strike": None, "method": "fallback_prior"}

    pts.sort(key=lambda x: x[0])
    # Exact or bracketing interpolation
    for i, (k, p, raw) in enumerate(pts):
        if k == target_price:
            return {"prob": Q4(p), "source_strike": raw, "method": "exact_strike"}
        if i > 0 and pts[i - 1][0] < target_price < k:
            k0, p0, raw0 = pts[i - 1]
            w = (target_price - k0) / (k - k0)
            interp = p0 + w * (p - p0)
            nearest = raw if abs(k - target_price) < abs(k0 - target_price) else raw0
            return {"prob": Q4(interp), "source_strike": nearest, "method": "linear_bracket"}

    # Clamped nearest active strike
    nearest_tuple = min(pts, key=lambda x: abs(x[0] - target_price))
    return {"prob": Q4(nearest_tuple[1]), "source_strike": nearest_tuple[2], "method": "nearest_active_strike"}


def evaluate_perp_hedge(
    symbol: str,
    side: str,
    collateral_usd: float,
    leverage: float,
    mark_price: float,
    hourly_funding_rate: float,
    taker_fee_rate: float = 0.00085,
    maintenance_margin_rate: float = 0.025,
    hold_hours: int = 72,
    hedge_coverage_pct: float = 50.0,
    orderbook_levels: Optional[List[List[float]]] = None,
    prediction_strikes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Deterministic Phoenix/Solflare Isolated Perp Liquidation & Binary Hedge Engine."""
    side_u = side.upper()
    if side_u not in ("LONG", "SHORT"):
        raise ValueError("side must be LONG or SHORT")

    col = D(collateral_usd)
    lev = D(leverage)
    mark = D(mark_price)
    fund_hr = D(hourly_funding_rate)
    fee_r = D(taker_fee_rate)
    mmr = D(maintenance_margin_rate)
    hrs = D(max(0, int(hold_hours)))
    cov = max(D(0), min(D(100), D(hedge_coverage_pct))) / D(100)

    if col <= 0 or lev < 1 or lev > 50 or mark <= 0:
        raise ValueError("Invalid collateral, leverage (1-50x), or mark price")

    notional = col * lev
    entry_fee = notional * fee_r
    # Positive funding: longs pay shorts; negative funding: shorts pay longs
    funding_cost = notional * fund_hr * hrs * (D(1) if side_u == "LONG" else D(-1))
    effective_collateral = col - entry_fee - funding_cost

    # Isolated liquidation distance: Equity drops to Maintenance Margin = notional * mmr
    maint_margin = notional * mmr
    buffer_usd = effective_collateral - maint_margin
    if buffer_usd <= 0:
        liq_distance_pct = D(0)
        liq_price = mark
    else:
        liq_distance_pct = (buffer_usd / notional) * D(100)
        if side_u == "LONG":
            liq_price = max(D("0.01"), mark * (D(1) - buffer_usd / notional))
        else:
            liq_price = mark * (D(1) + buffer_usd / notional)

    impact_bps = estimate_orderbook_impact_bps(orderbook_levels or [], notional, mark)
    direction = "down" if side_u == "LONG" else "up"
    prob_info = interpolate_touch_probability(prediction_strikes or [], liq_price, direction)
    p_liq = prob_info["prob"]  # 0..1

    # Binary contract costs p_liq per $1 payout (net profit on hit = 1 - p_liq per contract)
    # To recover cov * col net at liquidation: contracts * (1 - p_liq) = cov * col
    target_recovery = col * cov
    if p_liq >= D("0.95") or cov == 0:
        hedge_contracts = D(0)
        hedge_spend_usd = D(0)
    else:
        hedge_contracts = target_recovery / (D(1) - p_liq)
        hedge_spend_usd = hedge_contracts * p_liq

    hedge_cost_pct_col = (hedge_spend_usd / col) * D(100) if col > 0 else D(0)
    # Waterfall at liquidation event:
    unhedged_liq_pnl = -col
    hedge_gross_payout = hedge_contracts
    net_hedged_liq_pnl = unhedged_liq_pnl - hedge_spend_usd + hedge_gross_payout
    funding_apr_pct = fund_hr * D(24 * 365 * 100)

    # Dislocation / Risk classification
    if p_liq >= D("0.35") and side_u == "LONG" and fund_hr > 0:
        regime = "CROWDED_LONG_DOWNSIDE_ALERT"
    elif p_liq >= D("0.35") and side_u == "SHORT" and fund_hr < 0:
        regime = "CROWDED_SHORT_UPSIDE_ALERT"
    elif p_liq >= D("0.25") or liq_distance_pct <= D(8):
        regime = "ELEVATED_LIQ_RISK"
    else:
        regime = "BALANCED_RISK"

    return {
        "symbol": symbol.upper(),
        "side": side_u,
        "collateral_usd": str(Q2(col)),
        "leverage": str(Q2(lev)),
        "notional_usd": str(Q2(notional)),
        "mark_price": str(Q2(mark)),
        "liquidation_price": str(Q2(liq_price)),
        "liq_distance_pct": str(Q2(liq_distance_pct)),
        "entry_fee_usd": str(Q2(entry_fee)),
        "projected_funding_usd": str(Q2(funding_cost)),
        "funding_apr_pct": str(Q2(funding_apr_pct)),
        "orderbook_impact_bps": str(impact_bps),
        "implied_liq_prob_pct": str(Q2(p_liq * D(100))),
        "prob_method": prob_info["method"],
        "matched_prediction_contract": prob_info["source_strike"],
        "hedge_coverage_pct": str(Q2(cov * D(100))),
        "hedge_spend_usd": str(QDOWN2(hedge_spend_usd)),
        "hedge_payout_if_liq_usd": str(Q2(hedge_gross_payout)),
        "hedge_cost_pct_collateral": str(Q2(hedge_cost_pct_col)),
        "unhedged_liq_pnl_usd": str(Q2(unhedged_liq_pnl)),
        "net_hedged_liq_pnl_usd": str(Q2(net_hedged_liq_pnl)),
        "risk_regime": regime,
    }
