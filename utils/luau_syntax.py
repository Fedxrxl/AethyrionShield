"""
utils/luau_syntax.py
======================
Everything Luau adds on top of stock Lua that would otherwise either (a)
confuse the rest of this project's passes, which were all written and
tested against plain Lua grammar, or (b) simply not lex at all. Applied as
ONE early pass, right after tokenize() and before anything else, so every
other file in this project (renamer.py, tables.py, blocks.py,
control_flow.py, ...) stays completely unmodified and keeps operating on
what looks like ordinary untyped Lua.

Guiding principle: the final output still runs on Roblox's real Luau VM,
which understands Luau syntax natively -- so nothing here needs to produce
*stock-Lua-compatible* output as an end in itself. Each piece is handled
on its own merits:

  - Type annotations, generic parameter lists, type-cast (`::`) and
    `type`/`export type` alias statements have **zero runtime
    representation** in Luau (fully erased by the compiler), so the
    safest and simplest thing is to delete them outright, before any
    other pass ever sees them. This incidentally also means the output
    carries strictly less information for a reverse engineer than the
    input did.
  - `` `string {interpolation}` `` has to become real tokens (not just an
    opaque blob) because an identifier referenced inside a `{hole}` still
    needs to track renaming everywhere else that identifier appears --
    so it's desugared into an ordinary concatenation expression
    (`(seg1 .. tostring(hole1) .. seg2 .. ...)`), which is both
    semantically exact (Luau interpolation is specified as calling
    `tostring` on each hole) and, as a side benefit, fully stock-Lua
    compatible, so it can be verified against a real Lua interpreter.
  - `if EXPR then EXPR else EXPR end`-as-an-*expression* (no `end`, Luau
    only) is the one construct that would actively corrupt this
    project's invariant that "every `if` token has a matching `end`"
    (blocks.DepthTracker, find_function_spans, ...), so it is rewritten
    into an immediately-invoked function expression, which both restores
    that invariant and is plain, verifiable Lua.
  - Compound assignment (`+=` and friends) and `continue` are left
    exactly as Luau wrote them -- Luau's own compiler understands both
    directly, and (verified case by case below) nothing else in this
    project's passes inspects operators or statement keywords closely
    enough to be confused by an operator value or keyword it doesn't
    recognise. `continue` does need to be treated like `break` for
    control-flow-flattening eligibility, which is handled in blocks.py /
    control_flow.py, not here.
"""

from typing import List, Optional, Tuple

from .lexer import Token, tokenize, _LONG_OPEN_RE, _skip_balanced_hole, skip_escape
from .blocks import DepthTracker


# ---------------------------------------------------------------------
# Shared helpers: a "significant view" maps positions in a NAME/OP/etc.
# only index space back to real indices in the full token list (which
# still has SPACE/NEWLINE/COMMENT interspersed), so the scanners below
# can reason about token *shapes* without tripping over whitespace, while
# deletions/insertions still happen on the one real list (and therefore
# naturally also remove/insert the right surrounding whitespace).
# ---------------------------------------------------------------------

def _sig_view(tokens: List[Token]) -> Tuple[List[Token], List[int]]:
    sig: List[Token] = []
    real_idx: List[int] = []
    for i, t in enumerate(tokens):
        if t.type not in ("SPACE", "NEWLINE", "COMMENT"):
            sig.append(t)
            real_idx.append(i)
    return sig, real_idx


def _prev_real_nonspace(tokens: List[Token], real_idx: int) -> Token:
    """The nearest token before `real_idx` that isn't a SPACE (NEWLINE and
    COMMENT still count), or a synthetic start-of-file NEWLINE sentinel."""
    j = real_idx - 1
    while j >= 0 and tokens[j].type == "SPACE":
        j -= 1
    if j < 0:
        return Token("NEWLINE", "\n")
    return tokens[j]


_STATEMENT_START_PREV = {"do", "then", "else", "repeat"}


