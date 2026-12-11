"""Exporting conversations and walkthroughs as documents (D-048).

A document is `{title, filename, mime, text, meta}`: Markdown text plus provenance metadata
(`meta.app`, `meta.kind`, `meta.codebases`, `meta.exported_at`, `meta.codeviz_url`). Destinations
(a file download, Atlas, ...) take documents and stay out of this module.

Citations in answers (`path/to/file.py:120`, `key:path:line` in comparisons) become links to the
exact lines on the source host when the codebase came from GitHub/GitLab/Bitbucket and its
revision is known; otherwise they stay as code.
"""

from __future__ import annotations

import re
import time
import urllib.parse

MARKDOWN = "text/markdown"


# ------------------------------------------------------------------ citations → source links

def source_link_base(source: str | None, revision: str | None) -> str | None:
    """`https://github.com/o/r/blob/<rev>/` for a GitHub/GitLab/Bitbucket clone URL, else None."""
    if not source or not revision:
        return None
    s = source.strip()
    m = re.match(r"^git@([^:]+):(.+?)(?:\.git)?/?$", s) or re.match(r"^(?:https?|ssh)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", s)
    if not m:
        return None
    host, repo = m.group(1).lower(), m.group(2).strip("/")
    if host in ("github.com", "www.github.com"):
        return f"https://github.com/{repo}/blob/{revision}/"
    if host == "gitlab.com":
        return f"https://gitlab.com/{repo}/-/blob/{revision}/"
    if host == "bitbucket.org":
        return f"https://bitbucket.org/{repo}/src/{revision}/"
    return None


_FENCE = re.compile(r"(^```.*?^```[^\n]*$)", re.M | re.S)
_SPAN = re.compile(r"(?<!\[)`([^`\n]+)`(?!\])")
_REF = re.compile(r"^(?:(?P<key>[A-Za-z0-9_.-]+):)?(?P<path>[\w./@+-]*[/.][\w./@+-]*?)(?::(?P<line>\d+)(?:-(?P<end>\d+))?)?$")


_CODE_EXT = {"py", "pyi", "rs", "go", "js", "mjs", "cjs", "ts", "tsx", "jsx", "java", "kt", "kts", "scala", "c", "cc",
             "cpp", "cxx", "h", "hh", "hpp", "cu", "cuh", "m", "mm", "swift", "rb", "php", "cs", "sh", "bash", "zsh",
             "proto", "md", "rst", "txt", "toml", "yaml", "yml", "json", "cfg", "ini", "cmake", "mk", "sql", "lua",
             "zig", "jl", "r", "ex", "exs", "erl", "hs", "ml", "dart", "vue", "svelte", "html", "css", "scss", "td"}


def _looks_like_file(path: str) -> bool:
    """A file path, not a symbol: has a folder, or ends in a known source-file extension."""
    if "/" in path.strip("./"):
        return True
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return ext in _CODE_EXT or path in ("Makefile", "Dockerfile", "CMakeLists.txt")


def link_citations(md: str, bases: dict[str | None, str | None]) -> str:
    """Turn code-span citations into links. `bases` maps a codebase key (None = untagged) to its
    link base. Fenced code blocks and spans that aren't file references are left alone."""
    if not any(bases.values()):
        return md

    def one(m: re.Match) -> str:
        text = m.group(1).strip()
        r = _REF.match(text)
        if not r:
            return m.group(0)
        key, path = r.group("key"), r.group("path")
        if key is not None and key not in bases:          # "a:b.c" where "a" isn't a codebase key
            return m.group(0)
        base = bases.get(key)
        if not base or path.startswith(("/", "http")) or ".." in path.split("/") or not _looks_like_file(path):
            return m.group(0)
        url = base + urllib.parse.quote(path.lstrip("./"))
        if r.group("line"):
            url += f"#L{r.group('line')}" + (f"-L{r.group('end')}" if r.group("end") else "")
        return f"[`{text}`]({url})"

    parts = _FENCE.split(md)
    return "".join(p if i % 2 else _SPAN.sub(one, p) for i, p in enumerate(parts))


