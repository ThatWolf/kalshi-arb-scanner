# Kalshi Arbitrage Scanner

A read-only scanner that sweeps [Kalshi](https://kalshi.com)'s public
market-data API for risk-free pricing inconsistencies. Pure Python
standard library — no dependencies, no API key, and it **never places
orders**.

## What it looks for

| Kind | Structure | Guaranteed payout |
|------|-----------|-------------------|
| `box` | Buy YES **and** NO on the same binary market for a combined cost under $1.00 | $1.00, no matter the outcome |
| `all-no` | On a mutually exclusive event with *n* outcomes, buy NO on **every** outcome for under $(n−1) | ≥ $(n−1), since at most one outcome can resolve YES |
| `all-yes` | On a mutually exclusive event, buy YES on **every** outcome for under $1.00 | $1.00 — **only if the outcome list is exhaustive** |

`all-yes` findings are leads, not arbs: Kalshi's API flags mutual
exclusivity but not exhaustiveness. An event like *"What will be the
51st state?"* has mutually exclusive outcomes, but the likeliest result
is that **none** of them happens and every YES leg loses. The scanner
prints a caveat on each `all-yes` result; read the event rules before
believing one. Use `--kinds box,all-no` for strictly risk-free
structures only.

## Usage

```bash
python3 scanner.py                      # full scan, all three kinds
python3 scanner.py --kinds box,all-no   # strictly risk-free structures
python3 scanner.py --legs               # show each leg's ticker/price/size
python3 scanner.py --max-pages 10       # quick partial scan (200 events/page)
python3 scanner.py --json > results.json
python3 scanner.py --no-fees            # raw pricing gaps, ignoring fees
```

Requires Python 3.10+. Run the unit tests with:

```bash
python3 -m unittest test_scanner
```

### Options

| Flag | Default | Meaning |
|------|---------|---------|
| `--fee-rate` | `0.07` | Taker fee rate. Kalshi's general rate is 7%; a few series differ. |
| `--no-fees` | off | Ignore fees entirely. |
| `--min-profit` | `0` | Only report sets clearing this profit in dollars. |
| `--min-size` | `1` | Minimum executable sets at top of book. |
| `--kinds` | all three | Comma-separated subset of `box,all-no,all-yes`. |
| `--near-misses` | `5` | When nothing is profitable, show the N closest candidates. |
| `--legs` | off | Print every leg (ticker, side, price, size). |
| `--json` | off | Machine-readable output. |
| `--max-pages` | all | Cap pages fetched from the events feed. |

## How the math works

- Prices come from `GET /trade-api/v2/events?with_nested_markets=true`
  (dollar-denominated fields, deci-cent ticks). Only sides with a real
  offer (price strictly inside (0, 1) **and** nonzero top-of-book size)
  are considered tradeable.
- Buying NO at the NO ask crosses with the resting YES bid, so NO-side
  depth is taken from `yes_bid_size_fp`.
- Fees model Kalshi's taker fee, `ceil(rate × P × (1−P))` per contract,
  rounded up to the next cent, charged on every leg. This is slightly
  conservative for multi-contract orders (the real fee rounds once per
  order, not per contract).
- Executable depth is the minimum top-of-book size across legs. Fills
  beyond the top level cost more than shown.

## Honest limitations

- **Execution risk**: legs fill one at a time, not atomically. A quote
  can move between your first and last fill, turning an "arb" into a
  position.
- **Top-of-book only**: depth beyond the best price level isn't modeled.
- **Fee variations**: some series carry non-standard fee schedules;
  adjust `--fee-rate` accordingly.
- **Capital lockup**: even a true arb ties up collateral until the
  market settles; the ROI shown is not annualized.
- A liquid exchange rarely leaves riskless money on the table. A full
  scan finding *nothing* after fees is the expected result — the
  near-miss report shows how tight the pricing actually is.

This is a research tool, not financial advice. It reads public data and
prints findings; any trading decision (and its risks) is yours.
