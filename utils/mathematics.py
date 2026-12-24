"""
utils/mathematics.py
======================
Number-literal obfuscation: a plain decimal integer literal like `42` is
replaced with a small arithmetic expression that evaluates to the exact
same value, e.g. `((42 + 918) - 918)` or `(17 + 25)`, wrapped in
parentheses so it's always safe to splice in anywhere the original
NUMBER token appeared (loop ranges, indices, arguments, ...).

Scope is intentionally narrow: only plain base-10 integer literals
(`^[0-9]+$`) are touched. Hex literals (`0x1F`) and anything with a
decimal point or exponent are left alone -- float arithmetic in Lua can
quietly change a value's subtype (int vs float) in ways that matter to
some library calls (`string.format("%d", ...)`, bitwise ops, etc.), and
getting that subtlety wrong is a worse outcome than simply not obfuscating
a handful of literals. We also only use `+`/`-`/`*`, never `/` or `^`,
for the same reason -- integer operands stay integers under those three.
"""

import random
import re
from typing import List

from .lexer import Token

_INT_RE = re.compile(r"^[0-9]+$")


def _render(v: int) -> str:
    return str(v) if v >= 0 else f"(-{-v})"


def _expr_for(n: int, rng: random.Random, depth: int = 1) -> str:
    """Build a parenthesised expression that evaluates to exactly `n`."""
    template = rng.choice(["add_sub", "split_add", "mul_div_safe"])

    if template == "add_sub":
        k = rng.randint(1, 9999)
        inner = f"({_render(n)} + {k}) - {k}"
    elif template == "split_add":
        split = rng.randint(-9999, 9999)
        a = split
        b = n - split
        inner = f"{_render(a)} + {_render(b)}"
    else:
        # mul_div_safe: only used when n has a usable small integer
        # factor, so the multiply has a nice-looking partner; falls back
        # to add_sub otherwise. No division is ever emitted.
        factor = None
        for f in (2, 3, 4, 5, 6, 7):
            if n % f == 0:
                factor = f
                break
        if factor is None:
            k = rng.randint(1, 9999)
            inner = f"({_render(n)} + {k}) - {k}"
        else:
            inner = f"{_render(factor)} * {_render(n // factor)}"

    if depth > 1:
        # occasionally nest one level deeper for a junkier look
        return f"({inner})"
    return f"({inner})"


def obfuscate_numbers(tokens: List[Token], rng: random.Random,
                       max_value: int = 10 ** 12) -> int:
    """Mutates eligible NUMBER tokens in place into RAW arithmetic
    expressions. Returns the count of literals touched."""
    count = 0
    for t in tokens:
        if t.type != "NUMBER":
            continue
        if not _INT_RE.match(t.value):
            continue  # skip hex / float / scientific-notation literals
        n = int(t.value)
        if n > max_value:
            continue  # avoid overflow-adjacent silliness on huge literals
        t.value = _expr_for(n, rng)
        t.type = "RAW"
        count += 1
    return count
