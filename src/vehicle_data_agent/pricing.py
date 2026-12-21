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


# From https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-21.
# A model that is not listed has an unknown cost, never a guessed one.
PRICES = {
    "claude-sonnet-5-5": Prices(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10),
    "claude-opus-5-5": Prices(input=4.00, output=20.00, cache_write=5.00, cache_read=0.20),
}


def cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> float | None:
    """The estimated cost, or None when the model has no price.

    input_tokens leaves out cached tokens, as the API reports them.
    """
    prices = PRICES.get(model)
    if prices is None:
        return None
    return (
        input_tokens * prices.input
        + output_tokens * prices.output
        + cache_write_tokens * prices.cache_write
        + cache_read_tokens * prices.cache_read
    ) / PER_TOKENS
