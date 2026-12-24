"""
utils/lexer.py
===============
Hand-rolled tokenizer for Lua 5.1+ / Luau source code.

Kept separate from the obfuscation logic so it can be reused or swapped
out independently (e.g. if you later want a stricter/full parser).
"""

import re
from typing import List

KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "goto", "if", "in", "local", "nil", "not", "or", "repeat", "return",
    "then", "true", "until", "while",
}

# Luau adds exactly one new reserved word to the statement grammar. It is
# NOT reserved in stock Lua -- `continue` is a perfectly legal identifier
# there -- so it must only ever be promoted to a KEYWORD token when the
# caller has explicitly opted into Luau mode; otherwise a stock-Lua script
# that happens to use `continue` as a variable name would silently stop
# being renameable (every pass tells NAME and KEYWORD tokens apart by
# `.type`, so misclassifying one real identifier breaks that pass's view
# of the file, not just this one token).
_LUAU_KEYWORDS = KEYWORDS | {"continue"}

_LONG_OPEN_RE = re.compile(r"\[(=*)\[")
_NUMBER_RE = re.compile(
    r"0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?"
)
# Luau additionally allows `_` digit-group separators and `0b`/`0B` binary
# literals. Also gated behind luau=True: harmless either way in practice
# (stock Lua numeric literals never contain `_` or start `0b`), but kept
# consistent with the rest of the luau-only lexer behavior for clarity.
_LUAU_NUMBER_RE = re.compile(
    r"0[xX][0-9a-fA-F_]+(?:\.[0-9a-fA-F_]*)?(?:[pP][+-]?[0-9_]+)?"
    r"|0[bB][01_]+"
    r"|\d[\d_]*\.?[\d_]*(?:[eE][+-]?\d+)?"
    r"|\.\d[\d_]*(?:[eE][+-]?\d+)?"
)

# `//` (floor division) is a Lua 5.3+ addition. Recognising it even in
# stock-Lua mode is safe -- a true 5.1 script never contains `//`, so this
# only ever helps when the tool is pointed at 5.3+/Roblox-adjacent Lua
# without --luau; without it, `a // b` would mis-lex into two `/` tokens
# and render back as broken output. Longest-prefix-first so `...`/`..`
# still match whole.
_MULTI_OPS = ("...", "..", "::", "==", "~=", "<=", ">=", "//")
# Luau compound-assignment operators plus `//` (integer floor division,
# also a Luau/5.3+ addition). Longest-prefix-first so e.g. `..=` is matched
# whole rather than as `..` followed by a stray `=`, and `//=` before `//`.
_LUAU_MULTI_OPS = (
    "...", "..=", "//=",
    "+=", "-=", "*=", "/=", "%=", "^=", "//",
    "..", "::", "==", "~=", "<=", ">=",
)


class Token:
    __slots__ = ("type", "value")

    def __init__(self, ttype: str, value: str):
        self.type = ttype
        self.value = value

    def __repr__(self):
        return f"Token({self.type!r}, {self.value!r})"


def skip_escape(src: str, i: int) -> int:
    r"""`src[i]` is a backslash beginning a Lua/Luau string escape. Returns
    the index just past the whole escape. Only `\u{XXXX}` needs special
    care here: its `{` must NOT be mistaken for the start of an
    interpolation hole (or a nested table in a hole), so the whole
    `\u{...}` is consumed. Every other escape (`\n`, `\\`, `\xHH`, `\ddd`,
    `\z`, a backslash-backtick, `\{`, ...) is consumed as backslash + one
    char, which is sufficient for hole/delimiter scanning because none of
    those second characters is `{`."""
    n = len(src)
    j = i + 1
    if j < n and src[j] == "u" and j + 1 < n and src[j + 1] == "{":
        close = src.find("}", j + 2)
        return n if close == -1 else close + 1
    return min(j + 1, n)


