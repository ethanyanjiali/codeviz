"""Timeline of how a codebase evolved since Codeviz first saw it (D-054, docs/PLAN-timeline.md).

Phase 1, no AI: the main branch's first-parent commits from the baseline to HEAD are measured
(lines and files per commit, mapped onto the top-level diagram's parts), grouped into *arcs*
(work on one new area, one part, or one very large commit) and placed in the week each arc
finished. A week with at least one major arc becomes one milestone; quiet weeks get none, so
there is at most one milestone per week.

Baseline: for a shallow clone, the clone's boundary commit (where history starts); otherwise
`meta.first_revision` (recorded from 0.10.11 on), else the oldest revision Codeviz recorded for
the codebase (index, diagram versions).
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from pathlib import Path

from .githistory import git, is_git, resolve
from .indexer import modules_in_scope

MAX_COMMITS = 5000
ARC_GAP_S = 14 * 86400          # a pause longer than this ends an arc
BIG_COMMIT_LINES = 2000         # one commit this big is an arc of its own
NEW_AREA_MIN_LINES = 200
PART_MIN_LINES = 400
PART_MIN_SHARE = 0.03           # of the part's current lines
_PR = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)")
TIMELINE_VERSION = 2


# ------------------------------------------------------------------ git facts

def _new_path(p: str) -> str:
    """numstat rename forms: 'a => b' and 'dir/{a => b}/f' -> the new path."""
    if "{" in p and " => " in p:
        return re.sub(r"\{[^{}]*? => ([^{}]*)\}", r"\1", p).replace("//", "/")
    return p.split(" => ")[-1] if " => " in p else p


def commits_since(repo, base: str, limit: int = MAX_COMMITS) -> list[dict]:
    """First-parent commits base..HEAD, oldest first, with per-file line counts and created/deleted
    files (merge commits are diffed against their first parent, so a merged PR is one unit)."""
    code, out, _ = git(repo, "log", "--first-parent", "--diff-merges=first-parent", "--numstat", "--summary",
                       "--format=\x1e%H\x1f%h\x1f%at\x1f%an\x1f%s", f"-n{limit}", f"{base}..HEAD", timeout=120)
    if code != 0:
        return []
    commits = []
    for chunk in out.split("\x1e"):
        if not chunk.strip():
            continue
        head, _, body = chunk.partition("\n")
        sha, short, at, author, subject = (head.split("\x1f") + [""] * 5)[:5]
        files, created, deleted = {}, set(), set()
        for line in body.splitlines():
            if "\t" in line:
                a, d, p = line.split("\t", 2)
                files[_new_path(p)] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
            elif line.startswith(" create mode "):
                created.add(line.split(" ", 4)[-1])
            elif line.startswith(" delete mode "):
                deleted.add(line.split(" ", 4)[-1])
        m = _PR.search(subject)
        commits.append({"sha": sha, "short": short, "at": int(at or 0), "author": author, "subject": subject,
                        "pr": (m.group(1) or m.group(2)) if m else None,
                        "files": files, "created": created, "deleted": deleted})
    commits.reverse()
    return commits


def baseline(repo, meta: dict, recorded: list[str]) -> dict | None:
    """Where the timeline starts: {rev, at, how}. `recorded`: revisions Codeviz saw (oldest unknown)."""
    if not is_git(repo):
        return None
    head = resolve(repo, "HEAD")
    shallow = git(repo, "rev-parse", "--is-shallow-repository")[1] == "true"
    cands = []
    if shallow:
        _, last, _ = git(repo, "rev-list", "--first-parent", "HEAD", timeout=60)
        if last:
            cands.append((last.splitlines()[-1], "first clone"))
    for rev in [meta.get("first_revision"), *recorded]:
        if rev and (full := resolve(repo, rev)):
            cands.append((full, "first indexed"))
    best = None
    for rev, how in cands:
        if rev != head and git(repo, "merge-base", "--is-ancestor", rev, "HEAD")[0] != 0:
            continue                                    # not in this branch's history
        n = int(git(repo, "rev-list", "--first-parent", "--count", f"{rev}..HEAD")[1] or 0)
        if best is None or n > best[2]:
            best = (rev, how, n)
    # Recorded first revision no longer in this branch's history: an older Codeviz pulled with
    # --depth 1 and cut it off (repairable by fetching that span again, phase 2).
    first = meta.get("first_revision")
    gap = bool(first and first != head and (resolve(repo, first) is None
                                             or git(repo, "merge-base", "--is-ancestor", first, "HEAD")[0] != 0))
    rev, how = (best[0], best[1]) if best else (head, "first clone")
    at = int(git(repo, "show", "-s", "--format=%at", rev)[1] or 0)
    return {"rev": rev, "short": rev[:9], "at": at, "how": how, "shallow": shallow, "history_gap": gap}


def _baseline_paths(repo, rev: str) -> tuple[set[str], set[str]]:
    _, out, _ = git(repo, "ls-tree", "-r", "--name-only", rev, timeout=60)
    files = set(out.splitlines())
    return files, {_area(f) for f in files}


def _area(path: str) -> str:
    """A folder at most two levels deep: where 'new areas' are detected."""
    parts = path.split("/")[:-1]
    return "/".join(parts[:2]) if parts else ""


def pr_url_template(repo) -> str | None:
    """'https://github.com/owner/repo/pull/{n}' when origin is on GitHub, else None."""
    _, url, _ = git(repo, "remote", "get-url", "origin")
    m = re.match(r"(?:https?://|ssh://git@|git@)github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?/?$", url or "")
    return f"https://github.com/{m.group(1)}/{m.group(2)}/pull/{{n}}" if m else None


# ------------------------------------------------------------------ measuring

def _milestone_files(cs: list[dict]) -> dict:
    """The files a milestone created and changed most, [path, lines] (what the model reads)."""
    churn, born = defaultdict(int), set()
    for c in cs:
        born |= c["created"]
        for path, (a, d) in c["files"].items():
            churn[path] += a + d
    order = sorted(churn.items(), key=lambda x: -x[1])
    return {"created": [[p, n] for p, n in order if p in born][:25],
            "changed": [[p, n] for p, n in order if p not in born][:15]}


def _week(at: int) -> tuple[str, int]:
    d = dt.datetime.fromtimestamp(at).date()
    y, w, _ = d.isocalendar()
    monday = d - dt.timedelta(days=d.weekday())
    return f"{y}-W{w:02d}", int(dt.datetime.combine(monday, dt.time()).timestamp())


def build(repo, index: dict, top_parts: list[dict], meta: dict, recorded: list[str]) -> dict:
    base = baseline(repo, meta, recorded)
    if base is None:
        return {"version": TIMELINE_VERSION, "available": False,
                "reason": "This codebase isn't a git repository, so it has no history to show."}
    _, branch, _ = git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    head = resolve(repo, "HEAD")
    head_at = int(git(repo, "show", "-s", "--format=%at", head)[1] or 0)
    commits = commits_since(repo, base["rev"]) if head != base["rev"] else []
    base_files, base_areas = _baseline_paths(repo, base["rev"])

    # current files -> part, and each part's size
    mods = index["modules"]
    part_of: dict[str, str] = {}
    part_loc: dict[str, int] = defaultdict(int)
    for p in top_parts:
        for name in modules_in_scope(index, p.get("packages") or []):
            m = mods[name]
            part_of.setdefault(m["path"], p["id"])
    loc_of = {m["path"]: m.get("loc", 0) for m in mods.values()}
    for path, pid in part_of.items():
        part_loc[pid] += loc_of.get(path, 0)

    # arcs: per new area (created since the baseline), per part, or one very large commit
    created_areas: set[str] = set()
    arcs: list[dict] = []
    open_arc: dict[str, dict] = {}
    for c in commits:
        lines_by_key: dict[str, int] = defaultdict(int)
        total = 0
        for path, (a, d) in c["files"].items():
            n = a + d
            area = _area(path)
            if area and area not in base_areas:
                created_areas.add(area)
                key = f"area:{area}"
            elif path in part_of:
                # Existing parts are worked on all the time: measured per week, or one part
                # touched daily would make a single arc spanning all history.
                key = f"part:{part_of[path]}@{_week(c['at'])[0]}"
            else:
                continue                                # docs, tests, config outside the diagram
            lines_by_key[key] += n
            total += n
        if total >= BIG_COMMIT_LINES and len(lines_by_key) > 2:
            lines_by_key = {f"commit:{c['short']}": total}
        for key, n in lines_by_key.items():
            arc = open_arc.get(key)
            if arc is None or c["at"] - arc["end"] > ARC_GAP_S:
                arc = {"key": key, "start": c["at"], "end": c["at"], "lines": 0, "commits": [], "created": 0}
                open_arc[key] = arc
                arcs.append(arc)
            arc["end"] = c["at"]
            arc["lines"] += n
            arc["commits"].append(c["short"])
            arc["created"] += sum(1 for f in c["created"] if (f in part_of or _area(f) not in base_areas))

    by_short = {c["short"]: c for c in commits}

    def arc_parts(arc) -> list[str]:
        seen = defaultdict(int)
        for s in arc["commits"]:
            for path, (a, d) in by_short[s]["files"].items():
                if path in part_of:
                    seen[part_of[path]] += a + d
        return [p for p, _ in sorted(seen.items(), key=lambda x: -x[1])]

    def major(arc) -> bool:
        kind, _, name = arc["key"].partition(":")
        name = name.partition("@")[0]
        if kind == "area":
            return arc["lines"] >= NEW_AREA_MIN_LINES
        if kind == "commit":
            return True
        return arc["lines"] >= max(PART_MIN_LINES, PART_MIN_SHARE * part_loc.get(name, 0))

    names = {p["id"]: p["name"] for p in top_parts}

    def describe(arc) -> dict:
        kind, _, name = arc["key"].partition(":")
        name = name.partition("@")[0]
        cs = [by_short[s] for s in arc["commits"]]
        biggest = max(cs, key=lambda c: sum(a + d for a, d in c["files"].values()))
        label = {"area": f"New area {name}/", "part": names.get(name, name), "commit": "Large change"}[kind]
        return {"key": arc["key"], "kind": kind, "label": label, "title": biggest["subject"],
                "start": arc["start"], "end": arc["end"], "lines": arc["lines"], "commits": arc["commits"],
                "parts": arc_parts(arc), "created_files": arc["created"]}

    # weeks -> at most one milestone each
    weeks: dict[str, list[dict]] = defaultdict(list)
    for arc in arcs:
        if major(arc):
            weeks[_week(arc["end"])[0]].append(describe(arc))
    milestones = []
    for wk in sorted(weeks):
        arcs_w = sorted(weeks[wk], key=lambda a: -a["lines"])
        shorts = sorted({s for a in arcs_w for s in a["commits"]}, key=lambda s: by_short[s]["at"])
        cs = [by_short[s] for s in shorts]
        touched = defaultdict(int)
        added_lines = sum(a for c in cs for a, _ in c["files"].values())
        deleted_lines = sum(d for c in cs for _, d in c["files"].values())
        for a in arcs_w:
            for p in a["parts"]:
                touched[p] += 1
        born = {f for c in cs for f in c["created"]}           # files this milestone created
        born_loc = defaultdict(int)
        for f in born:
            if f in part_of:
                born_loc[part_of[f]] += loc_of.get(f, 0)
        new_parts = [p for p in touched if part_loc.get(p) and born_loc[p] >= 0.5 * part_loc[p]]
        lead = arcs_w[0]
        others = len(arcs_w) - 1
        milestones.append({
            "id": wk, "week_start": _week(lead["end"])[1],
            "start": min(a["start"] for a in arcs_w), "end": max(a["end"] for a in arcs_w),
            "title": lead["title"], "lead": lead["label"],
            "summary": f"{len(cs)} commit{'s' * (len(cs) != 1)} · +{added_lines:,} −{deleted_lines:,} lines"
                       + (f" · began {dt.date.fromtimestamp(lead['start']):%b %-d}"
                          if _week(lead["start"])[0] != wk else "")
                       + (f" · and {others} other major change{'s' * (others != 1)}" if others else ""),
            "arcs": arcs_w,
            "files": _milestone_files(cs),
            "commits": [{"short": c["short"], "at": c["at"], "author": c["author"], "subject": c["subject"],
                         "pr": c["pr"], "lines": sum(a + d for a, d in c["files"].values())} for c in cs],
            "parts": {"added": new_parts, "changed": [p for p in touched if p not in new_parts]},
        })

    # when each part (mostly) came into being: None = already there at the baseline
    appear: dict[str, int | None] = {}
    created_at = {}
    for c in commits:
        for f in c["created"]:
            created_at.setdefault(f, c["at"])
    for pid in names:
        files = [f for f, q in part_of.items() if q == pid]
        total = sum(loc_of.get(f, 0) for f in files) or 1
        old = sum(loc_of.get(f, 0) for f in files if f in base_files or f not in created_at)
        if old >= 0.5 * total:
            appear[pid] = None
            continue
        acc, when = old, None
        for f in sorted((f for f in files if f in created_at), key=lambda f: created_at[f]):
            acc += loc_of.get(f, 0)
            if acc >= 0.5 * total:
                when = created_at[f]
                break
        appear[pid] = when

    return {"version": TIMELINE_VERSION, "available": True, "branch": branch or None, "pr_url": pr_url_template(repo),
            "baseline": base, "head": {"rev": head, "short": head[:9], "at": head_at},
            "commits": [{"short": c["short"], "at": c["at"], "subject": c["subject"][:120],
                         "lines": sum(a + d for a, d in c["files"].values())} for c in commits],
            "milestones": milestones, "parts_appear": appear,
            "truncated": len(commits) >= MAX_COMMITS}


# ------------------------------------------------------------------ AI write-ups (D-054b)

NOTES_BATCH = 6
NOTES_VERSION = 2               # bump when the write-up's shape changes: older ones are rewritten

MILESTONE_SYSTEM = """You write the history of a codebase as milestones, for an engineer who wants to
understand how its big features got in. Each milestone below is one week of the main branch in which
something major happened; Codeviz measured it from git: the commits, the lines they changed, the
diagram parts they touched, and the files created or changed with the classes and functions in them.

