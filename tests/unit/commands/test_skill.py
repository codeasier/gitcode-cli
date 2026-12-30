import base64
import json
import os
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.commands import _skill_files as files
from gitcode_cli.commands import _skill_state as state
from gitcode_cli.commands.skill import skill_group
from gitcode_cli.context import AppContext

DOC = b"---\nname: demo\ndescription: Sample\n---\nHello\n"
SHA = "a" * 40
PATH = "skills/demo/SKILL.md"


@pytest.fixture
def local(tmp_path, monkeypatch, tmp_config_dir):
    if os.name != "posix":
        pytest.skip("Local skill operations require POSIX")
    monkeypatch.chdir(tmp_path.resolve())
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    source = tmp_path / "source"
    doc = source / PATH
    doc.parent.mkdir(parents=True)
    doc.write_bytes(DOC)
    return doc


@pytest.fixture
def run():
    app = MagicMock()

    def invoke(*args, ok=True, answer=None):
        result = CliRunner().invoke(skill_group, args, obj={"app": app}, input=answer)
        assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
        return result.output

    return invoke


def test_local_copy_list_validation(local, run):
    asset = local.parent / "scripts/tool"
    asset.parent.mkdir()
    asset.write_bytes(b"\x00binary")
    assert "demo\tskills/demo" in run("add", "--from-local", "source")
    assert "Nothing published" in run("publish", "source", "--dry-run")
    run("install", "--from-local", "source", "--all", "--dir", "out")
    dest = local.parents[3] / "out/demo"
    assert (dest / "SKILL.md").read_bytes() == DOC
    assert (dest / "scripts/tool").read_bytes() == asset.read_bytes()
    rows = json.loads(run("ls", "--dir", "out", "--json", "skillName,scope,sourceURL"))
    assert rows == [{"skillName": "demo", "scope": "custom", "sourceURL": local.parents[2].as_uri()}]
    assert "already exists" in run("add", "--from-local", "source", "demo", "--dir", "out", ok=False)


def test_hidden_project_and_user(local, run):
    base = local.parents[3]
    (base / ".git").mkdir()
    (base / "source/skills").rename(base / "source/.hidden")
    args = ("install", "source", "--from-local", ".hidden/demo")
    run(*args, ok=False)
    run(*args, "--allow-hidden-dirs")
    run(*args, "--allow-hidden-dirs", "--scope", "user", "--agent", "claude-code")
    assert ".agents/skills/demo" in run("list", "--scope", "project", "--agent", "codex")
    assert ".claude/skills/demo" in run("list", "--scope", "user")


def test_single_directory(local, run):
    run("publish", str(local.parent), "--dry-run")
    run("install", str(local.parent), "--from-local", "--all", "--dir", "out")
    assert (local.parents[3] / "out/demo/SKILL.md").read_bytes() == DOC


@pytest.mark.parametrize("target", ["asset", "source", "parent", "destination", "hardlink", "fifo"])
def test_unsafe_local_paths(local, run, target):
    base = local.parents[3]
    outside = base / "outside"
    outside.mkdir()
    asset = local.parent / "extra"
    if target == "asset":
        asset.symlink_to(outside)
    elif target == "source":
        local.unlink()
        local.symlink_to(outside / "secret")
    elif target == "parent":
        (base / "out").symlink_to(outside)
    elif target == "destination":
        (base / "out").mkdir()
        (base / "out/demo").symlink_to(outside)
    elif target == "hardlink":
        os.link(local, asset)
    else:
        os.mkfifo(asset)
    run("add", "--from-local", "source", "demo", "--dir", "out", ok=False)
    assert not list(outside.iterdir())


@pytest.mark.parametrize("bad", [b"\xff", b"no fields", DOC.replace(b"demo", b"../x"), DOC.replace(b"Sample", b"[]")])
def test_invalid_manifest(local, run, bad):
    local.write_bytes(bad)
    run("publish", "--dry-run", "source", ok=False)
    run("add", "source", "--from-local", "--dir", "out", "--all", ok=False)
    assert not (local.parents[3] / "out").exists()


@pytest.mark.parametrize("limit", ["MAX_FILE", "MAX_FILES", "MAX_TOTAL", "MAX_ENTRIES"])
def test_local_limits(local, run, monkeypatch, limit):
    monkeypatch.setattr(files, limit, 0)
    run("add", "source", "--from-local", "--dir", "out", "--all", ok=False)
    assert not (local.parents[3] / "out").exists()


def remote(path=PATH, mode="100644", data=DOC):
    app = MagicMock()
    app.client.return_value.get.side_effect = [
        {"default_branch": "main", "id": 42},
        {"sha": SHA},
        {"tree": [{"path": path, "type": "blob", "mode": mode}]},
        {"type": "file", "encoding": "base64", "content": base64.b64encode(data).decode()},
    ]
    return app


