"""Simulated order execution. Nothing here can reach a real exchange account."""
import sqlite3
import time
from decimal import ROUND_DOWN, Decimal

from config import Settings
from database import halt_reason, transaction
from market import MarketData, Quote

LOT = Decimal("0.00000001")
DAY = 86400


class PaperBroker:
    def __init__(self, conn: sqlite3.Connection, market: MarketData, settings: Settings,
                 clock=time.time):
        self._conn = conn
        self._market = market
        self._settings = settings
        self._clock = clock
        conn.execute("INSERT OR IGNORE INTO balances (asset, amount) VALUES (?, ?)",
                     (settings.quote_currency, str(settings.starting_cash)))

    def balance(self, asset: str) -> Decimal:
        row = self._conn.execute("SELECT amount FROM balances WHERE asset = ?", (asset,)).fetchone()
        return Decimal(row["amount"]) if row else Decimal(0)

    def submit(self, client_order_id: str, symbol: str, side: str, notional: Decimal) -> sqlite3.Row:
        """Fill or reject an order worth `notional` in quote currency.

        Submitting the same client_order_id again returns the first result, so callers can
        retry safely. Sells are capped at the amount held.
        """
        if side not in ("buy", "sell"):
            raise ValueError(f"Unknown side: {side}")
        if existing := self._find(client_order_id):
            return existing
        quote = self._market.quote(symbol)
        with transaction(self._conn):
            if existing := self._find(client_order_id):
                return existing
            self._execute(client_order_id, symbol, side, notional, quote)
        return self._find(client_order_id)

    def _find(self, client_order_id: str) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM orders WHERE client_order_id = ?",
                                  (client_order_id,)).fetchone()

    def _execute(self, client_order_id: str, symbol: str, side: str, notional: Decimal,
                 quote: Quote) -> None:
        base, cash = symbol.split("/")
        held = self.balance(base)
        slippage = self._settings.slippage_rate
        price = quote.ask * (1 + slippage) if side == "buy" else quote.bid * (1 - slippage)
        quantity = (notional / price).quantize(LOT, ROUND_DOWN)
        if side == "sell":
            quantity = min(quantity, held)
        value = quantity * price
        fee = value * self._settings.fee_rate

        reason = self._rejection(side, notional, quantity, value, fee, held * price, cash)
        if reason is None:
            sign = 1 if side == "buy" else -1
            self._set_balance(base, held + sign * quantity)
            self._set_balance(cash, self.balance(cash) - sign * value - fee)
        filled = reason is None
        self._conn.execute(
            "INSERT INTO orders (client_order_id, created_at, symbol, side, notional, status,"
            " quantity, price, fee, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (client_order_id, int(self._clock()), symbol, side, str(notional),
             "filled" if filled else "rejected", str(quantity) if filled else None,
             str(price) if filled else None, str(fee) if filled else None, reason))

    def _rejection(self, side, notional, quantity, value, fee, held_value, cash) -> str | None:
        limits = self._settings
        if halted := halt_reason(self._conn):
            return f"trading is halted: {halted}"
        if notional > limits.max_order_notional:
            return "over MAX_ORDER_NOTIONAL"
        if quantity <= 0:
            return "nothing to sell" if side == "sell" else "order is too small"
        if side == "sell":
            return None  # Remaining limits must never block reducing a position.
        if held_value + value > limits.max_position_notional:
            return "over MAX_POSITION_NOTIONAL"
        if value + fee > self.balance(cash):
            return "not enough cash"
        buys = self._conn.execute(
            "SELECT COUNT(*) FROM orders WHERE side = 'buy' AND status = 'filled'"
            " AND created_at > ?", (int(self._clock()) - DAY,)).fetchone()[0]
        if buys >= limits.max_buys_per_day:
            return "over MAX_BUYS_PER_DAY"
        return None

    def _set_balance(self, asset: str, amount: Decimal) -> None:
        self._conn.execute("INSERT OR REPLACE INTO balances (asset, amount) VALUES (?, ?)",
                           (asset, str(amount)))
