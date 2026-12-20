from __future__ import annotations

import random


class Backoff:
    """Exponential backoff with jitter. delay in [exp/2, exp], never above cap."""

    def __init__(self, base: float = 1.0, cap: float = 60.0, rng: random.Random | None = None):
        self.base, self.cap, self.n = base, cap, 0
        self.rng = rng or random.Random()

    def next_delay(self) -> float:
        exp = min(self.cap, self.base * (2 ** min(self.n, 20)))
        self.n += 1
        return exp / 2 + self.rng.uniform(0, exp / 2)

    def reset(self) -> None:
        self.n = 0