# ------------------------------------------------------------------ documents

def slug(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (s[:limit].rstrip("-") or "codeviz")


def _when(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts or time.time()))


def codebase_info(meta: dict, index: dict | None) -> dict:
    """{name, source, revision} for provenance and link bases."""
    rev = ((index or {}).get("revision") or meta.get("revision") or {})
    return {"name": (index or {}).get("repo_name") or meta.get("repo_name") or meta.get("id"),
            "source": meta.get("source"), "revision": rev.get("id") if isinstance(rev, dict) else rev}


def _header(title: str, lines: list[str]) -> list[str]:
    return [f"# {title}", "", *[f"> {x}" for x in lines if x], ""]


def conversation(title: str, about: list[str], messages: list[dict], codebases: list[dict],
                 kind: str, bases: dict[str | None, str | None], codeviz_url: str | None = None,
                 extra: dict | None = None) -> dict:
    """A conversation (codebase, component or comparison chat) as a document."""
    models = sorted({m["model"] for m in messages if m.get("role") == "assistant" and m.get("model")})
    head = [*about,
            "Codebases: " + " · ".join(f"{c['name']}" + (f" @ {c['revision'][:10]}" if c.get("revision") else "")
                                      for c in codebases),
            f"Exported from Codeviz on {_when()}" + (f" · answered by {', '.join(models)}" if models else ""),
            f"Open in Codeviz: <{codeviz_url}>" if codeviz_url else ""]
    out = _header(title, head)
    for m in messages:
        if m.get("role") == "user":
            q = m.get("content", "").strip()
            out += [f"## {q.splitlines()[0][:160] if q else 'Question'}", ""]
            if "\n" in q or len(q) > 160:
                out += ["> " + ln for ln in q.splitlines()] + [""]
        elif m.get("role") == "assistant":
            out += [link_citations(m.get("content", "").strip(), bases), ""]
    text = "\n".join(out).rstrip() + "\n"
    return {"title": title, "filename": f"{slug(title)}.md", "mime": MARKDOWN, "text": text,
            "meta": {"app": "codeviz", "kind": kind, "codebases": codebases, "exported_at": time.time(),
                     "codeviz_url": codeviz_url, "questions": sum(m.get("role") == "user" for m in messages),
                     **(extra or {})}}


def _paragraphs(md: str) -> str:
    """walkthrough.markdown puts each top-level line on its own line; Markdown would merge them.
    Separate top-level lines (not indented continuations) with blank lines."""
    out: list[str] = []
    for ln in md.splitlines():
        if out and ln and not ln[0].isspace() and out[-1] != "":
            out.append("")
        out.append(ln)
    return "\n".join(out)


def walkthrough_doc(title: str, body_md: str, codebase: dict, base: str | None,
                    codeviz_url: str | None = None, extra: dict | None = None) -> dict:
    """A walkthrough (already rendered as Markdown by walkthrough.markdown) as a document."""
    lines = body_md.splitlines()
    body = "\n".join(lines[1:]).lstrip() if lines and lines[0].startswith("# ") else body_md
    head = [f"Codebase: {codebase['name']}" + (f" @ {codebase['revision'][:10]}" if codebase.get("revision") else ""),
            f"Exported from Codeviz on {_when()}",
            f"Open in Codeviz: <{codeviz_url}>" if codeviz_url else ""]
    text = "\n".join(_header(title, head)) + "\n" + _paragraphs(link_citations(body, {None: base})).rstrip() + "\n"
    return {"title": title, "filename": f"{slug(title)}.md", "mime": MARKDOWN, "text": text,
            "meta": {"app": "codeviz", "kind": "walkthrough", "codebases": [codebase], "exported_at": time.time(),
                     "codeviz_url": codeviz_url, **(extra or {})}}
