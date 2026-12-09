"""Time bounds for the parsers' tests. They guard against a parse that grows
with the square of a document, which takes minutes; a shared CI runner takes
up to a few times as long as a laptop for a linear one (1.8 s against a bound
of 1 s, 5.9 s against 5 s), so there the bounds are wider."""

import os

#: How much slower a CI runner may be than a laptop.
CI_SLOWDOWN = 4.0


def within(seconds: float) -> float:
    """The bound for a parse a laptop does in well under ``seconds``."""
    return seconds * (CI_SLOWDOWN if os.environ.get("CI") else 1.0)
