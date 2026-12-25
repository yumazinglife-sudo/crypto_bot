"""Recurring orders, driven by a stored next_run_at."""
import logging
import sqlite3
from decimal import Decimal

from broker import PaperBroker
from market import MarketDataError

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, conn: sqlite3.Connection, broker: PaperBroker):
        self._conn = conn
        self._broker = broker

    def add(self, symbol: str, side: str, notional: Decimal, interval_seconds: int,
            first_run_at: int) -> int:
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        if not (notional.is_finite() and notional > 0):
            raise ValueError("amount must be greater than 0")
        if interval_seconds <= 0:
            raise ValueError("interval must be greater than 0")
        return self._conn.execute(
            "INSERT INTO recurring_orders (symbol, side, notional, interval_seconds, next_run_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (symbol, side, str(notional), interval_seconds, first_run_at)).lastrowid

    def cancel(self, order_id: int) -> bool:
        """True if an active recurring order was cancelled."""
        return self._conn.execute("UPDATE recurring_orders SET active = 0 WHERE id = ? AND active = 1",
                                  (order_id,)).rowcount == 1

    def active(self) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM recurring_orders WHERE active = 1 ORDER BY next_run_at").fetchall()

    def run_due(self, now: int) -> None:
        """Submit each due order once. Runs missed while the bot was off are not made up."""
        for row in self.active():
            due, interval = row["next_run_at"], row["interval_seconds"]
            if due > now:
                continue
            try:
                # The due time is in the ID, so a crash before the update below can't double-buy.
                order = self._broker.submit(f"recurring-{row['id']}-{due}", row["symbol"],
                                            row["side"], Decimal(row["notional"]))
            except MarketDataError as error:
                log.warning("Recurring order %s will be retried: %s", row["id"], error)
                continue
            log.info("Recurring order %s: %s %s", row["id"], order["status"], order["reason"] or "")
            following = due + ((now - due) // interval + 1) * interval
            self._conn.execute(
                "UPDATE recurring_orders SET next_run_at = ? WHERE id = ? AND next_run_at = ?",
                (following, row["id"], due))