def test_preview_and_commit_pinning():
    app = remote(data=DOC + b"\x1b[31m")
    result = CliRunner().invoke(skill_group, ["show", "org/repo", "demo"], obj={"app": app})
    assert result.exit_code == 0 and "Hello" in result.output and "\x1b" not in result.output
    app.client.return_value.get.assert_called_with("/repos/org/repo/contents/" + PATH, params={"ref": SHA})


def test_remote_copy(local):
    result = CliRunner().invoke(skill_group, ["add", "org/repo", "demo", "--dir", "out"], obj={"app": remote()})
    assert result.exit_code == 0, result.output
    assert (local.parents[3] / "out/demo/SKILL.md").read_bytes() == DOC


@pytest.mark.parametrize("change", [{"size": 0}, {"path": "other"}, {"content": "!"}, {"truncated": True}])
def test_invalid_remote_file(local, change):
    app = remote()
    responses = list(app.client.return_value.get.side_effect)
    responses[-1].update(change)
    app.client.return_value.get.side_effect = responses
    result = CliRunner().invoke(skill_group, ["install", "org/repo", "demo", "--dir", "out"], obj={"app": app})
    assert result.exit_code == 1 and "Error:" in result.output
    assert not (local.parents[3] / "out").exists()


@pytest.mark.parametrize("path", ["../demo", "/demo", "x//y", "x\\y", ".git/x", "x\x1b", "a/" * 20 + "x"])
def test_remote_unsafe_path(path):
    app = remote(path=path + "/SKILL.md")
    result = CliRunner().invoke(skill_group, ["preview", "org/repo", "demo"], obj={"app": app})
    assert result.exit_code == 1 and app.client.return_value.get.call_count == 3


def test_remote_link():
    app = remote(mode="120000")
    result = CliRunner().invoke(skill_group, ["preview", "org/repo", "demo"], obj={"app": app})
    assert result.exit_code == 1 and app.client.return_value.get.call_count == 3


@pytest.mark.parametrize(
    "args",
    [
        ["publish", "--fix"],
        ["publish", "--tag", "v1"],
        ["add", "org/repo", "--force"],
        ["add", "org/repo", "--upstream"],
        ["show", "github.com/org/repo"],
        ["preview", "org/repo", "../demo"],
    ],
)
def test_no_fallback(args):
    app = MagicMock()
    result = CliRunner().invoke(skill_group, args, obj={"app": app})
    assert result.exit_code in (1, 2) and "Error:" in result.output
    app.client.assert_not_called()


def test_local_update(local, run):
    run("install", "source", "demo", "--from-local", "--dir", "out")
    dest = local.parents[3] / "out/demo/SKILL.md"
    args = ("update", "--all", "--dir", "out")
    assert "up to date" in run(*args)
    local.write_bytes(DOC + b"changed")
    assert "->" in run(*args, "--dry-run")
    run(*args, answer="n\n")
    assert dest.read_bytes() == DOC
    assert "Updated demo" in run(*args, answer="y\n")
    assert dest.read_bytes() == local.read_bytes()
    assert next(dest.parents[1].glob(".gc-*/.previous/SKILL.md")).read_bytes() == DOC
    assert "up to date" in run(*args)
    dest.write_bytes(b"modified")
    assert "local changes" in run(*args, "--force", ok=False)
    assert dest.read_bytes() == b"modified"


def test_untrusted_project_metadata(local, run):
    (local.parent / ".gc-source.json").write_text('{"repository":"/secret"}')
    assert "unmanaged" in run("update", "--dir", "source/skills", "--all")


@pytest.fixture
def pending_update(local, run, tmp_config_dir):
    (local.parent / "asset").write_bytes(b"original")
    run("install", "source", "demo", "--from-local", "--dir", "out")
    local.write_bytes(DOC + b"new version")
    (local.parent / "asset").write_bytes(b"new asset")
    return local.parents[3] / "out/demo", next((tmp_config_dir / "skill-sources").glob("*.json"))


