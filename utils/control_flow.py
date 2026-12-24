"""
utils/control_flow.py
=======================
Control-flow flattening: a function's straight-line sequence of top-level
statements is rewritten into a `while` loop driven by a numeric state
variable, with each original statement living in its own `elseif`
branch -- so a static read of the file no longer shows the statements in
their real execution order.

Only ever applied to a *function body*, never to a loop body, specifically
because `break` cannot safely be wrapped in a synthetic loop (see
blocks.contains_depth0_break) -- a function body can never contain a
depth-0 `break` in valid Lua to begin with, which is what makes this
transform safe there. `goto`/labels are also refused outright, since Lua
cannot jump between branches of an if/elseif chain the way flattening
would require (blocks.contains_goto_or_label).

The one real correctness hazard with "flatten via if/elseif branches" is
that each branch is its own Lua block, so a `local` declared inside one
branch would vanish by the time a later branch needed it. We solve this
by *hoisting*: every top-level `local` is pulled out as a blank
declaration placed before the loop, and the original statement becomes a
plain assignment in its original position. This is always safe to do
*after* renamer.py has already run, because every declared name by then
is already globally unique for this file (renamer never reuses a
generated name) -- so hoisting can never introduce a name collision that
wasn't already impossible.
"""

import random
from typing import List, Optional, Tuple

from .lexer import Token
from .namegen import NameGenerator
from .blocks import (
    top_level_function_spans, body_start_after_params,
    split_top_level_statements, contains_goto_or_label,
    contains_depth0_break, contains_depth0_continue,
)


def _parse_local_function(chunk: List[Token]):
    if len(chunk) < 3:
        return None
    if not (chunk[0].type == "KEYWORD" and chunk[0].value == "local"):
        return None
    if not (chunk[1].type == "KEYWORD" and chunk[1].value == "function"):
        return None
    if chunk[2].type != "NAME":
        return None
    return chunk[2].value, chunk[3:]  # name, rest (starts with '(')


def _parse_local_decl(chunk: List[Token]):
    if not chunk or not (chunk[0].type == "KEYWORD" and chunk[0].value == "local"):
        return None
    if len(chunk) > 1 and chunk[1].type == "KEYWORD" and chunk[1].value == "function":
        return None  # handled by _parse_local_function instead
    names = []
    i, n = 1, len(chunk)
    while i < n and chunk[i].type == "NAME":
        names.append(chunk[i].value)
        i += 1
        if i < n and chunk[i].value == ":":
            # Luau type annotation -- skip to the next ',' or '=' (or a
            # keyword, which can't legally appear in a type here, so
            # treat it as "annotation ended unexpectedly" and stop).
            i += 1
            while i < n and chunk[i].value not in (",", "=") and chunk[i].type != "KEYWORD":
                i += 1
        if i < n and chunk[i].value == ",":
            i += 1
            continue
        break
    if not names:
        return None
    if i < n and chunk[i].value == "=":
        init_tokens = chunk[i + 1:]
    elif i >= n:
        init_tokens = None
    else:
        return None  # unexpected trailing tokens -- bail, treat as opaque
    return names, init_tokens


def _eligible(body_tokens: List[Token]) -> bool:
    if contains_goto_or_label(body_tokens):
        return False
    if contains_depth0_break(body_tokens):
        return False
    if contains_depth0_continue(body_tokens):
        return False
    return True


