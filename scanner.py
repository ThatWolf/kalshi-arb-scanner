#!/usr/bin/env python3
"""Kalshi arbitrage scanner.

Scans Kalshi's public market-data API (no login, no trading) for risk-free
pricing inconsistencies:

  box      Buy YES and NO on the same binary market for a combined cost
           under $1.00. Pays exactly $1.00 at settlement no matter what.

  all-no   On a mutually exclusive event with n outcomes, buy NO on every
           outcome for a combined cost under $(n-1). At most one outcome can
           resolve YES, so the basket pays at least $(n-1).

  all-yes  On a mutually exclusive event, buy YES on every outcome for a
           combined cost under $1.00. Pays $1.00 ONLY IF the outcome list is
           exhaustive (one of them must happen) -- Kalshi's API does not flag
           exhaustiveness, so treat these as leads to verify by hand.

All prices are taker prices (lifting the ask), so Kalshi's taker fee
(ceil(rate * P * (1-P)) per contract, default rate 7%) is charged per leg.
Sizing uses top-of-book depth only; real fills past the top level cost more.

This tool only reads public data and prints findings. It never places orders.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING

API_BASE = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-arb-scanner (read-only research tool)"

ZERO = Decimal("0")
ONE = Decimal("1")
CENT = Decimal("0.01")


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Market:
    """One binary market with its tradeable ask sides.

    An ask side is None when there is no real offer (price outside (0, 1)
    or zero size at the top of book). no_ask depth equals the YES bid size
    because buying NO at no_ask crosses with the resting YES bid.
    """

    ticker: str
    outcome: str
    yes_ask: Decimal | None
    yes_ask_size: Decimal
    no_ask: Decimal | None
    no_ask_size: Decimal
    volume: Decimal


@dataclass(frozen=True)
class Leg:
    ticker: str
    side: str  # "yes" | "no"
    price: Decimal
    size: Decimal


@dataclass(frozen=True)
class Opportunity:
    kind: str  # "box" | "all-no" | "all-yes"
    event_ticker: str
    title: str
    legs: tuple[Leg, ...]
    cost: Decimal    # per one set of contracts, before fees
    payout: Decimal  # guaranteed payout per set
    fees: Decimal    # taker fees per set

    @property
    def profit(self) -> Decimal:
        return self.payout - self.cost - self.fees

    @property
    def roi(self) -> Decimal:
        spent = self.cost + self.fees
        return self.profit / spent if spent > 0 else ZERO

    @property
    def max_sets(self) -> int:
        return int(min(leg.size for leg in self.legs))

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "event_ticker": self.event_ticker,
            "title": self.title,
            "cost": str(self.cost),
            "payout": str(self.payout),
            "fees": str(self.fees),
            "profit_per_set": str(self.profit),
            "roi": str(self.roi.quantize(Decimal("0.0001"))),
            "max_sets": self.max_sets,
            "legs": [
                {"ticker": l.ticker, "side": l.side,
                 "price": str(l.price), "size": str(l.size)}
                for l in self.legs
            ],
        }


# --------------------------------------------------------------------------
# Parsing and fees
# --------------------------------------------------------------------------

def _dec(value, default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal(default)


def parse_market(raw: dict) -> Market:
    yes_ask = _dec(raw.get("yes_ask_dollars"))
    yes_ask_size = _dec(raw.get("yes_ask_size_fp"))
    no_ask = _dec(raw.get("no_ask_dollars"))
    # Buying NO at the NO ask fills against the resting YES bid.
    no_ask_size = _dec(raw.get("yes_bid_size_fp"))

    def side(price: Decimal, size: Decimal) -> Decimal | None:
        return price if ZERO < price < ONE and size > ZERO else None

    return Market(
        ticker=raw.get("ticker", ""),
        outcome=raw.get("yes_sub_title") or raw.get("title", ""),
        yes_ask=side(yes_ask, yes_ask_size),
        yes_ask_size=yes_ask_size,
        no_ask=side(no_ask, no_ask_size),
        no_ask_size=no_ask_size,
        volume=_dec(raw.get("volume_fp")),
    )


def taker_fee(price: Decimal, rate: Decimal) -> Decimal:
    """Kalshi taker fee per contract, rounded up to the next cent."""
    return (rate * price * (ONE - price)).quantize(CENT, rounding=ROUND_CEILING)


# --------------------------------------------------------------------------
# Arbitrage detection (pure functions, unit-tested)
# --------------------------------------------------------------------------

def find_box(market: Market, event_ticker: str, title: str,
             fee_rate: Decimal) -> Opportunity | None:
    """YES + NO on one market pays $1 regardless of outcome."""
    if market.yes_ask is None or market.no_ask is None:
        return None
    legs = (
        Leg(market.ticker, "yes", market.yes_ask, market.yes_ask_size),
        Leg(market.ticker, "no", market.no_ask, market.no_ask_size),
    )
    fees = taker_fee(market.yes_ask, fee_rate) + taker_fee(market.no_ask, fee_rate)
    return Opportunity("box", event_ticker, title, legs,
                       cost=market.yes_ask + market.no_ask,
                       payout=ONE, fees=fees)


def find_event_arbs(markets: list[Market], event_ticker: str, title: str,
                    fee_rate: Decimal) -> list[Opportunity]:
    """Basket arbs across a mutually exclusive event's outcomes."""
    out: list[Opportunity] = []
    n = len(markets)
    if n < 2:
        return out

    # All-NO: at most one outcome resolves YES, so payout >= n - 1.
    if all(m.no_ask is not None for m in markets):
        legs = tuple(Leg(m.ticker, "no", m.no_ask, m.no_ask_size) for m in markets)
        fees = sum((taker_fee(m.no_ask, fee_rate) for m in markets), ZERO)
        out.append(Opportunity("all-no", event_ticker, title, legs,
                               cost=sum((m.no_ask for m in markets), ZERO),
                               payout=Decimal(n - 1), fees=fees))

    # All-YES: pays $1 only if the outcomes are exhaustive.
    if all(m.yes_ask is not None for m in markets):
        legs = tuple(Leg(m.ticker, "yes", m.yes_ask, m.yes_ask_size) for m in markets)
        fees = sum((taker_fee(m.yes_ask, fee_rate) for m in markets), ZERO)
        out.append(Opportunity("all-yes", event_ticker, title, legs,
                               cost=sum((m.yes_ask for m in markets), ZERO),
                               payout=ONE, fees=fees))
    return out


