"""What the Claude API costs. The only place prices are kept.

Pure: no network and no files. Costs are estimates from list prices; the invoice
is what counts.
"""

from __future__ import annotations

from dataclasses import dataclass

PER_TOKENS = 1_000_000


@dataclass(frozen=True)
class Prices:
    """USD per million tokens. Thinking is billed as output."""

    input: float
    output: float
    cache_write: float  # for the 5-minute cache; the 1-hour cache costs more
    cache_read: float


@dataclass(frozen=True)
class PromptTiers:
    """Prices that depend on the prompt length of each request.

    The prompt length counts all input tokens, cache reads and writes included.
    A request whose prompt has at most up_to tokens pays short; a longer one
    pays long for all its tokens, its output included.
    """

    up_to: int
    short: Prices
    long: Prices


# From https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-22.
# A model that is not listed has an unknown cost, never a guessed one.
PRICES: dict[str, Prices | PromptTiers] = {
    "claude-sonnet-5-5": Prices(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10),
    "claude-opus-5-5": Prices(input=4.00, output=20.00, cache_write=5.00, cache_read=0.20),
    "claude-haiku-5-5": PromptTiers(
        up_to=100_000,
        short=Prices(input=0.10, output=0.50, cache_write=0.125, cache_read=0.01),
        long=Prices(input=0.50, output=2.50, cache_write=0.625, cache_read=0.05),
    ),
}


def cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> float | None:
    """The estimated cost of one request, or None when the model has no price.

    input_tokens leaves out cached tokens, as the API reports them. Price each
    request on its own: with prompt tiers, tokens added up over several requests
    would pay the wrong prices.
    """
    prices = PRICES.get(model)
    if prices is None:
        return None
    if isinstance(prices, PromptTiers):
        prompt = input_tokens + cache_write_tokens + cache_read_tokens
        prices = prices.short if prompt <= prices.up_to else prices.long
    return (
        input_tokens * prices.input
        + output_tokens * prices.output
        + cache_write_tokens * prices.cache_write
        + cache_read_tokens * prices.cache_read
    ) / PER_TOKENS
