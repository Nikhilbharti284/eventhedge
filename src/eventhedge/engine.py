from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

D = lambda x: Decimal(str(x))
Q2 = lambda x: x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
Q4 = lambda x: x.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def estimate_liquidation_book_impact(
    levels: List[List[float]], notional_usd: Decimal, mark_price: Decimal
) -> Dict[str, Any]:
    """Walk Phoenix L2 exit book (bids for LONG liq, asks for SHORT liq); report VWAP bps & fillable %."""
    if not levels or notional_usd <= 0 or mark_price <= 0:
        return {"impact_bps": D(0), "fillable_pct": D(0)}
    rem_usd = notional_usd
    total_qty = D(0)
    total_cost = D(0)
    for px_raw, qty_raw in levels:
        px, qty = D(px_raw), D(qty_raw)
        if px <= 0 or qty <= 0:
            continue
        lvl_usd = px * qty
        take_usd = min(rem_usd, lvl_usd)
        total_qty += take_usd / px
        total_cost += take_usd
        rem_usd -= take_usd
        if rem_usd <= 0:
            break
    if total_qty <= 0:
        return {"impact_bps": D(0), "fillable_pct": D(0)}
    vwap = total_cost / total_qty
    impact = abs(vwap - mark_price) / mark_price * D(10000)
    fillable = ((notional_usd - rem_usd) / notional_usd) * D(100)
    return {"impact_bps": Q2(impact), "fillable_pct": Q2(fillable)}


def select_eligible_contract(
    strikes: List[Dict[str, Any]],
    target_price: Decimal,
    mark_price: Decimal,
    direction: str,
    max_strike_gap_pct: Decimal = D(15),
) -> Optional[Dict[str, Any]]:
    """
    Pick the closest real, executable OTM prediction contract within max_strike_gap_pct of target_price.
    Never invents a synthetic interpolated contract or fake prior.
    """
    eligible = []
    for s in strikes:
        if s.get("direction") != direction or s.get("strike") is None:
            continue
        k = D(s["strike"])
        p = D(s["yes_prob"])
        # Strict OTM guard relative to mark_price
        if direction == "down" and k >= mark_price:
            continue
        if direction == "up" and k <= mark_price:
            continue
        if p < D("0.02") or p > D("0.98"):
            continue
        gap_pct = abs(k - target_price) / target_price * D(100) if target_price > 0 else D(999)
        if gap_pct <= max_strike_gap_pct:
            eligible.append((gap_pct, s))
    if not eligible:
        return None
    eligible.sort(key=lambda x: x[0])
    best = dict(eligible[0][1])
    best["strike_gap_pct"] = str(Q2(eligible[0][0]))
    return best


