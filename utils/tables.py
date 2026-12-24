r"""
utils/tables.py
=================
Table/field obfuscation: a plain dot-field access (`obj.field`) is
rewritten to bracket form with the key spelled as `\ddd` decimal escapes
(`obj["\102\105\101\108\100"]`), and a named table-constructor key
(`{ field = 1 }`) is rewritten the same way (`{ ["\..."] = 1 } `). Both
forms index the exact same key string at runtime, so reads and writes
stay consistent with each other as long as every occurrence is encoded
the same way (which it is -- see constants.encode_literal).

This is semantically a no-op in real Lua: `t.field` and `t["field"]` (and
`{field=1}` / `{["field"]=1}`) are defined to be identical, for *any*
table including the standard library ones (`string.format` and
`string["format"]` are the same call) -- so this applies uniformly and
never changes behaviour.

Deliberately left untouched, for safety:
  * colon method calls (`obj:method(...)`) -- rewriting these requires
    restructuring the call itself (`obj["method"](obj, ...)`), which is a
    bigger, riskier change for comparatively little extra obfuscation.
  * dotted *function definition* paths (`function obj.method() ... end`)
    -- turning this into `obj["method"] = function() ... end` is also
    possible but is a statement-shape rewrite rather than a token swap;
    skipped here to keep this pass a pure, safe substitution.
  * already-bracketed keys (`{[expr] = 1}`) and positional entries
    (`{1, 2, 3}`).

rename_safe_keys() below is a different, much stronger (and much more
restricted) technique: instead of just re-spelling a key's *existing*
string, it actually changes what the key string IS, everywhere, which
only stays correct if literally every read of it is something this file
controls -- see its own docstring for exactly what that requires and
rules out (most importantly: it must never be used for an object whose
field names are interpreted by something outside this file, such as a
Roblox Instance's real properties).
"""

import random
from typing import Dict, List, Optional, Tuple

from .lexer import Token
from .constants import encode_literal, lua_unescape


_OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = {")", "]", "}"}


def obfuscate_tables(tokens: List[Token], rng: random.Random) -> int:
    """Mutates `tokens` in place. Returns the number of field
    accesses / table keys rewritten. Must run on the full significant
    token list (no SPACE/NEWLINE) so prev/next-token checks are
    meaningful; callers re-merge trivia afterwards same as other passes."""
    out: List[Token] = []
    count = 0
    n = len(tokens)
    i = 0

    # A named key (`field = value`) and the target of a plain multiple
    # assignment/declaration (`local a, b = f()` / `a, b = f()`) share
    # the exact same local token shape: `(','|'{') NAME '='`. The only
    # real difference is *context* -- a named key only means that inside
    # an actually-open `{ ... }`. We track the bracket-nesting stack
    # against the ORIGINAL input tokens (not our rewritten output) so we
    # can tell the two apart and only treat it as a key when the
    # innermost open bracket is really a `{`.
    bracket_stack: List[str] = []

    while i < n:
        tok = tokens[i]

        if tok.type == "OP" and tok.value in _OPEN_TO_CLOSE:
            bracket_stack.append(tok.value)
        elif tok.type == "OP" and tok.value in _CLOSERS and bracket_stack:
            bracket_stack.pop()

        # Skip rewriting anywhere inside a `function NAME(.NAME|:NAME)*`
        # definition header -- these dotted/colon segments are
        # declaration sites, not plain field reads.
        if tok.type == "KEYWORD" and tok.value == "function":
            out.append(tok)
            j = i + 1
            if j < n and tokens[j].type == "NAME":
                out.append(tokens[j])
                j += 1
                while j < n and tokens[j].value in (".", ":"):
                    out.append(tokens[j])
                    j += 1
                    if j < n and tokens[j].type == "NAME":
                        out.append(tokens[j])
                        j += 1
                    else:
                        break
            i = j
            continue

        prev_tok = out[-1] if out else None
        next_tok = tokens[i + 1] if i + 1 < n else None

        # --- dot field access: NAME? '.' NAME -> '[' key ']' ---
        if (
            tok.type == "OP" and tok.value == "."
            and next_tok is not None and next_tok.type == "NAME"
            and prev_tok is not None
            and (prev_tok.type in ("NAME",) or prev_tok.value in (")", "]"))
        ):
            field_name = next_tok.value
            encoded = encode_literal(field_name.encode("utf-8"))
            out.append(Token("OP", "["))
            out.append(Token("STRING", encoded))
            out.append(Token("OP", "]"))
            count += 1
            i += 2  # consumed '.' and the NAME
            continue

        # --- table constructor named key: ('{'|',') NAME '=' (not '==') ---
        # Gated on actually being inside an open '{' right now (not just
        # preceded by '{'/',' textually) so this never misfires on a
        # plain multiple-assignment/declaration list like
        # `local a, b = f()` or `x, y = 1, 2`, which has the exact same
        # local token shape but means something completely different.
        if (
            tok.type == "NAME"
            and prev_tok is not None and prev_tok.value in ("{", ",")
            and next_tok is not None and next_tok.value == "="
            and bracket_stack and bracket_stack[-1] == "{"
        ):
            encoded = encode_literal(tok.value.encode("utf-8"))
            out.append(Token("OP", "["))
            out.append(Token("STRING", encoded))
            out.append(Token("OP", "]"))
            count += 1
            i += 1
            continue

        out.append(tok)
        i += 1

    tokens[:] = out
    return count


