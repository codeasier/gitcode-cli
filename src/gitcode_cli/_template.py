"""A JSON-only subset of Go text/template and gh's formatting helpers."""

from __future__ import annotations

import json
import operator
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import click


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + " ".join(map(_text, value)) + "]"
    if isinstance(value, dict):
        return "map[" + " ".join(f"{k}:{_text(value[k])}" for k in sorted(value)) + "]"
    return str(value)


def _index(value, *keys):
    for key in keys:
        if isinstance(value, dict):
            value = value.get(key)
        elif isinstance(value, (str, list)) and isinstance(key, int) and key >= 0:
            value = value[key]
        else:
            raise ValueError("invalid index")
    return value


def _printf(fmt, *args):
    values = iter(args)

    def replace(match):
        flags, verb = match.groups()
        if verb == "%":
            return "%"
        try:
            value = next(values)
        except StopIteration as exc:
            raise ValueError("missing printf argument") from exc
        if any(int(n) > 10000 for n in re.findall(r"\d+", flags)):
            raise ValueError("excessive printf width")
        if verb in "svtq":
            value = json.dumps(_text(value), ensure_ascii=False) if verb == "q" else _text(value)
            verb = "s"
        return ("%" + flags + verb) % value

    return re.sub(r"%([-+# 0-9.]*)(v|s|q|d|t|f|g|e|x|X|o|c|%)", replace, fmt)


_LAYOUT = {
    "2006": "%Y",
    "06": "%y",
    "January": "%B",
    "Jan": "%b",
    "01": "%m",
    "Monday": "%A",
    "Mon": "%a",
    "02": "%d",
    "15": "%H",
    "03": "%I",
    "04": "%M",
    "05": "%S",
    "PM": "%p",
    "MST": "%Z",
    "-0700": "%z",
}


def _timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _timefmt(layout, value):
    stamp = _timestamp(value)
    offset = stamp.strftime("%z")
    zone = offset[:3] + ":" + offset[3:]
    fields = {k: stamp.strftime(v) for k, v in _LAYOUT.items()}
    fields.update(
        {
            "-07:00": zone,
            "Z07:00": "Z" if zone == "+00:00" else zone,
            "1": str(stamp.month),
            "2": str(stamp.day),
            "3": str(stamp.hour % 12 or 12),
        }
    )
    return re.sub("|".join(sorted(fields, key=len, reverse=True)), lambda m: fields[m[0]], layout)


def _timeago(value):
    seconds = (datetime.now(timezone.utc) - _timestamp(value)).total_seconds()
    for size, unit in [(31536000, "year"), (2592000, "month"), (86400, "day"), (3600, "hour"), (60, "minute")]:
        if seconds >= size:
            count = int(seconds // size)
            return f"about {count} {unit}{'s' if count != 1 else ''} ago"
    return "less than a minute ago"


def _color(style, value):
    name, _, modifiers = style.partition(":")
    colors = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"]
    codes = [str(colors.index(name) + 30)] if name in colors else []
    if "b" in modifiers or name == "bold":
        codes.insert(0, "1")
    if name == "gray":
        codes.append("90")
    return f"\033[{';'.join(codes)}m{value}\033[0m" if codes else value


def _print(*args):
    result = []
    for i, arg in enumerate(args):
        if i and not isinstance(arg, str) and not isinstance(args[i - 1], str):
            result.append(" ")
        result.append(_text(arg))
    return "".join(result)


_FUNCTIONS = {
    "len": lambda v: len(v.encode()) if isinstance(v, str) else len(v),
    "index": _index,
    "slice": lambda v, start, end=None: v[start:end],
    "not": operator.not_,
    "eq": lambda v, other, *rest: v in (other, *rest),
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
    "print": _print,
    "printf": _printf,
    "println": lambda *args: " ".join(map(_text, args)) + "\n",
    "urlquery": lambda *args: quote_plus(_print(*args)),
    "join": lambda sep, items: sep.join(map(_text, items)),
    "pluck": lambda key, items: [item[key] for item in items if isinstance(item, dict) and key in item],
    "contains": lambda sub, s: sub in s,
    "hasPrefix": lambda prefix, s: s.startswith(prefix),
    "hasSuffix": lambda suffix, s: s.endswith(suffix),
    "regexMatch": lambda pattern, s: bool(re.search(pattern, s)),
    "truncate": lambda n, s: s if len(s) <= n else s[: max(0, n - 3)] + "..."[: max(0, n)],
    "color": _color,
    "autocolor": lambda style, s: _color(style, s) if sys.stdout.isatty() else s,
    "hyperlink": lambda url, s: f"\033]8;;{url}\033\\{s}\033]8;;\033\\" if sys.stdout.isatty() else s,
    "timefmt": _timefmt,
    "timeago": _timeago,
}


class _Table:
    def __init__(self):
        self.rows: list[list[str]] = []

    def add(self, *values):
        self.rows.append(list(map(_text, values)))

    def render(self):
        rows, self.rows = self.rows, []
        widths: dict[int, int] = {}
        for row in rows:
            for i, cell in enumerate(row):
                widths[i] = max(widths.get(i, 0), len(cell))
        return "".join("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() + "\n" for row in rows)


# Scan quoted literals atomically so embedded pipes, parentheses and closing
# braces cannot change the structure of an action.
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|`[^`]*`|/\*.*?\*/|-?\}\}|\s+|:=|\)(?:\.\w+)*|[(,|=]|[^\s"`(),|=}]+', re.S)


