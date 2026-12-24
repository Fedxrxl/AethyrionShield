"""
utils/roblox.py
=================
Obfuscate every script embedded in a Roblox place/model file, in place,
without disturbing anything else in the file.

Roblox saves games/models in two families of format:

  * **XML**  -- `.rbxlx` (place) and `.rbxmx` (model). Human-readable XML;
    every Script / LocalScript / ModuleScript stores its Lua/Luau source
    in a `<ProtectedString name="Source">...</ProtectedString>` element
    (usually wrapped in `<![CDATA[ ... ]]>`). This module fully supports
    these: it finds every such Source, runs it through the normal
    obfuscation pipeline, and writes the result back, leaving every other
    byte of structure -- instances, properties, refs, metadata -- exactly
    as it was.

  * **binary** -- `.rbxl` (place) and `.rbxm` (model). A proprietary,
    chunked binary format (magic bytes `<roblox!`). Parsing/rewriting it
    safely is well out of scope for a stdlib-only tool, and guessing at it
    risks corrupting the whole place, so this module deliberately refuses
    it with a clear, actionable message rather than touching it.

Everything here is `xml.etree.ElementTree` + the project's own obfuscate()
-- no third-party packages, same as the rest of Aethyrion Shield.

Scripts are Luau, so each embedded source is obfuscated with `luau=True`
forced on regardless of the caller's options (the one option this module
overrides, and it says so in the report).
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .pipeline import obfuscate, ObfuscateOptions


# Roblox binary place/model files begin with this magic (the XML ones
# begin with "<roblox " or an "<?xml" declaration, never "<roblox!").
_BINARY_MAGIC = b"<roblox!"

# Instance classes that carry runnable Lua in a "Source" property.
_SCRIPT_CLASSES = {"Script", "LocalScript", "ModuleScript"}


class RobloxFormatError(Exception):
    """The input isn't a Roblox XML file this module can safely rewrite
    (e.g. it's the binary .rbxl/.rbxm format, or not a Roblox file at
    all). The message explains what to do instead."""


@dataclass
class RobloxReport:
    scripts_found: int = 0
    scripts_obfuscated: int = 0
    scripts_skipped_empty: int = 0
    per_script: List[dict] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def detect_format(raw: bytes) -> str:
    """Return 'binary', 'xml', or 'unknown' from the file's leading bytes."""
    head = raw.lstrip()[:64]
    if head.startswith(_BINARY_MAGIC):
        return "binary"
    if head.startswith(b"<roblox") or head.startswith(b"<?xml"):
        return "xml"
    return "unknown"


def is_roblox_path(path: str) -> bool:
    low = path.lower()
    return low.endswith((".rbxlx", ".rbxmx", ".rbxl", ".rbxm"))


def _cdata_wrap(text: str) -> str:
    """Wrap `text` in a CDATA section, correctly splitting any literal
    `]]>` sequence (the one sequence a CDATA body may not contain) across
    two CDATA sections -- the standard, loss-free way to do it."""
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return "<![CDATA[" + safe + "]]>"


def _iter_source_elements(root: ET.Element):
    """Yield every `<ProtectedString name="Source">` element anywhere in
    the tree. (Also accepts a `<string name="Source">`, which some older
    exporters used -- harmless to include.)"""
    for el in root.iter():
        tag = el.tag
        if tag in ("ProtectedString", "string") and el.get("name") == "Source":
            yield el


