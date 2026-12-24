"""
utils/github_sync.py
======================
Optional feature: after obfuscating, push the result straight to a file
in a GitHub repository, using the GitHub REST "contents" API.

This touches a real secret (a GitHub access token) and a real, possibly
shared repository, so every check in this file errs hard on the side of
refusing to run rather than guessing what you meant. Nothing here is
network-dependent to *validate* -- every one of these checks runs before
a single HTTP request is made, so a misconfiguration fails immediately
and locally, not halfway through a push.

What's required, and why it's required:

  * A JSON config file (default name: github_config.json, override with
    --github-config) holding the token and an explicit allow-list of
    repos it is permitted to push to. The token never goes on the
    command line (so it never ends up in your shell history or a
    process list) and is never printed back out, anywhere, even in
    --dry-run output or error messages.

  * The file's own permissions are checked on POSIX systems: if it's
    readable by anyone other than its owner, this refuses to run at all
    until you `chmod 600` it. A token sitting in a group/world-readable
    file defeats the point of keeping it out of the command line.

  * The repo passed via --github on the command line MUST already be
    listed, verbatim, in the config's "allowed_repos" list. A typo'd
    --github value, or a config that was copy-pasted and never actually
    reviewed, simply refuses rather than silently pushing somewhere you
    didn't mean to.

  * The destination path passed via --file must be a plain relative
    path inside the repo -- no leading "/", no ".." segments, nothing
    that could be read as "outside the repo" (the GitHub API wouldn't
    actually let that escape the repo either, but there's no reason to
    rely on the API catching our own bug).

  * Obviously placeholder tokens (an empty string, or something that
    still says e.g. "YOUR_TOKEN_HERE") are rejected outright, in case a
    template was copied without actually being filled in.

No third-party packages are used -- this talks to the GitHub API with
nothing but Python's own urllib, exactly like the rest of this project,
so installing this feature never requires anything beyond the stdlib.
"""

import base64
import json
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import List, Optional


GITHUB_API = "https://api.github.com"

_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")

_PLACEHOLDER_MARKERS = (
    "your_token_here", "your-token-here", "yourtokenhere",
    "changeme", "change_me", "change-me",
    "xxxx", "replace_me", "replace-me", "replace_with", "placeholder",
    "ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
)

_TOKEN_PREFIXES = ("ghp_", "github_pat_", "gho_", "ghu_", "ghs_", "ghr_")


class GithubConfigError(Exception):
    """Raised for any strict-validation failure on the config file or
    the --github/--file arguments. The message is always safe to print
    in full -- it never includes the token itself."""


class GithubPushError(Exception):
    """Raised when the GitHub API itself rejects the push (bad auth,
    repo/branch not found, conflicting sha, etc)."""


@dataclass
class GithubConfig:
    token: str
    allowed_repos: List[str]
    branch: str
    committer_name: str
    committer_email: str


def _fail(msg: str) -> "GithubConfigError":
    return GithubConfigError(msg)


