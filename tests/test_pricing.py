"""Tests for the price table. Pure: no Claude, no network."""

from __future__ import annotations

import pytest

from vehicle_data_agent.agent import DEFAULT_MODEL
from vehicle_data_agent.pricing import PRICES, Prices, PromptTiers, cost_usd

NO_TOKENS = {
    "input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0,
}
HAIKU = "claude-haiku-5-5"
PROMPT_KINDS = ["input_tokens", "cache_write_tokens", "cache_read_tokens"]


def test_prices_are_the_approved_ones():
    assert PRICES == {
        "claude-sonnet-5-5": Prices(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10),
        "claude-opus-5-5": Prices(input=4.00, output=20.00, cache_write=5.00, cache_read=0.20),
        "claude-haiku-5-5": PromptTiers(
            up_to=100_000,
            short=Prices(input=0.10, output=0.50, cache_write=0.125, cache_read=0.01),
            long=Prices(input=0.50, output=2.50, cache_write=0.625, cache_read=0.05),
        ),
    }


def test_the_default_model_has_a_price():
    assert DEFAULT_MODEL in PRICES


@pytest.mark.parametrize(("kind", "price"), [
    ("input_tokens", 2.00), ("output_tokens", 10.00),
    ("cache_write_tokens", 2.50), ("cache_read_tokens", 0.10),
])
def test_each_kind_of_token_has_its_own_price(kind, price):
    tokens = NO_TOKENS | {kind: 1_000_000}
    assert cost_usd("claude-sonnet-5-5", **tokens) == pytest.approx(price)


def test_the_kinds_are_added_up():
    cost = cost_usd(
        "claude-opus-5-5",
        input_tokens=1_000, output_tokens=2_000, cache_write_tokens=3_000, cache_read_tokens=4_000,
    )
    assert cost == pytest.approx(0.004 + 0.040 + 0.015 + 0.0008)


def test_no_tokens_cost_nothing():
    assert cost_usd("claude-sonnet-5-5", **NO_TOKENS) == 0


def test_a_model_without_a_price_has_an_unknown_cost():
    assert cost_usd("some-other-model", input_tokens=1, output_tokens=1) is None


# ------------------------------------------------------------- prompt tiers

@pytest.mark.parametrize(("kind", "price"), [
    ("input_tokens", 0.10), ("output_tokens", 0.50),
    ("cache_write_tokens", 0.125), ("cache_read_tokens", 0.01),
])
def test_a_short_prompt_pays_the_short_prices(kind, price):
    tokens = NO_TOKENS | {kind: 100_000}
    assert cost_usd(HAIKU, **tokens) == pytest.approx(price / 10)


@pytest.mark.parametrize(("kind", "price"), [
    ("input_tokens", 0.50), ("cache_write_tokens", 0.625), ("cache_read_tokens", 0.05),
])
def test_a_long_prompt_pays_the_long_prices(kind, price):
    tokens = NO_TOKENS | {kind: 200_000}
    assert cost_usd(HAIKU, **tokens) == pytest.approx(price / 5)


def test_a_long_prompt_pays_the_long_price_for_its_output_too():
    cost = cost_usd(HAIKU, input_tokens=200_000, output_tokens=10_000)
    assert cost == pytest.approx(200_000 * 0.50 / 1e6 + 10_000 * 2.50 / 1e6)


def test_a_prompt_of_exactly_the_limit_is_short():
    assert cost_usd(HAIKU, input_tokens=100_000, output_tokens=0) == pytest.approx(0.01)


def test_a_prompt_one_token_over_the_limit_is_long():
    assert cost_usd(HAIKU, input_tokens=100_001, output_tokens=0) == pytest.approx(
        100_001 * 0.50 / 1e6
    )


@pytest.mark.parametrize("kind", PROMPT_KINDS)
def test_every_kind_of_input_counts_toward_the_prompt_length(kind):
    # 100,000 tokens of the other two kinds, one of this kind: 100,001 in all.
    others = [other for other in PROMPT_KINDS if other != kind]
    tokens = NO_TOKENS | {others[0]: 60_000, others[1]: 40_000, kind: 1}
    long = PRICES[HAIKU].long
    expected = sum(tokens[k] * getattr(long, k.removesuffix("_tokens")) for k in PROMPT_KINDS)
    assert cost_usd(HAIKU, **tokens) == pytest.approx(expected / 1e6)


def test_output_does_not_count_toward_the_prompt_length():
    cost = cost_usd(HAIKU, input_tokens=1_000, output_tokens=200_000)
    assert cost == pytest.approx(1_000 * 0.10 / 1e6 + 200_000 * 0.50 / 1e6)
