"""On-disk persistence for indexes, diagram levels and conversations.

Layout (under the data dir, default ./.codeviz-data):
    repos/<repo_id>/meta.json             source, path, options, timestamps
    repos/<repo_id>/index.json            static index (indexer JSON contract)
    repos/<repo_id>/levels/<key>.json     {"meta", "result": Level} per diagram path
    repos/<repo_id>/chats/<key>.json      {"meta", "messages": [...]} per part path
    comparisons/<cid>.json                {"meta", "relation", "result": Comparison, "refs"} (D-034)
    comparisons/<cid>.chat.json           {"meta", "messages": [...]} the comparison's conversation

A *path* names a place in the zoomable diagram: "" is the top level, "frontend" is the
level inside part "frontend", "frontend/tokenizer" one level deeper. Chats are keyed by the
selected part's path (its parent level path + "/" + part id). API keys are never stored.

The data dir may live in iCloud Drive (D-018). With "Optimize Mac Storage", iCloud can evict a
file, leaving a `.<name>.icloud` placeholder; reads then ask macOS to download it (`brctl
download`) and wait. All files are plain JSON written atomically (tmp + rename).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

ICLOUD_WAIT_S = 30
LEVEL_HISTORY = 10              # earlier versions kept per diagram level (D-036)


def _placeholder(path: Path) -> Path:
    return path.with_name(f".{path.name}.icloud")


def materialize(path: Path, download=None) -> bool:
    """True if `path` is readable, downloading it first if iCloud evicted it."""
    if path.exists():
        return True
    if not _placeholder(path).exists():
        return False
    (download or _brctl_download)(path)
    deadline = time.time() + ICLOUD_WAIT_S
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.2)
    return path.exists()


def _brctl_download(path: Path) -> None:
    subprocess.run(["brctl", "download", str(path)], capture_output=True, timeout=10, check=False)


def repo_id_for(path: str) -> str:
    p = Path(path).resolve()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", p.name).strip("-").lower() or "repo"
    return f"{slug}-{hashlib.sha1(str(p).encode()).hexdigest()[:8]}"


def path_key(path: str) -> str:
    path = path.strip("/")
    return "root" if not path else "p-" + hashlib.sha1(path.encode()).hexdigest()[:16]


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "repos").mkdir(parents=True, exist_ok=True)
        self._index_cache: dict[Path, tuple] = {}
        self._index_lock = threading.Lock()

    def relocate(self, new_root: str | Path, mode: str) -> None:
        """Switch the data dir. mode: "move" (copy here, then delete the old copy), "copy"
        (keep the old copy), or "use" (adopt whatever is already at new_root)."""
        new_root = Path(new_root)
        old = self.root
        if mode in ("move", "copy") and new_root.resolve() != old.resolve():
            shutil.copytree(old, new_root, dirs_exist_ok=True)
            if mode == "move":
                shutil.rmtree(old, ignore_errors=True)
        self.root = new_root
        (self.root / "repos").mkdir(parents=True, exist_ok=True)

    def _dir(self, repo_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9_-]+", repo_id):
            raise ValueError("bad repo id")
        return self.root / "repos" / repo_id

    @staticmethod
    def _write(path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    @staticmethod
    def _read(path: Path):
        return json.loads(path.read_text()) if materialize(path) else None

    # ---- repos
    def save_repo(self, meta: dict, index: dict) -> str:
        rid = repo_id_for(index["repo"])
        d = self._dir(rid)
        old = self._read(d / "meta.json") if (d / "meta.json").exists() else None
        # The revision Codeviz first saw: where the timeline starts (D-054). Kept across re-indexes.
        first = (old or {}).get("first_revision") or (meta.get("first_revision")) \
            or ((old or {}).get("revision") or {}).get("id") or (index.get("revision") or {}).get("id")
        self._write(d / "index.json", index)
        self._write(d / "meta.json", {**meta, "first_revision": first, "id": rid, "repo_name": index["repo_name"],
                                      "path": index["repo"], "indexed_at": time.time(),
                                      "stats": index["stats"], "languages": index["languages"],
                                      "revision": index.get("revision")})
        return rid

    def list_repos(self) -> list[dict]:
        out = []
        for d in (self.root / "repos").iterdir():
            if d.is_dir() and (meta := self._read(d / "meta.json")):
                out.append(meta)
        return sorted(out, key=lambda m: -m.get("indexed_at", 0))

    def meta(self, repo_id: str) -> dict:
        return self._read(self._dir(repo_id) / "meta.json")

    INDEX_CACHE = 3            # parsed indexes kept in memory (a big one is ~20 MB of JSON)

    def index(self, repo_id: str) -> dict:
        """The codebase's index. Parsed once and reused while the file is unchanged (D-052b):
        opening a codebase reads it several times, and parsing vllm's takes ~0.1-0.2 s each time.
        Callers must treat it as read-only."""
        path = self._dir(repo_id) / "index.json"
        if not materialize(path):
            return None
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        cache = self._index_cache
        with self._index_lock:
            hit = cache.get(path)
            if hit and hit[0] == key:
                cache[path] = cache.pop(path)          # most recently used last
                return hit[1]
        data = json.loads(path.read_text())
        with self._index_lock:
            cache.pop(path, None)
            cache[path] = (key, data)
            while len(cache) > self.INDEX_CACHE:
                cache.pop(next(iter(cache)))
        return data

    def index_key(self, repo_id: str) -> tuple | None:
        """Changes whenever the index file does (for caches derived from it)."""
        try:
            st = (self._dir(repo_id) / "index.json").stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def delete_repo(self, repo_id: str) -> None:
        """Forget a codebase: its index, levels and chats. Never touches the source folder."""
        import shutil
        shutil.rmtree(self._dir(repo_id), ignore_errors=True)

    def has_repo(self, repo_id: str) -> bool:
        p = self._dir(repo_id) / "index.json"
        return p.exists() or _placeholder(p).exists()

    # ---- diagram levels
    def get_level(self, repo_id: str, path: str) -> dict | None:
        return self._read(self._dir(repo_id) / "levels" / f"{path_key(path)}.json")

    def save_level(self, repo_id: str, path: str, meta: dict, level: dict) -> dict:
        """Regenerating keeps the previous version in levels/history/<key>/ (D-036; last 10)."""
        cur = self._dir(repo_id) / "levels" / f"{path_key(path)}.json"
        old = self._read(cur) if cur.exists() else None
        if old:
            hist = self._dir(repo_id) / "levels" / "history" / path_key(path)
            ts = int((old["meta"].get("created_at") or time.time()) * 1000)
            self._write(hist / f"{ts}.json", old)
            for f in sorted(hist.glob("*.json"))[:-LEVEL_HISTORY]:
                f.unlink(missing_ok=True)
        rec = {"meta": {**meta, "path": path.strip("/"), "created_at": time.time()}, "result": level}
        self._write(cur, rec)
        return rec

    def level_versions(self, repo_id: str, path: str) -> list[dict]:
        """Earlier versions of a level, newest first: {version, created_at, revision, model, coverage}."""
        hist = self._dir(repo_id) / "levels" / "history" / path_key(path)
        out = []
        for f in sorted(hist.glob("*.json"), reverse=True) if hist.is_dir() else []:
            try:
                meta = (self._read(f) or {}).get("meta") or {}
            except (OSError, ValueError):
                continue
            out.append({"version": f.stem, "created_at": meta.get("created_at"), "revision": meta.get("revision"),
                        "model": meta.get("model"), "coverage": meta.get("coverage")})
        return out

    def get_level_version(self, repo_id: str, path: str, version: str) -> dict | None:
        if not re.fullmatch(r"\d{1,16}", version or ""):
            return None
        return self._read(self._dir(repo_id) / "levels" / "history" / path_key(path) / f"{version}.json")

    # ---- code guides (D-029): AI-picked "start reading here" lists for older levels / the repo
    def get_guide(self, repo_id: str, path: str) -> dict | None:
        return self._read(self._dir(repo_id) / "guides" / f"{path_key(path)}.json")

    def save_guide(self, repo_id: str, path: str, meta: dict, guide: dict, refs: dict) -> dict:
        rec = {"meta": {**meta, "path": path.strip("/"), "created_at": time.time()},
               "result": guide, "code_refs": refs}
        self._write(self._dir(repo_id) / "guides" / f"{path_key(path)}.json", rec)
        return rec

    # ---- conversations
    def get_chat(self, repo_id: str, path: str) -> dict:
        return (self._read(self._dir(repo_id) / "chats" / f"{path_key(path)}.json")
                or {"meta": {"path": path.strip("/")}, "messages": []})

    def save_chat(self, repo_id: str, path: str, messages: list[dict], meta: dict | None = None) -> dict:
        rec = {"meta": {**(meta or {}), "path": path.strip("/"), "updated_at": time.time()},
               "messages": messages}
        self._write(self._dir(repo_id) / "chats" / f"{path_key(path)}.json", rec)
        return rec

    def list_chats(self, repo_id: str) -> list[dict]:
        """Every non-empty conversation of a repo, newest first: {path, updated_at, count,
        last_user, last_reply, view}. Chats saved before `updated_at` existed sort by file mtime."""
        out = []
        d = self._dir(repo_id) / "chats"
        if not d.is_dir():
            return out
        for f in d.glob("*.json"):
            try:
                rec = self._read(f)
            except (OSError, ValueError):
                continue
            msgs = (rec or {}).get("messages") or []
            if not msgs:
                continue
            users = [m for m in msgs if m.get("role") == "user"]
            bots = [m for m in msgs if m.get("role") == "assistant"]
            out.append({"path": (rec.get("meta") or {}).get("path", ""),
                        "updated_at": (rec.get("meta") or {}).get("updated_at") or f.stat().st_mtime,
                        "count": len(users),
                        "last_user": (users[-1].get("content", "") if users else "")[:200],
                        "last_reply": (bots[-1].get("content", "") if bots else "")[:200],
                        "view": users[-1].get("view", "") if users else ""})
        return sorted(out, key=lambda c: -c["updated_at"])

    def delete_chat(self, repo_id: str, path: str) -> None:
        (self._dir(repo_id) / "chats" / f"{path_key(path)}.json").unlink(missing_ok=True)

    # ---- walkthroughs (D-040): repos/<id>/walkthroughs/<wid>.json (+ history/<wid>/, suggest-<level>.json)
    def _wt(self, repo_id: str, wid: str) -> Path:
        if not re.fullmatch(r"[a-z0-9-]{1,60}", wid or ""):
            raise ValueError("bad walkthrough id")
        return self._dir(repo_id) / "walkthroughs" / f"{wid}.json"

    def get_walkthrough(self, repo_id: str, wid: str) -> dict | None:
        return self._read(self._wt(repo_id, wid))

    def save_walkthrough(self, repo_id: str, wid: str, meta: dict, result: dict, refs: dict) -> dict:
        cur = self._wt(repo_id, wid)
        old = self._read(cur) if cur.exists() else None
        if old:                                         # regenerating keeps the previous version
            ts = int((old["meta"].get("created_at") or time.time()) * 1000)
            hist = cur.parent / "history" / wid
            self._write(hist / f"{ts}.json", old)
            for f in sorted(hist.glob("*.json"))[:-LEVEL_HISTORY]:
                f.unlink(missing_ok=True)
        rec = {"meta": {**meta, "id": wid, "created_at": time.time()}, "result": result, "refs": refs}
        self._write(cur, rec)
        return rec

    def list_walkthroughs(self, repo_id: str) -> list[dict]:
        d = self._dir(repo_id) / "walkthroughs"
        out = []
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            if f.name.startswith("suggest-"):
                continue
            try:
                rec = self._read(f) or {}
            except (OSError, ValueError):
                continue
            m, r = rec.get("meta") or {}, rec.get("result") or {}
            out.append({"id": m.get("id", f.stem), "title": r.get("title", ""), "kind": r.get("kind", ""),
                        "question": m.get("question", ""), "level_path": m.get("level_path", ""),
                        "parent": m.get("parent"), "created_at": m.get("created_at"), "revision": m.get("revision"),
                        "steps": len(r.get("steps", []))})
        return sorted(out, key=lambda w: -(w["created_at"] or 0))

    def walkthrough_versions(self, repo_id: str, wid: str) -> list[dict]:
        hist = self._wt(repo_id, wid).parent / "history" / wid
        out = []
        for f in sorted(hist.glob("*.json"), reverse=True) if hist.is_dir() else []:
            m = (self._read(f) or {}).get("meta") or {}
            out.append({"version": f.stem, "created_at": m.get("created_at"), "revision": m.get("revision"), "model": m.get("model")})
        return out

    def get_walkthrough_version(self, repo_id: str, wid: str, version: str) -> dict | None:
        if not re.fullmatch(r"\d{1,16}", version or ""):
            return None
        return self._read(self._wt(repo_id, wid).parent / "history" / wid / f"{version}.json")

    def delete_walkthrough(self, repo_id: str, wid: str) -> None:
        self._wt(repo_id, wid).unlink(missing_ok=True)

    def get_suggestions(self, repo_id: str, path: str) -> dict | None:
        return self._read(self._dir(repo_id) / "walkthroughs" / f"suggest-{path_key(path)}.json")

    def save_suggestions(self, repo_id: str, path: str, meta: dict, items: list[dict]) -> dict:
        rec = {"meta": {**meta, "created_at": time.time()}, "items": items}
        self._write(self._dir(repo_id) / "walkthroughs" / f"suggest-{path_key(path)}.json", rec)
        return rec

    # ---- past conversations (D-037): "New conversation" archives instead of deleting
    def _chat_archive(self, repo_id: str, path: str) -> Path:
        return self._dir(repo_id) / "chats" / "archive" / path_key(path)

    def archive_chat(self, repo_id: str, path: str) -> str | None:
        """Move the current conversation of `path` into its archive; returns the archive id."""
        cur = self._dir(repo_id) / "chats" / f"{path_key(path)}.json"
        rec = self._read(cur) if cur.exists() else None
        if not rec or not rec.get("messages"):
            cur.unlink(missing_ok=True)
            return None
        aid = str(int((rec.get("meta") or {}).get("updated_at", time.time()) * 1000))
        self._write(self._chat_archive(repo_id, path) / f"{aid}.json", rec)
        cur.unlink(missing_ok=True)
        return aid

    def chat_archive(self, repo_id: str, path: str) -> list[dict]:
        d = self._chat_archive(repo_id, path)
        out = []
        for f in sorted(d.glob("*.json"), reverse=True) if d.is_dir() else []:
            try:
                rec = self._read(f) or {}
            except (OSError, ValueError):
                continue
            msgs = rec.get("messages") or []
            users = [m for m in msgs if m.get("role") == "user"]
            out.append({"id": f.stem, "updated_at": (rec.get("meta") or {}).get("updated_at"), "count": len(users),
                        "first_user": (users[0]["content"] if users else "")[:200]})
        return out

    def get_archived_chat(self, repo_id: str, path: str, aid: str) -> dict | None:
        if not re.fullmatch(r"\d{1,16}", aid or ""):
            return None
        return self._read(self._chat_archive(repo_id, path) / f"{aid}.json")

    def restore_chat(self, repo_id: str, path: str, aid: str) -> dict | None:
        """Make an archived conversation current again (the current one is archived first)."""
        rec = self.get_archived_chat(repo_id, path, aid)
        if rec is None:
            return None
        self.archive_chat(repo_id, path)
        (self._chat_archive(repo_id, path) / f"{aid}.json").unlink(missing_ok=True)
        return self.save_chat(repo_id, path, rec["messages"], rec.get("meta"))

    def move_chat(self, repo_id: str, old: str, new: str) -> bool:
        """Re-attach a conversation to a renamed part (D-037). If `new` already has one, the moved
        conversation goes into `new`'s archive instead of overwriting it."""
        src = self._dir(repo_id) / "chats" / f"{path_key(old)}.json"
        rec = self._read(src) if src.exists() else None
        if not rec:
            return False
        dst = self._dir(repo_id) / "chats" / f"{path_key(new)}.json"
        if dst.exists():
            aid = str(int((rec.get("meta") or {}).get("updated_at", time.time()) * 1000))
            self._write(self._chat_archive(repo_id, new) / f"{aid}.json", rec)
        else:
            self.save_chat(repo_id, new, rec["messages"], {**(rec.get("meta") or {}), "moved_from": old})
        src.unlink(missing_ok=True)
        return True

    # ---- comparisons (D-034)
    @staticmethod
    def comparison_id(repo_ids: list[str]) -> str:
        """Order matters: the first codebase is the base."""
        return "cmp-" + hashlib.sha1("|".join(repo_ids).encode()).hexdigest()[:12]

    def _cmp(self, cid: str, suffix: str = "") -> Path:
        if not re.fullmatch(r"cmp-[a-f0-9]{12}", cid):
            raise ValueError("bad comparison id")
        return self.root / "comparisons" / f"{cid}{suffix}.json"

    def get_comparison(self, cid: str) -> dict | None:
        return self._read(self._cmp(cid))

    def save_comparison(self, cid: str, meta: dict, relation: dict, result: dict, refs: dict) -> dict:
        rec = {"meta": {**meta, "id": cid, "generated_at": time.time()}, "relation": relation,
               "result": result, "refs": refs}
        self._write(self._cmp(cid), rec)
        return rec

    def list_comparisons(self) -> list[dict]:
        out = []
        d = self.root / "comparisons"
        for f in sorted(d.glob("cmp-*.json")) if d.is_dir() else []:
            if f.name.endswith(".chat.json"):
                continue
            try:
                rec = self._read(f)
            except (OSError, ValueError):
                continue
            if rec:
                chat = self.get_comparison_chat(rec["meta"]["id"])
                users = [m for m in chat["messages"] if m.get("role") == "user"]
                out.append({**rec["meta"], "mode": rec["relation"].get("mode"), "headline": rec["result"].get("headline", ""),
                            "chat_count": len(users), "chat_updated_at": chat["meta"].get("updated_at"),
                            "last_user": (users[-1]["content"] if users else "")[:200]})
        return sorted(out, key=lambda c: -max(c.get("generated_at") or 0, c.get("chat_updated_at") or 0))

    def delete_comparison(self, cid: str) -> None:
        self._cmp(cid).unlink(missing_ok=True)
        self._cmp(cid, ".chat").unlink(missing_ok=True)

    def get_comparison_chat(self, cid: str) -> dict:
        return self._read(self._cmp(cid, ".chat")) or {"meta": {}, "messages": []}

    def archive_comparison_chat(self, cid: str) -> None:
        rec = self.get_comparison_chat(cid)
        if rec.get("messages"):
            aid = str(int((rec.get("meta") or {}).get("updated_at", time.time()) * 1000))
            self._write(self.root / "comparisons" / "archive" / cid / f"{aid}.json", rec)
        self._cmp(cid, ".chat").unlink(missing_ok=True)

    def comparison_chat_archive(self, cid: str) -> list[dict]:
        self._cmp(cid)                                    # validates the id
        d = self.root / "comparisons" / "archive" / cid
        out = []
        for f in sorted(d.glob("*.json"), reverse=True) if d.is_dir() else []:
            rec = self._read(f) or {}
            users = [m for m in rec.get("messages") or [] if m.get("role") == "user"]
            out.append({"id": f.stem, "updated_at": (rec.get("meta") or {}).get("updated_at"), "count": len(users),
                        "first_user": (users[0]["content"] if users else "")[:200]})
        return out

    def get_archived_comparison_chat(self, cid: str, aid: str) -> dict | None:
        self._cmp(cid)
        if not re.fullmatch(r"\d{1,16}", aid or ""):
            return None
        return self._read(self.root / "comparisons" / "archive" / cid / f"{aid}.json")

    def save_comparison_chat(self, cid: str, messages: list[dict], meta: dict | None = None) -> dict:
        rec = {"meta": {**(meta or {}), "updated_at": time.time()}, "messages": messages}
        self._write(self._cmp(cid, ".chat"), rec)
        return rec