def _is_statement_start(tokens: List[Token], real_idx: int) -> bool:
    prev = _prev_real_nonspace(tokens, real_idx)
    if prev.type == "NEWLINE" or prev.value == ";":
        return True
    if prev.type == "KEYWORD" and prev.value in _STATEMENT_START_PREV:
        return True
    return False


# ---------------------------------------------------------------------
# Type-expression skipping (significant-index space in, significant-index
# space out). Deliberately a pragmatic subset of Luau's real type grammar
# -- named/qualified types with optional generics, table types `{...}`,
# parenthesized/function types `(...) -> T`, singleton string/bool/nil
# types, and `?`/`|`/`&` suffixes/chains -- not a full type-system parser.
# Falls back to consuming one token if it hits a shape it doesn't
# recognise, rather than looping forever; being imperfect on an exotic
# type is low-risk (worst case: a stray leftover token, harmless to the
# real Luau compiler, see module docstring), looping forever is not.
# ---------------------------------------------------------------------

def _skip_balanced(sig: List[Token], k: int, openers: str, closers: str) -> int:
    depth = 1
    k += 1
    n = len(sig)
    while k < n and depth > 0:
        v = sig[k].value
        if v in openers:
            depth += 1
        elif v in closers:
            depth -= 1
        k += 1
    return k


def _skip_type_atom(sig: List[Token], k: int) -> int:
    n = len(sig)
    if k >= n:
        return k
    tok = sig[k]
    if tok.value == "(":
        k = _skip_balanced(sig, k, "([{", ")]}")
        if k + 1 < n and sig[k].value == "-" and sig[k + 1].value == ">":
            k = _skip_type(sig, k + 2)
        return k
    if tok.value == "{":
        return _skip_balanced(sig, k, "([{", ")]}")
    if tok.type == "STRING":
        return k + 1
    if tok.type in ("NAME", "KEYWORD"):
        k += 1
        while k + 1 < n and sig[k].value == "." and sig[k + 1].type == "NAME":
            k += 2
        if k < n and sig[k].value == "<":
            k = _skip_angle_balanced(sig, k)
        return k
    # Unrecognised shape (e.g. a leading `-` for a negative singleton
    # numeric type `-1`, or a NUMBER singleton) -- consume one token and
    # let the caller's chain loop decide whether to continue.
    return k + 1


def _skip_angle_balanced(sig: List[Token], k: int) -> int:
    depth = 1
    k += 1
    n = len(sig)
    while k < n and depth > 0:
        v = sig[k].value
        if v == "<":
            depth += 1
        elif v == ">":
            depth -= 1
        elif v == ">=" and depth == 1:
            # `T>=` can't appear in real generic-arg syntax, but defend
            # against our own lexer having glued a lone '>' it shouldn't
            # have (it won't, '>=' is only ever produced by `>=` in
            # source) -- treat as closing '>' then leave a stray '='
            # behind rather than overrun.
            depth -= 1
        k += 1
    return k


def _skip_type(sig: List[Token], k: int) -> int:
    k = _skip_type_atom(sig, k)
    n = len(sig)
    while k < n and sig[k].value == "?":
        k += 1
    while k < n and sig[k].value in ("|", "&"):
        k += 1
        k = _skip_type_atom(sig, k)
        while k < n and sig[k].value == "?":
            k += 1
    return k


# ---------------------------------------------------------------------
# Main stripping pass: local-decl attributes/types, function
# generics/param-types/return-type, `::` casts, `type`/`export type`
# alias statements. Operates once over the whole file.
# ---------------------------------------------------------------------