@pytest.mark.parametrize("failure", ["activate", "save"])
def test_update_rolls_back_and_allows_retry(pending_update, run, monkeypatch, failure):
    dest, record = pending_update
    original = record.read_bytes()
    args = ("update", "demo", "--dir", "out")
    with monkeypatch.context() as patch:
        if failure == "save":
            patch.setattr(state, "save", MagicMock(side_effect=OSError("disk full")))
        else:

            def rename(src, dst, **kwargs):
                if src == dst == "demo":
                    raise OSError("activation failed")
                os.rename(src, dst, **kwargs)

            # Replace only the state module's binding, leaving pytest's filesystem intact.
            proxy = MagicMock(wraps=os)
            proxy.rename.side_effect = rename
            patch.setattr(state, "os", proxy)
        assert "Cannot access" in run(*args, answer="y\n", ok=False)
    assert (dest / "SKILL.md").read_bytes() == DOC
    assert (dest / "asset").read_bytes() == b"original"
    assert record.read_bytes() == original
    assert "Updated demo" in run(*args, answer="y\n")
    assert (dest / "asset").read_bytes() == b"new asset"
    assert record.read_bytes() != original


@pytest.mark.parametrize("change", ["source", "file"])
def test_recheck_after_confirmation(pending_update, run, monkeypatch, change):
    dest, record = pending_update

    def confirm(*args, **kwargs):
        if change == "source":
            record.unlink()
        else:
            (dest / "asset").write_bytes(b"concurrent edit")
        return True

    monkeypatch.setattr("gitcode_cli.commands.skill.click.confirm", confirm)
    result = run("update", "--dir", "out", ok=False)
    assert ("provenance changed" if change == "source" else "local changes") in result
    assert (dest / "SKILL.md").read_bytes() == DOC
    assert (dest / "asset").read_bytes() == (b"original" if change == "source" else b"concurrent edit")


@pytest.mark.parametrize("change", ["wrong-name", "relative", "checksum", "permissions", "symlink"])
def test_reject_untrusted_provenance(pending_update, run, change):
    dest, record = pending_update
    item = json.loads(record.read_bytes())
    if change == "permissions":
        record.parent.chmod(0o755)
    elif change == "symlink":
        moved = record.rename(record.with_suffix(".other"))
        record.symlink_to(moved)
    else:
        if change == "wrong-name":
            item["path"] = "skills/other"
        elif change == "relative":
            item["source"]["repository"] = "project"
        else:
            item["checksum"] = "invalid"
        record.write_text(json.dumps(item))
    result = run("update", "--dir", "out", "--force", answer="y\n", ok=False)
    assert "Replace this skill" not in result
    assert (dest / "SKILL.md").read_bytes() == DOC


@pytest.mark.parametrize("limit", ["MAX_FILES", "MAX_TOTAL"])
def test_bound_installed_content(pending_update, run, monkeypatch, limit):
    dest, _ = pending_update
    monkeypatch.setattr(files, limit, 1)
    assert "installed" in run("update", "--dir", "out", "--dry-run", ok=False).lower()
    assert (dest / "SKILL.md").read_bytes() == DOC


def test_missing_source_does_not_fall_back_to_same_name(local, pending_update, run):
    dest, _ = pending_update
    local.parent.rename(local.parents[2] / "demo")
    assert "Original skill path is missing" in run("update", "--dir", "out", ok=False)
    assert (dest / "SKILL.md").read_bytes() == DOC


def test_ambiguous_name_and_exact_path(local, run):
    other = local.parents[2] / "skills/author/demo"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_bytes(DOC + b"author")
    args = ("install", "--from-local", "source", "--dir", "out")
    assert "Ambiguous" in run(*args, "demo", ok=False)
    assert "Duplicate destination" in run(*args, "--all", ok=False)
    assert not (local.parents[3] / "out").exists()
    run(*args, "skills/author/demo/SKILL.md")
    assert (local.parents[3] / "out/demo/SKILL.md").read_bytes() == DOC + b"author"


def test_refuse_parent_path_and_hidden_assets(local, run):
    args = ("install", "--from-local", "source", "demo", "--dir")
    assert "without '..'" in run(*args, "other/../out", ok=False)
    (local.parent / ".env").write_text("synthetic")
    assert "Hidden skill assets" in run(*args, "out", ok=False)
    assert not (local.parents[3] / "out").exists()


@pytest.mark.parametrize(
    ("index", "response", "message"),
    [
        (0, {"id": "bad\nid"}, "repository ID"),
        (0, {}, "default branch"),
        (1, {"sha": "main"}, "resolve skill version"),
        (2, {"truncated": True}, "truncated"),
        (2, {"tree": {}}, "oversized"),
        (2, {"tree": [None]}, "tree entry"),
        (2, {"tree": [{"type": "tree", "path": "skills"}] * 2}, "Duplicate"),
        (2, {"tree": [{"type": "blob", "path": ".hidden/" + PATH}]}, "No matching"),
        (3, {"type": "symlink", "encoding": "base64"}, "base64 skill file"),
    ],
)
def test_remote_rejects_invalid_source(local, index, response, message):
    app = remote()
    client = app.client()
    client.get.side_effect = [*list(client.get.side_effect)[:index], response]
    args = ["install", "org/repo", "demo", "--dir", "out"]
    result = CliRunner().invoke(skill_group, args, obj={"app": app})
    assert result.exit_code == 1 and message in result.output
    assert client.get.call_count == index + 1
    assert not (local.parents[3] / "out").exists()


