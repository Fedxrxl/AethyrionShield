"""
utils/namegen.py
==================
A single shared, collision-free identifier generator used by every
obfuscation pass (variable renaming, function renaming, junk insertion,
dead-code injection, control-flow flattening and closure indirection).

Using ONE shared generator/registry for the whole run is what guarantees
that, say, a junk variable never accidentally collides with a renamed
real variable or a dispatch-table name picked by another pass.
"""

import random
import string


class NameGenerator:
    """Generates short, meaningless identifiers like `_aXq2Lk`, guaranteed
    unique across the *entire* run (every pass shares one instance)."""

    def __init__(self, rng: random.Random, prefix: str = "_"):
        self._rng = rng
        self._prefix = prefix
        self._used = set()

    def reserve(self, name: str) -> None:
        """Mark a name as taken without generating it (e.g. reserve fixed
        runtime helper names like the string decoder before any random
        name could coincidentally collide with them)."""
        self._used.add(name)

    def new(self, length: int = 6) -> str:
        alphabet = string.ascii_letters
        while True:
            candidate = self._prefix + "".join(
                self._rng.choice(alphabet) for _ in range(length)
            )
            if candidate not in self._used:
                self._used.add(candidate)
                return candidate
