import pytest

from codeviz.explain import Level, Part, chat_turn, generate_level
from codeviz.explain.repo_tools import RepoTools
from codeviz.indexer import analyze_repo
from codeviz.llm import inline_schema
from codeviz.llm.fake import FakeProvider


def test_repo_tools(mini_repo):
    t = RepoTools(analyze_repo(str(mini_repo)))
    assert "engine.py" in t.run("list_dir", {"path": "src/mini"})
    out = t.run("read_file", {"path": "src/mini/engine.py", "start_line": 1, "end_line": 3})
    assert out.startswith("src/mini/engine.py [1-3") and '"""Core engine."""' in out
    assert "src/mini/engine.py:" in t.run("search", {"pattern": r"class Engine", "path": ""})
    assert "class Engine in mini.engine" in t.run("find_symbol", {"name": "Engine"})
    assert "method Proxy.Forward" in t.run("find_symbol", {"name": "Forward"})
    with pytest.raises(ValueError):
        t.run("read_file", {"path": "../../etc/passwd", "start_line": 1, "end_line": 2})


def test_level_schema_is_strict_and_flat():
    s = inline_schema(Level)
    assert "$ref" not in str(s) and "$defs" not in s and s["additionalProperties"] is False
    # regression: a *property* named "title" must survive while title annotations are dropped
    assert "title" in s["properties"] and "title" in s["required"]
    assert set(s["required"]) <= set(s["properties"])
    part = s["properties"]["parts"]["items"]
    assert set(part["required"]) <= set(part["properties"]) and "title" not in part


def test_top_level_and_postprocessing(mini_repo, canned):
    ix = analyze_repo(str(mini_repo))
    fp = FakeProvider(canned)
    lvl = generate_level(fp, ix, [], emit=lambda _: None)
    user = fp.calls[0]["user"]
    assert "A tiny server" in user and "docs/design.md" in user and "## mini.engine" in user
    assert [lk.target for lk in lvl.links] == ["engine", "router"]     # dangling link dropped
    dive = {p.id: p.can_dive for p in lvl.parts}
    assert dive == {"api": False, "engine": False, "router": False, "ghost": False}  # < 3 modules each


def test_dive_uses_scoped_outline(mini_repo, canned):
    ix = analyze_repo(str(mini_repo))
    top = Level.model_validate(canned["Level"])
    engine = next(p for p in top.parts if p.id == "engine")
    fp = FakeProvider(canned)
    generate_level(fp, ix, [engine], emit=lambda _: None)
    user = fp.calls[0]["user"]
    assert "Scope: mini › Engine — zoom into this one part" in user
    assert "## mini.engine" in user and "## mini.cache" in user and "## mini.server" not in user
    ghost = next(p for p in top.parts if p.id == "ghost")
    with pytest.raises(ValueError, match="No source files"):
        generate_level(fp, ix, [ghost], emit=lambda _: None)


def test_chat_turn_has_selection_context(mini_repo, canned):
    ix = analyze_repo(str(mini_repo))
    engine = Part.model_validate(canned["Level"]["parts"][1])
    fp = FakeProvider(canned, tool_script=[("find_symbol", {"name": "Engine"})], reply="It caches.")
    history = [{"role": "user", "content": "How does caching work?"}]
    assert chat_turn(fp, ix, [engine], history, emit=lambda _: None) == "It caches."
    call = fp.calls[0]
    assert "mini › Engine" in call["system"] and "## mini.cache" in call["system"]
    assert "## mini.server" not in call["system"]                       # outline scoped to selection
    assert call["history"] == history and call["workdir"] == ix["repo"]
    assert "class Engine" in fp.tool_outputs[0]                          # real tools ran


def test_dive_connects_parent_neighbours(mini_repo, canned):
    ix = analyze_repo(str(mini_repo))
    top = Level.model_validate(canned["Level"])
    engine = next(p for p in top.parts if p.id == "engine")
    sub = json_copy(canned["Level"])
    sub["external_links"] = [
        {"external": "api", "part": "engine", "direction": "in", "label": "prompts"},       # kept
        {"external": "router", "part": "api", "direction": "out", "label": "results"},      # kept
        {"external": "ghost", "part": "api", "direction": "in", "label": "x"},              # not a neighbour
        {"external": "api", "part": "nope", "direction": "in", "label": "x"},               # unknown part
    ]
    fp = FakeProvider({"Level": sub})
    lvl = generate_level(fp, ix, [engine], emit=lambda _: None, parent=top)
    user = fp.calls[0]["user"]
    assert "API server (id api) sends to Engine: prompts" in user
    assert "Engine sends to Router (id router): results" in user
    assert [(x.external, x.part) for x in lvl.external_links] == [("api", "engine"), ("router", "api")]


def json_copy(o):
    import json
    return json.loads(json.dumps(o))
