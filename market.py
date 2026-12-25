"""Public market data through ccxt. Uses no API keys and cannot place orders."""
import time
from dataclasses import dataclass
from decimal import Decimal

import ccxt

from config import TIMEFRAME_SECONDS, ConfigError


class MarketDataError(Exception):
    """Market data is unavailable or unusable right now."""


@dataclass(frozen=True)
class Candle:
    opened_at: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Quote:
    bid: Decimal
    ask: Decimal


class MarketData:
    def __init__(self, exchange: str, client=None, clock=time.time):
        if client is None:
            if exchange not in ccxt.exchanges:
                raise ConfigError(f"EXCHANGE is not supported by ccxt: {exchange}")
            client = getattr(ccxt, exchange)({"enableRateLimit": True, "timeout": 15000})
        self._client = client
        self._clock = clock

    def closed_candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        """The latest `limit` finished candles, oldest first."""
        seconds = TIMEFRAME_SECONDS[timeframe]
        try:
            rows = self._client.fetch_ohlcv(symbol, timeframe, limit=limit + 1)
        except ccxt.BaseError as error:
            raise MarketDataError(f"Could not fetch {symbol} candles: {error}") from error
        now = self._clock()
        # The newest row is normally still forming; its close would change later.
        candles = [Candle(int(row[0]) // 1000, *map(float, row[1:6])) for row in rows
                   if row[0] / 1000 + seconds <= now][-limit:]
        if len(candles) < limit:
            raise MarketDataError(f"Only {len(candles)} of {limit} {symbol} candles available")
        if now - (candles[-1].opened_at + seconds) > 2 * seconds:
            raise MarketDataError(f"{symbol} candles are stale")
        return candles

    def quote(self, symbol: str) -> Quote:
        try:
            ticker = self._client.fetch_ticker(symbol)
        except ccxt.BaseError as error:
            raise MarketDataError(f"Could not fetch a {symbol} quote: {error}") from error
        bid, ask = ticker.get("bid"), ticker.get("ask")
        if not bid or not ask or not 0 < bid <= ask:
            raise MarketDataError(f"Unusable {symbol} quote: bid={bid}, ask={ask}")
        return Quote(Decimal(str(bid)), Decimal(str(ask)))
