"""Offline tests for the shared gh-style structured output path."""

import sys

import click
import pytest

from gitcode_cli import formatters
from gitcode_cli.formatters import output_result, render_template


def test_project_before_streaming_jq(monkeypatch, capsys):
    def query(data, expression):
        assert data == [{"title": "题", "mergedAt": "now"}]
        assert expression == ".[]"
        return ["题", [1, 2], {"ok": True}, None, False, 0, ""]

    monkeypatch.setattr(formatters, "apply_jq", query)
    output_result([{"title": "题", "merged_at": "now", "other": 123}], "title, mergedAt", ".[]", None, None)
    assert capsys.readouterr().out == '题\n[1,2]\n{"ok":true}\nnull\nfalse\n0\n\n'


def test_empty_jq_and_compact_json(monkeypatch, capsys):
    monkeypatch.setattr(formatters, "apply_jq", lambda *_: [])
    output_result([], "title", "empty", None, None)
    assert capsys.readouterr().out == ""
    output_result({"b": None, "a": "中"}, "b,a", None, None, None)
    assert capsys.readouterr().out == '{"b": null, "a": "中"}\n'
    with pytest.raises(click.UsageError):
        output_result([], "title", ".", "{{.}}", None)


def test_cli_jq_lines_preserve_arrays_and_unicode():
    assert formatters._parse_jq_output('[]\n[1]\n"a\u2028b"\n') == [[], [1], "a\u2028b"]


def test_template_output_projection_and_explicit_newlines(capsys):
    rows = [{"title": "one", "hidden": True}, {"title": "two"}]
    output_result(rows, "title", None, "{{range .}}{{.hidden}}{{println .title}}{{end}}", None)
    assert capsys.readouterr().out == "one\ntwo\n"
    output_result(rows, "title", None, "{{len .}}:{{(index . 0).title}}", None)
    assert capsys.readouterr().out == "2:one"


def test_nested_bindings_and_root():
    template = (
        "{{ $prefix := .name }}{{range $i, $row := .rows}}"
        "{{if $i}}, {{end}}{{with $row.owner}}{{$prefix}}/{{.login}}"
        "{{else}}{{$.name}}/unknown{{end}}:"
        "{{range .tags}}{{.}}{{else}}none{{end}}{{end}}"
    )
    data = {"name": "org", "rows": [{"owner": {"login": "a"}, "tags": ["x", "y"]}, {}]}
    assert render_template(data, template) == "org/a:xy, org/unknown:none"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ('{{.labels | pluck "name" | join ", "}}', "bug, abc"),
        ("{{range $k, $v := .dict}}{{$k}}={{$v}};{{end}}", "a=false;b=true;"),
        ("{{if not .labels}}no{{else if gt (len .labels) 1}}many{{else}}one{{end}}", "many"),
        ("{{if and .missing (index .labels 10)}}bad{{else}}ok{{end}}", "ok"),
        ('{{or .missing (index .labels 0 "name")}}', "bug"),
        ('{{if and (hasPrefix "bug" .title) (hasSuffix "x" .title) (contains "fi" .title)}}yes{{end}}', "yes"),
        ('{{regexMatch "^bug" .title}} {{ne .title ""}} {{eq .title "x" "bugfix"}}', "true true true"),
        ('{{printf "%03d %q %v %t %%" 7 .title .dict true}}', '007 "bugfix" map[a:false b:true] true %'),
        ('a \n {{- /* comment */ -}}  {{print `}}|` "\\t" "ok"}}', "a}}|\tok"),
        ('{{urlquery "a + b"}} {{slice .title 0 3}} {{truncate 5 .title}}', "a+%2B+b bug bu..."),
        ('{{.mergedAt | timefmt "Mon Jan 02 2006 15:04:05 Z07:00"}}', "Thu Jan 01 2026 03:04:05 Z"),
        ('{{range .labels}}{{tablerow .name "x"}}{{end}}{{tablerender}}!', "bug  x\nabc  x\n!"),
        ('{{tablerow "a" 1}}{{tablerow "long" 2}}', "a     1\nlong  2\n"),
        ('{{autocolor "red" .title}} {{hyperlink "https://example.invalid" "link"}}', "bugfix link"),
        ('{{color "red" "x"}}', "\033[31mx\033[0m"),
    ],
)
def test_formatting_helpers(template, expected, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    data = {
        "title": "bugfix",
        "dict": {"b": True, "a": False},
        "labels": [{"name": "bug"}, {"name": "abc"}],
        "merged_at": "2026-01-01T03:04:05Z",
    }
    assert render_template(data, template) == expected


@pytest.mark.parametrize(
    "template",
    [
        "{{range .}}",
        "{{end}}",
        "{{else}}",
        "{{}}",
        "{{.x",
        "{{unknown .}}",
        "{{len (}}",
        "{{index . 10}}",
        "{{. | }}",
        "{{range 1}}{{end}}",
        "{{ $bad }}",
        "{{len}}",
        '{{printf "%999999999s" "x"}}',
        '{{printf "%s"}}',
        '{{regexMatch "{"}}',
    ],
)
def test_invalid_templates_are_cli_errors(template):
    with pytest.raises(click.ClickException, match="template error"):
        render_template([], template)
