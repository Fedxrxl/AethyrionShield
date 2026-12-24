"""
utils/blocks.py
=================
Token-stream structural helpers shared by every pass that needs to reason
about *statement boundaries* or *function bodies* without a full parser:
junk-instruction insertion, dead-code injection, and control-flow
flattening all build on this.

We don't build a real AST. Instead we track Lua's block-nesting keywords
(`function`, `if`, `for`, `while`, `do`, `repeat` .. `end`/`until`) to know
our current nesting depth, and treat a NEWLINE or `;` seen at depth 0
(relative to whatever span we were handed) as a statement boundary. This
is a deliberately conservative approximation: it is correct for ordinary,
reasonably-formatted source (one statement per line, which is effectively
all real-world Lua/Luau), and the rest of the pipeline is written to just
skip a span outright rather than guess when something looks unusual
(e.g. a `goto`/label pair, see control_flow.py).
"""

from typing import List, Optional, Tuple

from .lexer import Token

class DepthTracker:
    """Tracks Lua nesting depth across a token stream, one token at a
    time -- BOTH keyword-delimited blocks (function/if/for/while/do/
    repeat .. end/until) AND bracket nesting ((), [], {}). Either kind of
    nesting must suppress "we're at top level" the same way: a NEWLINE
    inside an unclosed `{` (a multi-line table constructor) is exactly as
    much "not a statement boundary" as one inside an unclosed `if`.

    The one subtlety for the keyword side: a `for`/`while` header's
    mandatory `do` is part of the SAME block as the `for`/`while`
    keyword itself -- it must NOT also increment depth (that would
    require two `end`s to close one loop, which obviously doesn't exist,
    and would silently desync every depth count after the first loop in
    the span). A standalone `do ... end` block, by contrast, does open
    its own depth level. We tell the two apart with a pending-do counter
    exactly like renamer.py's scope tracker does."""

    _OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
    _CLOSERS = {")", "]", "}"}

    def __init__(self):
        self.depth = 0
        self._pending_do = 0

    def feed(self, tok: Token) -> None:
        if tok.type == "OP":
            if tok.value in self._OPEN_TO_CLOSE:
                self.depth += 1
            elif tok.value in self._CLOSERS:
                self.depth = max(0, self.depth - 1)
            return
        if tok.type != "KEYWORD":
            return
        v = tok.value
        if v in ("for", "while"):
            self.depth += 1
            self._pending_do += 1
        elif v == "do":
            if self._pending_do > 0:
                self._pending_do -= 1
            else:
                self.depth += 1
        elif v in ("if", "repeat", "function"):
            self.depth += 1
        elif v in ("end", "until"):
            self.depth = max(0, self.depth - 1)


# A NEWLINE at depth 0 is *usually* a real statement boundary, but Lua
# places no syntactic weight on newlines at all -- an expression can
# continue onto the next physical line freely, including styles that put
# the operator at the START of the continuation line rather than the end
# of the previous one (`x = a\n    or b()`, `total = total\n    + i`, a
# style notably common in LLM-generated Lua). None of these tokens can
# ever legally be the FIRST token of a brand-new Lua statement, so seeing
# one immediately after a NEWLINE unambiguously means "this newline was
# mid-expression, not a boundary" -- unlike e.g. a leading `(` or `{`,
# which genuinely can start either a continuation (Lua's well-known
# "ambiguous syntax" case) or a new statement, and so isn't safe to
# resolve by simple lookahead.
_CONTINUATION_OPS = {
    "+", "-", "*", "/", "//", "%", "^", "..",
    "==", "~=", "<=", ">=", "<", ">", ".", ":",
}
_CONTINUATION_KEYWORDS = {"and", "or"}

# The mirror image of the above: a style that puts the operator at the
# END of the first line instead (`priorityButton.BackgroundColor3 =\n
# searchPriority == "Plant Boxes"\n and ... \n or ...`). Here the line
# *after* the NEWLINE starts with an ordinary NAME (`searchPriority`),
# which correctly isn't flagged by the leading-token check above (a NAME
# can always legally start a new statement) -- but the token *before*
# the NEWLINE is `=`, which can never legally END a statement/expression
# either: an assignment missing its right-hand side is simply incomplete
# wherever the rest of it ends up. So this needs its own, independent
# lookbehind check. `return` is deliberately excluded: unlike every
# other entry here, Lua special-cases a NEWLINE immediately after
# `return` to mean "bare return, no value" specifically to avoid this
# exact ambiguity, so treating it as a continuation would be wrong.
_TRAILING_CONTINUATION_VALUES = {
    "+", "-", "*", "/", "//", "%", "^", "..",
    "==", "~=", "<=", ">=", "<", ">", ".", ":",
    "=", ",",
}
_TRAILING_CONTINUATION_KEYWORDS = {"and", "or", "not"}