def strip_types_and_generics(tokens: List[Token]) -> List[Token]:
    sig, real_idx = _sig_view(tokens)
    n = len(sig)
    # Each entry: (real_start, real_end) half-open range to delete.
    deletions: List[Tuple[int, int]] = []

    def real_span(k_start: int, k_end_exclusive: int) -> Tuple[int, int]:
        """Real-array half-open span covering sig indices
        [k_start, k_end_exclusive), extended to swallow a single
        trailing SPACE token too (so we don't leave `x  = 5` double
        spaced where `x: number = 5` used to be). Deliberately computed
        from the LAST deleted significant token's own real index (+1),
        not via real_idx[k_end_exclusive] itself -- that would jump
        straight to the next SIGNIFICANT token's real index and swallow
        any NEWLINE sitting in between as if it were part of the deleted
        span, silently merging two source lines together."""
        r0 = real_idx[k_start]
        last_k = k_end_exclusive - 1
        r1 = (real_idx[last_k] + 1) if last_k >= k_start else r0
        while r1 < len(tokens) and tokens[r1].type == "SPACE":
            r1 += 1
        return r0, r1

    k = 0
    while k < n:
        tok = sig[k]

        # --- `type` / `export type` alias statement: delete whole stmt ---
        if (tok.type == "NAME" and tok.value == "type"
                and _is_statement_start(tokens, real_idx[k])
                and k + 1 < n and sig[k + 1].type == "NAME"):
            start_k = k
            j = k + 2
            if j < n and sig[j].value == "<":
                j = _skip_angle_balanced(sig, j)
            if j < n and sig[j].value == "=":
                j += 1
                # scan to the matching statement end: first NEWLINE/`;`
                # at the same bracket depth we started this type body at.
                depth = 0
                r = real_idx[j] if j < n else len(tokens)
                rr = r
                while rr < len(tokens):
                    tt = tokens[rr]
                    if tt.type == "OP" and tt.value in ("(", "[", "{"):
                        depth += 1
                    elif tt.type == "OP" and tt.value in (")", "]", "}"):
                        depth -= 1
                    elif depth == 0 and (tt.type == "NEWLINE" or tt.value == ";"):
                        break
                    rr += 1
                deletions.append((real_idx[start_k], rr))
                # advance k past whatever sig index rr maps to
                k2 = start_k
                while k2 < n and real_idx[k2] < rr:
                    k2 += 1
                k = k2
                continue
        if (tok.type == "NAME" and tok.value == "export"
                and _is_statement_start(tokens, real_idx[k])
                and k + 1 < n and sig[k + 1].type == "NAME" and sig[k + 1].value == "type"):
            # same handling, just starting one token earlier
            start_k = k
            k_type = k + 1
            if k_type + 1 < n and sig[k_type + 1].type == "NAME":
                j = k_type + 2
                if j < n and sig[j].value == "<":
                    j = _skip_angle_balanced(sig, j)
                if j < n and sig[j].value == "=":
                    j += 1
                    depth = 0
                    rr = real_idx[j] if j < n else len(tokens)
                    while rr < len(tokens):
                        tt = tokens[rr]
                        if tt.type == "OP" and tt.value in ("(", "[", "{"):
                            depth += 1
                        elif tt.type == "OP" and tt.value in (")", "]", "}"):
                            depth -= 1
                        elif depth == 0 and (tt.type == "NEWLINE" or tt.value == ";"):
                            break
                        rr += 1
                    deletions.append((real_idx[start_k], rr))
                    k2 = start_k
                    while k2 < n and real_idx[k2] < rr:
                        k2 += 1
                    k = k2
                    continue

        # --- `local` declaration list: strip `<attrib>` and `: Type` ---
        if tok.type == "KEYWORD" and tok.value == "local" and (
                k + 1 >= n or not (sig[k + 1].type == "KEYWORD" and sig[k + 1].value == "function")):
            j = k + 1
            while j < n and sig[j].type == "NAME":
                j += 1  # the name itself
                if j < n and sig[j].value == "<":
                    start = j
                    j = _skip_angle_balanced(sig, j)
                    r0, r1 = real_span(start, j)
                    deletions.append((r0, r1))
                if j < n and sig[j].value == ":":
                    start = j
                    j = _skip_type(sig, j + 1)
                    r0, r1 = real_span(start, j)
                    deletions.append((r0, r1))
                if j < n and sig[j].value == ",":
                    j += 1
                    continue
                break
            k += 1
            continue

        # --- for-loop variable annotations: `for i: number = ...` and
        # `for k: K, v: V in ...` -- Luau allows a `: Type` on each loop
        # variable; strip them so the plain-Lua `for` header is restored.
        # Scanning stops at the first `in`/`=` (neither a NAME nor ','),
        # so only the binding list is touched, never the iterator exprs. ---
        if tok.type == "KEYWORD" and tok.value == "for":
            j = k + 1
            while j < n and sig[j].type == "NAME":
                j += 1  # the loop variable name
                if j < n and sig[j].value == ":":
                    start = j
                    j = _skip_type(sig, j + 1)
                    r0, r1 = real_span(start, j)
                    deletions.append((r0, r1))
                if j < n and sig[j].value == ",":
                    j += 1
                    continue
                break
            k = j if j > k else k + 1
            continue

        # --- function header: generics, param types, return type ---
        if tok.type == "KEYWORD" and tok.value == "function":
            j = k + 1
            # dotted/colon name chain (possibly absent for anonymous fns)
            while j < n and (
                    (sig[j].type == "NAME") or
                    (sig[j].value in (".", ":") and j + 1 < n and sig[j + 1].type == "NAME")
            ):
                if sig[j].type == "NAME":
                    j += 1
                else:
                    j += 2
            if j < n and sig[j].value == "<":
                start = j
                j = _skip_angle_balanced(sig, j)
                r0, r1 = real_span(start, j)
                deletions.append((r0, r1))
            if j < n and sig[j].value == "(":
                paren_start = j
                j += 1
                depth = 1
                while j < n and depth > 0:
                    if sig[j].value in ("(", "[", "{"):
                        depth += 1
                        j += 1
                        continue
                    if sig[j].value in (")", "]", "}"):
                        depth -= 1
                        j += 1
                        continue
                    if depth == 1 and sig[j].value == ":" and j > paren_start:
                        prev = sig[j - 1]
                        if prev.type == "NAME" or prev.value == "...":
                            start = j
                            j = _skip_type(sig, j + 1)
                            r0, r1 = real_span(start, j)
                            deletions.append((r0, r1))
                            continue
                    j += 1
                # j is now just past the matching ')'
                if j < n and sig[j].value == ":":
                    start = j
                    j = _skip_type(sig, j + 1)
                    r0, r1 = real_span(start, j)
                    deletions.append((r0, r1))
            k = j if j > k else k + 1
            continue

        # --- `::` : either a goto label (`::name::`, leave alone) or a
        # Luau type-cast operator (`expr :: Type`, strip it). ---
        if tok.value == "::":
            if (k + 2 < n and sig[k + 1].type == "NAME" and sig[k + 2].value == "::"):
                k += 3
                continue
            start = k
            j = _skip_type(sig, k + 1)
            r0, r1 = real_span(start, j)
            deletions.append((r0, r1))
            k = j
            continue

        k += 1

    if not deletions:
        return tokens

    deletions.sort()
    out: List[Token] = []
    pos = 0
    for r0, r1 in deletions:
        if r0 < pos:
            continue  # overlapping span already consumed, skip
        out.extend(tokens[pos:r0])
        pos = max(pos, r1)
    out.extend(tokens[pos:])
    return out


