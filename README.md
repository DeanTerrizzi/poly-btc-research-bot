# Poly BTC: can a model beat a Bitcoin prediction market?

[![Tests](https://github.com/DeanTerrizzi/poly-btc-research-bot/actions/workflows/tests.yml/badge.svg)](https://github.com/DeanTerrizzi/poly-btc-research-bot/actions/workflows/tests.yml)

A research and paper-trading system for Polymarket US's Bitcoin "Up or Down" markets, which
settle every 5 and 15 minutes. It records the markets second by second, tests trading
strategies on what it records, and runs them as simulated accounts. It never places a real
order.

**Built by Dean Terrizzi with Claude Code** (see [How it was built](#how-it-was-built)).

![The Live page: the open 15-minute window, BTC against the price to beat, the model's chance against the market's, and the paper accounts](docs/screenshots/live-15m.png)

## At a glance

| | |
|---|---|
| **What it does** | Records every second of every window, models the chance that BTC ends up or down, tests strategies on a month of history, and runs the promising ones as paper accounts |
| **Stack** | Python 3.12, httpx, websockets, FastAPI, pywebview; vanilla JavaScript front end with no build step; macOS launchd for the background jobs |
| **Size** | About 13,400 lines of Python, 3,500 of JavaScript, CSS and HTML, and 4,700 of tests (280 tests) |
| **Data** | Polymarket, the official BTC index, four exchanges and Kalshi, read every second (about 0.5 GB a day), plus a month of history: about 11,500 settled windows and over 27 million trades |
| **Result** | No strategy beat the market after fees, and the system shows why, with numbers. The market's own prices forecast better than every model, and the one real signal found plays out in under a second |

## The question

Every 5 and 15 minutes, Polymarket US opens a market on whether BTC will end the window higher
than it started. Each side trades between 1¢ and 99¢ and pays $1 if it wins, so its price is
the market's estimate of the chance. Takers pay a fee of up to about 2.4¢ a contract. The
project asks whether a model of BTC's price, or any other rule, can find prices that are wrong
by more than that fee.

## Architecture

```mermaid
flowchart LR
    subgraph sources["Live and historical sources"]
        PM["Polymarket US<br/>REST + signed WebSocket"]
        IDX["Official BTC index<br/>1-second feed"]
        EXC["Coinbase · Kraken · Crypto.com<br/>WebSockets, Bitstamp REST"]
        KAL["Kalshi public API<br/>(the same bet)"]
        TAPE["Daily trade tape<br/>~420 MB a day"]
    end
    subgraph jobs["Background jobs (launchd)"]
        REC["Recorder<br/>every second"]
        HIST["History download<br/>every hour"]
    end
    subgraph core["Shared core"]
        FV["Fair-value models<br/>and live nowcast"]
        STRAT["strategy.py<br/>one trading rule"]
        PAPER["Paper accounts<br/>simulated orders"]
        AI["Boosted-tree model<br/>retrained nightly"]
    end
    FILES[("JSON-lines day files")]
    RESEARCH["10 research commands<br/>reports as JSON + text"]
    APP["Desktop app<br/>FastAPI + vanilla JS"]

    PM & IDX & EXC & KAL --> REC
    PM & IDX & KAL & TAPE --> HIST
    REC --> FV --> STRAT --> PAPER
    AI --> STRAT
    REC & HIST --> FILES
    FILES --> RESEARCH & AI
    FILES & RESEARCH --> APP
```

- **The recorder** (`recorder.py`) runs once a second under launchd, restarting if it stops.
  It reads each open market (from Polymarket's authenticated WebSocket, falling back to REST),
  the official index, four exchanges' live BTC prices and Kalshi's matching market. It writes
  everything to append-only day files, then runs the paper accounts and writes a snapshot for
  the app. A failure in one source is logged and the step carries on.
- **The history job** (`history.py`) keeps a copy of what Polymarket deletes after about 30
  days: every second of the index, every window with its minute prices, Kalshi's matching
  markets and Polymarket's public trade tape. It writes each day whole (temp file and rename),
  so a file that exists is complete.
- **One strategy module** (`strategy.py`) decides every trade, whether in a backtest or a paper
  account, so the two can be compared.
- **Ten research commands** (`polybtc-research`, `-tape`, `-making`, `-timing`, `-ai`, ...)
  each answer one question on the same data, and save a JSON report that the app draws.
- **The app** (`app/`) is a local FastAPI server in a native macOS window, with live pages,
  the paper accounts, every settled window and the research reports.

## Key technical decisions

**1. Reverse-engineer the settlement price before modelling it.** The obvious model treats
Polymarket's BTC feed as the live price. Checking every window showed the feed is a 60-second
average of the index, and that each window settles on exactly the feed's value one second
before its end: 23,093 of 23,093 checks matched to the cent. So the model forecasts that one
number. It also knows the feed lags BTC by about 30 seconds, and recovers the live price from
four exchanges' WebSockets (`spot.py`, `nowcast.py`), corrected against the official index
each second.

**2. Judge models on data they haven't seen.** Days are split into "explore" (the first two
thirds, for choosing) and "check" (the rest, for confirming). The AI is judged walk-forward,
each day forecast by a model trained only on the days before it. Standard errors are clustered
by window. A model tuned on days already seen counts as a new model, judged only on later days.
This is why the project can say "no edge" with confidence, rather than reporting a lucky
backtest.

**3. Make simulated fills honest, then measure how honest.** The paper accounts first filled
at the price they saw. One of them, which priced Polymarket against Kalshi's identical market,
showed a profit (+2.2¢ ± 2.3¢ a contract over 393 trades). Replaying every fill against the
next second's recorded prices showed why: its price was still there one second later in only
17% of trades (60–68% for every other account), and paying what was there turned the profit
into a loss (−0.8¢). The exchange's own trade timestamps showed other traders taking the price
within a quarter of a second. Paper orders now arrive a second late and fill only at that price
or better (`paper.py`), and the earlier fills are kept apart.

**4. Fix data gaps at the source, and prove whose gap it is.** Two examples:
- The recorder captured only 55–95% of seconds, depending on the hour. Timing each step showed
  the index endpoint takes 0.7–1 s whatever is asked, pushing steps past the next second. It
  now reads the index in a background thread (`feed.py`), and the recorder captures 99.8% of
  seconds.
- The live trade stream carried only about 62% of the volume on the public tape. Opening a
  second, independent connection received exactly the same trades, which showed the loss is on
  the exchange's side, not a parsing bug. The analyses that use the stream's trades account for
  it.

**5. Keep the system safe by construction.** No code places orders. The API keys sit in a
git-ignored `.env`, checked for file permissions, and sign read-only requests (Ed25519). Both
background jobs hold lock files, so a second copy started by hand exits instead of writing the
same files. Snapshots and history files are written atomically. After the laptop sleeps, the recorder catches up a day of index
seconds on waking.

**6. Keep dependencies small.** The machine learning (logistic regression, and gradient-boosted
trees with histogram splits) is pure Python, with no numpy. Tests check the trees' live
features equal the history features, so the model sees the same inputs in training and in
trading. The front end is plain ES modules with no build step, written for the older WebKit
the native window uses.

**7. Design the app for honest reading.** Profit and loss always carries a sign and a colour.
Status shows by shape as well as colour (circle, triangle, diamond), and the chart colours were
checked against the background and against each other. Every chart has a table view, and every report states its verdict
with its uncertainty ("+0.05% ± 0.26%: no edge yet").

## Results

| Question | Answer |
|---|---|
| Does the fair-value model forecast better than the market? | No. On check days, the market's Brier score was 0.1286 on 5-minute windows against the best model's 0.1335 (8,390 windows), and 0.1492 against 0.1508 on 15-minute (3,094) |
| With BTC's live price from four exchanges, second by second? | Closer, but no. On 9 recorded days: market 0.1614 against 0.1649 (5-minute, 2,443 windows), 0.1760 against 0.1794 (15-minute, 817); the market leads at every time left |
| Do simple rules (favourites, long shots, streaks, time of day) pay after fees? | No: 1 of 475 time-and-price slices held up on both halves of the data, where luck alone makes about 11 a half look good |
| Chart indicators (RSI, Bollinger, EMA crosses, ...)? | 0 of 32 beat the market's own price on check days |
| Scalping, stops and take-profits? | 0 of 1,323 rules was reliably positive; a round trip costs about 5.8¢ |
| Market making (resting orders, no fee)? | Loses about 1¢ a contract to better-informed traders (324 replayed windows) |
| Liquidity rewards on the daily market? | Lost $10,379 to fills in three days, for $33 of rewards. Stopped |
| Does Kalshi's identical market lead Polymarket's? | Yes, by under a second: Polymarket moved 3.1¢ ± 0.25¢ toward Kalshi within 5 seconds, too fast for a bot that reads prices once a second |
| The 99¢ favourite in the last 45 seconds? | History said it loses 0.34% of the time; when actually offered, it lost 3% (11 of 368) |
| A boosted-tree model trained nightly? | +0.05% ± 0.26% log loss against the market over 21 unseen days (15-minute windows): no edge |

The market is efficient at the speed a laptop can trade. The full write-up, with every test
and its numbers, is in [docs/STRATEGIES.md](docs/STRATEGIES.md).

## Testing

280 tests (`uv run pytest`, about a minute) and a linter (`uv run ruff check .`):

- **Recorded API replies**: `tests/samples.py` holds trimmed real responses, so the parsers are
  tested against what the APIs actually send.
- **Fakes for every outside service**: the recorder tests drive the whole recorder with a fake
  exchange whose BTC price rises a dollar a second, a fake Kalshi and a fake stream. They test
  windows opening and settling, paper trades, missed orders and stop-losses second by second.
- **A local WebSocket server** stands in for the exchanges to test the live-price connections.
- **Simulated BTC** checks the models' maths: a random walk and its 60-second-average feed.
- **The app's API** is tested with FastAPI's TestClient on a made-up data folder, with the
  clock pinned so date-based views don't drift.
- **Equivalence tests** check that two implementations of the same thing agree, for example the
  fast volatility estimator against the simple one, and the AI's live features against its
  history features.

## Screenshots

| | |
|---|---|
| ![A paper account: the simulated market maker's equity, falling steadily](docs/screenshots/paper-maker-15m.png) | ![Every settled 5-minute window with the model's and the market's calls](docs/screenshots/windows-5m.png) |
| **Paper trading.** The simulated market maker's record: earning its spread, then losing more to better-informed traders | **Windows.** Every settled window, the market's and the model's chance a minute before the end, and each account's result |
| ![The calibration report: Brier scores by model and a calibration curve](docs/screenshots/research-calibration-15m.png) | ![The trade tape report: buying the late favourite, by price and time left](docs/screenshots/research-tape-5m.png) |
| **Model against market.** Brier scores on explore and check days, and calibration | **The trade tape.** Every trade of the month, and whether the late favourite was really for sale |
| ![The AI report: walk-forward scores against the market](docs/screenshots/research-ai-15m.png) | ![The market-making report: what a fill is worth over time](docs/screenshots/research-making-15m.png) |
| **The AI.** Judged walk-forward on days it hadn't seen | **Market making.** What a maker's fill is worth from the fill to settlement, for our maker and for every real one |

## Repository map

```
src/polybtc/
  recorder.py      the once-a-second recorder; runs the paper accounts
  feed.py          the index, read in a background thread
  spot.py          live BTC prices from four exchanges (asyncio, reconnects with backoff)
  nowcast.py       live price corrected against the official index
  stream.py        Polymarket's signed WebSocket (books and trades)
  fairvalue.py     the models: P(Up) from price, time left and volatility
  strategy.py      the one trading rule, for backtests and paper accounts
  paper.py         taker paper accounts; orders arrive a second late
  making.py        maker paper accounts: queue position, fills, latency
  ai.py            gradient-boosted trees in pure Python, walk-forward
  research.py, tape.py, makerlab.py, timing.py, scalp.py, indicators.py, btc.py, edges.py
                   the research commands
  history.py       the hourly history download
  service.py       installs the launchd jobs
  publish.py       publishes this cleaned public copy from the private repository
  app/             FastAPI server, data readers, and the front end (vanilla JS, SVG charts)
tests/             280 tests
docs/STRATEGIES.md every strategy tested, and what happened
```

To run it yourself, see [USAGE.md](USAGE.md). It needs a Mac, Python 3.12 and
[uv](https://docs.astral.sh/uv/). Recording works without any account; the live order-book
stream needs Polymarket US API keys.

## How it was built

I built this in November 2026 with [Claude Code](https://claude.com/claude-code), Anthropic's
AI coding agent, as a pair programmer. I directed it: I chose the strategy to pursue and the
questions to research, chose between the approaches Claude Code proposed, and decided what to
keep and what to stop (for example, splitting every account and report by window length, and
stopping the rewards account after its losses). Claude Code wrote most of the code and ran the
analyses. Commits carry a "Co-Authored-By: Claude" line.

This public repository is a cleaned copy of a private one, published by `polybtc-publish`. That
tool leaves out working notes and personal details, and refuses to publish if it finds an email
address, a home-folder path or anything like a credential. API keys and recorded data were
never in git.