def _flatten_body(body_tokens: List[Token], rng: random.Random,
                   namegen: NameGenerator) -> Tuple[Optional[List[Token]], int]:
    """Returns (new_body_tokens_or_None, statements_flattened). None means
    "left unchanged" (not eligible, or not worth it)."""
    if not _eligible(body_tokens):
        return None, 0

    chunks = split_top_level_statements(body_tokens)
    if len(chunks) < 2:
        return None, 0

    hoisted_names: List[str] = []
    rewritten_chunks: List[List[Token]] = []

    for chunk in chunks:
        as_fn = _parse_local_function(chunk)
        if as_fn is not None:
            name, rest = as_fn
            hoisted_names.append(name)
            rewritten_chunks.append(
                [Token("NAME", name), Token("OP", "="), Token("KEYWORD", "function")] + rest
            )
            continue

        as_decl = _parse_local_decl(chunk)
        if as_decl is not None:
            names, init_tokens = as_decl
            hoisted_names.extend(names)
            if init_tokens is None:
                rewritten_chunks.append([])  # declaration only; nothing left to do here
            else:
                lhs: List[Token] = []
                for idx, nm in enumerate(names):
                    if idx:
                        lhs.append(Token("OP", ","))
                    lhs.append(Token("NAME", nm))
                rewritten_chunks.append(lhs + [Token("OP", "=")] + init_tokens)
            continue

        rewritten_chunks.append(chunk)

    # Hoisting turns each branch-local `local x = ...` into a plain
    # assignment to a single declaration placed before the loop. That is
    # only safe when every hoisted name is distinct: if two statements in
    # this body declare the SAME name (two `local x` lines shadowing each
    # other, or the same name reused), merging them into one hoisted
    # binding would silently change the program's scoping. renamer.py
    # guarantees uniqueness when it runs (it never reuses a generated
    # name), so this can only happen when variable renaming was disabled
    # (--no-rename-vars). Rather than risk it, leave such a body
    # unflattened -- it still gets every other obfuscation pass.
    if len(set(hoisted_names)) != len(hoisted_names):
        return None, 0

    state_var = namegen.new()
    n = len(rewritten_chunks)
    state_ids = rng.sample(range(1000, 999999), n)

    out: List[Token] = []

    if hoisted_names:
        out.append(Token("KEYWORD", "local"))
        for idx, nm in enumerate(hoisted_names):
            if idx:
                out.append(Token("OP", ","))
            out.append(Token("NAME", nm))
        out.append(Token("NEWLINE", "\n"))

    out.append(Token("KEYWORD", "local"))
    out.append(Token("NAME", state_var))
    out.append(Token("OP", "="))
    out.append(Token("RAW", str(state_ids[0])))
    out.append(Token("NEWLINE", "\n"))

    out.append(Token("KEYWORD", "while"))
    out.append(Token("NAME", state_var))
    out.append(Token("OP", "~="))
    out.append(Token("RAW", "0"))
    out.append(Token("KEYWORD", "do"))
    out.append(Token("NEWLINE", "\n"))

    order = list(range(n))
    rng.shuffle(order)
    for pos, idx in enumerate(order):
        connector = "if" if pos == 0 else "elseif"
        next_state = state_ids[idx + 1] if idx + 1 < n else 0
        out.append(Token("KEYWORD", connector))
        out.append(Token("NAME", state_var))
        out.append(Token("OP", "=="))
        out.append(Token("RAW", str(state_ids[idx])))
        out.append(Token("KEYWORD", "then"))
        out.append(Token("NEWLINE", "\n"))
        out.extend(rewritten_chunks[idx])
        out.append(Token("NEWLINE", "\n"))
        branch = rewritten_chunks[idx]
        is_return = bool(branch) and branch[0].type == "KEYWORD" and branch[0].value == "return"
        if not is_return:
            # `return` must be the LAST statement of a Lua block -- Lua's
            # grammar forbids anything (even an assignment) after it in
            # the same block. Since a top-level `return` can only ever be
            # the function body's own final statement in valid input
            # (anything textually after it would already have been
            # invalid before we touched the file), it's always safe to
            # just omit the state-transition line here instead: the
            # `return` already exits the function, so that line would be
            # both illegal and dead code anyway.
            out.append(Token("NAME", state_var))
            out.append(Token("OP", "="))
            out.append(Token("RAW", str(next_state)))
            out.append(Token("NEWLINE", "\n"))
    out.append(Token("KEYWORD", "end"))
    out.append(Token("NEWLINE", "\n"))

    out.append(Token("KEYWORD", "end"))
    out.append(Token("NEWLINE", "\n"))

    return out, n


def flatten_control_flow(tokens: List[Token], rng: random.Random,
                          namegen: NameGenerator) -> Tuple[int, int]:
    """Mutates `tokens` (the file's canonical token list) in place.
    Returns (functions_flattened, functions_skipped)."""
    spans = top_level_function_spans(tokens)
    flattened = 0
    skipped = 0
    for fn_idx, paren_idx, end_idx in sorted(spans, key=lambda s: s[0], reverse=True):
        body_start = body_start_after_params(tokens, paren_idx)
        body = tokens[body_start:end_idx]
        new_body, count = _flatten_body(body, rng, namegen)
        if new_body is None:
            skipped += 1
            continue
        tokens[body_start:end_idx] = new_body
        flattened += 1
    return flattened, skipped
