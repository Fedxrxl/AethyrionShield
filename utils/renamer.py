"""
utils/renamer.py
==================
Scope-aware renaming of both variables AND functions that are actually
*defined* in the input source.

Identifiers that are only ever referenced -- a call to `print`, a lookup
of `string.format`, a callback parameter nobody declares here -- are never
touched, because we can't know every place such a name might be read from
outside this one file. Anything the file itself declares (`local x`,
loop/function parameters, `local function foo`, a plain top-level
`function foo()`, or `foo = function() ... end`) is fair game, and every
one of its uses within the file gets rewritten consistently.

This is a straightforward extension of scope-aware renaming: the single
addition for "function renaming" is that a plain `function NAME(...)`
statement (no local keyword, no dots/colons) or a `NAME = function(...)`
assignment now *declares* NAME (into the global/file scope) instead of
being left alone the way an untouched external reference is -- as long as
NAME isn't already a known local in some enclosing scope, in which case
that existing binding is reused (so a `local` upvalue later reassigned to
a function still only has the one name).
"""

import random
from collections import OrderedDict
from typing import List, Optional, Set

from .lexer import Token
from .namegen import NameGenerator

PROTECTED_NAMES = {"self"}


def _prescan_global_declarations(sig_tokens: List[Token]) -> "OrderedDict[str, bool]":
    """Read-only first pass: finds every name this file defines as a
    *global* -- a bare `NAME = ...` / `NAME, NAME2, ... = ...` assignment
    with no `local` keyword, or a plain `function NAME(...)` statement
    (no `local`, no dots/colons) -- wherever it appears in the file, so
    the real pass below can pre-seed every one of them into the
    file-level scope before it starts.

    Without this, a name that's *read* earlier in the file than the line
    that assigns it would be renamed inconsistently: a single
    left-to-right pass only learns a bare name is a declared global the
    moment it reaches that name's own `NAME = ...` line, so any read of
    it that appears earlier in the file (extremely common -- a handler
    function defined near the top that reads a global only assigned
    further down, e.g. `Character = LocalPlayer.Character` after several
    functions that already reference `Character`) would see the
    un-renamed original name while the later assignment renames it to
    something else, silently splitting one global into two and breaking
    the script at runtime. Pre-seeding fixes this regardless of
    declaration order, the same way Lua itself doesn't care where in the
    file a global is first assigned relative to where it's read, only
    what has executed by the time the read actually runs.

    Only tracks bracket nesting (`()[]{}`), not do/end or function-body
    nesting, because that's all real Lua needs too: an unqualified
    assignment is a global assignment regardless of how many `if`/`do`/
    function blocks lexically contain it -- only being inside a table
    constructor or call/arg list (which these bracket characters do
    track) rules it out. A mixed bare/indexed assignment list such as
    `a, t.x = 1, 2` is a known, deliberately-unhandled edge case (same
    spirit as this project's other "ambiguous syntax" limitations): the
    chain scan aborts as soon as it hits a non-bare name, so `a` is
    missed too in that case."""
    found: "OrderedDict[str, bool]" = OrderedDict()
    depth = 0
    n = len(sig_tokens)
    i = 0
    while i < n:
        tok = sig_tokens[i]
        val = tok.value

        if tok.type == "OP" and val in ("(", "[", "{"):
            depth += 1
            i += 1
            continue
        if tok.type == "OP" and val in (")", "]", "}"):
            if depth > 0:
                depth -= 1
            i += 1
            continue

        if depth == 0 and tok.type == "KEYWORD" and val == "function":
            prev_tok = sig_tokens[i - 1] if i > 0 else None
            if not (prev_tok and prev_tok.type == "KEYWORD" and prev_tok.value == "local"):
                j = i + 1
                if j < n and sig_tokens[j].type == "NAME":
                    name = sig_tokens[j].value
                    k = j + 1
                    dotted = k < n and sig_tokens[k].value in (".", ":")
                    if not dotted:
                        found[name] = True
            i += 1
            continue

        if depth == 0 and tok.type == "NAME":
            prev_tok = sig_tokens[i - 1] if i > 0 else None
            if prev_tok and (
                (prev_tok.type == "KEYWORD" and prev_tok.value in ("local", "for"))
                or prev_tok.value in (".", ":")
            ):
                i += 1
                continue
            # Try to parse NAME (',' NAME)* '=' starting here, entirely
            # read-only: nothing is recorded unless the whole chain is
            # confirmed to end in a bare '=' (not '==', and not broken by
            # a '.'/'['/':' suffix on one of the names, which would mean
            # it's an indexed/field assignment target, not a bare name).
            j = i
            names: List[str] = []
            ok = True
            while True:
                if j >= n or sig_tokens[j].type != "NAME":
                    ok = False
                    break
                names.append(sig_tokens[j].value)
                j += 1
                if j >= n:
                    ok = False
                    break
                if sig_tokens[j].value == ",":
                    j += 1
                    continue
                if sig_tokens[j].value == "=":
                    break
                ok = False
                break
            if ok:
                after_eq = sig_tokens[j + 1] if j + 1 < n else None
                is_func = bool(
                    len(names) == 1
                    and after_eq is not None
                    and after_eq.type == "KEYWORD"
                    and after_eq.value == "function"
                )
                for nm in names:
                    found[nm] = found.get(nm, False) or is_func
                i = j  # resume scanning at the '=' token itself
                continue
            i += 1
            continue

        i += 1

    return found


