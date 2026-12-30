"""Run with the path of a trusted native gh binary to refresh the CLI surface."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def capture(binary: str, home: str) -> dict:
    # Do not include local aliases, extensions or authenticated account details.
    env = {"HOME": home, "GH_CONFIG_DIR": home, "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1", "PATH": os.defpath}

    def gh(*args: str) -> str:
        return subprocess.check_output([binary, *args], cwd=home, env=env, text=True, encoding="utf-8")

    version = gh("--version").split()[2]
    commands = {}
    json_fields = {}
    for depth, usage in re.findall(r"^(#+) gh (.+)$", gh("help", "reference"), re.M):
        if len(depth) < 2:
            continue
        path = usage.split()[: len(depth) - 1]
        flags = {}
        section = ""
        for line in gh("help", *path).splitlines():
            if line and not line.startswith(" "):
                section = line
            if section == "JSON FIELDS" and line.startswith(" "):
                json_fields.setdefault(" ".join(path), []).extend(re.findall(r"\w+", line))
            if section not in {"FLAGS", "INHERITED FLAGS"} or not line.strip().startswith("-"):
                continue
            label = re.split(r"\s{2,}", line.strip())[0].replace("[=true|false]", "")
            names, _, argument = label.replace(", ", ",").partition(" ")
            if names == "--help":
                continue
            flags[names] = bool(argument)
        commands[" ".join(path)] = flags
    return {"version": version, "commands": commands, "json_fields": json_fields}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        snapshot = capture(str(Path(sys.argv[1]).resolve()), home)
    Path(__file__).with_name("gh_surface.json").write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