def evaluate_perp_hedge(
    symbol: str,
    side: str,
    collateral_usd: float,
    leverage: float,
    mark_price: float,
    hourly_funding_rate: float,
    taker_fee_rate: float = 0.00035,
    maintenance_margin_rate: float = 0.02,
    max_leverage: float = 25.0,
    hold_hours: int = 72,
    hedge_coverage_pct: float = 50.0,
    exit_book_levels: Optional[List[List[float]]] = None,
    prediction_strikes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Deterministic Phoenix/Solflare Isolated Perp Risk & Binary Hedge Evaluator (v2.0)."""
    side_u = side.upper()
    if side_u not in ("LONG", "SHORT"):
        raise ValueError("side must be LONG or SHORT")

    col = D(collateral_usd)
    lev = D(leverage)
    max_lev = D(max_leverage)
    mark = D(mark_price)
    fund_hr = D(hourly_funding_rate)
    fee_r = D(taker_fee_rate)
    mmr = D(maintenance_margin_rate)
    hrs = D(max(0, int(hold_hours)))
    cov = max(D(0), min(D(100), D(hedge_coverage_pct))) / D(100)

    if col <= 0 or lev < 1 or lev > max_lev or mark <= 0:
        raise ValueError(f"Invalid collateral, leverage (1-{max_lev}x), or mark price")

    notional = col * lev
    entry_fee = Q2(notional * fee_r)
    funding_cost = Q2(notional * fund_hr * hrs * (D(1) if side_u == "LONG" else D(-1)))
    effective_collateral = col - entry_fee - funding_cost
    maint_margin = notional * mmr
    buffer_usd = effective_collateral - maint_margin

    if buffer_usd <= 0:
        liq_distance_pct = D(0)
        liq_price = mark
    else:
        liq_distance_pct = (buffer_usd / notional) * D(100)
        liq_price = (
            max(D("0.01"), mark * (D(1) - buffer_usd / notional))
            if side_u == "LONG"
            else mark * (D(1) + buffer_usd / notional)
        )

    book_stats = estimate_liquidation_book_impact(exit_book_levels or [], notional, mark)
    direction = "down" if side_u == "LONG" else "up"
    contract = select_eligible_contract(prediction_strikes or [], liq_price, mark, direction)

    funding_apr_pct = Q2(fund_hr * D(24 * 365 * 100))
    hold_days = hrs / D(24)

    # Default suppressed state if no eligible contract
    if not contract:
        rally_pnl = Q2(notional * D("0.10") - entry_fee - funding_cost)
        return {
            "symbol": symbol.upper(),
            "side": side_u,
            "collateral_usd": str(Q2(col)),
            "leverage": str(Q2(lev)),
            "max_leverage": str(Q2(max_lev)),
            "notional_usd": str(Q2(notional)),
            "mark_price": str(Q2(mark)),
            "liquidation_price": str(Q2(liq_price)),
            "liq_distance_pct": str(Q2(liq_distance_pct)),
            "entry_fee_usd": str(entry_fee),
            "projected_funding_usd": str(funding_cost),
            "funding_apr_pct": str(funding_apr_pct),
            "exit_book_impact_bps": str(book_stats["impact_bps"]),
            "l2_fillable_pct": str(book_stats["fillable_pct"]),
            "contract_price_prob_pct": None,
            "horizon_mismatch_warn": False,
            "horizon_note": "No eligible OTM prediction contract within 15% of liquidation price.",
            "matched_prediction_contract": None,
            "hedge_status": "NO_ELIGIBLE_CONTRACT",
            "hedge_spend_usd": "0.00",
            "hedge_contracts": "0",
            "hedge_payout_if_pays_usd": "0.00",
            "hedge_cost_pct_collateral": "0.00",
            "add_margin_alt_liq_price": str(Q2(liq_price)),
            "outcomes": {
                "liq_contract_pays_pnl": str(Q2(-col)),
                "liq_contract_misses_pnl": str(Q2(-col)),
                "no_liq_10pct_move_pnl": str(rally_pnl),
                "add_margin_10pct_move_pnl": str(rally_pnl),
            },
            "recommendation": "NO_ELIGIBLE_CONTRACT",
        }

    p_exec = Q4(D(contract["yes_prob"]))
    contract_days = D(contract.get("days_to_expiry") or 30)
    horizon_mismatch = bool(hold_days > 0 and (contract_days < hold_days or contract_days > (hold_days * D(2))))
    horizon_note = (
        f"Horizon mismatch: {int(hrs)}h perp vs {int(contract_days)}d contract expiry ({contract.get('settlement_rule', 'external index')})."
        if horizon_mismatch
        else f"Horizon aligned ({int(hrs)}h perp vs {int(contract_days)}d contract)."
    )

    # Integer binary contracts (each pays $1 if YES settles, costs p_exec upfront)
    target_net_recovery = col * cov
    if cov == 0 or p_exec >= D("0.95"):
        n_contracts = D(0)
    else:
        n_contracts = (target_net_recovery / (D(1) - p_exec)).to_integral_value(rounding=ROUND_HALF_UP)

    hedge_spend = Q2(n_contracts * p_exec)
    hedge_payout = Q2(n_contracts)  # $1.00 per contract
    hedge_cost_pct = Q2((hedge_spend / col) * D(100))

    # 4-Outcome Basis-Risk Payoff Matrix (exact cent reconciliation)
    liq_pays_pnl = Q2(-col - hedge_spend + hedge_payout)
    liq_misses_pnl = Q2(-col - hedge_spend)  # Basis risk: Phoenix liquidates, contract does NOT settle YES
    no_liq_rally_unhedged = Q2(notional * D("0.10") - entry_fee - funding_cost)
    no_liq_rally_hedged = Q2(no_liq_rally_unhedged - hedge_spend)

    # Alternative: Deposit the exact same hedge_spend into Phoenix isolated margin instead
    alt_eff_col = effective_collateral + hedge_spend
    alt_buf = alt_eff_col - maint_margin
    if alt_buf <= 0:
        alt_liq_px = mark
    else:
        alt_liq_px = (
            max(D("0.01"), mark * (D(1) - alt_buf / notional))
            if side_u == "LONG"
            else mark * (D(1) + alt_buf / notional)
        )

    # Economic sanity gate: if hedge costs >35% of collateral OR contract prob >= 40%, adding margin dominates
    if cov == 0:
        rec = "UNHEDGED_MONITOR"
    elif hedge_cost_pct > D(35) or p_exec >= D("0.40"):
        rec = "ADD_MARGIN_CHEAPER"
    elif horizon_mismatch:
        rec = "HEDGE_WITH_BASIS_WARN"
    else:
        rec = "HEDGE_VIABLE"

    return {
        "symbol": symbol.upper(),
        "side": side_u,
        "collateral_usd": str(Q2(col)),
        "leverage": str(Q2(lev)),
        "max_leverage": str(Q2(max_lev)),
        "notional_usd": str(Q2(notional)),
        "mark_price": str(Q2(mark)),
        "liquidation_price": str(Q2(liq_price)),
        "liq_distance_pct": str(Q2(liq_distance_pct)),
        "entry_fee_usd": str(entry_fee),
        "projected_funding_usd": str(funding_cost),
        "funding_apr_pct": str(funding_apr_pct),
        "exit_book_impact_bps": str(book_stats["impact_bps"]),
        "l2_fillable_pct": str(book_stats["fillable_pct"]),
        "contract_price_prob_pct": str(Q2(p_exec * D(100))),
        "horizon_mismatch_warn": horizon_mismatch,
        "horizon_note": horizon_note,
        "matched_prediction_contract": contract,
        "hedge_status": rec,
        "hedge_spend_usd": str(hedge_spend),
        "hedge_contracts": str(int(n_contracts)),
        "hedge_payout_if_pays_usd": str(hedge_payout),
        "hedge_cost_pct_collateral": str(hedge_cost_pct),
        "add_margin_alt_liq_price": str(Q2(alt_liq_px)),
        "outcomes": {
            "liq_contract_pays_pnl": str(liq_pays_pnl),
            "liq_contract_misses_pnl": str(liq_misses_pnl),
            "no_liq_10pct_move_pnl": str(no_liq_rally_hedged),
            "add_margin_10pct_move_pnl": str(no_liq_rally_unhedged),
        },
        "recommendation": rec,
    }
