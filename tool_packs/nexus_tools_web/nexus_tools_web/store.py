"""Public shopping registrations."""
from typing import Any

from nexus.tool_registry import register_tool


@register_tool(
    namespace="shopping", name="search", tool_class="read",
    description="Find public UK product listings from amazon-uk or ebay-uk (if listed by provider) through Firecrawl Alexandria using free credits. Send anonymous product keywords only. Personal delivery dates and member prices require separate verification.",
    examples=['load_tool("shopping.search")("USB C adapter", store="amazon-uk")'],
)
def shopping_search(query: str, store: str = "amazon-uk") -> dict[str, Any]:
    from .shopping import search as execute
    return execute(query=query, store=store)


@register_tool(
    namespace="shopping", name="product", tool_class="read",
    description="Read public Amazon UK product details by ten-character ASIN through Firecrawl Alexandria using free credits. No user account, order history or personalised prices.",
    examples=['load_tool("shopping.product")("B000000000")'],
)
def shopping_product(asin: str) -> dict[str, Any]:
    from .shopping import product as execute
    return execute(asin=asin)
