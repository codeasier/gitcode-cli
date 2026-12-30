from __future__ import annotations

import click

from ..config import SETTINGS, edit_config, get_setting, load_config, set_setting
from ..config_cache import clear_api_cache
from ..helptext import GCSectionGroup, set_gc_help
from ..utils import safe_echo


def gitcode_host(option: str, *, expose_value: bool = True):
    def validate(_ctx: click.Context, _param: click.Parameter, values: tuple[str, ...]) -> bool:
        if any(not host.isascii() or host.lower() != "gitcode.com" for host in values):
            raise click.UsageError("Only gitcode.com is supported.")
        return bool(values)

    return click.option(
        "-h",
        option,
        "host",
        multiple=True,
        metavar="HOST",
        callback=validate,
        expose_value=expose_value,
        help="Select gitcode.com only.",
    )


@click.group("config", cls=GCSectionGroup, help="Manage non-secret gc preferences.")
def config_group() -> None:
    pass


set_gc_help(
    config_group,
    gc_arguments_help=[
        "git_protocol: https (default) or ssh for clones and new remotes. Existing remotes stay unchanged.",
        "prompt: enabled (default) or disabled for interactive input.",
        "editor: trusted executable name or absolute path, optionally followed by --wait or -w.",
        "browser: trusted executable name or absolute path, optionally followed by --new-window or --new-tab.",
        "Use an empty value to restore the default editor or browser. Do not put credentials in settings.",
        "Host settings override global defaults. Credentials are managed separately by gc auth.",
    ],
    gc_examples=[
        "gc config set git_protocol ssh --host gitcode.com",
        'gc config set editor "code --wait"',
        "gc config list -h gitcode.com",
    ],
)


@config_group.command("get", help="Print a global setting or the effective setting for a host.")
@click.argument("key")
@gitcode_host("--host")
def config_get(key: str, host: bool) -> None:
    safe_echo(get_setting(key, host=host))


@config_group.command("set", help="Set git_protocol, prompt, editor or browser. See `gc config --help` for values.")
@click.argument("key")
@click.argument("value")
@gitcode_host("--host")
def config_set(key: str, value: str, host: bool) -> None:
    with edit_config() as data:
        set_setting(data, key, value, host=host)


@config_group.command("list", help="List global or effective host settings, including defaults.")
@gitcode_host("--host")
def config_list(host: bool) -> None:
    data = load_config()
    rows = [f"{key}={get_setting(key, host=host, data=data)}" for key in SETTINGS]
    safe_echo("\n".join(rows))


config_group.add_command(config_list, "ls")
set_gc_help(config_list, gc_aliases=["ls"])


@config_group.command("clear-cache", help="Remove managed gc api --cache responses, including expired entries.")
def config_clear_cache() -> None:
    count = clear_api_cache()
    safe_echo(f"Removed {count} cached API response(s).")
