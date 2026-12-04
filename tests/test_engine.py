from decimal import Decimal
import pytest
from eventhedge.engine import estimate_orderbook_impact_bps, interpolate_touch_probability, evaluate_perp_hedge

STRIKES = [
    {"strike": 55.0, "direction": "down", "yes_prob": 0.20, "title": "SOL ↓ 55"},
    {"strike": 60.0, "direction": "down", "yes_prob": 0.40, "title": "SOL ↓ 60"},
    {"strike": 75.0, "direction": "up", "yes_prob": 0.35, "title": "SOL ↑ 75"},
    {"strike": 85.0, "direction": "up", "yes_prob": 0.15, "title": "SOL ↑ 85"},
]


def test_long_isolated_liquidation_price_math():
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 100.0, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.025, hold_hours=0, prediction_strikes=STRIKES)
    # Buffer = 1000 - 250 = 750 on 10000 notional -> 7.5% below 100 = 92.50
    assert res["liquidation_price"] == "92.50"
    assert res["liq_distance_pct"] == "7.50"


def test_short_isolated_liquidation_price_math():
    res = evaluate_perp_hedge("SOL", "SHORT", 1000, 10, 100.0, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.025, hold_hours=0, prediction_strikes=STRIKES)
    assert res["liquidation_price"] == "107.50"


def test_positive_funding_tightens_long_liquidation_and_helps_short():
    long_r = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 100.0, 0.001, taker_fee_rate=0.0, maintenance_margin_rate=0.025, hold_hours=10, prediction_strikes=STRIKES)
    short_r = evaluate_perp_hedge("SOL", "SHORT", 1000, 10, 100.0, 0.001, taker_fee_rate=0.0, maintenance_margin_rate=0.025, hold_hours=10, prediction_strikes=STRIKES)
    assert Decimal(long_r["projected_funding_usd"]) > 0
    assert Decimal(short_r["projected_funding_usd"]) < 0
    assert Decimal(long_r["liq_distance_pct"]) < Decimal("7.50")
    assert Decimal(short_r["liq_distance_pct"]) > Decimal("7.50")


def test_linear_bracket_interpolation():
    info = interpolate_touch_probability(STRIKES, Decimal("57.5"), "down")
    assert info["method"] == "linear_bracket"
    assert info["prob"] == Decimal("0.3000")


def test_binary_hedge_exact_50pct_recovery_at_liquidation():
    # Mark 64.5, 10x long -> liq ~59.6 -> bracket prob ~0.38
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 64.5, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.025, hold_hours=0, hedge_coverage_pct=50.0, prediction_strikes=STRIKES)
    # Net hedged PnL at liquidation should be exactly -$500.00 (50% of $1000 recovered)
    assert Decimal(res["net_hedged_liq_pnl_usd"]) == Decimal("-500.00")


def test_zero_hedge_coverage_spends_zero():
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 5, 64.5, 0.0, hedge_coverage_pct=0.0, prediction_strikes=STRIKES)
    assert res["hedge_spend_usd"] == "0.00"
    assert res["net_hedged_liq_pnl_usd"] == "-1000.00"


def test_orderbook_vwap_slippage_walk():
    levels = [[64.50, 100.0], [64.60, 100.0]]
    # $6450 fills at 64.50 -> 0 bps; $12910 fills across both -> ~7.75 bps
    assert estimate_orderbook_impact_bps(levels, Decimal("6450"), Decimal("64.50")) == Decimal("0.00")
    assert estimate_orderbook_impact_bps(levels, Decimal("12910"), Decimal("64.50")) > Decimal("5.00")


def test_crowded_long_downside_dislocation_regime():
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 65.0, 0.0005, prediction_strikes=STRIKES)
    assert res["risk_regime"] == "CROWDED_LONG_DOWNSIDE_ALERT"


def test_balanced_low_leverage_regime():
    low_strikes = [{"strike": 35.0, "direction": "down", "yes_prob": 0.05, "title": "SOL ↓ 35"}]
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 2, 65.0, 0.0001, prediction_strikes=low_strikes)
    assert res["risk_regime"] == "BALANCED_RISK"


def test_invalid_inputs_raise_value_error():
    with pytest.raises(ValueError):
        evaluate_perp_hedge("SOL", "SIDEWAYS", 1000, 5, 65.0, 0.0)
    with pytest.raises(ValueError):
        evaluate_perp_hedge("SOL", "LONG", 1000, 100, 65.0, 0.0)