For each milestone write:
- title: the feature or change itself, like a release-note headline (at most 8 words), e.g.
  "Disaggregated prefill and decode" or "Scheduler rewritten around a token budget". Not a commit
  subject, no PR numbers, no "and other changes".
- summary: 2-3 sentences on what it added or changed and how it fits the architecture, naming the
  real components, classes or files. If the week holds several major changes, lead with the
  biggest and mention the others briefly.
- why: one sentence on why it matters to someone working on this codebase.
- parts: the diagram part ids it affects most (from the ids given; may be empty).
- key_commits: 1-5 short hashes, copied from the list, of the commits that carried it.
- features: one entry per distinct big update in the week, biggest first (several major changes
  that are really one feature are one entry; a week with one big update has one entry). Each:
  title (release-note headline), summary (1-2 sentences), key_commits (1-4 short hashes).
Use only what the measurements, commit subjects and commit messages support; never invent features
or ids."""


def milestone_sig(m: dict) -> str:
    """Identifies a milestone's content: a write-up is reused until its commits change."""
    import hashlib
    raw = f"v{NOTES_VERSION}:{m['id']}:" + ",".join(c["short"] for c in m["commits"])
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _symbols(index: dict, path: str) -> str:
    m = next((x for x in index["modules"].values() if x.get("path") == path), None)
    if not m:
        return ""
    bits = []
    if m.get("doc"):
        bits.append(m["doc"].strip().splitlines()[0][:140])
    cls = [c["name"] for c in m.get("classes", [])][:8]
    fns = [f["name"] for f in m.get("functions", []) if not f["name"].startswith("_")][:8]
    if cls:
        bits.append("classes: " + ", ".join(cls))
    if fns:
        bits.append("functions: " + ", ".join(fns))
    return " — " + "; ".join(bits) if bits else ""


