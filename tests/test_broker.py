from decimal import Decimal as D

import pytest

import database
from broker import PaperBroker


@pytest.fixture
def broker(conn, market, settings, clock):
    return PaperBroker(conn, market, settings, clock)


def test_buy_then_sell_moves_exact_balances(broker, market):
    buy = broker.submit("a", "BTC/USD", "buy", D(200))
    assert (buy["status"], D(buy["quantity"]), D(buy["fee"])) == ("filled", D(2), D(2))
    assert (broker.balance("BTC"), broker.balance("USD")) == (D(2), D(798))
    market.price = D(110)
    broker.submit("b", "BTC/USD", "sell", D(110))
    assert (broker.balance("BTC"), broker.balance("USD")) == (D(1), D("906.9"))


def test_same_id_executes_once_even_if_market_goes_down(broker, market):
    first = broker.submit("a", "BTC/USD", "buy", D(100))
    market.down = True
    assert broker.submit("a", "BTC/USD", "buy", D(100))["id"] == first["id"]
    assert broker.balance("BTC") == 1


def test_sell_is_capped_at_holding(broker):
    broker.submit("a", "BTC/USD", "buy", D(100))
    assert D(broker.submit("b", "BTC/USD", "sell", D(250))["quantity"]) == 1
    assert broker.balance("BTC") == 0
    assert broker.submit("c", "BTC/USD", "sell", D(50))["reason"] == "nothing to sell"


@pytest.mark.parametrize("held,cash,notional,reason", [
    ("0", "1000", "251", "over MAX_ORDER_NOTIONAL"),
    ("4.5", "1000", "100", "over MAX_POSITION_NOTIONAL"),
    ("0", "100", "100", "not enough cash"),  # the 1% fee tips it over
    ("0", "1000", "0.0000000001", "order is too small"),
    ("0", "1000", "-50", "order is too small")])
def test_rejected_buys_change_nothing(broker, conn, held, cash, notional, reason):
    conn.execute("INSERT OR REPLACE INTO balances VALUES ('BTC', ?), ('USD', ?)", (held, cash))
    order = broker.submit("a", "BTC/USD", "buy", D(notional))
    assert (order["status"], order["reason"]) == ("rejected", reason)
    assert (broker.balance("BTC"), broker.balance("USD")) == (D(held), D(cash))


def test_daily_buy_limit_resets_and_never_blocks_sells(broker, clock):
    for i in range(3):
        assert broker.submit(f"b{i}", "BTC/USD", "buy", D(100))["status"] == "filled"
    assert broker.submit("b3", "BTC/USD", "buy", D(100))["reason"] == "over MAX_BUYS_PER_DAY"
    assert broker.submit("s", "BTC/USD", "sell", D(100))["status"] == "filled"
    clock.now += 86400
    assert broker.submit("b4", "BTC/USD", "buy", D(100))["status"] == "filled"


def test_kill_switch_blocks_both_sides(broker, conn):
    broker.submit("a", "BTC/USD", "buy", D(100))
    database.halt(conn, "test")
    assert broker.submit("b", "BTC/USD", "buy", D(100))["reason"] == "trading is halted: test"
    assert broker.submit("c", "BTC/USD", "sell", D(100))["status"] == "rejected"
    database.resume(conn)
    assert broker.submit("d", "BTC/USD", "buy", D(100))["status"] == "filled"


def test_restart_keeps_balances(broker, conn, market, settings, clock):
    broker.submit("a", "BTC/USD", "buy", D(100))
    assert PaperBroker(conn, market, settings, clock).balance("USD") == D(899)


def test_failed_write_rolls_back_balances(broker, conn):
    conn.execute("CREATE TRIGGER t BEFORE INSERT ON orders BEGIN SELECT RAISE(ABORT, 'x'); END")
    with pytest.raises(Exception, match="x"):
        broker.submit("a", "BTC/USD", "buy", D(100))
    assert (broker.balance("BTC"), broker.balance("USD")) == (0, 1000)
