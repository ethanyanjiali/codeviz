"""Heuristic, regex-based parsers for JS/TS, Go, Rust, Java/Kotlin, C/C++/CUDA.

Extracts symbols, imports and entry points well enough to group code and give
an LLM a map; it is not a compiler front-end. Replace a language here with a
tree-sitter based parser behind the same interface if precision matters:
    parse(file, repo, lang, text) -> (ModuleInfo, raw_imports)
    resolve(repo, modules, raw_imports_by_module) -> None
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .fs import SKIP_DIRS
from .model import ClassInfo, FuncInfo, ModuleInfo

LANG_BY_EXT = {
    ".py": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java", ".kt": "kotlin",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".hh": "cpp", ".cu": "cuda", ".cuh": "cuda",
}
JS_EXTS = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"]

_RX = {
    "js_import": re.compile(r"""(?:import\s[^'"]*?from\s*|import\s*\(?\s*|require\s*\(\s*|export\s[^'"]*?from\s*)['"]([^'"]+)['"]"""),
    "js_class": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(class|interface|enum|type)\s+([A-Za-z_$][\w$]*)", re.M),
    "js_func": re.compile(r"^(?:export\s+)?(?:default\s+)?(async\s+)?function\*?\s+([A-Za-z_$][\w$]*)\s*(\([^)]*\))?", re.M),
    "js_arrow": re.compile(r"^(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(async\s*)?\(([^)]*)\)\s*(?::[^=]+)?=>", re.M),
    "js_route": re.compile(r"\b(?:app|router|server)\.(get|post|put|delete|patch)\(\s*['\"]"),
    "go_import_block": re.compile(r"^import\s*\((.*?)\)", re.M | re.S),
    "go_import_one": re.compile(r'^import\s+(?:\w+\s+)?"([^"]+)"', re.M),
    "go_type": re.compile(r"^type\s+(\w+)\s+(struct|interface)\b", re.M),
    "go_func": re.compile(r"^func\s+(?:\(\s*\w*\s*\*?(\w+)(?:\[[^\]]*\])?\s*\)\s*)?(\w+)\s*(\([^)]*\))", re.M),
    "go_route": re.compile(r"\.(HandleFunc|Handle|GET|POST|PUT|DELETE)\(\s*\""),
    "rs_use": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([\w:]+)", re.M),
    "rs_mod": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", re.M),
    "rs_type": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait)\s+(\w+)", re.M),
    "rs_impl": re.compile(r"^impl(?:<[^>]*>)?\s+(?:([\w:]+)(?:<[^>]*>)?\s+for\s+)?([\w:]+)", re.M),
    "rs_fn": re.compile(r"^(\s*)(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(async\s+)?(?:unsafe\s+)?fn\s+(\w+)\s*(?:<[^>]*>)?\s*(\([^)]*\))?", re.M),
    "rs_route": re.compile(r"\.route\(\s*\""),
    "java_import": re.compile(r"^import\s+(?:static\s+)?([\w.]+)", re.M),
    "java_type": re.compile(r"^\s*(?:(?:public|private|protected|abstract|final|static|sealed|data|open|internal)\s+)*(class|interface|enum|record|object)\s+(\w+)", re.M),
    "c_include": re.compile(r'^\s*#\s*include\s*"([^"]+)"', re.M),
    "c_sys_include": re.compile(r"^\s*#\s*include\s*<([^>/.]+)", re.M),
    "c_type": re.compile(r"^\s*(?:template\s*<[^>]*>\s*)?(class|struct)\s+(?:\w+\s+)?([A-Za-z_]\w*)\s*(?:final\s*)?[:{]", re.M),
    "c_kernel": re.compile(r"__global__\s+(?:__launch_bounds__\([^)]*\)\s*)?void\s+(\w+)\s*(\([^)]*\))?", re.M),
    "c_func": re.compile(r"^(?:static\s+|inline\s+|extern\s+|__device__\s+|__host__\s+)*[A-Za-z_][\w:<>,\s\*&]*?[\s\*&]([A-Za-z_]\w*)\s*(\([^;{]*\))\s*(?:const\s*)?\{", re.M),
}


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def parse(f: Path, repo: Path, lang: str, text: str) -> tuple[ModuleInfo, list[tuple[str, str]]]:
    rel = f.relative_to(repo)
    name = str(rel.with_suffix(""))
    mi = ModuleInfo(name=name, path=str(rel), lang=lang, parts=list(rel.with_suffix("").parts),
                    loc=text.count("\n") + 1)
    raw: list[tuple[str, str]] = []  # (kind, spec) for resolution later
    R = _RX

    def add_func(name_, pos, sig=""):
        ln = _line_of(text, pos)
        mi.functions.append(FuncInfo(name=name_, line=ln, end_line=ln, signature=(sig or "")[:300]))

    if lang in ("javascript", "typescript"):
        raw += [("js", s) for s in R["js_import"].findall(text)]
        for m in R["js_class"].finditer(text):
            ln = _line_of(text, m.start())
            mi.classes.append(ClassInfo(m.group(2), ln, ln, [], kind=m.group(1)))
        for m in R["js_func"].finditer(text):
            add_func(m.group(2), m.start(), m.group(3) or "")
        for m in R["js_arrow"].finditer(text):
            add_func(m.group(1), m.start(), f"({m.group(3)})")
        if R["js_route"].search(text):
            mi.entry_reasons.append("HTTP routes")
    elif lang == "go":
        for block in R["go_import_block"].findall(text):
            raw += [("go", s) for s in re.findall(r'"([^"]+)"', block)]
        raw += [("go", s) for s in R["go_import_one"].findall(text)]
        types: dict[str, ClassInfo] = {}
        for m in R["go_type"].finditer(text):
            ln = _line_of(text, m.start())
            types[m.group(1)] = ClassInfo(m.group(1), ln, ln, [], kind=m.group(2))
        for m in R["go_func"].finditer(text):
            recv, fname, sig = m.groups()
            ln = _line_of(text, m.start())
            fi = FuncInfo(fname, ln, ln, sig)
            if recv and recv in types:
                types[recv].methods.append(fi)
            else:
                mi.functions.append(fi)
            if fname == "main" and not recv:
                mi.entry_reasons.append("func main()")
        mi.classes = list(types.values())
        if R["go_route"].search(text):
            mi.entry_reasons.append("HTTP routes")
    elif lang == "rust":
        raw += [("rs_use", s) for s in R["rs_use"].findall(text)]
        raw += [("rs_mod", s) for s in R["rs_mod"].findall(text)]
        types: dict[str, ClassInfo] = {}
        for m in R["rs_type"].finditer(text):
            ln = _line_of(text, m.start())
            types[m.group(2)] = ClassInfo(m.group(2), ln, ln, [], kind=m.group(1))
        impls = [(m.start(), m.group(2).split("::")[-1], m.group(1)) for m in R["rs_impl"].finditer(text)]
        for m in R["rs_fn"].finditer(text):
            indent, is_async, fname, sig = m.groups()
            ln = _line_of(text, m.start())
            fi = FuncInfo(fname, ln, ln, sig or "", is_async=bool(is_async))
            owner = next((t for pos, t, _ in reversed(impls) if pos < m.start()), None)
            if indent and owner:
                cls = types.setdefault(owner, ClassInfo(owner, ln, ln, [], kind="impl"))
                cls.methods.append(fi)
            elif not indent:
                mi.functions.append(fi)
                if fname == "main":
                    mi.entry_reasons.append("fn main()")
        for _, t, trait in impls:
            if trait and t in types and trait not in types[t].bases:
                types[t].bases.append(trait)
        mi.classes = list(types.values())
        if R["rs_route"].search(text):
            mi.entry_reasons.append("HTTP routes")
    elif lang in ("java", "kotlin"):
        raw += [("java", s) for s in R["java_import"].findall(text)]
        for m in R["java_type"].finditer(text):
            ln = _line_of(text, m.start())
            mi.classes.append(ClassInfo(m.group(2), ln, ln, [], kind=m.group(1)))
        if re.search(r"static\s+void\s+main\s*\(|^fun\s+main\s*\(", text, re.M):
            mi.entry_reasons.append("main()")
    else:  # c / cpp / cuda
        raw += [("c", s) for s in R["c_include"].findall(text)]
        mi.ext_imports = sorted(set(R["c_sys_include"].findall(text)))[:30]
        for m in R["c_type"].finditer(text):
            ln = _line_of(text, m.start())
            mi.classes.append(ClassInfo(m.group(2), ln, ln, [], kind=m.group(1)))
        seen = set()
        for m in R["c_kernel"].finditer(text):
            add_func(m.group(1), m.start(), "__global__ " + (m.group(2) or ""))
            seen.add(m.group(1))
        for m in R["c_func"].finditer(text):
            if m.group(1) not in seen and m.group(1) not in ("if", "for", "while", "switch", "return"):
                add_func(m.group(1), m.start(), m.group(2))
                seen.add(m.group(1))
        if "main" in seen:
            mi.entry_reasons.append("main()")
    mi.functions = mi.functions[:400]
    return mi, raw


