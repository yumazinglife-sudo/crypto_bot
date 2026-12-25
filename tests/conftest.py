from decimal import Decimal

import pytest

import database
from config import Settings
from market import Candle, MarketDataError, Quote

NOW = 1_800_000_000 // 86400 * 86400 + 43200  # noon UTC


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class FakeMarket:
    """Quotes a fixed price and serves candles built from `closes`."""

    def __init__(self, clock):
        self.clock = clock
        self.closes = [100.0] * 200
        self.price = Decimal(100)
        self.down = False

    def quote(self, symbol):
        if self.down:
            raise MarketDataError("down")
        return Quote(self.price, self.price)

    def closed_candles(self, symbol, timeframe, limit):
        if self.down:
            raise MarketDataError("down")
        last = self.clock.now // 3600 * 3600 - 3600
        closes = self.closes[-limit:]
        return [Candle(last - 3600 * (len(closes) - 1 - i), c, c, c, c, 1.0)
                for i, c in enumerate(closes)]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def market(clock):
    return FakeMarket(clock)


@pytest.fixture
def conn():
    connection = database.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def settings():
    return Settings(starting_cash=Decimal(1000), fee_rate=Decimal("0.01"), slippage_rate=Decimal(0),
                    max_position_notional=Decimal(500), max_buys_per_day=3)
