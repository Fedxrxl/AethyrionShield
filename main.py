#!/usr/bin/env python3
"""
Aethyrion Shield
================
CLI entry point. Obfuscates Lua / Luau source files.

Usage
-----
    python main.py input.lua
    python main.py input.lua -o output/my_script.lua
    python main.py input.lua --no-rename-functions --no-tables
    python main.py input.lua --junk 8 --dead-code 4 --seed 42
    python main.py input.lua --no-flatten --no-closures --quiet

By default, EVERY technique below is applied. Each can be switched off
individually if you want a lighter/faster pass:

  Variable renaming         --no-rename-vars
  Function renaming         --no-rename-functions
  String obfuscation        --no-strings
  Number obfuscation        --no-numbers
  Table/field obfuscation   --no-tables
  Table KEY renaming        --rename-keys  (off by default -- opt in; see --help)
  Junk instructions         --junk 0
  Dead code injection       --dead-code 0
  Control-flow flattening   --no-flatten
  Closure/dispatch-table    --no-closures
  Minification              --no-minify

Output is written to ./output/<name>_obf.lua by default, a detailed
stage-by-stage report is printed to stdout (use --quiet to suppress it),
and a run summary is appended to ./logs/obfuscator.log.

Optional: push the obfuscated result straight to a file in a GitHub
repo afterwards:

    python main.py input.lua --github myuser/myrepo --file scripts/out.lua

This REQUIRES a github_config.json (see github_config.example.json) with
a token and an explicit "allowed_repos" allow-list; --github must match
an entry in that list exactly, or it refuses to push. See
utils/github_sync.py for the full set of checks. Add --github-dry-run to
see what would happen without actually pushing.
"""

import argparse
import logging
import sys
from pathlib import Path

from utils import obfuscate, ObfuscateOptions, VERSION
from utils import github_sync
from utils import roblox

BASE_DIR = Path(__file__).resolve().parent
LOGS_DIR = BASE_DIR / "logs"
OUTPUT_DIR = BASE_DIR / "output"