def _skip_balanced_hole(src: str, i: int) -> int:
    """`i` points at the opening `{` of a Luau string-interpolation hole
    (`` `...{HERE}...` ``). Returns the index just past the matching `}`,
    tracking bracket depth and skipping over any nested strings/long
    strings/backtick strings inside the hole so a `}`, `'`, `"` or `[[`
    that's merely *data* inside one of those can never be mistaken for
    the hole's own delimiter."""
    n = len(src)
    depth = 0
    j = i
    while j < n:
        c = src[j]
        if c == "[":
            m = _LONG_OPEN_RE.match(src, j)
            if m:
                eq = m.group(1)
                end_pat = "]" + eq + "]"
                end_idx = src.find(end_pat, m.end())
                j = n if end_idx == -1 else end_idx + len(end_pat)
                continue
            depth += 1
            j += 1
            continue
        if c in "({":
            depth += 1
            j += 1
            continue
        if c in ")]}":
            depth -= 1
            j += 1
            if depth == 0:
                return j
            continue
        if c in "\"'":
            q = c
            j += 1
            while j < n:
                if src[j] == "\\":
                    j = skip_escape(src, j)
                    continue
                if src[j] == q:
                    j += 1
                    break
                j += 1
            continue
        if c == "`":
            j = _scan_backtick_string(src, j)
            continue
        if src.startswith("--", j):
            m = _LONG_OPEN_RE.match(src, j + 2)
            if m:
                eq = m.group(1)
                end_pat = "]" + eq + "]"
                end_idx = src.find(end_pat, m.end())
                j = n if end_idx == -1 else end_idx + len(end_pat)
            else:
                nl = src.find("\n", j)
                j = n if nl == -1 else nl
            continue
        j += 1
    return n


def _scan_backtick_string(src: str, i: int) -> int:
    """`i` points at the opening backtick of a Luau interpolated string.
    Returns the index just past the closing backtick."""
    n = len(src)
    j = i + 1
    while j < n:
        c = src[j]
        if c == "\\":
            j = skip_escape(src, j)
            continue
        if c == "`":
            return j + 1
        if c == "{":
            j = _skip_balanced_hole(src, j)
            continue
        j += 1
    return n


def tokenize(src: str, luau: bool = False) -> List[Token]:
    """Returns a flat list of Tokens, including whitespace/newline/comment
    tokens (needed to faithfully reassemble the file later).

    `luau=True` additionally recognises Luau-only lexical forms that do
    not exist in stock Lua: `continue` as a reserved word, compound
    assignment operators (`+=` and friends) and `//`, `` `interpolated
    {strings}` ``, and `_`-separated / binary numeric literals. With
    `luau=False` (the default) tokenizing is byte-for-byte identical to
    before this was added."""
    keywords = _LUAU_KEYWORDS if luau else KEYWORDS
    number_re = _LUAU_NUMBER_RE if luau else _NUMBER_RE
    multi_ops = _LUAU_MULTI_OPS if luau else _MULTI_OPS

    tokens: List[Token] = []
    i, n = 0, len(src)

    while i < n:
        c = src[i]

        # --- whitespace (not newline) ---
        if c in " \t\r":
            j = i
            while j < n and src[j] in " \t\r":
                j += 1
            tokens.append(Token("SPACE", src[i:j]))
            i = j
            continue

        # --- newline ---
        if c == "\n":
            tokens.append(Token("NEWLINE", "\n"))
            i += 1
            continue

        # --- comments ---
        if src.startswith("--", i):
            m = _LONG_OPEN_RE.match(src, i + 2)
            if m:
                eq = m.group(1)
                end_pat = "]" + eq + "]"
                end_idx = src.find(end_pat, m.end())
                end_idx = n if end_idx == -1 else end_idx + len(end_pat)
                tokens.append(Token("COMMENT", src[i:end_idx]))
                i = end_idx
            else:
                j = src.find("\n", i)
                j = n if j == -1 else j
                tokens.append(Token("COMMENT", src[i:j]))
                i = j
            continue

        # --- long strings [[ ... ]] / [=[ ... ]=] etc. ---
        if c == "[":
            m = _LONG_OPEN_RE.match(src, i)
            if m:
                eq = m.group(1)
                end_pat = "]" + eq + "]"
                end_idx = src.find(end_pat, m.end())
                end_idx = n if end_idx == -1 else end_idx + len(end_pat)
                tokens.append(Token("LONGSTRING", src[i:end_idx]))
                i = end_idx
                continue

        # --- Luau interpolated strings: `literal {expr} literal` ---
        if luau and c == "`":
            end_idx = _scan_backtick_string(src, i)
            tokens.append(Token("ISTRING", src[i:end_idx]))
            i = end_idx
            continue

        # --- quoted strings ---
        if c == '"' or c == "'":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == c:
                    j += 1
                    break
                j += 1
            tokens.append(Token("STRING", src[i:j]))
            i = j
            continue

        # --- numbers ---
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = number_re.match(src, i)
            tokens.append(Token("NUMBER", m.group(0)))
            i = m.end()
            continue

        # --- names / keywords ---
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            tokens.append(Token("KEYWORD" if word in keywords else "NAME", word))
            i = j
            continue

        # --- multi-char operators ---
        matched = False
        for op in multi_ops:
            if src.startswith(op, i):
                tokens.append(Token("OP", op))
                i += len(op)
                matched = True
                break
        if matched:
            continue

        # --- everything else: single-char punctuation/operator ---
        tokens.append(Token("OP", c))
        i += 1

    return tokens