def load_and_validate_config(config_path: str) -> GithubConfig:
    """Loads and STRICTLY validates the GitHub config file. Raises
    GithubConfigError (never crashes with a raw exception) on any
    problem, with a message that explains exactly what's wrong and
    never echoes the token."""
    if not os.path.isfile(config_path):
        raise _fail(
            f"GitHub config file not found: '{config_path}'.\n"
            f"Create one (see github_config.example.json for the format), "
            f"or point at a different file with --github-config PATH."
        )

    # --- permissions check (POSIX only; a no-op on Windows, which has
    # no equivalent "world-readable" bit to check here) ---
    if os.name == "posix":
        mode = stat.S_IMODE(os.stat(config_path).st_mode)
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise _fail(
                f"Refusing to read '{config_path}': it's readable/writable by "
                f"group or other users (mode {oct(mode)}). This file holds a "
                f"real GitHub token -- run:\n"
                f"    chmod 600 {config_path}\n"
                f"and try again."
            )

    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
    except OSError as exc:
        raise _fail(f"Could not read '{config_path}': {exc}")

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise _fail(f"'{config_path}' is not valid JSON: {exc}")

    if not isinstance(data, dict):
        raise _fail(f"'{config_path}' must contain a single JSON object, not a {type(data).__name__}.")

    # --- token ---
    token = data.get("token")
    if not isinstance(token, str) or not token.strip():
        raise _fail(f"'{config_path}': \"token\" is missing or empty.")
    token = token.strip()
    lowered = token.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        raise _fail(
            f"'{config_path}': \"token\" still looks like a placeholder value "
            f"from a template, not a real GitHub token. Replace it with an "
            f"actual personal access token."
        )
    if not token.startswith(_TOKEN_PREFIXES):
        raise _fail(
            f"'{config_path}': \"token\" doesn't start with any known GitHub "
            f"token prefix ({', '.join(p.rstrip('_') for p in _TOKEN_PREFIXES)}...). "
            f"Double-check you pasted a real personal access token, not "
            f"something else."
        )

    # --- allowed_repos ---
    allowed_repos = data.get("allowed_repos")
    if not isinstance(allowed_repos, list) or not allowed_repos:
        raise _fail(
            f"'{config_path}': \"allowed_repos\" must be a non-empty list of "
            f"\"owner/repo\" strings -- this is the explicit allow-list of "
            f"repos this token is permitted to push to from this tool."
        )
    for r in allowed_repos:
        if not isinstance(r, str) or not _REPO_RE.match(r):
            raise _fail(
                f"'{config_path}': \"allowed_repos\" entry {r!r} is not a "
                f"valid \"owner/repo\" string."
            )

    # --- optional fields, with safe defaults ---
    branch = data.get("branch", "main")
    if not isinstance(branch, str) or not branch.strip():
        raise _fail(f"'{config_path}': \"branch\", if present, must be a non-empty string.")

    committer_name = data.get("committer_name", "Aethyrion Shield")
    committer_email = data.get("committer_email", "aethyrion-shield@users.noreply.github.com")
    if not isinstance(committer_name, str) or not committer_name.strip():
        raise _fail(f"'{config_path}': \"committer_name\", if present, must be a non-empty string.")
    if not isinstance(committer_email, str) or not committer_email.strip():
        raise _fail(f"'{config_path}': \"committer_email\", if present, must be a non-empty string.")

    return GithubConfig(
        token=token,
        allowed_repos=allowed_repos,
        branch=branch.strip(),
        committer_name=committer_name.strip(),
        committer_email=committer_email.strip(),
    )


def validate_target_repo(config: GithubConfig, repo_arg: str) -> None:
    """The --github CLI value must match an allowed_repos entry exactly."""
    if not _REPO_RE.match(repo_arg):
        raise _fail(f"--github value '{repo_arg}' doesn't look like \"owner/repo\".")
    if repo_arg not in config.allowed_repos:
        raise _fail(
            f"Refusing to push to '{repo_arg}': it is not in this config's "
            f"\"allowed_repos\" list. Add it there explicitly first -- this "
            f"tool never pushes to a repo that isn't pre-approved in the "
            f"config file, even if the token could technically reach it."
        )


def validate_target_path(path_arg: str) -> str:
    """The --file CLI value must be a plain relative path inside the
    repo. Returns the normalised (forward-slash, no leading/trailing
    slash) path to use in the API URL."""
    if not path_arg or not path_arg.strip():
        raise _fail("--file must not be empty.")
    p = path_arg.strip().replace("\\", "/")
    if p.startswith("/"):
        raise _fail(f"--file '{path_arg}' must be a path *inside* the repo, not an absolute path.")
    parts = [seg for seg in p.split("/") if seg != ""]
    if not parts:
        raise _fail(f"--file '{path_arg}' is empty after normalising.")
    if any(seg == ".." for seg in parts):
        raise _fail(f"--file '{path_arg}' contains '..' -- refusing a path that could escape the repo.")
    if any(seg == "." for seg in parts):
        raise _fail(f"--file '{path_arg}' contains a bare '.' path segment, which isn't allowed here.")
    return "/".join(parts)