def _actions(source):
    pos = 0
    while (start := source.find("{{", pos)) >= 0:
        text = source[pos:start]
        pos = start + 2
        if source[pos : pos + 1] == "-" and source[pos + 1 : pos + 2].isspace():
            text = text.rstrip()
            pos += 1
        if text:
            yield text
        tokens = []
        while True:
            match = _TOKEN.match(source, pos)
            if not match:
                raise ValueError("unclosed action")
            token, pos = match[0], match.end()
            if token in ("}}", "-}}"):
                if token == "-}}":
                    while pos < len(source) and source[pos].isspace():
                        pos += 1
                break
            if not token.isspace():
                tokens.append(token)
        if not tokens:
            raise ValueError("empty action")
        if not tokens[0].startswith("/*"):
            yield tokens
    if pos < len(source):
        yield source[pos:]


@dataclass
class _Action:
    kind: str
    pipeline: list
    names: list[str] = field(default_factory=list)
    body: list = field(default_factory=list)
    otherwise: list = field(default_factory=list)


def _pipeline(tokens):
    commands: list[list[Any]] = [[]]
    stack = []
    for token in tokens:
        if token == "(":
            stack.append(commands)
            commands = [[]]
        elif token.startswith(")"):
            if not stack or not commands[-1]:
                raise ValueError("unexpected )")
            nested, commands = commands, stack.pop()
            commands[-1].append((nested, token.split(".")[1:]))
        elif token == "|":
            if not commands[-1]:
                raise ValueError("empty pipeline")
            commands.append([])
        else:
            if (
                token.isalpha()
                and token not in _FUNCTIONS
                and token not in ("true", "false", "nil", "and", "or", "tablerow", "tablerender")
            ):
                raise ValueError(f'function "{token}" not defined')
            commands[-1].append(token)
    if stack or not commands[-1]:
        raise ValueError("incomplete pipeline")
    return commands


def _action(tokens):
    kind = tokens.pop(0) if tokens[0] in ("range", "if", "with") else "value"
    names = []
    if ":=" in tokens:
        split = tokens.index(":=")
        names = tokens[:split:2]
        if (
            not names
            or not all(re.fullmatch(r"\$\w+", n) for n in names)
            or (split != 1 and not (kind == "range" and split == 3 and tokens[1] == ","))
        ):
            raise ValueError("invalid variable declaration")
        tokens = tokens[split + 1 :]
    return _Action(kind, _pipeline(tokens), names)