def commit_message(repo, short: str, limit: int = 1500) -> str:
    """The full commit message (squash merges usually carry the PR description)."""
    code, out, _ = git(repo, "show", "-s", "--format=%B", short)
    out = out.strip() if code == 0 else ""
    return out if len(out) <= limit else out[:limit] + " …"


def _milestone_text(m: dict, index: dict, names: dict, repo=None) -> str:
    when = dt.date.fromtimestamp(m["week_start"]).isoformat()
    arcs = "\n".join(f"- {a['label']}: {a['lines']:,} lines, {len(a['commits'])} commits, "
                     f"{dt.date.fromtimestamp(a['start'])} to {dt.date.fromtimestamp(a['end'])}; "
                     f"biggest: {a['title']}" for a in m["arcs"])
    parts = ", ".join([f"{names.get(p, p)} [{p}] (mostly new code)" for p in m["parts"]["added"]]
                      + [f"{names.get(p, p)} [{p}]" for p in m["parts"]["changed"]]) or "(none mapped)"
    commits = "\n".join(f"- {c['short']} {dt.date.fromtimestamp(c['at'])} {c['author']}: {c['subject']} ({c['lines']:,} lines)"
                        for c in sorted(m["commits"], key=lambda c: -c["lines"])[:40])
    more = f"\n… and {len(m['commits']) - 40} smaller commits" if len(m["commits"]) > 40 else ""
    created = "\n".join(f"- {p} ({n:,} lines){_symbols(index, p)}" for p, n in m["files"]["created"]) or "(none)"
    changed = "\n".join(f"- {p} ({n:,} lines changed){_symbols(index, p)}" for p, n in m["files"]["changed"]) or "(none)"
    msgs = ""
    if repo is not None:
        big = sorted(m["commits"], key=lambda c: -c["lines"])[:6]
        msgs = "\nMessages of the largest commits:\n" + "\n\n".join(
            f"[{c['short']}]\n{commit_message(repo, c['short'], 900)}" for c in big)
    return (f"## Milestone {m['id']} (week of {when})\nMeasured: {m['summary']}\nMajor changes:\n{arcs}\n"
            f"Diagram parts touched: {parts}\nCommits (largest first):\n{commits}{more}\n"
            f"Files created:\n{created}\nFiles most changed:\n{changed}{msgs}")