def _api_request(url: str, token: str, method: str, body: Optional[dict] = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "aethyrion-shield")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
            msg = err_body.get("message", "")
        except Exception:
            msg = ""
        return exc.code, {"message": msg}
    except urllib.error.URLError as exc:
        raise GithubPushError(f"Network error reaching the GitHub API: {exc.reason}")


def _url_encode_repo_path(repo_path: str) -> str:
    """URL-encodes each segment of a repo-relative path (spaces, '#',
    '?', '&', etc.) while leaving the '/' separators between segments
    alone. repo_path is already validated (by validate_target_path) to
    have no leading slash and no '..'/'.' segments, so this only ever
    narrows what reaches the URL, never changes its meaning."""
    return "/".join(urllib.parse.quote(segment, safe="") for segment in repo_path.split("/"))


def push_file(config: GithubConfig, repo: str, repo_path: str, content: str,
              commit_message: str, dry_run: bool = False) -> dict:
    """Creates or updates `repo_path` in `repo` on `config.branch` with
    `content` (text; will be base64-encoded for the API). Returns a
    small dict describing what happened. Raises GithubPushError on any
    API-level failure. Does nothing but report, when dry_run is True.

    `repo_path` itself is kept as-is (human-readable) for every message
    and return value below -- only the copy actually spliced into the
    request URL is encoded, so error text and the returned "path" field
    never show a user their own filename mangled with %20s in it."""
    owner, _, name = repo.partition("/")
    encoded_path = _url_encode_repo_path(repo_path)
    base_url = f"{GITHUB_API}/repos/{owner}/{name}/contents/{encoded_path}"
    query_url = f"{base_url}?ref={config.branch}"

    if dry_run:
        status, body = _api_request(query_url, config.token, "GET")
        if status == 200:
            action = "update"
        elif status == 404:
            action = "create"
        else:
            raise GithubPushError(
                f"Could not check '{repo_path}' in {repo}@{config.branch} "
                f"(HTTP {status}): {body.get('message', '(no message)')}"
            )
        return {
            "dry_run": True,
            "action": action,
            "repo": repo,
            "branch": config.branch,
            "path": repo_path,
            "bytes": len(content.encode("utf-8")),
        }

    existing_sha = None
    status, body = _api_request(query_url, config.token, "GET")
    if status == 200:
        existing_sha = body.get("sha")
    elif status == 401:
        raise GithubPushError("GitHub rejected the token (401 Unauthorized) -- it may be invalid, expired, or missing the 'repo' / 'contents' scope.")
    elif status == 403:
        raise GithubPushError(f"GitHub refused access to {repo} (403 Forbidden): {body.get('message', '(no message)')}")
    elif status == 404:
        existing_sha = None  # file doesn't exist yet -- this is a create, not an error
    elif status != 200:
        raise GithubPushError(f"Unexpected response checking {repo_path} in {repo} (HTTP {status}): {body.get('message', '(no message)')}")

    put_body = {
        "message": commit_message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": config.branch,
        "committer": {"name": config.committer_name, "email": config.committer_email},
    }
    if existing_sha:
        put_body["sha"] = existing_sha

    status, body = _api_request(base_url, config.token, "PUT", put_body)
    if status not in (200, 201):
        raise GithubPushError(
            f"GitHub rejected the push to {repo}/{repo_path} (HTTP {status}): "
            f"{body.get('message', '(no message)')}"
        )

    commit = body.get("commit", {}) or {}
    return {
        "dry_run": False,
        "action": "update" if existing_sha else "create",
        "repo": repo,
        "branch": config.branch,
        "path": repo_path,
        "commit_sha": commit.get("sha"),
        "commit_url": commit.get("html_url"),
    }
