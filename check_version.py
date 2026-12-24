#!/usr/bin/env python3
"""
check_version.py -- Aethyrion Shield update check
=================================================
Compares the copy of Aethyrion Shield running right now against the latest
version published in your public GitHub repo, and prints a one-line verdict.
Meant to be called by starter.bat on launch, but it's a normal script you
can run by hand too:

    python check_version.py OWNER/REPO [BRANCH] [VERSION_FILE_PATH]

e.g.  python check_version.py Fedxrxl/AethyrionShield main VERSION

How it works
------------
* The LOCAL version is read from this install's own `VERSION` file (via
  utils.VERSION) -- the same file the banner uses.
* The LATEST version is fetched from the raw contents of `VERSION_FILE_PATH`
  (default: "VERSION") on `BRANCH` (default: "main") of your PUBLIC repo:
      https://raw.githubusercontent.com/OWNER/REPO/BRANCH/VERSION
  This is a read-only HTTPS GET of a public file -- no token, no auth, and
  nothing is ever sent anywhere.

Design rules (so it can live in a public launcher safely):
* It NEVER fails the launcher. Offline, repo not set up yet, GitHub down,
  file missing, garbage contents -- every one of those prints a short note
  and exits 0, so the tool always keeps working.
* Exit code is 0 in every normal case; it's only non-zero (10) when an
  update is genuinely available, purely so a caller that wants to can react
  to it. starter.bat just reads the printed line.
"""

import sys
import re
import os
import urllib.request
import urllib.error
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from utils import VERSION as LOCAL_VERSION
except Exception:
    LOCAL_VERSION = "0.0.0"

# Owner/repo must look like "owner/repo"; also used to reject the shipped
# placeholder so an un-configured launcher says "not set up" instead of
# trying to reach a repo that doesn't exist.
_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_PLACEHOLDER_HINTS = ("your-username", "your-repo", "owner/repo", "username/repo", "changeme")
# A plausible version string: optional leading v, then dotted digits
# (allowing a trailing pre-release/build tag we don't deeply parse).
_VERSION_RE = re.compile(r"^[vV]?\d+(?:\.\d+)*")

RELEASES_URL = "https://github.com/{repo}/releases"


def _parse(v: str):
    """Turn a version string into a list of ints for comparison. Leading
    'v' is ignored; each dotted segment contributes its leading integer
    (so '2.1.0', 'v2.1', '2.1.0-beta' all parse sensibly). Non-numeric
    junk contributes 0 rather than raising."""
    out = []
    for part in v.strip().lstrip("vV").split("."):
        m = re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    return out or [0]


def compare_versions(a: str, b: str) -> int:
    """-1 if a < b, 0 if equal, 1 if a > b (numeric, segment by segment)."""
    pa, pb = _parse(a), _parse(b)
    n = max(len(pa), len(pb))
    pa += [0] * (n - len(pa))
    pb += [0] * (n - len(pb))
    return (pa > pb) - (pa < pb)


def version_url(repo: str, branch: str, path: str) -> str:
    owner, _, name = repo.partition("/")
    enc_path = "/".join(quote(seg, safe="") for seg in path.strip("/").split("/") if seg)
    return f"https://raw.githubusercontent.com/{owner}/{name}/{quote(branch, safe='')}/{enc_path}"


def fetch_remote_version(repo: str, branch: str, path: str, timeout: float = 6.0) -> str:
    """Fetch and return the first whitespace-trimmed token of the remote
    VERSION file. Raises on any network/HTTP error (caller handles it)."""
    url = version_url(repo, branch, path)
    req = urllib.request.Request(url, headers={"User-Agent": "aethyrion-shield-updatecheck"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(256).decode("utf-8", "replace")
    first_line = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    return first_line


def _is_configured(repo: str) -> bool:
    if not repo or "/" not in repo:
        return False
    if not _REPO_RE.match(repo):
        return False
    low = repo.lower()
    return not any(h in low for h in _PLACEHOLDER_HINTS)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    repo = argv[0].strip() if len(argv) >= 1 else ""
    branch = (argv[1].strip() if len(argv) >= 2 and argv[1].strip() else "main")
    path = (argv[2].strip() if len(argv) >= 3 and argv[2].strip() else "VERSION")

    print(f"[version] This copy: v{LOCAL_VERSION}")

    if not _is_configured(repo):
        print("[version] Update check isn't set up yet (no public repo configured).")
        print("          Set the update repo in the launcher's settings (option 20),")
        print("          or edit UPDATE_REPO in aethyrion_settings.bat, e.g. Fedxrxl/AethyrionShield.")
        return 0

    try:
        remote = fetch_remote_version(repo, branch, path)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print(f"[version] Couldn't find '{path}' on {repo}@{branch} (HTTP 404). "
                  f"Make sure a VERSION file exists there. Skipping check.")
        else:
            print(f"[version] Update check skipped (GitHub returned HTTP {exc.code}).")
        return 0
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        print(f"[version] Couldn't reach GitHub to check for updates ({reason}). "
              f"You're offline or GitHub is unreachable -- continuing.")
        return 0
    except Exception as exc:  # never let the check break the launcher
        print(f"[version] Update check skipped ({type(exc).__name__}). Continuing.")
        return 0

    if not remote or not _VERSION_RE.match(remote):
        print(f"[version] The published VERSION file didn't contain a version I could read "
              f"({remote!r:.40}). Skipping check.")
        return 0

    cmp = compare_versions(LOCAL_VERSION, remote)
    if cmp < 0:
        print("=" * 60)
        print(f"  UPDATE AVAILABLE:  v{remote}  (you have v{LOCAL_VERSION})")
        print(f"  Get the latest from: {RELEASES_URL.format(repo=repo)}")
        print(f"                  or:  https://github.com/{repo}")
        print("=" * 60)
        return 10
    if cmp > 0:
        print(f"[version] You're running v{LOCAL_VERSION}, ahead of the published v{remote} "
              f"(dev/pre-release build).")
        return 0
    print(f"[version] You're up to date (v{LOCAL_VERSION} is the latest).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