def write_milestones(provider, timeline: dict, index: dict, top_parts: list[dict], pending: list[dict], emit,
                     repo=None) -> dict:
    """Ask the model to write up `pending` milestones (batches of NOTES_BATCH). Returns
    {sig: note}; every cited part and commit is checked against the measurements."""
    from .explain.schemas import MilestoneNotes
    names = {p["id"]: p["name"] for p in top_parts}
    diagram = "\n".join(f"- {p['name']} [{p['id']}]: {p.get('tagline', '')}" for p in top_parts) or "(no diagram yet)"
    head = (f"Codebase: {index['repo_name']} (branch {timeline.get('branch') or 'HEAD'}), history since "
            f"{dt.date.fromtimestamp(timeline['baseline']['at'])} ({timeline['baseline']['short']}).\n\n"
            f"## Top-level architecture diagram\n{diagram}")
    out = {}
    for i in range(0, len(pending), NOTES_BATCH):
        batch = pending[i:i + NOTES_BATCH]
        n = len(pending)
        emit(f"Writing {n} milestone summar{'y' if n == 1 else 'ies'}…" if n <= NOTES_BATCH
             else f"Writing milestone summaries {i + 1}-{i + len(batch)} of {n}…")
        user = head + "\n\n" + "\n\n".join(_milestone_text(m, index, names, repo) for m in batch)
        res = provider.structured(MILESTONE_SYSTEM, user, MilestoneNotes, emit)
        by_id = {m["id"]: m for m in batch}
        for note in res.milestones:
            m = by_id.get(note.id)
            if not m:
                continue
            shorts = {c["short"] for c in m["commits"]}

            def cited(ids, n):
                return list(dict.fromkeys(s for c in ids for s in shorts
                                          if len(c) >= 7 and (s.startswith(c[:len(s)]) or c.startswith(s))))[:n]
            out[milestone_sig(m)] = {
                "features": [{"title": f.title.strip()[:120], "summary": f.summary.strip(),
                              "key_commits": cited(f.key_commits, 4)} for f in note.features if f.title.strip()],
                "title": note.title.strip()[:120], "summary": note.summary.strip(), "why": note.why.strip(),
                "parts": [p for p in note.parts if p in names],
                "key_commits": cited(note.key_commits, 5)}
    return out


