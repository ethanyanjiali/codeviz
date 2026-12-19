"""Resolve a user-supplied source (local path or git URL) to a local directory.

Git URLs are shallow-cloned into the clone dir (default ./repos). Cloned code is
only ever read by the indexer — never imported, built or executed.

Clone failures become `UserError`s with a plain-language cause and a fix (D-024):
`classify_git_error` maps git's stderr to one of a few known situations. git never prompts
(the app has no terminal): credentials must come from a credential helper, `gh auth setup-git`
or an SSH agent.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .errors import UserError

GIT_URL = re.compile(r"^(https://|ssh://|git@)[\w.@:/~+-]+?(\.git)?/?$")
CLONE_TIMEOUT_S = 1800


def normalize_git_url(source: str) -> str:
    """Accept what people paste from a browser: drop /tree/<ref>…, /blob/…, ?query and #anchor."""
    s = source.strip()
    if s.startswith("https://"):
        s = re.split(r"[?#]", s, maxsplit=1)[0]
        s = re.sub(r"/(tree|blob|commits?|pulls?|issues|actions|wiki)(/.*)?$", "", s)
    return s.rstrip("/")


def is_git_url(source: str) -> bool:
    return bool(GIT_URL.match(normalize_git_url(source)))


def clone_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    name = re.sub(r"\.git$", "", name)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name) or "repo"


def _owner_name(url: str) -> str:
    """'owner-name' for disambiguating clones of different repos that share a name."""
    path = re.sub(r"^(https://|ssh://)[^/]+/|^git@[^:]+:", "", url)
    parts = [p for p in re.sub(r"\.git$", "", path).split("/") if p]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", "-".join(parts[-2:])) or "repo"


def git_host(url: str) -> str:
    if url.startswith("git@"):
        return url[4:].split(":", 1)[0]
    return urlparse(url).hostname or ""


def classify_git_error(stderr: str, url: str) -> UserError:
    """Turn git's stderr into a cause the user can act on."""
    s = stderr.lower()
    host = git_host(url) or "the git host"
    gh_login = ("`gh auth login" + ("" if host in ("github.com", "the git host") else f" --hostname {host}")
                + "` then `gh auth setup-git`")
    detail = stderr.strip()
    if "could not resolve host" in s or "could not resolve hostname" in s:
        return UserError(f"Can't reach {host}", "Check your network. Internal hosts often need the "
                         "company VPN; connect and retry.", detail, "network")
    if "permission denied (publickey)" in s or "host key verification failed" in s:
        return UserError(f"{host} rejected your SSH key",
                         f"Make sure your SSH key is added to {host} and loaded (`ssh-add -l`), and that "
                         f"`ssh -T git@{host}` works in Terminal. Or use the HTTPS URL instead.", detail, "auth")
    if ("authentication failed" in s or "could not read username" in s or "terminal prompts disabled" in s
            or "invalid username or password" in s or "403" in s):
        return UserError(f"{host} needs you to sign in",
                         f"Codeviz can't show a password prompt, so git must already be signed in. With the "
                         f"GitHub CLI: {gh_login}. Or use the SSH URL (git@{host}:owner/repo.git) if you have "
                         f"an SSH key set up.", detail, "auth")
    if "remote branch" in s and "not found" in s:
        return UserError("Branch not found", "Paste the repository URL itself (without /tree/<branch>).",
                         detail, "not_found")
    if "repository not found" in s or "not found" in s or "does not appear to be a git repository" in s:
        return UserError("Repository not found, or you don't have access",
                         f"Check the URL. If it's private or internal, git must be signed in to {host} with an "
                         f"account that can see it: {gh_login}, or use the SSH URL.", detail, "not_found")
    if "ssl certificate" in s or "certificate verify failed" in s or "unable to get local issuer" in s:
        return UserError(f"Couldn't verify {host}'s certificate",
                         "A corporate proxy or a self-signed certificate is in the way. Ask IT for the CA "
                         "certificate and point git at it (`git config --global http.sslCAInfo <file>`).",
                         detail, "tls")
    return UserError("git clone failed", "See the details below for git's own message.", detail, "git")