# ---------------------------------------------------------------------
# String interpolation: `` `lit {hole} lit` `` -> `(seg .. tostring(hole)
# .. seg .. ...)``. Each hole is re-tokenized and run back through the
# full Luau desugar pipeline (recursively), so a type-cast, a nested
# interpolated string, or anything else Luau-only inside a hole is
# handled exactly the same way it would be anywhere else in the file.
# ---------------------------------------------------------------------

_INTERP_SIMPLE_ESCAPES = {
    "a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11,
    "\\": 92, '"': 34, "'": 39, "`": 96, "{": 123, "\n": 10,
}


def _unescape_interp_literal(body: str) -> bytes:
    out = bytearray()
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if c != "\\":
            out.extend(c.encode("utf-8"))
            i += 1
            continue
        i += 1
        if i >= n:
            break
        e = body[i]
        if e in _INTERP_SIMPLE_ESCAPES:
            out.append(_INTERP_SIMPLE_ESCAPES[e])
            i += 1
        elif e == "z":
            i += 1
            while i < n and body[i] in " \t\n\r":
                i += 1
        elif e == "x":
            out.append(int(body[i + 1:i + 3], 16))
            i += 3
        elif e == "u":
            # `\u{XXXX}` codepoint escape (see constants.lua_unescape).
            j = i + 1
            if j < n and body[j] == "{":
                close = body.find("}", j)
                if close != -1:
                    try:
                        out.extend(chr(int(body[j + 1:close], 16)).encode("utf-8"))
                    except (ValueError, OverflowError):
                        out.extend(("u" + body[j:close + 1]).encode("utf-8"))
                    i = close + 1
                else:
                    out.extend("u".encode("utf-8"))
                    i += 1
            else:
                out.extend("u".encode("utf-8"))
                i += 1
        elif e.isdigit():
            j, num = i, ""
            while j < n and body[j].isdigit() and len(num) < 3:
                num += body[j]
                j += 1
            out.append(int(num) % 256)
            i = j
        else:
            out.extend(e.encode("utf-8"))
            i += 1
    return bytes(out)