class RenameResult:
    def __init__(self):
        self.variables_renamed = {}   # old_name -> new_name (locals, params, loop vars)
        self.functions_renamed = {}   # old_name -> new_name (defined functions only)
        self.global_function_names: Set[str] = set()  # new names of file-level fns


def rename_identifiers(sig_tokens: List[Token], rng: random.Random,
                        namegen: NameGenerator,
                        rename_vars: bool = True,
                        rename_functions: bool = True) -> RenameResult:
    """Mutates NAME tokens in `sig_tokens` in place (shared Token objects
    with the full stream, so the mutation is visible on reassembly).
    `sig_tokens` must be the *significant* tokens only (no SPACE/NEWLINE/
    COMMENT)."""

    result = RenameResult()
    scopes: List[dict] = [{}]  # scopes[0] = file-level ("global") scope
    # which scope-dict entries are *function* definitions (for reporting
    # only -- renaming mechanics are identical to variables once declared)
    function_bindings: Set[int] = set()  # id(dict) ... not usable as key by value
    # simpler: track declared-as-function names per declare() call instead
    func_declared_names: Set[str] = set()

    pending_do = 0
    new_var_name = namegen  # single shared generator instance

    def declare(name: str, into_global: bool = False, is_function: bool = False) -> Optional[str]:
        if name in PROTECTED_NAMES:
            return None
        if is_function and not rename_functions:
            return None
        if not is_function and not rename_vars:
            return None
        nn = new_var_name.new()
        target_scope = scopes[0] if into_global else scopes[-1]
        target_scope[name] = nn
        if is_function:
            func_declared_names.add(name)
            result.functions_renamed[name] = nn
            if into_global or target_scope is scopes[0]:
                result.global_function_names.add(nn)
        else:
            result.variables_renamed[name] = nn
        return nn

    def lookup(name: str) -> Optional[str]:
        for frame in reversed(scopes):
            if name in frame:
                return frame[name]
        return None

    # Pre-seed every bare (non-local) global this file declares --
    # `NAME = ...` / `NAME, NAME2 = ...` with no `local`, or a plain
    # `function NAME(...)` statement -- into the file-level scope before
    # the left-to-right pass below even starts. Without this, a *plain
    # variable* global (e.g. `X = x`, `y = y`) was never renamed at all:
    # the pass below only ever treats a bare `NAME = ...` as a fresh
    # declaration when NAME isn't already known AND the right-hand side
    # is `function` -- any other bare global assignment just fell through
    # untouched, leaving the exact raw names a person would grep for.
    # Pre-seeding here also fixes the forward-reference case the
    # docstring above warns about: a global *read* earlier in the file
    # than the line that assigns it now sees the same renamed identity
    # instead of the untouched original.
    for _g_name, _g_is_func in _prescan_global_declarations(sig_tokens).items():
        declare(_g_name, into_global=True, is_function=_g_is_func)

    # Bracket-nesting stack (against the raw input tokens) so the
    # "is this a table-constructor key?" check below can require being
    # actually inside an open '{' -- without this, `local a, b = f()`
    # and a plain multi-assignment `a, b = 1, 2` share the exact same
    # local shape (',' NAME '=') as a named table key like `{a, b=1}`,
    # and a reassignment to an already-declared local (`a, b = b, a`)
    # would silently fail to be renamed.
    bracket_stack: List[str] = []
    _OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
    _CLOSERS = {")", "]", "}"}

    n = len(sig_tokens)
    i = 0
    while i < n:
        tok = sig_tokens[i]
        prev_tok = sig_tokens[i - 1] if i > 0 else None
        next_tok = sig_tokens[i + 1] if i + 1 < n else None

        if tok.type == "OP" and tok.value in _OPEN_TO_CLOSE:
            bracket_stack.append(tok.value)
        elif tok.type == "OP" and tok.value in _CLOSERS and bracket_stack:
            bracket_stack.pop()

        if tok.type == "KEYWORD":
            if tok.value in ("for", "while"):
                scopes.append({})
                pending_do += 1
                if tok.value == "for":
                    j = i + 1
                    while j < n and sig_tokens[j].type == "NAME":
                        nn = declare(sig_tokens[j].value)
                        if nn:
                            sig_tokens[j].value = nn
                        j += 1
                        if j < n and sig_tokens[j].value == ",":
                            j += 1
                            continue
                        break
                    i = j
                    continue
                i += 1
                continue

            if tok.value == "function":
                # optional dotted/colon name path: NAME ('.'|':' NAME)*
                j = i + 1
                base_name_idx = None
                is_dotted = False
                if j < n and sig_tokens[j].type == "NAME":
                    base_name_idx = j
                    j += 1
                    while j < n and sig_tokens[j].value in (".", ":"):
                        is_dotted = True
                        j += 1
                        if j < n and sig_tokens[j].type == "NAME":
                            j += 1
                        else:
                            break

                if base_name_idx is not None:
                    base_name = sig_tokens[base_name_idx].value
                    if is_dotted:
                        # `function obj.method()` / `function obj:method()`
                        # -- only the base object reference may already be
                        # a known local; the method/field segment itself
                        # is never renamed (it's a table key, not a
                        # variable).
                        existing = lookup(base_name)
                        if existing is not None:
                            sig_tokens[base_name_idx].value = existing
                    else:
                        # Plain `function NAME(...)` -- this DEFINES NAME.
                        # If NAME is already a known local somewhere
                        # (shadowing an earlier `local NAME`), reuse that
                        # binding; otherwise this creates a new *global*
                        # binding, exactly like an unqualified assignment
                        # to an undeclared name would in real Lua.
                        existing = lookup(base_name)
                        if existing is not None:
                            sig_tokens[base_name_idx].value = existing
                        else:
                            nn = declare(base_name, into_global=True, is_function=True)
                            if nn:
                                sig_tokens[base_name_idx].value = nn

                # Now expect '(' and rename its parameters as locals of
                # the function's own (new) scope.
                scopes.append({})
                k = j
                if k < n and sig_tokens[k].value == "(":
                    k += 1
                    depth = 1
                    start = k
                    while k < n and depth > 0:
                        v = sig_tokens[k].value
                        if v == "(":
                            depth += 1
                        elif v == ")":
                            depth -= 1
                            if depth == 0:
                                break
                        elif sig_tokens[k].type == "NAME" and depth == 1:
                            prv = sig_tokens[k - 1].value
                            if prv in ("(", ","):
                                nn = declare(sig_tokens[k].value)
                                if nn:
                                    sig_tokens[k].value = nn
                        k += 1
                    i = k + 1
                    continue
                i = k
                continue

            if tok.value in ("if", "repeat", "do"):
                if tok.value == "do" and pending_do > 0:
                    pending_do -= 1
                else:
                    scopes.append({})
                i += 1
                continue

            if tok.value == "end":
                if len(scopes) > 1:
                    scopes.pop()
                i += 1
                continue

            if tok.value == "until":
                if len(scopes) > 1:
                    scopes.pop()
                i += 1
                continue

            if tok.value == "local":
                if next_tok and next_tok.value == "function":
                    name_idx = i + 2
                    if name_idx < n and sig_tokens[name_idx].type == "NAME":
                        nn = declare(sig_tokens[name_idx].value, is_function=True)
                        if nn:
                            sig_tokens[name_idx].value = nn
                    # Fully handle the function's own scope/parameters here
                    # rather than falling through into the generic
                    # 'function' keyword branch below: that branch's name
                    # detection would otherwise see the NAME we just
                    # renamed and mistake it for a brand-new (unrelated)
                    # global function definition, renaming it a second
                    # time.
                    scopes.append({})
                    k = name_idx + 1
                    if k < n and sig_tokens[k].value == "(":
                        k += 1
                        depth = 1
                        while k < n and depth > 0:
                            v = sig_tokens[k].value
                            if v == "(":
                                depth += 1
                            elif v == ")":
                                depth -= 1
                                if depth == 0:
                                    break
                            elif sig_tokens[k].type == "NAME" and depth == 1:
                                prv = sig_tokens[k - 1].value
                                if prv in ("(", ","):
                                    pnn = declare(sig_tokens[k].value)
                                    if pnn:
                                        sig_tokens[k].value = pnn
                            k += 1
                        i = k + 1
                        continue
                    i = k
                    continue
                else:
                    j = i + 1
                    while j < n and sig_tokens[j].type == "NAME":
                        nn = declare(sig_tokens[j].value)
                        if nn:
                            sig_tokens[j].value = nn
                        j += 1
                        if j < n and sig_tokens[j].value == ":":
                            j += 1
                            while (
                                j < n
                                and sig_tokens[j].value not in (",", "=")
                                and sig_tokens[j].type != "KEYWORD"
                            ):
                                j += 1
                        if j < n and sig_tokens[j].value == ",":
                            j += 1
                            continue
                        break
                    i = j
                    continue

            i += 1
            continue

        if tok.type == "NAME":
            is_field_access = bool(prev_tok and prev_tok.value in (".", ":"))
            is_table_key = bool(
                prev_tok
                and prev_tok.value in ("{", ",")
                and next_tok
                and next_tok.value == "="
                and bracket_stack and bracket_stack[-1] == "{"
            )
            if not is_field_access and not is_table_key:
                # Plain `NAME = function(...)` assignment that isn't
                # already a known binding anywhere also counts as a
                # function *definition* for renaming purposes (mirrors
                # the `function NAME(...)` case above).
                is_new_global_fn_assign = (
                    next_tok and next_tok.value == "="
                    and lookup(tok.value) is None
                    and (prev_tok is None or prev_tok.value not in (".", ":"))
                )
                if is_new_global_fn_assign:
                    after_eq = sig_tokens[i + 2] if i + 2 < n else None
                    if after_eq and after_eq.type == "KEYWORD" and after_eq.value == "function":
                        nn = declare(tok.value, into_global=True, is_function=True)
                        if nn:
                            tok.value = nn
                        i += 1
                        continue
                renamed = lookup(tok.value)
                if renamed is not None:
                    tok.value = renamed
            i += 1
            continue

        i += 1

    return result
