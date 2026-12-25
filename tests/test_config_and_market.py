from decimal import Decimal

import ccxt
import pytest

from config import ConfigError, Settings
from market import MarketData, MarketDataError


def test_reads_typed_values_from_environment():
    s = Settings.from_env({"TRADE_NOTIONAL": "12.5", "POLL_SECONDS": "5", "SYMBOL": "ETH/USD"})
    assert (s.trade_notional, s.poll_seconds, s.quote_currency) == (Decimal("12.5"), 5, "USD")


@pytest.mark.parametrize("env", [
    {"TRADE_NOTIONAL": "abc"}, {"TRADE_NOTIONAL": "-1"}, {"TRADE_NOTIONAL": "NaN"},
    {"TRADE_NOTIONAL": "Infinity"}, {"TRADE_NOTIONAL": "9999"}, {"SYMBOL": "BTC"},
    {"STRATEGY": "gpt3"}, {"TIMEFRAME": "7m"}, {"MIN_CONFIDENCE": "2"}, {"FEE_RATE": "-0.1"}])
def test_rejects_bad_settings(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)


class Client:
    def __init__(self, rows=None, ticker=None, error=None):
        self.rows, self.ticker, self.error = rows, ticker, error

    def fetch_ohlcv(self, symbol, timeframe, limit):
        if self.error:
            raise self.error
        return self.rows

    def fetch_ticker(self, symbol):
        return self.ticker


def rows(*opened):
    return [[t * 1000, 1, 2, 0.5, 1.5, 10] for t in opened]


def test_drops_the_candle_still_forming():
    market = MarketData("x", Client(rows(0, 3600, 7200)), clock=lambda: 7300)
    assert [c.opened_at for c in market.closed_candles("BTC/USD", "1h", 2)] == [0, 3600]


def test_rejects_stale_short_and_failed_candles():
    with pytest.raises(MarketDataError, match="stale"):
        MarketData("x", Client(rows(0, 3600)), clock=lambda: 99999).closed_candles("B/U", "1h", 2)
    with pytest.raises(MarketDataError, match="Only 1"):
        MarketData("x", Client(rows(0)), clock=lambda: 3600).closed_candles("B/U", "1h", 2)
    with pytest.raises(MarketDataError):
        MarketData("x", Client(error=ccxt.NetworkError("x"))).closed_candles("B/U", "1h", 2)


@pytest.mark.parametrize("ticker", [
    {"bid": None, "ask": 1}, {"bid": 0, "ask": 1}, {"bid": 2, "ask": 1}, {}])
def test_rejects_unusable_quotes(ticker):
    with pytest.raises(MarketDataError):
        MarketData("x", Client(ticker=ticker)).quote("BTC/USD")