def _quote_bytes_always_escaped(raw: bytes) -> str:
    """Build a `"..."` Lua string literal that represents `raw` byte for
    byte, escaping every single byte as `\\ddd` -- deliberately
    overcautious (no need to reason about which characters are "safe" to
    leave literal) and, as a bonus, lands as an ordinary STRING token
    that strings.py's later encryption pass will pick up just like any
    other literal in the file."""
    return '"' + "".join("\\%03d" % b for b in raw) + '"'


def _split_interp_pieces(raw: str) -> List[Tuple[str, str]]:
    """`raw` is a whole ISTRING token's text, backticks included. Returns
    an ordered list of ("lit", text) / ("hole", expr_source) pieces."""
    body = raw[1:-1]
    pieces: List[Tuple[str, str]] = []
    lit_start = 0
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if c == "\\":
            i = skip_escape(body, i)
            continue
        if c == "{":
            pieces.append(("lit", body[lit_start:i]))
            end = _skip_balanced_hole(body, i)
            pieces.append(("hole", body[i + 1:end - 1]))
            i = end
            lit_start = i
            continue
        i += 1
    pieces.append(("lit", body[lit_start:n]))
    return pieces


def expand_interpolated_strings(tokens: List[Token]) -> List[Token]:
    if not any(t.type == "ISTRING" for t in tokens):
        return tokens

    out: List[Token] = []
    for t in tokens:
        if t.type != "ISTRING":
            out.append(t)
            continue

        pieces = _split_interp_pieces(t.value)
        holes = [p for p in pieces if p[0] == "hole"]

        if not holes:
            # Plain backtick string, no interpolation at all -- just a
            # normal string literal wearing Luau's other quote style.
            raw_bytes = _unescape_interp_literal(pieces[0][1]) if pieces else b""
            out.append(Token("STRING", _quote_bytes_always_escaped(raw_bytes)))
            continue

        expr_tokens: List[Token] = [Token("OP", "(")]
        first = True
        for kind, text in pieces:
            if kind == "lit":
                if text == "":
                    continue
                raw_bytes = _unescape_interp_literal(text)
                piece_tokens = [Token("STRING", _quote_bytes_always_escaped(raw_bytes))]
            else:
                # A synthetic leading `=` sentinel (stripped back off
                # below) makes sure a hole whose ENTIRE content is itself
                # a bare if-expression (e.g. `` `{if x then 1 else 2}` ``,
                # nothing preceding it inside the hole) is still
                # recognised as expression context by
                # _prev_signals_expr_start, which otherwise treats
                # "nothing precedes this token" as statement context.
                sub = [Token("OP", "=")] + tokenize(text, luau=True)
                sub = desugar_luau(sub)[1:]
                piece_tokens = [Token("NAME", "tostring"), Token("OP", "(")] + sub + [Token("OP", ")")]
            if not first:
                expr_tokens.append(Token("OP", ".."))
            expr_tokens.extend(piece_tokens)
            first = False
        if first:
            # every literal segment was empty and somehow there were no
            # holes either (shouldn't happen, `holes` was non-empty) --
            # defensive fallback to an empty string.
            expr_tokens.append(Token("STRING", '""'))
        expr_tokens.append(Token("OP", ")"))
        out.extend(expr_tokens)

    return out


