# Agent handoff guide

Read this first if you are an agent (or person) continuing development.

## What this is
A local web app that explains an unfamiliar codebase to a newcomer: architecture,
components, interfaces and end-to-end use-case flows. Product direction and the reasons
behind every major choice are in `docs/DECISIONS.md`; the module map and contracts are in
`docs/ARCHITECTURE.md`. Read both before changing anything structural.

## Standing rules (from the user)
1. **Modular, replaceable components with clear interfaces, testable in isolation.**
   Keep vendor code inside `codeviz/llm/`, language parsing inside `codeviz/indexer/`,
   HTTP wiring inside `server.py`. New collaborators are injected, not imported globally.
   Every interface change comes with tests (use `FakeProvider` and the fixture repo).
   Backward compatible by default (D-027): data saved by older versions must still load; new fields
   get defaults or are computed; add a test with data in the old shape.
2. **Living documentation.** Every major change (new module, changed interface or JSON
   contract, new dependency, product-direction change) updates, in the same change:
   - `docs/DECISIONS.md`: new dated entry (decision / why / implies),
   - `docs/ARCHITECTURE.md`: tables and contracts,
   - `## Status` below.
3. **Diagram first, minimal UI** (D-011). One zoomable diagram with labels only; details live in
   the side panel (Explain / Chat). Don't add walls of text, extra tabs, popups or code dumps.
   Keep it looking polished (dark glass style in `web/style.css`).

## Run, test, check
```sh
uv sync
uv run pytest                     # offline, ~2 s
uv run codeviz --port 8765        # web UI at http://127.0.0.1:8765
cd desktop && npm install && npm run build && npm run install-app   # desktop app → /Applications/Codeviz.app
cd desktop && npm run release                                       # downloadable zip (bundled backend)
```
Integrations (URL scheme, CLI, HTTP API, discovery file): `docs/INTEGRATION.md`. After changing
`desktop/` rebuild + reinstall; after changing Python/web code just restart the app (it runs the
backend and serves `web/` straight from this folder).
Credentials: default provider is the Claude subscription via the Claude Code CLI (`claude`
logged in with `/login`, claude.ai account). Claude API: `ant auth login` or `ANTHROPIC_API_KEY`.
Codex / Antigravity / Grok CLIs: installed and signed in (`codex login`, `agy`, `grok login`).
Other providers: their env var (see `PRESETS` in `codeviz/llm/providers.py`) or a key typed into the UI.

### Manual checks (not automated)
- Live LLM: open a repo (top level generates), dive into one part, ask one question in Chat.
  The job log line "auth: Claude subscription" confirms the subscription is billed.
- UI rendering: headless Chrome works for screenshots, e.g.
  `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --window-size=1440,900 --virtual-time-budget=9000 --screenshot=out.png "http://127.0.0.1:8765/#repo=<id>&path=<level path>&sel=<part id>&view=chat"`
  (deep link params: `repo`, `path` (level), `sel` (selected part), `view=chat`).
- To check rendering without an LLM, seed a scratch `CODEVIZ_HOME` with canned levels via
  `Store.save_level` (shape: `tests/conftest.py` → `canned`) — never write fake data into the real
  `.codeviz-data/`.

## Layout
```
codeviz/
  sources.py          path | git URL -> local dir
  indexer/            static index (core, fs, model, python_lang, regex_langs, views)
  llm/                Provider interface (structured + chat): anthropic, openai_compat, claude_code,
                      agent_cli (codex/antigravity/grok), plugins, fake
  explain/            schemas (Level/Part), repo_tools, tasks (generate_level / chat_turn)
  store.py jobs.py    persistence, background jobs
  server.py           FastAPI routes (create_app)
web/                  index.html, app.js, style.css (no build step)
desktop/              Electron shell (main.js, preload.js, updater.js, splash.html, scripts/, test/, build/icon.png)
tests/                pytest; conftest has the fixture repo + canned outputs
docs/                 ARCHITECTURE.md, DECISIONS.md, INTEGRATION.md
repos/                clones (git-ignored)    .codeviz-data/  cache (git-ignored)
```

