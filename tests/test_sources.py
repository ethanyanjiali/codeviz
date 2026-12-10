"""Sources: git URL handling and user-facing clone errors (D-024)."""

import subprocess

import pytest

from codeviz.errors import UserError
from codeviz.sources import (classify_git_error, clone_name, is_git_url, normalize_git_url,
                             resolve_source)

GH = "https://github.com/acme/widgets"


def test_normalize_browser_urls():
    assert normalize_git_url(GH + "/tree/main/src") == GH
    assert normalize_git_url(GH + "/blob/main/README.md?plain=1#L3") == GH
    assert normalize_git_url(GH + "/") == GH
    assert normalize_git_url("git@ghe.corp.com:team/api.git") == "git@ghe.corp.com:team/api.git"
    assert is_git_url(GH + "/tree/dev") and clone_name(normalize_git_url(GH + "/tree/dev")) == "widgets"


@pytest.mark.parametrize("stderr,kind,needle", [
    ("Cloning into '/x'...\nremote: Repository not found.\nfatal: repository 'https://ghe.corp.com/t/r/' not found",
     "not_found", "--hostname ghe.corp.com"),
    ("Cloning into '/x'...\nfatal: could not read Username for 'https://ghe.corp.com': terminal prompts disabled",
     "auth", "gh auth login --hostname ghe.corp.com"),
    ("git@ghe.corp.com: Permission denied (publickey).\nfatal: Could not read from remote repository.",
     "auth", "ssh -T git@ghe.corp.com"),
    ("fatal: unable to access 'https://ghe.corp.com/t/r/': Could not resolve host: ghe.corp.com", "network", "VPN"),
    ("fatal: unable to access '...': SSL certificate problem: unable to get local issuer certificate", "tls", "sslCAInfo"),
    ("fatal: Remote branch dev not found in upstream origin", "not_found", "/tree/"),
    ("fatal: something odd", "git", "details"),
])
def test_classify_git_error(stderr, kind, needle):
    url = "git@ghe.corp.com:t/r.git" if "publickey" in stderr else "https://ghe.corp.com/t/r"
    e = classify_git_error(stderr, url)
    assert e.kind == kind and needle in e.hint and e.detail == stderr.strip()
    assert "Cloning into" not in e.title


def test_github_com_hint_has_no_hostname_flag():
    e = classify_git_error("remote: Repository not found.", GH)
    assert "`gh auth login` then `gh auth setup-git`" in e.hint


def test_local_path_errors_are_user_errors(tmp_path):
    with pytest.raises(UserError) as ei:
        resolve_source(str(tmp_path / "nope"), tmp_path)
    assert ei.value.kind == "input"


def _git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _make_remote(path):
    path.mkdir(parents=True)
    _git("init", "-q", cwd=path)
    (path / "a.py").write_text("x = 1\n")
    _git("-c", "user.email=t@t", "-c", "user.name=t", "add", ".", cwd=path)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=path)


def test_failed_clone_is_classified_and_cleaned_up(tmp_path, monkeypatch):
    # A git URL pointing at a missing local repo fails like a real "not found".
    url = "https://example.invalid/acme/widgets"
    monkeypatch.setattr("codeviz.sources.subprocess.run", _fake_clone_fail)
    with pytest.raises(UserError) as ei:
        resolve_source(url, tmp_path / "clones")
    assert ei.value.kind == "network"
    assert not (tmp_path / "clones" / "widgets").exists()


def _fake_clone_fail(cmd, **kw):
    dest = cmd[-1]
    import pathlib
    pathlib.Path(dest).mkdir(parents=True, exist_ok=True)          # git leaves a partial folder
    return subprocess.CompletedProcess(cmd, 128, "", "Cloning into 'x'...\nfatal: Could not resolve host: example.invalid")


def test_leftover_partial_clone_is_replaced_and_name_clash_disambiguated(tmp_path, monkeypatch):
    clones = tmp_path / "clones"
    (clones / "widgets").mkdir(parents=True)                         # partial folder, no .git
    remote_a, remote_b = tmp_path / "a" / "widgets", tmp_path / "b" / "widgets"
    _make_remote(remote_a)
    _make_remote(remote_b)
    real_run = subprocess.run

    def run(cmd, **kw):  # map the fake https URLs onto the local remotes
        cmd = [str(remote_a) if c == "https://h/a/widgets" else str(remote_b) if c == "https://h/b/widgets" else c
               for c in cmd]
        return real_run(cmd, **kw)
    monkeypatch.setattr("codeviz.sources.subprocess.run", run)
    monkeypatch.setattr("codeviz.sources._origin", lambda d: "https://h/a/widgets")
    pa = resolve_source("https://h/a/widgets", clones, emit=lambda m: None)
    assert pa.name == "widgets" and (pa / "a.py").exists()
    pb = resolve_source("https://h/b/widgets", clones, emit=lambda m: None)
    assert pb.name == "b-widgets"                                    # same name, different repo


def test_job_carries_error_info():
    import time
    from codeviz.jobs import JobManager

    def boom(emit):
        raise UserError("Repository not found", "hint", "detail", "not_found")
    jm = JobManager(workers=1)
    j = jm.submit("index", "t", boom)
    for _ in range(100):
        if j.status == "error":
            break
        time.sleep(0.01)
    d = j.to_dict()
    assert d["error"] == "Repository not found"
    assert d["error_info"] == {"kind": "not_found", "title": "Repository not found", "hint": "hint", "detail": "detail"}
    assert not any("Traceback" in line for line in d["log"])


def test_incomplete_inherited_git_config_env_is_repaired(tmp_path, monkeypatch):
    """D-039: GIT_CONFIG_KEY_0 without GIT_CONFIG_VALUE_0 (an empty value dropped on app launch)
    used to make every clone fail with "missing config value GIT_CONFIG_VALUE_0"."""
    import subprocess
    from codeviz.sources import _clone, repair_git_config_env
    src = tmp_path / "upstream"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(src), *args], check=True, capture_output=True)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.https://example.com/.helper")      # value missing
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "http.https://example.com/.followRedirects")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", "true")
    monkeypatch.delenv("GIT_CONFIG_VALUE_0", raising=False)
    broken = subprocess.run(["git", "ls-remote", str(src)], capture_output=True, text=True)
    assert broken.returncode != 0 and "GIT_CONFIG_VALUE_0" in broken.stderr        # the reported failure
    dest = _clone(f"file://{src}", tmp_path / "clones", lambda m: None, False)    # Codeviz repairs it
    assert (dest / "a.py").exists()
    env = {"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_KEY_2": "c.d"}
    repair_git_config_env(env)
    assert env == {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_KEY_2": "c.d", "GIT_CONFIG_VALUE_0": ""}
