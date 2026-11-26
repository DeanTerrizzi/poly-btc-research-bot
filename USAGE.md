# Poly-BTC-Bot

A bot for Polymarket US's **BTC Up or Down** markets, which come in 5-minute and 15-minute
windows. Each window asks one question: will Bitcoin's price at the end be at least its price
at the start? Up and Down shares trade between 1 and 99 cents, and the winning side pays $1.

**It never places a real order.** It records market data, downloads history, tests whether its
fair-value model can beat the market's prices, and paper trades: simulated trades at the live
prices, to see what the model would make. Real trading comes only after paper trading makes
money after fees, and only when the owner asks for it.

![The Live page of the Poly BTC app](docs/app-live.png)

## The idea: fair value

At any moment we know BTC's price, the window's starting price, how much time is left, and how
much BTC has been moving lately. From those we can estimate the true chance the window ends Up.
If the market sells Up for less than that, after the fee, buying it is worth it on average.
It only works if the model forecasts better than the market's own prices do, and so far it
doesn't (see [What we've learned](#what-weve-learned)).

## How these markets work (checked against the live API, November 2026)

- **Prices are minute averages.** Each official price (a window's start price, and its
  settlement price) is the average of the 60 one-second prices of CF Benchmarks' BRTI
  bitcoin index in the minute before. A window's start price is the previous window's
  settlement price.
- **Polymarket's free BTC feed is that average**, updated every second. Its value one second
  before a window starts or ends *is* the official price, to the cent. Because it's a
  minute's average, it trails BTC's live price by about 30 seconds.
- **Fees** (takers only, meaning orders that fill right away): 0.095 x contracts x price x
  (1 - price) at our volume, which comes to about 2.4 cents a contract at 50 cents. Makers
  (orders left resting on the book) pay nothing.
- **Public data needs no account**, but the public order book is cached for 30 seconds. The
  market's live best bid and ask aren't cached, so the recorder reads those every second.
- **BTC's live price** comes from four of the exchanges BRTI is built from: Coinbase,
  Kraken, Crypto.com and Bitstamp, all free with no account. The bot takes the median of
  the first three, which stream their prices (Bitstamp is read once a second and runs a second
  or two late, so it's only a backup). The feed tells us exactly what BRTI averaged over each past minute, so every
  second the bot checks its own estimate against that and corrects the small steady gap
  (about $3.66 on the first day).
- **History:** Polymarket keeps about 30 days of the BTC feed and about 4 weeks of past
  windows, so the bot downloads its own copy every hour.

## Setup

You need [uv](https://docs.astral.sh/uv/), which is already installed on this Mac. In VS Code's
terminal (Terminal > New Terminal), in this folder:

```
uv sync
```

## The app

**Poly BTC** is the dashboard: a dark Mac app showing everything the bot records, as it
happens. Open it from your Applications folder (or Launchpad or Spotlight), and drag it to the
Dock to keep it there. To put it back in Applications, for example after moving the project
folder, run:

```
uv run polybtc-app --install
```

`uv run polybtc-app` opens it from the terminal too, and `uv run polybtc-app --browser`
opens it in your web browser instead. Closing it doesn't stop the recording. The background
service does that.

| Page | What it shows |
|---|---|
| **Live** (⌘1) | BTC's live price, the open window with a countdown, the price to beat, the model's chance of Up against the market's quote, live charts of both, and what buying each side would be worth after the fee. Below that, the exchanges, the live price's accuracy, and the paper account. |
| **Paper trading** (⌘2) | The simulated accounts: equity, profit and loss, win rate, the trading rule, and every trade. |
| **Windows** (⌘3) | Every settled window the recorder saw: start and end prices, the outcome, and what the market and the model said a minute before the end. Click one for its charts. |
| **Research** (⌘4) | **Strategies**: every strategy tested, the sure-profit pairs, and what each price level returned. **AI**: the AI's walk-forward record against the market, day by day, and what its trees ask about. **Model**: the fair-value model's calibration. **Recorded**: the live model and the live pair checks on the recorder's data. One button makes a report again. |
| **System** (⌘5) | Whether the background jobs are running, buttons to restart them, data on disk, exchange connections, recent events and the logs. |

**5-minute or 15-minute, never both.** The switch at the top of the window picks which windows
the whole app shows: the Live page's window, each paper account (each window length is its own
account, with its own balance), the Windows list, and every Research report (each made for one
window length). The app remembers your choice. Two things belong to neither and show under both:
the daily rewards account (the 1-day window) and the hourly windows in "More edges". The
Kalshi-priced and snap-back accounts, and everything about Kalshi, are 15-minute only.

Colors mean one thing everywhere: **▲ Up is blue, ▼ Down is orange** (always with the arrow
and the word), the model is green-teal, the market is light gray, and profit and loss are green
and red with a + or − sign.

## Strategy research

```
uv run polybtc-research
```

This tests many ways of trading these markets on the downloaded history, with the same honest
accounting every time: the price really on offer, plus the venue's fee. It covers favourites,
long shots, late buying, streaks, time of day, following Kalshi's price, the model, and
"sure-profit pairs" between markets that settle together. `--trades 3` first downloads
Kalshi's last 3 days of trades, to see whether makers or takers make money. The findings are
written up in [docs/STRATEGIES.md](docs/STRATEGIES.md), and the app's Research page shows
the latest run.

**In short: no way of *taking* a side has made money after fees.** Kalshi lists the exact
same 15-minute bet, and the two venues together sometimes cost less than $1, but trading that
needs Kalshi, and this project trades on Polymarket only. The best Polymarket-only lead is buying
on Polymarket when Kalshi's buyers pay more for the same side: about +0.5c a contract on
history, within the noise. A second paper account tests it live.

## Market making

```
uv run polybtc-making
```

A market maker rests its own bid and ask and waits for others to trade with them. Makers pay no
fee on Polymarket US, so it keeps the gap between its prices and the fair value, unless the
traders who fill it know better. The rule (`making.py`) keeps a bid and an ask at least 1¢ either
side of the fair value: Kalshi's midpoint for the 15-minute window, the live model for the
5-minute one. It holds at most 50 contracts either way.

It's simulated, filled only by real trades from Polymarket's live stream that would have
reached its order after everyone already waiting at that price. The recorder runs it live as a
third paper account ("Market maker" on the Paper page; needs API keys). `polybtc-making` replays
every recorded second through the same code for several variants. It also checks what
Polymarket's real makers made on every recorded trade. The app's Research page shows it under
"Market making". There are no liquidity rewards on the 5- and 15-minute BTC windows (see
docs/STRATEGIES.md). It needs a few days of recording before its numbers mean anything.

## Chart indicators

```
uv run polybtc-indicators
```

Tests whether chart indicators (momentum, RSI, MACD, EMA crosses, Bollinger bands, the range,
the market's own move, buying and selling on the trade tape) predict Up or Down better than the
market's own price, on a month of windows, fitted on the first two thirds of days and judged on
the rest. None did, alone or together, and none made money after the fee. The app's Research
page shows it under "Indicators"; details are in docs/STRATEGIES.md.

## BTC's own price action

```
uv run polybtc-btc download     two years of Coinbase's one-minute candles (once; then hourly)
uv run polybtc-btc              the report
```

Settles every 5- and 15-minute window of the last two years as Polymarket does, and tests what
says which way BTC goes: time of day, day of week, market moments, the last moves, candles,
volume and round numbers. Time doesn't lean; candle "signals" on 5-minute windows come from the
minute averages the windows settle on, not from BTC; what's real is a snap-back after big moves,
strongest on 15-minute windows. Polymarket's prices already reflect what could be checked. The
app's Research page shows it under "BTC price action"; details are in docs/STRATEGIES.md. The
snap-back is now a paper account ("15-min snap-back"): it needs a few months to say anything.

## More edges

```
uv run polybtc-edges            the report (about 2 minutes)
```

Looks where the other studies didn't: the hourly windows, a window's opening seconds (is the
first trade slow to price the lag of the starting price?), the 5- and 15-minute windows that end
together (does one's price say something the other's doesn't?), and the liquidity rewards
Polymarket US pays on the BTC 1-day window. The first three found nothing tradeable. The rewards
might be worth something: $400 a day is shared among the orders resting at the best prices, and
1,000 contracts a side would have scored about $140 a day on the first recorded books, before
the cost of being filled. The app's Research page shows it under "More edges"; details are in
docs/STRATEGIES.md.

## The AI

```
uv run polybtc-ai               train it on every day and save its report (about a minute)
uv run polybtc-ai --if-new      the same, only if there's a day it hasn't learned from
```

A model that learns from every settled window when a side is cheaper than its real chance.
At every whole minute of every 5- and 15-minute window in the history, it notes what was known
then (what the market charged, where BTC stood against the price to beat, how BTC and the
market had just moved, how busy trading was on the trade tape) and how the window ended. It
starts from the market's own price, the best forecast found so far, and learns small
corrections with **decision trees** (gradient boosting: many small trees of yes-or-no
questions, each fixing a little of what the ones before missed).

It's judged **walk-forward**: each day is forecast by a model trained only on the days before
it, so the scores are what it would really have done. The hourly history job retrains it
whenever a new day is complete (one model per length, `data/ai/model-5m.json` and
`model-15m.json`), and the recorder trades the new model
within a minute as the **AI** paper account: it buys 10 contracts when its chance beats the
price plus the fee by 2c, from a minute into a window to a minute before the end.

First run (2026-11-19, 17 days it hadn't seen): it forecast **no better than the market**
(0.10% ± 0.22% less log loss), and trading on it was noise (+0.2c ± 2.8c a contract over 1,038
trades). Every earlier study found the same. What it adds is that it keeps re-checking by
itself as days pass. The app's Research page shows its record under "AI", day by day.

## When to buy

```
uv run polybtc-timing
```

Every purchase that could have been made over the month (each minute of each window, either
side, at the price on offer, after the fee), sliced by when in the window, the price, the hour of
day and the day of week. No hour, day, minute or price makes ordinary buying pay; the only thing
that held up is the late favourite at 99¢, from about 45 seconds left, at every hour and on every
day. The app's Research page shows it under "Timing", with heat maps.

## Scalping

```
uv run polybtc-scalp
```

Tests buying a contract and selling it again before the window settles: on a month of minute
prices, on the recorder's second-by-second quotes, and after big orders on the trade tape, with
many entry signals, holding times and exits (519 rules). A round trip costs the spread plus the
taker fee twice (about 2-6¢), and nothing tested predicted a move big enough: none made money.
Stop-losses and risk:reward exits don't change that (they move the win rate, not the average),
but a stop at 80¢ on the late favourite keeps its edge and removes its rare $1 losses.
The app's Research page shows it under "Scalping"; details are in docs/STRATEGIES.md.

## The trade tape

```
uv run polybtc-tape download     fetch every BTC trade Polymarket US has published (once)
uv run polybtc-tape              the report
```

Polymarket US publishes every trade on the exchange, a file a day. The download keeps the BTC
windows' trades (about 2 million a day; 15 seconds and 10 MB a day), and the hourly history job
adds each new day after that. The report looks at what minute prices can't: a window's last
seconds. In short, a favourite priced at 99¢ in the last 30 seconds won more often than its
price says (+0.5-0.9¢ a contract over a month of windows), but it's rarely offered at that price,
so the edge is small. The app's Research page shows it under "Trade tape"; details are in
docs/STRATEGIES.md.

Two paper accounts test it live. **Late favourite** buys the favourite when it's offered at 99¢
in a window's last 45 seconds, in orders of 5 contracts (which pay no fee at 99¢), and sells if
the favourite's bid falls to 80¢ before the end. **Late 99¢ bid** rests a 99¢ bid for the favourite instead and waits
for a seller, simulated through the queue like the market maker (needs API keys).

## Paper trading

The recorder runs eight paper accounts, all trading on Polymarket only. Each one trades the
5-minute and the 15-minute windows as two separate accounts, each starting with $1,000, in
`data/<account>/5m/` and `data/<account>/15m/` (the trades from before 2026-11-21, when each
account was one, were sorted into the two by window length; the old file is kept as
`trades-before-split.jsonl`). **Live model** is
described here. **Kalshi's price** buys on Polymarket's 15-minute window when Kalshi's buyers
pay at least 0.5c more for the same side of the same bet than Polymarket's price plus its fee
(see docs/STRATEGIES.md). **Market maker** rests bids and asks instead of buying at the
market's price (see "Market making" above). **Late favourite** and **Late 99¢ bid** try the
late-favourite edge (see "The trade tape"). **15-min snap-back** buys against a big move at a
15-minute window's start (see "BTC's own price action"). **Daily rewards** rests 1,000
contracts at the best bid and ask of the BTC 1-day window and is credited the liquidity rewards
they'd have earned, against what its fills make or lose (see "More edges"; needs API keys).
It was stopped on 2026-11-22, after losing $10,379 to fills in three days for $33 of rewards:
it places no orders now, and its record stays on the Paper page. On 2026-11-23 two more were
judged: **Kalshi's price** (its profit came from prices gone within a second) and **Late
favourite** on the 5-minute windows (the 99¢ favourite lost 3% of the time, not 0.3%). Both
keep running, with second-late orders.
**AI** buys when the AI's learned chance beats the price plus the fee by 2c (see "The AI";
needs API keys). The app's Paper page switches between them.

The live-model account: It's simulated: there's no
account and no key, so it can't place an order. Every second, for each open window, it
compares the model's chance of each side with what that side costs. If buying one side is
worth more than **5¢ a contract after the fee**, it "buys" **10 contracts** at the live best
price, at most once per window and never in the last 10 seconds, and holds them until the
window settles. It only trades once the live price has been checked against the official
index for two minutes. The rule is the same one the backtests use (`strategy.py`), so the
results compare.

**Orders arrive a second late.** Since 2026-11-23 every account that buys at the market's
price sends a simulated order when its rule says buy, and the order reaches the market a
second later (the shortest delay the recorder can check, since it reads prices once a second).
It fills only if the price then is no worse than the one the rule saw, and is "missed"
otherwise (the rule may try again). A stop-loss sale also goes out a second late, at whatever
the bid is then. Before that, accounts filled at the price they saw, that same second, and the
Kalshi-priced account looked profitable only because of it (see docs/STRATEGIES.md). Those
earlier fills are kept in each account's `trades-instant.jsonl`, and the Paper page shows their
total. Still not checked: the number of contracts waiting at the price. Treat a profit as a
reason to look closer, not as money. Its trades are in `data/paper/<length>/trades.jsonl`.

## Polymarket API keys

With Polymarket US API keys the recorder uses Polymarket's live WebSocket: order books and best
prices as they change (the public ones are up to 30 seconds old), with sizes, and every trade
with its maker's and taker's side. The keys are used only to **read**. Nothing in this project
places orders.

1. In VS Code, create a file named `.env` in the project folder (next to `pyproject.toml`)
   with your key ID and secret, as in `.env.example`:
   ```
   POLYMARKET_US_KEY_ID=your-key-id
   POLYMARKET_US_SECRET_KEY=your-secret-key
   ```
   Git ignores `.env`, so it's never committed. Run `chmod 600 .env` so only you can read it.
2. Check that they work. This shows your balance and positions, and tests the live stream:
   ```
   uv run polybtc-account check
   ```
3. Restart the recorder so it uses the stream: `uv run polybtc-service install`.

The System page in the app shows whether the stream is connected. New trades go to
`trades.jsonl` in each day's folder.

Every report command makes one report per window length (`data/reports/<name>-5m-latest.json`
and `-15m-`), or just one with `--length 5m` or `--length 15m`. For example:

```
uv run polybtc-research --length 15m
```

## Running it automatically

```
uv run polybtc-service install
```

After that, whenever the Mac is on and you're logged in, two things run by themselves:

- **The recorder** saves market data and BTC's live exchange prices every second, and
  restarts if it ever stops. While the Mac sleeps it pauses. When the Mac wakes it
  reconnects to the exchanges and fills in the feed prices it missed.
- **The history download** runs every hour, saving any finished day it doesn't have yet.
  When there's a new day of windows or trades, it also retrains the AI (a minute or two).

Other commands:

| Command | What it does |
|---|---|
| `uv run polybtc-service status` | Is it running? What has it saved today? |
| `uv run polybtc-service log` | The recorder's latest lines |
| `uv run polybtc-service install` | Run again after changing the code, to restart with it |
| `uv run polybtc-service uninstall` | Stop it and remove it |

To watch the recorder live: `tail -f data/logs/record.log` (Ctrl+C stops watching; the
recorder keeps going).

## Testing the model

```
uv run polybtc-calibrate
```

This scores the model on every downloaded window, at every whole minute, and prints a report
(also saved in `data/reports/`):

- **Brier score**: the average of (forecast - result)², where the result is 1 if Up won and
  0 if Down won. Lower is better. Always saying 50% scores 0.25. The market's own prices are
  scored the same way, and the model has to beat them to be worth trading.
- **Calibration**: when the model said 70%, did Up win about 70% of the time?
- **Trades**: what buying the side the model thought was cheap would have made, after fees.

The days are split: the first two thirds for choosing between model versions, and the last
third to check the choice holds on days it wasn't chosen on.

```
uv run polybtc-calibrate --recorded
```

This tests the **live model** (the one using exchange prices) on the days the recorder saved,
against the market's actual quotes at each moment, every 10 seconds. It needs a week or two
of recording to say much. It shows the same scores, plus how close our live estimate stays
to BRTI.

## What the recorder shows

If you run it by hand (`uv run polybtc-record`) or read its log, it prints a status line for
each open window:

```
06:32:42 UTC  BTC live 64,622.69 (4 exchanges, +-1.5)  1-min avg 64,593.12  volatility 4.0 $/sqrt(s)
   5m  2:17 left  to beat 64,623.40 (-30.28)  fair Up 0.49 (live)  quote 0.47/0.48  up -1.1c  down -4.7c
```

- **BTC live**: BTC's price now, from the exchanges, and how far off it tends to be (+-).
- **1-min avg**: Polymarket's BTC feed, the average of the last minute, which trails the
  live price by about 30 seconds.
- **to beat**: the window's start price, and how far the feed is above (+) or below (-) it.
- **fair Up**: the model's chance the window ends Up: "(live)" when it's using the
  exchanges' prices, "(feed)" when they aren't available.
- **quote**: the market's best bid and ask for Up.
- **up / down**: what buying one contract of that side would be worth after the fee, in
  cents, if the model were right. So far the market forecasts better than the model, so
  don't act on these.

What it saves, one folder per UTC day in `data/`:

| File | What |
|---|---|
| `index.jsonl` | Polymarket's BTC feed, every second |
| `quotes.jsonl` | each open market's best bid and ask, whenever they change |
| `books.jsonl` | each market's order book (15 levels a side), every 5 seconds when changed |
| `windows.jsonl` | each window's start price, settlement price and outcome |
| `spot.jsonl` | BTC's best bid and ask on each exchange, and the estimate, every second |
| `fair.jsonl` | each open window's fair chance of Up (live and feed-only models) beside the quote, every second |
| `kalshi.jsonl` | Kalshi's identical 15-minute market: best bid and ask with sizes, whenever they change |
| `rewards.jsonl` | The BTC 1-day window's book each second (top 8 levels a side), whether that second paid rewards, and the paper rewards account's share of each side (needs API keys) |
| `trades.jsonl` | every Polymarket trade on the open windows, with maker and taker sides (needs API keys) |

Outside the day folders, `data/live.json` is a snapshot of the current second for the app,
and `data/paper/` holds the paper trades.
| `events.jsonl` | starts, stops and errors |

History lives in `data/history/`: the feed, the 5- and 15-minute windows, the hourly windows,
Kalshi's 15-minute markets, and (after `polybtc-research --trades`) Kalshi's trades.

## What we've learned

See the latest report in `data/reports/`. The first full run (2026-11-18) covered 30 days,
Oct 19 to Nov 17: 7,526 five-minute and 2,806 fifteen-minute windows, and 69,032 forecasts
with market prices to compare.

1. The model's first version had a real bug: it treated Polymarket's feed as BTC's live
   price and averaged it again. Fixed: the feed already is the settlement average. It
   matched the official price to the cent 20,789 times out of 20,789.
2. Because the feed trails BTC by about 30 seconds, a model that uses only the feed is late.
   Reading BTC's recent moves off the feed's second-by-second changes recovers some of that:
   the 5-minute Brier score went from 0.157 to 0.140.
3. The model is now well calibrated. When it says 97%, Up wins 97% of the time, and when it
   says 15%, Up wins 15%.
4. But **the market's prices forecast better still**, at every time left (5-minute windows:
   0.135 against the model's 0.140). Traders are evidently watching BTC's live price on
   exchanges.
5. So **no version of the model makes money**: buying the side it thought cheap lost about
   1.5 to 4 cents a trade after fees, on the days used for choosing and on the days held
   back for checking.

| Brier score (lower is better) | 5m explore | 5m check | 15m explore | 15m check |
|---|---|---|---|---|
| market | 0.1346 | 0.1283 | 0.1567 | 0.1436 |
| model (recover-2h) | 0.1399 | 0.1353 | 0.1592 | 0.1457 |

Next, the bot started reading BTC's live price from the exchanges (2026-11-18). Two things to
know before judging it:

- **In theory it helps less than you'd think.** If BTC moved purely at random, the feed's
  second-by-second changes would already give away almost all of its live price, all but
  about 4 seconds' worth. So the live price helps mostly in a window's last minute. In a
  simulation it cut forecast error by about a third with 30 seconds left, and changed little
  before that.
- **So if it beats the market, that's real information**: BTC isn't moving purely at
  random, or traders see other venues first. The recorded days, with quotes exact to the
  second, will show this. Run `uv run polybtc-calibrate --recorded` after a week or two.

## Tests

```
uv run pytest
uv run ruff check .
```

## Staying up around the clock

The recorder restarts by itself if it ever stops, reconnects to every source after a dropped
connection, and catches up the BTC index after the Mac sleeps. While it runs it also keeps the
Mac awake whenever it's plugged in (macOS's `caffeinate -s`). On battery the Mac may still sleep,
to save the charge, and closing a laptop's lid always puts it to sleep. Nothing is recorded while
the Mac sleeps or the internet is down, apart from the index, which is filled in afterwards.

## Plan

1. **Record** market data. *(done, runs by itself)*
2. **Calibrate** the model on history. *(done: no edge yet)*
3. **Live BTC price** from the exchanges. *(recording since 2026-11-18)*
4. **Paper trading** with the same rule as the backtests. *(running since 2026-11-18; losing,
   as the research predicts)*
5. **The app** to watch it all. *(done)*
6. **Strategy research.** *(done: see docs/STRATEGIES.md)* Next: a week or two of live,
   second-by-second Kalshi and Polymarket quotes to test the cross-venue pairs, then decide
   on Kalshi and Polymarket accounts and API keys.
7. **The AI** learning from every window, retrained each night. *(running since 2026-11-19;
   no edge yet)* Its walk-forward record grows by a day each night.
8. **Live trading**, only after paper trading shows a profit after fees, and only when asked.
