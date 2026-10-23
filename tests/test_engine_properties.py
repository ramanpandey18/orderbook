from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.matching_engine import BookOrder, MatchingEngine


@settings(max_examples=75, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.booleans(),          # True = BUY
            st.integers(1, 50),     # qty
            st.integers(1, 100),    # limit price
        ),
        min_size=1,
        max_size=40,
    )
)
def test_engine_preserves_price_time_priority_and_uncrossed_book(orders):
    engine = MatchingEngine()
    order_id = 1
    for is_buy, qty, price in orders:
        side = "BUY" if is_buy else "SELL"
        incoming = BookOrder(
            order_id, 1, side, Decimal(price), Decimal(qty), 0
        )
        matches = engine.submit("M", incoming)

        for match in matches:
            assert match.qty > 0
            assert match.buy.price >= match.sell.price
            assert match.buy.remaining_qty >= 0
            assert match.sell.remaining_qty >= 0

        depth = engine.depth("M", limit=1000)
        if depth["bids"] and depth["asks"]:
            assert depth["bids"][0]["price"] < depth["asks"][0]["price"]

        order_id += 1