def _next_significant(tokens: List[Token], start: int):
    for i in range(start, len(tokens)):
        if tokens[i].type not in ("SPACE", "NEWLINE"):
            return tokens[i]
    return None


# Lua requires no separator between statements, so a block-closing `end`
# at depth 0 can be *directly* followed by the next statement on the same
# physical line -- the common guard-clause style `if c then return end
# doMore()`, or simply `function f() end function g() end`. Newlines alone
# (what split_top_level_statements keys on otherwise) therefore miss these
# boundaries, merging two statements into one chunk -- which later breaks
# control-flow flattening (it would append a state transition after a
# merged chunk's trailing `return`, i.e. after a `return`, a syntax error).
#
# A depth-0 `end` is a real statement boundary UNLESS it closed a function
# *expression* that is itself an operand of a larger expression
# (`x = cond and function() ... end or y`, or an immediately-invoked
# `(function() ... end)(...)`). In every such case the token right after
# the `end` continues that expression -- a binary operator, `and`/`or`, a
# call/index/suffix opener, a comma, a closing bracket, or a string (a
# call with a string argument). The IIFE case additionally sits inside
# brackets, so its `end` isn't even at depth 0. Conversely, nothing valid
# lets a NAME or a statement keyword *continue* an expression after an
# `end`, so those unambiguously start a new statement.
_CONT_AFTER_END_KEYWORDS = {"and", "or", "else", "elseif", "then", "do", "until", "in", "end"}
_CONT_AFTER_END_OPS = (
    _CONTINUATION_OPS | {"(", "[", "{", ",", ")", "]", "}", ";"}
)


def _continues_after_end(nxt: Optional[Token]) -> bool:
    """True if `nxt` (the first significant token after a depth-0 `end`)
    continues the same statement rather than starting a new one -- in
    which case the statement must NOT be split at that `end`."""
    if nxt is None:
        return True
    if nxt.type == "STRING":
        return True
    if nxt.type == "KEYWORD":
        return nxt.value in _CONT_AFTER_END_KEYWORDS
    if nxt.type == "OP":
        return nxt.value in _CONT_AFTER_END_OPS
    return False  # NAME / NUMBER / '::' label -> unambiguously a new statement


def split_top_level_statements(tokens: List[Token]) -> List[List[Token]]:
    """Split a flat token list (SPACE/NEWLINE/comments already allowed --
    comments should already be stripped earlier in the pipeline) into a
    list of statement chunks, each a List[Token] in original order. Purely
    cosmetic boundary tokens (the separating NEWLINE/`;`, and surrounding
    blank runs) are consumed and not included in either neighboring chunk,
    so re-joining chunks with a caller-chosen separator reproduces an
    equivalent (not necessarily byte-identical) program.
    """
    chunks: List[List[Token]] = []
    current: List[Token] = []
    tracker = DepthTracker()
    last_significant: Optional[Token] = None

    def flush():
        # Drop chunks that are only whitespace noise (can happen with
        # blank lines / stray semicolons).
        if any(t.type not in ("SPACE", "NEWLINE") for t in current):
            chunks.append(current[:])
        current.clear()

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        # ';' at true top level is a statement separator, not punctuation
        # to feed into the tracker (it never affects nesting), so check
        # for it before updating depth.
        if tracker.depth == 0 and tok.type == "OP" and tok.value == ";":
            flush()
            last_significant = None
            i += 1
            continue

        if tracker.depth == 0 and tok.type == "NEWLINE":
            nxt = _next_significant(tokens, i + 1)
            leading_continuation = nxt is not None and (
                (nxt.type == "OP" and nxt.value in _CONTINUATION_OPS) or
                (nxt.type == "KEYWORD" and nxt.value in _CONTINUATION_KEYWORDS)
            )
            trailing_continuation = last_significant is not None and (
                (last_significant.type == "OP" and last_significant.value in _TRAILING_CONTINUATION_VALUES) or
                (last_significant.type == "KEYWORD" and last_significant.value in _TRAILING_CONTINUATION_KEYWORDS)
            )
            if leading_continuation or trailing_continuation:
                current.append(tok)
                i += 1
                continue
            flush()
            last_significant = None
            i += 1
            continue

        current.append(tok)
        tracker.feed(tok)
        if tok.type not in ("SPACE", "NEWLINE"):
            last_significant = tok

        # A depth-0 `end` directly followed by a new statement on the same
        # line is a statement boundary a bare newline scan would miss.
        if (tracker.depth == 0 and tok.type == "KEYWORD" and tok.value == "end"
                and not _continues_after_end(_next_significant(tokens, i + 1))):
            flush()
            last_significant = None
        i += 1

    flush()
    return chunks


