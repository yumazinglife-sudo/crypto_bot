# Trading Bot Application

|        |        |
| ------ | ------ |
| **Name** | [ChatBTC Cryptotrading Bot](https://github.com/mytech-today-now/crypto_bot) |
| **Designer** | yumazinglife@gmail.com |
| **Coder** | [ChatGPT-4](https://chat.openai.com/chat) through version 15.2; paper-trading rebuild by Claude |
| **Created** | 2023-03-27 - Version 10.3 |
| **Update-01** | 2023-03-28 - Version 15.2 |
| **Update-02** | 2026-12-25 - Rebuilt for paper trading, with a Claude decision model |

A crypto trading bot that uses live public prices and **simulated money**. It cannot place real
orders: it has no exchange login and no order-placing code.

On each finished candle, a strategy chooses buy, sell or hold. The code, not the model, sets the
order size and applies the risk limits. The bot also runs recurring orders.

Nothing here shows that either strategy makes money. Compare them on paper first.

## Setup

Requires Python 3.11 or later. In PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

The default strategy calls the Claude API, which costs money:

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

To run without a model, set `STRATEGY=sma`.

## Use

```
python trading_bot.py run                          # trade until Ctrl+C
python trading_bot.py once                         # run one cycle
python trading_bot.py status                       # balances, orders, Claude cost
python trading_bot.py halt "reason"                # stop all trading, even in a running bot
python trading_bot.py resume
python trading_bot.py recurring-add buy 25 daily   # spend 25 a day; also hourly, weekly
python trading_bot.py recurring-list
python trading_bot.py recurring-cancel 1
```

Recurring orders only run while the bot is running. After downtime, an overdue order runs once and
the other missed runs are skipped.

## Settings

Set these as environment variables. Amounts are in the quote currency (USD for `BTC/USD`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `STRATEGY` | `claude` | `claude`, or `sma` for a moving-average crossover |
| `EXCHANGE` | `kraken` | Any [ccxt](https://github.com/ccxt/ccxt) exchange with public candles |
| `SYMBOL` | `BTC/USD` | Pair the strategy trades |
| `TIMEFRAME` | `1h` | `15m`, `1h`, `4h` or `1d` |
| `POLL_SECONDS` | `60` | Time between cycles |
| `TRADE_NOTIONAL` | `100` | Size of each strategy order |
| `MIN_CONFIDENCE` | `0.6` | Ignore decisions below this confidence |
| `STARTING_CASH` | `10000` | Paper cash, used when the database is created |
| `FEE_RATE` | `0.004` | Simulated fee per trade (0.4%) |
| `SLIPPAGE_RATE` | `0.0005` | Simulated slippage per trade (0.05%) |
| `MAX_ORDER_NOTIONAL` | `250` | Largest single order |
| `MAX_POSITION_NOTIONAL` | `2000` | Largest holding of one asset |
| `MAX_BUYS_PER_DAY` | `10` | Buys allowed in any 24 hours |
| `CLAUDE_MODEL` | `claude-fable-5-2` | `claude-opus-5-6` costs half as much per token |
| `CLAUDE_EFFORT` | `high` | `low`, `medium`, `high`, `xhigh` or `max` |
| `CLAUDE_MAX_TOKENS` | `16000` | Output limit per call, including thinking |
| `CLAUDE_TIMEOUT_SECONDS` | `300` | Time limit per call |
| `CLAUDE_DAILY_BUDGET_USD` | `5` | Spending limit per UTC day |
| `DATABASE_PATH` | `crypto_bot.db` | SQLite file |

### Claude cost and failures

- The bot asks once per finished candle, so `TIMEFRAME` largely sets the cost.
- Before each call it reserves the most that call could cost, about $1.60 with the defaults, then
  replaces that with the actual cost. Once the next reservation would pass the daily budget, the
  strategy holds until 00:00 UTC.
- Costs use the prices in `claude_strategy.py`. Update them if pricing or the model changes.
- Refused, incomplete or invalid answers count as hold. Rate limits and server errors are retried on
  the next cycle.
- If a safety filter declines a request, the API retries it on another Claude model.
- Claude Fable 5.2 and Claude Opus 5.6 require 30-day data retention on your Anthropic account.

## Code

| File | Purpose |
| --- | --- |
| `trading_bot.py` | Main loop and command line |
| `strategy.py`, `claude_strategy.py` | Moving-average and Claude strategies |
| `broker.py` | Simulated fills, risk limits and kill switch |
| `scheduler.py` | Recurring orders |
| `market.py` | Public prices and candles |
| `database.py`, `config.py` | SQLite schema and settings |

`arima_model.py`, `lstm_model.py`, `email_notification.py`, `html_logger.py` and the `dashboard.*`
files are unfinished version 15.2 code. The bot doesn't use them.

[chat.txt](chat.txt) is the original ChatGPT development log.

## Tests

```
pip install -r requirements-dev.txt
pytest
```

The tests use fake market data and a fake Claude server, so they need no network or credentials.