def desugar_luau(tokens: List[Token]) -> List[Token]:
    """Apply every Luau-only desugaring stage, in order. Safe to call on
    any token list, including a hole's own sub-tokens (recursion is
    naturally bounded by the source's own nesting depth)."""
    tokens = strip_types_and_generics(tokens)
    tokens = expand_interpolated_strings(tokens)
    tokens = desugar_if_expressions(tokens)
    return tokens


# ---------------------------------------------------------------------
# `if EXPR then EXPR else EXPR end`-as-an-expression (no `end`, only
# valid where an expression is expected -- unlike the ordinary
# if-STATEMENT, which this must never touch). This is the one Luau
# construct that would otherwise break this project's core invariant
# that every `if` keyword token has a matching `end`, so it gets rewritten
# into an immediately-invoked function expression: semantically exact,
# and it restores that invariant (there IS a real `end` now) so nothing
# downstream needs to know Luau if-expressions ever existed.
# ---------------------------------------------------------------------

# Rather than trying to enumerate every position a STATEMENT can start
# (which, thanks to Lua not requiring separators between statements, is
# genuinely the grammar's full FOLLOW-set problem -- e.g. a `)` can
# precede a new statement too, whether it closes a function's parameter
# list or just an ordinary call-statement), this instead enumerates the
# much smaller, fully-enumerable set of tokens that can ONLY be followed
# by an EXPRESSION in valid Lua/Luau grammar. `if` is an if-EXPRESSION
# exactly when the token right before it is one of these -- there is no
# other way to introduce a value in the grammar.
_EXPR_START_PREV_VALUES = {
    "=", ",", "(", "[", "{", "..",
    "+", "-", "*", "/", "%", "^", "#",
    "==", "~=", "<=", ">=", "<", ">", "::",
}
_EXPR_START_PREV_KEYWORDS = {"return", "and", "or", "not", "in"}


def _prev_signals_expr_start(tokens: List[Token], real_idx: int) -> bool:
    prev = _prev_real_nonspace(tokens, real_idx)
    if prev.type == "NEWLINE":
        return False  # no previous real token at all: file/slice start
    if prev.type == "KEYWORD":
        return prev.value in _EXPR_START_PREV_KEYWORDS
    return prev.value in _EXPR_START_PREV_VALUES


def _scan_function_literal(sig: List[Token], k: int) -> int:
    """`sig[k]` is the KEYWORD `function` of an anonymous function VALUE
    (e.g. `function(x) ... end` used as an expression). Returns the index
    just past its matching `end`."""
    tracker = DepthTracker()
    n = len(sig)
    tracker.feed(sig[k])
    k += 1
    while k < n and tracker.depth > 0:
        tracker.feed(sig[k])
        k += 1
    return k


_BINOPS = {
    "+", "-", "*", "/", "//", "%", "^", "..",
    "==", "~=", "<=", ">=", "<", ">",
}
_BINOP_KEYWORDS = {"and", "or"}
_UNOP_KEYWORDS = {"not"}
_UNOP_VALUES = {"-", "#"}
_LITERAL_KEYWORDS = {"nil", "true", "false"}
_BRACKET_CLOSE = {"(": ")", "[": "]", "{": "}"}