def setup_logging() -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(LOGS_DIR / "obfuscator.log", encoding="utf-8"),
        ],
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Obfuscate a Lua / Luau source file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", help="Path to the Lua/Luau source file")
    parser.add_argument("-o", "--output", help="Output path (default: ./output/<name>_obf.lua)")

    parser.add_argument("--no-rename-vars", action="store_true", help="Don't rename local variables/parameters")
    parser.add_argument("--no-rename-functions", action="store_true", help="Don't rename functions defined in this file")
    parser.add_argument("--no-strings", action="store_true",
                         help="Don't rewrite string literals as decimal escapes "
                              "(keep them as plain readable text)")
    parser.add_argument("--no-numbers", action="store_true", help="Don't obfuscate numeric literals")
    parser.add_argument("--no-tables", action="store_true", help="Don't obfuscate table/field access")
    parser.add_argument(
        "--rename-keys", action="store_true",
        help="Also rename (not just re-spell) table/field key names -- but ONLY for a "
             "local table literal this file can PROVE is never passed elsewhere, "
             "iterated, or indexed with a non-literal key anywhere in the file; "
             "anything else (including every Roblox Instance property) is always left "
             "completely alone. Off by default: it's a stronger change than everything "
             "else here, and only ever applies in the subset of cases it can verify, so "
             "turning it on never breaks anything -- it just renames less than you might "
             "expect for tables that don't qualify."
    )
    parser.add_argument("--junk", type=int, default=4, metavar="N", help="Junk statements inserted per block (default 4; 0 disables)")
    parser.add_argument("--dead-code", type=int, default=2, metavar="N", help="Dead-code blocks injected per block (default 2; 0 disables)")
    parser.add_argument("--no-flatten", action="store_true", help="Don't flatten control flow into a state machine")
    parser.add_argument("--no-closures", action="store_true", help="Don't route file-level functions through a dispatch table")
    parser.add_argument("--no-minify", action="store_true", help="Keep original line breaks/spacing between statements")
    parser.add_argument("--no-banner", action="store_true", help="Don't add the protection banner comment")
    parser.add_argument(
        "--one-line", action="store_true",
        help="Flatten the entire output to a single physical line "
             "(statement separators become ';'; implies string encryption, "
             "since a long-bracket string's embedded newlines must be removed)",
    )
    parser.add_argument(
        "--luau", action="store_true",
        help="Parse Luau (Roblox) syntax, not just stock Lua: compound "
             "assignment (+= etc.), continue, string interpolation "
             "(`...{expr}...`), type annotations/generics, type-cast (::), "
             "and type/export-type alias statements. Type annotations, "
             "generics and alias statements are stripped entirely (Luau "
             "erases them at runtime anyway); string interpolation and "
             "if-then-else *expressions* are rewritten to plain Lua-shaped "
             "forms. Safe to use on plain Lua input too, but leave it off "
             "unless your script actually needs it.",
    )
    parser.add_argument("--seed", type=int, default=None, help="RNG seed, for reproducible output")
    parser.add_argument("--quiet", action="store_true", help="Suppress the stage-by-stage report on stdout")

    parser.add_argument(
        "--github", metavar="OWNER/REPO",
        help="After obfuscating, push the result to this GitHub repo (requires --file too). "
             "Must appear verbatim in github_config.json's \"allowed_repos\" list -- this "
             "never pushes anywhere not explicitly pre-approved there."
    )
    parser.add_argument(
        "--file", metavar="PATH", dest="github_file",
        help="Destination path *inside* the repo for --github (e.g. scripts/out.lua). "
             "Must be a relative path with no '..' segments."
    )
    parser.add_argument(
        "--github-config", metavar="PATH", default="github_config.json",
        help="Path to the GitHub config JSON (default: ./github_config.json). "
             "See github_config.example.json for the required format."
    )
    parser.add_argument(
        "--github-message", metavar="MSG", default=None,
        help="Commit message for the GitHub push (default: an auto-generated one)."
    )
    parser.add_argument(
        "--github-dry-run", action="store_true",
        help="With --github/--file: validate everything and report whether this would "
             "create or update the file, but don't actually contact GitHub to push."
    )
    args = parser.parse_args(argv)

    if (args.github is None) != (args.github_file is None):
        parser.error("--github and --file must be given together")

    setup_logging()
    log = logging.getLogger("aethyrion_shield.main")
    log.info("=== Aethyrion Shield v%s run started ===", VERSION)

    input_path = Path(args.input)
    try:
        raw_bytes = input_path.read_bytes()
    except OSError as exc:
        log.error("failed to read input file: %s", exc)
        print(f"Error: could not read '{args.input}': {exc}", file=sys.stderr)
        return 1

    opts = ObfuscateOptions(
        rename_vars=not args.no_rename_vars,
        rename_functions=not args.no_rename_functions,
        encode_strings=not args.no_strings,
        obfuscate_numbers=not args.no_numbers,
        obfuscate_tables=not args.no_tables,
        rename_table_keys=args.rename_keys,
        junk_count=args.junk,
        dead_code_count=args.dead_code,
        flatten=not args.no_flatten,
        closures=not args.no_closures,
        minify=not args.no_minify,
        banner=not args.no_banner,
        one_line=args.one_line,
        luau=args.luau,
        seed=args.seed,
    )
    log.info("options=%s", opts)

    # Roblox place/model file? (.rbxlx/.rbxmx XML, or binary .rbxl/.rbxm --
    # the latter is refused with instructions.) Detected by extension OR by
    # the file's own leading bytes, so a mislabeled file is still caught.
    is_roblox = roblox.is_roblox_path(args.input) or \
        roblox.detect_format(raw_bytes) in ("binary", "xml")

    if is_roblox:
        try:
            result, rbx_report = roblox.process_roblox_file(raw_bytes, opts)
        except roblox.RobloxFormatError as exc:
            log.error("roblox processing aborted: %s", exc)
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        except Exception:
            log.exception("roblox processing failed")
            raise
        if not args.quiet:
            print(f"Roblox file: obfuscated {rbx_report.scripts_obfuscated} of "
                  f"{rbx_report.scripts_found} embedded script(s) "
                  f"({rbx_report.scripts_skipped_empty} empty skipped); Luau mode "
                  f"forced on for embedded scripts.")
            for item in rbx_report.per_script:
                if item.get("ok"):
                    print(f"      script #{item['index']}: "
                          f"{item['input_bytes']} -> {item['output_bytes']} bytes")
            for err in rbx_report.errors:
                print(f"      [warn] {err}")
            print()
        log.info("roblox report: %s obfuscated / %s found, errors=%s",
                 rbx_report.scripts_obfuscated, rbx_report.scripts_found, rbx_report.errors)
    else:
        try:
            source = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            log.error("input is not UTF-8 text: %s", exc)
            print(f"Error: '{args.input}' is not a UTF-8 text file: {exc}", file=sys.stderr)
            return 1
        try:
            result, report = obfuscate(source, opts)
        except Exception:
            log.exception("obfuscation failed")
            raise

    if args.output:
        output_path = Path(args.output)
    else:
        OUTPUT_DIR.mkdir(exist_ok=True)
        output_path = OUTPUT_DIR / f"{input_path.stem}_obf{input_path.suffix or '.lua'}"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(result, encoding="utf-8")

    if not args.quiet and not is_roblox:
        print(report.render())
        print()
    print(f"Obfuscated: {input_path} -> {output_path}")

    log.info("wrote obfuscated output to %s (%d bytes)", output_path, len(result))
    if not is_roblox:
        for line in report.lines:
            log.info("%s", line)

    if args.github:
        try:
            gh_config = github_sync.load_and_validate_config(args.github_config)
            github_sync.validate_target_repo(gh_config, args.github)
            repo_path = github_sync.validate_target_path(args.github_file)
        except github_sync.GithubConfigError as exc:
            print(f"\nGitHub push aborted: {exc}", file=sys.stderr)
            log.error("github push aborted (config/validation): %s", exc)
            return 1

        commit_message = args.github_message or (
            f"Aethyrion Shield: update {repo_path} ({len(result)} bytes)"
        )

        try:
            outcome = github_sync.push_file(
                gh_config, args.github, repo_path, result,
                commit_message, dry_run=args.github_dry_run,
            )
        except github_sync.GithubPushError as exc:
            print(f"\nGitHub push failed: {exc}", file=sys.stderr)
            log.error("github push failed: %s", exc)
            return 1

        if outcome["dry_run"]:
            print(
                f"\n[dry run] Would {outcome['action']} '{outcome['path']}' in "
                f"{outcome['repo']}@{outcome['branch']} ({outcome['bytes']} bytes). "
                f"No request was sent to push it."
            )
        else:
            print(
                f"\nPushed to GitHub: {outcome['action']}d '{outcome['path']}' in "
                f"{outcome['repo']}@{outcome['branch']}"
                + (f" ({outcome['commit_url']})" if outcome.get("commit_url") else "")
            )
            log.info("github push succeeded: %s", outcome)

    return 0


if __name__ == "__main__":
    sys.exit(main())
