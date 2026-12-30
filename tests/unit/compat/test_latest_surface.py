"""Every gh path and flag must match gc or have a recorded, reviewable exception."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

from gitcode_cli.compat import CompatStatus, iter_entries

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "gh-cli-compat"


def test_latest_gh_surface():
    baseline = json.loads((FIXTURES / "gh_surface.json").read_text(encoding="utf-8"))
    assert baseline["version"] == "2.108.0"
    assert len(baseline["commands"]) == 243
    assert sum(map(len, baseline["commands"].values())) == 1197
    compare = runpy.run_path(str(FIXTURES / "compare.py"))
    differences = compare["differences"]()
    assert compare["field_differences"]() == json.loads((FIXTURES / "gh_field_gaps.json").read_text(encoding="utf-8"))
    expected = json.loads((FIXTURES / "gh_gaps.json").read_text(encoding="utf-8"))
    assert differences == expected
    registered = {(e.command, e.flag.split("/")[-1] if e.flag else None): e.status for e in iter_entries()}
    for path, options in baseline["commands"].items():
        if differences.get(path, []) is None:
            continue
        if not any(child.startswith(path + " ") for child in baseline["commands"]):
            assert registered[path, None] != CompatStatus.NOT_IN_CLI
        for names in options:
            if names not in differences.get(path, []):
                assert registered[path, names.split(",")[-1]] != CompatStatus.NOT_IN_CLI
    absent = {}
    for entry in iter_entries(statuses=[CompatStatus.NOT_IN_CLI]):
        absent.setdefault(entry.command, set()).update(entry.flag.split("/") if entry.flag else [None])
    for path, flags in differences.items():
        if flags is None:
            assert None in absent.get(path, set()) or any(child.startswith(path + " ") for child in absent), path
        else:
            for flag in flags:
                if (path, flag) == ("repo clone", "-u"):
                    # Reserved for Git upload-pack. The long option is direct-only.
                    assert registered[path, "--upstream-remote-name"] == CompatStatus.IMPLEMENTED
                    continue
                assert flag.split(",")[-1] in absent.get(path, set()), (path, flag)