def _sig_view(tokens: List[Token]) -> Tuple[List[Token], List[int]]:
    sig: List[Token] = []
    real_idx: List[int] = []
    for i, t in enumerate(tokens):
        if t.type not in ("SPACE", "NEWLINE"):
            sig.append(t)
            real_idx.append(i)
    return sig, real_idx


def _match_bracket(sig: List[Token], open_k: int) -> Optional[int]:
    """sig[open_k] must be an OP token with value in '(','[','{'. Returns
    the sig-index of its matching closer, or None if unbalanced."""
    depth = 0
    for k in range(open_k, len(sig)):
        t = sig[k]
        if t.type == "OP" and t.value in _OPEN_TO_CLOSE:
            depth += 1
        elif t.type == "OP" and t.value in _CLOSERS:
            depth -= 1
            if depth == 0:
                return k
    return None


def _split_entries(sig: List[Token], start: int, end: int) -> List[Tuple[int, int]]:
    """Split a table-constructor body sig[start:end] (the span strictly
    between its braces) into entries at top-level ',' / ';' (depth 0
    relative to this span)."""
    entries: List[Tuple[int, int]] = []
    depth = 0
    cur_start = start
    k = start
    while k < end:
        t = sig[k]
        if t.type == "OP" and t.value in _OPEN_TO_CLOSE:
            depth += 1
        elif t.type == "OP" and t.value in _CLOSERS:
            depth -= 1
        elif depth == 0 and t.type == "OP" and t.value in (",", ";"):
            if k > cur_start:
                entries.append((cur_start, k))
            cur_start = k + 1
        k += 1
    if end > cur_start:
        entries.append((cur_start, end))
    return entries


def _catalogue_named_keys(sig: List[Token], start: int, end: int,
                           key_positions: Dict[str, List[int]]) -> None:
    """Walk a table-constructor body (sig[start:end], between its own
    braces) and record every plain `NAME = value` entry's key-token
    sig-index into key_positions[key_name], recursing into any value
    that is *itself* wholly one bare table constructor. Positional
    entries (no key) and already-bracketed keys (`[expr] = value`) are
    deliberately left uncatalogued -- and, just as deliberately, never
    recursed into even when their value is a table constructor, since
    this project has no way to verify how such a key is really reached
    at runtime (see obfuscate_tables' own docstring for the same
    reasoning about bracketed keys)."""
    for (e_start, e_end) in _split_entries(sig, start, end):
        if e_end <= e_start:
            continue
        first = sig[e_start]
        if first.type == "OP" and first.value == "[":
            continue
        if (
            first.type == "NAME"
            and e_start + 1 < e_end
            and sig[e_start + 1].type == "OP" and sig[e_start + 1].value == "="
        ):
            key_positions.setdefault(first.value, []).append(e_start)
            value_start = e_start + 2
            value_end = e_end
            if (
                value_end > value_start
                and sig[value_start].type == "OP" and sig[value_start].value == "{"
            ):
                close_k = _match_bracket(sig, value_start)
                if close_k == value_end - 1:
                    _catalogue_named_keys(sig, value_start + 1, close_k, key_positions)
        # else: positional entry -- nothing to catalogue