def statement_text(tokens: List[Token]) -> str:
    """Flatten a single statement's own tokens back to source text,
    leaving its *internal* formatting untouched."""
    return "".join(t.value for t in tokens)


def contains_goto_or_label(tokens: List[Token]) -> bool:
    """True if a `goto` keyword or a `::label::` appears anywhere in
    `tokens`. Flattening a block containing either is unsafe (Lua forbids
    jumping between branches of an if/elseif chain the way our flattened
    state machine would require), so callers use this to bail out."""
    for t in tokens:
        if t.type == "KEYWORD" and t.value == "goto":
            return True
        if t.type == "OP" and t.value == "::":
            return True
    return False


def contains_depth0_break(tokens: List[Token]) -> bool:
    """True if a `break` keyword appears at nesting depth 0 of `tokens`
    (i.e. it would target whatever loop *encloses* this very span, not a
    loop declared inside it). Wrapping such a span in a synthetic
    `while` loop (as control-flow flattening does) would make that break
    exit the wrong loop, so callers must not flatten such a span."""
    tracker = DepthTracker()
    for tok in tokens:
        if tracker.depth == 0 and tok.type == "KEYWORD" and tok.value == "break":
            return True
        tracker.feed(tok)
    return False


def contains_depth0_continue(tokens: List[Token]) -> bool:
    """Same reasoning as contains_depth0_break, for Luau's `continue`: a
    depth-0 `continue` targets whatever loop encloses this span, so
    wrapping the span in control-flow flattening's synthetic `while`
    state machine would silently change what "continue the loop" means.
    `continue` only ever lexes as a KEYWORD token when the file was
    tokenized with luau=True (see lexer.py); a stock-Lua token stream
    simply never contains one, so this is always a safe no-op there."""
    tracker = DepthTracker()
    for tok in tokens:
        if tracker.depth == 0 and tok.type == "KEYWORD" and tok.value == "continue":
            return True
        tracker.feed(tok)
    return False


def find_function_spans(tokens: List[Token]) -> List[Tuple[int, int, int]]:
    """Scan the *whole* token list for every `function ... end` span,
    including nested ones. Returns a list of
    (function_kw_index, params_open_paren_index, matching_end_index)
    so callers can slice out params and body independently. Spans are
    returned outer-to-inner in the order their `function` keyword occurs;
    nested spans are included too (a caller that wants only top-level
    spans should filter using containment)."""
    spans = []
    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if tok.type == "KEYWORD" and tok.value == "function":
            # Find the parameter list's opening paren -- walk past an
            # optional dotted/colon name path first.
            j = i + 1
            if j < n and tokens[j].type == "NAME":
                j += 1
                while j < n and tokens[j].value in (".", ":"):
                    j += 1
                    if j < n and tokens[j].type == "NAME":
                        j += 1
                    else:
                        break
            # skip whitespace to '('
            while j < n and tokens[j].type in ("SPACE", "NEWLINE"):
                j += 1
            if j < n and tokens[j].value == "(":
                paren_idx = j
                end_idx = _find_matching_end(tokens, i)
                if end_idx is not None:
                    spans.append((i, paren_idx, end_idx))
        i += 1
    return spans


def body_start_after_params(tokens: List[Token], paren_idx: int) -> int:
    """Given the index of a function's parameter-list opening `(`, return
    the index of the first token of its *body* (i.e. just past the
    matching `)`)."""
    n = len(tokens)
    depth = 1
    i = paren_idx + 1
    while i < n and depth > 0:
        v = tokens[i].value
        if v == "(":
            depth += 1
        elif v == ")":
            depth -= 1
        i += 1
    return i


_TERMINAL_STATEMENT_KEYWORDS = {"return", "break", "continue"}


def _is_terminal_chunk(chunk: List[Token]) -> bool:
    """True if `chunk` contains a `return` / `break` / (Luau) `continue`
    statement at depth 0. Lua's grammar requires these to be the LAST
    statement of their block -- nothing (not even an inert local) may
    follow in the same block -- so a filler statement must never be
    spliced in directly after this chunk, or the result is a syntax error
    (`'end' expected ... near <filler>`).

    The scan is at *depth 0* so a `return` nested inside this chunk's own
    `if ... end` (which a filler CAN safely follow) doesn't count, while a
    `return` that really ends the chunk does -- including the case where a
    terse `local x = 1 return x` got merged into a single chunk because
    the source wrote both statements on one line with no separator between
    them. In valid Lua a depth-0 `return`/`break`/`continue` is always the
    block's final statement, so its mere presence means "nothing may
    follow". `continue` only lexes as a KEYWORD under luau=True; a
    stock-Lua stream never contains one, so it's a safe no-op there."""
    tracker = DepthTracker()
    for t in chunk:
        if (tracker.depth == 0 and t.type == "KEYWORD"
                and t.value in _TERMINAL_STATEMENT_KEYWORDS):
            return True
        tracker.feed(t)
    return False