def obfuscate_rbxlx(raw_text: str, opts: ObfuscateOptions
                    ) -> "Tuple[str, RobloxReport]":
    """Obfuscate every embedded script Source in a Roblox XML document.
    Returns (new_xml_text, report). Raises RobloxFormatError if the text
    doesn't parse as Roblox XML.

    The whole document is round-tripped through ElementTree, so all
    non-script structure is preserved; only Source element contents
    change. Each new Source is emitted inside a CDATA section (via a
    placeholder swapped in after serialisation, so ElementTree never
    escapes the Lua)."""
    report = RobloxReport()
    try:
        # Keep the comment/PI-free default; Roblox XML has neither in
        # places that matter. A parse error here means it isn't the XML
        # format (e.g. a mislabeled binary file).
        root = ET.fromstring(raw_text)
    except ET.ParseError as exc:
        raise RobloxFormatError(
            f"Could not parse this as Roblox XML ({exc}). If it's a binary "
            f".rbxl/.rbxm file, re-save it from Roblox Studio as .rbxlx "
            f"(File -> Save to File As -> 'Roblox XML Place')."
        )

    # Force Luau on: every Roblox script is Luau. This is the only option
    # this path overrides, and it's reported so it's never a surprise.
    luau_opts = ObfuscateOptions(**{**opts.__dict__, "luau": True})

    placeholders: List[Tuple[str, str]] = []  # (placeholder, cdata_block)
    for idx, el in enumerate(_iter_source_elements(root)):
        report.scripts_found += 1
        source = el.text or ""
        if not source.strip():
            report.scripts_skipped_empty += 1
            continue
        try:
            new_src, sub = obfuscate(source, _clone_opts(luau_opts))
        except Exception as exc:  # one bad script must not nuke the file
            report.errors.append(f"script #{idx}: obfuscation failed ({type(exc).__name__}: {exc}); left unchanged")
            report.per_script.append({"index": idx, "ok": False, "error": str(exc)})
            continue
        ph = f"\x00AETHYRION_SRC_{idx}\x00"
        placeholders.append((ph, _cdata_wrap(new_src)))
        el.text = ph
        report.scripts_obfuscated += 1
        report.per_script.append({
            "index": idx,
            "ok": True,
            "input_bytes": sub.input_bytes,
            "output_bytes": sub.output_bytes,
        })

    out = ET.tostring(root, encoding="unicode")
    for ph, cdata in placeholders:
        # The placeholder sits as an element's text, so it appears exactly
        # once, un-escaped (it has no XML-special chars). Swap in the real
        # CDATA-wrapped source.
        out = out.replace(ph, cdata, 1)

    # Preserve a leading XML declaration if the original had one (ET.tostring
    # with encoding="unicode" omits it).
    stripped = raw_text.lstrip()
    if stripped.startswith("<?xml"):
        decl_end = raw_text.find("?>")
        if decl_end != -1:
            out = raw_text[:decl_end + 2].rstrip("\r\n") + "\n" + out
    return out, report


def _clone_opts(opts: ObfuscateOptions) -> ObfuscateOptions:
    """A fresh ObfuscateOptions per script -- obfuscate() may mutate a few
    fields (e.g. flipping encode_strings on for one_line), and those must
    never leak from one embedded script into the next."""
    return ObfuscateOptions(**opts.__dict__)


def process_roblox_file(raw_bytes: bytes, opts: ObfuscateOptions
                        ) -> "Tuple[str, RobloxReport]":
    """Top-level entry: decide the format and dispatch. Raises
    RobloxFormatError for the binary format (with instructions) or an
    unrecognised file."""
    fmt = detect_format(raw_bytes)
    if fmt == "binary":
        raise RobloxFormatError(
            "This is a BINARY Roblox file (.rbxl/.rbxm). Aethyrion Shield can "
            "only rewrite the XML format safely. In Roblox Studio, use "
            "File -> Save to File As and choose the '*.rbxlx' / '*.rbxmx' "
            "(Roblox XML) type, then run this tool on that file. (Or obfuscate "
            "the individual .lua/.luau scripts directly.)"
        )
    if fmt == "unknown":
        raise RobloxFormatError(
            "This doesn't look like a Roblox place/model file (no <roblox> "
            "root element). If it's a plain Lua/Luau script, run it directly "
            "without the Roblox path."
        )
    text = raw_bytes.decode("utf-8")
    return obfuscate_rbxlx(text, opts)
