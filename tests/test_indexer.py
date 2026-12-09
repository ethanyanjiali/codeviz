from codeviz.indexer import analyze_repo, modules_in_scope, outline_for_llm


def test_python_modules_symbols_and_imports(mini_repo):
    ix = analyze_repo(str(mini_repo))
    mods = ix["modules"]
    assert ix["python_packages"] == ["mini"]
    assert "mini.tests.test_engine" not in mods            # tests excluded by default
    eng = mods["mini.engine"]
    assert {c["name"] for c in eng["classes"]} == {"Backend", "Engine"}
    assert next(c for c in eng["classes"] if c["name"] == "Backend")["kind"] == "interface"
    run = next(m for c in eng["classes"] for m in c["methods"] if m["name"] == "run")
    assert run["is_async"] and "prompt: str" in run["signature"]
    assert mods["mini.server"]["imports"] == ["mini.engine"]   # relative import resolved
    assert eng["imports"] == ["mini.cache"]                    # absolute import resolved
    assert "fastapi" in mods["mini.server"]["ext_imports"]
    assert mods["mini.cache"]["fan_in"] == 1
    reasons = mods["mini.server"]["entry_reasons"]
    assert any("HTTP route" in r for r in reasons) and "has __main__ guard" in reasons


def test_include_tests(mini_repo):
    ix = analyze_repo(str(mini_repo), include_tests=True)
    assert "mini.tests.test_engine" in ix["modules"]


def test_other_languages(mini_repo):
    mods = analyze_repo(str(mini_repo))["modules"]
    assert mods["router/main"]["imports"] == ["router/proxy/proxy"]       # go module path resolved
    assert "func main()" in mods["router/main"]["entry_reasons"]
    proxy = mods["router/proxy/proxy"]
    assert [m["name"] for m in proxy["classes"][0]["methods"]] == ["Forward"]
    assert mods["ui/src/index"]["imports"] == ["ui/src/api"]               # ts relative import
    assert "react" in mods["ui/src/index"]["ext_imports"]
    assert {c["name"] for c in mods["ui/src/api"]["classes"]} == {"Client"}
    lib = mods["kern/src/lib"]
    assert lib["imports"] == ["kern/src/ops"]                              # rust mod + use crate::
    assert any(c["name"] == "Runtime" and c["methods"] for c in lib["classes"])


def test_languages_filter(mini_repo):
    ix = analyze_repo(str(mini_repo), languages=["go"])
    assert set(ix["languages"]) == {"go"}


def test_include_paths(mini_repo):
    ix = analyze_repo(str(mini_repo), include=["router"])
    assert {m["lang"] for m in ix["modules"].values()} == {"go"}


def test_outline_ranks_and_truncates(mini_repo):
    ix = analyze_repo(str(mini_repo))
    out = outline_for_llm(ix)
    assert "## mini.engine" in out and "class Engine" in out
    short = outline_for_llm(ix, max_chars=200)
    assert "omitted" in short


def test_scoping(mini_repo):
    from codeviz.indexer import assign_groups
    ix = analyze_repo(str(mini_repo))
    groups = {"api": ["mini.server"], "core": ["mini.engine", "mini/cache"], "go": ["router"]}
    a = assign_groups(ix, groups)
    assert a["mini.server"] == "api" and a["mini.cache"] == "core" and a["router/main"] == "go"
    assert "ui/src/api" not in a
    assert modules_in_scope(ix, ["mini.engine", "mini.cache"]) == {"mini.engine", "mini.cache"}
    scoped = outline_for_llm(ix, scope=["router"])
    assert "## router/main" in scoped and "## mini.engine" not in scoped
