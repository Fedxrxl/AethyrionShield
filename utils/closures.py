"""
utils/closures.py
===================
Closure obfuscation: every file-level function definition (the exact set
renamer.py reports as `global_function_names` -- i.e. `local function
NAME(...)`, plain `function NAME(...)`, or `NAME = function(...)` at file
scope) is moved into one shared dispatch table under a randomised numeric
key, and every reference to that name anywhere in the file -- including
the function calling itself recursively -- is rewritten to the matching
table lookup. A static read of the file no longer shows a direct textual
link between a function's name and its definition; everything routes
through one indirection table instead.

This is a pure, single left-to-right token substitution with NO
reordering of anything: each definition is rewritten exactly where it
already stood (only its three *header* tokens -- `local`, `function`,
NAME -- are swapped for a dispatch-table assignment target), so there is
no risk of disturbing upvalue-capture timing the way hoisting a
definition to a different position in the file could.
"""

import random
from typing import List, Set

from .lexer import Token
from .namegen import NameGenerator


def apply_closures(tokens: List[Token], rng: random.Random,
                    namegen: NameGenerator,
                    global_function_names: Set[str]) -> int:
    """Mutates `tokens` (the file's canonical token list) in place.
    Returns the number of distinct functions routed through the
    dispatch table (0 if there were none to convert)."""
    if not global_function_names:
        return 0

    keys = {name: rng.randint(100000, 999999) for name in global_function_names}
    dispatch_name = namegen.new()

    out: List[Token] = []
    n = len(tokens)
    i = 0
    converted = 0
    bracket_stack: List[str] = []
    _OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
    _CLOSERS = {")", "]", "}"}

    def emit_lookup(name: str):
        out.append(Token("NAME", dispatch_name))
        out.append(Token("OP", "["))
        out.append(Token("RAW", str(keys[name])))
        out.append(Token("OP", "]"))

    while i < n:
        tok = tokens[i]

        if tok.type == "OP" and tok.value in _OPEN_TO_CLOSE:
            bracket_stack.append(tok.value)
        elif tok.type == "OP" and tok.value in _CLOSERS and bracket_stack:
            bracket_stack.pop()

        # local function NAME ( ...
        if (tok.type == "KEYWORD" and tok.value == "local"
                and i + 2 < n and tokens[i + 1].type == "KEYWORD"
                and tokens[i + 1].value == "function"
                and tokens[i + 2].type == "NAME"
                and tokens[i + 2].value in global_function_names):
            name = tokens[i + 2].value
            emit_lookup(name)
            out.append(Token("OP", "="))
            out.append(Token("KEYWORD", "function"))
            converted += 1
            i += 3
            continue

        # plain function NAME ( ...   (never a dotted/colon path)
        if (tok.type == "KEYWORD" and tok.value == "function"
                and i + 1 < n and tokens[i + 1].type == "NAME"
                and tokens[i + 1].value in global_function_names
                and not (i + 2 < n and tokens[i + 2].value in (".", ":"))):
            name = tokens[i + 1].value
            emit_lookup(name)
            out.append(Token("OP", "="))
            out.append(Token("KEYWORD", "function"))
            converted += 1
            i += 2
            continue

        # NAME = function ( ...   (plain global assignment form)
        if (tok.type == "NAME" and tok.value in global_function_names
                and i + 2 < n and tokens[i + 1].value == "="
                and tokens[i + 2].type == "KEYWORD" and tokens[i + 2].value == "function"
                and not (i > 0 and tokens[i - 1].value in (".", ":"))):
            emit_lookup(tok.value)
            converted += 1  # counts this redefinition site too; harmless if it
            i += 1           # re-counts the same name (functions_converted below dedupes)
            continue

        # Any other reference to a known global function name -- a call,
        # a value passed around, a recursive self-call inside its own
        # body, ... -- gets routed through the dispatch table too, unless
        # it's actually a field/table-key use of an unrelated name that
        # happens to collide textually (defensive; in practice renamer's
        # generated names never collide with original field names).
        if tok.type == "NAME" and tok.value in global_function_names:
            prev_tok = tokens[i - 1] if i > 0 else None
            next_tok = tokens[i + 1] if i + 1 < n else None
            is_field_access = bool(prev_tok and prev_tok.value in (".", ":"))
            is_table_key = bool(
                prev_tok and prev_tok.value in ("{", ",")
                and next_tok and next_tok.value == "="
                and bracket_stack and bracket_stack[-1] == "{"
            )
            if is_field_access or is_table_key:
                out.append(tok)
                i += 1
                continue
            emit_lookup(tok.value)
            i += 1
            continue

        out.append(tok)
        i += 1

    tokens[:] = out

    functions_converted = len(global_function_names)
    if functions_converted:
        header = [
            Token("KEYWORD", "local"), Token("NAME", dispatch_name),
            Token("OP", "="), Token("OP", "{"), Token("OP", "}"),
            Token("NEWLINE", "\n"),
        ]
        tokens[:0] = header
    return functions_converted