## Status
_Update this section at the end of every work session._

**2026-12-09 — v0.8.0 published: remote dev boxes (D-030, docs/REMOTE.md,
docs/PLAN-0.8.md).** Backend on the box over SSH (token, roots, approved providers, bundle install
without a package index, reconnect), Settings → Connections, chat answers link to code. Verified
end-to-end with a stand-in ssh on this Mac; **not yet on a real Linux box** — next step is the test
ladder in PLAN-0.8 (synthetic repo → small project → large repo). Phase 2/3 deferred.
v0.8.1 published 2026-12-09 (release also attaches the plugin agent guide as a file): Recent conversations menu (D-031); first-real-dev-box fixes (D-032:
shared SSH sign-in with Terminal passcode/second-factor flow, `-O forward` tunnel, kinds of SSH
errors, `trap HUP` instead of nohup, package-index env from the login shell, FastAPI floor 0.165.2,
search hardening); MCP server allowlist (D-033, plugin protocol 1.2). Real-SSH test rig: a
user-level `sshd` on a high port with its own host key and authorized_keys (see D-032), not the
stand-in `ssh` — the stand-in can't show multiplexing or sshd-specific behaviour. The passcode prompt
itself still needs a box that really asks for one.
v0.9.0 published 2026-12-09 (with D-035 below): comparing 2-3 codebases (D-034, `codeviz/compare.py`): measured relation
(fork / extension / independent), matrix + Details/Chat panel, chat across all codebases
(`extra_dirs`, `MultiRepoTools`), "Copy a codebase from this Mac" for dev boxes. Verified live on
SGLang vs vLLM (matrix ~35-65 s, chat cites both codebases). Deferred: "compare deeper" (sub-levels).
Not yet seen: a real fork / out-of-tree pair (only fixture tests) — check its row order and wording.
Also in v0.9.0: one window for every machine (D-035): `codeviz-app://` router in main.js, per-machine
Model settings, add-codebase "where", connection management (edit → restart, duplicate, remove +
purge, export/import), cross-machine comparisons from snapshots (built on this Mac; needs a local
agent), read-only command groups for plugins, symlink + MCP-parser fixes. E2E rig for the router:
`npx electron .` with CODEVIZ_SSH=<wrapper adding -F test config> CODEVIZ_USER_DATA=<scratch> and
`--remote-debugging-port`, against the user-level test sshd. Next releases: patch bumps (0.9.1…).
v0.9.1 published 2026-12-09: D-036 — indexer reads every package / stray .py file in the codebase (and
nothing outside it); coverage guard (areas in the prompt, one revision round, "covers N%" in the
pill); diagram versions (Regenerate keeps History) and Refresh code (freshness + re-index/pull).
v0.9.2 published 2026-12-09: D-037 — `INDEXER_VERSION` (bump on indexing-rule changes!),
auto/explicit Re-index, coverage vs the current index, past conversations (archive/restore),
chats re-attached after regenerate, answers stamped with revision.
v0.10.0 published 2026-12-10 (minor: Walkthroughs + integrations): D-038 — knowledge API (`codeviz/kb.py`, `/api/kb/v1`), `codeviz mcp`, desktop
agent gateway (`/v1`, token file, per-connection `share_with_tools`), Settings → Integrations,
docs/integrations/NATIVE-TOOL.md. Verified with the real Claude Code CLI as MCP client.
Also in 0.10.0: D-039 (repair inherited GIT_CONFIG_*), D-040 Walkthroughs (`codeviz/walkthrough.py`,
Walkthroughs button + step bar; journey / feature tour / change plan; dive into step; MCP `trace_walkthrough`),
D-041 (Codex `--search` before `exec`), URL-scheme registration only for installed apps,
D-040c/d walkthrough panel (full height, LEFT side so chat coexists; step context sent to chat via `about`).
v0.10.1 published 2026-12-10: first signed + notarized release (D-042).
v0.10.2 published 2026-12-10: D-043 comparison chat reads dev-box code through the gateway (`codeviz/remote_code.py`,
`POST /api/kb/v1/codebases/<id>/tool`, gateway `/tool`, scoped `codeviz mcp` via CODEVIZ_MCP_SCOPE for Claude Code/Codex).
v0.10.3 published 2026-12-10: D-044 comparison source access (access banner + per-comparison
grants in `desktop/grants.js`, `/v1/access`, `X-Codeviz-Grant`, what-actually-ran tags); D-045 safe in-app updates
(staged, verified swap; never deletes the live app; `update-status.json`).
v0.10.4 published 2026-12-10: D-046 `waitJob` pins the job's backend; comparison chat turn ids + recovery of saved replies.
v0.10.5 published 2026-12-10: D-047 history menu lists every comparison conversation (own section).
v0.10.6 published 2026-12-10: D-048 export conversations/walkthroughs/diagrams to Atlas (proposed local app intake) or a file.
D-049 chat panels: no forced scroll while answering, growing inputs, resizable panel width (≤50%).
D-050 answers store `tools_used` (what ran); MCP-has-no-usable-servers warning; claude.ai connectors flagged.
v0.10.7 published 2026-12-10: D-049b chat answers never scroll sideways; UI files sent no-cache.
D-051 exports carry ISO times (message `at`, eventDate/documentMetadata/exportedAt to Atlas).
v0.10.8 published 2026-12-14: D-052 no-code codebases (llm-d) get a clear error + Remove instead of
`list index out of range`; the busy/error overlay is no longer a drag region (it froze the window).
v0.10.9 published 2026-12-14: D-052b performance — parsed-index cache in `Store.index()` (treat the
index as read-only!), memoized level coverage, comparison names from meta.json, Settings → Codebases
draws at once, smoother panning (rAF camera, visible-only edge animation, no blur while moving).
v0.10.10 published 2026-12-18: D-053 chat context carries git history (`codeviz/githistory.py`, works
without Shell); in-app **Pull** (fast-forward only) + re-index + regenerate; URL-clone updates no longer
`--depth 1`. Timeline of milestones planned in docs/PLAN-timeline.md (main branch, ≤1 milestone/week).
v0.10.11 published 2026-12-18: D-054 timeline (`codeviz/timeline.py`, `GET /api/repos/{rid}/timeline`, Timeline
strip): weekly milestones measured from main-branch commits since the baseline (`meta.first_revision` recorded),
each written up by the model (D-054b: `POST /timeline/write`, `timeline-notes.json`, Rewrite). Next per
docs/PLAN-timeline.md: repair history lost to old `--depth 1` pulls, diagram as of a milestone, MCP/export.
v0.11.0 published 2026-12-18 (minor: Timeline): D-054c no raw commits (progress until the write-up exists,
then summary + Key PRs linked via `pr_url`), per-week `features` (several big updates, each with Ask),
Ask about a milestone attaches `about: {kind: "milestone"}` → `milestone_context()` (write-up, key commits'
messages + diffs, created files). NOTES_VERSION 2.
Atlas ships the local app intake of D-048 (Send to Atlas works; checked 2026-12-22 via /api/atlas/status). Next releases: patch bumps (0.11.1…).
Releases are signed + notarized when the Developer ID cert and the `codeviz` notarytool profile are in the
keychain (D-042); the app must never write inside its own bundle (signature).
License: MITNC-1.0 (`LICENSE`, SPDX `LicenseRef-MITNC-1.0`, set in pyproject + desktop/package.json; the
release bundles it as backend/LICENSE). Bundled third-party code keeps its own license (web/vendor/README.txt).
Tutorial site: `site/index.html` (plain HTML, one page per feature section), published to GitHub Pages
(https://ethanyanjiali.github.io/codeviz/) by `.github/workflows/pages.yml` on pushes touching `site/`.
README and site share the screenshots in `site/images/` (WebP, 1800 px wide, taken in headless Chrome at
1440×900 @2x from cached public-repo data: sglang, vllm, MFlashKV). When a feature's UI changes, update
its section and screenshot. Never show local paths, private repos or MCP server names in a screenshot.
Public-text rule: describe remote setups with open-source equivalents (cloud VM, Chromium/LLVM-sized
repo, devpi/Artifactory) — never a specific company's internal tools or hosts.

**2026-12-09 — v0.7.0 published (GitHub release; in-app updates work from here on).** docs/PLAN-0.7.md, D-025..D-027.
- Repo-wide chat (Ask) that follows the current view; Code tab; code browser + Diagram | Code toggle;
  chat agent capabilities (web / MCP / shell) per provider; plugin protocol 1.1; vendored front-end libs.
- Backward compatibility is now a standing rule (D-027): old levels/indexes/chats/plugins keep working.
- 69 Python tests + 7 node tests. Verified live: Code tab + browser on SGLang's existing (pre-0.7)
  diagram; repo chat with view context and WebSearch/WebFetch on the Claude subscription.
- Not yet live-tested: Codex/Grok/Antigravity with capabilities on; the desktop app build.
- Follow-up (D-028): Explain → code links, highlighted ranges, Ask shows the view, Where it lives,
  group-by-component tree, Not in diagram filter, file → owner chain + Show in diagram. 72 tests.
- Follow-up (D-029): level generation records code locators (interfaces + key_code), verified into
  meta.code_refs; Code tab redesigned around described items (Start reading here / Inside <part> /
  collapsed Files) with an on-demand AI code guide for older levels and the repo. 78 tests. Verified
  live: guide on SGLang Scheduler (Claude subscription, 12 s, 8/8 picks resolved). A freshly
  generated level with key_code hasn't been live-tested yet.
- Fix (after 0.7.0): "Pick key code" jobs are tracked outside the panel (`guideJobs`), so leaving the
  part and returning mid-job shows it still running and renders results when done.

**2026-12-09 — in-app updates (D-023) + clone error cards (D-024), shipped in 0.7.0.**
- Settings → Updates; verified a real self-update (local 0.5.9 build → GitHub v0.6.0).
- Clone failures show cause + fix + raw output; git never prompts. 56 Python tests + 7 node tests.
- Fixed while testing: a local `upd` helper in the init code shadowed the update state.

**2026-12-09 — v0.6.0 published: local agent CLIs as providers (D-021), bundled uv (D-022).**
- New presets: ChatGPT plan (Codex CLI), Google account (Antigravity CLI), Grok (Grok Build CLI),
  via `codeviz/llm/agent_cli.py`. Each verified live on a tiny repo (structured Level + chat);
  a full SGLang dive with them is still untested. 43 offline tests pass.
- Release builds now bundle uv (D-022): v0.5.0 quit on Macs without uv. v0.6.0 zip built and
  verified in a clean environment (no uv, no Python, empty data folder). Published as v0.6.0.
- Versioning: patch bumps by default (0.6.1, …); a minor bump when new features are big enough.

**2026-12-09 — v0.5.0 published (D-019, D-020).**
- Plugins: "Download agent guide" / "Copy prompt for an agent". Appearance buttons fixed.
- Release build bundles the backend (`cd desktop && npm run release`), verified standalone from a
  scratch folder (bundled backend + venv in user data). Published as a GitHub Release.
- Releasing: bump `desktop/package.json` version, `npm run release` (signs + notarizes, D-042; needs the
  Developer ID cert and the `codeviz` notarytool profile in the keychain), then
  `gh release create v<version> desktop/dist/Codeviz-<version>-mac-arm64.zip`.
- 30 offline tests pass.

**2026-12-08 — v0.5: custom data location / iCloud (D-018).**
- Settings → Storage: Use iCloud Drive / Choose folder… / Reset; move, copy or adopt existing data.
  29 offline tests (relocation modes, guards, iCloud placeholder download). UI checked in headless
  Chrome (Storage section renders; iCloud Drive detected on this Mac). The user's data has NOT been
  moved — that's their action. Phone viewer: not started; the data-folder JSON is its contract.

**2026-12-08 — v0.4: Settings page + provider plugins (D-016).**
- Settings (gear): per-codebase copyable open commands (URL scheme / CLI / agent instructions),
  Model form, Plugins (discover/Use/Reload/folder), Appearance. Codebases can be removed.
- Plugins: command plugins (codeviz-provider/1 stdin/stdout protocol) and Python plugins; templates
  in `examples/plugins/`. The example command plugin is installed in the app's plugins folder and
  was verified live (chat on SGLang, 12 s). 26 offline tests pass.
- Gotcha found: deleting a block of `web/index.html` removed `#levelMeta` and broke startup —
  check the browser console (`--enable-logging=stderr --v=0` with headless Chrome) after HTML edits.

**2026-12-08 — v0.3: outside neighbours (D-014), desktop app + integrations (D-015).**
- Dived levels show the parent's neighbours as "outside" entry/exit cards (verified live: SGLang ›
  Scheduler regenerated on the Claude subscription — API Frontend enters at Request Intake).
  Each level shows "Mapped by <model> · <time>".
