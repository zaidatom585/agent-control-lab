"""Price table: USD per million tokens.

Prices change often. Check your provider's pricing page and update this table.
Claude list prices as of December 2026. Haiku 5.5 has a long-prompt tier: above
100K input tokens in one call, both rates rise 5x.

Models NOT in this table are blocked by the cost guard by default (it can't track
what it can't price). Add free/local models with (0, 0).
"""

from __future__ import annotations

from dataclasses import dataclass

from .schema import Usage


@dataclass(frozen=True)
class Price:
    input: float                     # $ per 1M input tokens
    output: float                    # $ per 1M output tokens
    long_threshold: int | None = None  # input tokens above which long-prompt rates apply
    long_input: float | None = None
    long_output: float | None = None

    def rates(self, input_tokens: int) -> tuple[float, float]:
        if self.long_threshold and input_tokens > self.long_threshold:
            return self.long_input or self.input, self.long_output or self.output
        return self.input, self.output

    @property
    def is_free(self) -> bool:
        return self.input == 0 and self.output == 0


PRICES: dict[str, Price] = {
    # Anthropic
    "claude-haiku-5-5": Price(0.10, 0.50, long_threshold=100_000, long_input=0.50, long_output=2.50),
    "claude-sonnet-5-5": Price(2.00, 10.00),
    "claude-opus-5-5": Price(4.00, 20.00),
    "claude-fable-5-2": Price(8.00, 40.00),
    # Free / offline
    "mock": Price(0.0, 0.0),
    # Local models on your RTX 2060 via Ollama ($0; electricity only)
    "qwen3:4b": Price(0.0, 0.0),          # default local model: tool calling, fits 6 GB VRAM
    "qwen2.5-coder:3b": Price(0.0, 0.0),  # small coding model
    "phi4-mini": Price(0.0, 0.0),
    "llama3.2:3b": Price(0.0, 0.0),
    "qwen3:8b": Price(0.0, 0.0),          # better, but spills past 6 GB VRAM: slower
    # Add the others you use, for example:
    # "gpt-...": Price(in, out), "gemini-...": Price(in, out)
}

# Cache reads are billed far below normal input (5-10% on Claude 5.5). 0.1 is conservative.
CACHE_READ_FACTOR = 0.1


def get_price(model: str) -> Price | None:
    return PRICES.get(model)


def cost_usd(model: str, usage: Usage) -> float:
    price = PRICES.get(model)
    if price is None:
        return 0.0
    p_in, p_out = price.rates(usage.input_tokens)
    fresh_input = max(usage.input_tokens - usage.cache_read_tokens, 0)
    return (fresh_input * p_in + usage.cache_read_tokens * p_in * CACHE_READ_FACTOR
            + usage.output_tokens * p_out) / 1_000_000


def estimate_tokens(text: str) -> int:
    """Rough estimate: ~4 characters per token for English text and code."""
    return len(text) // 4 + 1