def _parse(source):
    root: list = []
    block = root
    stack: list[tuple[list, _Action]] = []
    for tokens in _actions(source):
        if isinstance(tokens, str):
            block.append(tokens)
            continue
        if tokens[0] == "end":
            if not stack or len(tokens) != 1:
                raise ValueError("unexpected end")
            block, _ = stack.pop()
            continue
        chained = tokens[0] == "else"
        if chained:
            if not stack or block is stack[-1][1].otherwise:
                raise ValueError("unexpected else")
            block = stack[-1][1].otherwise
            tokens.pop(0)
            if not tokens:
                continue
            if tokens[0] not in ("if", "with"):
                raise ValueError("expected if or with after else")
        action = _action(tokens)
        block.append(action)
        if action.kind != "value":
            if chained:
                stack[-1] = (stack[-1][0], action)
            else:
                stack.append((block, action))
            block = action.body
    if stack:
        raise ValueError("missing end")
    return root


def _lookup(value, path):
    for key in path:
        if not isinstance(value, dict):
            return None
        value = (value.get("mergedAt") or value.get("merged_at")) if key == "mergedAt" else value.get(key)
    return value


def _evaluate(commands, dot, scope, functions):
    def resolve(token):
        if isinstance(token, tuple):
            nested, path = token
            return _lookup(_evaluate(nested, dot, scope, functions), path)
        if token == ".":
            return dot
        if token.startswith((".", "$")):
            name, *path = token.split(".")
            return _lookup(scope[name] if name else dot, path)
        if token.startswith("`"):
            return token[1:-1]
        if token == "nil":
            return None
        return json.loads(token)

    result: Any = None
    for i, (first, *args) in enumerate(commands):
        if first in ("and", "or"):
            pending = [result] if i else []
            if not args and not pending:
                raise ValueError("missing logical operand")
            for arg in args:
                result = resolve(arg)
                if bool(result) == (first == "or"):
                    break
            else:
                if pending:
                    result = pending[0]
        elif isinstance(first, str) and first in functions:
            values = [resolve(arg) for arg in args]
            if i:
                values.append(result)
            result = functions[first](*values)
        elif args or i:
            raise ValueError("expected function")
        else:
            result = resolve(first)
    return result


def _iterations(value, names, child):
    if not isinstance(value, (dict, list)):
        raise ValueError("range requires a list or map")
    pairs = sorted(value.items()) if isinstance(value, dict) else enumerate(value)
    for key, item in pairs:
        local = child.copy()
        if names:
            local[names[-1]] = item
        if len(names) == 2:
            local[names[0]] = key
        yield item, local


def _render(block, dot, scope, functions):
    for node in block:
        if isinstance(node, str):
            yield node
            continue
        value = _evaluate(node.pipeline, dot, scope, functions)
        if node.kind == "value":
            if node.names:
                scope[node.names[0]] = value
            else:
                yield _text(value)
            continue
        child = scope.copy()
        if node.names:
            child[node.names[-1]] = value
        if not value:
            yield from _render(node.otherwise, dot, child, functions)
        elif node.kind == "range":
            for item, local in _iterations(value, node.names, child):
                yield from _render(node.body, item, local, functions)
        else:
            yield from _render(node.body, value if node.kind == "with" else dot, child, functions)


def render_template(data, template: str, *, implicit_rows: bool = False) -> str:
    try:
        nodes = _parse(template)
        table = _Table()
        functions = dict(_FUNCTIONS, tablerow=table.add, tablerender=table.render)

        def render(value):
            return "".join(_render(nodes, value, {"$": value}, functions))

        # Keep gc's implicit iteration only for simple field substitutions.
        if (
            implicit_rows
            and isinstance(data, list)
            and re.search(r"{{\s*\.\w", template)
            and all(
                isinstance(n, str)
                or (n.kind == "value" and not n.names and len(n.pipeline) == 1 and len(n.pipeline[0]) == 1)
                for n in nodes
            )
        ):
            return "".join(line if line.endswith("\n") else line + "\n" for line in map(render, data))
        return render(data) + table.render()
    except (
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        OverflowError,
        RecursionError,
        StopIteration,
        re.error,
    ) as exc:
        raise click.ClickException(f"template error: {exc}") from exc
