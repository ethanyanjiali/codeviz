"""Python parser: precise, `ast`-based. Never imports or executes code.

Interface (shared with regex_langs.py):
    parse(file, repo, name, text) -> (ModuleInfo, raw_imports)
    resolve(modules, raw_imports_by_module) -> None   # fills .imports / .ext_imports
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

from .fs import NON_LIB_DIRS, SKIP_DIRS, walk, tick
from .model import ClassInfo, FuncInfo, ModuleInfo

def _first_line(doc: str | None, limit: int = 200) -> str:
    if not doc:
        return ""
    return doc.strip().split("\n\n")[0].replace("\n", " ").strip()[:limit]


def _expr(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return "?"


def _signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    a = fn.args
    parts: list[str] = []
    for arg in a.posonlyargs + a.args:
        parts.append(arg.arg + (f": {_expr(arg.annotation)}" if arg.annotation else ""))
    if a.vararg:
        parts.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        parts.append("*")
    for arg in a.kwonlyargs:
        parts.append(arg.arg + (f": {_expr(arg.annotation)}" if arg.annotation else ""))
    if a.kwarg:
        parts.append("**" + a.kwarg.arg)
    ret = f" -> {_expr(fn.returns)}" if fn.returns else ""
    sig = f"({', '.join(parts)}){ret}"
    return sig if len(sig) < 300 else sig[:297] + "..."


def _pyfunc(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> FuncInfo:
    return FuncInfo(
        name=fn.name, line=fn.lineno, end_line=fn.end_lineno or fn.lineno,
        signature=_signature(fn), doc=_first_line(ast.get_docstring(fn)),
        is_async=isinstance(fn, ast.AsyncFunctionDef),
        decorators=[_expr(d)[:80] for d in fn.decorator_list],
    )


def package_roots(repo: Path, include_tests: bool) -> list[Path]:
    """Directories whose children are top-level importable packages
    (flat, src/ and monorepo layouts such as SGLang's python/sglang)."""
    roots: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                       and (include_tests or d.lower() not in NON_LIB_DIRS)]
        tick(len(filenames) + 1)
        if "__init__.py" in filenames:
            parent = Path(dirpath).parent
            if not (parent / "__init__.py").exists():
                roots.add(parent)
            dirnames[:] = []
    return sorted(roots)


def _is_main_guard(node: ast.If) -> bool:
    t = node.test
    return (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name)
            and t.left.id == "__name__"
            and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in t.comparators))


def _resolve_relative(module: str, is_pkg: bool, level: int, target: str | None) -> str:
    base = module.split(".")
    if not is_pkg:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join([*base, target] if target else base)


def parse(f: Path, repo: Path, name: str, text: str) -> tuple[ModuleInfo, list[str]]:
    is_pkg = f.name == "__init__.py"
    mi = ModuleInfo(name=name, path=str(f.relative_to(repo)), lang="python",
                    parts=name.split("."), loc=text.count("\n") + 1, ns="py")
    try:
        tree = ast.parse(text, filename=mi.path)
    except SyntaxError as e:
        mi.parse_error = str(e)
        return mi, []
    mi.doc = _first_line(ast.get_docstring(tree))
    imps: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imps.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = (_resolve_relative(name, is_pkg, node.level, node.module)
                    if node.level else node.module or "")
            imps.append(base)
            imps.extend(f"{base}.{a.name}" for a in node.names if a.name != "*")
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mi.functions.append(_pyfunc(node))
            if node.name in ("main", "launch_server", "run", "cli"):
                mi.entry_reasons.append(f"defines {node.name}()")
        elif isinstance(node, ast.ClassDef):
            bases = [_expr(b)[:80] for b in node.bases]
            kind = "interface" if any(b in ("ABC", "Protocol", "abc.ABC") for b in bases) else "class"
            mi.classes.append(ClassInfo(
                name=node.name, line=node.lineno, end_line=node.end_lineno or node.lineno,
                bases=bases, doc=_first_line(ast.get_docstring(node)), kind=kind,
                methods=[_pyfunc(m) for m in node.body
                         if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))],
            ))
        elif isinstance(node, ast.If) and _is_main_guard(node):
            mi.entry_reasons.append("has __main__ guard")
    if f.name == "__main__.py":
        mi.entry_reasons.append("__main__.py")
    for fn in mi.functions:
        if any(k in d for d in fn.decorators
               for k in (".get(", ".post(", ".put(", ".api_route(", ".websocket(", ".route(")):
            mi.entry_reasons.append(f"HTTP route {fn.name}")
    return mi, imps


def approx_loc(d: Path, include_tests: bool) -> int:
    return sum(f.stat().st_size // 40 for f in walk(d, include_tests) if f.suffix == ".py")


def _suffix_match(parts: list[str], known: set[str]) -> str | None:
    """`a.b.moe.core` -> `moe.core` when the codebase sits inside a bigger tree and imports use
    paths from that tree's root (monorepos with Buck/Bazel, D-036). Needs at least 2 components."""
    for start in range(1, len(parts) - 1):
        for end in range(len(parts), start + 1, -1):
            cand = ".".join(parts[start:end])
            if cand in known:
                return cand
    return None


def resolve(modules: dict[str, ModuleInfo], py_raw: dict[str, list[str]]) -> None:
    known = {n for n, m in modules.items() if m.lang == "python"}
    top_level = {n.split(".")[0] for n in known}
    for name, imps in py_raw.items():
        resolved, ext, ext_paths = set(), set(), set()
        for imp in imps:
            if not imp:
                continue
            parts = imp.split(".")
            if parts[0] not in top_level:
                hit = _suffix_match(parts, known) if len(parts) > 2 else None
                if hit:
                    if hit != name:
                        resolved.add(hit)
                    continue
                ext.add(parts[0])
                ext_paths.add(imp)
                continue
            for i in range(len(parts), 0, -1):
                cand = ".".join(parts[:i])
                if cand in known:
                    if cand != name:
                        resolved.add(cand)
                    break
        modules[name].imports = sorted(resolved)
        modules[name].ext_imports = sorted(ext)
        modules[name].ext_import_paths = sorted(ext_paths)[:120]
