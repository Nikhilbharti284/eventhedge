from datetime import datetime, timezone
from decimal import Decimal
import pytest
from eventhedge.engine import estimate_liquidation_book_impact, select_eligible_contract, evaluate_perp_hedge
from eventhedge.collector import filter_otm_kalshi_markets

STRIKES = [
    {"strike": 55.0, "direction": "down", "yes_prob": 0.22, "days_to_expiry": 3, "title": "SOL ↓ 55", "venue": "Kalshi Public v2"},
    {"strike": 60.0, "direction": "down", "yes_prob": 0.65, "days_to_expiry": 27, "title": "SOL ↓ 60", "venue": "Polymarket"},
    {"strike": 72.0, "direction": "up", "yes_prob": 0.25, "days_to_expiry": 3, "title": "SOL ↑ 72", "venue": "Kalshi Public v2"},
]


def test_long_and_short_liquidation_math():
    lr = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 100.0, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.02, hold_hours=0, prediction_strikes=[])
    sr = evaluate_perp_hedge("SOL", "SHORT", 1000, 10, 100.0, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.02, hold_hours=0, prediction_strikes=[])
    assert lr["liquidation_price"] == "92.00"
    assert sr["liquidation_price"] == "108.00"


def test_funding_drag_direction_sign():
    lr = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 100.0, 0.0001, taker_fee_rate=0.0, maintenance_margin_rate=0.02, hold_hours=100, prediction_strikes=[])
    sr = evaluate_perp_hedge("SOL", "SHORT", 1000, 10, 100.0, 0.0001, taker_fee_rate=0.0, maintenance_margin_rate=0.02, hold_hours=100, prediction_strikes=[])
    assert Decimal(lr["projected_funding_usd"]) == Decimal("100.00")
    assert Decimal(sr["projected_funding_usd"]) == Decimal("-100.00")


def test_no_eligible_contract_suppresses_sizing_no_fake_prior():
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 100.0, 0.0, prediction_strikes=STRIKES)
    assert res["recommendation"] == "NO_ELIGIBLE_CONTRACT"
    assert res["hedge_spend_usd"] == "0.00"
    assert res["contract_price_prob_pct"] is None


def test_add_margin_cheaper_flag_when_contract_expensive():
    # Mark 64.5, 10x long -> liq ~59.3 -> matches $60 strike at 65% -> ADD_MARGIN_CHEAPER
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 64.5, 0.00001, hold_hours=72, hedge_coverage_pct=50.0, prediction_strikes=STRIKES)
    assert res["recommendation"] == "ADD_MARGIN_CHEAPER"
    assert res["horizon_mismatch_warn"] is True
    assert Decimal(res["add_margin_alt_liq_price"]) < Decimal(res["liquidation_price"])


def test_viable_hedge_exact_cent_reconciliation_all_4_outcomes():
    # Mark 60.0, 10x long -> liq 55.20 -> matches $55 strike at 22% (3d expiry aligned)
    res = evaluate_perp_hedge("SOL", "LONG", 1000, 10, 60.0, 0.0, taker_fee_rate=0.0, maintenance_margin_rate=0.02, hold_hours=72, hedge_coverage_pct=50.0, prediction_strikes=STRIKES)
    assert res["recommendation"] == "HEDGE_VIABLE"
    spend = Decimal(res["hedge_spend_usd"])
    payout = Decimal(res["hedge_payout_if_pays_usd"])
    assert Decimal(res["outcomes"]["liq_contract_pays_pnl"]) == Decimal("-1000.00") - spend + payout
    assert Decimal(res["outcomes"]["liq_contract_misses_pnl"]) == Decimal("-1000.00") - spend


def test_l2_exit_book_impact_and_fillable_pct():
    bids = [[64.50, 100.0], [64.40, 100.0]]
    full = estimate_liquidation_book_impact(bids, Decimal("6450"), Decimal("64.50"))
    partial = estimate_liquidation_book_impact(bids, Decimal("25000"), Decimal("64.50"))
    assert full["impact_bps"] == Decimal("0.00")
    assert full["fillable_pct"] == Decimal("100.00")
    assert partial["fillable_pct"] < Decimal("60.00")


def test_kalshi_otm_filter_never_classifies_below_spot_as_up():
    now_dt = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)
    raw = [
        {"ticker": "KXBTCD-1", "yes_sub_title": "$48,500 or above", "yes_bid_dollars": "0.91", "yes_ask_dollars": "0.93", "no_ask_dollars": "0.09", "close_time": "2026-12-05T16:00:00Z"},
        {"ticker": "KXBTCD-2", "yes_sub_title": "$55,000 or above", "yes_ask_dollars": "0.18", "close_time": "2026-12-05T16:00:00Z"},
    ]
    parsed = filter_otm_kalshi_markets(raw, "BTC", "KXBTCD", 51200.0, now_dt)
    by_tk = {x["ticker"]: x for x in parsed}
    assert by_tk["KXBTCD-1"]["direction"] == "down"
    assert by_tk["KXBTCD-1"]["yes_prob"] == 0.09
    assert "NO on" in by_tk["KXBTCD-1"]["title"]
    assert by_tk["KXBTCD-2"]["direction"] == "up"
    assert by_tk["KXBTCD-2"]["yes_prob"] == 0.18


def test_invalid_leverage_above_market_max_raises():
    with pytest.raises(ValueError):
        evaluate_perp_hedge("SOL", "LONG", 1000, 30, 64.5, 0.0, max_leverage=25.0)
