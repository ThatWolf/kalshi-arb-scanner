"""Unit tests for the pure math in scanner.py (no network)."""

import unittest
from decimal import Decimal

from scanner import (
    Market,
    find_box,
    find_event_arbs,
    parse_market,
    taker_fee,
)

FEE = Decimal("0.07")


def market(ticker="T", yes_ask="0.50", yes_size="100",
           no_ask="0.50", no_size="100"):
    def opt(v):
        return Decimal(v) if v is not None else None
    return Market(
        ticker=ticker, outcome=ticker,
        yes_ask=opt(yes_ask), yes_ask_size=Decimal(yes_size),
        no_ask=opt(no_ask), no_ask_size=Decimal(no_size),
        volume=Decimal("0"),
    )


class TakerFeeTest(unittest.TestCase):
    def test_midpoint_rounds_up(self):
        # 0.07 * 0.50 * 0.50 = 0.0175 -> 2 cents
        self.assertEqual(taker_fee(Decimal("0.50"), FEE), Decimal("0.02"))

    def test_extreme_price_still_costs_a_cent(self):
        # 0.07 * 0.99 * 0.01 = 0.000693 -> rounds up to 1 cent
        self.assertEqual(taker_fee(Decimal("0.99"), FEE), Decimal("0.01"))

    def test_zero_rate(self):
        self.assertEqual(taker_fee(Decimal("0.50"), Decimal("0")), Decimal("0"))


class BoxTest(unittest.TestCase):
    def test_detects_underpriced_box(self):
        m = market(yes_ask="0.40", no_ask="0.55")
        opp = find_box(m, "EV", "Event", FEE)
        self.assertIsNotNone(opp)
        self.assertEqual(opp.cost, Decimal("0.95"))
        self.assertEqual(opp.payout, Decimal("1"))
        # fees: ceil(.07*.4*.6)=0.0168->0.02, ceil(.07*.55*.45)=0.017325->0.02
        self.assertEqual(opp.fees, Decimal("0.04"))
        self.assertEqual(opp.profit, Decimal("0.01"))

    def test_fair_box_is_not_profitable(self):
        opp = find_box(market(yes_ask="0.50", no_ask="0.52"), "EV", "Event", FEE)
        self.assertLess(opp.profit, 0)

    def test_missing_side_returns_none(self):
        self.assertIsNone(find_box(market(no_ask=None), "EV", "Event", FEE))

    def test_depth_is_min_of_both_legs(self):
        m = market(yes_ask="0.40", no_ask="0.55", yes_size="7", no_size="30")
        self.assertEqual(find_box(m, "EV", "Event", FEE).max_sets, 7)


class EventArbTest(unittest.TestCase):
    def test_all_no_arb(self):
        # 3 outcomes, NO asks sum to 1.90 < 2.00 payout.
        ms = [market(f"M{i}", no_ask=p) for i, p in
              enumerate(["0.60", "0.65", "0.65"])]
        opps = {o.kind: o for o in find_event_arbs(ms, "EV", "Event", FEE)}
        arb = opps["all-no"]
        self.assertEqual(arb.cost, Decimal("1.90"))
        self.assertEqual(arb.payout, Decimal("2"))
        # fees: ceil(.07*.6*.4)=0.02 x1, ceil(.07*.65*.35)=0.016->0.02 x2
        self.assertEqual(arb.fees, Decimal("0.06"))
        self.assertEqual(arb.profit, Decimal("0.04"))  # profit is net of fees

    def test_all_yes_arb(self):
        ms = [market(f"M{i}", yes_ask=p) for i, p in
              enumerate(["0.30", "0.30", "0.30"])]
        opps = {o.kind: o for o in find_event_arbs(ms, "EV", "Event", FEE)}
        arb = opps["all-yes"]
        self.assertEqual(arb.cost, Decimal("0.90"))
        self.assertEqual(arb.payout, Decimal("1"))

    def test_skips_baskets_with_untradeable_leg(self):
        ms = [market("A"), market("B", yes_ask=None, no_ask=None)]
        self.assertEqual(find_event_arbs(ms, "EV", "Event", FEE), [])

    def test_single_market_event_has_no_basket(self):
        self.assertEqual(find_event_arbs([market()], "EV", "Event", FEE), [])


class ParseMarketTest(unittest.TestCase):
    RAW = {
        "ticker": "KX-TEST",
        "yes_sub_title": "Outcome A",
        "yes_ask_dollars": "0.1300",
        "yes_ask_size_fp": "5.00",
        "yes_bid_dollars": "0.0700",
        "yes_bid_size_fp": "48.00",
        "no_ask_dollars": "0.9300",
        "no_bid_dollars": "0.8700",
        "volume_fp": "257.00",
    }

    def test_parses_prices_and_depth(self):
        m = parse_market(self.RAW)
        self.assertEqual(m.yes_ask, Decimal("0.1300"))
        self.assertEqual(m.yes_ask_size, Decimal("5.00"))
        self.assertEqual(m.no_ask, Decimal("0.9300"))
        # NO-ask depth comes from the resting YES bid.
        self.assertEqual(m.no_ask_size, Decimal("48.00"))

    def test_empty_book_sides_are_none(self):
        raw = dict(self.RAW, yes_ask_dollars="0.0000",
                   no_ask_dollars="1.0000")
        m = parse_market(raw)
        self.assertIsNone(m.yes_ask)   # 0 == no offer
        self.assertIsNone(m.no_ask)    # 1.00 == no real NO offer

    def test_zero_size_side_is_none(self):
        raw = dict(self.RAW, yes_ask_size_fp="0.00")
        self.assertIsNone(parse_market(raw).yes_ask)


if __name__ == "__main__":
    unittest.main()
