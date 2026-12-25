from decimal import Decimal as D

import pytest

import database
import trading_bot
from strategy import Decision, SmaCrossStrategy, Snapshot, StrategyUnavailable
from trading_bot import TradingBot


class Scripted:
    name, candles_needed = "scripted", 5

    def __init__(self, *results):
        self.results, self.calls = list(results), 0

    def decide(self, snapshot):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def make(conn, settings, market, clock):
    return lambda strategy: TradingBot(conn, settings, market, strategy, clock)


BUY = Decision("buy", D("0.9"), "up")


def test_one_decision_and_order_per_candle_across_polls_and_restarts(make, clock):
    strategy = Scripted(BUY, BUY)
    bot = make(strategy)
    bot.tick()
    clock.now += 60
    bot.tick()
    make(strategy).tick()
    assert (strategy.calls, bot.broker.balance("BTC")) == (1, 1)
    clock.now += 3600
    bot.tick()
    assert (strategy.calls, bot.broker.balance("BTC")) == (2, 2)


def test_low_confidence_does_not_trade(make):
    bot = make(Scripted(Decision("buy", D("0.59"), "maybe")))
    bot.tick()
    assert bot.broker.balance("BTC") == 0


def test_temporary_failure_is_retried_next_poll(make):
    strategy = Scripted(StrategyUnavailable("529"), BUY)
    bot = make(strategy)
    bot.tick()
    assert bot.broker.balance("BTC") == 0
    bot.tick()
    assert bot.broker.balance("BTC") == 1


def test_halt_stops_strategy_calls_and_recurring_orders(make, conn, clock):
    strategy = Scripted(BUY)
    bot = make(strategy)
    bot.scheduler.add("BTC/USD", "buy", D(10), 86400, clock.now)
    database.halt(conn, "test")
    bot.tick()
    assert strategy.calls == 0
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_market_outage_does_not_stop_the_bot(make, market):
    market.down = True
    make(Scripted()).tick()


@pytest.mark.parametrize("closes,action", [
    ([100.0] * 30 + [110.0], "buy"), ([100.0] * 30 + [90.0], "sell"),
    ([100.0] * 31, "hold"), ([float(i) for i in range(1, 32)], "hold")])
def test_sma_crossover(market, closes, action):
    market.closes = closes
    candles = market.closed_candles("BTC/USD", "1h", 31)
    assert SmaCrossStrategy().decide(Snapshot("BTC/USD", "1h", candles, D(0), D(0))).action == action


def test_cli_halt_status_and_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "t.db"))
    assert trading_bot.main(["halt", "lunch"]) == 0
    assert trading_bot.main(["status"]) == 0
    assert "Halted: lunch" in capsys.readouterr().out
    assert trading_bot.main(["recurring-cancel", "1"]) == 1
    assert trading_bot.main(["recurring-add", "buy", "10", "daily", "--symbol", "BTC/EUR"]) == 1
    monkeypatch.setenv("FEE_RATE", "x")
    assert trading_bot.main(["status"]) == 1