def _skip_balanced_sig(sig: List[Token], k: int) -> int:
    """`sig[k]` is one of `(`, `[`, `{`. Returns the index just past its
    matching close."""
    depth = 1
    k += 1
    n = len(sig)
    while k < n and depth > 0:
        v = sig[k].value
        if v in _BRACKET_CLOSE:
            depth += 1
        elif v in (")", "]", "}"):
            depth -= 1
        k += 1
    return k


def _scan_primary(sig: List[Token], k: int) -> int:
    """Scans one primary expression (unary-prefixed literal/name/paren/
    table/function/if-expression, plus any `.field` / `:method(...)` /
    `[idx]` / `(args)` suffix chain), returning the index just past it.
    This is what makes the scanner grammar-aware rather than a blind
    stop-token search: once a primary with no further valid suffix is
    reached, scanning for THIS expression stops there, instead of
    wandering into whatever token happens to follow (which may simply be
    the start of the next, unrelated statement)."""
    n = len(sig)
    while k < n:
        tok = sig[k]
        if (tok.type == "KEYWORD" and tok.value in _UNOP_KEYWORDS) or \
           (tok.type == "OP" and tok.value in _UNOP_VALUES):
            k += 1
            continue
        break
    if k >= n:
        return k
    tok = sig[k]
    if tok.type == "KEYWORD" and tok.value == "if":
        _, _, k = _parse_if_expr(sig, k)
    elif tok.type == "KEYWORD" and tok.value == "function":
        k = _scan_function_literal(sig, k)
    elif tok.value in ("(", "{"):
        k = _skip_balanced_sig(sig, k)
    elif tok.type in ("NUMBER", "STRING"):
        k += 1
    elif tok.type == "KEYWORD" and tok.value in _LITERAL_KEYWORDS:
        k += 1
    elif tok.value == "...":
        k += 1
    elif tok.type == "NAME":
        k += 1
    else:
        # Not a shape we recognise as a valid expression start -- bail
        # defensively rather than loop; the caller treats a zero-progress
        # scan as "this wasn't really an if-expression" and backs off.
        return k

    while k < n:
        tok = sig[k]
        if tok.value == "." and k + 1 < n and sig[k + 1].type == "NAME":
            k += 2
            continue
        if tok.value == ":" and k + 1 < n and sig[k + 1].type == "NAME":
            k += 2
            if k < n and sig[k].value in ("(", "{"):
                k = _skip_balanced_sig(sig, k)
            elif k < n and sig[k].type == "STRING":
                k += 1
            continue
        if tok.value in ("[", "(", "{"):
            k = _skip_balanced_sig(sig, k)
            continue
        if tok.type == "STRING":
            k += 1
            continue
        break
    return k


def _scan_expr(sig: List[Token], k: int) -> int:
    """Scans one full expression (a primary, then any chain of binary
    operators each followed by another primary), returning the index
    just past it."""
    start = k
    k = _scan_primary(sig, k)
    if k == start:
        return k
    n = len(sig)
    while k < n:
        tok = sig[k]
        if (tok.type == "KEYWORD" and tok.value in _BINOP_KEYWORDS) or \
           (tok.type == "OP" and tok.value in _BINOPS):
            nxt = _scan_primary(sig, k + 1)
            if nxt == k + 1:
                break  # no valid right-hand side; don't consume the operator
            k = nxt
            continue
        break
    return k