def scatter_filler(tokens_slice: List[Token], rng, make_filler_tokens,
                    count: int) -> Tuple[List[Token], int]:
    """Split `tokens_slice` into top-level statements and splice up to
    `count` filler statements (each produced fresh by calling
    `make_filler_tokens()`, which returns a List[Token]) in at random
    boundary points. Returns (new_token_list, inserted_count). The
    original statement chunks are re-emitted as their *original* Token
    objects (not re-rendered to text), so any structure inside them --
    including nested function bodies -- survives completely untouched.

    A boundary immediately AFTER a terminal statement (`return`/`break`/
    `continue`) is never used as an insertion point: Lua forbids any
    statement after one in the same block, so a filler there would turn
    valid input into a syntax error. Such insertion points are simply
    skipped (dropped), which only ever means slightly fewer fillers than
    requested -- never a broken file."""
    if count <= 0:
        return tokens_slice, 0
    chunks = split_top_level_statements(tokens_slice)
    if not chunks:
        return tokens_slice, 0

    insert_points = sorted(rng.randint(0, len(chunks)) for _ in range(count))
    out: List[Token] = []
    inserted = 0
    it = iter(insert_points)
    nxt = next(it, None)
    idx = 0
    while True:
        # Insertion point `idx` sits just before chunk[idx] (and `idx ==
        # len(chunks)` means "at the very end"). It is unsafe iff the
        # chunk immediately before it is a terminal statement.
        after_terminal = idx > 0 and _is_terminal_chunk(chunks[idx - 1])
        while nxt is not None and nxt == idx:
            if not after_terminal:
                out.extend(make_filler_tokens())
                out.append(Token("NEWLINE", "\n"))
                inserted += 1
            nxt = next(it, None)
        if idx >= len(chunks):
            break
        out.extend(chunks[idx])
        out.append(Token("NEWLINE", "\n"))
        idx += 1
    return out, inserted


def scatter_into_all_blocks(tokens: List[Token], rng, make_filler_tokens,
                             count_per_block: int, skip_predicate=None) -> int:
    """Scatters filler statements (see scatter_filler) into the whole
    file's top-level statement sequence AND independently into every
    top-level function body. Mutates `tokens` in place (via slice
    assignment) and returns the total number of filler statements
    inserted.

    Function bodies are processed first, in descending position order,
    so that inserting/removing tokens inside one function's body never
    invalidates the still-to-be-processed positions of an earlier
    function or of the file level itself (nothing before a given index
    is ever touched while processing it or anything after it).

    `skip_predicate(body_tokens) -> bool`, if given, lets a caller refuse
    to touch a particular block (e.g. control-flow flattening skips
    anything containing a goto/label)."""
    total = 0
    spans = top_level_function_spans(tokens)
    for fn_idx, paren_idx, end_idx in sorted(spans, key=lambda s: s[0], reverse=True):
        body_start = body_start_after_params(tokens, paren_idx)
        body = tokens[body_start:end_idx]
        if skip_predicate and skip_predicate(body):
            continue
        new_body, n = scatter_filler(body, rng, make_filler_tokens, count_per_block)
        tokens[body_start:end_idx] = new_body
        total += n

    if not (skip_predicate and skip_predicate(tokens)):
        new_file, n = scatter_filler(tokens, rng, make_filler_tokens, count_per_block)
        tokens[:] = new_file
        total += n
    return total


def top_level_function_spans(tokens: List[Token]) -> List[Tuple[int, int, int]]:
    """Like find_function_spans, but filtered down to only spans that are
    not themselves nested inside another span -- i.e. functions defined
    directly in the file body, not closures defined inside other
    functions. Returned sorted by start index ascending."""
    all_spans = find_function_spans(tokens)
    top = []
    for span in all_spans:
        fn_idx, _, end_idx = span
        contained = any(
            other is not span and other[0] < fn_idx and end_idx <= other[2]
            for other in all_spans
        )
        if not contained:
            top.append(span)
    return sorted(top, key=lambda s: s[0])


def _find_matching_end(tokens: List[Token], function_kw_idx: int):
    """Given the index of a `function` keyword, find the index of its
    matching `end` by depth-counting from there."""
    n = len(tokens)
    tracker = DepthTracker()
    i = function_kw_idx
    while i < n:
        tok = tokens[i]
        before = tracker.depth
        tracker.feed(tok)
        if tok.type == "KEYWORD" and tok.value in ("end", "until") and tracker.depth == 0 and before > 0:
            return i
        i += 1
    return None