def rename_safe_keys(tokens: List[Token], namegen) -> int:
    """Finds every `local NAME = { ... }` declaration whose variable is
    *never* used in the rest of the file except as the root of a chain
    of plain `.field` / `["literal field"]` accesses -- and, only for
    those, actually changes every named key discovered anywhere in that
    literal's structure to a fresh, meaningless name, consistently,
    everywhere it's written or read.

    This is NOT the same thing as obfuscate_tables() above: that pass
    only changes how an unchanged key *string* is spelled in the output
    (still "SearchRadius", just written as decimal escapes); this one
    changes what the key string actually IS. That's a much bigger change
    in what could go wrong, because a key name is data read by whatever
    touches the table -- including, for anything that is NOT a plain
    Lua table you built yourself (a Roblox Instance, a value handed to
    another script, a table walked generically with pairs/ipairs/next,
    or indexed with a computed, non-literal key), code this project has
    no visibility into and cannot verify is safe to break.

    So a table only qualifies at all when every single occurrence of its
    variable, anywhere else in the file, is immediately followed by a
    `.name` or `["literal"]` access -- anything else (passed as a bare
    argument, returned, assigned to another variable, iterated, stored
    inside another table, etc.) disqualifies that whole table and it is
    left completely untouched by this pass (it still goes through
    obfuscate_tables() normally afterwards, same as before this pass
    existed). Within a qualifying table, a chain is renamed literal
    segment by literal segment up to the point (if any) it hits a
    *dynamic* index (`t[someVariable]`) -- common for an array of
    records (`CONFIG.PlantSpeedModes[i].delay`) -- at which point this
    pass simply stops extending that one chain (never anything riskier):
    it does not try to guess what's being indexed, so nothing past that
    point gets renamed, but nothing already confirmed safe is undone
    either.

    Returns the number of distinct keys renamed."""
    sig, real_idx = _sig_view(tokens)
    n = len(sig)
    renamed_count = 0

    k = 0
    while k < n:
        if not (
            sig[k].type == "KEYWORD" and sig[k].value == "local"
            and k + 3 < n
            and sig[k + 1].type == "NAME"
            and sig[k + 2].type == "OP" and sig[k + 2].value == "="
            and sig[k + 3].type == "OP" and sig[k + 3].value == "{"
        ):
            k += 1
            continue

        root_name = sig[k + 1].value
        decl_name_idx = k + 1
        open_k = k + 3
        close_k = _match_bracket(sig, open_k)
        if close_k is None:
            k += 1
            continue

        key_positions: Dict[str, List[int]] = {}
        _catalogue_named_keys(sig, open_k + 1, close_k, key_positions)

        if not key_positions:
            k = close_k + 1
            continue

        # --- safety scan: every OTHER bare occurrence of root_name must
        # start a pure literal dot/bracket-string chain ---
        safe = True
        access_positions: List[Tuple[int, str, bool]] = []  # (sig_idx, key, is_string_token)
        for j in range(n):
            if j == decl_name_idx or (open_k <= j <= close_k):
                continue
            if not (sig[j].type == "NAME" and sig[j].value == root_name):
                continue
            if j > 0 and sig[j - 1].type == "OP" and sig[j - 1].value == ".":
                # someone else's field, coincidentally spelled the same
                # as our variable -- not a reference to it at all
                continue

            m = j + 1
            if not (
                m < n and sig[m].type == "OP" and sig[m].value in (".", "[")
            ):
                safe = False
                break

            while m < n:
                t = sig[m]
                if t.type == "OP" and t.value == "." and m + 1 < n and sig[m + 1].type == "NAME":
                    field_name = sig[m + 1].value
                    if field_name in key_positions:
                        access_positions.append((m + 1, field_name, False))
                    m += 2
                    continue
                if (
                    t.type == "OP" and t.value == "["
                    and m + 2 < n and sig[m + 1].type == "STRING"
                    and sig[m + 2].type == "OP" and sig[m + 2].value == "]"
                ):
                    field_name = lua_unescape(sig[m + 1].value).decode("utf-8", "replace")
                    if field_name in key_positions:
                        access_positions.append((m + 1, field_name, True))
                    m += 3
                    continue
                break  # dynamic/unrecognised segment -- stop *this* chain only
        if not safe:
            k = close_k + 1
            continue

        new_names = {old: namegen.new() for old in key_positions}
        for old, positions in key_positions.items():
            for pos in positions:
                tokens[real_idx[pos]].value = new_names[old]
        for pos, old, is_string_token in access_positions:
            if is_string_token:
                tokens[real_idx[pos]].value = f'"{new_names[old]}"'
            else:
                tokens[real_idx[pos]].value = new_names[old]
        renamed_count += len(new_names)

        k = close_k + 1

    return renamed_count
