"""
utils/dead_code.py
====================
Dead-code injection: always-false guarded blocks scattered between real
statements (file level and inside every top-level function body), each
containing a little fake-looking logic that can never actually run.

Safety: every template's guard condition is a closed, self-evaluating
expression that is always false regardless of anything else in the
program (no reference to real variables, no reliance on global state),
so there is no way for it to accidentally become true and no way for it
to observably affect program behaviour even if a future Lua implementation
changed some unrelated detail.
"""

import random
from typing import List

from .lexer import Token
from .namegen import NameGenerator
from .blocks import scatter_into_all_blocks, contains_goto_or_label

_FALSE_GUARDS = [
    '(3 * 3) == 10',
    'type(1) == "string"',
    '("x" == "y")',
    '(1 == 2)',
    '(10 % 3) == 0',
    'false',
]


def _make_dead_code_tokens(rng: random.Random, namegen: NameGenerator) -> List[Token]:
    guard = rng.choice(_FALSE_GUARDS)
    n1 = namegen.new()
    n2 = namegen.new()
    a = rng.randint(1, 9999)
    b = rng.randint(1, 9999)
    body_templates = [
        f"local {n1} = ({a} + {b}); local {n2} = {n1} * 2",
        f"local {n1} = {rng.choice(['true', 'false'])}; if {n1} then local {n2} = {a} end",
        f"for {n1} = 1, {rng.randint(2, 5)} do local {n2} = {n1} * {b} end",
    ]
    body = rng.choice(body_templates)
    stmt = f"if {guard} then {body} end"
    return [Token("RAW", stmt)]


def insert_dead_code(tokens: List[Token], rng: random.Random,
                      namegen: NameGenerator, count_per_block: int) -> int:
    """Mutates `tokens` in place. Returns the total number of dead-code
    blocks inserted across the file level and every top-level function
    body."""
    if count_per_block <= 0:
        return 0
    # Same goto/label safety reasoning as junk.py: skip any block whose
    # scoping a new inserted statement could disturb.
    return scatter_into_all_blocks(
        tokens, rng,
        make_filler_tokens=lambda: _make_dead_code_tokens(rng, namegen),
        count_per_block=count_per_block,
        skip_predicate=contains_goto_or_label,
    )
