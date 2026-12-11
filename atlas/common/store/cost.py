"""What a model call costs, so the per-investigation dollar cap can be enforced.

Prices are in US dollars per million tokens (MTok), from Anthropic's pricing
page (https://platform.claude.com/docs/en/about-claude/pricing), read
2026-12-01. Claude on Microsoft Foundry is billed "at standard per-model,
per-feature rates (same as Model pricing)"; a US Data Zone Standard
deployment adds a 1.1x multiplier: set ATLAS_PRICE_MULTIPLIER=1.1 for one.
Re-check the page when changing models, and confirm against the Azure bill
after the first week.

A model with no price here is REFUSED, not guessed: a cap computed from a
made-up price isn't a cap.
"""

from dataclasses import dataclass
from decimal import Decimal

PRICES_CHECKED = "2026-12-01"
MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input: Decimal              # base input tokens
    output: Decimal
    cache_write_5m: Decimal     # prompt caching: writing the cache (5-minute lifetime)
    cache_read: Decimal         # cache hits and refreshes


PRICES: dict[str, Price] = {
    "claude-sonnet-5-5": Price(input=Decimal("2.00"), output=Decimal("10.00"),
                               cache_write_5m=Decimal("2.50"), cache_read=Decimal("0.10")),
}


class UnknownModelPrice(Exception):
    pass


@dataclass(frozen=True)
class Usage:
    """Token counts as the Messages API reports them in `usage`."""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        """What the token budget counts: everything sent and received."""
        return (self.input_tokens + self.output_tokens
                + self.cache_creation_input_tokens + self.cache_read_input_tokens)


def price_for(model_id: str) -> Price:
    try:
        return PRICES[model_id]
    except KeyError:
        raise UnknownModelPrice(
            f"No price for model '{model_id}' in atlas/common/store/cost.py (checked {PRICES_CHECKED}). "
            f"Add it from the pricing page, or set ATLAS_MODEL_ID to the model behind your deployment."
        ) from None


def cost_usd(model_id: str, usage: Usage, multiplier: Decimal = Decimal("1.0")) -> Decimal:
    """The cost of one model call, in dollars, rounded to 6 decimal places."""
    price = price_for(model_id)
    total = (usage.input_tokens * price.input
             + usage.output_tokens * price.output
             + usage.cache_creation_input_tokens * price.cache_write_5m
             + usage.cache_read_input_tokens * price.cache_read) / MILLION
    return (total * multiplier).quantize(Decimal("0.000001"))