# ------------------------------------------------------------------ Ask about a milestone (D-054c)

ASK_DIFF_CHARS = 5000           # per key commit
ASK_TOTAL_CHARS = 24_000


def milestone_context(repo, tl: dict, m: dict, index: dict, names: dict, feature: int | None = None) -> tuple[str, str]:
    """(label, context) for a chat question about a milestone, or one feature of it: the write-up,
    the key commits' full messages (PR descriptions) and code diffs, and the files it created with
    their symbols, so the agent can explain how the feature was designed."""
    ai = m.get("ai") or {}
    feats = ai.get("features") or []
    f = feats[feature] if feature is not None and 0 <= feature < len(feats) else None
    title = (f or ai).get("title") or f"the week of {dt.date.fromtimestamp(m['week_start'])}"
    keys = (f or ai).get("key_commits") or [c["short"] for c in sorted(m["commits"], key=lambda c: -c["lines"])[:3]]
    by = {c["short"]: c for c in m["commits"]}
    lines = [f"The user is asking about a milestone in this codebase's history: “{title}” "
             f"(week of {dt.date.fromtimestamp(m['week_start'])}, {m['summary']}). They want to understand how "
             "this feature got in and how it was designed: the problem it solves, the design choices visible in "
             "the code and commit messages, the main classes and functions, and how it connects to the rest of "
             "the architecture. Read the files below for detail; cite commits and files."]
    if f:
        lines.append(f"Feature: {f['title']}: {f['summary']}")
    if ai:
        lines.append(f"Milestone summary: {ai.get('summary', '')}\nWhy it matters: {ai.get('why', '')}")
        if not f and len(feats) > 1:
            lines.append("Big updates that week:\n" + "\n".join(f"- {x['title']}: {x['summary']}" for x in feats))
    parts = [names.get(p, p) for p in m["parts"]["added"] + m["parts"]["changed"]]
    if parts:
        lines.append("Diagram parts it touched: " + ", ".join(parts))
    lines.append("Files it created:\n" + ("\n".join(f"- {p} ({n:,} lines){_symbols(index, p)}"
                                                    for p, n in m["files"]["created"][:20]) or "(none)"))
    lines.append("Files it changed most:\n" + ("\n".join(f"- {p} ({n:,} lines changed){_symbols(index, p)}"
                                                         for p, n in m["files"]["changed"][:12]) or "(none)"))
    budget = ASK_TOTAL_CHARS
    for short in keys:
        c = by.get(short)
        msg = commit_message(repo, short, 3000)
        _, diff, _ = git(repo, "show", "--format=", "--stat", "-p", "-U2", short, timeout=60)
        diff = diff[:min(ASK_DIFF_CHARS, max(budget, 0))]
        budget -= len(diff)
        head = f"### Key commit {short}" + (f" ({dt.date.fromtimestamp(c['at'])}, {c['author']})" if c else "")
        lines.append(f"{head}\nMessage:\n{msg}\nDiff (truncated):\n```diff\n{diff}\n```" if diff else f"{head}\nMessage:\n{msg}")
    others = [c for c in sorted(m["commits"], key=lambda c: -c["lines"]) if c["short"] not in keys][:30]
    if others:
        lines.append("Other commits that week:\n" + "\n".join(f"- {c['short']} {c['subject']}" for c in others))
    label = f"the milestone “{title}”"
    return label, "\n\n".join(lines)