def repair_git_config_env(env) -> None:
    """Some tools pass git settings through GIT_CONFIG_COUNT / GIT_CONFIG_KEY_<n> / GIT_CONFIG_VALUE_<n>
    (e.g. an agent app setting `credential.<url>.helper` to "" to clear a helper). Launching an app
    can drop the empty values, leaving a key without its value — and then *every* git command fails
    with "missing config value GIT_CONFIG_VALUE_0" (D-039). Give such keys back their empty value;
    stop the count at the first missing key."""
    try:
        count = int(env.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        env.pop("GIT_CONFIG_COUNT", None)
        return
    for i in range(count):
        if f"GIT_CONFIG_KEY_{i}" not in env:
            env["GIT_CONFIG_COUNT"] = str(i)
            return
        env.setdefault(f"GIT_CONFIG_VALUE_{i}", "")


def _git_env() -> dict:
    env = os.environ.copy()
    repair_git_config_env(env)
    env["GIT_TERMINAL_PROMPT"] = "0"       # fail instead of waiting on an invisible prompt
    env["GCM_INTERACTIVE"] = "never"       # Git Credential Manager: same
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return env


def _origin(dest: Path) -> str | None:
    r = subprocess.run(["git", "-C", str(dest), "remote", "get-url", "origin"],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else None


def _same_repo(a: str, b: str) -> bool:
    norm = lambda u: re.sub(r"(\.git)?/?$", "", u.strip()).lower()   # noqa: E731
    return norm(a) == norm(b)


def resolve_source(source: str, clone_dir: str | Path, emit: Callable[[str], None] = print,
                   update: bool = False) -> Path:
    source = source.strip()
    if is_git_url(source):
        return _clone(normalize_git_url(source), Path(clone_dir), emit, update)
    p = Path(source).expanduser()
    if not p.is_dir():
        raise UserError("Not a folder or git URL",
                        "Enter a local folder path (e.g. ~/code/project) or a git URL "
                        "(https://host/owner/repo or git@host:owner/repo.git).", source, "input")
    return p.resolve()


def _clone(url: str, clone_dir: Path, emit, update: bool) -> Path:
    if shutil.which("git") is None:
        raise UserError("git is not installed",
                        "Install Apple's command line tools: run `xcode-select --install` in Terminal.",
                        kind="setup")
    dest = clone_dir / clone_name(url)
    if dest.exists() and (dest / ".git").exists():
        origin = _origin(dest)
        if origin and not _same_repo(origin, url):
            dest = clone_dir / _owner_name(url)          # another repo with the same name
    if dest.exists() and not (dest / ".git").exists():
        emit(f"Removing incomplete clone {dest.name} …")  # left over from a failed attempt
        shutil.rmtree(dest, ignore_errors=True)
    if dest.exists():
        if update:
            emit(f"Updating existing clone {dest} …")
            # No --depth: a shallow pull would cut the history between the old and new commits (D-053).
            subprocess.run(["git", "-C", str(dest), "pull", "--ff-only"], env=_git_env(),
                           check=False, capture_output=True, text=True, timeout=600)
        else:
            emit(f"Using existing clone {dest}")
        return dest.resolve()

    dest.parent.mkdir(parents=True, exist_ok=True)
    emit(f"Cloning {url} (shallow) …")
    try:
        r = subprocess.run(["git", "clone", "--depth", "1", "--", url, str(dest)], env=_git_env(),
                           capture_output=True, text=True, timeout=CLONE_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        shutil.rmtree(dest, ignore_errors=True)
        raise UserError("git clone timed out", f"Cloning took over {CLONE_TIMEOUT_S // 60} minutes. Check the "
                        "connection (VPN?), or clone it yourself and add the local folder.", str(e), "timeout") from e
    if r.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        raise classify_git_error(r.stderr, url)
    return dest.resolve()