- `/Applications/Codeviz.app` built, installed and verified: backend starts via uv, discovery file
  written, `/api/health` OK, cached data imported, and `uv run codeviz open repos/sglang --path
  scheduler --select intake` drove the running app (POST /api/open → level requests in backend.log).
  The Electron window itself was not screenshot-verified from the agent (no window capture used).
- 22 offline tests pass. Headless-Chrome checks: force dark with `--blink-settings=preferredColorScheme=0`.

**2026-12-08 — v0.2: UX redesign (D-011) + chat (D-012).**
- UI is now one zoomable diagram (dark glass style) with a side panel: Explain tab + Chat tab
  (agent with the selected part as context); dive buttons open a part's own diagram; levels are
  generated on demand and cached. Removed: flows, Ask, Structure graph, code refs, overview text.
- **Verified live on the Claude subscription** (Claude Code, `claude-opus-5-5`, auth "Claude
  subscription"): dive into SGLang › Scheduler (48 s, 8 grounded sub-parts) and one Chat turn on
  Batch Selection Policy (33 s, 9 read-only tool calls, accurate answer with file:line refs).
  This found and fixed the `inline_schema` title bug (D-012).
- SGLang's top level was converted from the v0.1 Opus overview by a one-off script (not in the
  repo); regenerate it with force to get native taglines/labels. The old `overviews/` folder under
  `.codeviz-data/repos/sglang-*/` is obsolete data from v0.1.
- Light/dark themes with a top-bar toggle (D-013); edge labels are sized and placed by dagre.
- 20 offline tests pass; UI checked via headless Chrome (force dark with `--blink-settings=preferredColorScheme=0`; headless defaults to light) (top level, selection, dive, chat views).
- Not verified live since the redesign: the Anthropic API and OpenAI-compatible providers' `chat`
  (unit-tested only), and repo add through the new UI with a git URL.
- Next candidates:
  1. Stream chat replies token-by-token (SSE) instead of job polling; cancel button.
  2. "Regenerate this level" control (backend supports `force`); show a level's model/date.
  3. More panel buttons (user wants a button group): e.g. trace a flow through this part's
     diagram, show sub-parts inline.
  4. Chat: reuse Claude Code sessions (`--resume`) to avoid re-reading code each turn.
  5. Better entry-point detection for non-Python; optional tree-sitter parsers.
- Known limitations: regex indexing misses some symbols/imports; job state is in-memory (results
  persist); no auth — bind to localhost only; chat agent is read-only by design.
