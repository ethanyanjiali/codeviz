# Plan: a timeline of how the codebase evolved (phase 1 + AI write-ups built: D-054, D-054b)

Goal: starting from the revision Codeviz first saw, show how the codebase evolved, with one
milestone per major update in the code's own history (a big feature, a rework, a removal), so the
user can see how the big features got in. Milestones come from the commits, not from when the user
happened to pull: one pull that brings in 300 commits can produce several milestones, and ten small
pulls can add up to one.

## What the user sees
- **Timeline** (top bar) opens a strip along the bottom of the diagram, from the **baseline** on the
  left ("first seen Dec 9 · 343d4262") to **now** on the right (HEAD). It's scaled by commit date,
  with a faint tick per commit and a marker per milestone.
- Each milestone: a title ("Disaggregated prefill/decode"), its dates ("landed Dec 10 – Dec 14 in 4
  PRs"), what it added or changed and why it matters, the parts of the diagram it touched, and its
  commits (subject, author, date, PR number).
- Selecting a milestone tints the current diagram: parts it **added** in green, parts it **changed**
  in amber, and parts it **removed** shown faded outside the diagram. Dragging along the strip shows
  the codebase as of that point: parts that didn't exist yet are dimmed.
- **Ask about this** opens the chat with the milestone's commits and diff summary as context (the
  same mechanism as walkthrough steps, D-040d, plus the D-053 history block).
- Optional: **Draw the diagram as of here** maps that revision in a temporary worktree (never the
  user's checkout) and shows it next to today's.

## The baseline (where the timeline starts)
- Codebases added from a git URL: the commit of the first shallow clone. git records it in
  `.git/shallow`, so existing codebases already have it.
- Local folders (full history): the revision of the first index. Recorded from now on as
  `meta.first_revision`; for existing codebases, the oldest revision among the index and the saved
  diagram versions (D-036).
- Needs every commit between the baseline and HEAD. Pulls keep history since D-053. Codebases
  updated by older versions with `pull --depth 1` lost theirs; repair with
  `git fetch --shallow-since=<baseline date>`, which downloads only that span (shown with its size first).

## Finding milestones in the commits
1. **Collect (exact, no AI):** first-parent commits baseline..HEAD on the branch, so a merged PR is
   one unit. For each: subject, PR number, author, date, `--numstat`, and files added or deleted.
2. **Map to parts:** changed files → diagram parts through the parts' packages (as coverage does),
   giving churn per commit per part. Files that didn't exist at the baseline mark new code, and
   whole new folders or packages mark new areas.
3. **Score candidates:** high churn relative to the part, new folders or packages, new entry points
   or interfaces, many files added, deletions of whole areas, subjects like "Add support for…",
   "[Feature]", "RFC", "Refactor", and release tags.
4. **Group into arcs, then weeks:** commits that build the same thing (same new folder, same part, overlapping
   files, a PR series, close in time) become one milestone candidate. Small unrelated commits fold
   into "and N smaller changes" between milestones. Arcs finishing in the same calendar week
   merge into that week's single milestone.
5. **Name them (one AI call per batch):** given the candidates with their measured churn, commit
   subjects, PR numbers and the parts' descriptions, choose the milestones and write a title, a
   summary and why it matters for each, citing commits and part ids. Validated: every cited commit
   and part must exist; uncited candidates stay as "smaller changes".
6. **Incremental:** after each pull or re-index, only the new commits are processed. A new batch
   may extend the latest milestone if the same arc continues, or add new ones. Earlier milestones
   don't change unless the user asks to rebuild the timeline.

Cost: steps 1-4 are git plus arithmetic (seconds, even for hundreds of commits); step 5 is one call
per batch of new commits, not per commit or per pull.

## Data
`repos/<id>/timeline.json`: `{baseline: {rev, at}, processed_to: rev, milestones: [{id, title,
summary, why, start, end, commits: [...], parts: {added, changed, removed}, churn, model}],
smaller: [{between: [id, id], commits: n}]}`.

## Also exposed
- Knowledge API / MCP: `codebase_timeline(codebase, since?)`, so other assistants can answer "how
  did feature X get into this codebase".
- Export to Atlas or a file (D-048), each milestone with its `eventDate` (D-051).

## Phases
1. Baseline + commit collection + mapping to parts + arcs (no AI): the strip, commit ticks,
   tinting by churn, a draft milestone per arc named by its biggest PR.
2. AI-named milestones, incremental after each pull, Ask about this, history repair for clones
   that lost theirs.
3. Draw the diagram as of a milestone (worktree), MCP tool, export.

## Decided (2026-12-18)
- **Main branch only**: first-parent history of the default branch; other branches are ignored.
- **At most one milestone per week**: a week's major arcs merge into a single milestone (titled
  by its biggest change, listing the others). A quiet week has none. An arc spanning several weeks
  is placed in the week it finished, and its summary says when it started. So vllm over a month
  gets at most 4 milestones.