def _parse_if_expr(sig: List[Token], k: int):
    """`sig[k]` is the KEYWORD `if` of a (presumed) if-expression. Returns
    `(branches, else_span, end_k)` where `branches` is a list of
    `(cond_start, cond_end, val_start, val_end)` sig-index tuples (one per
    `if`/`elseif`), `else_span` is `(start, end)` for the mandatory final
    `else` value, and `end_k` is the index just past the whole
    construct -- or `(None, None, k+1)` if what follows doesn't actually
    match the required `if E then E (elseif E then E)* else E` shape (the
    caller should then leave this `if` token alone rather than guess)."""
    n = len(sig)
    k += 1
    branches = []
    while True:
        cond_start = k
        k = _scan_expr(sig, k)
        cond_end = k
        if k >= n or sig[k].value != "then":
            return None, None, cond_start
        k += 1
        val_start = k
        k = _scan_expr(sig, k)
        val_end = k
        branches.append((cond_start, cond_end, val_start, val_end))
        if k < n and sig[k].type == "KEYWORD" and sig[k].value == "elseif":
            k += 1
            continue
        break
    if k >= n or sig[k].value != "else":
        return None, None, branches[0][0] if branches else k
    k += 1
    else_start = k
    k = _scan_expr(sig, k)
    else_end = k
    return branches, (else_start, else_end), k


def _desugar_if_expressions_one_pass(tokens: List[Token]):
    sig, real_idx = _sig_view(tokens)
    n = len(sig)
    k = 0
    replacements: List[Tuple[int, int, List[Token]]] = []
    changed = False
    while k < n:
        tok = sig[k]
        if (tok.type == "KEYWORD" and tok.value == "if"
                and _prev_signals_expr_start(tokens, real_idx[k])):
            branches, else_span, end_k = _parse_if_expr(sig, k)
            if branches is None:
                k += 1
                continue
            new_tokens: List[Token] = [
                Token("OP", "("), Token("KEYWORD", "function"),
                Token("OP", "("), Token("OP", ")"),
            ]
            for i, (cs, ce, vs, ve) in enumerate(branches):
                new_tokens.append(Token("KEYWORD", "if" if i == 0 else "elseif"))
                new_tokens.extend(sig[cs:ce])
                new_tokens.append(Token("KEYWORD", "then"))
                new_tokens.append(Token("KEYWORD", "return"))
                new_tokens.extend(sig[vs:ve])
            es, ee = else_span
            new_tokens.append(Token("KEYWORD", "else"))
            new_tokens.append(Token("KEYWORD", "return"))
            new_tokens.extend(sig[es:ee])
            new_tokens.append(Token("KEYWORD", "end"))
            new_tokens.append(Token("KEYWORD", "end"))
            # A bare function literal isn't a `prefixexp` in Lua/Luau
            # grammar, so it can't be called directly -- the wrap must
            # close FIRST (making `(function()...end)` a parenthesized
            # prefixexp), and only then does the call's own `()` apply:
            # `(function()...end)()`, never `(function()...end())`.
            new_tokens.append(Token("OP", ")"))
            new_tokens.append(Token("OP", "("))
            new_tokens.append(Token("OP", ")"))

            real_start = real_idx[k]
            # end_k is a SIG index just past the expression's last
            # token -- map it back to the real array via the LAST
            # consumed sig token's own real index (+1), not via
            # real_idx[end_k] itself, which would jump straight to the
            # next *significant* token and swallow any whitespace/
            # newline sitting in between as if it were part of the span.
            last_consumed_sig = end_k - 1
            real_end = (real_idx[last_consumed_sig] + 1) if last_consumed_sig >= k else real_idx[k] + 1
            replacements.append((real_start, real_end, new_tokens))
            changed = True
            k = end_k
            continue
        k += 1

    if not replacements:
        return tokens, False
    out: List[Token] = []
    pos = 0
    for r0, r1, newt in replacements:
        out.extend(tokens[pos:r0])
        out.extend(newt)
        pos = r1
    out.extend(tokens[pos:])
    return out, True


def desugar_if_expressions(tokens: List[Token]) -> List[Token]:
    """Repeats the single rewrite pass to a fixpoint, since a freshly
    rewritten branch can itself still contain an unprocessed if-expression
    (one that was nested inside the original, e.g. as an unparenthesized
    branch value or inside a surrounding `(...)`), which only becomes
    reachable at the top of the next full scan."""
    guard = 0
    changed = True
    while changed and guard < 50:
        tokens, changed = _desugar_if_expressions_one_pass(tokens)
        guard += 1
    return tokens