def _go_module_paths(repo: Path) -> dict[str, Path]:
    out = {}
    for f in repo.rglob("go.mod"):
        if any(p in SKIP_DIRS for p in f.parts):
            continue
        m = re.search(r"^module\s+(\S+)", f.read_text(errors="replace"), re.M)
        if m:
            out[m.group(1)] = f.parent
    return out


def resolve(repo: Path, modules: dict[str, ModuleInfo],
                   other_raw: dict[str, list[tuple[str, str]]]) -> None:
    by_path = {m.path: n for n, m in modules.items()}
    by_dir: dict[str, list[str]] = {}
    for n, m in modules.items():
        by_dir.setdefault(str(Path(m.path).parent), []).append(n)
    by_basename: dict[str, list[str]] = {}
    for p in by_path:
        by_basename.setdefault(Path(p).name, []).append(p)
    go_mods = _go_module_paths(repo) if any(m.lang == "go" for m in modules.values()) else {}

    def suffix_lookup(spec: str) -> str | None:
        for p in by_basename.get(Path(spec).name, []):
            if p == spec or p.endswith("/" + spec):
                return by_path[p]
        return None

    for name, raws in other_raw.items():
        m = modules[name]
        here = Path(m.path).parent
        resolved: set[str] = set()
        ext: set[str] = set(m.ext_imports)
        for kind, spec in raws:
            target: str | list[str] | None = None
            if kind == "js":
                if spec.startswith("."):
                    base = os.path.normpath(here / spec)
                    for cand in [base] + [base + e for e in JS_EXTS] + [f"{base}/index{e}" for e in JS_EXTS]:
                        if cand in by_path:
                            target = by_path[cand]
                            break
                else:
                    ext.add(spec.split("/")[0] if not spec.startswith("@") else "/".join(spec.split("/")[:2]))
            elif kind == "go":
                for mod_path, mod_dir in go_mods.items():
                    if spec == mod_path or spec.startswith(mod_path + "/"):
                        d = mod_dir / spec[len(mod_path):].lstrip("/")
                        target = by_dir.get(str(d.relative_to(repo)), [])
                        break
                else:
                    ext.add(spec)
            elif kind == "rs_mod":
                for cand in (here / f"{spec}.rs", here / spec / "mod.rs",
                             here / Path(m.path).stem / f"{spec}.rs"):
                    if str(cand) in by_path:
                        target = by_path[str(cand)]
                        break
            elif kind == "rs_use":
                segs = spec.split("::")
                if segs[0] in ("crate", "super", "self"):
                    src = next((p for p in [here, *here.parents] if p.name == "src"), here)
                    base = here if segs[0] != "crate" else src
                    if segs[0] == "super":
                        base = here.parent
                    segs = segs[1:]
                    for i in range(len(segs), 0, -1):
                        stem = base.joinpath(*segs[:i])
                        for cand in (f"{stem}.rs", f"{stem}/mod.rs"):
                            if cand in by_path:
                                target = by_path[cand]
                                break
                        if target:
                            break
                else:
                    ext.add(segs[0])
            elif kind == "java":
                segs = spec.split(".")
                for i in range(len(segs), 1, -1):
                    rel = "/".join(segs[:i])
                    target = suffix_lookup(rel + ".java") or suffix_lookup(rel + ".kt")
                    if target:
                        break
                else:
                    ext.add(".".join(segs[:2]))
            elif kind == "c":
                cand = os.path.normpath(here / spec)
                target = by_path.get(cand) or suffix_lookup(spec)
            for t in ([target] if isinstance(target, str) else (target or [])):
                if t != name:
                    resolved.add(t)
        m.imports = sorted(resolved)
        m.ext_imports = sorted(ext)[:40]
