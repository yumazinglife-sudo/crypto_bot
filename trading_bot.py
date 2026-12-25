"""Paper-trading bot and its command line. Run `python trading_bot.py --help`."""
import argparse
import logging
import sqlite3
import sys
import time
from decimal import Decimal, InvalidOperation

import anthropic

import database
from broker import PaperBroker
from claude_strategy import ClaudeStrategy
from config import ConfigError, Settings
from market import MarketData, MarketDataError
from scheduler import Scheduler
from strategy import SmaCrossStrategy, Snapshot, Strategy, StrategyUnavailable

log = logging.getLogger("trading_bot")
INTERVALS = {"hourly": 3600, "daily": 86400, "weekly": 604800}


class TradingBot:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, market: MarketData,
                 strategy: Strategy, clock=time.time):
        self._conn = conn
        self._settings = settings
        self._market = market
        self._strategy = strategy
        self._clock = clock
        self.broker = PaperBroker(conn, market, settings, clock)
        self.scheduler = Scheduler(conn, self.broker)

    def tick(self) -> None:
        """Run due recurring orders, then act on the latest finished candle."""
        if reason := database.halt_reason(self._conn):
            log.warning("Trading is halted: %s", reason)
            return
        self.scheduler.run_due(int(self._clock()))
        try:
            self._run_strategy()
        except (MarketDataError, StrategyUnavailable) as error:
            log.warning("Strategy will be retried: %s", error)

    def run(self) -> None:
        log.info("Paper trading %s with %s", self._settings.symbol, self._strategy.name)
        while True:
            self.tick()
            time.sleep(self._settings.poll_seconds)

    def _run_strategy(self) -> None:
        symbol, timeframe = self._settings.symbol, self._settings.timeframe
        candles = self._market.closed_candles(symbol, timeframe, self._strategy.candles_needed)
        candle_at = candles[-1].opened_at
        # Each candle gets one stored decision, so polling and restarts don't ask again.
        key = (self._strategy.name, symbol, timeframe, candle_at)
        row = self._decision(key)
        if row is None:
            base, quote = symbol.split("/")
            decision = self._strategy.decide(Snapshot(
                symbol, timeframe, candles, self.broker.balance(base), self.broker.balance(quote)))
            self._conn.execute(
                "INSERT OR IGNORE INTO decisions (strategy, symbol, timeframe, candle_at,"
                " created_at, action, confidence, rationale) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (*key, int(self._clock()), decision.action, str(decision.confidence),
                 decision.rationale))
            row = self._decision(key)
            log.info("Decision: %s (%s) %s", row["action"], row["confidence"], row["rationale"])
        if row["action"] == "hold" or Decimal(row["confidence"]) < self._settings.min_confidence:
            return
        order_id = "strategy-" + "-".join(map(str, key))
        order = self.broker.submit(order_id, symbol, row["action"], self._settings.trade_notional)
        log.info("Order: %s %s %s", order["side"], order["status"], order["reason"] or "")

    def _decision(self, key: tuple) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM decisions WHERE strategy = ? AND symbol = ? AND timeframe = ?"
            " AND candle_at = ?", key).fetchone()


def make_strategy(conn: sqlite3.Connection, settings: Settings) -> Strategy:
    return ClaudeStrategy(conn, settings) if settings.strategy == "claude" else SmaCrossStrategy()


def print_status(conn: sqlite3.Connection) -> None:
    print("Mode: paper trading")
    print(f"Halted: {database.halt_reason(conn) or 'no'}")
    print("Balances:")
    for row in conn.execute("SELECT * FROM balances ORDER BY asset"):
        print(f"  {row['asset']}: {Decimal(row['amount']):f}")
    midnight = int(time.time()) // 86400 * 86400
    costs = conn.execute("SELECT cost_usd FROM llm_calls WHERE created_at >= ?", (midnight,))
    print(f"Claude cost today (UTC): ${sum((Decimal(r[0]) for r in costs), Decimal(0)):.4f}")
    if row := conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 1").fetchone():
        print(f"Last decision: {row['action']} ({row['confidence']}) {row['rationale']}")
    print("Recent orders:")
    for row in conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 5"):
        detail = row["reason"] or f"{row['quantity']} at {Decimal(row['price']):.2f}"
        print(f"  {row['side']} {row['symbol']} {row['status']}: {detail}")


def amount(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text}") from None


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Crypto trading bot (paper trading only)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="trade until stopped with Ctrl+C")
    commands.add_parser("once", help="run a single cycle")
    commands.add_parser("status", help="show balances, orders and Claude cost")
    halt = commands.add_parser("halt", help="stop all trading, including in a running bot")
    halt.add_argument("reason", nargs="?", default="halted by operator")
    commands.add_parser("resume", help="allow trading again")
    add = commands.add_parser("recurring-add", help="add a recurring order")
    add.add_argument("side", choices=("buy", "sell"))
    add.add_argument("amount", type=amount, help="order value in quote currency")
    add.add_argument("interval", choices=INTERVALS)
    add.add_argument("--symbol", help="defaults to SYMBOL")
    commands.add_parser("recurring-list", help="list recurring orders")
    cancel = commands.add_parser("recurring-cancel", help="cancel a recurring order")
    cancel.add_argument("id", type=int)
    return parser.parse_args(argv)


def execute(args: argparse.Namespace, settings: Settings, conn: sqlite3.Connection) -> int:
    if args.command == "status":
        print_status(conn)
    elif args.command == "halt":
        database.halt(conn, args.reason)
        print("Trading halted.")
    elif args.command == "resume":
        database.resume(conn)
        print("Trading resumed.")
    elif args.command in ("run", "once"):
        bot = TradingBot(conn, settings, MarketData(settings.exchange), make_strategy(conn, settings))
        bot.run() if args.command == "run" else bot.tick()
    else:
        market = MarketData(settings.exchange)
        scheduler = Scheduler(conn, PaperBroker(conn, market, settings))
        if args.command == "recurring-add":
            symbol = args.symbol or settings.symbol
            if symbol.split("/")[1:] != [settings.quote_currency]:
                raise ConfigError(f"The pair must be quoted in {settings.quote_currency}")
            if args.amount > settings.max_order_notional:
                raise ConfigError("The amount is over MAX_ORDER_NOTIONAL")
            market.quote(symbol)  # Fail now on a misspelled pair, not on every cycle.
            order_id = scheduler.add(symbol, args.side, args.amount, INTERVALS[args.interval],
                                     int(time.time()))
            print(f"Added recurring order {order_id}. It first runs on the bot's next cycle.")
        elif args.command == "recurring-list":
            for row in scheduler.active():
                due = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(row["next_run_at"]))
                print(f"{row['id']}: {row['side']} {row['notional']} of {row['symbol']}"
                      f" every {row['interval_seconds'] // 3600}h, next {due}")
        elif not scheduler.cancel(args.id):
            print(f"No active recurring order {args.id}.", file=sys.stderr)
            return 1
        else:
            print(f"Cancelled recurring order {args.id}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        settings = Settings.from_env()
        return execute(args, settings, database.connect(settings.database_path))
    except KeyboardInterrupt:
        return 0
    except (ValueError, MarketDataError) as error:
        print(f"Error: {error}", file=sys.stderr)
    except anthropic.AnthropicError as error:
        print(f"Claude error: {error}\nCheck your credentials and CLAUDE_MODEL, or set"
              " STRATEGY=sma to run without a model.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
