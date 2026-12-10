"""FastAPI app: thin HTTP layer wiring sources -> indexer -> store, and explain tasks -> jobs.

Routes: presets/models (provider), repos (add = clone+index job), level (zoomable diagram,
one per path, generated on demand), chat (conversation about a selected part), jobs.

`create_app(store, jobs, provider_factory)` takes its collaborators as arguments
so tests can inject a temp Store and a FakeProvider factory.
Run: `uv run codeviz` (see codeviz/__main__.py) or `uv run uvicorn codeviz.server:app`.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .explain import Level, Part, chat_turn, generate_code_guide, generate_level
from .explain.tasks import neighbours
from .indexer import analyze_repo, code_highlights, modules_in_scope
from .indexer.fs import Budget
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
from .remote import FEATURES, OPEN_PATHS, PROTOCOL, TOKEN_HEADER, RemoteConfig, TokenGate

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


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


def load_level(data: dict) -> Level:
    """Validate a stored level; tolerate records saved before `external_links` existed."""
    return Level.model_validate({"external_links": [], **data})


def create_app(store: Store, jobs: JobManager, clone_dir: str | Path,
               provider_factory: Callable[[ProviderConfig], Provider] = make_provider,
               plugin_dirs: list[Path] | None = None, settings: AppSettings | None = None,
               remote: RemoteConfig | None = None) -> FastAPI:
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
    @app.get("/api/repos/{rid}/level")
    def get_level(rid: str, path: str = ""):
        need_repo(rid)
        rec = store.get_level(rid, path)
        if not rec:
            raise HTTPException(404, "level not generated yet")
        return rec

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
            provider = provider_factory(cfg)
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
            return store.save_level(rid, path, meta, result)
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
        return out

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
        out = {"supported": "mcp" in supported, "can_limit": can_limit, "listed": servers is not None,
               "servers": servers or [], "ceiling": ceiling}
        mcp_cache[key] = (time.time(), out)
        return out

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
        need_repo(rid)
        store.delete_chat(rid, path)
        return {"ok": True}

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
        user_msg = {"role": "user", "content": body.message.strip()}
        if not chain and body.view:
            user_msg["view"] = body.view              # shown in the UI as "asked while viewing …"
        history = [*store.get_chat(rid, body.path)["messages"], user_msg]

        def work(emit):
            provider = provider_factory(cfg)
            reply = chat_turn(provider, store.index(rid), chain,
                              [{"role": m["role"], "content": m["content"]} for m in history], emit,
                              overview=overview, view_chain=view_chain, view_level=view_level,
                              capabilities=agent_caps)
            model = getattr(provider, "last_model", None) or cfg.model
            used = [k for k, v in agent_caps.items() if v is True]
            if agent_caps.get("mcp_servers"):
                used = [f"mcp: {', '.join(agent_caps['mcp_servers'])}" if k == "mcp" else k for k in used]
            msgs = [*history, {"role": "assistant", "content": reply, "model": model,
                               **({"capabilities": used} if used else {})}]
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
