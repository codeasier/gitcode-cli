import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.compat import CompatStatus, iter_entries
from gitcode_cli.gh_proxy import ProxyError, validate_gitcode_command
from gitcode_cli.helptext import GCSectionCommand


def test_real_entrypoint_exposes_direct_api():
    result = CliRunner().invoke(main, ["api", "--help"])
    assert result.exit_code == 0, result.output
    assert isinstance(main.commands["api"], GCSectionCommand)
    assert "gc api ENDPOINT [flags]" in result.output
    for heading in ("USAGE", "FLAGS", "INHERITED FLAGS", "EXAMPLES", "LEARN MORE"):
        assert heading in result.output
    for value in ("{branch}", "key[subkey]", "@file", "--hostname", "--template", "--verbose", "Bearer"):
        assert value in result.output


def test_api_registry_describes_only_direct_options():
    entries = list(iter_entries(groups=["api"]))
    assert entries and all(not entry.proxy_allowed for entry in entries)
    implemented = {
        option
        for entry in entries
        if entry.flag and entry.status == CompatStatus.IMPLEMENTED
        for option in (entry.flag, *entry.aliases)
    }
    assert implemented == {opt for param in main.commands["api"].params for opt in param.opts if opt.startswith("-")}
    assert {entry.flag for entry in entries if entry.status == CompatStatus.NOT_IN_CLI} == {
        "--preview",
    }


def test_raw_api_is_not_transparently_routed_by_gh():
    with pytest.raises(ProxyError, match="refusing to fall back"):
        validate_gitcode_command(["api", "repos/owner/repo"])
