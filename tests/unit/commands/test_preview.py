from click.testing import CliRunner

from gitcode_cli.commands.preview import preview_group


def test_sample_prompts():
    result = CliRunner().invoke(preview_group, ["prompter"], input="red\ndemo\ndummy-secret\ny\nsample/demo\n")
    assert result.exit_code == 0 and "Confirmed" in result.output and "dummy-secret" not in result.output
    result = CliRunner().invoke(preview_group, ["prompter", "confirm-deletion"], input="no\n")
    assert "Cancelled" in result.output and "color" not in result.output
    assert CliRunner().invoke(preview_group, ["prompter", "unknown"]).exit_code == 2
