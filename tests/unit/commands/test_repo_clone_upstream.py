"""Named upstream registration. All metadata is synthetic; Git is real and offline."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from gitcode_cli import repo_clone_upstream as mod
from gitcode_cli.cli import main
from gitcode_cli.errors import GCError

pytestmark = pytest.mark.skipif(os.name != "posix", reason="opt-in POSIX mode")
CHILD = "test/fork"
PARENT = "upstream/project"
CURL = "https://gitcode.com/test/fork.git"
PURL = "https://gitcode.com/upstream/project.git"


@pytest.fixture
def details(monkeypatch):
    rows = {
        CHILD: {
            "id": 10,
            "full_name": CHILD,
            "fork": True,
            "parentfull_name": PARENT,
            "parent": {"id": 20, "full_name": PARENT, "url": "https://api.gitcode.com/api/v5/repos/test/fork"},
        },
        PARENT: {"id": 20, "full_name": PARENT},
    }
    calls = []

    def read(kind, path, params, token, parts, *, strict_json):
        assert kind == "Repository detail" and params == {} and token == "fake-test-token" and strict_json
        assert path == "/repos/" + parts[0]
        calls.append(parts[0])
        return rows[parts[0]], {}, None

    monkeypatch.setattr(mod, "bounded_json_response", read)
    return rows, calls


@pytest.fixture
def native(tmp_path, monkeypatch):
    # All normal Git plumbing is real. Only the HTTPS remote-helper executable
    # is replaced to serve one local upload-pack and forbid all other targets.
    git = shutil.which("git")
    assert git
    helper_dir = tmp_path / "exec"
    helper_dir.mkdir()
    real_helpers = Path(subprocess.check_output([git, "--exec-path"], text=True).strip())
    for binary in real_helpers.iterdir():
        if binary.name != "git-remote-https":
            (helper_dir / binary.name).symlink_to(binary)
    helper = helper_dir / "git-remote-https"
    helper.write_text(
        "#!/bin/sh\n"
        'test "$2" = "https://gitcode.com/test/fork.git" || exit 93\n'
        'test -z "${GC_TOKEN+x}" || exit 94\n'
        'echo requested >> "$W07_LOG"\n'
        'exec git remote-ext "$1" "git-upload-pack $W07_SOURCE"\n'
    )
    helper.chmod(0o755)
    for key in list(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("GC_TOKEN", "fake-test-token")
    source = tmp_path / "source"
    source.mkdir()
    log = tmp_path / "log"
    monkeypatch.setenv("W07_LOG", str(log))
    monkeypatch.setenv("W07_SOURCE", str(source))

    def local(path, *args):
        return subprocess.check_output([git, "-C", str(path), *args], text=True).strip()

    local(source, "-c", "init.defaultBranch=main", "init", "-q")
    (source / "marker").write_text("child bytes\n")
    local(source, "add", "marker")
    local(source, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "test")
    original = mod._git

    def confined(git, cwd, env, *args, **kwargs):
        # Not a runtime option. Only tests install this constrained remote helper.
        return original(
            git, cwd, {**env, "GIT_EXEC_PATH": str(helper_dir), "GIT_ALLOW_PROTOCOL": "https"}, *args, **kwargs
        )

    monkeypatch.setattr(mod, "_git", confined)
    return local, source, log


def _call(dest, *extra):
    return CliRunner().invoke(main, ["repo", "clone", CHILD, str(dest), "--upstream-remote-name", "team", *extra])


def test_installed_git_registers_verified_parent_without_fetch(native, details, tmp_path):
    git, source, log = native
    dest = tmp_path / "work"
    result = _call(dest)
    assert result.exit_code == 0, (result.output, result.exception)
    assert details[1] == [CHILD, PARENT]
    assert log.read_text() == "requested\n"
    assert (dest / "marker").read_bytes() == (source / "marker").read_bytes()
    assert git(dest, "rev-parse", "HEAD") == git(source, "rev-parse", "HEAD")
    assert git(dest, "rev-parse", "--abbrev-ref", "@{u}") == "origin/main"
    assert git(dest, "remote").splitlines() == ["origin", "team"]
    assert git(dest, "remote", "get-url", "--all", "--", "origin") == CURL
    for args in [(), ("--push",)]:
        assert git(dest, "remote", "get-url", *args, "--all", "--", "team") == PURL
    assert not git(dest, "for-each-ref", "refs/remotes/team")
    assert not git(dest, "status", "--porcelain")
    assert "fake-test-token" not in (dest / ".git" / "config").read_text()


@pytest.mark.parametrize(
    "case",
    [
        "parent-absent",
        "parent-self",
        "not-fork",
        "parent-hint-mismatch",
        "parent-id-bool",
        "parent-actual-id",
        "parent-actual-name",
        "child-name",
        "malformed",
    ],
)
def test_identity_refuses_before_checkout(native, details, tmp_path, case):
    rows, calls = details
    a, b = rows[CHILD], rows[PARENT]
    if case == "parent-absent":
        a.pop("parent")
    elif case == "parent-self":
        a["parent"]["id"] = a["id"]
    elif case == "not-fork":
        a["fork"] = 1
    elif case == "parent-hint-mismatch":
        a["parentfull_name"] = "other/project"
    elif case == "parent-id-bool":
        a["parent"]["id"] = True
    elif case == "parent-actual-id":
        b["id"] = 99
    elif case == "parent-actual-name":
        b["full_name"] = "other/project"
    elif case == "child-name":
        a["full_name"] = "other/fork"
    else:
        a["parent"]["full_name"] = "https://host.invalid/a.git"
    dest = tmp_path / "work"
    r = _call(dest)
    assert r.exit_code and calls and not dest.exists() and not native[2].exists()


@pytest.mark.parametrize(
    "setting",
    [
        "url.https://elsewhere.invalid/.insteadOf",
        "url.https://elsewhere.invalid/.pushInsteadOf",
        "includeIf.gitdir:/future/repository/.path",
        "init.templateDir",
        "remote.team.url",
        "credential.helper",
        "core.hooksPath",
        "filter.demo.smudge",
    ],
)
def test_refuses_git_configuration_before_network_or_destination(tmp_path, native, details, setting):
    git, source, log = native
    git(source, "config", "--global", setting, "fake-test-marker")
    dest = tmp_path / "new"
    r = _call(dest)
    assert r.exit_code and "fixed-host" in r.output and "fake-test-marker" not in r.output
    assert not log.exists() and not details[1] and not dest.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["x/y", "--upstream-remote-name", "origin"],
        ["x/y", "--upstream-remote-name", "HEAD"],
        ["x/y", "--upstream-remote-name", "team", "--no-upstream"],
        ["x/y", "--upstream-remote-name=team", "--", "--depth", "1"],
        ["x/y", "--upstream-remote-name=team", "--upstream-remote-name=t"],
        ["x/y", "--upstream-remote-name=team", "-umirror"],
        ["x/y", "--upstream-remote-name=team", "dest", "extra"],
        ["https://foreign.invalid/x/y", "--upstream-remote-name=team"],
        ["x/y.git", "--upstream-remote-name=team"],
    ],
)
def test_invalid_mode_creates_no_request(args, details, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(main, ["repo", "clone", *args])
    assert r.exit_code and not details[1] and not list(tmp_path.iterdir())


def test_preserves_existing_path_and_symlink(tmp_path, native, details):
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "marker").write_text("mine")
    link = tmp_path / "link"
    link.symlink_to(existing, target_is_directory=True)
    for path in (existing, link):
        assert _call(path).exit_code
    assert not details[1] and not native[2].exists() and (existing / "marker").read_text() == "mine"


def test_postclone_failure_never_removes_checkout_or_claims_success(tmp_path, native, details, monkeypatch):
    def fail(*args, **kwargs):
        raise GCError("configuration mismatch")

    monkeypatch.setattr(mod, "_verify", fail)
    dest = tmp_path / "work"
    r = _call(dest)
    assert r.exit_code == 1 and "inspection" in r.output
    assert (dest / "marker").read_text() == "child bytes\n"
    assert native[0](dest, "remote") == "origin"


@pytest.mark.parametrize(
    "name,value",
    [
        ("PATH", ".:/usr/bin"),
        ("HOME", "relative/home"),
        ("GIT_CONFIG_GLOBAL", "project.conf"),
        ("SSH_ASKPASS", "/bin/false"),
        ("GIT_DIR", ".git"),
    ],
)
def test_refuses_context_sensitive_git_environment(name, value, monkeypatch, tmp_path, native, details):
    monkeypatch.setenv(name, value)
    dest = tmp_path / "never"
    with pytest.raises(GCError, match="configuration"):
        mod.named_clone(CHILD, str(dest), "team", "fake-test-token")
    assert not dest.exists() and not details[1]


def test_real_metadata_requests_are_bounded_fixed_origin_bearer_only(respx_mock):
    import httpx

    fields = {
        CHILD: {
            "id": 10,
            "full_name": CHILD,
            "fork": True,
            "parentfull_name": PARENT,
            "parent": {"id": 20, "full_name": PARENT, "url": "https://other.invalid/never"},
        },
        PARENT: {"id": 20, "full_name": PARENT},
    }
    for name, payload in fields.items():
        respx_mock.get("https://api.gitcode.com/api/v5/repos/" + name).mock(
            return_value=httpx.Response(200, json=payload)
        )
    assert mod._identities(CHILD, "synthetic-token") == (CHILD, PARENT)
    assert len(respx_mock.calls) == 2
    for call, name in zip(respx_mock.calls, fields):
        request = call.request
        assert request.method == "GET"
        assert str(request.url) == "https://api.gitcode.com/api/v5/repos/" + name
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        assert "cookie" not in request.headers and "private-token" not in request.headers


def test_secret_in_canonical_case_is_refused(details):
    rows, _ = details
    rows[CHILD]["full_name"] = "test/Fork"
    with pytest.raises(GCError):
        # The real transport separately rejects credentials in requested targets;
        # here the distinct canonical casing is returned by an upstream response.
        from unittest.mock import patch

        with patch.object(mod, "_detail", side_effect=[rows[CHILD], rows[PARENT]]):
            mod._identities(CHILD, "Fork")


@pytest.mark.parametrize("source", ["absolute-path", "config-global", "symlinked-dotgitconfig", "colon-parent"])
def test_prospective_checkout_cannot_supply_config_or_executable(tmp_path, native, details, monkeypatch, source):
    dest = tmp_path / "notyet"
    if source == "absolute-path":
        monkeypatch.setenv("PATH", f"{dest}/bin:" + os.environ["PATH"])
    elif source == "config-global":
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(dest / "project-config"))
    elif source == "symlinked-dotgitconfig":
        (tmp_path / ".gitconfig").symlink_to(dest / "project-config")
    else:
        parent = tmp_path / "with:separator"
        parent.mkdir()
        dest = parent / "notyet"
    r = _call(dest)
    assert r.exit_code and not details[1] and not native[2].exists() and not dest.exists()


def test_pins_one_canonical_executable_from_preflight_through_readback(tmp_path, native, details, monkeypatch):
    original = shutil.which("git")
    assert original
    executable = Path(original).resolve(strict=True)
    alias = tmp_path / "git-alias"
    alias.symlink_to(executable)
    lookups, calls = [], []
    run = subprocess.run

    def pick(name, *, path):
        lookups.append((name, path))
        return str(alias)

    def trace(argv, **kwargs):
        calls.append((argv, kwargs["cwd"]))
        return run(argv, **kwargs)

    monkeypatch.setattr(mod, "which", pick)
    monkeypatch.setattr(mod.subprocess, "run", trace)
    dest = tmp_path / "work"
    result = _call(dest)
    assert result.exit_code == 0, (result.output, result.exception)
    assert lookups == [("git", os.pathsep.join(os.get_exec_path()))]
    assert len(calls) == 8 and all(argv[0] == str(executable) for argv, _ in calls)
    assert calls[0][1] == tmp_path and calls[0][0][2] == "config"
    assert all(cwd == dest for _, cwd in calls[1:])
    assert calls[1][0][3] == "clone" and calls[-1][0][1:3] == ["remote", "get-url"]
    assert details[1] == [CHILD, PARENT] and native[2].read_text() == "requested\n"


@pytest.mark.parametrize("invalid", ["missing", "relative", "dangling", "inside", "non-executable", "directory"])
def test_executable_choice_rejects_noncanonical_invalid_or_checkout_candidate(tmp_path, monkeypatch, invalid):
    dest = tmp_path / "work"
    dest.mkdir()
    untrusted, non_executable, alias = dest / "git", tmp_path / "unexecutable", tmp_path / "alias"
    untrusted.write_text("")
    untrusted.chmod(0o700)
    non_executable.write_text("")
    alias.symlink_to(tmp_path / "missing" if invalid == "dangling" else untrusted)
    selected = {
        "missing": None,
        "relative": "git",
        "dangling": str(alias),
        "inside": str(alias),
        "non-executable": str(non_executable),
        "directory": str(tmp_path),
    }
    monkeypatch.setattr(mod, "which", lambda name, *, path: selected[invalid])
    with pytest.raises(GCError, match="native Git executable"):
        mod._git_executable(dest, {"PATH": str(tmp_path)})


def test_dangling_git_choice_cannot_start_metadata_or_clone(tmp_path, native, details, monkeypatch):
    alias = tmp_path / "dangling"
    alias.symlink_to(tmp_path / "nowhere")
    monkeypatch.setattr(mod, "which", lambda name, *, path: str(alias))
    dest = tmp_path / "work"
    result = _call(dest)
    assert result.exit_code == 1 and "native Git executable" in result.output
    assert not details[1] and not native[2].exists() and not dest.exists()
