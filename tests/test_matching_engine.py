from decimal import Decimal
from app.services.matching_engine import BookOrder, MatchingEngine


def test_buy_matches_best_ask_and_price_time_priority():
    engine = MatchingEngine()
    engine.restore("BTC-INR", 1, 2, "SELL", Decimal("100"), Decimal("0.5"), 1)
    engine.restore("BTC-INR", 2, 2, "SELL", Decimal("101"), Decimal("1"), 2)
    incoming = BookOrder(3, 1, "BUY", Decimal("100"), Decimal("0.7"), 0)
    matches = engine.submit("BTC-INR", incoming)
    assert len(matches) == 1
    assert matches[0].qty == Decimal("0.5")
    assert matches[0].price == Decimal("100")
    assert incoming.remaining_qty == Decimal("0.2")
    depth = engine.depth("BTC-INR")
    assert depth["bids"][0]["qty"] == Decimal("0.2")
    assert depth["asks"][0]["price"] == Decimal("101")


def test_sell_matches_bid_at_maker_price():
    engine = MatchingEngine()
    engine.restore("BTC-INR", 1, 1, "BUY", Decimal("105"), Decimal("2"), 1)
    incoming = BookOrder(2, 2, "SELL", Decimal("100"), Decimal("1"), 0)
    matches = engine.submit("BTC-INR", incoming)
    assert matches[0].price == Decimal("105")
    assert matches[0].qty == Decimal("1")
    assert engine.depth("BTC-INR")["bids"][0]["qty"] == Decimal("1")
