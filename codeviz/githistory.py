"""Git history for chat context and in-app pulls (D-053).

- `history_text()` reads the history a chat needs (commits since the diagram's revision, recent
  commits, and any commit ids the user mentions) so every provider gets it, even without a shell.
- `pull_status()` / `pull()`: fast-forward-only `git pull` for any git checkout with an upstream,
  so the user doesn't have to leave the app to update a codebase.

Everything here is read-only except `pull()`, which only fast-forwards the checked-out branch.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .errors import UserError
from .sources import _git_env

LOG_FORMAT = "%h %ad %an: %s"
MAX_LOG = 150                   # commits listed per range
MAX_CHARS = 14_000              # whole history block
RECENT = 15
PULL_TIMEOUT_S = 300
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")


def git(repo: Path | str, *args: str, timeout: float = 20) -> tuple[int, str, str]:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                           env=_git_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def is_git(repo: Path | str) -> bool:
    return Path(repo).is_dir() and git(repo, "rev-parse", "--is-inside-work-tree")[1] == "true"


def resolve(repo: Path | str, rev: str) -> str | None:
    code, out, _ = git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    return out if code == 0 and out else None


def _log(repo, rng: str, limit: int = MAX_LOG) -> tuple[list[str], int]:
    code, out, _ = git(repo, "log", f"--format={LOG_FORMAT}", "--date=short", rng)
    lines = out.splitlines() if code == 0 and out else []
    return lines[:limit], len(lines)


def _range_text(repo, base: str, title: str) -> str:
    lines, total = _log(repo, f"{base}..HEAD")
    if not total:
        return f"### {title}\nNo commits between {base[:12]} and HEAD."
    _, stat, _ = git(repo, "diff", "--shortstat", base, "HEAD")
    _, dirs, _ = git(repo, "diff", "--dirstat=files,3", base, "HEAD")
    more = f"\n… and {total - len(lines)} older commits" if total > len(lines) else ""
    return (f"### {title}\n{total} commit(s), newest first. {stat}\n"
            + "\n".join(lines) + more
            + (f"\nWhere files changed (share of changed files per folder):\n{dirs}" if dirs else ""))


def history_text(repo: Path | str, bases: list[tuple[str, str | None]] = (), question: str = "") -> str:
    """The git history a chat should start from, or "" when the codebase isn't a git checkout."""
    if not is_git(repo):
        return ""
    head = resolve(repo, "HEAD")
    if not head:
        return ""
    shallow = git(repo, "rev-parse", "--is-shallow-repository")[1] == "true"
    _, branch, _ = git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    parts = [f"## Code history (read from git by Codeviz for you; exact)\n"
             f"HEAD is {head[:12]}" + (f" on {branch}" if branch else " (detached)")
             + (". This is a shallow clone: commits before the first clone/pull are not available."
                if shallow else ".")]
    seen = {head}
    for label, rev in bases:                       # e.g. the diagram's revision, the index's
        if rev and (base := resolve(repo, rev)) and base not in seen:
            seen.add(base)
            parts.append(_range_text(repo, base, f"Since {label} ({base[:12]})"))
    for sha in dict.fromkeys(_SHA.findall(question.lower())):
        full = resolve(repo, sha)
        if full and full not in seen:
            seen.add(full)
            parts.append(_range_text(repo, full, f"Since {sha} (mentioned by the user)"))
        elif not full:
            parts.append(f"### {sha}\nNot found in this checkout" + (" (it may predate the shallow clone)." if shallow else "."))
    recent, _ = _log(repo, "HEAD", RECENT)
    parts.append("### Most recent commits\n" + "\n".join(recent))
    parts.append("To see a commit's or range's full diff, read the changed files; the list above is complete "
                 "for the ranges shown.")
    text = "\n\n".join(parts)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n… (history truncated)"


# ------------------------------------------------------------------ pulling

def pull_status(repo: Path | str) -> dict | None:
    """Cheap (no network): can this checkout be fast-forwarded from an upstream branch?"""
    if not is_git(repo):
        return None
    _, branch, _ = git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    code, upstream, _ = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return {"branch": branch or None, "upstream": upstream if code == 0 and upstream else None}


def pull(repo: Path | str, emit=print) -> dict:
    """`git fetch` + fast-forward of the checked-out branch to its upstream. Never merges, rebases or
    discards local changes; refuses with a UserError saying why instead."""
    st = pull_status(repo)
    if st is None:
        raise UserError("Not a git checkout", "Only codebases in a git repository can be pulled.", kind="input")
    if not st["branch"]:
        raise UserError("No branch is checked out",
                        "The checkout is on a detached commit. Check out a branch, then pull again.", kind="input")
    if not st["upstream"]:
        raise UserError(f"{st['branch']} has no upstream branch",
                        f"Set one once in Terminal: `git -C {repo} branch --set-upstream-to=origin/{st['branch']}`.",
                        kind="input")
    before = resolve(repo, "HEAD")
    emit(f"Fetching {st['upstream']}…")
    code, _, err = git(repo, "fetch", "--quiet", timeout=PULL_TIMEOUT_S)
    if code != 0:
        raise UserError("Couldn't fetch from the remote", "Check the network and your git credentials.", err[-2000:],
                        kind="network")
    target = resolve(repo, "@{u}")
    if target == before:
        emit("Already up to date.")
        return {"before": before, "after": before, "commits": 0, "upstream": st["upstream"], "branch": st["branch"]}
    if git(repo, "merge-base", "--is-ancestor", before, target)[0] != 0:
        ahead = git(repo, "rev-list", "--count", f"{target}..HEAD")[1]
        raise UserError(f"{st['branch']} has diverged from {st['upstream']}",
                        f"It has {ahead} local commit(s) that aren't upstream, so it can't be fast-forwarded. "
                        "Merge or rebase it in Terminal; Codeviz never does that for you.", kind="input")
    emit(f"Fast-forwarding {st['branch']} to {target[:12]}…")
    code, _, err = git(repo, "merge", "--ff-only", "--quiet", "@{u}", timeout=PULL_TIMEOUT_S)
    if code != 0:
        raise UserError("Couldn't fast-forward",
                        "Local changes would be overwritten by the update. Commit or stash them in Terminal, "
                        "then pull again.", err[-2000:], kind="input")
    n = git(repo, "rev-list", "--count", f"{before}..{target}")[1]
    emit(f"Pulled {n} commit(s).")
    return {"before": before, "after": target, "commits": int(n or 0), "upstream": st["upstream"], "branch": st["branch"]}