def test_missing_repository_id_disables_update(local):
    app = remote()
    client = app.client()
    client.get.side_effect = [{"default_branch": "main"}, *list(client.get.side_effect)[1:]]
    runner = CliRunner()
    args = ["install", "org/repo", "demo", "--dir", "out"]
    result = runner.invoke(skill_group, args, obj={"app": app})
    assert result.exit_code == 0 and "updates are disabled" in result.output
    client.get.reset_mock()
    result = runner.invoke(skill_group, ["update", "--dir", "out", "--force"], obj={"app": app})
    assert result.exit_code == 1 and "Cannot verify" in result.output
    client.get.assert_not_called()


def test_insecure_tracking_directory(local, run, tmp_config_dir):
    (tmp_config_dir / "skill-sources").symlink_to(local.parent)
    run("install", "source", "demo", "--from-local", "--dir", "out", ok=False)
    assert not (local.parents[3] / "out").exists()


def test_corrupt_record(local, run, tmp_config_dir):
    run("install", "source", "demo", "--from-local", "--dir", "out")
    next((tmp_config_dir / "skill-sources").glob("*.json")).write_text("[]")
    assert "Invalid skill provenance" in run("update", "--dir", "out", ok=False)


def test_group_help(tmp_config_dir):
    result = CliRunner().invoke(main, ["skill", "--help"])
    assert result.exit_code == 0 and "AVAILABLE COMMANDS" in result.output and "install:" in result.output
    result = CliRunner().invoke(main, ["skill", "search", "--help"])
    assert result.exit_code == 0 and "JSON FIELDS" in result.output and "skillName" in result.output


def test_main_search(tmp_config_dir, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(AppContext, "client", lambda self: client)
    client.get.return_value = [
        {"id": 1, "full_name": "org/demo", "stargazers_count": 5},
        {"id": 2, "full_name": "other/demo"},
    ]
    args = ["skill", "search", "demo", "--owner", "org", "--json", "repo,skillName,stars"]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert "Repository candidates only" in result.output
    assert json.loads(result.stdout.splitlines()[-1]) == [{"repo": "org/demo", "skillName": None, "stars": 5}]
    client.get.assert_called_once_with("/search/repositories", params={"q": "demo", "page": 1, "per_page": 15})
    client.close.assert_called_once()


def test_main_remote_update(local, monkeypatch):
    client = remote().client()
    monkeypatch.setattr(AppContext, "client", lambda self: client)
    args = ["skill", "install", "org/repo", "demo@v1", "--dir", "out"]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    args = ["skill", "update", "demo", "--dir", "out"]
    assert "pinned" in CliRunner().invoke(main, args).output
    responses = list(remote(data=DOC + b"v2").client().get.side_effect)
    client.get.side_effect = [{"id": 7, "default_branch": "main"}, *responses[1:]]
    result = CliRunner().invoke(main, [*args, "--unpin"], input="y\n")
    assert result.exit_code == 1 and "identity changed" in result.output
    client.get.side_effect = responses
    result = CliRunner().invoke(main, [*args, "--unpin"], input="y\n")
    assert result.exit_code == 0, result.output
    assert (local.parents[3] / "out/demo/SKILL.md").read_bytes() == DOC + b"v2"
    client.post.assert_not_called()


@pytest.mark.parametrize("case", ["deny", "mismatch", "moved", "confirm"])
def test_publish_existing_tag(local, monkeypatch, case):
    client = remote(data=DOC + (b"extra" if case == "mismatch" else b"")).client()
    monkeypatch.setattr(AppContext, "client", lambda self: client)
    tags = [{"name": "v1", "commit": {"sha": SHA}}]
    final = [{"name": "v1", "commit": {"sha": "b" * 40}}] if case == "moved" else tags
    client.get.side_effect = [tags, *client.get.side_effect, final]
    payload = {"name": "v1", "tag_name": "v1", "body": "Agent skills:\n- demo", "target_commitish": SHA}
    client.post.return_value = payload
    args = ["-R", "org/repo", "skill", "publish", "source", "--tag", "v1"]
    result = CliRunner().invoke(main, args, input="n\n" if case == "deny" else "y\n")
    assert result.exit_code == int(case in ("mismatch", "moved")), (result.output, result.exception)
    if case == "confirm":
        client.post.assert_called_once_with("/repos/org/repo/releases", json=payload)
    else:
        client.post.assert_not_called()
