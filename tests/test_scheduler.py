from decimal import Decimal as D

import pytest

from broker import PaperBroker
from conftest import NOW
from scheduler import Scheduler

DAY = 86400


@pytest.fixture
def scheduler(conn, market, settings, clock):
    return Scheduler(conn, PaperBroker(conn, market, settings, clock))


def orders(conn):
    return conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]


def test_future_order_waits_for_its_start(scheduler, conn):
    scheduler.add("BTC/USD", "buy", D(10), DAY, NOW + DAY)
    scheduler.run_due(NOW)
    assert orders(conn) == 0


def test_runs_once_per_interval_when_polls_miss_the_exact_second(scheduler, conn):
    # The old scheduler placed 0 orders here.
    scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    for now in range(NOW + 1, NOW + 10 * DAY, 60):
        scheduler.run_due(now)
    assert orders(conn) == 10


def test_repeated_polls_in_the_due_second_run_once(scheduler, conn):
    # The old scheduler placed 5 orders here.
    scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    for _ in range(5):
        scheduler.run_due(NOW)
    assert orders(conn) == 1


def test_downtime_does_not_cause_a_burst(scheduler, conn):
    scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    scheduler.run_due(NOW + 5 * DAY + 100)
    scheduler.run_due(NOW + 5 * DAY + 160)
    assert orders(conn) == 1
    assert scheduler.active()[0]["next_run_at"] == NOW + 6 * DAY


def test_crash_after_fill_does_not_buy_twice(scheduler, conn):
    order_id = scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    scheduler.run_due(NOW)
    conn.execute("UPDATE recurring_orders SET next_run_at = ? WHERE id = ?", (NOW, order_id))
    scheduler.run_due(NOW + 60)
    assert orders(conn) == 1


def test_market_outage_retries_the_same_run(scheduler, conn, market):
    scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    market.down = True
    scheduler.run_due(NOW)
    assert orders(conn) == 0
    market.down = False
    scheduler.run_due(NOW + 60)
    assert orders(conn) == 1


def test_cancel_reports_whether_anything_was_cancelled(scheduler, conn):
    order_id = scheduler.add("BTC/USD", "buy", D(10), DAY, NOW)
    assert scheduler.cancel(order_id) is True
    assert scheduler.cancel(order_id) is False
    assert scheduler.cancel(999) is False
    scheduler.run_due(NOW)
    assert orders(conn) == 0


@pytest.mark.parametrize("side,notional,interval", [
    ("bogus", "1", DAY), ("buy", "-5", DAY), ("buy", "NaN", DAY), ("buy", "1", 0)])
def test_invalid_orders_are_not_stored(scheduler, side, notional, interval):
    with pytest.raises(ValueError):
        scheduler.add("BTC/USD", side, D(notional), interval, NOW)
    assert scheduler.active() == []