# --------------------------------------------------------------------------
# API client
# --------------------------------------------------------------------------

def fetch_json(url: str, retries: int = 4) -> dict:
    delay = 1.0
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            if err.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise
    raise RuntimeError("unreachable")


def fetch_open_events(max_pages: int | None, quiet: bool) -> list[dict]:
    events: list[dict] = []
    cursor = None
    page = 0
    while True:
        page += 1
        params = {"limit": "200", "status": "open", "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        url = f"{API_BASE}/events?{urllib.parse.urlencode(params)}"
        data = fetch_json(url)
        batch = data.get("events") or []
        events.extend(batch)
        if not quiet:
            print(f"\r  fetched page {page} ({len(events)} events)",
                  end="", file=sys.stderr, flush=True)
        cursor = data.get("cursor")
        if not cursor or not batch or (max_pages and page >= max_pages):
            break
        time.sleep(0.15)  # stay well under the public rate limit
    if not quiet:
        print(file=sys.stderr)
    return events


# --------------------------------------------------------------------------
# Scan and report
# --------------------------------------------------------------------------

def scan_events(events: list[dict], fee_rate: Decimal,
                min_size: int) -> list[Opportunity]:
    candidates: list[Opportunity] = []
    for event in events:
        raw_markets = [m for m in (event.get("markets") or [])
                       if m.get("status") == "active"]
        if not raw_markets:
            continue
        ticker = event.get("event_ticker", "")
        title = event.get("title", "")
        markets = [parse_market(m) for m in raw_markets]

        for market in markets:
            box = find_box(market, ticker, title, fee_rate)
            if box:
                candidates.append(box)

        if event.get("mutually_exclusive"):
            candidates.extend(find_event_arbs(markets, ticker, title, fee_rate))

    return [c for c in candidates if c.max_sets >= min_size]


def format_opportunity(opp: Opportunity, show_legs: bool) -> str:
    total = opp.profit * opp.max_sets
    lines = [
        f"[{opp.kind}] {opp.title}  ({opp.event_ticker})",
        f"    {len(opp.legs)} leg(s): cost ${opp.cost:.3f}"
        f" + fees ${opp.fees:.2f} -> pays ${opp.payout:.2f}"
        f" | profit ${opp.profit:.3f}/set ({opp.roi * 100:.1f}%)"
        f" | depth {opp.max_sets} sets (~${total:.2f} total)",
    ]
    if opp.kind == "all-yes":
        lines.append("    CAVEAT: profitable only if the listed outcomes are "
                     "exhaustive -- verify the event rules before acting.")
    if show_legs:
        for leg in opp.legs:
            lines.append(f"      buy {leg.side.upper():<3} {leg.ticker}"
                         f" @ ${leg.price:.3f} (size {leg.size:.0f})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan Kalshi's public API for arbitrage opportunities. "
                    "Read-only: never places orders.")
    parser.add_argument("--fee-rate", type=str, default="0.07",
                        help="taker fee rate (default 0.07; some series differ)")
    parser.add_argument("--no-fees", action="store_true",
                        help="ignore fees (show raw pricing gaps)")
    parser.add_argument("--min-profit", type=str, default="0",
                        help="minimum profit per set in dollars (default 0)")
    parser.add_argument("--min-size", type=int, default=1,
                        help="minimum executable sets at top of book (default 1)")
    parser.add_argument("--max-pages", type=int, default=None,
                        help="limit event pages fetched (200 events/page)")
    parser.add_argument("--kinds", type=str, default="box,all-no,all-yes",
                        help="comma-separated kinds to report "
                             "(default: box,all-no,all-yes; note all-yes "
                             "requires exhaustive outcomes)")
    parser.add_argument("--near-misses", type=int, default=5, metavar="N",
                        help="if nothing is profitable, show the N closest (default 5)")
    parser.add_argument("--legs", action="store_true",
                        help="print each leg's ticker, price, and size")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="emit results as JSON to stdout")
    args = parser.parse_args(argv)

    fee_rate = ZERO if args.no_fees else Decimal(args.fee_rate)
    min_profit = Decimal(args.min_profit)

    kinds = {k.strip() for k in args.kinds.split(",") if k.strip()}
    events = fetch_open_events(args.max_pages, quiet=args.as_json)
    candidates = [c for c in scan_events(events, fee_rate, args.min_size)
                  if c.kind in kinds]
    candidates.sort(key=lambda c: c.profit, reverse=True)
    winners = [c for c in candidates if c.profit > min_profit]

    if args.as_json:
        print(json.dumps({
            "scanned_events": len(events),
            "opportunities": [c.to_dict() for c in winners],
        }, indent=2))
        return 0

    print(f"Scanned {len(events)} open events "
          f"({sum(len(e.get('markets') or []) for e in events)} markets).")
    if winners:
        print(f"\n{len(winners)} arbitrage opportunit"
              f"{'y' if len(winners) == 1 else 'ies'} found:\n")
        for opp in winners:
            print(format_opportunity(opp, args.legs))
            print()
    else:
        print("\nNo profitable arbitrage found (after fees).")
        near = candidates[:args.near_misses]
        if near:
            print(f"Closest {len(near)} near-misses:\n")
            for opp in near:
                print(format_opportunity(opp, args.legs))
                print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
