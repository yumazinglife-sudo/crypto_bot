"""Trading decisions from a Claude model.

The model picks buy, sell or hold. It never sets the order size, and it has no tools.
"""
import logging
import sqlite3
import time
from datetime import datetime, timezone
from decimal import Decimal

import anthropic
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config import ConfigError, Settings
from database import transaction
from strategy import Action, Decision, Snapshot, StrategyUnavailable

log = logging.getLogger(__name__)

# USD per million tokens (input, output). Check against current pricing when changing models.
PRICES = {
    "claude-fable-5-2": (Decimal(8), Decimal(40)),
    "claude-fable-5-1": (Decimal(10), Decimal(50)),
    "claude-opus-5-6": (Decimal(4), Decimal(20)),
    "claude-opus-5-5": (Decimal(4), Decimal(20)),
    "claude-opus-5": (Decimal(5), Decimal(25)),
    "claude-opus-4-8": (Decimal(5), Decimal(25)),
}
HIGHEST_PRICE = max(PRICES.values())
MILLION = Decimal(1_000_000)
PROMPT_OVERHEAD_TOKENS = 2000  # schema and formatting the API adds to the prompt

SYSTEM_PROMPT = """\
You decide whether a paper-trading account should buy, sell or hold one cryptocurrency pair.

You are asked once per finished candle. A buy or sell trades a fixed amount set by the \
operator. Each trade pays the fee and slippage given in the message, so act only when you \
expect the move to exceed the cost of a round trip. Hold is the right answer when the data \
shows no clear edge. You have only the data in the message, with no news or order book.

confidence is your probability, from 0 to 1, that acting now beats holding after costs. For \
hold, it is your probability that holding is best. rationale is one or two sentences for the \
trade log that name the data behind the decision."""

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
    "required": ["action", "confidence", "rationale"],
    "additionalProperties": False,
}


class ModelDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    confidence: Decimal = Field(ge=0, le=1)
    rationale: str


def cost(model: str | None, input_tokens: int, output_tokens: int) -> Decimal:
    input_price, output_price = PRICES.get(model, HIGHEST_PRICE)
    return (input_tokens * input_price + output_tokens * output_price) / MILLION


