"""Tests for the price table. Pure: no Claude, no network."""

from __future__ import annotations

import pytest

from vehicle_data_agent.agent import DEFAULT_MODEL
from vehicle_data_agent.pricing import PRICES, Prices, cost_usd

NO_TOKENS = {
    "input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0,
}


def test_prices_are_the_approved_ones():
    assert PRICES == {
        "claude-sonnet-5-5": Prices(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10),
        "claude-opus-5-5": Prices(input=4.00, output=20.00, cache_write=5.00, cache_read=0.20),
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
