"""Strategy interface, and a moving-average baseline that needs no model."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from market import Candle

Action = Literal["buy", "sell", "hold"]


@dataclass(frozen=True)
class Snapshot:
    symbol: str
    timeframe: str
    candles: list[Candle]  # finished candles only, oldest first
    base_held: Decimal
    cash: Decimal


@dataclass(frozen=True)
class Decision:
    action: Action
    confidence: Decimal
    rationale: str


class StrategyUnavailable(Exception):
    """No decision is possible right now; asking again later is safe."""


class Strategy(Protocol):
    name: str
    candles_needed: int

    def decide(self, snapshot: Snapshot) -> Decision: ...


class SmaCrossStrategy:
    """Buy when the fast average crosses above the slow one; sell on the opposite cross."""

    def __init__(self, fast: int = 10, slow: int = 30):
        self.name = f"sma-{fast}-{slow}"
        self.candles_needed = slow + 1
        self._fast = fast
        self._slow = slow

    def decide(self, snapshot: Snapshot) -> Decision:
        closes = [candle.close for candle in snapshot.candles]
        before, now = self._gap(closes[:-1]), self._gap(closes)
        if before <= 0 < now:
            return Decision("buy", Decimal(1), "Fast average crossed above the slow average.")
        if before >= 0 > now:
            return Decision("sell", Decimal(1), "Fast average crossed below the slow average.")
        return Decision("hold", Decimal(1), "No crossover on the latest candle.")

    def _gap(self, closes: list[float]) -> float:
        return sum(closes[-self._fast:]) / self._fast - sum(closes[-self._slow:]) / self._slow
