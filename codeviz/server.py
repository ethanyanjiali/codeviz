"""FastAPI app: thin HTTP layer wiring sources -> indexer -> store, and explain tasks -> jobs.

Routes: presets/models (provider), repos (add = clone+index job), level (zoomable diagram,
one per path, generated on demand), chat (conversation about a selected part), jobs.

`create_app(store, jobs, provider_factory)` takes its collaborators as arguments
so tests can inject a temp Store and a FakeProvider factory.
Run: `uv run codeviz` (see codeviz/__main__.py) or `uv run uvicorn codeviz.server:app`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .explain import Level, Part, chat_turn, generate_level
from .explain.tasks import neighbours
from .indexer import analyze_repo
from .jobs import JobManager
from .llm import PRESETS, Provider, ProviderConfig, make_provider
from .llm.plugin_guide import build_guide, write_guide
from .llm.plugins import as_dicts as plugin_dicts
from .llm.plugins import default_plugin_dirs, discover, make_plugin_provider
from .settings import AppSettings, describe_folder
from .sources import clone_name, is_git_url, resolve_source
from .store import Store, repo_id_for

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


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


class ChatIn(BaseModel):
    provider: ProviderIn
    path: str                      # selected part's path, e.g. "frontend" or "frontend/tokenizer"
    message: str


def load_level(data: dict) -> Level:
    """Validate a stored level; tolerate records saved before `external_links` existed."""
    return Level.model_validate({"external_links": [], **data})


def create_app(store: Store, jobs: JobManager, clone_dir: str | Path,
               provider_factory: Callable[[ProviderConfig], Provider] = make_provider,
               plugin_dirs: list[Path] | None = None, settings: AppSettings | None = None) -> FastAPI:
    app = FastAPI(title="codeviz")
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
        return builtin + [p.preset() for p in discover(plugin_dirs) if not p.error]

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
        def work(emit):
            path = resolve_source(body.source, clone_dir, emit, update=body.update)
            emit(f"Indexing {path} …")
            index = analyze_repo(str(path), include_tests=body.include_tests,
                                 include=body.include or None, languages=body.languages or None)
            emit(f"Indexed {index['stats']['modules']:,} files, {index['stats']['loc']:,} lines "
                 f"({', '.join(index['languages'])}).")
            rid = store.save_repo({"source": body.source, "options": index["options"]}, index)
            return {"repo_id": rid}
        return jobs.submit("index", f"Index {body.source}", work).to_dict()

    @app.get("/api/health")
    def health():
        """Liveness + identity check for integrations (see docs/INTEGRATION.md)."""
        return {"ok": True, "app": "codeviz", "api": 1}

    @app.post("/api/open")
    def open_repo(body: OpenIn):
        """Open a codebase by path or git URL: returns the repo id at once if it is already
        indexed, otherwise an indexing job (poll /api/jobs/{id}; its result has repo_id)."""
        src = body.source.strip()
        if is_git_url(src):
            local = Path(clone_dir) / clone_name(src)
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
        cfg = body.provider.config()

        def work(emit):
            provider = provider_factory(cfg)
            level = generate_level(provider, store.index(rid), chain, emit, parent=parent)
            meta = {**provider_meta(cfg), "model": getattr(provider, "last_model", None) or cfg.model}
            if chain:
                # The parent's neighbours of the dived part, for the UI's "outside" cards (D-014).
                nb = neighbours(chain[-1], parent)
                meta["externals"] = [{"id": p.id, "name": p.name, "tagline": p.tagline, "kind": p.kind,
                                      "index": parent.parts.index(p)} for p in nb.values()]
            return store.save_level(rid, path, meta, level.model_dump())
        job = jobs.submit("level", chain[-1].name if chain else "Top level", work)
        running[(rid, path)] = job.id
        return job.to_dict()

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
        chain = resolve_chain(rid, body.path)
        if not chain:
            raise HTTPException(400, "select a part first")
        cfg = body.provider.config()
        history = [*store.get_chat(rid, body.path)["messages"],
                   {"role": "user", "content": body.message.strip()}]

        def work(emit):
            provider = provider_factory(cfg)
            reply = chat_turn(provider, store.index(rid), chain,
                              [{"role": m["role"], "content": m["content"]} for m in history], emit)
            model = getattr(provider, "last_model", None) or cfg.model
            msgs = [*history, {"role": "assistant", "content": reply, "model": model}]
            return store.save_chat(rid, body.path, msgs, provider_meta(cfg))
        return jobs.submit("chat", chain[-1].name, work).to_dict()

    # ---- jobs
    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        j = jobs.get(jid)
        if not j:
            raise HTTPException(404, "unknown job")
        return j.to_dict()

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
