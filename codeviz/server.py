"""FastAPI app: thin HTTP layer wiring sources -> indexer -> store, and explain tasks -> jobs.

Routes: presets/models (provider), repos (add = clone+index job), level (zoomable diagram,
one per path, generated on demand), chat (conversation about a selected part), jobs.

`create_app(store, jobs, provider_factory)` takes its collaborators as arguments
so tests can inject a temp Store and a FakeProvider factory.
Run: `uv run codeviz` (see codeviz/__main__.py) or `uv run uvicorn codeviz.server:app`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .explain import Level, Part, chat_turn, generate_code_guide, generate_level
from .explain.tasks import neighbours
from . import atlas, export, kb, walkthrough
from .llm.usage import track as track_usage
from . import remote_code
from .explain.repo_tools import TOOL_SPECS, RepoTools
from .compare import MAX_REPOS as MAX_COMPARE, Comparison, codebase_keys, compare_chat_turn, remote_mode, external_index, snapshot, generate_comparison, needs_import_paths, relation
from .indexer import INDEXER_VERSION, analyze_repo, code_highlights, level_coverage, modules_in_scope
from .indexer.fs import Budget, vcs_revision
from .jobs import JobManager
from .llm import PRESETS, Provider, ProviderConfig, make_provider
from .llm.providers import caps, mcp_allowlist
from .llm.plugin_guide import build_guide, write_guide
from .llm.plugins import as_dicts as plugin_dicts
from .llm.plugins import default_plugin_dirs, discover, make_plugin_provider
from .settings import AppSettings, describe_folder
from .codebrowse import (BrowseError, code_refs, definitions, resolve_locator, file_owners, file_tree, owner_chain, read_file,
                         resolve_names, search)
from .sources import clone_name, is_git_url, normalize_git_url, resolve_source
from .store import Store, repo_id_for
from .errors import UserError
from .githistory import pull as git_pull, pull_status
from .timeline import TIMELINE_VERSION, build as build_timeline, milestone_context, milestone_sig, write_milestones
from .remote import FEATURES, OPEN_PATHS, PROTOCOL, TOKEN_HEADER, RemoteConfig, TokenGate

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class CompareMember(BaseModel):
    """A codebase on another machine (D-035): its snapshot, fetched by the app from that machine."""
    backend: str                   # the app's id for that machine
    repo: str                      # its repo id there
    host: str                      # shown to the user and the AI ("devbox")
    snapshot: dict


class CompareIn(BaseModel):
    repos: list[str] = []          # repo ids on this backend; with `members`, see `order`
    members: list[CompareMember] = []   # codebases on other machines (cross-machine comparison)
    order: list[str] = []          # "local:<id>" / "<backend>:<id>" in display order (first = base)
    provider: "ProviderIn"
    refresh: bool = False


class KbToolIn(BaseModel):
    name: str
    args: dict = {}


class ExportIn(BaseModel):
    kind: str                      # "chat" | "comparison_chat" | "walkthrough"
    repo: str | None = None
    path: str = ""                 # chat: the part path ("" = whole codebase)
    archive: str | None = None     # a past conversation's id
    cid: str | None = None
    wid: str | None = None
    link_backend: str | None = None   # adds &backend=<this> to the "Open in Codeviz" link (dev-box codebases)


class AtlasSendIn(BaseModel):
    graph: str | None = None
    title: str
    filename: str
    mime: str
    text: str | None = None
    base64: str | None = None      # binary exports (PNG)
    kind: str = "export"
    meta: dict = {}


class CompareAccessIn(BaseModel):
    provider: "ProviderIn | None" = None


class CompareRelinkIn(BaseModel):
    key: str
    backend: str
    host: str | None = None


class CompareChatIn(BaseModel):
    provider: "ProviderIn"
    message: str
    row: str | None = None         # the matrix row the user has selected
    capabilities: dict = {}
    turn: str | None = None        # client's id for this turn; saved on both messages (D-046)


class KbAskIn(BaseModel):
    question: str
    component: str = ""            # a part path ("scheduler", "scheduler/batch"); "" = whole codebase
    provider: "ProviderIn | None" = None   # default: the first provider that works on this machine


class WalkParent(BaseModel):
    wid: str
    step: str


class WalkIn(BaseModel):
    provider: "ProviderIn"
    path: str = ""                 # diagram level the walkthrough is drawn on ("" = top level)
    question: str
    kind: str | None = None        # journey | feature | change; None = let the AI decide
    parent: WalkParent | None = None   # diving into a step of another walkthrough
    force: bool = False


class SuggestIn(BaseModel):
    provider: "ProviderIn"
    path: str = ""
    force: bool = False
    exclude: list[str] = []        # titles already shown ("Other ideas")


class KbWalkIn(BaseModel):
    question: str
    kind: str | None = None
    provider: "ProviderIn | None" = None


class RestoreIn(BaseModel):
    path: str = ""
    id: str


class McpServersIn(BaseModel):
    provider: "ProviderIn"
    refresh: bool = False


class ProviderIn(BaseModel):
    kind: str
    model: str
    base_url: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    effort: str | None = None
    plugin: str | None = None

    def config(self) -> ProviderConfig:
        return ProviderConfig(kind=self.kind, model=self.model, base_url=self.base_url or None,
                              api_key=self.api_key or None, api_key_env=self.api_key_env or None,
                              effort=self.effort or None, plugin=self.plugin or None)


class TimelineWriteIn(BaseModel):
    provider: ProviderIn
    force: bool = False


class RefreshIn(BaseModel):
    pull: bool | None = None       # None: pull only codebases cloned from a git URL (D-053)


class AddRepoIn(BaseModel):
    source: str
    include: list[str] = []
    include_tests: bool = False
    languages: list[str] = []
    update: bool = False


class DataLocationIn(BaseModel):
    path: str | None = None        # None / "" = back to the default location
    mode: str = "move"             # move | copy | use (adopt the data already in `path`)


class OpenIn(BaseModel):
    source: str                    # local path or git URL


class LevelIn(BaseModel):
    provider: ProviderIn
    path: str = ""
    force: bool = False


class ResolveIn(BaseModel):
    path: str = ""                 # part whose explanation mentions the names ("" = repo)
    names: list[str]


class GuideIn(BaseModel):
    provider: ProviderIn
    path: str = ""


class ChatIn(BaseModel):
    provider: ProviderIn
    path: str = ""                 # selected part's path ("frontend/tokenizer"); "" = whole repo
    view: str = ""                 # repo-wide chat: the diagram level the user is looking at
    capabilities: dict = {}        # chat agent: {"web", "mcp", "shell"} (D-026)
    message: str
    about: dict | None = None      # D-040c {"wid", "step"}: a walkthrough step; D-054c {"kind": "milestone", "id", "feature"}


def _ant_signed_in() -> bool:
    """Best effort: the Anthropic SDK can use an `ant auth login` profile instead of a key."""
    return bool(shutil.which("ant"))


def load_level(data: dict) -> Level:
    """Validate a stored level; tolerate records saved before `external_links` existed."""
    return Level.model_validate({"external_links": [], **data})


def create_app(store: Store, jobs: JobManager, clone_dir: str | Path,
               provider_factory: Callable[[ProviderConfig], Provider] = make_provider,
               plugin_dirs: list[Path] | None = None, settings: AppSettings | None = None,
               remote: RemoteConfig | None = None, gateway_factory: Callable | None = None,
               atlas_factory: Callable | None = None) -> FastAPI:
    """`remote` switches on remote mode (D-030): token on every request, source roots, approved
    providers only. None = local mode, unchanged."""
    app = FastAPI(title="codeviz")
    boot_id = uuid.uuid4().hex[:12]          # changes on every start: lets the UI tell restart from drop
    gate = TokenGate(remote.token_file) if remote else None

    if gate:
        @app.middleware("http")
        async def require_token(request: Request, call_next):
            if request.url.path not in OPEN_PATHS and not gate.allows(request.headers.get(TOKEN_HEADER)):
                return JSONResponse({"detail": "Not authorized for this Codeviz backend"}, status_code=401)
            return await call_next(request)

    @app.middleware("http")
    async def revalidate_ui(request: Request, call_next):
        """The UI's files change with every update. Without cache headers browsers (and the desktop
        app's web view) may reuse an old stylesheet or script for a while; `no-cache` makes them
        revalidate each load (cheap: ETag/Last-Modified, all local) (D-049b)."""
        resp = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.exception_handler(UserError)
    async def user_error(_request: Request, e: UserError):
        return JSONResponse({"detail": e.title, "error_info": e.to_info()}, status_code=400)

    def provider_cfg(p: "ProviderIn") -> ProviderConfig:
        """The request's provider, checked against the connection's approvals in remote mode."""
        if remote:
            remote.check_provider(p.kind, p.plugin, p.base_url, p.api_key)
        return p.config()

    plugin_dirs = list(plugin_dirs or [])
    if plugin_dirs:
        plugin_dirs[0].mkdir(parents=True, exist_ok=True)
    base_factory = provider_factory

    def provider_factory(cfg: ProviderConfig) -> Provider:   # noqa: F811 — adds plugin support
        if cfg.kind == "plugin":
            return make_plugin_provider(cfg, discover(plugin_dirs))
        return base_factory(cfg)

    def need_repo(rid: str) -> None:
        try:
            ok = store.has_repo(rid)
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(404, f"Unknown repo {rid}")

    def provider_meta(cfg: ProviderConfig) -> dict:
        return {"provider": cfg.kind, "model": cfg.model, "base_url": cfg.base_url}

    # ---- providers
    @app.get("/api/presets")
    def presets():
        builtin = [{**p, "key_present": bool(p.get("api_key_env") and os.environ.get(p["api_key_env"]))}
                   for p in PRESETS]
        out = builtin + [p.preset() for p in discover(plugin_dirs) if not p.error]
        if remote:
            out = [p for p in out if remote.preset_allowed(p)]
        return out

    # ---- settings: data location (D-018)
    def settings_view() -> dict:
        icloud = AppSettings.icloud_suggestion()
        return {"data_dir": str(store.root),
                "default_data_dir": str(settings.default_data_dir) if settings else None,
                "icloud_suggestion": str(icloud) if icloud else None,
                "clone_dir": str(clone_dir),
                "plugin_dirs": [str(d) for d in plugin_dirs],
                "configurable": settings is not None}

    @app.get("/api/settings")
    def get_settings():
        return settings_view()

    @app.get("/api/settings/inspect")
    def inspect_folder(path: str):
        """Describe a candidate data folder (does it already hold Codeviz data?)."""
        return describe_folder(Path(path).expanduser())

    @app.post("/api/settings/data-location")
    def set_data_location(body: DataLocationIn):
        if settings is None:
            raise HTTPException(400, "This server was started without a settings file.")
        if any(j.status in ("queued", "running") for j in jobs.jobs.values()):
            raise HTTPException(409, "Wait for running jobs (indexing, mapping, chat) to finish first.")
        target = Path(body.path).expanduser() if body.path else settings.default_data_dir
        if not target.is_absolute():
            raise HTTPException(400, "Choose an absolute folder path.")
        current = store.root.resolve()
        if target.resolve() == current:
            return settings_view()
        if current in target.resolve().parents:
            raise HTTPException(400, "The new location can't be inside the current data folder.")
        if body.mode not in ("move", "copy", "use"):
            raise HTTPException(400, "mode must be move, copy or use")
        info = describe_folder(target)
        if body.mode in ("move", "copy") and info["has_data"]:
            raise HTTPException(409, f"{target} already has Codeviz data ({info['codebases']} codebases). "
                                     "Use it instead, or pick an empty folder.")
        try:
            store.relocate(target, body.mode)
        except OSError as e:
            raise HTTPException(500, f"Couldn't {body.mode} the data: {e}") from e
        settings.set_data_dir(target)
        running.clear()
        return settings_view()

    @app.get("/api/plugins/guide.md")
    def plugin_guide_download():
        """Self-contained instructions for an agent to build a plugin (download)."""
        md = build_guide(plugin_dirs[0] if plugin_dirs else Path("plugins"))
        return Response(md, media_type="text/markdown",
                        headers={"Content-Disposition": 'attachment; filename="codeviz-plugin-guide.md"'})

    @app.post("/api/plugins/guide")
    def plugin_guide_write():
        """Write the guide into the plugins folder (for a copy-paste agent prompt)."""
        if not plugin_dirs:
            raise HTTPException(400, "No plugins folder configured.")
        return {"path": str(write_guide(plugin_dirs[0]))}

    @app.get("/api/plugins")
    def plugins():
        """Installed provider plugins (broken ones included, with `error`) and where they live."""
        return {"dirs": [str(d) for d in plugin_dirs], "plugins": plugin_dicts(discover(plugin_dirs))}

    @app.post("/api/models")
    def models(p: ProviderIn):
        try:
            return {"models": provider_factory(p.config()).list_models()}
        except Exception as e:
            raise HTTPException(400, str(e)) from e

    # ---- repos
    @app.get("/api/repos")
    def repos():
        return store.list_repos()

    @app.post("/api/repos")
    def add_repo(body: AddRepoIn):
        if remote:
            remote.check_source(body.source)        # fail fast, before a job exists

        def work(emit):
            path = remote.check_source(body.source) if remote else resolve_source(body.source, clone_dir, emit, update=body.update)
            emit(f"Indexing {path} …")
            budget = (Budget(remote.max_entries, remote.scan_seconds, progress=emit) if remote
                      else Budget(progress=emit))
            index = analyze_repo(str(path), include_tests=body.include_tests,
                                 include=body.include or None, languages=body.languages or None, budget=budget)
            emit(f"Indexed {index['stats']['modules']:,} files, {index['stats']['loc']:,} lines "
                 f"({', '.join(index['languages'])}).")
            rid = store.save_repo({"source": body.source, "options": index["options"]}, index)
            return {"repo_id": rid}
        return jobs.submit("index", f"Index {body.source}", work).to_dict()

    @app.get("/api/health")
    def health():
        """Liveness + identity check for integrations (see docs/INTEGRATION.md). In remote mode this
        is the only route open without the token: protocol + features for the connect check."""
        return {"ok": True, "app": "codeviz", "api": 1, "mode": "remote" if remote else "local",
                "protocol": PROTOCOL, "features": FEATURES, "boot_id": boot_id}

    @app.get("/api/connection")
    def connection():
        """Where this backend runs and what it may do (the UI adapts: roots, browse-only)."""
        if not remote:
            return {"mode": "local"}
        import socket
        return {"mode": "remote", "host": socket.gethostname(), **remote.describe()}

    @app.post("/api/open")
    def open_repo(body: OpenIn):
        """Open a codebase by path or git URL: returns the repo id at once if it is already
        indexed, otherwise an indexing job (poll /api/jobs/{id}; its result has repo_id)."""
        src = body.source.strip()
        if remote:
            local = remote.check_source(src)
            rid = repo_id_for(str(local))
            if store.has_repo(rid):
                return {"status": "done", "cached": True, "result": {"repo_id": rid}}
            return add_repo(AddRepoIn(source=str(local)))
        if is_git_url(src):
            local = Path(clone_dir) / clone_name(normalize_git_url(src))
        else:
            local = Path(src).expanduser()
            if not local.is_dir():
                raise HTTPException(404, f"Not a directory or git URL: {src}")
        if local.is_dir():
            rid = repo_id_for(str(local))
            if store.has_repo(rid):
                return {"status": "done", "cached": True, "result": {"repo_id": rid}}
        return add_repo(AddRepoIn(source=src))

    @app.delete("/api/repos/{rid}")
    def remove_repo(rid: str):
        need_repo(rid)
        store.delete_repo(rid)
        return {"ok": True}

    @app.get("/api/repos/{rid}")
    def repo(rid: str):
        need_repo(rid)
        idx = store.index(rid)
        return {**store.meta(rid), "python_packages": idx["python_packages"],
                "available_python_packages": idx["available_python_packages"]}

    def resolve_chain(rid: str, path: str) -> list[Part]:
        """Parts from the top level down to the part named by `path` (each parent level must exist)."""
        chain: list[Part] = []
        level_path = ""
        for pid in [x for x in path.strip("/").split("/") if x]:
            rec = store.get_level(rid, level_path)
            part = rec and next((p for p in rec["result"]["parts"] if p["id"] == pid), None)
            if not part:
                raise HTTPException(404, f"Unknown part '{pid}' at '{level_path or 'top level'}'")
            chain.append(Part.model_validate(part))
            level_path = f"{level_path}/{pid}".strip("/")
        return chain

    running: dict[tuple[str, str], str] = {}   # (repo, level path) -> job id, to dedupe double clicks

    # ---- diagram levels
    coverage_memo: dict[tuple, dict] = {}       # GET level coverage, keyed by index + level

    @app.get("/api/repos/{rid}/level")
    def get_level(rid: str, path: str = "", version: str = ""):
        need_repo(rid)
        rec = store.get_level_version(rid, path, version) if version else store.get_level(rid, path)
        if not rec:
            raise HTTPException(404, "level not generated yet" if not version else "no such version")
        # Coverage against the CURRENT index (D-037): after a re-index, a diagram that leaves out
        # newly found code says so. Older levels have none stored; newer keep theirs as
        # `coverage_at_generation`. Cheap; not saved.
        try:
            parts = [p.get("packages") or [] for p in rec["result"].get("parts", [])]
            chain = resolve_chain(rid, path) if path else []
            scope_pkgs = tuple(chain[-1].packages) if chain else None
            ck = (rid, store.index_key(rid), scope_pkgs, tuple(map(tuple, parts)))
            if (cov := coverage_memo.get(ck)) is None:       # ~0.1-0.2 s on a big codebase (D-052b)
                index = store.index(rid)
                scope = modules_in_scope(index, list(scope_pkgs)) if chain else None
                cov = level_coverage(index, parts, scope)
                if len(coverage_memo) > 200:
                    coverage_memo.clear()
                coverage_memo[ck] = cov
            gen = rec["meta"].get("coverage")
            rec = {**rec, "meta": {**rec["meta"], "coverage": cov,
                                   **({"coverage_at_generation": gen} if gen else {})}}
        except (HTTPException, KeyError, ValueError):
            pass
        return {**rec, **({"version": version} if version else {})}

    @app.get("/api/repos/{rid}/level/versions")
    def level_versions(rid: str, path: str = ""):
        """Earlier versions of a diagram level, kept when it is regenerated (D-036)."""
        need_repo(rid)
        return store.level_versions(rid, path)

    @app.get("/api/repos/{rid}/freshness")
    def freshness(rid: str):
        """Has the code moved on since it was indexed? (cheap: asks the VCS for the current revision)"""
        need_repo(rid)
        index = store.index(rid)
        now = vcs_revision(Path(index["repo"])) if Path(index["repo"]).is_dir() else None
        then = index.get("revision")
        version = index.get("indexer_version") or 1
        return {"indexed": then, "current": now, "indexed_at": store.meta(rid).get("indexed_at"),
                "changed": bool(now and then and now.get("id") != then.get("id")),
                # D-037: made by an older indexer (or before versions were recorded): re-index to
                # pick up what newer indexing rules find, even when the code itself is unchanged.
                "indexer_outdated": version < INDEXER_VERSION, "indexer_version": version,
                "current_indexer_version": INDEXER_VERSION, "files": index["stats"]["modules"],
                # D-053: any git checkout with an upstream branch, on this Mac or a dev box.
                **({"can_pull": bool(ps and ps["upstream"]), "branch": ps["branch"], "upstream": ps["upstream"]}
                   if (ps := pull_status(index["repo"])) else {"can_pull": False})}

    def measured_timeline(rid: str) -> tuple[dict, list[dict]]:
        """The measured timeline (D-054), cached until HEAD, the index or the top diagram changes,
        and the top-level parts it maps to."""
        index, meta = store.index(rid), store.meta(rid)
        repo = Path(index["repo"])
        top = store.get_level(rid, "")
        parts = (top or {}).get("result", {}).get("parts", [])
        head = vcs_revision(repo) if repo.is_dir() else None
        key = [TIMELINE_VERSION, (head or {}).get("id"), list(store.index_key(rid) or []),
               (top or {}).get("created_at"), meta.get("first_revision")]
        cache = store.root / "repos" / rid / "timeline.json"
        try:
            rec = json.loads(cache.read_text())
            if rec.get("key") == key:
                return rec["timeline"], parts
        except (OSError, ValueError):
            pass
        recorded = [(index.get("revision") or {}).get("id")] + [
            (v.get("revision") or {}).get("id") for v in store.level_versions(rid, "")]
        tl = build_timeline(repo, index, parts, meta, [r for r in recorded if r])
        tl["has_diagram"] = bool(top)
        store._write(cache, {"key": key, "timeline": tl})
        return tl, parts

    def timeline_notes(rid: str) -> dict:
        try:
            return json.loads((store.root / "repos" / rid / "timeline-notes.json").read_text())
        except (OSError, ValueError):
            return {}

    def with_notes(rid: str, tl: dict) -> dict:
        """Merge the AI write-ups (D-054b) into the measured milestones; `pending` = not written yet."""
        notes = timeline_notes(rid)
        ms = [{**m, **({"ai": notes[sig]} if (sig := milestone_sig(m)) in notes else {})}
              for m in tl.get("milestones", [])]
        return {**tl, "milestones": ms, "pending": sum(1 for m in ms if "ai" not in m)}

    def milestone_ask_context(rid: str, mid: str, feature) -> tuple[str, str]:
        tl, parts = measured_timeline(rid)
        m = next((x for x in with_notes(rid, tl)["milestones"] if x["id"] == mid), None)
        if not m:
            raise UserError("That milestone isn't in the timeline any more", "Open the timeline again.", kind="timeline")
        index = store.index(rid)
        return milestone_context(Path(index["repo"]), tl, m, index, {p["id"]: p["name"] for p in parts},
                                 int(feature) if isinstance(feature, (int, str)) and str(feature).isdigit() else None)

    @app.get("/api/repos/{rid}/timeline")
    def repo_timeline(rid: str):
        """How the codebase evolved since Codeviz first saw it: weekly milestones from the main
        branch's commits (D-054), with the model's write-ups where they exist (D-054b)."""
        need_repo(rid)
        return with_notes(rid, measured_timeline(rid)[0])

    @app.post("/api/repos/{rid}/timeline/write")
    def write_timeline(rid: str, body: TimelineWriteIn):
        """Have the model write up the milestones that have no write-up yet (all with `force`)."""
        need_repo(rid)
        cfg = provider_cfg(body.provider)

        def work(emit):
            tl, parts = measured_timeline(rid)
            notes = {} if body.force else timeline_notes(rid)
            pending = [m for m in tl.get("milestones", []) if milestone_sig(m) not in notes]
            if pending:
                provider = provider_factory(cfg)
                model = getattr(provider, "last_model", None) or cfg.model
                new = write_milestones(provider, tl, store.index(rid), parts, pending, emit,
                                       repo=Path(store.index(rid)["repo"]))
                model = getattr(provider, "last_model", None) or model
                notes.update({k: {**v, "model": model, "written_at": time.time()} for k, v in new.items()})
                store._write(store.root / "repos" / rid / "timeline-notes.json", notes)
            return with_notes(rid, tl)
        return jobs.submit("timeline", "Writing the timeline", work).to_dict()

    @app.post("/api/repos/{rid}/refresh")
    def refresh_repo(rid: str, body: RefreshIn | None = None):
        """Re-read the code (D-036), then re-index; diagrams are kept and the UI offers to regenerate
        the ones made from older code. Pulls first (fast-forward only, D-053) when `pull` is set, or
        by default for a codebase Codeviz cloned from a git URL on this Mac."""
        need_repo(rid)
        meta = store.meta(rid)
        want = body.pull if body and body.pull is not None else (not remote and is_git_url(meta.get("source") or ""))

        def work(emit):
            before = store.index(rid)
            pulled = None
            if want:
                emit(f"Pulling {before['repo_name']}…")
                pulled = git_pull(before["repo"], emit)
            emit(f"Re-indexing {before['repo_name']}…")
            after = reindex(rid, emit)
            b, a = (before.get("revision") or {}).get("id"), (after.get("revision") or {}).get("id")
            emit(f"Indexed {after['stats']['modules']:,} files.")
            return {"repo_id": rid, "before": b, "after": a, "changed": b != a or before["stats"] != after["stats"],
                    "files_before": before["stats"]["modules"], "files_after": after["stats"]["modules"],
                    "pulled": pulled}
        return jobs.submit("refresh", "Refreshing code", work).to_dict()

    def reattach_chats(rid: str, path: str, old_parts: list[dict], new_parts: list[dict], emit) -> None:
        """After a regenerate (D-037): a part whose id changed keeps its conversation — moved to the
        new part covering most of the same code. Unmatched ones stay readable as they are."""
        index = store.index(rid)
        new_ids = {p["id"] for p in new_parts}
        scopes = {p["id"]: modules_in_scope(index, p.get("packages") or []) for p in new_parts}
        prefix = f"{path}/" if path else ""
        for op in old_parts:
            if op["id"] in new_ids:
                continue
            old_path = prefix + op["id"]
            if not store.get_chat(rid, old_path)["messages"]:
                continue
            old_scope = modules_in_scope(index, op.get("packages") or [])
            best = max(new_parts, key=lambda p: len(scopes[p["id"]] & old_scope), default=None)
            if best and old_scope and len(scopes[best["id"]] & old_scope) >= 0.5 * len(old_scope):
                store.move_chat(rid, old_path, prefix + best["id"])
                emit(f"Moved the conversation about {op['name']} to {best['name']}.")

    def build_level(rid: str, path: str, chain: list[Part], parent: Level | None, cfg: ProviderConfig, emit) -> dict:
        """Generate, verify and save one diagram level (used by the level endpoint and comparisons)."""
        provider = provider_factory(cfg)
        previous = store.get_level(rid, path)
        level = generate_level(provider, store.index(rid), chain, emit, parent=parent)
        meta = {**provider_meta(cfg), "model": getattr(provider, "last_model", None) or cfg.model,
                "revision": store.index(rid).get("revision")}     # what code it describes (D-030)
        if chain:
            # The parent's neighbours of the dived part, for the UI's "outside" cards (D-014).
            nb = neighbours(chain[-1], parent)
            meta["externals"] = [{"id": p.id, "name": p.name, "tagline": p.tagline, "kind": p.kind,
                                  "index": parent.parts.index(p)} for p in nb.values()]
        index = store.index(rid)
        result, meta["code_refs"] = code_refs(
            index, level.model_dump(), lambda p: modules_in_scope(index, p.get("packages") or []))
        scope = modules_in_scope(index, chain[-1].packages) if chain else None
        meta["coverage"] = level_coverage(index, [p.packages for p in level.parts], scope)   # D-036
        saved = store.save_level(rid, path, meta, result)
        if previous:
            reattach_chats(rid, path, previous["result"].get("parts", []), result.get("parts", []), emit)
        return saved

    @app.post("/api/repos/{rid}/level")
    def make_level(rid: str, body: LevelIn):
        need_repo(rid)
        path = body.path.strip("/")
        if not body.force and (rec := store.get_level(rid, path)):
            return {"status": "done", "result": rec, "cached": True}
        if (jid := running.get((rid, path))) and (j := jobs.get(jid)) and j.status in ("queued", "running"):
            return j.to_dict()
        chain = resolve_chain(rid, path)
        if chain and not chain[-1].can_dive:
            raise HTTPException(400, f"'{chain[-1].name}' has no deeper level")
        parent = None
        if chain:
            parent_rec = store.get_level(rid, path.rpartition("/")[0])
            parent = load_level(parent_rec["result"])
        cfg = provider_cfg(body.provider)

        def work(emit):
            return build_level(rid, path, chain, parent, cfg, emit)
        job = jobs.submit("level", chain[-1].name if chain else "Top level", work)
        running[(rid, path)] = job.id
        return job.to_dict()

    def provider_traits(cfg: ProviderConfig) -> tuple[set, bool]:
        """(chat capabilities the provider supports, whether it can limit MCP to named servers)."""
        if cfg.kind == "plugin":
            info = next((p for p in discover(plugin_dirs) if p.id == cfg.plugin), None)
            return (set(info.capabilities) if info else set()), bool(info and info.mcp_allowlist)
        presets = [p for p in PRESETS if p["kind"] == cfg.kind]
        return ({c for p in presets for c in p.get("capabilities", [])},
                any(p.get("mcp_allowlist") for p in presets))

    def effective_caps(cfg: ProviderConfig, requested: dict) -> dict:
        """What the user asked for, limited to what this provider supports (D-026) and, on a
        remote backend, to the connection's ceiling (never shell; D-030). MCP servers (D-032):
        the user's pick, narrowed by the connection's server list; a provider that can't limit
        servers gets no MCP at all when a list applies (fail closed)."""
        allow = mcp_allowlist(requested)
        picked_groups = [str(g) for g in (requested or {}).get("command_groups") or []]
        if remote:
            requested = {k: v for k, v in caps(requested).items() if k in remote.caps}
            if remote.mcp_servers is not None:
                allow = list(remote.mcp_servers) if allow is None else [x for x in allow if x in remote.mcp_servers]
        supported, can_limit = provider_traits(cfg)
        out = {k: v and k in supported for k, v in caps(requested).items()}
        if out["mcp"] and allow is not None:
            if can_limit and allow:
                out["mcp_servers"] = allow
            else:
                out["mcp"] = False
        # Read-only command groups (D-035): only ones the plugin declares, the user picked and (on a
        # dev box) the connection allows; never implied by shell.
        declared = {g["id"] for g in plugin_groups(cfg)}
        groups = [g for g in picked_groups if g in declared and (not remote or g in remote.command_groups)]
        if groups:
            out["command_groups"] = groups
        return out

    def plugin_groups(cfg: ProviderConfig) -> list[dict]:
        if cfg.kind != "plugin":
            return []
        info = next((p for p in discover(plugin_dirs) if p.id == cfg.plugin), None)
        return list(info.command_groups) if info else []

    def provider_available(cfg: ProviderConfig) -> str | None:
        """Why this provider can't run here, or None (D-035: cross-machine comparisons need an AI
        agent on this machine)."""
        if cfg.kind == "plugin":
            info = next((p for p in discover(plugin_dirs) if p.id == cfg.plugin), None)
            return None if info and not info.error else f"plugin '{cfg.plugin}' isn't installed here"
        preset = next((p for p in PRESETS if p["kind"] == cfg.kind), None)
        if preset and preset.get("cli"):
            exe = {"claude_code": "claude", "codex_cli": "codex", "antigravity_cli": "agy", "grok_cli": "grok"}.get(cfg.kind)
            return None if exe and shutil.which(exe) else f"the `{exe}` CLI isn't installed here"
        if cfg.kind in ("anthropic", "openai_compat"):
            env = cfg.api_key_env or (preset or {}).get("api_key_env")
            ok = cfg.api_key or (env and os.environ.get(env)) or cfg.kind == "openai_compat" or _ant_signed_in()
            return None if ok else "no API key or sign-in is set up here"
        return None

    mcp_cache: dict[str, tuple[float, dict]] = {}

    @app.post("/api/mcp-servers")
    def mcp_servers(body: "McpServersIn"):
        """Which MCP servers the chat agent would load with this provider (D-032), so the user can
        see what the MCP switch turns on and pick some. Cached for 5 minutes (listing can start
        and health-check every server)."""
        cfg = provider_cfg(body.provider)
        supported, can_limit = provider_traits(cfg)
        key = f"{cfg.kind}:{cfg.plugin or ''}:{cfg.base_url or ''}"
        hit = mcp_cache.get(key)
        if hit and not body.refresh and time.time() - hit[0] < 300:
            return hit[1]
        servers = provider_factory(cfg).list_mcp_servers() if "mcp" in supported else None
        ceiling = remote.mcp_servers if remote else None
        usable = [x for x in servers or [] if x.get("usable", True) and (ceiling is None or x["name"] in ceiling)]
        out = {"supported": "mcp" in supported, "can_limit": can_limit, "listed": servers is not None,
               "servers": servers or [], "ceiling": ceiling, "usable": len(usable)}
        mcp_cache[key] = (time.time(), out)
        return out

    # ---- comparisons (D-034)
    def reindex(rid: str, emit) -> dict:
        """Re-index a codebase in place (same id), e.g. when its index predates a field."""
        old = store.index(rid)
        opts = {k: v for k, v in (old.get("options") or {}).items() if k in ("include_tests", "include", "languages")}
        budget = (Budget(remote.max_entries, remote.scan_seconds, progress=emit) if remote else Budget(progress=emit))
        index = analyze_repo(old["repo"], budget=budget, **opts)
        store.save_repo({**store.meta(rid), "options": index["options"]}, index)
        return index

    def comparison_view(rec: dict) -> dict:
        """A stored comparison plus what the UI needs: each codebase's name and whether its top
        level changed since (stale)."""
        repos = []
        ids = rec["meta"]["repos"]
        members = rec["meta"].get("members") or [{"backend": "local", "repo": r} for r in ids]
        local_name = lambda r: ((store.meta(r) or {}).get("repo_name") or r) if store.has_repo(r) else r  # meta, not the index
        names = [(m.get("name") or local_name(m["repo"])) if m["backend"] != "local" else local_name(m["repo"])
                 for m in members]
        keys = codebase_keys([{"repo_name": n} for n in names])      # how chat answers tag files
        for m, name, key, gen in zip(members, names, keys, rec["meta"].get("levels_at") or [None] * len(ids), strict=False):
            if m["backend"] != "local":       # on another machine (D-035): known only by its snapshot
                repos.append({"id": m["repo"], "backend": m["backend"], "host": m.get("host"), "name": name,
                              "key": key, "missing": False, "parts": m.get("parts") or {}, "stale": False,
                              "external": True})
                continue
            rid = m["repo"]
            ok = store.has_repo(rid)
            top = store.get_level(rid, "") if ok else None
            repos.append({"id": rid, "backend": "local", "name": name, "key": key, "missing": not ok,
                          "parts": {p["id"]: p["name"] for p in (top["result"]["parts"] if top else [])},
                          "stale": bool(top and gen and top["meta"].get("created_at") != gen)})
        return {**rec, "repos": repos, "stale": any(r["stale"] for r in repos),
                "cross_machine": any(r.get("external") for r in repos)}

    @app.get("/api/repos/{rid}/snapshot")
    def repo_snapshot(rid: str):
        """Summary + code structure (no file contents) for a comparison on another machine (D-035)."""
        need_repo(rid)
        index = store.index(rid)
        return snapshot(index, store.get_level(rid, ""))

    @app.get("/api/comparisons")
    def list_comparisons():
        out = []
        for c in store.list_comparisons():
            members = c.get("members") or [{"backend": "local", "repo": r} for r in c["repos"]]
            # Names from meta.json, not the index: parsing two 20 MB indexes just for their names
            # kept the Recent conversations menu on "Loading…" (D-052b).
            out.append({**c, "names": [m.get("name") or m["repo"] if m["backend"] != "local" else
                                       ((store.meta(m["repo"]) or {}).get("repo_name") or m["repo"])
                                       if store.has_repo(m["repo"]) else m["repo"]
                                       for m in members]})
        return out

    @app.post("/api/comparisons")
    def make_comparison(body: CompareIn):
        local_ids = list(dict.fromkeys(body.repos))
        members = body.members
        keys = ([f"local:{r}" for r in local_ids] + [f"{m.backend}:{m.repo}" for m in members])
        order = [k for k in body.order if k in keys] + [k for k in keys if k not in body.order]
        if not 2 <= len(order) <= MAX_COMPARE:
            raise HTTPException(400, f"Pick 2 to {MAX_COMPARE} codebases")
        for rid in local_ids:
            need_repo(rid)
        cfg = provider_cfg(body.provider)
        if members:
            for m in members:
                if not (m.snapshot.get("level") and m.snapshot.get("modules") is not None):
                    raise HTTPException(400, f"{m.host} sent no diagram for {m.repo}; open it there first")
            why = provider_available(cfg)
            if why:
                raise UserError("No AI agent available on this Mac",
                                f"Comparing codebases on different machines runs on this Mac, from summaries — but {why}. "
                                "Pick a provider that works here in Settings → Model (This Mac).", kind="provider")
        # Local-only comparisons keep the ids they always had (D-034).
        cid = store.comparison_id([k.split(":", 1)[1] if k.startswith("local:") else k for k in order])
        if not body.refresh and (rec := store.get_comparison(cid)):
            return {"status": "done", "result": comparison_view(rec), "cached": True}
        if (jid := running.get(("compare", cid))) and (j := jobs.get(jid)) and j.status in ("queued", "running"):
            return j.to_dict()
        by_key = {f"{m.backend}:{m.repo}": m for m in members}

        def work(emit):
            indexes, levels, levels_at, slots = [], [], [], []
            for k in order:
                if k.startswith("local:"):
                    rid = k.split(":", 1)[1]
                    index = store.index(rid)
                    if needs_import_paths(index):
                        emit(f"Re-indexing {index['repo_name']} (comparisons need full import paths)…")
                        index = reindex(rid, emit)
                    rec = store.get_level(rid, "")
                    if rec is None:
                        emit(f"{index['repo_name']} has no diagram yet; generating its top level…")
                        rec = build_level(rid, "", [], None, cfg, emit)
                    slots.append({"backend": "local", "repo": rid})
                else:
                    m = by_key[k]
                    index, rec = external_index(m.snapshot, m.host), m.snapshot["level"]
                    slots.append({"backend": m.backend, "repo": m.repo, "host": m.host, "name": index["repo_name"],
                                  "parts": {p["id"]: p["name"] for p in rec["result"]["parts"]}})
                indexes.append(index)
                levels.append(load_level(rec["result"]))
                levels_at.append(rec["meta"].get("created_at"))
            emit("Measuring how the codebases relate…")
            rel = relation(indexes, levels)
            provider = provider_factory(cfg)
            comp, refs = generate_comparison(provider, indexes, levels, rel, emit)
            meta = {**provider_meta(cfg), "model": getattr(provider, "last_model", None) or cfg.model,
                    "repos": [s_["repo"] for s_ in slots], "members": slots, "levels_at": levels_at}
            return comparison_view(store.save_comparison(cid, meta, rel, comp.model_dump(), refs))
        job = jobs.submit("compare", "Comparison", work)
        running[("compare", cid)] = job.id
        return job.to_dict()

    def need_comparison(cid: str) -> dict:
        try:
            rec = store.get_comparison(cid)
        except ValueError:
            rec = None
        if not rec:
            raise HTTPException(404, "Unknown comparison")
        return rec

    @app.get("/api/comparisons/{cid}")
    def get_comparison(cid: str):
        return comparison_view(need_comparison(cid))

    @app.delete("/api/comparisons/{cid}")
    def delete_comparison(cid: str):
        need_comparison(cid)
        store.delete_comparison(cid)
        return {"ok": True}

    @app.get("/api/comparisons/{cid}/chat")
    def get_comparison_chat(cid: str):
        need_comparison(cid)
        return store.get_comparison_chat(cid)

    @app.delete("/api/comparisons/{cid}/chat")
    def reset_comparison_chat(cid: str):
        need_comparison(cid)
        store.archive_comparison_chat(cid)
        return {"ok": True}

    @app.get("/api/comparisons/{cid}/chat/archive")
    def comparison_chat_archive(cid: str, id: str = ""):
        need_comparison(cid)
        if not id:
            return store.comparison_chat_archive(cid)
        rec = store.get_archived_comparison_chat(cid, id)
        if rec is None:
            raise HTTPException(404, "no such conversation")
        return rec

    def cmp_members(rec: dict) -> list[dict]:
        return rec["meta"].get("members") or [{"backend": "local", "repo": r} for r in rec["meta"]["repos"]]

    def cmp_keys(members: list[dict]) -> list[str]:
        return codebase_keys([store.index(m["repo"]) if m["backend"] == "local" and store.has_repo(m["repo"]) else
                              {"repo_name": m.get("name") or m["repo"], "external": True} for m in members])

    @app.post("/api/comparisons/{cid}/access")
    def comparison_access(cid: str, body: CompareAccessIn):
        """Before (and between) chat turns: can the selected provider read each codebase's source,
        and if not, what fixes it (D-044)."""
        rec = need_comparison(cid)
        members = cmp_members(rec)
        keys = cmp_keys(members)
        mode = remote_mode(provider_factory(provider_cfg(body.provider))) if body.provider else "tools"
        acc, _ = remote_code.source_access(members, keys, mode, cid, gateway_factory or remote_code.gateway)
        return {"scope": cid, "members": [{"key": k, "name": m.get("name") or m["repo"], **acc[k]}
                                          for k, m in zip(keys, members, strict=False)]}

    @app.post("/api/comparisons/{cid}/relink")
    def comparison_relink(cid: str, body: CompareRelinkIn):
        """Point a dev-box codebase at a current connection (its old connection was removed and
        re-added under a new id). The box-side repo id is unchanged."""
        rec = need_comparison(cid)
        members = cmp_members(rec)
        keys = cmp_keys(members)
        if body.key not in keys:
            raise HTTPException(400, "No such codebase in this comparison")
        i = keys.index(body.key)
        if members[i]["backend"] == "local" or body.backend == "local":
            raise HTTPException(400, "Only dev-box codebases can be re-linked")
        members[i] = {**members[i], "backend": body.backend, **({"host": body.host} if body.host else {})}
        meta = {k: v for k, v in rec["meta"].items() if k not in ("id", "generated_at")}
        store.save_comparison(cid, {**meta, "members": members}, rec["relation"], rec["result"], rec["refs"])
        return {"ok": True}

    @app.post("/api/comparisons/{cid}/chat")
    def comparison_chat(cid: str, body: CompareChatIn):
        rec = need_comparison(cid)
        members = rec["meta"].get("members") or [{"backend": "local", "repo": r} for r in rec["meta"]["repos"]]
        missing = [m["repo"] for m in members if m["backend"] == "local" and not store.has_repo(m["repo"])]
        if missing:
            raise HTTPException(400, "A compared codebase was removed; rebuild the comparison")
        cfg = provider_cfg(body.provider)
        agent_caps = effective_caps(cfg, body.capabilities)
        turn = {"turn": body.turn[:64]} if body.turn else {}
        user_msg = {"role": "user", "content": body.message.strip(), **({"row": body.row} if body.row else {}), **turn,
                    "at": time.time()}                # when it was asked (D-051)
        history = [*store.get_comparison_chat(cid)["messages"], user_msg]
        comp = Comparison.model_validate(rec["result"])

        def work(emit):
            provider = provider_factory(cfg)
            emit, usage = track_usage(emit)          # D-050
            indexes = [store.index(m["repo"]) if m["backend"] == "local" else
                       {"repo_name": m.get("name") or m["repo"], "repo": "", "external": True, "host": m.get("host"),
                        "modules": {}, "stats": {"modules": 0}, "languages": []} for m in members]
            keys = codebase_keys(indexes)
            # Dev-box codebases: read their code through the desktop app's gateway when the box is
            # connected and shared with tools (D-043); otherwise the answer names the gap.
            rtools, missing = remote_code.resolve(members, keys, remote_mode(provider),
                                                  gateway_factory or remote_code.gateway, scope=cid)
            rids = {k: f"{m['backend']}/{m['repo']}" for k, m in zip(keys, members, strict=False) if m["backend"] != "local"}
            reply, access = compare_chat_turn(provider, indexes, comp, rec["relation"], body.row,
                                              [{"role": m["role"], "content": m["content"]} for m in history], emit,
                                              capabilities=agent_caps, remote=rtools, missing=missing, remote_ids=rids,
                                              scope=cid)
            used = [k for k, v in agent_caps.items() if v is True]
            msgs = [*history, {"role": "assistant", "content": reply, **turn, "tools_used": usage.summary(), "at": time.time(),
                               "model": getattr(provider, "last_model", None) or cfg.model,
                               **({"capabilities": used} if used else {}),
                               **({"access": access} if any(a != "local" for a in access.values()) else {})}]
            return store.save_comparison_chat(cid, msgs, provider_meta(cfg))
        return jobs.submit("chat", "Comparison", work).to_dict()

    # ---- export (D-048): documents built where the conversation lives; Atlas only from this Mac
    def chain_names(rid: str, path: str) -> list[str]:
        try:
            return [p.name for p in resolve_chain(rid, path)]
        except HTTPException:
            return [x for x in path.split("/") if x]

    def open_url(rid: str, path: str = "", sel: str = "", backend: str | None = None) -> str | None:
        src = (store.meta(rid) or {}).get("source") or store.index(rid).get("repo")
        if not src:
            return None
        q = urllib.parse.quote
        return (f"codeviz://open?source={q(src, safe='')}" + (f"&path={q(path, safe='/')}" if path else "")
                + (f"&sel={q(sel)}" if sel else "") + (f"&backend={q(backend)}" if backend else ""))

    def repo_info(rid: str) -> tuple[dict, str | None]:
        info = export.codebase_info(store.meta(rid) or {}, store.index(rid))
        return info, export.source_link_base(info.get("source"), info.get("revision"))

    @app.post("/api/export")
    def make_export(body: ExportIn):
        """A conversation or walkthrough as a Markdown document ({title, filename, mime, text, meta})."""
        if body.kind == "chat":
            need_repo(body.repo)
            rec = (store.get_archived_chat(body.repo, body.path, body.archive) if body.archive
                   else store.get_chat(body.repo, body.path))
            if not rec or not rec.get("messages"):
                raise HTTPException(404, "That conversation is empty")
            info, base = repo_info(body.repo)
            names = chain_names(body.repo, body.path)
            title = f"{info['name']}: {' › '.join(names)}" if names else f"{info['name']}: whole codebase"
            level, _, sel = body.path.rpartition("/")
            return export.conversation(title, [f"Conversation about {' › '.join(names) or 'the whole codebase'}"],
                                       rec["messages"], [info], "conversation", {None: base},
                                       chat_updated=(rec.get("meta") or {}).get("updated_at"),
                                       codeviz_url=
                                       (open_url(body.repo, level, sel, body.link_backend) if names
                                        else open_url(body.repo, backend=body.link_backend)))
        if body.kind == "comparison_chat":
            rec = need_comparison(body.cid)
            chat = (store.get_archived_comparison_chat(body.cid, body.archive) if body.archive
                    else store.get_comparison_chat(body.cid))
            if not chat or not chat.get("messages"):
                raise HTTPException(404, "That conversation is empty")
            members = cmp_members(rec)
            keys = cmp_keys(members)
            infos, bases = [], {}
            for k, m in zip(keys, members, strict=False):
                if m["backend"] == "local" and store.has_repo(m["repo"]):
                    info, base = repo_info(m["repo"])
                else:
                    info, base = {"name": m.get("name") or m["repo"], "source": None, "revision": None,
                                  "host": m.get("host")}, None
                infos.append({**info, "key": k})
                bases[k] = base
            title = "Comparison: " + " vs ".join(i["name"] for i in infos)
            return export.conversation(title, [rec["result"].get("headline", "")], chat["messages"], infos,
                                       "comparison", bases, None, {"comparison": body.cid},
                                       chat_updated=(chat.get("meta") or {}).get("updated_at"))
        if body.kind == "walkthrough":
            need_walk(body.repo, body.wid)
            rec = store.get_walkthrough(body.repo, body.wid)
            lvl = store.get_level(body.repo, rec["meta"].get("level_path", ""))
            names = {p["id"]: p["name"] for p in (lvl["result"]["parts"] if lvl else [])}
            info, base = repo_info(body.repo)
            wt = rec["result"]
            return export.walkthrough_doc(f"{info['name']}: {wt['title']}", walkthrough.markdown(wt, names), info, base,
                                          open_url(body.repo, backend=body.link_backend), {"walkthrough": body.wid},
                                          created=rec["meta"].get("created_at"))
        raise HTTPException(400, "Unknown export kind")

    def atlas_client():
        if remote:                     # a dev box's backend never talks to the Mac's Atlas
            raise HTTPException(404, "Atlas export runs on your Mac")
        return atlas_factory() if atlas_factory else atlas.AtlasClient()

    @app.get("/api/atlas/status")
    def atlas_status():
        try:
            return atlas_client().status()
        except atlas.AtlasError as e:
            return {"available": False, **e.to_dict()}

    @app.post("/api/atlas/send")
    def atlas_send(body: AtlasSendIn):
        item = body.model_dump()
        if body.base64 is not None:
            import base64 as b64
            try:
                item["data"] = b64.b64decode(body.base64, validate=True)
            except ValueError:
                raise HTTPException(400, "Bad image data") from None
        try:
            return {"ok": True, **atlas_client().send(item)}
        except atlas.AtlasError as e:
            raise UserError(e.title, e.hint, kind=f"atlas_{e.kind}") from None

    # ---- walkthroughs (D-040)
    def walk_level(rid: str, path: str, cfg: ProviderConfig | None, emit) -> tuple[Level, list[Part]]:
        """The diagram level a walkthrough is drawn on (generated first if it doesn't exist yet)."""
        chain = resolve_chain(rid, path) if path else []
        rec = store.get_level(rid, path)
        if rec is None:
            if cfg is None:
                raise UserError("That level has no diagram yet", "Open it in Codeviz first.", kind="level")
            emit(f"Mapping {chain[-1].name + chr(39) + 's' if chain else 'the'} diagram first (1/2)…")
            parent = load_level(store.get_level(rid, path.rpartition("/")[0])["result"]) if chain else None
            rec = build_level(rid, path, chain, parent, cfg, emit)
        return load_level(rec["result"]), chain

    def layout_provider(cfg: ProviderConfig):
        """The second (mechanical) walkthrough pass at low reasoning effort where supported."""
        if cfg.kind in ("claude_code", "codex_cli", "anthropic"):
            return provider_factory(dataclasses.replace(cfg, effort="low"))
        return None

    def parent_context(rid: str, parent: "WalkParent", sub_part_name: str) -> str:
        """For a walkthrough of one step's insides: where it enters and leaves."""
        prec = store.get_walkthrough(rid, parent.wid)
        if not prec:
            raise UserError("The parent walkthrough is gone", "", kind="walkthrough")
        steps = prec["result"]["steps"]
        idx = next((i for i, x in enumerate(steps) if x["id"] == parent.step), None)
        if idx is None:
            raise UserError("That step isn't in the parent walkthrough", "", kind="walkthrough")
        lvl = store.get_level(rid, prec["meta"].get("level_path", ""))
        names = {p["id"]: p["name"] for p in (lvl["result"]["parts"] if lvl else [])}
        st = steps[idx]
        prev, nxt = (steps[idx - 1] if idx else None), (steps[idx + 1] if idx + 1 < len(steps) else None)
        return (f"This walkthrough zooms into step {idx + 1} of “{prec['result']['title']}” on the level above: "
                f"{st['action']} — {st['detail']}\n"
                + (f"It enters {sub_part_name} from {names.get(prev['part'], prev['part'])} with: {prev['handoff'] or 'its output'}.\n" if prev else
                   f"It starts here: {prec['result']['trigger']}\n")
                + (f"It ends by handing “{st['handoff'] or 'the result'}” to {names.get(nxt['part'], nxt['part'])}.\n" if nxt else
                   f"It ends with: {prec['result']['outcome']}\n")
                + (("Already known from the level above (start from here; read only what you need to go deeper):\n"
                    + "\n".join(f"- {h['text']}" + (f" ({h['code']})" if h.get("code") else "") for h in st.get("trail", [])) + "\n")
                   if st.get("trail") else "")
                + f"Trace only what happens inside {sub_part_name}, using its sub-components.")

    @app.get("/api/repos/{rid}/walkthroughs")
    def list_walkthroughs(rid: str, path: str = ""):
        need_repo(rid)
        sug = store.get_suggestions(rid, path)
        lvl = store.get_level(rid, path)
        fresh = bool(sug and lvl and sug["meta"].get("level_at") == lvl["meta"].get("created_at"))
        return {"saved": [w for w in store.list_walkthroughs(rid) if w["level_path"] == path.strip("/")],
                "all": store.list_walkthroughs(rid), "suggestions": sug["items"] if fresh else None}

    @app.post("/api/repos/{rid}/walkthroughs/suggest")
    def suggest_walkthroughs(rid: str, body: SuggestIn):
        need_repo(rid)
        path = body.path.strip("/")
        lvl = store.get_level(rid, path)
        if not lvl:
            raise UserError("Map this level first", "", kind="level")
        sug = store.get_suggestions(rid, path)
        if sug and not body.force and sug["meta"].get("level_at") == lvl["meta"].get("created_at"):
            return {"status": "done", "result": sug, "cached": True}
        cfg = provider_cfg(body.provider)

        def work(emit):
            level, chain = walk_level(rid, path, None, emit)
            out = walkthrough.suggest(provider_factory(cfg), store.index(rid), level, chain, emit, exclude=body.exclude)
            return store.save_suggestions(rid, path, {"level_at": lvl["meta"].get("created_at")},
                                          [x.model_dump() for x in out.items])
        return jobs.submit("suggest", "Suggesting walkthroughs", work).to_dict()

    @app.post("/api/repos/{rid}/walkthroughs")
    def make_walkthrough(rid: str, body: WalkIn):
        need_repo(rid)
        if not body.question.strip():
            raise UserError("Describe the walkthrough", "e.g. “What happens to a chat request?”", kind="question")
        if body.kind and body.kind not in ("journey", "feature", "change"):
            raise HTTPException(400, "kind must be journey, feature or change")
        path = body.path.strip("/")
        parent = body.parent.model_dump() if body.parent else None
        wid = walkthrough.walkthrough_id(path, body.question, parent)
        if not body.force and (rec := store.get_walkthrough(rid, wid)):
            return {"status": "done", "result": rec, "cached": True}
        if (jid := running.get(("walk", rid, wid))) and (j := jobs.get(jid)) and j.status in ("queued", "running"):
            return j.to_dict()
        cfg = provider_cfg(body.provider)

        def work(emit):
            level, chain = walk_level(rid, path, cfg, emit)
            ctx = parent_context(rid, body.parent, chain[-1].name if chain else "") if body.parent else ""
            provider = provider_factory(cfg)
            index = store.index(rid)
            wt, refs = walkthrough.generate(provider, index, level, chain, body.question, body.kind, emit, ctx,
                                            layout_provider=layout_provider(cfg))
            lvl = store.get_level(rid, path)
            meta = {**provider_meta(cfg), "model": getattr(provider, "last_model", None) or cfg.model,
                    "question": body.question.strip(), "level_path": path, "parent": parent,
                    "revision": index.get("revision"), "level_at": lvl["meta"].get("created_at") if lvl else None}
            return store.save_walkthrough(rid, wid, meta, wt.model_dump(), refs)
        job = jobs.submit("walkthrough", body.question.strip()[:60], work)
        running[("walk", rid, wid)] = job.id
        return job.to_dict()

    def walk_step_context(rid: str, wid: str, step_id: str) -> tuple[str, str]:
        """(label, text) describing one walkthrough step for the chat agent (D-040c)."""
        try:
            rec = store.get_walkthrough(rid, wid)
        except ValueError:
            rec = None
        if not rec:
            raise UserError("That walkthrough is gone", "", kind="walkthrough")
        r = rec["result"]
        paths = [r["steps"]] + [r["steps"][: next((i for i, s in enumerate(r["steps"]) if s["id"] == b["at"]), 0) + 1] + b["steps"]
                                for b in r.get("branches", [])]
        for steps in paths:
            idx = next((i for i, s in enumerate(steps) if s["id"] == step_id), None)
            if idx is not None:
                break
        else:
            raise UserError("That step isn't in the walkthrough", "", kind="walkthrough")
        lvl = store.get_level(rid, rec["meta"].get("level_path", ""))
        names = {p["id"]: p["name"] for p in (lvl["result"]["parts"] if lvl else [])}
        refs = rec.get("refs") or {}
        where = lambda s: s.get("outside") and f"{s['outside']} (outside this codebase)" or names.get(s["part"], s["part"])  # noqa: E731
        loc = lambda c: f"{c} ({refs[c]['path']}:{refs[c]['line']})" if c in refs else c  # noqa: E731
        st = steps[idx]
        lines = [f"The user is asking about step {idx + 1} of the walkthrough “{r['title']}” ({r['kind']}): "
                 f"{r['trigger']} → {r['outcome']}.",
                 f"Step {idx + 1} — {where(st)}: {st['action']}", st["detail"]]
        if st.get("handoff"):
            lines.append(f"Hands off: {st['handoff']}")
        if st.get("code"):
            lines.append("Code: " + "; ".join(loc(c) for c in st["code"]))
        if st.get("trail"):
            lines.append("Call trail:\n" + "\n".join(f"- {h['text']}" + (f" — {loc(h['code'])}" if h.get("code") else "") for h in st["trail"]))
        if st.get("note"):
            lines.append(f"Note: {st['note']}")
        if idx:
            lines.append(f"Previous step: {where(steps[idx - 1])} — {steps[idx - 1]['action']}")
        if idx + 1 < len(steps):
            lines.append(f"Next step: {where(steps[idx + 1])} — {steps[idx + 1]['action']}")
        if r.get("conditions"):
            lines.append("Assumes: " + "; ".join(r["conditions"]))
        return f"step {idx + 1} of “{r['title']}”", "\n".join(lines)

    def need_walk(rid: str, wid: str) -> None:
        need_repo(rid)
        try:
            ok = store.get_walkthrough(rid, wid) is not None
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(404, "Unknown walkthrough")

    @app.get("/api/repos/{rid}/walkthroughs/{wid}")
    def get_walkthrough(rid: str, wid: str, version: str = ""):
        need_walk(rid, wid)
        rec = store.get_walkthrough_version(rid, wid, version) if version else store.get_walkthrough(rid, wid)
        if not rec:
            raise HTTPException(404, "no such version")
        return {**rec, **({"version": version} if version else {})}

    @app.get("/api/repos/{rid}/walkthroughs/{wid}/versions")
    def walkthrough_versions(rid: str, wid: str):
        need_walk(rid, wid)
        return store.walkthrough_versions(rid, wid)

    @app.delete("/api/repos/{rid}/walkthroughs/{wid}")
    def delete_walkthrough(rid: str, wid: str):
        need_walk(rid, wid)
        store.delete_walkthrough(rid, wid)
        return {"ok": True}

    # ---- knowledge API for other assistants (D-038): /api/kb/v1/...
    def default_provider_cfg() -> ProviderConfig:
        """The first provider (in preset order, approved ones only on a dev box) that can run here."""
        for p in presets():
            cfg = ProviderConfig(kind=p["kind"], model=p.get("model") or "default", base_url=p.get("base_url"),
                                 api_key_env=p.get("api_key_env"), effort=p.get("effort") or None, plugin=p.get("plugin"))
            if provider_available(cfg) is None:
                return cfg
        raise UserError("No AI provider available here",
                        "Answering questions about the code needs an AI provider on the machine that has the code. "
                        "Set one up in Codeviz (Settings → Model, or approve one for the dev box in Settings → Connections).",
                        kind="provider")

    def kb_chain(rid: str, component: str) -> list[dict]:
        path = component.strip("/")
        if not path:
            return []
        try:
            return [p.model_dump() for p in resolve_chain(rid, path)]
        except HTTPException as e:
            raise UserError("Unknown component", f"'{path}' isn't a component of this codebase's diagram. "
                            "Use the ids from codebase_overview (e.g. 'scheduler' or 'scheduler/batch').",
                            kind="component") from e

    @app.get("/api/kb/v1/codebases")
    def kb_codebases():
        out = []
        for m in store.list_repos():
            try:
                out.append(kb.card(store, m["id"]))
            except (OSError, ValueError, KeyError):
                continue
        return {"machine": "remote" if remote else "local", "codebases": out}

    @app.get("/api/kb/v1/codebases/{rid}/overview")
    def kb_overview(rid: str):
        need_repo(rid)
        return kb.overview(store, rid)

    @app.get("/api/kb/v1/codebases/{rid}/component")
    def kb_component(rid: str, path: str):
        need_repo(rid)
        chain = kb_chain(rid, path)
        if not chain:
            raise UserError("Give a component path", "e.g. 'scheduler'", kind="component")
        return kb.component(store, rid, path.strip("/"), chain)

    @app.post("/api/kb/v1/codebases/{rid}/ask")
    def kb_ask(rid: str, body: KbAskIn):
        """A specific question about the implementation: the chat agent reads the code and answers
        with file:line citations. Not saved in Codeviz (the asking assistant keeps the answer)."""
        need_repo(rid)
        if not body.question.strip():
            raise UserError("Ask a question", "", kind="question")
        chain_parts = kb_chain(rid, body.component)
        cfg = provider_cfg(body.provider) if body.provider else default_provider_cfg()
        top = store.get_level(rid, "")

        def work(emit):
            provider = provider_factory(cfg)
            chain = [Part.model_validate(p) for p in chain_parts]
            reply = chat_turn(provider, store.index(rid), chain,
                              [{"role": "user", "content": body.question.strip() + kb.ASK_NOTE}], emit,
                              overview=load_level(top["result"]) if top else None, capabilities={})
            index = store.index(rid)
            return {"codebase": rid, "name": index["repo_name"], "component": body.component.strip("/"),
                    "question": body.question.strip(), "answer": reply,
                    "model": getattr(provider, "last_model", None) or cfg.model, "provider": cfg.kind,
                    "revision": (index.get("revision") or {}).get("id"), "markdown": reply}
        return jobs.submit("kb-ask", "Question from another assistant", work).to_dict()

    @app.post("/api/kb/v1/codebases/{rid}/walkthrough")
    def kb_walkthrough(rid: str, body: KbWalkIn):
        """A walkthrough for another assistant (D-040): journey / feature tour / change plan as text.
        Not saved, like ask."""
        need_repo(rid)
        if not body.question.strip():
            raise UserError("Describe the walkthrough", "", kind="question")
        if not store.get_level(rid, ""):
            raise UserError("This codebase has no diagram yet", "Open it in Codeviz once so it gets mapped.", kind="level")
        cfg = provider_cfg(body.provider) if body.provider else default_provider_cfg()

        def work(emit):
            level, chain = walk_level(rid, "", None, emit)
            index = store.index(rid)
            wt, _ = walkthrough.generate(provider_factory(cfg), index, level, chain, body.question, body.kind, emit)
            names = {p.id: p.name for p in level.parts}
            data = wt.model_dump()
            return {"codebase": rid, "name": index["repo_name"], "walkthrough": data,
                    "revision": (index.get("revision") or {}).get("id"), "markdown": walkthrough.markdown(data, names)}
        return jobs.submit("kb-walkthrough", "Walkthrough for another assistant", work).to_dict()

    @app.get("/api/kb/v1/codebases/{rid}/walkthroughs")
    def kb_walkthroughs(rid: str, id: str = ""):
        """Saved walkthroughs (list), or one as text (`id`)."""
        need_repo(rid)
        if not id:
            items = [w for w in store.list_walkthroughs(rid) if not w["parent"]]
            md = "\n".join(f"- `{w['id']}` — {w['title']} ({w['kind']}, {w['steps']} steps)" for w in items) or "_None saved yet._"
            return {"walkthroughs": items, "markdown": md}
        need_walk(rid, id)
        rec = store.get_walkthrough(rid, id)
        lvl = store.get_level(rid, rec["meta"].get("level_path", ""))
        names = {p["id"]: p["name"] for p in (lvl["result"]["parts"] if lvl else [])}
        return {**rec, "markdown": walkthrough.markdown(rec["result"], names)}

    @app.get("/api/kb/v1/codebases/{rid}/search")
    def kb_search(rid: str, q: str):
        need_repo(rid)
        res = search(store.index(rid), q)
        hits = res["hits"][:60]
        md = "\n".join(f"- `{h['path']}:{h['line']}` {h['text']}" for h in hits) or "_No matches._"
        return {**res, "hits": hits, "markdown": f"Search for `{q}`:\n{md}" + ("\n_(more results not shown)_" if res.get("truncated") else "")}

    @app.get("/api/kb/v1/codebases/{rid}/file")
    def kb_file(rid: str, path: str, start: int = 1, end: int | None = None):
        need_repo(rid)
        try:
            return kb.read_lines(read_file(store.index(rid), path), start, end)
        except BrowseError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/api/kb/v1/codebases/{rid}/tool")
    def kb_tool(rid: str, body: KbToolIn):
        """The chat agent's read-only repo tools (list_dir, read_file, search, find_symbol), run here
        for an agent on another machine (D-043). Never the shell tool."""
        need_repo(rid)
        if body.name not in {t["name"] for t in TOOL_SPECS}:
            raise HTTPException(400, f"Unknown tool {body.name!r}")
        try:
            return {"text": RepoTools(store.index(rid), shell=False).run(body.name, body.args)}
        except (ValueError, KeyError, TypeError) as e:
            return {"text": f"Error: {e}"}

    @app.get("/api/kb/v1/codebases/{rid}/symbols")
    def kb_symbols(rid: str, name: str):
        need_repo(rid)
        defs = definitions(store.index(rid), name)[:20]
        md = "\n".join(f"- {d['kind']} `{d['name']}` at `{d['path']}:{d['line']}`" for d in defs) or "_Not found in the index._"
        return {"definitions": defs, "markdown": md}

    @app.get("/api/repos/{rid}/chats")
    def list_chats(rid: str):
        """Recent conversations (for the Recent chats menu): each with the names along its path
        (["Scheduler", "Batch Formation"]; [] = the whole-codebase chat). A part whose level is gone
        keeps its id as its name."""
        need_repo(rid)
        levels: dict[str, dict | None] = {}

        def names(path: str) -> tuple[list[str], bool]:
            out, lp, missing = [], "", False
            for pid in [p for p in path.split("/") if p]:
                if lp not in levels:
                    rec = store.get_level(rid, lp)
                    levels[lp] = {p["id"]: p["name"] for p in rec["result"]["parts"]} if rec else None
                name = (levels[lp] or {}).get(pid)
                missing = missing or name is None
                out.append(name or pid)
                lp = f"{lp}/{pid}" if lp else pid
            return out, missing

        out = []
        for c in store.list_chats(rid):
            n, missing = names(c["path"])
            out.append({**c, "names": n, "missing": missing,       # part gone after a regeneration
                        "view_names": names(c["view"])[0] if c["view"] else []})
        return out

    # ---- conversations about a selected part
    @app.get("/api/repos/{rid}/chat")
    def get_chat(rid: str, path: str):
        need_repo(rid)
        return store.get_chat(rid, path)

    @app.delete("/api/repos/{rid}/chat")
    def reset_chat(rid: str, path: str):
        """New conversation: the current one moves to Past conversations (D-037)."""
        need_repo(rid)
        return {"ok": True, "archived": store.archive_chat(rid, path)}

    @app.get("/api/repos/{rid}/chat/archive")
    def chat_archive(rid: str, path: str, id: str = ""):
        """Past conversations of a part (list), or one of them (`id`)."""
        need_repo(rid)
        if not id:
            return store.chat_archive(rid, path)
        rec = store.get_archived_chat(rid, path, id)
        if rec is None:
            raise HTTPException(404, "no such conversation")
        return rec

    @app.post("/api/repos/{rid}/chat/restore")
    def chat_restore(rid: str, body: "RestoreIn"):
        need_repo(rid)
        rec = store.restore_chat(rid, body.path, body.id)
        if rec is None:
            raise HTTPException(404, "no such conversation")
        return rec

    @app.post("/api/repos/{rid}/chat")
    def chat(rid: str, body: ChatIn):
        need_repo(rid)
        chain = resolve_chain(rid, body.path)        # [] = repo-wide conversation
        top = store.get_level(rid, "") if not chain else None
        overview = load_level(top["result"]) if top else None
        view_chain, view_level = [], None
        if not chain and body.view:
            try:
                view_chain = resolve_chain(rid, body.view)
            except HTTPException:
                view_chain = []                       # stale view (e.g. regenerated diagram): ignore
            rec = store.get_level(rid, body.view) if view_chain else None
            view_level = load_level(rec["result"]) if rec else None
        cfg = provider_cfg(body.provider)
        agent_caps = effective_caps(cfg, body.capabilities)
        user_msg = {"role": "user", "content": body.message.strip(), "at": time.time()}   # D-051
        if not chain and body.view:
            user_msg["view"] = body.view              # shown in the UI as "asked while viewing …"
        if body.about and body.about.get("kind") == "milestone":     # a timeline milestone (D-054c)
            label, ctx = milestone_ask_context(rid, str(body.about.get("id", "")), body.about.get("feature"))
            user_msg["about"], user_msg["context"] = label, ctx
        elif body.about:                              # a walkthrough step: its full content goes along
            label, ctx = walk_step_context(rid, str(body.about.get("wid", "")), str(body.about.get("step", "")))
            user_msg["about"], user_msg["context"] = label, ctx
        history = [*store.get_chat(rid, body.path)["messages"], user_msg]
        # The diagram the question is about (the part's level, or the view): its code revision
        # anchors "what changed since" in the chat's git history (D-053).
        dpath = (body.path.strip("/").rpartition("/")[0] if chain else (body.view or "").strip("/"))
        diagram_rev = ((store.get_level(rid, dpath) or {}).get("meta", {}).get("revision") or {}).get("id")

        def work(emit):
            provider = provider_factory(cfg)
            emit, usage = track_usage(emit)          # what the turn actually used (D-050)
            reply = chat_turn(provider, store.index(rid), chain,
                              [{"role": m["role"], "content": (f"<context>\n{m['context']}\n</context>\n\n" if m.get("context") else "")
                                + m["content"]} for m in history], emit,
                              overview=overview, view_chain=view_chain, view_level=view_level,
                              capabilities=agent_caps, diagram_rev=diagram_rev)
            model = getattr(provider, "last_model", None) or cfg.model
            used = [k for k, v in agent_caps.items() if v is True]
            if agent_caps.get("command_groups"):
                used.append("commands: " + ", ".join(agent_caps["command_groups"]))
            if agent_caps.get("mcp_servers"):
                used = [f"mcp: {', '.join(agent_caps['mcp_servers'])}" if k == "mcp" else k for k in used]
            rev = (store.index(rid).get("revision") or {}).get("id")
            lvl = store.get_level(rid, body.path.rpartition("/")[0] if body.path else (body.view or ""))
            msgs = [*history, {"role": "assistant", "content": reply, "model": model,
                               **({"capabilities": used} if used else {}),   # what was switched on
                               "tools_used": usage.summary(),               # what actually ran
                               "at": time.time(),                           # when it was answered (D-051)
                               # what the answer was about (D-037): code revision + diagram version
                               **({"revision": rev} if rev else {}),
                               **({"level_at": lvl["meta"].get("created_at")} if lvl else {})}]
            return store.save_chat(rid, body.path, msgs, provider_meta(cfg))
        title = chain[-1].name if chain else store.index(rid)["repo_name"]
        return jobs.submit("chat", title, work).to_dict()

    # ---- code views (PLAN-0.7 §4-6): key code, file tree, file, search, definitions
    def browse_index(rid: str) -> dict:
        need_repo(rid)
        index = store.index(rid)
        if not Path(index["repo"]).is_dir():
            raise HTTPException(404, f"The source folder is gone: {index['repo']}. Re-add the codebase "
                                     f"(or restore the folder) to browse its code.")
        return index

    @app.get("/api/repos/{rid}/code")
    def code(rid: str, path: str = ""):
        """Key code for a part (path) or the whole repo (path="")."""
        need_repo(rid)
        chain = resolve_chain(rid, path)
        if chain and not chain[-1].packages:
            return {"files": 0, "loc": 0, "entry_points": [], "central_files": [], "symbols": [],
                    "note": "This part isn't tied to specific packages, so there's no key code to list."}
        index = store.index(rid)
        out = code_highlights(index, chain[-1].packages if chain else None)
        out["start"], out["start_source"] = start_items(rid, path, chain)
        out["groups"] = code_groups(rid, path, index)
        return out

    def start_items(rid: str, path: str, chain: list[Part]) -> tuple[list[dict], str]:
        """Where to start reading (D-029): the part's own key_code from its diagram level, else a
        stored code guide. Each item: {name, why, path, line, end_line, kind}. Source says which."""
        if chain and chain[-1].explain.key_code:
            rec = store.get_level(rid, path.rpartition("/")[0]) or {}
            refs = (rec.get("meta") or {}).get("code_refs") or {}
            items = [{"name": k.name, "why": k.why, **refs[k.code]} for k in chain[-1].explain.key_code if k.code in refs]
            if items:
                return items, "diagram"
        guide = store.get_guide(rid, path)
        if guide:
            refs = guide.get("code_refs") or {}
            return [{"name": k["name"], "why": k["why"], **refs[k["code"]]}
                    for k in guide["result"].get("items", []) if k.get("code") in refs], "guide"
        return [], ""

    def code_groups(rid: str, path: str, index: dict) -> list[dict]:
        """What's inside, described: the parts of the level below `path` (the top level for the
        repo), each with its tagline and a few key classes/functions — AI-picked when the level has
        key_code, else documented symbols from the static index. [] if that level isn't generated."""
        rec = store.get_level(rid, path)
        if not rec:
            return []
        refs = (rec.get("meta") or {}).get("code_refs") or {}
        groups = []
        for p in rec["result"].get("parts", []):
            ex = p.get("explain") or {}
            items = [{"name": k["name"], "why": k["why"], **refs[k["code"]]}
                     for k in ex.get("key_code") or [] if k.get("code") in refs][:3]
            files = 0
            if p.get("packages"):
                hl = code_highlights(index, p["packages"], limit=3)
                files = hl["files"]
                if not items:
                    syms = sorted(hl["symbols"], key=lambda s: not s.get("doc"))[:3]
                    items = [{"name": s["name"], "why": s.get("doc", ""), "path": s["path"], "line": s["line"],
                              "end_line": s.get("end_line", s["line"]), "kind": s["kind"]} for s in syms]
            groups.append({"id": p["id"], "name": p["name"], "tagline": p.get("tagline", ""),
                           "kind": p.get("kind", "subsystem"), "can_dive": p.get("can_dive", False),
                           "files": files, "items": items})
        return groups

    @app.post("/api/repos/{rid}/guide")
    def make_guide(rid: str, body: GuideIn):
        """Ask the LLM where to start reading in a part / the repo (D-029); result in /code."""
        need_repo(rid)
        chain = resolve_chain(rid, body.path)
        cfg = provider_cfg(body.provider)

        def work(emit):
            index = store.index(rid)
            guide = generate_code_guide(provider_factory(cfg), index, chain, emit).model_dump()
            scope = modules_in_scope(index, chain[-1].packages) if chain and chain[-1].packages else None
            refs = {}
            for k in guide["items"]:
                hit = resolve_locator(index, k["code"], scope)
                if hit:
                    refs[k["code"]] = hit
            guide["items"] = [k for k in guide["items"] if k["code"] in refs]
            return store.save_guide(rid, body.path, provider_meta(cfg), guide, refs)
        return jobs.submit("guide", chain[-1].name if chain else "Whole codebase", work).to_dict()

    @app.get("/api/repos/{rid}/tree")
    def tree(rid: str, level: str = ""):
        """All files, each tagged with the part of diagram level `level` that owns it."""
        index = browse_index(rid)
        rec = store.get_level(rid, level)
        parts = rec["result"]["parts"] if rec else []
        out = file_tree(index, file_owners(index, parts) if parts else None)
        out["parts"] = [{"id": p["id"], "name": p["name"], "kind": p.get("kind", "subsystem")} for p in parts]
        out["repo"] = index["repo"]
        return out

    @app.get("/api/repos/{rid}/file")
    def file(rid: str, path: str):
        try:
            return read_file(browse_index(rid), path)
        except BrowseError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/repos/{rid}/search")
    def code_search(rid: str, q: str):
        return search(browse_index(rid), q)

    @app.post("/api/repos/{rid}/resolve")
    def resolve(rid: str, body: ResolveIn):
        """Code locations for names mentioned in an explanation (links in the Explain tab)."""
        index = browse_index(rid)
        chain = resolve_chain(rid, body.path)
        scope = modules_in_scope(index, chain[-1].packages) if chain and chain[-1].packages else None
        return resolve_names(index, body.names, scope)

    @app.get("/api/repos/{rid}/owner")
    def owner(rid: str, path: str):
        """Which diagram part owns a file, at every generated level (code → diagram)."""
        need_repo(rid)
        index = store.index(rid)
        levels: dict[str, dict] = {}
        level_path = ""
        while True:                                   # follow the owning part down while levels exist
            rec = store.get_level(rid, level_path)
            if not rec:
                break
            levels[level_path] = rec["result"]
            chain = owner_chain(index, path, levels)
            if not chain or chain[-1]["level"] != level_path:
                break
            level_path = f"{level_path}/{chain[-1]['id']}".strip("/")
        return {"chain": owner_chain(index, path, levels)}

    @app.get("/api/repos/{rid}/definitions")
    def code_definitions(rid: str, name: str):
        need_repo(rid)
        return definitions(store.index(rid), name)

    # ---- jobs
    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        j = jobs.get(jid)
        if not j:
            raise HTTPException(404, "unknown job")       # e.g. the backend restarted (jobs are in memory)
        return j.to_dict()

    @app.post("/api/jobs/{jid}/cancel")
    def cancel_job(jid: str):
        return {"ok": jobs.cancel(jid)}

    # ---- static UI
    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

        @app.get("/")
        def index_html():
            return FileResponse(WEB_DIR / "index.html")

    return app


def default_app() -> FastAPI:
    base = Path(os.environ.get("CODEVIZ_HOME", Path.cwd()))
    settings = AppSettings(base)            # local settings.json says where the data lives (D-018)
    return create_app(Store(settings.data_dir), JobManager(), base / "repos",
                      plugin_dirs=default_plugin_dirs(base), settings=settings)


app = default_app() if os.environ.get("CODEVIZ_NO_DEFAULT_APP") != "1" else None
