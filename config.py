"""Settings, read from environment variables only."""
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Mapping

TIMEFRAME_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
STRATEGIES = ("claude", "sma")
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ConfigError(ValueError):
    """A setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    database_path: str = "crypto_bot.db"
    exchange: str = "kraken"
    symbol: str = "BTC/USD"
    timeframe: str = "1h"
    poll_seconds: int = 60

    strategy: str = "claude"
    trade_notional: Decimal = Decimal("100")
    min_confidence: Decimal = Decimal("0.6")

    # Paper account
    starting_cash: Decimal = Decimal("10000")
    fee_rate: Decimal = Decimal("0.004")
    slippage_rate: Decimal = Decimal("0.0005")

    # Risk limits, in quote currency
    max_order_notional: Decimal = Decimal("250")
    max_position_notional: Decimal = Decimal("2000")
    max_buys_per_day: int = 10

    # Claude strategy
    claude_model: str = "claude-fable-5-2"
    claude_effort: str = "high"
    claude_max_tokens: int = 16000
    claude_timeout_seconds: int = 300
    claude_daily_budget_usd: Decimal = Decimal("5")

    def __post_init__(self):
        if self.symbol.count("/") != 1 or not all(self.symbol.split("/")):
            raise ConfigError("SYMBOL must look like BASE/QUOTE, for example BTC/USD")
        for name, allowed in (("timeframe", TIMEFRAME_SECONDS), ("strategy", STRATEGIES),
                              ("claude_effort", EFFORTS)):
            if getattr(self, name) not in allowed:
                raise ConfigError(f"{name.upper()} must be one of: {', '.join(allowed)}")
        for name in ("poll_seconds", "trade_notional", "starting_cash", "max_order_notional",
                     "max_position_notional", "max_buys_per_day", "claude_max_tokens",
                     "claude_timeout_seconds", "claude_daily_budget_usd"):
            if not getattr(self, name) > 0:
                raise ConfigError(f"{name.upper()} must be greater than 0")
        for name in ("min_confidence", "fee_rate", "slippage_rate"):
            if not 0 <= getattr(self, name) <= 1:
                raise ConfigError(f"{name.upper()} must be between 0 and 1")
        if self.trade_notional > self.max_order_notional:
            raise ConfigError("TRADE_NOTIONAL must not exceed MAX_ORDER_NOTIONAL")

    @property
    def quote_currency(self) -> str:
        return self.symbol.split("/")[1]

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        """Build settings from upper-case variables, e.g. TRADE_NOTIONAL for trade_notional."""
        values = {}
        for name, field in cls.__dataclass_fields__.items():
            raw = env.get(name.upper())
            if not raw:
                continue
            try:
                values[name] = field.type(raw)
            except (ValueError, InvalidOperation):
                raise ConfigError(f"{name.upper()} is not a valid number: {raw!r}") from None
            if isinstance(values[name], Decimal) and not values[name].is_finite():
                raise ConfigError(f"{name.upper()} must be a finite number")
        return cls(**values)
