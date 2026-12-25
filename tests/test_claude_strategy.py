"""Runs the real SDK against a fake HTTP transport, so request and response shapes are exercised."""
import json
from dataclasses import replace
from decimal import Decimal as D

import anthropic
import httpx2
import pytest

from claude_strategy import ClaudeStrategy
from config import ConfigError
from strategy import Snapshot, StrategyUnavailable

GOOD = json.dumps({"action": "buy", "confidence": 0.7, "rationale": "Closes are rising."})


def reply(text=GOOD, stop_reason="end_turn", model="claude-fable-5-2", iterations=None):
    return httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": model,
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 500, "iterations": iterations}})


@pytest.fixture
def run(conn, settings, market, clock):
    """Call decide() once with a given HTTP handler."""
    def _run(handler, **overrides):
        client = anthropic.Anthropic(
            api_key="test", max_retries=0,
            http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
        strategy = ClaudeStrategy(conn, replace(settings, **overrides), client, clock)
        candles = market.closed_candles("BTC/USD", "1h", strategy.candles_needed)
        return strategy, strategy.decide(Snapshot("BTC/USD", "1h", candles, D(0), D(1000)))
    return _run


def test_sends_expected_request_and_records_cost(run, conn):
    seen = []
    strategy, decision = run(lambda request: seen.append(request) or reply())
    body = json.loads(seen[0].content)
    assert body["model"] == "claude-fable-5-2"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen[0].headers["anthropic-beta"]
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "thinking", "tools"} & body.keys()
    assert body["messages"][0]["content"].count("\n") > strategy.candles_needed
    assert (decision.action, decision.confidence) == ("buy", D("0.7"))
    assert strategy.spent_today() == D("0.028")  # 1000 * $8/M + 500 * $40/M
    assert conn.execute("SELECT outcome FROM llm_calls").fetchone()[0] == "end_turn"


@pytest.mark.parametrize("response", [
    reply("", "refusal"), reply('{"action": "bu', "max_tokens"), reply("", "schema_enforcement_failed"),
    reply(GOOD, "refusal"), reply("not json"), reply(""),
    reply('{"action": "short", "confidence": 1, "rationale": ""}'),
    reply('{"action": "buy", "confidence": 70, "rationale": ""}')])
def test_unusable_replies_hold_and_are_still_charged(run, response):
    strategy, decision = run(lambda _: response)
    assert decision.action == "hold"
    assert strategy.spent_today() == D("0.028")


def test_fallback_attempts_are_all_charged(run):
    def attempt(kind, model):
        return {"type": kind, "model": model, "input_tokens": 1000, "output_tokens": 500,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    strategy, decision = run(lambda _: reply(model="claude-opus-5", iterations=[
        attempt("message", "claude-fable-5-2"), attempt("fallback_message", "claude-opus-5")]))
    assert decision.action == "buy"
    assert strategy.spent_today() == D("0.028") + D("0.0175")


def test_timeout_holds_and_keeps_the_reservation(run):
    def handler(request):
        raise httpx2.ReadTimeout("slow", request=request)
    strategy, decision = run(handler)
    assert decision.action == "hold"
    assert strategy.spent_today() > 1


@pytest.mark.parametrize("status,error", [
    (429, StrategyUnavailable), (529, StrategyUnavailable), (500, StrategyUnavailable),
    (401, anthropic.AuthenticationError), (404, anthropic.NotFoundError),
    (400, anthropic.BadRequestError)])
def test_http_errors_cost_nothing_and_only_transient_ones_retry(run, conn, status, error):
    with pytest.raises(error):
        run(lambda _: httpx2.Response(status, json={
            "type": "error", "error": {"type": "x", "message": "x"}}))
    assert D(conn.execute("SELECT cost_usd FROM llm_calls").fetchone()[0]) == 0


def test_missing_credentials_fail_at_startup(conn, settings, monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
                 "ANTHROPIC_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HOME", "USERPROFILE", "APPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    with pytest.raises(ConfigError, match="No Claude credentials"):
        ClaudeStrategy(conn, settings)


def test_budget_blocks_calls_before_they_are_sent(run, clock):
    calls = []
    handler = lambda request: calls.append(1) or reply()
    _, decision = run(handler, claude_daily_budget_usd=D("0.5"))
    assert (decision.action, calls) == ("hold", [])

    # Each call reserves about $1.55 and then costs $0.028, so $1.60 allows only a couple.
    actions = [run(handler, claude_daily_budget_usd=D("1.60"))[1].action for _ in range(5)]
    assert actions[0] == "buy" and actions[-1] == "hold"
    assert len(calls) == actions.count("buy")

    clock.now += 86400
    assert run(handler, claude_daily_budget_usd=D("1.60"))[1].action == "buy"
