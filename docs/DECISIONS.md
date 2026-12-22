# Decision log

Newest first. Each entry: what was decided, why, and what it implies. Add an entry for
every major change (new module, changed interface/contract, changed product direction,
dependency choice). Never rewrite history; supersede with a new entry instead.

---

## D-055 · 2026-12-22 · ChatGPT (Codex CLI) is the default provider; public docs don't mention Claude

**Decided with the user.** `codex_cli` is first in `PRESETS`, so it is what a new installation picks,
and what `default_provider_cfg()` tries first for MCP / knowledge-API questions that name no provider
(the first preset that can run here still wins, so a Mac with only Claude Code keeps working).
People who already chose a provider keep it (the UI stores the choice per machine).
The Claude Code and Anthropic presets stay in the app; the README and the tutorial site no longer
mention them (the license's own name and terms are the only exception). Screenshots show the ChatGPT
provider and leave out the name of the model that drew a level.

---

## D-054 · 2026-12-18 · Timeline phase 1: weekly milestones from the main branch, no AI

docs/PLAN-timeline.md, decided with the user: start where Codeviz first saw the code, milestones
from the code's own history (not from pulls), main branch only, at most one milestone per week.
- `codeviz/timeline.py` `build()`: baseline = shallow-clone boundary, else `meta.first_revision`
  (now recorded by `Store.save_repo` and kept across re-indexes), else the oldest recorded revision
  in this branch's history. Commits = `git log --first-parent --diff-merges=first-parent --numstat
  --summary base..HEAD` (a merged PR is one unit; cap 5000).
- Changed files map to top-level parts through their packages. Arcs: a **new area** (folder ≤2 deep
  absent at the baseline; spans weeks, ends after a 14-day pause), **existing-part work per week**
  (a part touched daily would otherwise be one endless arc), or **one very large commit** (≥2000
  lines over >2 keys). Major = new area ≥200 lines, part ≥max(400 lines, 3% of the part), any large
  commit. Major arcs go to the ISO week they finished; one milestone per week, titled by the
  biggest commit of its biggest arc ("began <date>" when it started earlier). Parts are `added`
  when ≥50% of their current lines are in files the milestone created, else `changed`;
  `parts_appear` = when ≥50% of a part's lines first existed (null = at the baseline).
- `GET /api/repos/{rid}/timeline`, cached in `repos/<id>/timeline.json` keyed by HEAD, index, top
  diagram and first revision. ~1 s for Codeviz's own 27 commits.
- UI: top-bar Timeline button → strip under the diagram (commit ticks by size, milestone markers,
  scrub to dim parts not there yet), milestone card (arcs, parts, the 40 largest commits),
  green/amber tint on the top level, **Ask about this** pre-fills the chat with the commit ids
  (which D-053 expands into exact history). The diagram fits above the strip.
- **AI write-ups (D-054b, shipped with phase 1 at the user's request: "the whole point of Codeviz is
  to use AI to help understand the code").** `write_milestones()` sends each milestone's measurements
  (major changes, parts touched, commit subjects largest first, files created/changed with their
  doc line, classes and functions from the index) with the top-level diagram to `structured()` →
  `MilestoneNotes` {title (release-note headline), summary, why, parts, key_commits}; batches of 6;
  cited parts/commits are validated (commit ids by prefix). Stored in `timeline-notes.json` keyed by
  `milestone_sig` (week + commit list), so a write-up is reused until its commits change.
  `POST /timeline/write {provider, force}` is a job; the UI starts it automatically for milestones
  without a write-up and shows progress; **Rewrite** forces all. Real run on Codeviz's own history
  with Claude Code (Opus 5.5): one call, ~5 s, a correct feature-level summary citing real modules.
- **D-054c (user feedback on 0.10.11):** no raw commits in the card: until the write-up exists it
  shows only progress; afterwards the summary, why, parts and **Key PRs** (the model's key commits,
  linked to GitHub PRs via `pr_url` from origin). **Several big updates in one week** stay one
  milestone (≤1/week), but the write-up now has `features` (one per distinct big update, biggest
  first, each with its own key commits and its own Ask); `NOTES_VERSION` 2 rewrites older notes.
  The write-up prompt also carries the full messages of the 6 largest commits (squash merges carry
  the PR description). **Ask about this** attaches `about: {kind: "milestone", id, feature}`; the
  server adds `milestone_context()`: the write-up, the key commits' full messages and diffs (5k
  chars each, 24k total), files created/changed with symbols, other commits, and a brief to explain
  how it was designed. Real run (Claude Code, Opus 5.5, Codeviz's own history): 41 s, explained the
  knowledge API's motivation from the design log and walked its code layer by layer. The strip
  leaves room for the chat and walkthrough panels; the milestone dots no longer touch the card.
- Not yet: repairing history lost to old `--depth 1` pulls (`history_gap` is reported), diagram as
  of a milestone, MCP/export.

---

## D-053 · 2026-12-18 · Chat knows the git history; pull from inside the app

Asked "what changed since 343d4262", the chat agent (Shell off, the default) had only file tools: it
reconstructed the range from `.git/logs/HEAD` and file modification order. And updating a codebase
meant leaving the app to `git pull`, then coming back to re-index and regenerate.
- `codeviz/githistory.py` `history_text()`: Codeviz runs git itself and adds a "Code history" block
  to every chat's context (part and whole-codebase): HEAD and branch, commits + `--shortstat` +
  `--dirstat` since the revision the diagram was drawn from and since the last index, since any
  commit id the user mentions (or "not found; may predate the shallow clone"), and the 15 most
  recent commits. Capped at 14k chars; ~0.1 s on vllm. Works for every provider without a shell.
- `pull()`: fetch, then `merge --ff-only @{u}`. Never merges, rebases or overwrites local changes;
  detached HEAD, no upstream, divergence and conflicting local edits are UserErrors saying what to
  do in Terminal. `POST /refresh {pull}`: `true` pulls any git checkout with an upstream (local
  folders and dev boxes too); omitted keeps the old default (pull only URL clones on this Mac).
  `GET /freshness` reports `can_pull`, `branch`, `upstream`.
- UI: **Pull** in the diagram's info pill → confirm → pull + re-index → "Pulled N commits; regenerate
  <level> now?".
- URL clones are still cloned `--depth 1`, but updates no longer pull `--depth 1`: that cut the
  history between the old and new commit, which the chat history (and a future timeline) needs.
See docs/PLAN-timeline.md for the proposed timeline of major changes.

---

## D-052b · 2026-12-14 · Big indexes are parsed once; panning doesn't repaint what it needn't

Switching codebases was slow the first time and panning could stutter; Recent conversations and
Settings → Codebases could sit empty or on "Loading…". Measured on real data (vllm/sglang indexes
are 24/20 MB of JSON):
- `Store.index()` parsed the whole file on every call (0.1-0.2 s; several calls per codebase
  switch, contending with each other). It now keeps the last 3 parsed indexes, keyed by the file's
  mtime/size/inode, so a re-index is seen at once. **Callers must treat the index as read-only.**
- GET level recomputed coverage against the index every time (0.1-0.17 s); memoized by index key,
  scope packages and part packages.
- `/api/comparisons` (and comparison names) parsed every member's index for its name; names come
  from `meta.json` now. That parse was why Recent conversations stayed on "Loading…".
- Settings → Codebases draws at once; each codebase's top-level part ids (only for the agent
  instructions) fill in afterwards. The Recent conversations menu shows an error instead of
  staying on "Loading…" if building it fails.
- Panning: the camera is applied once per animation frame; the edge dash animation runs only on
  edges that are visible (highlighted / entry), not on every hidden edge; hidden edge labels carry
  no backdrop blur; and while the diagram moves, panels swap their backdrop blur for the solid
  glass colour (`html.panning`), restored 120 ms after it stops. Headless Chrome, synthetic drag on
  vllm: median frame 33 ms → 17 ms.
Result: first open of vllm ≈ 0.3 s of backend time (from ≈ 1.5 s), later opens ≈ 0.01 s.

---

## D-052 · 2026-12-14 · A codebase with no readable code says so; the error screen never traps the window

llm-d/llm-d (mostly Helm/YAML and docs; its Python is all in `scripts/`, tests, `.github` and
hyphenated folders) indexes to zero modules, and mapping it failed with `list index out of range`
(`code_areas` took `areas[0]` of an empty list). In the desktop app the full-window busy/error
overlay was also an Electron drag region, so every click outside the top bar and Retry became a
window drag; Retry repeated the same failure and launch reopened the same codebase, leaving no way out.
- `code_areas` returns `[]` for an empty scope; `generate_level` raises
  `UserError("No source code to map in <name>")` with a hint (what is skipped; add the repos where
  the code lives) before any model call.
- Only the top bar is a drag region (`html.electron .topbar`), never `.busy`.
- An error with `error_info` (a UserError) shows its title and hint and no Retry. At the top level
  it offers **Remove this codebase**; `removeRepo()` (shared with Settings → Codebases) also hides the
  error screen and clears the remembered `codeviz.repo`, so launch doesn't reopen it.

---

## D-051 · 2026-12-10 · Exports carry when things happened (for Atlas's timeline)

Atlas files items on its timeline by `eventDate` and never substitutes the capture/receive time,
so an export without dates would have to be estimated by a model. Now:
- Questions and answers store `at` (epoch seconds) from 0.10.7 on; older messages have none.
- Exports carry ISO 8601 times with the UTC offset (`export.iso`): conversation = first question →
  last answer (older chats: last update only, start unknown), walkthrough = traced, diagram = drawn
  (level `created_at`), plus the export time. They're in the Markdown header and in `meta`
  (`created_at`, `updated_at`, `exported_at`).
- `atlas.dates(meta)` adds `eventDate {value, basis: "event", evidence}`, `documentMetadata
  {createdAt, modifiedAt}` and `exportedAt` to the intake item; the Atlas proposal asks Atlas to
  keep a source-supplied `eventDate` (not estimated, protected from enrichment).
- The duplicate key ignores the "Exported from Codeviz" line (now to the second), so re-sending
  unchanged content still matches.

## D-049b · 2026-12-10 · Chat answers never scroll sideways; UI files are revalidated

**Bug (0.10.6):** after widening/narrowing the comparison chat, a horizontal scrollbar appeared and
the answer text was cut off on the left. Messages are flex items in a column; flex items default to
`min-width: auto` (their min-content width), so one long code line, unbreakable path or table made
the whole message — and the list — wider than the panel, even though code blocks scroll themselves.
Not comparison-specific; resizing made it visible.

**Fix:** `.msg { min-width: 0 }`, `.msgs { overflow-x: hidden }`, long words/paths wrap
(`overflow-wrap: anywhere` in prose and inline code; table cells only break when they must,
headers don't), code blocks keep `white-space: pre` and scroll inside, tables scroll inside.
Checked at 380/440/560/700px: list scrollWidth == clientWidth.

**Also:** the UI's files (`/`, `/static/*`) are now sent with `Cache-Control: no-cache`, so the web
view revalidates them on each load instead of reusing an old stylesheet after an update (seen while
testing this fix: the browser kept the previous `style.css`).

## D-050 · 2026-12-10 · Answers say which tools actually ran; warn when MCP has nothing to use

**Problem:** under each answer, "used web · mcp" listed the capabilities that were *switched on*,
not what ran. A user with MCP on saw "mcp" although no MCP server was available, and asked why the
chat couldn't read Google Docs or internal docs. Checked on their Mac: Claude Code's only MCP
entry is a claude.ai connector, and connectors don't load in headless `claude -p` runs at all
(also without Codeviz's flags); WebFetch has no logins, so private docs are out of reach.

**Decision:**
- `codeviz/llm/usage.py` classifies the `[n] tool(...)` progress lines every provider emits (web,
  MCP per server, shell; Codeviz's own dev-box reader excluded); chat answers (codebase/component
  and comparison) store `tools_used` = {web, mcp: {server: n}, shell}. The label says "used the web
  (2×) · gdrive via MCP"; nothing when only the code was read. Older answers say "… were on".
  Codex web searches are now reported as progress (`web_search` items).
- `parse_claude_mcp_list` marks `claude.ai …` connectors `usable: false`; `/api/mcp-servers`
  returns `usable` (count within the connection's allow list). Both chats show a dismissible note
  above the input when MCP is on and `usable == 0`, with how to add servers (Claude Code: `claude
  mcp add --scope user …`; Codex: `~/.codex/config.toml`).

## D-049 · 2026-12-10 · Chat panels: reading while answers stream, growing input, resizable width

- **Scrolling:** progress lines no longer force the conversation to the bottom. `waitJob(..., scrollBox)`
  wraps progress updates in `keepBottom(box, update)`: it follows new lines only if the reader was
  already at the bottom. Both chats (component/codebase and comparison).
- **Input:** both chat inputs grow with the text up to 40% of their panel (at least 120px), then
  scroll; they reset after sending.
- **Width:** the component/codebase panel and the comparison panel share one width (`--panel-w`),
  dragged from a handle on their left edge, clamped to 360px … 50% of the window, saved per browser,
  double-click to reset (440px). The diagram's fit area follows it.

## D-048 · 2026-12-10 · Export conversations, walkthroughs and diagrams — to Atlas or a file

**Want:** send a conversation (codebase, component, past, comparison), a walkthrough, or the
current diagram (PNG/SVG) to Atlas, the user's knowledge app, for project and planning work.

**Decision:**
- **Documents** (`codeviz/export.py`, pure): Markdown with a provenance header (codebases @
  revision, date, models, "Open in Codeviz" `codeviz://` link) and the Q&A. Citations become links
  to the exact lines on GitHub/GitLab/Bitbucket when the codebase's source and revision are known;
  symbols (`Scheduler.run`) and fenced code stay as they are. Built by `POST /api/export` on the
  machine that holds the conversation (so dev-box chats export too).
- **Diagrams** (`web/diagram-export.js`, pure `diagramSvg(model)` + browser `svgToPng`): a
  standalone light-theme SVG rebuilt from the laid-out level (cards, icons, edges, all edge labels,
  title + revision), not a DOM screenshot; PNG at 2×. Tests: `web/test/` (run by desktop `npm test`).
- **Destinations:** one Export menu: *Send to Atlas* (graph picker, remembers the last one) and
  *Save file*. Atlas is reached only by this Mac's backend (`codeviz/atlas.py`, `/api/atlas/status`,
  `/api/atlas/send`); a dev-box backend refuses (404).
- **Atlas side:** Atlas had no way for another app to hand it content (its upload API is bound to
  its own window; its Inbox takes links only). Codeviz implements a proposed *local app intake*
  contract (docs/integrations/EXPORT.md): discovery file + token, `GET /v1/health` (graphs),
  `POST /v1/items` → a draft in that graph's Inbox for Keep/Discard. Items carry an idempotency key
  (content + kind + source link) so a double send doesn't duplicate. Until Atlas ships it, *Send to
  Atlas* explains why and *Save file* works (drop the file into Atlas).

## D-047 · 2026-12-10 · The conversation history menu lists every comparison conversation

Before, the history (Recent conversations) menu showed a comparison's chat only when the comparison
included the open codebase, and nothing at all with no codebase open. Now it has two sections: the
open codebase's conversations, and **Comparisons**: every comparison with a conversation on every
connected machine, the ones that include the open codebase first (marked), then newest first.
"Includes the open codebase" matches machine + repo id (a member with backend "local" lives on the
comparison's own machine). `GET /api/comparisons` now names dev-box members by their saved name.

## D-046 · 2026-12-10 · Job polling stays on the job's machine; comparison chat recovers saved replies

**Bug (0.10.3):** comparison chat showed "The backend restarted, so this job stopped" although the
answer was saved. `waitJob` polled `api()` without a backend, so each poll went to `state.backend`
(the machine of whichever codebase is open). Opening the dev-box codebase while an answer was being
generated (e.g. by clicking one of its citations) sent the polls to the box, which answered 404,
and a 404 was read as a backend restart. The job kept running on the Mac and saved its reply.

**Decision:**
- `waitJob` fixes its backend when it starts (`backend ?? state.backend`), for every caller.
- Comparison chat sends a client `turn` id; the backend stores it on the user and assistant
  messages (optional; older clients and saved chats have none). If a job's status is lost, the
  chat reloads the saved conversation and shows the reply carrying that turn id; an earlier answer
  to the same question can't match. If it isn't there, it says the progress was lost and offers
  *Ask again* for the pending question, keeping the history.
- **Tested:** `tests/test_remote_code.py` (turn ids stored per message) and the three regression
  cases from the report in a browser (saved-then-404 → no extra model call; 404 before saving →
  retry offered; identical earlier questions → current turn matched).

## D-045 · 2026-12-10 · In-app updates never remove the live app before the new one is in place

**Problem:** an in-app update quit Codeviz and never relaunched it; the Dock icon turned generic. The
0.10.x install script did `mv APP APP.old && ditto NEW APP`, and on failure `rm -rf APP; mv APP.old APP`.
When the first `mv` itself fails (macOS App Management can refuse to move an app bundle, e.g. when an
ad-hoc-signed 0.10.0 replaces itself), the "rollback" deleted the live app and had nothing to restore.

**Decision:** the script (`desktop/updater.js` `installScript`) now:
1. copies the new app next to the old one (`Codeviz.app.new`) and verifies its signature (`codesign --verify`);
2. swaps with two renames, restoring the old one only if *it* was moved;
3. never deletes the live app; removes the old copy only after a successful swap (or on the next start);
4. relaunches whichever copy is intact, and writes `update-status.json` so the next start reports a
   failure ("couldn't be installed … download it") instead of failing silently.
Before installing, `selfUpdateBlocker` probes whether macOS lets the app write inside its own bundle;
if not, Settings → Updates downloads the zip instead and explains App Management.

**Tested:** `desktop/test/updater.test.js` runs the real script against throwaway bundles: success,
a bundle macOS won't let move (`chflags uchg`) → old app untouched and relaunched, and an unsigned
download → refused before touching anything.

**Caveat:** an update is installed by the *running* version's script, so this protects updates
from 0.10.3 on. 0.10.2 → 0.10.3 still uses the old script; both are signed by the same team, so App
Management allows it, but if it fails, download from GitHub.

## D-044 · 2026-12-10 · Source access for comparison chat: shown up front, granted per comparison, reported honestly

**Problem (0.10.2):** a comparison with an unshared dev-box connection opened without saying its
source was unavailable; the agent searched the Mac's filesystem, then fell back to the matrix. The
reply tags said "read on its dev box" whenever access was *configured*, even if nothing was read.

**Decision:**
- **Before chatting**, `POST /api/comparisons/<id>/access` reports each codebase's status with one
  remedy: `needs_grant` → *Allow comparison chat*, `offline` → *Connect*, `stale` (the saved
  connection id no longer exists: removed and re-added) → *Re-link connection*
  (`POST /api/comparisons/<id>/relink`), `provider` → *Switch provider*, `no_desktop`. The chat
  panel shows this above the conversation, not only in a tooltip or a model reply.
- **Per-comparison grants** (`desktop/grants.js`): *Allow comparison chat* asks for consent (source
  excerpts go to the selected provider) and stores `{scope: comparison id, machine, repo, ops}` in
  `source-grants.json` (0600). The gateway forwards to an unshared connection only `/tool` calls with
  a read-only tool, for that machine + repo, carrying `X-Codeviz-Grant: <comparison id>`. The
  connection-wide "Let tools on this Mac query this box" stays separate. Revocable from the panel.
  Only the app's own page (IPC) can add or revoke grants; the backend just reads them via
  `GET /v1/access?scope=`.
- **Same conversation:** access is resolved per turn, so after allowing, *Ask again* resends the last
  question; no new comparison or reset.
- **What actually ran:** each reply's tags come from the reads themselves (`remote_code.turn_access`):
  `read` (source excerpts came back), `unused`, `failed: …`, `blocked: …`. API providers' tool calls
  are counted in-process; CLI agents' scoped MCP server appends to a per-turn usage file and logs
  `started` on initialize, so "the MCP server didn't load" is told apart from "not used". Old
  0.10.2 messages (`remote`) show as "Source available".
- The prompt tells the agent that dev-box codebases are not on this Mac (no local filesystem searches).
- Older desktop apps without `/v1/access` fall back to `/v1/health` (shared connections only).

## D-043 · 2026-12-10 · Comparison chat reads dev-box code through the connection
**Why:** in a comparison that includes a codebase on a dev box, the chat only had that box's summary
and the matrix. Questions about behaviour the matrix doesn't cover ("how does each one retry?") got
answers built from summaries and docs. The user wants detail on demand: the agent should investigate
the real code on every side.
**What:**
- **Matrix generation is unchanged:** still built from snapshots (D-035).
- **Chat reads code on the box:** for each dev-box codebase, `remote_code.resolve` checks the desktop
  app's agent gateway (D-038). If that box is connected **and** shared with tools, the chat gets the
  same four read-only tools as for local code (`list_dir`, `read_file`, `search`, `find_symbol`), run
  on the box via a new `POST /api/kb/v1/codebases/<id>/tool` endpoint (never the shell tool, paths
  confined). The gateway allowlist gains `/tool`.
- **How each provider gets the tools:**
  - API providers: through the normal tool specs (`MultiRepoTools(remote=...)`).
  - Claude Code and Codex: a scoped stdio MCP server, `codeviz mcp` with
    `CODEVIZ_MCP_SCOPE={key: "<machine>/<repo>"}`. It offers only those tools, only for those
    codebases, only through the gateway (no headless fallback). Claude Code gets
    `--mcp-config` plus the `mcp__codeviz_remote` allow rule. Codex gets `-c mcp_servers.codeviz_remote.*`
    plus `default_tools_approval_mode="approve"`, because headless exec can't answer approval prompts.
  - Antigravity, Grok and plugins: `Provider.remote_code = None`, so their box codebases stay unread
    and the answer says so.
- **Prompt:** use the matrix to decide where to look, then search and read every readable codebase;
  cite `<key>:path:line`. Name any unreadable codebase and why, and put the claims that rest on the
  matrix or summary alone under "Not verified in source".
- **UI:** each answer stores `access` ({key: local | remote | "unavailable: why"}). The chat shows
  "<key>: read on its dev box" or "<key>: not read in source" (the reason is in the tooltip).
- **Older box backend without `/tool`:** falls back to the `/file`, `/search` (literal) and `/symbols`
  endpoints.
- **Backend env:** the desktop app passes `CODEVIZ_DISCOVERY` so the backend finds the gateway. Tests
  pin it to a temp path, so they never touch the real gateway.

**Verified:** with the real Claude Code and Codex CLIs, two real backends (Mac and "box") and a
stand-in gateway. Box online: both agents searched and read the box codebase and cited
`ext:ext_accel/retry.py:2` for behaviour absent from the matrix. Box offline: the answer named the
box, said why, and listed the ext claims as not verified.

## D-042 · 2026-12-10 · Developer ID signing and notarization for releases
**Why:** unsigned (ad-hoc) builds make macOS ask for approval in Privacy & Security on every new Mac and after
in-app updates, and some managed Macs refuse them outright.
**What:** `desktop/scripts/release.js` looks in the keychain at build time:
- **"Developer ID Application" certificate found:** sign with hardened runtime and
  `build/entitlements.mac.plist` (JIT and unsigned executable memory for V8; library validation off for the
  bundled frameworks). The bundled `uv` is signed the same way.
- **A `notarytool` keychain profile found** (`CODEVIZ_NOTARY_PROFILE`, default `codeviz`): notarize with
  Apple, staple the ticket, then check with `stapler validate` and `spctl --assess` before zipping.
- **Certificate but no profile:** the release stops (set `CODEVIZ_ALLOW_UNNOTARIZED=1` for a signed-only
  local test build).
- **No certificate:** ad-hoc build as before.

The certificate name and team are never written into the repo. `npm run build` (local installs) stays ad-hoc.
**Gotcha:** don't set `APPLE_KEYCHAIN` — with an explicit keychain path notarytool can't find the profile.
**Gotcha fixed:** Python wrote `__pycache__` into `Contents/Resources/backend`, which invalidates the bundle
signature. Bundled runs now set `PYTHONPYCACHEPREFIX=<data>/pycache` (backend and `codeviz mcp`), next to
`UV_PROJECT_ENVIRONMENT=<data>/venv`. **Rule: a packaged app must never write inside its own bundle.**

## D-041 · 2026-12-09 · Codex: `--search` goes before `exec`
**Decision:** the Codex provider passes `--search` as a top-level option (`codex --search exec …`).
**Why:** Codex CLI 0.172 rejects `codex exec --search` ("unexpected argument '--search'"), so every
Codex chat with Web on failed. Older CLIs accept the top-level placement too. A test pins the order;
a real Codex chat with Web on was verified.

## D-040 · 2026-12-09 · Walkthroughs: journeys, feature tours and change plans on the diagram
**Decision:** a **Walkthroughs** button (top bar) asks for or suggests a walkthrough of the current
diagram level, and plays it on that diagram.
- **Kinds:**
  - **journey:** what happens to an input from start to output, optionally under conditions such
    as "a low-latency setup";
  - **feature tour:** how something is integrated: what switches it on, the path with it on (steps
    marked added/changed versus the default path) and its hook points;
  - **change plan:** where a planned change would touch the code: ordered touch points, existing
    examples to follow, risks.
  Auto lets the AI choose.
- **Playback:** involved components get numbered badges and everything else dims. The active
  component glows (the view pans to keep it visible) and a pulse follows the hop along the existing
  arrow, or a temporary curve where there is none. A step bar below shows the step (component,
  action, hand-off, code links, note) with ◀ ▶ play and arrow keys, forks (pick a branch: the path
  reroutes and rejoins), Details (the call trail, each hop with a code link), **Dive into step** and
  **Ask**. The diagram is fitted above the bar.
- **Dive into step:** generates a sub-walkthrough on that component's own diagram (mapping the level
  first if needed), with the parent step's entry and hand-off as context. The bar shows "‹ parent ·
  step N"; Esc or that button returns to the parent at the same step.
- **Generation in two passes:** the chat agent traces the real code with read-only repo tools, then a
  structured call lays it out (`Walkthrough`: kind, title, trigger, outcome, conditions, steps with
  part/kind/action/detail/handoff/code/trail/note/diff, branches, risks). `postprocess` keeps only
  the level's component ids and verified code locators, and remaps branch anchors.
- **Storage:** `walkthroughs/<id>.json` (id = slug + hash of level, question, parent), cached, with
  Regenerate keeping history. Suggestions are cached per level version.
- **Exposed to other assistants:** `POST /api/kb/v1/codebases/{rid}/walkthrough` (text, not saved),
  `GET …/walkthroughs`, the MCP tool `trace_walkthrough` and gateway paths.

**Why:** the user wants to learn a codebase the way the "what happens when you type a URL" interview
question works: an input's whole journey, its branches and the components along the way. They also
want feature-integration and change-planning questions ("how is P/D disaggregation integrated?", "what
would I touch for a MoE optimization on an ASIC?") without adding a separate cluttered view.
**Verified live:** a journey of an SGLang chat completion came out as 12 steps across 5 components with
4 forks (stream=false, speculative decoding, client disconnect, router), 19 verified code locations,
in 145 s. Playback, forks, Details and fitting the diagram above the bar were checked in a browser.
Dive into step is covered by tests; it hasn't been run with a real model yet.
**Revised (D-040b, after first use):**
- No kind picker: the AI decides journey, feature tour or change plan from the request.
- Steps that happen **outside** the codebase (an engine it plugs into, a model, a client) are kept
  as `outside` and drawn as dashed "outside this codebase" cards above the diagram. The fit makes
  room for them.
- Suggestions get **Other ideas**, which regenerates them while excluding titles already shown.
- Fixed: starting a *suggested* walkthrough never handed the finished result to the player, so the
  bar stayed on "Laying it out…" although the walkthrough was saved.
- The busy bar shows elapsed time and offers **Run in background**, with a "ready · Show" notice
  when it finishes.
- The layout pass runs at low reasoning effort with a 10k outline instead of 30k.
- Verified live: "how does MFlashKV integrate with SGLang and Kimi" became a feature tour in 68 s
  (layout 24 s). It has outside steps for SGLang and the Kimi model and the right hardware
  conditions, and is honest that the engine-side steps are inferred because the repo has no SGLang
  code.

**Revised again (D-040c, after first use):**
- The walkthrough is a **full-height panel on the right** (like the component panel); the diagram on
  the left is centered on the active component.
- The panel pins the title, Starts/Ends, a collapsible **"Assumes…"** (conditions are short tags now,
  not pill-styled sentences) and ◀ Step N of M ▶. All steps are a clickable timeline; the current
  step is expanded with detail, hand-off, code, note, call trail, forks, Dive and Ask.
- No play button (a fixed cadence doesn't fit learning); ◀ ▶ and the arrow keys.
- **Ask about this step** parks the walkthrough, opens the component's chat with an "About step N"
  chip, and the server attaches the step's full context (`ChatIn.about = {wid, step}` →
  `walk_step_context`: detail, hand-off, code with paths, call trail, neighbours, assumptions). It is
  saved with the message, so follow-ups keep it. A "Back to the walkthrough · step N" pill returns.
  Clicking a component during a walkthrough parks it the same way.
- **Zooming out of a dived step:** "‹ Back to … · step N" at the top of the panel, Esc, or the
  diagram's breadcrumb all return to the parent walkthrough at the same step. **Exit walkthrough**
  is a separate, labelled button.
- **(D-040d) The walkthrough panel is on the LEFT**, so the component panel and chat stay open on the
  right next to it. Ask about this step opens the chat there without hiding the walkthrough; closing
  the chat leaves it. Clicking a component opens its panel the same way. While a walkthrough is open
  it controls the dimming, and opening or closing the right panel re-centers the active component.
  Esc closes the right panel first, then backs out of the walkthrough.
- **Dive feedback and speed:** phases ("Mapping X's diagram first (1/2)…", "Tracing…", "Laying
  it out…") with the timer; the inner trace starts from the parent step's call trail.

## D-039 · 2026-12-09 · Repair incomplete inherited GIT_CONFIG_* settings
**Decision:** at start-up, the desktop app (`repairGitConfigEnv`) and the backend
(`repair_git_config_env`, also applied to every clone's environment) give each `GIT_CONFIG_KEY_<n>`
without a `GIT_CONFIG_VALUE_<n>` an empty value. The count stops at the first missing key.
**Why:** cloning any repository failed with "missing config value GIT_CONFIG_VALUE_0". Codeviz had
been started from an environment where another app sets git options through `GIT_CONFIG_COUNT` /
`KEY_n` / `VALUE_n`, some of them empty (clearing a credential helper). The empty values were lost
when Codeviz was launched, and git refuses to run with a key but no value. Restoring the intended
empty value keeps the other app's settings meaningful instead of dropping them.
**Implications:** affects every git call Codeviz or its agents make (clones, revision checks, packing
a codebase for a dev box). Covered by a test that reproduces the original failure with plain git.

## D-038 · 2026-12-09 · Knowledge API, MCP server and agent gateway for other assistants
**Decision:** other assistants can query Codeviz about codebases. The motivating client is the
user's knowledge-management app, whose chat runs on the Codex CLI and helps discuss and plan
projects.
- **Knowledge API** (`codeviz/kb.py` + `/api/kb/v1/...` on every backend, Mac or box):
  - **Instant, from saved data:** `codebases` (catalog with one-line summary), `overview` (README
    gist without badges or HTML, components with what/interfaces/key code/packages, links,
    coverage, diagram provenance) and `component` (one part, its sub-components, where its code
    lives). Each returns JSON plus `markdown` for the model.
  - **`ask`:** a job that runs the existing chat agent read-only over the code (optionally focused
    on a component) and returns an answer with `path:line` citations. **Not saved** (the user's
    choice). Default provider: the first one that works on that machine (`default_provider_cfg`).
  - **Lookups:** `search`, `file` (≤400 numbered lines), `symbols`.
- **`codeviz mcp`** (`codeviz/mcp_server.py`, stdio, standard library only): tools `list_codebases`,
  `codebase_overview`, `component_detail`, `ask_codebase` (waits up to 240 s, then returns a job id
  for `get_answer`), `search_code`, `read_code`, `find_symbol`. It prefers the desktop gateway (Mac
  + shared boxes), falls back to the local backend, and otherwise starts a headless one.
- **Agent gateway** (desktop `main.js`): a loopback HTTP server under `/v1/...`.
  - **Auth:** `Authorization: Bearer` with the token in `<userData>/agent-token` (0600; "New access
    token" in Settings → Integrations).
  - **Scope:** forwards only knowledge-API paths, with GET (POST only for `ask`) and job polling.
  - **Machines:** ids are `<machine>/<repo>`. A box is reachable only while connected **and** its
    connection has `share_with_tools` (new switch, off by default).
  - **Discovery:** the file gains `agent_url` and `agent_token_file`.
- **Settings → Integrations:** gateway status, which machines tools can reach, copy-paste setup for
  Codex (`[mcp_servers.codeviz]`, absolute `uv` path, `tool_timeout_sec = 300`), Claude Code and
  generic MCP JSON, plus "Copy instructions for an agent" for a native tool
  (docs/integrations/NATIVE-TOOL.md).

**Why:** the user wants their knowledge app's LLM to pull codebase knowledge into project and
planning discussions, both summaries and specific implementation questions. MCP needs no changes in
that app (its chat inherits Codex's MCP servers); the gateway enables a native tool the user may add
there.
**Verified:**
- The real Claude Code CLI as an MCP client listed codebases from the Mac and a box, and found a
  symbol on the box.
- An `ask_codebase` on SGLang answered correctly in 17 s, with citations.
- Gateway: no or wrong token → 401, unshared or offline box → 403/503, other paths and methods
  refused, token file 0600.
**Implications:**
- The local backend's API stays unauthenticated on loopback as before; the gateway is the
  authenticated door, and the only one to dev boxes.
- Box answers, as text, leave the box for the asking app, which is why sharing is per connection
  and opt-in.

## D-037 · 2026-12-09 · Re-index when the indexer changes; past conversations; chats follow renamed parts
**Decision:**
- **Indexer version.** Every index records `indexer_version` (`INDEXER_VERSION`, now 2 = D-036).
  Bump it whenever indexing rules change in a way that finds different code; indexes without the
  field count as version 1. `GET /freshness` reports `indexer_outdated`.
  - The pill says "indexed by an older version of Codeviz" with **Re-index**.
  - Codebases under 5,000 files are re-indexed automatically when opened ("Re-read the code: 14 →
    38 files…"). Bigger ones wait for the click, and indexing budgets still apply.
  - **Re-index** is always available, from the History popover and Settings → Codebases.
  - **Regenerate** checks first and offers "Re-index first, then regenerate", so it never silently
    reuses an outdated index.
- **Coverage against the current index.** `GET /level` always recomputes `coverage` against the
  current index and keeps the stored one as `coverage_at_generation`, so after a re-index a diagram
  that leaves out newly found code says so.
- **Past conversations.** "New conversation" moves the current thread into
  `chats/archive/<key>/<id>.json` instead of deleting it.
  - The Chat tab lists past conversations; each opens read-only, with "Continue this conversation"
    (the open one is archived in exchange).
  - Comparison chats are archived the same way (view only).
  - Routes: `DELETE /chat` (archives), `GET /chat/archive?path=[&id=]`, `POST /chat/restore`,
    `GET /api/comparisons/{cid}/chat/archive`.
- **Chats follow renamed parts.** After a regenerate, a conversation whose part id disappeared moves
  to the new part covering at least half of the same code (`moved_from` in its meta). If that part
  already has a conversation, the moved one goes into its archive. Unmatched conversations open
  read-only from Recent conversations.
- **Answers are stamped** with the code revision (`revision`) and the diagram version (`level_at`)
  they were made against; the UI notes "answered at abc123; the code has changed since".

**Why:** on a remote box, a codebase indexed by a pre-D-036 bundle kept its 14-module index (the
new indexer finds 38); Regenerate reused it, and Refresh code only appeared when the VCS revision
moved, so the only way out was deleting the codebase. Also requested: seeing earlier conversations,
and chats that survive regeneration.
**Implications:**
- Indexes, diagrams and chats from older versions load unchanged.
- Old indexes are flagged once, and small ones re-read automatically.
- Chat files gain an `archive/` folder.

## D-036 · 2026-12-09 · Read the whole codebase, say when a diagram doesn't, and regenerate as code evolves
**Decision:**
- **Indexer fixes** (one diagram left out a folder holding about half the code):
  - **Codebase folder that is itself a package:** the package-root search climbed to the folder
    above and picked up sibling packages **outside** the codebase (or crashed on them). Only the
    codebase folder is used now.
  - **Small sibling packages:** the "keep packages with ≥15% of the biggest one" rule silently
    dropped real ones (shared layers, small ops). Every package inside the codebase is kept.
  - **Python files outside any package** (Buck/Bazel-style trees without `__init__.py`, namespace
    packages, loose modules) were never indexed: a tree with no `__init__.py` gave **zero** files.
    They are now indexed, named by their path from the codebase root, and imports written from a
    monorepo's root (`big.mono.team.proj.comm.x`) resolve by matching the longest suffix.
  - SGLang re-indexes unchanged (5,867 files, ~16 s).
- **Coverage guard:**
  - **Prompt:** the level prompt lists the scope's code by area with measured sizes
    (`code_areas`: top-level groups, splitting any area above 40% but never into single files),
    and requires every area with ≥3% of the code to be covered by some part.
  - **Check after generating:** `level_coverage` measures what the parts' packages cover. If an
    area of ≥5% is missing, or under 85% is covered, the model is asked **once** to revise; the
    revision is kept only if it covers more.
  - **Shown to the user:** each level's meta records `coverage` (`{covered, missing}`), and the
    diagram's info pill shows "covers N% of the code" plus "leaves out moe (52%)". Levels made
    before this get their coverage computed when loaded (not saved).
  - Verified live: on a Buck-style test tree, Claude covered 100% on the first draft (`moe` became its
    own part); the existing SGLang top level measures 96%.
- **Code evolves:**
  - **Regenerate (each diagram level):** regenerating keeps the previous version under
    `levels/history/<key>/` (last 10), each with the code revision, model and coverage it was made
    with. **History** opens any of them read-only ("Older version · Back to current"; diving is
    off while viewing one).
  - **Refresh code (per codebase):** `GET /api/repos/{rid}/freshness` compares the indexed revision
    with the VCS's current one (git / Sapling / Mercurial, or a copy's recorded revision). When the
    code has changed, the pill offers **Refresh code** (`POST /api/repos/{rid}/refresh`: pull first
    for codebases cloned from a git URL on this Mac, then re-index). Diagrams made from an older
    revision then say so and highlight Regenerate.
  - Deeper levels keep their diagrams until regenerated, and chats are kept (parts that disappear
    are already marked).

**Why:** the user found a diagram that ignored a folder holding about half the code, and asked for
a way to redo diagrams against newer code while keeping the old ones with their old commit.
**Implications:**
- New routes: `GET /api/repos/{rid}/level?version=`, `GET /api/repos/{rid}/level/versions`,
  `GET /api/repos/{rid}/freshness`, `POST /api/repos/{rid}/refresh`.
- Store: `save_level` archives the previous version; `level_versions`, `get_level_version`.
- Indexes change for repos with stray Python files (more files; re-index to pick them up).
  Existing data loads unchanged.

## D-035 · 2026-12-09 · One window for every machine; managing connections; read-only command groups
**Decision:** the desktop app shows codebases from this Mac and every connected dev box in **one
window**, with one codebase list grouped by machine. Each codebase stays on its own machine.
- **Routing is done by the app, not the page.** The window loads from the fixed origin
  `codeviz-app://app` (a privileged Electron scheme). Main forwards `/b/<connection id>/...` to that
  box's tunnel, adding its token, and everything else to the local backend. The page never sees a
  token, and a token header from the page is dropped. The UI's `api()` prefixes calls with the
  selected codebase's machine. A fixed origin also makes page settings survive restarts: the old
  `127.0.0.1:<random port>` origin silently reset them on every launch.
- **Data and AI stay with the code.** A box codebase is indexed, stored and explained on its box with
  that box's approved providers. The Model / Chat agent settings are **per machine** (stored per
  machine in the page; Settings → Model has a Machine selector), they switch when you pick a
  codebase, and the model pill names the machine.
- **Status is per machine** (`connecting`, `connected`, `reconnecting`, `signed-out`, `offline`). Only
  that machine's codebases show "isn't connected · Connect" or "Sign in again"; requests to it get a
  503 with `error_info.kind = "backend_offline"`, which error cards turn into a Connect button.
- **Add codebase asks where** (This Mac: a folder or Git URL; a box: a folder there). Deep links carry
  the machine: `#repo=<conn id>/<repo id>`, `#compare=<conn id>/<cid>`,
  `codeviz://open?...&backend=<host, name or id>`, `--backend`. Links without one mean this Mac.
- **Cross-machine comparisons** (the user's choice): built **on this Mac** from each box codebase's
  **snapshot** — its top-level diagram (drawn by AI on its own box first if missing) and code
  structure (module paths, imports, class/function names and lines, content hashes), with **no
  file contents, docstrings or READMEs** (`GET /api/repos/{rid}/snapshot`). Codeviz first checks that
  an AI agent is available on this Mac (`provider_available`) and refuses with a clear card if not.
  Chat for such a comparison can read code on this Mac only; box codebases are summary-only, and the
  agent is told so. Same-machine comparisons still run on that machine.
- **Managing connections:** edit every field. Saving changed folders, providers or permissions on a
  connected box restarts its backend immediately, so narrowing takes effect even for open codebases;
  the card shows what the box allows right now. Also: Connect / Disconnect / Sign in again, last
  connect time, Duplicate, Remove (optionally stopping Codeviz on the box and deleting `~/.codeviz`
  there, after confirmation), Export / Import (no secrets), one connection per host (a second is
  refused with a message). "Own window" keeps the D-030 one-window-per-box mode as an option.
- **Read-only command groups**, separate from shell. Some internal-docs or code-search tools are
  CLIs rather than MCP servers. Plugins (protocol 1.2) declare `command_groups: [{id, label,
  commands: [prefixes]}]`. The user approves groups in Settings → Model; on a box the connection
  must also allow them (`--command-group`; none by default). Approved groups reach the plugin as
  `capabilities.command_groups` + `capabilities.commands`; the example plugin turns them into
  `Bash(<prefix>:*)` rules under `dontAsk`. Verified live: an approved `git log …` ran and `ls /`
  was refused.
- **Smaller:** symlinked source paths resolve to the real folder, and refusals name it. The MCP list
  parser (built-in and example) only accepts `name: target - <symbol> Status` lines, ignoring banner
  and warning lines.

**Why:** feedback from using a real dev box. Switching windows between a Mac repo and a box folder,
connections that couldn't be changed after setup, and docs search that is a CLI rather than MCP.
**Implications:**
- New desktop IPC: `backends.list/connect/disconnect/onChange`, `connections.exportAll/importAll`,
  `remove(id, {purge})`.
- New routes: `GET /api/repos/{rid}/snapshot`; `POST /api/comparisons` accepts
  `members` + `order` (cross-machine).
- `Provider.chat` capabilities may carry `command_groups`.
- Backward compatible: saved codebases, connections, comparisons and data folders load unchanged;
  links without a machine mean this Mac; plugins without groups are unaffected.
- One-time effects: page settings start fresh once, because the origin changed; box backends
  restart once when command groups are first set.
- Verified end to end in the real desktop app against a real `sshd`: one list across machines,
  routing, a forged token ignored, per-machine offline banner and reconnect, edit → restart, a
  duplicate host refused, a box deep link, and the own-window option.

## D-034 · 2026-12-09 · Comparing 2-3 codebases (matrix + chat), incl. forks and out-of-tree code
**Decision:** a **Compare** button (top bar) picks 2-3 codebases already in Codeviz; the first is
the **base**. The comparison view is a quiet matrix: rows are roles the codebases have (request
intake, scheduling, KV cache…), columns are the codebases, each cell holds that codebase's
top-level parts (coloured pills that open its diagram) and a short note; each row has a status chip
and a one-line key difference. A right panel shows **Details** (0-3 design choices per row: each
codebase's pick, verified code links, the tradeoff) and **Chat** (one conversation per comparison,
aware of the selected row). Phase 3 ("compare deeper", next diagram level) is deferred: designs
diverge too much below the top level to line up mechanically.
- **Relation, measured not guessed** (`codeviz/compare.py`, no LLM): **fork** when at least 30% of
  modules exist in both (per base part: identical / changed / only-in-one counts by content hash);
  **extension** when one codebase imports the other from at least 5% of its Python modules or
  subclasses at least 3 of its classes (per base part: imported modules/symbols, subclasses) — the
  out-of-tree case; otherwise **independent**, noting any small borrowing (verified on SGLang vs
  vLLM: SGLang imports vLLM from 7 of 4,969 modules, which a fixed "5 imports" threshold first
  mislabelled as an extension). The evidence goes into the prompt and decides row order: fork →
  changed first, extension → extended first, unchanged roles collapsed under "N unchanged · show".
- **Matrix generation:** one structured call over each codebase's saved top-level diagram (+ a
  short outline); a missing top level is generated first; indexes from before this change are
  re-indexed once (they lack `ext_import_paths`, the new full external import paths). Part ids
  are kept only if real; every code locator is verified against the right index (dropped if not);
  the job log says "Verified N of M code references".
- **Chat over all codebases:** CLI agents get every folder (`Provider.chat(..., extra_dirs=)` →
  `--add-dir`), API providers get repo-tagged tools (`MultiRepoTools`, a `codebase` argument).
  Answers tag code as `<key>:path:line` / `<key>:Symbol`; the UI links those (and untagged names
  that exist in exactly one codebase) into that codebase's code browser, tinted with its colour.
  Plugins receive `workdirs` in chat requests (optional to honour).
- **Remote dev boxes:** comparisons run where the code is, so all compared codebases must be on the
  same backend. A dev box often can't reach public Git hosts, so a dev-box window can **copy a
  codebase from this Mac** (compare picker → "Copy a codebase from this Mac…"): tracked files of the
  git checkout (no `.git`, no ignored build output) plus `.codeviz-source.json` (name, origin
  without credentials, revision) are streamed over the existing SSH connection into
  `~/.codeviz/imports/<name>-<id>` (always an approved source folder; replaced atomically on
  re-copy; 1 GB limit). The box records the copy's revision (`vcs: "copy"`). Copies only go Mac →
  box; nothing from the box is stored on the Mac.
- Storage: `comparisons/<cid>.json` + `.chat.json` in the data folder (cid = hash of the ordered
  repo ids); a comparison is marked **stale** (Rebuild) when a codebase's top level was regenerated.
  Comparison chats appear in Recent conversations of every compared codebase.

**Why:** the user wants to compare codebases at a high level — notably an out-of-tree variant
against its open-source base, where the variant only exists on a remote dev box.
**Implications:** new route family `/api/comparisons…`; `Provider.chat` gained `extra_dirs`
(optional; plugins and older Python plugins keep working); the dev-box backend now always has
`~/.codeviz/imports` as a source folder (one-time backend restart after updating: the launch id
includes an "imports-1" marker). Existing data is untouched; comparisons are additive.

## D-033 · 2026-12-09 · MCP server allowlist for the chat agent
**Decision:** the chat agent's MCP switch can be narrowed to named servers.
- **Where it's set:** Settings → Model → Chat agent lists the servers the provider's CLI would load (`POST /api/mcp-servers`: `claude mcp list`, `codex mcp list --json`, or a plugin's `mcp_servers` op), with "All of the CLI's servers" (default, the previous behaviour) or "Only the ones I pick". A remote connection can also carry a server list (`--mcp-server NAME`, Settings → Connections), which narrows the pick or supplies it.
- **How it's enforced:**
  - Claude Code: `--permission-mode dontAsk` plus `--allowedTools <built-ins> mcp__<server>…` instead of `bypassPermissions`. Other servers still start, but their tools are refused. Verified with real servers: the allowed server's tool ran, the other's was denied.
  - Codex: every other configured server is disabled with `-c mcp_servers.<name>.enabled=false`; if the list can't be read, MCP is off entirely.
  - Plugins: protocol `codeviz-provider/1.2` with `"mcp_allowlist": true` receives `capabilities.mcp_servers` and answers `{"op": "mcp_servers"}`.
  - Providers that can't limit servers (Antigravity, Grok, 1.0/1.1 plugins) get **no MCP** whenever a list applies (fail closed).
- **Recorded in chat:** the message's "used" line shows `mcp: docs-search`.

**Why:** feedback from a first real dev-box setup. The box CLI's MCP servers mixed internal-docs search with tools that can change configuration, and one switch turned them all on together. Users need docs search on while anything that changes things stays off.
**Implications:**
- Backward compatible: no list means all servers, exactly as before. Saved settings, 1.0/1.1 plugins and connections without a list are unchanged, and launch ids of connections without a list are the same, so there's no needless backend restart.
- Listing can start and health-check every server, so it runs only while Settings → Model is open and is cached for 5 minutes.
- The example plugin and the agent guide were moved to 1.2.

## D-032 · 2026-12-09 · Remote boxes: shared SSH sign-in with second factor; first-real-box fixes
**Decision:** every ssh call to a box runs over one app-managed control connection.
- **Options:** `ControlMaster=auto`, `ControlPath=~/.codeviz/ssh/%C` (or `/tmp/codeviz-<uid>/%C` when the home path is too long), `ControlPersist=8h`. No `~/.ssh/config` changes are needed.
- **Passcode or second factor:** when ssh reports one is needed (`Permission denied (keyboard-interactive|password)` or "partial success"), the app opens Terminal with `ssh -o ControlMaster=yes … -f -N <host>`, polls `ssh -O check` (up to 5 minutes) and retries the step.
- **Reconnects** use the same path. If the sign-in isn't finished, the reconnect loop stops and the box's window offers "Sign in again", rather than opening Terminal windows repeatedly.
- **The tunnel** is a forward on the control connection (`-O forward`, `-O cancel` on close), watched with `-O check` every 5 s. Verified against a real OpenSSH server: a multiplexed `ssh -N -L` exits immediately, so a long-running tunnel process can't be used once multiplexing is on.
- **Error cards** now distinguish `second_factor`, `key_rejected`, `host_key`, `unknown_host` and `unreachable`.

**Also, from the same first-box feedback:**
- **Backend start:** the box backend is detached with `( trap '' HUP; exec setsid … ) &` instead of `nohup`. macOS's nohup breaks under sshd; found by testing against a real sshd.
- **Package index:** bundle builds read the package-index settings (`UV_INDEX_URL`, `SSL_CLIENT_CERT`, `SSL_CERT_FILE`, proxies…) from the login shell, because Finder-launched apps don't inherit them.
- **FastAPI floor:** lowered to 0.165.2 so direct installs from slightly older private mirrors work. The lock still resolves 0.166.0.
- **Text search:** passes `--no-ignore-parent`, so ignore files above the codebase folder (common in monorepo checkouts) can't hide everything. If ripgrep fails or finds nothing in a codebase of 20,000 files or fewer, the indexed files are scanned directly, within the same 15 s budget.
- **Docs:** REMOTE.md now explains which plugin folder a hand-started backend uses (`CODEVIZ_HOME`).

**Why:** the first real dev box accepted the SSH certificate and then required a passcode, so with `BatchMode=yes` Connect could never succeed. The other items came from the same setup report.
**Implications:**
- Host keys are still only ever accepted by the user's own ssh (`StrictHostKeyChecking=yes`, also in the Terminal sign-in).
- A sign-in lasts until the control connection has been idle for 8 hours. Closing a box window cancels its forward but keeps the control connection, so reopening within that time needs no new sign-in.

## D-031 · 2026-12-09 · Recent conversations menu
**Decision:** a history button in the top bar lists every conversation in the current codebase,
newest first — the component path ("Scheduler › Batch Formation & Policy", or "Whole codebase" with
the level it was asked from), the last question, question count and time. A click goes back: dives
to the level, selects the part and opens its Chat tab (or reopens the whole-codebase chat at that
level). `GET /api/repos/{id}/chats` builds the names from the stored levels; `Store.list_chats`
reads the chat files (sorting chats saved before `updated_at` existed by file time). A chat whose
part no longer exists after a level was regenerated is marked and opens that level instead.

**Why:** conversations are spread over many parts and levels; without a list there was no way back
to one except remembering where it was.

---

## D-030 · 2026-12-09 · Remote dev boxes (PLAN-0.8 Phase 1); chat answers link to code
**Decision:** the backend can run on a remote dev box over SSH; the Mac shows it in its own window.
AI runs on the box (Phase 2 — AI on the Mac via a narrow MCP — and Phase 3 declarations are deferred
until this path is proven). Details: docs/REMOTE.md, docs/PLAN-0.8.md.
- **Backend (`codeviz serve --remote`, `codeviz/remote.py`)**: loopback only; per-launch token on
  every route but `/api/health` (header `X-Codeviz-Token`, read from a 0600 file, re-read on change
  so reconnects rotate it without a restart); codebases only under `--root`s (no git, no `..`,
  no symlinks); `safe_path` now rejects absolute paths, `..` and symlinks in every mode; approved
  providers only (`--allow-provider`), never API keys from the Mac; chat capability ceiling
  (`--caps web,mcp`; shell never); browse-only when nothing is approved; HTTP access log off.
- **Protocol separate from app version**: health reports `protocol {codeviz-remote, 1}` + `features`
  + `boot_id`; the app checks protocol and required features at connect.
- **Install without GitHub or a package index on the box**: the Mac builds a bundle (backend source
  + `uv pip install --target --python-platform … --python-version … --require-hashes` from uv.lock),
  caches it, streams it over SSH; the box verifies sha256 before unpacking into
  `~/.codeviz/bundles/<sha>/` and runs it with `python3 -s` + `PYTHONPATH` (no venv, no system change).
- **Revision-aware identity**: the index records `revision` (git/Sapling/Mercurial, with timeouts) and
  it is part of the fingerprint; levels record the revision they describe; the UI marks levels whose
  revision differs from the current index.
- **Budgets + cancel**: indexing walks are capped (`Budget`: entries + seconds, progress through the
  job's emit, which raises on cancel; over budget ⇒ `UserError` "too large" naming subfolders);
  search is streamed with a 15 s budget; `POST /api/jobs/{id}/cancel`; a Cancel link while indexing.
- **Lifecycle**: `~/.codeviz/run/{server.json, backend.log, token}` (0600, dir 0700); a running backend
  is reused only if alive and started with the same bundle + roots/providers/caps (launch id); port 0
  avoids conflicts; the tunnel is watched and re-established with backoff; the UI distinguishes
  "reconnecting" (banner) from "backend restarted, job lost" (404 on a job).
- **Desktop (`desktop/remote.js`)**: system `ssh` with `BatchMode=yes`, `StrictHostKeyChecking=yes`
  (unknown host ⇒ "connect once in Terminal"), hosts validated (no option injection), scripts run
  under `sh -c` so the box's login shell doesn't matter; each connection gets its own window on an
  in-memory session, and only that session's requests to that address get the token header.
  Connections (no secrets) in `<userData>/connections.json` (0600). Settings → Connections.
- **Data boundary**: no local clone and no persistent source mirror on the Mac. What the window renders
  (file views, search excerpts, diagrams, chat) crosses the tunnel transiently; indexes, diagrams and
  chats stay on the box, so they never reach the Mac's (possibly iCloud) data folder; logs carry no
  tokens or source.
- **Chat answers link to code**: inline code, `path:line[-end]` / `#L` references and markdown links
  to repo files in assistant messages become links after `POST /resolve` confirms them (bare file
  names and non-indexed files now resolve too; absolute paths under the repo are trimmed).

**Why:** some repos only exist (or are only practical) on a remote box; copying them is slow,
sometimes not allowed, and a virtual filesystem may not even support a full walk. Moving the backend
keeps every existing feature (indexer, browser, agents) unchanged because they still read local
files — just on the box. The review feedback shaped the security and lifecycle details.

**Verified:** 90 Python + 15 node tests; end-to-end on this Mac with a stand-in `ssh` (runs
commands under a sandbox home, forwards the port): real bundle build, checksum-verified install,
backend start, tunnel, token rotation on reconnect, Settings → Connections → Connect → remote window
browsing, tunnel kill → banner → recovery; no token or source in desktop.log. Not yet run against a
real Linux box.

---

## D-029 · 2026-12-09 · Verified code locations from the AI; described Code tab
**Decision:**
- **Locators in generated levels**: `InterfaceItem.code` and `Explain.key_code` (up to 4
  `KeyCode{name, code, why}`). The model writes locators as `<module>:<Symbol>`,
  `<module>:<Class.method>` or a file path, copied from the outline.
- **Verified, never trusted**: `codebrowse.resolve_locator` checks each locator against the index
  (falling back to name lookup if the module is wrong). `code_refs()` runs after level generation;
  verified locations go to `meta.code_refs` ({locator: {path, line, end_line, kind, name}});
  `key_code` entries that don't resolve are dropped. Unresolved interface locators stay and the UI
  falls back to the D-028 name lookup.
- **Explain**: interface names link to the AI-verified location first, name lookup second.
- **Code tab redesigned** (user feedback: a flat list of most-imported files gave no context):
  1. *Start reading here*: 4–8 places in reading order, each with a one-sentence reason — from the
     level's `key_code`, or from an on-demand **code guide** (`POST /api/repos/{id}/guide`,
     `CodeGuide` schema, stored in `guides/<path>.json` with its own `code_refs`). Older levels and
     the repo-wide panel show a "Pick key code" card instead (one cheap structured call; ~12 s on
     Scheduler with the Claude subscription).
  2. *Inside <part>* / *Main parts*: the parts of the level below (if generated), each with its
     tagline and up to 3 key items (AI `key_code` if present, else documented symbols from the index).
     Not dived yet: key classes & functions with their docstrings.
  3. Entry points / most-imported files: collapsed under "Files".
- `/code` adds `start`, `start_source` ("diagram" | "guide" | "") and `groups`.
- `inline_schema` now marks every property required and strips defaults, so model fields can have
  defaults for loading old records (D-027) while strict structured outputs still require them.

**Why:** names alone resolve ambiguously (many `run`/`Scheduler` symbols in a large repo); the
generator already knows which one it means. Asking for a locator and verifying it keeps precision
without letting the model invent locations. Descriptions give context before opening a file.

**Backward compatibility:** levels without `code`/`key_code`/`meta.code_refs` load with defaults;
the Code tab shows the guide card and static fallbacks; Explain uses name lookup (tested).

---

## D-028 · 2026-12-09 · Explain ↔ code links, code ranges, Ask shows the view, diagram ↔ code mapping
**Decision:**
- **Explain links to code**: names in the Explain text (bullets, interface names/descriptions, key
  terms) that look like code (CamelCase, snake_case, dotted, `name()`, file paths, `VERB /route`)
  are sent to `POST /api/repos/{id}/resolve`; `codebrowse.resolve_names` finds them in the index
  (cached symbol table), preferring the part's own modules, then classes/functions over methods;
  routes are found by searching for the quoted route string. Resolved names become links; the rest
  stays text. Works on levels generated before this (no new level fields).
- **Ranges**: every symbol location carries `end_line` (defaults to `line` for old indexes); the
  browser highlights the whole range with an accent bar and shows "Lines a–b".
- **Ask shows where you are**: the repo panel's subtitle and context line name the current view,
  and suggestions adapt ("How does Scheduler fit into the whole system?"). (The agent already got
  the view via D-025.)
- **Diagram ↔ code mapping**: Explain gets "Where it lives" (`indexer.folders_of`: the few deepest
  folders covering the part's files) whose rows open the browser at that folder; the tree can be
  grouped by **Components** (each part a top-level node with its folder tree, common prefix
  collapsed) or by Folders; a **Not in diagram** filter shows files no part covers; each open
  file shows its owner at every generated level (`GET /owner`, `codebrowse.owner_chain`) with
  **Show in diagram**, which navigates to that level and selects the part.
**Why:** User feedback on v0.7: explanations should link to code, opening code should highlight
the relevant region in long files, Ask should reflect the current view, and the diagram and the
code structure should map onto each other more clearly.
**Implies:** Link quality depends on the explanation naming real symbols; newer levels could add an
LLM-chosen code reference per interface (optional field, old levels keep the lookup). On SGLang,
5,977 of 13,352 files are "Not in diagram" (tests, docs, benchmarks, unrelated tooling) — useful
to see what the top-level map leaves out.

## D-027 · 2026-12-09 · Backward compatibility is a standing rule
**Decision:** Anything an older version saved must keep loading and working; new information is
computed on the fly or defaulted, never required. Concretely:
- **Diagram levels** saved before `external_links` / `meta.externals` load as before (`load_level`).
  The new Code tab and code browser need no new level fields: key code is computed from the index
  plus each part's `packages`; a part without packages shows a note instead of failing.
- **Indexes** missing newer module fields (`fan_in`, `is_entry`, `entry_reasons`, `functions`,
  `doc`) still work (`code_highlights` / `codebrowse` read with defaults).
- **Chats** without `view` / `capabilities` fields render as before; the repo-wide chat uses the
  existing `root` chat key. A stale `view` (diagram regenerated) is ignored, not an error.
- **Browser state**: no saved chat-agent settings → defaults (Web, MCP on; Shell off).
- **Plugins**: protocol 1.0 manifests keep working (1.0 requests, offered read-only); Python
  plugins whose `chat()` lacks `capabilities` are called without it (`_adapt_chat`).
- **Source folder gone** (clone deleted/moved): code views answer with a clear 404 telling the user
  to re-add the codebase; the cached diagram still shows.
**Why:** User: maps generated by an agent in the past must be handled gracefully when new features
need information they don't have.
**Implies:** Every schema/format change states its fallback here or in its own entry, with a test
that loads data in the old shape (see `test_level_saved_by_old_version_still_loads`,
`test_code_highlights_tolerates_old_index`, `test_plugin_protocol_versions`,
`test_old_python_plugin_without_capabilities_param`).

## D-026 · 2026-12-09 · Chat agent capabilities: web, MCP, shell (+ plugin protocol 1.1)
**Decision:** Settings → Model → **Chat agent** has three switches sent with every chat as
`capabilities: {web, mcp, shell}` (defaults: Web and MCP on, Shell off behind a one-time warning).
Each preset declares what it supports (`PRESETS[].capabilities`, plugins via their manifest); the
server intersects request and support (`effective_caps`) before calling `chat_turn`, and the reply
records what was enabled. Diagram generation never gets capabilities. Mapping:
Claude Code: WebSearch/WebFetch, MCP by dropping `--strict-mcp-config`, Bash; MCP or shell switch
permissions to `bypassPermissions` with the built-in tool list still pinned by `--tools`.
Codex: `--search`, `-c mcp_servers={}` unless MCP, `-s danger-full-access` for shell.
Grok: `web_search,web_fetch` tools / no `--disable-web-search`, `bash`, `bypassPermissions`.
Antigravity: shell → `--dangerously-skip-permissions` instead of plan mode + sandbox; web/MCP follow
its own settings. Anthropic API: server tools `web_search_20260318` / `web_fetch_20260318` with
`pause_turn` resume and container carry-over; no MCP. API + OpenAI-compatible: shell through
Codeviz's `run_command` tool (repo cwd, 120 s timeout, 20k output cap). Plugin protocol
`codeviz-provider/1.1` adds `capabilities` to chat requests, filtered to the manifest's list.
**Why:** User wants the chat to be a full agent (internal docs via their CLIs' MCP setups, the web,
and a full shell).
**Implies:** Prompt-injection risk is real with shell + web + internal docs; the warning says so and
every tool call is streamed into the chat. Verified live on the Claude subscription: a repo-wide
question used the view context and read code; a web question ran WebFetch + WebSearch and cited
sources. Codex/Grok/Antigravity capability flags are unit-tested, not yet run live.

## D-025 · 2026-12-09 · Repo-wide chat, Code tab, code browser (PLAN-0.7 §1, §4–6)
**Decision:**
- **Repo-wide chat**: top-bar **Ask** opens the panel for the whole codebase (Code + Chat tabs);
  backend allows chat at path `""` with the top-level diagram + repo outline as context. Each
  message also carries the diagram **view** the user is on (`view`); the agent is told where they
  are and what that level contains, the chat stays open while diving, and user messages show
  "asked while viewing …". One conversation, not one per view (user's choice).
- **Code tab** (part and repo panels): `indexer.code_highlights` — entry points (ranked: HTTP
  routes / launchers / `__main__.py` over scripts with a main guard; tests/benchmarks demoted),
  most depended-on files (fan-in), key types & functions (private names skipped). Static and
  instant; items open the code browser at the line.
- **Code browser** (`codebrowse.py` + `/tree`, `/file`, `/search`, `/definitions`): full-window,
  read-only; tree of every file coloured by the owning part of the chosen level
  (`file_owners`: indexed modules by packages, other files by their folder's majority), Files /
  Text search (ripgrep when installed), highlight.js, symbol jump, ⌘-click → definitions from the
  index, Open in VS Code / Cursor. Paths are confined to the repo. Top-bar **Diagram | Code**
  opens it at the repo root; a part's "Open code" narrows it to that part.
- Front-end libraries are vendored in `web/vendor/` (dagre, marked, DOMPurify, highlight.js; see
  `web/vendor/README.txt` + SHA256SUMS) so the app works offline.
**Why:** User wants key code per component, a way to navigate the codebase from the app, a
top-level code structure view, and meta questions about the whole repo that follow where they are.
**Implies:** The tree is capped at 25k files and files above 1 MB aren't shown; highlighting stops
at 300 KB (plain text beyond). Definitions come from the static index, so only indexed languages
have go-to-definition.

## D-024 · 2026-12-09 · User-facing errors; clearer git clone failures
**Decision:** New `codeviz/errors.py` with `UserError(title, hint, detail, kind)`. Jobs that fail
with one expose `error_info` (no traceback in the log); the web UI's reusable `renderError()` shows
an error card: title, hint (markdown, with commands), Retry, and the raw tool output behind
Details/Copy. Other exceptions still show as plain text. `sources.py` now:
- maps git's stderr to a cause + fix (`classify_git_error`): not found / no access, sign-in needed,
  SSH key rejected, host unreachable (VPN), TLS certificate, branch, fallback; hints name the host
  (`gh auth login --hostname <host>` for GitHub Enterprise);
- runs git with `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `ssh -o BatchMode=yes`, so it
  fails at once instead of waiting on a prompt the app can't show;
- accepts browser URLs (`/tree/<ref>…`, `/blob/…`, query, anchor);
- removes partial clone folders (after a failure, or left over from an earlier one);
- clones a different repo with an already-used name into `<owner>-<name>` instead of reusing the
  wrong clone; missing git → "run `xcode-select --install`".
**Why:** Adding an internal GitHub repo showed "git clone failed: Cloning into '/Users/…" cut off
in a one-line status: git's actual reason came after the line that got truncated.
**Implies:** New job kinds should raise `UserError` for expected failures (e.g. provider not logged
in) to get the same card.

## D-023 · 2026-12-09 · In-app updates from GitHub Releases
**Decision:** `desktop/updater.js` (pure, unit-tested with `node --test`, run before every build)
checks `api.github.com/repos/<codeviz.updateRepo>/releases/latest`, picks
`Codeviz-<ver>-mac-<arch>.zip`, downloads it while streaming a sha256 and refuses it unless it
matches the digest GitHub publishes for the asset (and the URL is this repo's release download).
Install: unzip with ditto, then a detached shell script waits for the app to quit, swaps the
bundle (rolling back on failure), clears quarantine and relaunches. main.js exposes it over IPC
(`codeviz:update-info|check|install`); the page never passes a URL — main re-checks GitHub before
downloading. Settings → Updates shows installed/latest, release notes, Download & install, Just
download (to ~/Downloads), progress, and "Check when Codeviz starts" (default on; a dot on the
gear when an update exists). Copies that can't replace themselves (local project builds, a
non-writable folder, App Translocation) only offer the download.
**Why:** User wants to check for and install updates from the app.
**Implies:** Every release must keep the asset name pattern. Because Node's download sets no
quarantine flag, in-app updates don't trigger Gatekeeper again; only the first manual install
does. Verified end to end: a locally built 0.5.9 found v0.6.0, downloaded and verified it, swapped
itself and relaunched as 0.6.0.

## D-022 · 2026-12-09 · Release builds bundle uv
**Decision:** `npm run release` downloads a pinned official uv release (`UV_VERSION` in
desktop/scripts/release.js, currently 0.13.13) for the build Mac's arch, verifies its published
sha256, puts it in `desktop/vendor/uv` (git-ignored), and electron-builder ships it as
`Contents/Resources/vendor/uv`; the release script then runs it once as a check. main.js uses the
bundled uv when present, else `uv` on PATH (local builds). On the first launch (no venv yet) the
splash says it is setting up, and the startup wait is 10 minutes (2 otherwise); the wait now
fails loudly instead of continuing as if the backend were up. `CODEVIZ_USER_DATA` points the app
at another data folder, used to test a fresh-machine launch.
**Why:** v0.5.0 on a Mac without uv showed "needs uv" and quit. uv is a single binary linked only
against system libraries, so bundling it (~40 MB) removes the only prerequisite.
**Implies:** First launch needs internet (Python + wheels, cached by uv afterwards). Verified with
the v0.6.0 zip in a clean environment (PATH=/usr/bin:/bin, empty data folder, empty uv cache,
`UV_PYTHON_PREFERENCE=only-managed`): uv fetched CPython and the dependencies and the backend was
healthy in 6 s. To update uv, bump `UV_VERSION`.

## D-021 · 2026-12-09 · Local agent CLIs as providers: Codex, Antigravity, Grok Build
**Decision:** New `codeviz/llm/agent_cli.py`. A base `AgentCLIProvider` runs a coding-agent CLI
headless in an empty temp cwd, read-only, pointing it at the repo by absolute path, and maps it
onto the `Provider` interface. Subclasses only build the command line and parse the event stream:
- **Codex** (`codex exec --json --ephemeral -s read-only -C <tmp> -`): prompt on stdin, schema via
  `--output-schema` (made OpenAI-strict: all properties required, no extras); answer = last
  `agent_message`. No system-prompt flag, so instructions are prepended to the prompt.
- **Antigravity** (`agy -p=<prompt> --output-format stream-json --mode plan --sandbox`): the
  prompt must be attached to `-p=` (a separate argument is misparsed); schema via `--json-schema`
  → `result.structured_output`. Headless mode auto-denies any tool needing permission (shell,
  edits), which is what keeps it read-only.
- **Grok Build** (`grok --prompt-file <tmp>/prompt.md --rules <system> --output-format stream-json
  --tools read_file,grep,glob --permission-mode dontAsk --no-memory --no-subagents`):
  `--json-schema` is refused on Cursor-managed logins, so structured output uses the generic path:
  schema embedded in the prompt → JSON extracted → pydantic validation → one repair round with the
  error. The answer is the last assistant message (`result.result` concatenates all of them). The
  read-only tool list is always passed: an empty `--tools` does not mean "no tools".
Presets carry `"cli": true` (UI hides the API-key field) and `"short"` (top-bar label).
`claude_code.py` was left as is (it predates this and is tested separately).
**Why:** User wanted to use their local Codex, Antigravity and Grok subscriptions, not just API
keys. One shared base keeps each CLI to ~40 lines and makes the next CLI cheap to add.
**Implies:** Each CLI must be installed and signed in on the machine running Codeviz. Codex and
Antigravity don't report the model id in their event stream, so levels made with model "default"
are labelled with the configured model only when one is set. Verified live (Dec 2026 CLI
versions: codex 0.172, agy 1.5.27, grok 2.0.15) for one structured Level and one chat each on a
tiny repo; not yet run on a full SGLang dive. CLI output formats can change between versions:
`tests/test_agent_cli.py` holds recorded event streams to update when they do.

## D-020 · 2026-12-09 · Release builds bundle the backend; published on GitHub
**Decision:** `npm run release` (desktop/scripts/release.js) builds an app with the Python
backend, web UI, docs and examples copied into `Contents/Resources/backend` (no `project.json`), and
zips it with `ditto` → `dist/Codeviz-<version>-mac-<arch>.zip`, attached to a GitHub Release. In
bundled mode the shell runs `uv run --frozen --project <bundle>` with `UV_PROJECT_ENVIRONMENT=
<userData>/venv`, so nothing is written into the app bundle. Local builds (`npm run build`) still
record the project folder so edits apply on restart. `desktop/scripts/check-load.js` loads main.js
with a stubbed electron before every build; `desktop.log` in user data records startup steps, and
a missing `uv` now shows a dialog instead of hanging.
**Why:** User wants to download the app on other machines from a public GitHub repo. The first
release test exposed a load-time bug (a const read before declaration) that made the packaged app
hang behind an invisible error dialog — hence the pre-build check and startup log.
**Implies:** (Superseded by D-022: uv is now bundled.) Target machines need only `uv` (`brew install uv`; uv fetches Python) and, for the
default provider, the `claude` CLI logged in. The app is ad-hoc signed and not notarized:
downloaded copies are quarantined by macOS — first launch via right-click → Open, or
`xattr -dr com.apple.quarantine /Applications/Codeviz.app`. Builds are Apple-Silicon (arm64) only
for now.

## D-019 · 2026-12-09 · "Let an agent build a plugin" + Appearance fix
**Decision:** Settings → Plugins offers **Download agent guide** (`GET /api/plugins/guide.md`) and
**Copy prompt for an agent** (`POST /api/plugins/guide` writes `_AGENT_GUIDE.md` into the plugins
folder — ignored by discovery — and the copied prompt points an agent at it). The guide
(`codeviz/llm/plugin_guide.py`) inlines docs/PLUGINS.md, the verified example plugins' source, test
commands and an acceptance checklist. Panel tab handlers are scoped to `.panel-bar .seg` — they
had captured the Appearance buttons' clicks — and buttons get a soft focus-visible ring.
**Why:** User asked for downloadable instructions other agents can use to build plugins, and
reported the Appearance control as broken.

## D-018 · 2026-12-08 · Custom data location (iCloud Drive), groundwork for a phone viewer
**Decision:** `codeviz/settings.py` keeps a local `<CODEVIZ_HOME>/settings.json` whose `data_dir`
says where the data folder (indexes, levels, chats) lives; default `<CODEVIZ_HOME>/.codeviz-data`.
Settings → Storage offers "Use iCloud Drive" (`~/Library/Mobile Documents/com~apple~CloudDocs/
Codeviz`), "Choose folder…" (native picker in the desktop app) and "Reset to default". Switching
(`POST /api/settings/data-location {path, mode}`) can **move** (copy, then delete the old folder),
**copy** (keep a backup) or **use** a folder that already holds Codeviz data (e.g. another Mac on
the same iCloud); move/copy refuse a folder that already has data, targets inside the current
folder, relative paths, and run only when no job is running. `Store.relocate` swaps the live store.
iCloud eviction: reads of a file replaced by a `.<name>.icloud` placeholder call `brctl download`
and wait up to 30 s (`store.materialize`). Git clones and plugins stay local.
The desktop app's first-run import from the project folder now runs once (marker file), so an
emptied default folder isn't refilled after moving.
**Why:** User wants to keep and manage the app's data on iCloud, and later view it on a phone.
**Implies:** The data folder is plain JSON with the documented layout (store.py, ARCHITECTURE.md
→ Data contracts) — that is the contract a future phone/web viewer reads (levels + explain +
chats render without the source code; chat replies and new levels still need a Mac running
Codeviz with the source). Two Macs writing the same codebase at the same moment can produce iCloud
conflict copies ("… 2.json"); they are ignored. Index files hold absolute source paths of the Mac
that indexed them; another Mac re-adds the codebase from its own path or the git URL.

## D-017 · 2026-12-08 · Desktop build is ad-hoc signed (no keychain access)
**Decision:** `desktop/package.json` sets `build.mac.identity = "-"` (ad-hoc signature) and
`hardenedRuntime: false`.
**Why:** By default electron-builder signs with any Apple Development certificate it finds, which
made macOS prompt for the user's login-keychain password during builds. A local, self-built app
doesn't need a developer identity; hardened runtime only matters for notarized distribution and,
combined with ad-hoc signing, can block launch (library validation).
**Implies:** Builds never touch the keychain. To distribute the app to other machines, switch to a
Developer ID identity + hardened runtime + notarization.

## D-016 · 2026-12-08 · Settings page; provider plugins (command protocol + Python)
**Decision:** A Settings sheet (gear button; the model pill opens it at Model; deep link
`#settings=<section>`) with Codebases (per-codebase copyable `open "codeviz://open?source=…"`,
plus CLI, agent instructions listing top-level part ids, HTTP pointer; remove a codebase =
`DELETE /api/repos/{id}`, source untouched), Model (the provider form, moved out of the popover),
Plugins (discovered plugins with errors, Use, folder, Reload), Appearance (System/Light/Dark).
Provider plugins (`codeviz/llm/plugins.py`, docs/PLUGINS.md) live in `<CODEVIZ_HOME>/plugins` (+
`CODEVIZ_PLUGINS`): **command plugins** (`plugin.json` + any executable speaking
`codeviz-provider/1`: one JSON request on stdin, one JSON response on stdout, stderr = progress)
and **Python plugins** (`create(config) -> Provider`). They appear as presets `plugin:<id>`
(`ProviderConfig.kind="plugin"`, `.plugin=<id>`); the server's provider factory resolves them by
re-discovering on each request (so Reload needs no restart). Examples in `examples/plugins/`.
**Why:** User wants copyable commands to hand to other apps/agents, and custom LLM providers as
plugins — e.g. internal Codex / Claude Code builds that need an adapter.
**Implies:** The command protocol is the stable contract for internal agents (version in
`protocol`; bump for breaking changes). Plugins run with the user's privileges; chat agents must be
read-only by contract (adapters enforce it). Verified live: the example command plugin answered a
chat turn on SGLang (12 s, opus). Broken plugins are listed, never offered as providers.

## D-015 · 2026-12-08 · Electron desktop app + integration interfaces
**Decision:** `desktop/` is an Electron shell (`main.js`) that starts the Python backend with
`uv run --project <project> codeviz --port <free port>` (data in `~/Library/Application
Support/Codeviz`, first run copies the project's `.codeviz-data`), waits for `/api/health`, and
loads the UI in a native window (hidden-inset title bar; `html.electron` CSS moves the top bar
right of the traffic lights and makes it a drag region). Integration surface for third-party
apps (docs/INTEGRATION.md): `codeviz://open?source=…&path=…&sel=…` URL scheme, `--open` CLI args,
`uv run codeviz open <src>`, the HTTP API (`POST /api/open`, `GET /api/health`) with a discovery
file `server.json`, and UI deep links `#open=…`. Single-instance: later requests go to the
running app. Contract version `api: 1`.
**Why:** User wants a standalone Mac app they can start like any app, and third-party apps that
must open the visualizer on a given codebase, with startup instructions and an interface.
**Implies:** The app does not bundle Python: it needs `uv` and this project folder (path baked in
at build time via `desktop/project.json`; rebuild after moving the folder or override with
`CODEVIZ_PROJECT`). The backend gets the login-shell PATH so `uv` and `claude` resolve when
launched from Finder. Bundling Python (e.g. PyInstaller) is the next step if the app must run on
machines without the project. Build: `cd desktop && npm run build && npm run install-app`
(ad-hoc signed, hardened runtime off — see D-017; not notarized).

## D-014 · 2026-12-08 · Neighbours outside a dived part; real model + date on each level
**Decision:** When diving into part P, the prompt lists P's neighbours from the parent level and
the model returns `Level.external_links` ({external, part, direction in|out, label}); the server
stores the neighbours' names/kinds/colour index in `meta.externals`. The UI draws them as faded
dashed "outside" cards — an entry card above (direction in) and/or an exit card below (out), so
levels read top-to-bottom; inbound links animate. Clicking an outside card goes up and selects it.
Each level's meta records the model that actually answered (`Provider.last_model`, e.g.
claude-opus-5-5 instead of "default"), shown bottom-left as "Mapped by … · time ago".
**Why:** User got lost after diving ("I lost where the entry is after clicking into scheduler")
and asked to show which model made a level and when.
**Implies:** Levels generated before D-014 have no external_links (the UI simply shows none);
regenerate with `force` to add them. Stored levels are loaded tolerantly (`server.load_level`).

## D-013 · 2026-12-08 · Light/dark themes; edge labels placed by the layout engine
**Decision:** All colours in `web/style.css` are theme variables; `:root[data-theme="light"]`
overrides them with the light steps of the reference palette. A sun/moon toggle in the top bar
switches themes and stores the choice (`localStorage["codeviz.theme"]`); with no stored choice the
app follows the OS setting (an inline `<head>` script sets the theme before first paint). Edge
labels now get an estimated size in the dagre layout (`labelSize` in `web/app.js`, matching
`.elabel`'s 190px wrap width), and dagre places them; labels wrap instead of being cut.
**Why:** User asked for a day/light mode, and reported clipped and overlapping label text: long
labels on two-way links collided, and the converted SGLang top level had "…"-shortened text
(the one-off conversion script truncated; it no longer does).
**Implies:** Add new colours as variables in both theme blocks. Reserving label space makes
levels taller; that's the price of never-overlapping labels.

## D-012 · 2026-12-08 · Provider interface: `structured` + `chat` (tool_loop removed); schema-title fix
**Decision:** `Provider.tool_loop` (final-tool loop for traces/answers) is replaced by
`Provider.chat(system, history, tools, run_tool, emit, workdir)` → markdown reply, implemented by
all providers (Anthropic, OpenAI-compatible, Claude Code, Fake). The Claude Code provider sends the
conversation as a transcript on stdin each turn (the CLI runs with `--no-session-persistence`).
`inline_schema` now drops only pydantic's `title` *annotations*, never a property named `title`.
**Why:** The redesign (D-011) needs multi-turn conversation, not one-shot structured traces.
The schema bug was found on the first live dive: `Level.title` was stripped from `properties` but
left in `required`, making the schema unsatisfiable (Claude Code retried and gave up). It affected
every provider that uses `inline_schema` (Claude Code, OpenAI-compatible); regression test added.
**Implies:** Each chat turn re-reads code (no session reuse) — simpler and provider-agnostic, at
some token cost. Revisit with `claude --resume` and a stable per-repo cwd if turns get slow.

## D-011 · 2026-12-08 · UX redesign: one zoomable diagram + side panel (Explain / Chat)
**Decision:** The UI is a single full-screen diagram of the system's major parts (labels only).
Selecting a part opens a right panel with an **Explain** tab (2–4 bullets, interfaces, key terms) and
a **Chat** tab — an agent conversation that starts with the selected part as context (location in the
diagram, its explain data, and an outline scoped to its packages). Every part with internal structure
has a **dive** button that replaces the diagram with that part's own diagram (breadcrumbs go back up).
Levels are generated on demand per path and cached (`Store.get_level/save_level`, path keys).
Removed: use-case flows, Ask tab, Structure graph, code snippets/refs, wall-of-text overview,
job popups. Visual style: dark glass, custom-rendered cards (dagre for layout only, no Cytoscape),
animated edges, zoom transitions on dive.
**Why:** User feedback on v0.1: "too many useless stuff"; they keep only the system diagram, want
diagrams with labels only, details on click, and a conversation per component; "make it look good,
sleek, not just old school web UI".
**Implies:** New JSON contract `Level{title, parts[Part{id,name,tagline,kind,packages,can_dive,
explain}], links[Link]}` (`explain/schemas.py`). `can_dive` is forced false when a part's packages
match fewer than 3 modules. The chat agent is read-only (no command execution) by default — the user
did not choose; running cloned code is a security decision to revisit only on request.
Supersedes D-004's UI specifics and D-008/D-009 (overview components, Structure graph colouring).

## D-010 · 2026-12-08 · "Claude subscription" provider via the Claude Code CLI
**Decision:** New provider kind `claude_code` (`codeviz/llm/claude_code.py`) runs `claude -p`
headless with `--json-schema` (structured result) and, for traces/questions, Claude Code's
built-in read-only tools (Read, Grep, Glob) on `--add-dir <repo>`. It is the default preset.
`Provider.tool_loop` gained an optional `workdir` argument (repo root) for providers that
bring their own file tools; tasks now normalise absolute `code_refs` paths to repo-relative.
**Why:** User has a Claude Pro subscription and wants to use it. Subscriptions cannot pay
for direct API calls (the Anthropic SDK always bills a Console account); Claude Code is the
supported programmatic route and bills whichever account it is logged in with (`/login`).
**Isolation:** empty temp cwd (the analysed repo's CLAUDE.md/.claude settings are not
loaded), `--setting-sources ""`, `--strict-mcp-config`, `--permission-mode dontAsk` with
only read-only tools allowed, `--no-session-persistence`. Not `--bare` (it skips keychain
reads, which subscription auth on macOS needs).
**Implies:** Usage counts toward the plan's limits (Pro limits are modest; a large trace can
use a noticeable share). The job log's first line shows Claude Code's auth source so the
user can see what is billed. If `ANTHROPIC_API_KEY` is exported, Claude Code uses it instead.
Probe of the stream-json format: `result.structured_output`, `total_cost_usd`, `num_turns`;
`claude -p` waits ~3 s for stdin unless it is closed (we always write + close stdin).

## D-009 · 2026-12-08 · Structure nodes show component composition; diagram labels on demand
**Decision:** `package_graph(..., groups=)` returns per-node `composition` ({component_id: lines});
`/graph` passes the latest overview's components, and the UI draws each node as a pie.
`assign_groups` maps modules to components by longest package prefix. The architecture diagram
lays out top-down and hides edge labels until a component/edge is hovered or selected.
**Why:** First live SGLang run: components are defined at depth 3+ (`sglang.srt.managers`), so
the depth-2 node `sglang.srt` (the core, ~80% of code) matched no component and was grey.
Twelve always-on edge labels shrank the left-to-right diagram until it was unreadable.
**Implies:** Composition is computed server-side (testable, `tests/test_indexer.py`); the UI no
longer does prefix matching.

## D-008 · 2026-12-08 · Overview capped at 8 components
**Decision:** The overview prompt asks for 4–8 components.
**Why:** Diagram colours use the validated 8-slot categorical palette (dataviz reference
palette, light + dark); a 9th colour would be generated and not colour-blind safe. Eight is
also about the most a newcomer can hold in mind.
**Implies:** If a system genuinely needs more, nest (sub-components) rather than raise the cap.

## D-007 · 2026-12-08 · Results cached on disk; keys never stored
**Decision:** `Store` persists indexes and generated artifacts as JSON under `./.codeviz-data/`.
Overviews are keyed per provider+model; walkthroughs/answers per normalised text. API keys
come from env vars or the UI and live in memory only (UI keeps only non-secret provider
settings in localStorage).
**Why:** LLM runs on large repos are slow and costly; re-opening a repo should be instant.
Comparing providers on the same repo is a useful side effect.

## D-006 · 2026-12-08 · Two provider operations: `structured` and `tool_loop`
**Decision:** The `Provider` interface exposes exactly two LLM operations. `tool_loop`
appends a provider-specific "final" tool (`submit_result`) whose schema is the task's
pydantic model; the loop ends when that tool is called with valid input (invalid input is
returned to the model as a tool error).
**Why:** Keeps tasks vendor-neutral and testable; each vendor's native message format stays
inside its provider class. Validating the final tool input ourselves works even where
strict schemas aren't supported.
**Implies:** Anthropic: `beta.messages` with server-side refusal `fallbacks: "default"`
(first-party API only), `strict: true` on the final tool, cached system prompt, assistant
content passed back unchanged (keeps thinking blocks valid), all tool results in one user
message. OpenAI-compatible: `json_schema` response format, degrading to `json_object`
then prompt-only JSON with a repair retry, because local servers vary in support.
Schemas are sent with `$defs` inlined (`inline_schema`) for compatibility.

## D-005 · 2026-12-08 · Modular layers with explicit interfaces; living docs
**Decision:** Split into `sources / indexer / llm / explain / store / jobs / server / web`,
each with a documented interface (see ARCHITECTURE.md). `server.create_app` takes its
collaborators as arguments. `FakeProvider` + a fixture repo make the whole stack testable
offline. Docs (this log, ARCHITECTURE.md, AGENTS.md) are updated with every major change.
**Why:** User requirement — components must be reusable/replaceable and testable, and a new
agent must be able to pick up development later.

## D-004 · 2026-12-08 · Explanations first; code only on demand
**Decision:** Default views are architecture diagram, component cards, sequence-diagram
flows and prose answers. Code locations appear only as collapsed "code evidence" and open
in a snippet dialog when clicked. The module dependency graph is a secondary "Structure" tab.
**Why:** User feedback: "I don't care about reading source code, unless I have a particular
question on certain implementation."
**Implies:** Schemas are narrative-oriented (`Interaction.label`, `FlowStep.explanation`);
the "Ask" tab is the path into implementation detail.

## D-003 · 2026-12-08 · Generic: any repo, several languages, selectable LLM provider
**Decision:** Accept local paths and git URLs. Python via `ast`; JS/TS, Go, Rust,
Java/Kotlin, C/C++/CUDA via regex heuristics. Providers: Anthropic native SDK, plus one
OpenAI-compatible provider with presets (OpenAI, Gemini endpoint, OpenRouter, Ollama,
self-hosted vLLM/SGLang).
**Why:** User wants to point the tool at different codebases and choose the provider.
Regex indexing is "good enough" to group code and give the LLM a map, with zero native
dependencies; it can be swapped for tree-sitter per language later behind the same interface.
**Implies:** Test/benchmark/example/docs/third-party dirs are skipped by default
(`fs.NON_LIB_DIRS`); for Python the largest package(s) (≥15% of the biggest) are chosen
automatically unless `include` is given.

## D-002 · 2026-12-08 · Static analysis grounds the LLM
**Decision:** The LLM never sees the raw repo up front. It receives a ranked outline
(fan-in, classes, size, entry points) plus README and doc-file list, and for traces/questions
it reads code through read-only, path-confined tools.
**Why:** Large repos (SGLang ≈ 2.5M lines) don't fit in context; the outline keeps component
names real (prompt forbids inventing names) and tools let it verify the actual call path.

## D-001 · 2026-12-08 · Local web app; first target SGLang
**Decision:** Python (FastAPI) backend + plain-JS single page; no build step. SGLang is the
first real-world test target (`repos/sglang`, shallow clone).
**Why:** User choice. Plain JS + CDN libs keeps the UI hackable by any agent without a
toolchain.
**Context:** inference engines such as vLLM and SGLang (and topics like KV caching) are the
motivating examples, not a spec.
