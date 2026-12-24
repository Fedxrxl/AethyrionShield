"""
utils/junk.py
==============
Junk instructions: inert, self-contained statements scattered in between
*real* statements throughout the file -- both at the file's top level and
independently inside every top-level function body -- rather than just
dumped once at the top. Each one only ever declares its own fresh,
never-referenced local, so it can never collide with or shadow anything
that matters, and has zero observable effect on behaviour.
"""

import random
from typing import List

from .lexer import Token
from .namegen import NameGenerator
from .blocks import scatter_into_all_blocks, contains_goto_or_label


def _make_junk_tokens(rng: random.Random, namegen: NameGenerator) -> List[Token]:
    name = namegen.new()
    a = rng.randint(1, 9999)
    b = rng.randint(1, 9999)
    op = rng.choice(["+", "-", "*"])
    templates = [
        f"local {name} = ({a} {op} {b})",
        f"local {name} = {rng.choice(['true', 'false'])}",
        f"local {name} = ({a} {op} {b}) * {rng.randint(1, 9)}",
    ]
    return [Token("RAW", rng.choice(templates))]


def insert_junk(tokens: List[Token], rng: random.Random,
                 namegen: NameGenerator, count_per_block: int) -> int:
    """Mutates `tokens` (the full file's canonical token list, NEWLINE
    tokens retained, SPACE/COMMENT already stripped) in place. Returns
    the total number of junk statements inserted across the file level
    and every top-level function body."""
    if count_per_block <= 0:
        return 0
    # Blocks containing a goto/label are skipped entirely: inserting a
    # fresh local declaration between a label and the goto that targets
    # it (in either direction) can change which locals are in scope at
    # the jump, which Lua forbids and lupa/real Lua both reject.
    return scatter_into_all_blocks(
        tokens, rng,
        make_filler_tokens=lambda: _make_junk_tokens(rng, namegen),
        count_per_block=count_per_block,
        skip_predicate=contains_goto_or_label,
    )