class ClaudeStrategy:
    candles_needed = 96

    def __init__(self, conn: sqlite3.Connection, settings: Settings, client=None, clock=time.time):
        self.name = f"claude:{settings.claude_model}"
        self._conn = conn
        self._settings = settings
        self._clock = clock
        # No SDK retries: a timed-out call may still be billed, and each budget reservation
        # covers one call. The bot asks again on its next poll when that is safe.
        self._client = client or anthropic.Anthropic(max_retries=0)
        if not (self._client.api_key or self._client.auth_token or self._client.credentials):
            raise ConfigError("No Claude credentials found. Run `ant auth login` or set"
                              " ANTHROPIC_API_KEY, or set STRATEGY=sma to run without a model.")

    def decide(self, snapshot: Snapshot) -> Decision:
        prompt = self._prompt(snapshot)
        call_id = self._reserve(prompt)
        if call_id is None:
            return self._hold("Daily Claude budget reached.")
        try:
            response = self._client.beta.messages.create(
                model=self._settings.claude_model,
                max_tokens=self._settings.claude_max_tokens,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": self._settings.claude_effort,
                    "format": {"type": "json_schema", "schema": DECISION_SCHEMA},
                },
                # If a safety classifier declines, retry on the model Anthropic recommends.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                timeout=self._settings.claude_timeout_seconds,
            )
        except anthropic.APIConnectionError as error:  # includes timeouts
            # It may have been billed, so keep the reservation and skip this candle.
            self._settle(call_id, "no response")
            log.warning("No response from Claude: %s", error)
            return self._hold("No response from Claude.")
        except anthropic.APIStatusError as error:
            self._settle(call_id, f"http {error.status_code}", Decimal(0))
            if error.status_code in (408, 409, 429) or error.status_code >= 500:
                raise StrategyUnavailable(f"Claude returned {error.status_code}") from error
            raise  # Bad credentials, model or request: retrying can't help.
        except Exception:
            self._settle(call_id, "not sent", Decimal(0))
            raise

        self._settle(call_id, response.stop_reason or "unknown", self._actual_cost(response),
                     response.model)
        # Refused, truncated and off-schema responses are billed, so hold instead of re-asking.
        if response.stop_reason != "end_turn":
            log.warning("No usable decision from Claude: %s", response.stop_reason)
            return self._hold(f"No usable decision from Claude ({response.stop_reason}).")
        text = next((b.text for b in reversed(response.content) if b.type == "text"), "")
        try:
            parsed = ModelDecision.model_validate_json(text)
        except ValidationError as error:
            log.warning("Invalid decision from Claude: %s", error)
            return self._hold("Claude returned an invalid decision.")
        return Decision(parsed.action, parsed.confidence, parsed.rationale)

    def spent_today(self) -> Decimal:
        """Cost since 00:00 UTC, including reservations for calls that never reported usage."""
        midnight = int(self._clock()) // 86400 * 86400
        rows = self._conn.execute("SELECT cost_usd FROM llm_calls WHERE created_at >= ?", (midnight,))
        return sum((Decimal(row["cost_usd"]) for row in rows), Decimal(0))

    @staticmethod
    def _hold(rationale: str) -> Decision:
        return Decision("hold", Decimal(0), rationale)

    def _prompt(self, snapshot: Snapshot) -> str:
        base, quote = snapshot.symbol.split("/")
        s = self._settings
        rows = "\n".join(
            f"{datetime.fromtimestamp(c.opened_at, timezone.utc):%Y-%m-%dT%H:%MZ},"
            f"{c.open:g},{c.high:g},{c.low:g},{c.close:.10g},{c.volume:.6g}"
            for c in snapshot.candles)
        return (
            f"Pair: {snapshot.symbol}\n"
            f"Holding: {snapshot.base_held} {base}\n"
            f"Cash: {snapshot.cash:.2f} {quote}\n"
            f"Trade size: {s.trade_notional} {quote}\n"
            f"Maximum position: {s.max_position_notional} {quote}\n"
            f"Cost per trade: {s.fee_rate:.3%} fee plus {s.slippage_rate:.3%} slippage\n\n"
            f"Finished {snapshot.timeframe} candles, oldest first:\n"
            f"opened_at,open,high,low,close,volume\n{rows}")

    def _reserve(self, prompt: str) -> int | None:
        """Record the most this call could cost, or return None if that breaks the budget."""
        # Characters are an upper bound on tokens for this ASCII prompt. A refused call can bill
        # for the first model and then for its fallback.
        tokens_in = len(SYSTEM_PROMPT) + len(prompt) + PROMPT_OVERHEAD_TOKENS
        tokens_out = self._settings.claude_max_tokens
        worst = (cost(self._settings.claude_model, tokens_in, tokens_out)
                 + cost(None, tokens_in, tokens_out))
        with transaction(self._conn):
            spent = self.spent_today()
            if spent + worst > self._settings.claude_daily_budget_usd:
                log.warning("Claude budget: $%.2f used, next call could cost $%.2f", spent, worst)
                return None
            return self._conn.execute(
                "INSERT INTO llm_calls (created_at, requested_model, outcome, cost_usd)"
                " VALUES (?, ?, 'pending', ?)",
                (int(self._clock()), self._settings.claude_model, str(worst))).lastrowid

    def _settle(self, call_id: int, outcome: str, actual: Decimal | None = None,
                served_model: str | None = None) -> None:
        """Record the outcome. Without an actual cost, the reservation stands."""
        self._conn.execute(
            "UPDATE llm_calls SET outcome = ?, served_model = ?, cost_usd = COALESCE(?, cost_usd)"
            " WHERE id = ?",
            (outcome, served_model, None if actual is None else str(actual), call_id))

    @staticmethod
    def _actual_cost(response) -> Decimal:
        # Top-level usage covers only the final attempt; iterations lists every attempt.
        attempts = response.usage.iterations or [response.usage]
        return sum((cost(getattr(a, "model", None) or response.model, a.input_tokens, a.output_tokens)
                    for a in attempts), Decimal(0))
