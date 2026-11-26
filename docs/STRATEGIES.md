# Which strategies work on BTC Up or Down markets?

Research of 2026-11-18. The numbers come from `uv run polybtc-research` (history) and
`uv run polybtc-calibrate --recorded` (the recorder's second-by-second data). Both can be run
again as more data arrives, and the app's Research page shows the latest.

## The short answer

Over 30 days (2026-10-19 to 11-17: 10,380 Polymarket windows and 2,848 Kalshi windows):

1. **No way of *taking* a side made money after fees.** Not favourites, not long shots, not
   late buying, not streaks, not time of day, not following the other venue, and not the
   fair-value model. Most lost 1-4c a contract, consistently on both explore and check days.
   The best (Kalshi favourites at 95-99c) roughly broke even.
2. **The one consistent edge is structural: Kalshi and Polymarket US list the same bet, and
   at 11% of moments the two together cost less than $1 after both taker fees.** That
   happened in 75% of windows. Buying the first such pair in each window made +0.70c per $1
   pair (± 0.07c), every time, with no forecast involved. 93% of these gaps are in a window's
   last 1-3 minutes, at near-certain prices where fees vanish (Polymarket prices in whole
   cents and Kalshi in tenths there), and they're thin: about 0.6c on a dollar.
   A few hundred a month were mid-window and larger (median 1.4c), probably when BTC jumped
   and one venue lagged.
3. **Neither venue leads the other.** At the same moments their prices forecast the outcome
   equally well (Brier 0.1520 each), so "trade one venue on the other's price" didn't work.
4. **Makers don't win either, on aggregate.** Settling a day of Kalshi's trades (374 million
   contracts), makers earned +0.11c ± 0.39c a contract, which is nothing, and takers lost about
   the fee. The market is efficient. Resting orders don't pay by themselves.

So the only promising path found is not prediction at all, but **cross-venue arbitrage between
Polymarket US and Kalshi**, mostly in a window's last minutes, for well under a cent per
dollar. It needs accounts and API keys on both venues, and checking on live, second-by-second
data first. The recorder now collects that data.

### Trading on Polymarket only

This project trades on Polymarket only, so the arbitrage, which needs a leg on Kalshi, is out.
Kalshi's prices are still public and the recorder reads them every second, so they can serve
as a **fair value** for trades on Polymarket. Buying just the Polymarket leg of the gaps above,
whenever Kalshi's buyers pay more for a side of the same bet than Polymarket's price plus its
fee, is an ordinary bet. It is worth it only if Kalshi's price is the better one at those
moments. On 30 days of minute prices:

| Rule (Polymarket's 15m window only) | Explore | Check |
|---|---|---|
| Kalshi's bid beats Polymarket's price plus fee by 0.5c | +0.66c ± 1.28c (1,339) | +0.55c ± 1.47c (702) |
| Kalshi's bid beats it by any margin, last 3 minutes | +0.65c ± 0.92c (1,450) | +0.21c ± 0.86c (750) |
| ... before the last 3 minutes | -0.00c ± 2.82c | -1.25c ± 3.49c |
| Kalshi's midpoint (not bid) beats it by 1-2c | about 0 | about 0 |

So: **slightly positive on both halves, about half a cent a contract, but within the noise**,
and nothing earlier in a window. It's the best lead for Polymarket alone, and it's unproven.
A second paper account (`paper-kalshi`, the app's Paper page, "Kalshi's price") now trades
this rule live, and `polybtc-calibrate --recorded` tests it at exact seconds, so each day of
recording adds evidence.

**Judged 2026-11-23: a speed race, not an edge we can take.** Live, it looked better (+2.2c ±
2.3c a contract over 393 trades), but only because the paper account filled at the price it saw
that same second. Those prices were about to move: see "A second late" below.

### Market making on Polymarket (started 2026-11-18)

A maker rests its own orders and waits for others to trade with them. On Polymarket US makers
pay no fee (takers pay up to 2.4c a contract), so a maker keeps whatever gap there is between
its prices and what the contract turns out to be worth. The risk is the trader who takes its
order because they know the price is about to move ("adverse selection"): a maker is filled
most often exactly when it's wrong.

**No liquidity rewards here.** Polymarket US pays some makers from reward pools for resting
orders near the best price (polymarket.us/rewards, and the public
`gateway.polymarket.us/v1/incentives`). Checked 2026-11-18: there are **none for the BTC 5-, 15-
or 60-minute Up or Down windows** (the hourly one is listed as closed). The BTC 1-day Up or Down
window has $400 a day, shared by everyone quoting it (target 10,000 contracts a side, within 3c
of the midpoint), and BTC's "Above" and "Range" ladders have pools of $8-$500 a day. Gold and
silver have them on their 15-minute windows too. So on the 5- and 15-minute windows, a maker earns
only the spread.

**What's built** (`making.py`, simulated only; no order is ever sent):

- *The rule.* Each second, for each open window: a bid at least 1c below the fair value and an
  ask at least 1c above, 10 contracts each, never crossing the market's best prices. Fair
  value is Kalshi's midpoint for the 15-minute window (the same bet, on a far busier market)
  and the live model for the 5-minute one. At most 50 contracts held either way, with prices
  leaning 0.05c per contract held to shed them. No quotes in the last 30 seconds, or when the
  fair value is under 5c or over 95c.
- *Honest fills.* Filled only by real trades from Polymarket's live stream that would have
  reached the order. It waits behind everything already resting at its price. Prints of one
  taker order are taken together, and a trade through its price fills it only as far as that
  taker's size allows. If the book moves through it, it's filled there ("crossed"). Orders
  and cancels take 0.3 s to arrive.
- *Live paper account* `paper-maker` (the app's Paper page, "Market maker"), run by the
  recorder each second on the stream's book and trades.
- *Replay and research* `uv run polybtc-making` (the app's Research page, "Market making"). It
  replays every recorded second through the same code, for eight variants (wider edges, the
  model instead of Kalshi, stopping earlier, slower orders, joining the best price instead of
  improving on it). It also settles every real trade to see what Polymarket's actual makers made,
  with markouts: the midpoint 10 s and 60 s after each fill.

**First look (1 hour of stream data, 7 windows: far too few to judge).** Our maker's fills
were 2c better than the fair value when they happened, but 1.3c *worse* than the midpoint 60 s
later, and lost about 2c a contract at settlement, ± about 2c. Every variant looked the same,
including wider edges and joining the best price. Polymarket's real makers as a whole made
+0.7c ± 7c, nothing yet. That's the classic pattern of adverse selection, but 7 windows say
little. The report grows with every day the recorder runs (about 380 windows a day); judge at
100+ windows, and confirm any winner on later days.

Thirteen variants (fourteen now) were replayed on those 8 windows: wider edges, joining the best price instead
of stepping in front, quoting around Polymarket's own microprice, a blend, and keeping an
order's place in line. All lost 1.7-3.2c a contract. Polymarket's real makers, in the same zone
(5-95c, more than 30 s left), made -0.8c ± 6.4c, so the simulation isn't harsher than reality
as far as 8 windows can tell. On so few windows BTC's direction dominates: makers who bought
Up lost 24c a contract and those who sold it made 29c.

**Who moves first** (section 3 of the report, from the same recorder step for every series,
about 8,000 seconds of each window length):

| Source | Moves |
|---|---|
| Polymarket's own midpoint | first |
| Kalshi's midpoint (15m) | the same second; partly up to 1 s before Polymarket |
| Coinbase, Kraken, Crypto.com (streamed) | about 1 s after Polymarket |
| Bitstamp (polled once a second) | about 2 s after Polymarket |
| Our live model | 1-3 s after Polymarket |

So Polymarket's traders work from a faster BTC price than the US exchanges we read (probably
the big offshore futures markets, where BTC's price moves first). A fair value from our feeds is
a second stale, and a maker requoting from it once a second is picked off when BTC moves. That
fits the losses above. Two things followed:

- **The live estimate no longer waits for Bitstamp.** It used the median of four exchanges, one
  of them polled and 1-2 s late, which held the model back. From 2026-11-18 10:40 UTC it uses
  the three streamed exchanges, with Bitstamp only as a backup (`spot.in_estimate`). The
  report's table shows whether the model catches up on days recorded since.
- **For the 15-minute window, Kalshi's midpoint is the best fair value we have**: it moves with
  Polymarket, not after it. The maker already uses it there.

Kalshi's head start doesn't help a taker either. Buying the side Kalshi's midpoint just
moved toward, at Polymarket's price one recorder step later (when an order could arrive), lost
2.4c a contract after the fee for 1c moves (1,838 times on 2026-11-18), 2.6c for 2c moves and
2.7c for 3c moves, whether judged 30 s later or at settlement. Polymarket has caught up by
then.

**The one maker's edge history does show: long shots are overpriced.** On 30 days of minute
prices, sides priced 1-5c won 0.91% of the time (7,128 moments on the 5-minute window, 7,719
on the 15-minute), while selling for about 1.8c, so takers buying them lost 1.06c ± 0.24c a
contract, far outside the noise. (Betting markets everywhere have this favourite-longshot bias.)
Makers pay no fee, so a maker *selling* those long shots would have made about +0.9c a contract
on each fill. Minute prices can't say how often such an order fills, or whether fills cluster
in the rare windows where the long shot comes in. Today's real makers did well in a 5-minute
window's last 30 seconds (+3.1c ± 0.6c over 6 windows). The replay's "any price, to 5 s left"
variant quotes into the tails and the last seconds, and its fills are broken down by price, so
this is tested day by day. It's the lead to watch.

A maker that hopes to earn the spread here would have to react within a fraction of a second,
from a faster price than ours. That means reacting to each update from Polymarket's stream,
not once a second. Until the replay shows otherwise on 100+ windows, market making isn't an
edge either.

### The trade tape: a month of every trade (2026-11-18)

Polymarket US publishes every trade on the exchange, one file a trading day
(polymarketexchange.com/time-and-sales.html): time to the nanosecond, market, price, quantity.
`uv run polybtc-tape download` keeps the BTC windows' trades (about 2 million a day, 15 s and
10 MB a day to fetch). The hourly history job adds each new day. `uv run polybtc-tape` reports
on them, and the app's Research page shows it under "Trade tape". The month: 35 million trades
in 10,337 settled 5m and 15m windows, 2026-10-19 to 11-17.

The tape doesn't say who started each trade. Guessing from price moves was right for 78% of
orders and 84% of contracts on the recorder's stream trades, which do carry the side. That's
good enough for averages, but **not for the question that matters most late in a window**: was
the favourite for sale? A first test bought the favourite wherever the guessed side said
someone had. It looked like +0.9c a contract in the last 10 s, on both halves of the month.
On stream trades with true sides, though, a favourite was bought in the last 10 s in 3 windows,
not the 70 the guesses found. Near the end, most trades at 99c are people selling the favourite
into a 99c bid, and the tick rule reads them as purchases. So the report now only uses what
doesn't depend on sides, and checks availability against the recorder's real asks.

**Late favourites are slightly underpriced.** Prices stop at 99c, so a favourite whose real
chance is 99.9% still costs at most 99c. For each window, take the first trade with the
favourite at a price in its last N seconds and see how often the favourite won. Buying 10
contracts there (the fee is about 0.1c a contract at 99c) made, per contract:

| Favourite's price, time left | Explore days (to 11-07) | Check days (11-08 on) | Break-even losses |
|---|---|---|---|
| 99c, last 10 s | +0.81c ± 0.09c (4,484 windows, 4 lost) | +0.86c ± 0.07c (2,696, 1 lost) | 0.90% |
| 99c, last 30 s | +0.46c ± 0.17c (5,940, 26 lost) | +0.73c ± 0.14c (3,561, 6 lost) | 0.90% |
| 99c, last 60 s | +0.06c ± 0.23c | +0.36c ± 0.24c | 0.90% |
| 99c, last 120 s | -0.43c ± 0.29c | -0.36c ± 0.36c | 0.90% |
| 97c, last 10 s | +1.99c ± 1.00c (281) | +1.92c ± 1.55c (129) | 2.70% |
| 95-98c, last 30-120 s | mostly -0.1c to -1.5c | mostly negative | |

So in the last 30 seconds a 99c favourite lost 0.17-0.44% of the time against a break-even of
0.90%, consistently over about 9,500 windows, and the mirror image shows in long shots: in a
15-minute window's last 10 s, long shots at 1.4c won 0 times in 1,320 windows.

**But it can rarely be bought.** On recorded days (the recorder's live best ask, every second;
162 windows so far), a 99c ask for the favourite appeared in the last 10 s in 2% of windows, in
the last 30 s in 16%, and in the last 60 s in 46%. Cheaper asks (95-98c) were rarer still in the
last seconds. Usually the favourite is bid at 99c and nobody offers it. So the edge is real but
thin: roughly +0.5-0.9c a contract, on maybe one window in six, for as many contracts as the
ask holds. Two ways it could be taken, both to be tested before any money:

1. *Take the ask* when one appears for the favourite at 99c in the last 30 s. The recorder's
   quotes already measure this every day (report section 2, "Could you buy it?").
2. *Rest a bid* for the favourite at 99c in the last 30 s, as a maker (no fee). The sellers into
   99c bids are exactly the trades the tape shows, but the line at 99c is long, and a seller who
   knows the price is about to turn is the one most likely to reach a late bid. That needs the
   market-making simulation (queue and all) pointed at this one quote.

Makers on the tape (guessed sides, so leaning toward zero) earned nothing at any time left, and
lost 0.65-1.0c in the last 10 s: those are mostly people resting long-shot bids at 1c.

**Both are now paper trading** (2026-11-18), on the same code as their backtests:

- *Late favourite* (`paper-late`, the app's "Late favourite"): `strategy.decide_late` buys 10
  contracts of the favourite when it's offered at 99c in the last 30 s (and the other side of
  the book agrees which side is the favourite), once per window. Since the evening of
  2026-11-18, on what the timing, scalping and stop studies found: from 45 s left, in orders of
  5 contracts (no fee at 99c), and sold if the favourite's bid falls to 80c (`late_exit`). The tape report's "Could you
  buy it?" runs the same function over the recorder's quotes: on the first day, 27 of 169 windows
  (16%), no losses yet, +0.9c a contract.
- *Late 99c bid* (`paper-maker-late`, "Late 99¢ bid"): `making.late_quotes` rests a 99c bid for
  10 contracts of the side the market already bids 98c+ for, in the last 30 s, at the back of the
  line, filled only by stream trades that get through it (the maker simulation). Replayed on the
  first ~150 stream windows (`polybtc-making`, "late favourite bid"): filled in 14 windows, 310
  contracts, +1.0c each, no losses, $3.10 in all. The line at 99c is long, so few sellers reach it.

Either way it's small: under a cent a contract, in a minority of windows, a few dollars a day at
10 contracts. A single loss costs about $1 a contract, so dozens of wins. The month of tape says
the losses come about 0.2-0.4% of the time; the paper accounts will say whether the windows we
can actually trade in are like that (the danger is that a 99c offer, or a sale that gets through
a long 99c line, comes from someone who knows the price is about to turn).

The general market maker, meanwhile, has enough windows to judge: over 139 replayed windows it
lost 1.53c ± 0.27c a contract (about $14 a window), beyond the noise. Quoting both sides around
our fair value doesn't work here.

### Chart indicators (2026-11-18)

`uv run polybtc-indicators` (the app's Research page, "Indicators") asks whether the usual
chart indicators know anything the market's price doesn't. For every 5- and 15-minute window of
the 30 days (24,863 check-day moments, every whole minute), it took what each side cost then and
16 indicators from what was known then:

- on BTC's official 1-second price: the distance to the price to beat, momentum over 10 s, 1
  minute, 5, 15 and 60 minutes, RSI(14), MACD(12, 26, 9), EMA(9) against EMA(21), the position
  in its Bollinger band and in its 15-minute range;
- on the market itself: its own move over the last minute, and net buying on the trade tape
  over the last minute and since the window opened;
- context: how the previous window ended, and how calm or wild BTC is against the last hour.

Each was added to a model of the market's own price (recalibrated, so the market's known biases
don't count as the indicator's), fitted on explore days and scored on check days.

**None helped.** On check days no indicator forecast better than the market by more than its
error bar: the largest gains were +0.12% ± 0.14% (15-minute momentum, 5m windows) and +0.05%
± 0.09% (distance to the line, 15m windows). All 16 together did no better (+0.02% ± 0.24% on
5m, -0.32% ± 0.54% on 15m). Traded through the paper trader's rule, every one lost or was noise
after the fee.

The faint pattern: on 5-minute windows the "overbought" indicators (RSI, 15-minute momentum,
the EMA cross, Bollinger, the range position) all leaned the same way on explore days, toward
reversal (after BTC runs up, Up is a little less likely than the market says), and stayed
slightly positive on check days. It's far too small to beat a 1.5-2.4c fee.

This fits "who moves first" (above): Polymarket's price moves about a second before the US
exchanges' prices reach us, so whatever their charts show is already in it. Indicators on BTC's
chart are not where an edge is.

### Scalping (2026-11-18)

`uv run polybtc-scalp` (the app's Research page, "Scalping") tests buying a contract and
selling it again before the window settles, every way the data allows. 519 rules in all:

- **What a round trip costs.** The spread is almost always 1c (median 1.0c, mean 1.2c, on both
  the recorder's quotes and a month of minute prices). Paying the taker fee both ways, a round
  trip costs about 5.8c at 30-70c, 4c at 10-30c or 70-90c, and 2c near the ends. That's the move
  a scalp needs, in its favour, before it makes anything.
- **Minute scalps, 30 days, about 10,000 windows** (buy at the ask, sell 1-5 minutes later at
  the bid or at a resting target of +2c or +5c): no signal at all loses 4-5c; following the
  market's last-minute move, fading it, the fair-value model against the price, BTC moving while
  the market didn't, Kalshi's price for the same bet, and the favourite's drift toward $1 all
  lost, the best of them about -2.5c a contract. 0 of 327 rules were surely positive on either
  half of the month.
- **Second scalps, the recorder's days (221 windows)** (enter a second after the signal, hold
  5-60 s): the market's last two seconds (followed or faded), BTC's live price on the exchanges,
  Kalshi's midpoint, the order book's lean, bursts of trades on the stream, and the live model
  against the price all lost 3.4-5.2c a contract. 0 of 192 surely positive.
- **Sweeps on the tape** (a taker order that moved the price 2c+ through several levels; its side
  is certain): the price came back 0.7-1.7c afterwards (93,807 sweeps of 100+ contracts, 13,014
  of 2,000+), about half of that just the next trade landing on the other side of the spread.
  Far less than a round trip.
- **Tiny orders in the tails.** The fee is rounded to the cent per order, so a 1-contract order
  at 95c or more (5c or less), and an order of up to 5 contracts at 99c (1c), pays nothing.
  Scalping 95-98c favourites in 1-contract orders still lost 0.7-1.4c a contract: the 1c spread
  is more than they move in a minute.
- **Making instead of taking** (resting both legs) is the market maker above: it lost 1.5c a
  contract over 139 windows, because its fills come just before the price moves against it.
  Resting the entry and taking the exit only adds a fee to that.

- **Stop-losses and risk:reward exits** (a stop 1-5c below the entry, sold as a taker, and a
  target 1, 2 or 3 times as far above) on every signal: 0 of 804 rules surely positive. With no
  signal at all, second by second, a round trip lost about 4.5c a contract whatever the stop and
  target: the win rate swung from 3% to 37%, the loss didn't move. That's what to expect when
  the price is already a fair forecast: a stop and a target reshape the wins and losses but
  can't change their average, and every stop that fires pays the fee. (On minute prices a stop
  is only checked once a minute and sells well past its level, so those results look worse.)

So **there's no scalping edge in these windows.** Every short-term signal tested is either
already in the price or too small to pay for the spread and the fee.

**Stop-losses on the bets that are held to settlement:**

- *The fair-value bet* (5c edge): a stop made it worse (-1.9c a contract held, -3.6c with a 5c
  stop, -2.3c with 20c), adding a fee and cutting off bets that would have come back.
- *The late favourite* (99c in the last 30 s, 30 days of the tape; the stop's sale arrives a
  second later and sells a cent under the trade then): a stop **doesn't raise the average but
  takes away the rare $1 loss.**

| Late favourite | Explore days | Check days | Lost $1 |
|---|---|---|---|
| no stop | +0.46c ± 0.17c | +0.73c ± 0.14c | 32 |
| stop at 90c | +0.44c ± 0.10c | +0.60c ± 0.10c | 0 |
| stop at 80c | +0.51c ± 0.10c | +0.66c ± 0.11c | 0 |
| stop at 50c | +0.46c ± 0.14c | +0.72c ± 0.11c | 1 |
| stop at 97c | +0.17c ± 0.08c | +0.48c ± 0.06c | 0 (but 1,307 winners sold) |

  A stop at 80c kept the edge, cut the spread of results by about 40%, and removed every full
  loss. Tight stops (95-97c) sell too many favourites that would have won. One useful by-product: the
late favourite (bought at 99c in the last 30 s) should buy in orders of 5 contracts or fewer,
which pay no fee at 99c, adding about 0.1c a contract to it.

### When to buy: minute, price, hour and day (2026-11-18)

`uv run polybtc-timing` (the app's Research page, "Timing") takes every purchase that could have
been made over the 30 days: each 5m and 15m window, each whole minute from one in to one before
the end, either side, at the price on offer plus the taker fee, held to settlement (139,408 of
them). It slices them by minutes left, price paid, hour of day and day of week (New York time),
and their combinations (minutes left x price, time of day x price, day of week x price, time of
day x part of the window), always saying which side was bought: buying both sides of a window
always loses the spread and the fees, so a slice of both says nothing.

- **No hour, day, minute or price makes ordinary buying pay.** Of 475 slices judged (200+
  purchases, 50+ windows each), 4 were surely positive on explore days and 2 on check days;
  luck alone would give about 11 a half. Hours that looked good on explore days didn't repeat
  (5m favourites at 11 am: +3.2c on explore, -1.7c on check). Favourites lose less than
  underdogs (long shots are overpriced), and everything loses less as the end nears and the fee
  shrinks, but nothing turns positive.
- **The one slice that held on both halves is the late favourite:** 15m windows, 1 minute left,
  priced 95-100c, +0.63c ± 0.36c (explore) and +0.59c ± 0.49c (check).
- **Inside the last minute** (the trade tape, each window's first trade at each price in each
  stretch), only **99c** pays, and it does from about **45 seconds** left down to the end, on
  both window lengths and both halves: +0.40c to +0.90c a contract. 98c and below don't.
- **It doesn't depend on when:** the 99c favourite in the last 30 s made +0.35c to +0.90c in
  every four-hour block of the day and on every day of the week (weakest: 5m on Mondays,
  +0.39c with 15 losses in 2,930). So it looks structural (the 99c ceiling), not a quirk of
  some hours.

### BTC's own price action (2026-11-19)

`uv run polybtc-btc download` saves two years of Coinbase's one-minute BTC-USD candles (Coinbase is
one of BRTI's exchanges; public, no account), and the hourly history job adds each new day.
`uv run polybtc-btc` (the app's Research page, "BTC price action") settles every 5- and 15-minute
window over those two years the way Polymarket does (the last minute's average against the
minute before the window opened; it agreed with Polymarket's real results in 95.3% of 10,380
windows), and asks what, known at the window's start, says which way it goes: every slot of the
day, hour x day of week, named moments (the US stock open and close, 8:30 and 10:00 data
releases, CME reopening, funding times, the UTC daily candle, the London open, weekends), the
last window's, hour's, 4 hours' and day's moves, candle shapes, volume, round $1,000 lines, and
all of it in one model. Explore: 2024-11-18 to 2026-03-19; check: 2026-03-20 to 2026-11-17.

- **Time doesn't lean.** Of 288 five-minute slots, 168 hour x weekday cells and 16 named moments,
  no more stood out than luck makes, and almost nothing on both halves. Two exceptions held on
  both: the 4-5 pm hour on 5-minute windows (Up 51.8% and 51.7%: under 2 points, against the
  ~3.5 points the fee and spread need at 50c) and the 7 pm 15-minute window (Up 44% and 43%, on
  a few hundred windows, one of 96 slots: what luck would give).
- **Most of what "predicts" a 5-minute window is the settlement rule.** After a big green 5-minute
  candle, Up wins 55% by minute averages but 45-48% on plain closing prices. An average trails a
  moving price, so a window that opens after a rise starts from a price below where BTC already
  is. Every candle pattern that "held" on 5-minute windows reverses on closing prices. The market
  knows this: it's the same lag as the feed (the feed is a one-minute average that trails BTC by about 30 s; see the README).
- **What's real: BTC snaps back after big moves.** On plain closing prices, after a 5-minute move
  of 2+ standard deviations, the next 5 minutes go the other way about 53% of the time; after a
  15-minute move that big, about 55% (check days: 55.3% up after a big drop, 45.7% after a big
  rise), and the same after a big hour. That survives the settlement rule on 15-minute windows.
- **How much BTC moves is very much a matter of time:** the average 5-minute move is about 6.5
  bp overnight (midnight to 6 am New York) and 12.7-13.9 bp from 9 to 11 am, twice as much.
- **All together**, one model called the next window right 55.0% of the time on check days (5m;
  59.9% when it leaned 5+ points) and 52.7% (15m), beyond the noise. **But Polymarket's prices
  already know it:** bought a minute in at the price on offer, after the fee, the model's trades
  lost 3.61c ± 1.10c a contract (5m, 6,234 trades) and 0.79c ± 2.13c (15m), and every single
  pattern tried on Polymarket lost or was noise. Grouped by the move before them, Polymarket's
  prices matched how often Up won, within the noise.

The lead left: the 15-minute snap-back (55/45 after a 2+ sd move, on two years and both halves).
On Polymarket's 30 days it can't be told apart from fair pricing (136 windows after a big drop:
priced Up at 48%, Up won 50% ± 9%), and at about 10 such windows a day, a paper test would need
a few months to say.

**It's paper trading since 2026-11-19** (`paper-snap`, the app's "15-min snap-back"):
`strategy.snap_move` measures the official feed's move over the 15 minutes before a 15m window
(in standard deviations of a 15-minute move, from its one-minute changes over the last day), and
`strategy.decide_snap` buys the other way in the window's first minute, Up after a drop (55%)
or Down after a rise (52.75%), only when that beats the price plus fee by 0.5c (about 52c or
less for Up, 50c for Down). The same rule on Polymarket's 15m history (`btc.snap_backtest`,
bought a minute in): 255 windows after a big move, 132 cheap enough to buy, won 41%, -0.7c ±
8.5c a contract: noise either way.

### More edges: hourly windows, the open, sister windows, and rewards (2026-11-19)

`uv run polybtc-edges` (the app's Research page, "More edges") looks where the other studies
didn't. Explore/check days as everywhere else; per contract after the fee, ± two standard errors.

- **Hourly windows** (743, 2026-10-19 to 11-18). The market forecasts better than the model on
  both halves (Brier 0.1552 vs 0.1561 explore, 0.1380 vs 0.1398 check). The paper trader's rule
  loses or is noise at every threshold (10c: +2.5c ± 6.2c explore, +4.4c ± 10.5c check, 59
  trades). The late favourite (first trade at 99c in the last 45 s, on the tape) is there too:
  274 of 274 won on explore days, +0.22c ± 1.55c on check days (one loss in 129), the same thin
  edge as on 5m/15m, with the same doubt about whether 99c could really be bought.
- **The opening seconds.** A window's price to beat is a 60-second average that trails BTC, so the
  fair chance at the open isn't 50%. If the first trades were slow to see that, the open would pay.
  They aren't: the first trade in the first 15 s forecasts better than the model at the start
  (5m Brier 0.2381 vs 0.2424 check; 15m 0.2468 vs 0.2485). Buying at the first trade when the model
  beats it by 10c: 5m +2.5c ± 4.1c (explore, 545) and +2.2c ± 5.9c (check, 272), within the noise,
  and optimistic, since the first trade may have been a sale into the bid. Lower thresholds lose.
- **Sister windows.** A 15-minute window's last 5 minutes end with a 5-minute window, and both
  settle on the same feed value. Turning the 5m price into a 15m chance (shifting by the gap
  between their prices to beat) adds 0.6% to the 15m price's log loss on check days (z +5.3 on
  explore): real, so the 15m lags the busier 5m a little, but far too small to trade (111 trades
  at 2c, +3.1c ± 7.6c). The 15m price adds nothing to the 5m.
- **Liquidity rewards on the daily window.** Polymarket US pays $400 a day for the BTC 1-day
  window (none on 5m, 15m or 1h), shared each second among the orders nearest the best prices
  (rules in `rewards.py`, from docs.polymarket.us/incentives/liquidity.md). On the first 3 minutes
  of recorded books, 1,000 contracts resting at each of the best bid and ask would have scored
  about $141 a day, about $980 tied up; 5,000 a side, $274. That's before the cost of being filled:
  an order at the best price is the first one a seller reaches. The taker fee (2.3c a contract at
  57c) keeps casual takers off, but in the first minutes the paper account was filled 6 times
  (1,402 contracts), mostly when the market moved through its price.

**The rewards account paper trades since 2026-11-19** (`paper-rewards`, the app's "Daily
rewards"): `making.reward_quotes` (`REWARD_MAKER_RULES`: 1,000 at the best bid and ask, up to
3,000 held either way, no quotes in the last 30 minutes or outside 10-90c) through the same fill
simulation as the market maker, and `rewards.RewardAccount` credits each second's share. The
recorder saves the daily book every second to data/DAY/rewards.jsonl, and the report's "recorded
books" column averages over all of it. The question it answers: do the rewards beat what the fills
lose? A few days will show the fill cost; whether it beats $100+ a day needs a couple of weeks.

**It doesn't (2026-11-21).** The first two daily windows settled at -$5,676 (1,895 fills, 328,048
contracts traded, $33 of rewards) and -$1,986 (1,022 fills, no rewards credited). Being filled at
the best prices of a market that runs for a whole day cost a hundred times what the rewards
paid, and that's with the stream showing only part of the trades. The rewards don't pay for
resting where it pays rewards. A third day lost $2,716 (1,714 fills, no rewards): $10,379 in
three days. **The account was stopped on 2026-11-22**: it places no orders and earns nothing; it
only settles the day it still holds.

### The AI: boosted trees on the market's own price (2026-11-19)

`uv run polybtc-ai` (`ai.py`; the app's Research page, "AI") learns the chance of Up from every
whole minute of every settled 5m and 15m window, from a minute in to a minute before the end:
71,936 moments of 10,680 windows (2026-10-19 to 11-18). It starts from the market's log-odds and
adds gradient-boosted trees (depth 3, learning rate 0.1, leaves of 500+ moments, half the moments
per tree), on 13 features: the market's price and spread, time left, the window's length, BTC
against the price to beat, the fair-value model against the market, BTC's moves over 10 s, 1, 5
and 15 minutes, calm (15-minute against 2-hour volatility), the market's own move over the last
minute, and trading pace (the last minute's tape volume against the window's average minute).
Trees can learn bends the straight-line indicator models couldn't (a bias only at some prices and
times left).

Unlike the other studies it isn't split once into explore and check days. It's judged
walk-forward: from day 15 on, each day is forecast by a model trained only on earlier days
(refit every 3 days), and the number of trees is chosen on the last 3 days of each training span.
Everything else, including the paper account's 2c threshold, was fixed before any result.

- **Forecasts** (17 unseen days, 2026-11-02 to 11-18, 6,449 windows): 0.10% ± 0.22% less log
  loss than the market; 5m +0.14% ± 0.23%, 15m +0.07% ± 0.35%; Brier 0.1417 against the
  market's 0.1418. It did a little better on 11 of the 17 days, but by so little that
  the total is within the noise.
- **Trades** (the paper trader's rule on its chance, first moment a window): 2c threshold +0.2c
  ± 2.8c a contract over 1,038 trades; 1c -0.2c ± 2.2c (1,677); 3c +1.4c ± 3.6c (636); 5c +2.4c ±
  7.3c (170). Noise at every threshold. An earlier run with raw tape volume instead of the pace
  gave -0.8c ± 2.8c at 2c: the sign flips with small changes, which is what noise looks like.
- **What the trees ask about most** in the model trained on all 31 days: calm (21% of the gain),
  the fair-value model against the market (16%), the 15-minute move (14%), the gap to the price to
  beat (11%) and the market's own price (10%). On noise trees still find something to split on;
  only the walk-forward record counts.

So the market's price still can't be beaten from these features, consistent with every study
above. **The AI paper trades since 2026-11-19** (`paper-ai`, the app's "AI"): the recorder
computes the same features each second (`ai.Live`, one `features` function for history and
live; a test checks they match) and buys 10 contracts, at most once a window, when the AI's
chance beats the price plus fee by 2c. The history job retrains it on each new day.

**Polymarket's live trade stream leaves out about 38% of the trades on its own tape.** On
2026-11-18 (190 windows, 26.6 million contracts on the tape), the stream's trades matched the
tape's exactly (time, price, size), but 10.1 million contracts never came through it: 22-53% of
each window's volume, median 35%. Checked on 2026-11-19:

- It isn't our code. A second connection, subscribed to trades alone, received exactly the
  recorder's trades (1,624 of 1,624 over 90 seconds), and every message holds a single trade.
- The tape isn't double-counting: only 1% of the missing prints have a twin (same price and
  size) the stream sent within 50 ms.
- The missing trades are ordinary trades on the order book: at the best bid or ask, or sweeping
  through it, with 2% between them, the same as the trades the stream sends.
- Whole orders go missing (all of an order's prints at once, or none), one here and one there,
  never in a run that would mean a dropped connection. More are missing at 10-90c (41-47% of
  volume) than near 0c or $1 (20%), and more of them swept the book (70% of the missing volume
  against 55% of what's sent): fast moves.

Polymarket's docs don't say why. Two consequences. The AI uses a ratio (trading pace) rather than
raw volume, since the stream and the tape agree on ratios. And **the simulated makers
(`paper-maker`, `paper-maker-late`, `paper-rewards`), which fill only from the stream's trades,
miss fills, mostly the ones in fast moves that cost a resting order most.** Their results are
optimistic: a real resting order would have been filled more often, and worse.

### How much of the late favourite is for sale, and would a faster maker win? (2026-11-19)

**The late favourite's size** (`tape.late_capacity`, in `uv run polybtc-tape`, the app's "Trade
tape"). The recorder's order books show what was really offered. Over 357 windows watched to their
end (26 hours), the paper account's rule (99c, last 45 s) found the favourite offered in 62 (17%,
about 56 a day), with real size: a median of 1,893 contracts at a time. At the tape's win rate
(99.66%) buying all of it would make about $810 a day. But the favourite **lost 2 of those 62**,
where 0.2 losses were expected: 2 or more happen by luck 1.9% of the time. Both were crashes from
98c to the 60s within seconds, 41-44 s before the end. Bought and held, the 62 lost 2.3c ± 4.5c a
contract (-$3,800 for everything offered); with the 80c stop, 1.2c ± 2.1c (the stop also sold two
favourites that went on to win). A likely reason: someone offering thousands of contracts at 99c
this late may see the price about to turn, unlike the tape's 99c trades, which are mostly sellers
into a 99c bid. Both losses came 30-45 s before the end; offers in the last 30 s (49 windows on
the recorded quotes) haven't lost yet. That is noted, not acted on: changing the rule after seeing
which windows lost would be fitting it to two data points. About 400 windows (a week) will tell
the tape's 0.34% loss rate from 3%.

**Would a faster maker win?** (`makerlab.whole_tape`, section 4 of `uv run polybtc-making`, the app's
"Market making"). The tape has every trade; the stream has true sides for the 62% it sends. Together
(2026-11-18, 220 windows the stream watched), **the real makers made +0.83c ± 0.61c a contract** held
to settlement, no fee: +1.38c ± 0.85c on the trades the stream sent and -0.07c ± 0.67c on the ones it
hid (sides guessed, right 68% of the time, so that row leans toward zero). So the stream flatters the
makers, as expected, but makers as a group still made money that day. Our replayed maker lost
1.2-1.8c a contract in every variant over 359 windows, so its fills are much worse than the average
maker's. Speed doesn't explain the gap: by how long the price had been still before a trade, the
fills right after a price move (78% of the volume, within 0.1 s) made +0.91c ± 0.74c, no worse than
calmer ones, and a maker that stepped aside for 0.1-5 s after every move would have kept 4-22% of
the volume at +0.07c to +0.81c a contract, never better than staying in. What separates the makers
who make money is more likely their place in the queue: resting at a price before it becomes the
best, where our maker joins the back of the line. One day of tape so far; the section grows with it.

### One window length at a time (2026-11-21)

At the owner's asking, everything now treats the 5-minute and 15-minute windows apart: each paper
account is two (one per length, each with its own $1,000), each report is made for one length,
and the AI has a model for each. Split this way, the live-model account had lost $364 over 982
5-minute trades but only $30 over 315 15-minute ones by 2026-11-21; the market maker lost on
both. The AI's two models, walk-forward: 5-minute +0.05% ± 0.21% against the market (16 unseen
days, 412 trades at 2c: -1.6c ± 4.5c), 15-minute +0.05% ± 0.29% (19 days, 327 trades: -1.4c ±
5.2c). No edge on either.

### A second late: the Kalshi-priced account and the late favourite (2026-11-23)

Every paper account that buys at the market's price used to fill at the price it saw, the same
second. Replaying each fill against the quotes the recorder saved in the seconds after it:

| Account | Trades | On paper | Price still there 1 s later | Paying what was there 1 s later |
|---|---|---|---|---|
| Live model, 5m | 1,359 | -3.7c ± 1.2c | 61% | -3.7c ± 1.2c |
| Live model, 15m | 431 | -2.8c ± 2.3c | 68% | -2.9c ± 2.3c |
| Kalshi-priced, 15m | 393 | +2.2c ± 2.3c | **17%** | **-0.8c ± 2.3c** |
| Late favourite (held, no stop), 5m | 283 | -2.2c ± 1.0c | 65% | -2.4c ± 1.5c |
| Late favourite (held, no stop), 15m | 85 | -1.4c ± 1.7c | 60% | -2.8c ± 2.8c |
| AI, 5m / 15m | 108 / 69 | -1.0c / +1.8c | 60% / 68% | -1.4c / +1.7c |
| Snap-back, 15m | 25 | -4.8c ± 10.2c | 68% | -4.5c ± 10.3c |

(± one standard error.) Only the Kalshi-priced account depends on the moment. When Kalshi's
bid is above Polymarket's price plus the fee, Polymarket is about to move: its midpoint moved
the bought side's way by +1.2c within a second, +2.6c within two and +3.1c ± 0.25c within five,
far beyond luck. So Kalshi does lead, but by less than a second, and other traders take the
gap. From the exchange times of the stream's trades: someone was buying the same side at a
*worse* price (proof our price had gone) within 0.1 s of the book the rule saw in 29% of its
trades, within 0.25 s in 52%, within 0.5 s in 64%; other takers bought up everything at our
price within 50 ms in 12%. The stream leaves out about 38% of trades, so the real numbers are
higher. Kalshi's order book answers in about 50 ms, so the recorder isn't comparing a stale
Polymarket price against a fresh Kalshi one. Winning that race would take reacting in well under
a tenth of a second against professional bots; a laptop bot that checks once a second can't.

The late favourite's 99c side lost 11 of 368 trades (9 of 283 on 5m, 2 of 85 on 15m), where a
month of the tape said 0.34% (about 1.3 expected). Its losses are far beyond luck: a 99c price
that is actually offered this late turns up in windows that aren't settled. The 80c stop sold
all 11 before the end, which kept the paper account to about -1.3c a contract on 5m (+0.6c on
15m). **Judged on 5m: it loses.** 15m: too few trades, the same pattern.

Since 2026-11-23 the paper accounts send orders that arrive a second later (`paper.Paper`,
`delay`), filling only at that price or better, and `polybtc-calibrate --recorded` reports the
Kalshi-priced rule both ways. The earlier fills are kept in each account's
`trades-instant.jsonl`.

### The live model against the market, second by second (2026-11-26)

`polybtc-calibrate --recorded` on 9 recorded days (2026-11-18 to 11-26), every 10 seconds of every
window, against the recorder's live quotes (Brier score, lower is better):

| | 5-minute (2,443 windows) | 15-minute (817 windows) |
|---|---|---|
| Market | **0.1614** | **0.1760** |
| Live model (exchange prices) | 0.1649 | 0.1794 |
| Feed model (the official index only) | 0.1680 | 0.1800 |

Reading BTC's live price from the exchanges helps, as the theory said, most of all in the last
minute (5m: 0.1126 against the feed model's 0.1242). But the market is ahead at every time left
on both lengths, and further ahead in the last minute (0.1031). Every model's trades lost, even
filled at the price seen (live model, 5c edge: -1.7c ± 1.9c on 5m, -3.4c ± 3.6c on 15m). On 5m the
live model is under-confident (when it said 75%, Up won 79%); adjusting for that on these days
would make a new model, to be judged on later days. The Kalshi-priced rule over the same days:
+3.7c ± 3.5c a contract filled at the price seen, +1.2c ± 4.7c (326 windows) with its order a
second late, and 2,035 orders found the price gone. Noise either way.

## The markets, and their twins

- **Polymarket US** runs BTC Up or Down windows of 5 minutes, 15 minutes, 1 hour and 1 day.
  Each settles on CF Benchmarks' BRTI index, averaged over the minute before the start and
  the minute before the end.
- **Kalshi's 15-minute BTC market (KXBTC15M) is the same bet.** Its rules use the same index,
  the same 60-print averages, the same quarter-hour windows and the same tie rule. Its
  starting prices matched Polymarket's to the cent in every window checked (see below).
  Kalshi trades far more: around 280,000 contracts in a single 15-minute window. Kalshi also
  lists hourly above/below markets on the same index.
- **Several markets end at the same second.** At each quarter hour a 15-minute and a 5-minute
  window end together, and at each hour the hourly one joins them, each with its own starting
  price.
- **Fees.** Polymarket US takers pay 0.095 x price x (1 - price) per contract at our volume
  (0.0695 at $250,000+ a month), and makers pay nothing. Kalshi takers pay 0.07 x price x
  (1 - price), rounded up to the cent per order, and makers pay nothing on this market.
- **Public data is delayed.** Polymarket's order book is cached 30 seconds (its best bid and
  ask aren't), and Kalshi's market endpoints are cached 5-15 seconds (its order book isn't).
  The live WebSockets of both need API keys.

## What other traders report

Most claims online come from people selling bots, and the independent accounts agree on a
few things:

- **Taking (buying at the offer) loses to fees and faster traders.** An 8-day, 176-trade bot
  log on Polymarket found momentum and late "sniping" (buying 93-97c favourites near the end)
  net negative: the rare loss erases dozens of small wins. Only buying both sides for under
  $1 made money, a little, and its risk was one side filling without the other
  ([DEV Community](https://dev.to/manja316/176-trades-on-polymarket-what-my-bot-actually-made-its-not-what-you-think-3iib)).
- **Late favourites roughly break even after fees.** On 1,071 Kalshi 15-minute windows,
  buying 80-99c favourites blind at set times returned between -1.9c and +0.3c a contract,
  within the noise. Positive results came only from hand-picked entries in the last minute,
  on small samples
  ([PredictionMarketsPicks](https://predictionmarketspicks.com/articles/kalshi-bitcoin-15-minute-last-60-seconds)).
- **Cheap long shots are overpriced, and makers do better than takers.** An academic study of
  about 300,000 Kalshi contracts found contracts under 10c win less often than their price
  implies, and that taking offers is worse value than making them
  ([Whelan, Bürgi and Deng](https://www.karlwhelan.com/?p=2402)).
- **Bot directories list cross-timeframe arbitrage** (5- against 15-minute markets) and
  cross-venue arbitrage as strategies people run
  ([polbots](https://polbots.com/bots/btc-15-minute)).

A second look (2026-11-19). Reddit blocks our search tool, so this is the rest of the web,
which mostly repeats the same ideas. Nearly all of it is about international polymarket.com,
which settles on Chainlink's price, against which people trade Binance's. Polymarket US settles on
a 60-second average of the CF Benchmarks index, with other fees, so those lag trades don't carry
over.

- **Multi-timeframe "confluence"**: the 1h window sets the trend, the 15m confirms it, and the 5m
  times the entry. 11,717 trades at a 77% win rate and an average price near 75c made $292 in
  all, which is break-even ([DEV Community](https://dev.to/lkto1m/my-polymarket-trading-bot-strategy-across-11717-trades-5m15m1h-framework-explained-3gbl)).
  We tested the same pieces (sister windows, momentum, the market's own move): nothing to trade.
- **Late favourites at 94-96c**: one trader's account of a 79.6% win rate and -$42,240, since
  one reversal erases many small wins
  ([Indie Hackers](https://www.indiehackers.com/post/building-a-stable-15-minute-trading-bot-for-polymarket-crypto-up-down-markets-563a14e882)).
  The same trap as the 99c offers above.
- **Big-win claims** ($111K in 23 days for one wallet, 86% ROI in a four-day backtest, 45% a
  week) come from people selling bots or courses, without verifiable live records
  ([DEV Community](https://dev.to/benjamin_cup/inside-a-polymarket-bot-how-slip-me-generated-111k-in-23-days-trading-5-minute-bitcoin-markets-5an1),
  [KuCoin](https://www.kucoin.com/news/flash/polymarket-bot-achieves-86-roi-in-backtesting)).
- **Who wins**: research notes describe professionals running latency-sensitive, market-neutral
  and market-making strategies, with retail traders supplying the liquidity
  ([Blockworks Research](https://app.blockworksresearch.com/unlocked/a-game-of-volatility)).
  That matches the maker study: real makers made money, and ours, a second behind, doesn't.
- **One idea not yet tested**: options-implied volatility (Deribit) as the model's volatility,
  instead of the feed's recent moves, mentioned in a research note on Kalshi's 15m markets
  ([notes](https://clawd-7k1.pages.dev/doc/projects__kalshi-crypto-scalping)).

## How the strategies were tested

Every test buys at the price that was really on offer (Up at its ask, Down at 1 minus the Up
bid), pays that venue's taker fee, and holds to settlement. History has prices once a minute:
Polymarket's best-ask-derived prices, and the last bid and ask of each minute on Kalshi. Days
are split as in the model calibration. Rules with a choice in them are chosen on the first two
thirds of the days ("explore") and judged on the last third ("check"). Standard errors are
clustered by window, because trades in one window aren't independent.

### Sure-profit pairs (no forecast)

Two markets that settle at the same second on the same index: buy Up on the lower starting
price and Down on the higher (or on the same one). Whatever BTC does, the pair pays at least
$1, and $2 if BTC ends between the two starting prices.

| Pair | Shared moments | Under $1 after fees | Over 1c | Median profit | First per pair bought | Profit each |
|---|---|---|---|---|---|---|
| Kalshi 15m vs Polymarket 15m (same bet) | 39,338 | 4,354 (11.1%) | 244 | 0.7c | 2,115 | +0.70c ± 0.07c |
| Kalshi 15m vs Polymarket 1h | 9,725 | 493 (5.1%) | 36 | 0.7c | 229 | +2.04c ± 1.56c |
| Kalshi 15m vs Polymarket 5m | 8,494 | 216 (2.5%) | 30 | 0.7c | 181 | +1.65c ± 1.31c |
| Polymarket 15m vs 5m | 9,966 | 36 (0.4%) | 20 | 1.6c | 29 | +6.60c ± 7.65c |
| Polymarket 15m vs 1h | 9,960 | 20 | 2 | 0.7c | 14 | (too few) |
| Polymarket 1h vs 5m | 2,500 | 5 | 1 | 0.7c | 5 | (too few) |

Where the Kalshi-Polymarket gaps are, by time left: 7-14 minutes 0.4% of moments, 3-7 minutes
4.4%, 1-3 minutes 32%, the last minute 70.5%. 4,067 of 4,354 had a leg at 90c or more. The
other 287, with both legs at 10-90c, had a median profit of 1.4c (the venues disagreed by
about 5c before fees).

How much could they hold? Polymarket's order book (up to 30 s stale, one day of it) showed a
median of 471 contracts at the best price for 90c+ favourites in the last 3 minutes, and about
245 at each side mid-window, with a 1c spread. Kalshi's best prices showed thousands. As a
rough ceiling: ~70 windows a day × ~300 contracts × ~0.6c ≈ $100-150 a day, if every gap
were caught with both legs filled at once. That isn't possible on public feeds alone, and
other bots compete for the same gaps.

### Trading rules

One contract per trade at the price on offer, after the taker fee:

| Rule | Explore | Check | Verdict |
|---|---|---|---|
| Late favourite 80-99c, 60 s left (Polymarket) | -1.90c ± 1.26c (1,881) | -1.92c ± 1.79c (964) | loses |
| Late favourite 90-99c, 60 s left (Polymarket) | -0.82c ± 1.16c | -1.64c ± 1.75c | loses |
| Late favourite 80-99c, 120 s left (Polymarket) | -1.26c ± 1.01c | -1.06c ± 1.32c | loses |
| Late favourite 80-99c, 60 s left (Kalshi) | -0.59c ± 2.23c (473) | +0.50c ± 3.45c (195) | breaks even |
| Late favourite 90-99c, 60 s left (Kalshi) | +0.45c ± 1.88c | -0.40c ± 3.38c | breaks even |
| Long shot under 10c, 60 s left | -0.86c ± 0.33c (4,971) | -0.89c ± 0.39c (3,006) | loses, clearly |
| Follow Kalshi's price on Polymarket (2c) | -0.04c ± 6.70c | +0.02c ± 9.66c | nothing |
| Follow Polymarket's price on Kalshi (2c) | +1.19c ± 5.54c | -0.40c ± 8.92c | nothing |
| Streak, follow (previous window's side) | -2.97c ± 1.43c | -4.10c ± 1.85c | loses |
| Streak, fade | -2.10c ± 1.39c | -2.24c ± 1.82c | loses |
| Time of day (hours picked on explore days) | +2.58c ± 3.18c | -2.38c ± 4.11c | didn't hold |
| Fair value model (5c edge) | -1.93c ± 1.23c | -2.84c ± 1.59c | loses |

Windows ended the same way as the one before 49.0% (15m) and 51.0% (5m) of the time: no
streaks.

### Buying at each price level

Every quoted moment, either side, by price, after the taker fee (cents per contract):

| Price | Polymarket 5m | Polymarket 15m | Kalshi 15m |
|---|---|---|---|
| 1-5c | -1.06 ± 0.24 | -1.08 ± 0.32 | -0.75 ± 0.64 |
| 5-10c | -1.54 ± 0.90 | -1.15 ± 1.31 | -0.94 ± 1.33 |
| 10-20c | -2.49 ± 1.12 | -1.14 ± 1.58 | -0.95 ± 1.64 |
| 20-35c | -2.96 ± 1.21 | -1.48 ± 1.68 | -0.90 ± 1.68 |
| 35-50c | -4.12 ± 1.23 | -2.17 ± 1.23 | -1.48 ± 1.24 |
| 50-65c | -2.11 ± 1.11 | -3.50 ± 1.08 | -2.98 ± 1.08 |
| 65-80c | -2.03 ± 1.22 | -3.39 ± 1.66 | -2.57 ± 1.66 |
| 80-90c | -1.74 ± 1.23 | -2.55 ± 1.68 | -1.95 ± 1.67 |
| 90-95c | -0.85 ± 1.12 | -1.14 ± 1.51 | -0.68 ± 1.41 |
| 95-99c | -0.40 ± 0.69 | -0.24 ± 0.86 | +0.41 ± 0.66 |

The long-shot bias is there: 1-5c sides cost 2-3c and won 0.9-2.0% of the time, losing about
a third of what was paid. But no price level pays a *taker*, because the fee plus the spread
is bigger than any mispricing. Selling long shots means being the maker on the other side.

### Makers against takers on Kalshi

Every trade on Kalshi's 15-minute BTC market on 2026-11-15 was settled: 96 windows, 374 million
contracts (about 35,000 trades a window). In each trade a taker bought a side and a maker,
whose order was resting, sold it. Kalshi's makers pay no fee on this market, and takers pay
0.07 x p x (1 - p).

| Taker paid | Contracts | Maker earned per contract | Taker earned, after fee |
|---|---|---|---|
| all prices | 373.8M | +0.11c ± 0.39c | -0.89c |
| 0-5c | 93.4M | -0.17c ± 1.52c | +0.12c |
| 5-20c | 36.0M | -1.63c ± 6.98c | +0.91c |
| 20-40c | 45.2M | -1.56c ± 6.81c | +0.11c |
| 40-60c | 60.9M | +0.11c ± 1.31c | -1.84c |
| 60-80c | 39.3M | +2.59c ± 6.71c | -4.08c |
| 80-95c | 33.8M | +1.85c ± 6.44c | -2.58c |
| 95-100c | 65.1M | +0.25c ± 1.97c | -0.32c |

In the last two minutes (121M contracts), makers earned +0.11c ± 0.22c; cheap long shots bought
then left makers +0.12c ± 0.47c.

**Makers as a group earned nothing to speak of, and takers lost about the fee.** Every price
level is within its noise. On aggregate the market is efficient: resting orders don't pay just
by being there, the spread they earn goes to traders who know more, and the fee is what makes
taking lose. A market-making strategy would need an edge of its own, like speed, or the other
venue's price, to stand a chance. One day is a small sample: `polybtc-research --trades 7`
would make it a week, at about 25 minutes a day to download.

### First live check (35 minutes of second-by-second data)

Over the recorder's first 35 minutes of reading both venues every second (2,098 seconds), a
Kalshi-Polymarket pair cost under $1 after fees in 25 seconds (1.2%). That was 23 separate
gaps, lasting **1 second typically and 3 at most**, with a median profit of 0.82c (11.1c at
most) and about 3,100 contracts on Kalshi's side. So the gaps are real, but much rarer and far
shorter-lived than minute prices suggested. Catching them needs live WebSocket feeds and fast
orders on both venues, not polling public data. A week of this data will say how often, when,
and how large.

## What it can't see yet

- **Order sizes.** Kalshi's book is deep (thousands of contracts at the best price). Whether
  Polymarket US offers more than a handful of contracts at its best price isn't known without
  its WebSocket.
- **Simultaneity.** Minute prices from two venues may be seconds apart. The recorder now reads
  both every second (Kalshi's uncached order book, Polymarket's uncached best prices), and
  `polybtc-calibrate --recorded` reports how often, and for how long, a pair really costs
  under $1. Even that is a second apart at best: a real arbitrage bot needs both venues'
  WebSockets, and accounts and API keys on both.
- **Execution.** Arbitrage is only riskless if both legs fill. One leg filling and the other
  not leaves an ordinary bet open.

## Next steps

1. **Let the recorder gather a week or two of second-by-second quotes from both venues**, then
   run `uv run polybtc-calibrate --recorded` and look at the Kalshi-priced paper account. That
   shows whether buying on Polymarket when Kalshi prices it higher pays at exact seconds:
   the test minute history can't do.
2. **Polymarket US API keys** (polymarket.us/developer) would add Polymarket's live WebSocket:
   the full live book with sizes, and every trade with its maker and taker side. That's
   needed to trade at all, and to test making markets on Polymarket, where makers pay no fee.
   (The cross-venue arbitrage would need trading on Kalshi too, which isn't possible here.)
3. **Market making only with an edge of its own.** Makers as a group earned nothing on Kalshi.
   The simulated Polymarket maker (above) quotes around Kalshi's live price, and its replay
   and paper account now measure whether that's enough. Watch the markouts: if fills keep
   losing value within seconds, the takers are faster or better informed than the fair value.
4. **Stop expecting edge from prediction.** The model is well calibrated, but these markets
   price BTC's path as well as it does, and taker fees take the rest.
5. **Watch the daily rewards account.** It's the first lead that isn't a forecast and isn't
   thin: $100+ a day of rewards if the book stays as it was, against fills whose cost is
   unknown. Give it a week of recording, then compare rewards with trading P&L on the Paper page
   and the report's "recorded books" column.
6. **Settle the late favourite's loss rate.** A week of recorded books (about 400 windows with a
   99c offer) shows whether the favourite really loses about 10 times as often as the tape says
   when it's offered. If it doesn't, there's up to ~$800 a day of size; if it does, drop it.
7. **A maker would need queue position, not speed.** Real makers made about +0.8c a contract on
   the one day with both tape and stream; stepping aside after moves didn't help. Worth testing
   only as a replay variant that rests early at prices behind the best and keeps its place, and
   judged on the tape (the stream hides the fills that hurt).
8. **Let the AI's record grow.** It retrains each night and its walk-forward record gains a day.
   It needs to beat the market beyond its error bar there before its paper account means
   anything. More recorded days would let it learn from what minute history doesn't have
   (exchange prices, Kalshi's book, the book's depth), once there are a few weeks of them.
