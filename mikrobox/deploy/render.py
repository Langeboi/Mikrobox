"""Fill {{placeholders}} in a template and turn it into console-safe RouterOS lines."""

from __future__ import annotations

import re

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class TemplateError(ValueError):
    pass


def placeholders(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for m in PLACEHOLDER.finditer(text):
        seen.setdefault(m.group(1))
    return list(seen)


def render(text: str, values: dict[str, object]) -> str:
    missing = [k for k in placeholders(text) if k not in values]
    if missing:
        raise TemplateError("template needs values for: " + ", ".join(missing))
    return PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), text)


def format_name(pattern: str, n: int) -> str:
    """'sw-{n}' -> 'sw-3', 'ap-{n:02}' -> 'ap-03'. A pattern without {n} gets '-<n>' appended."""
    if "{n" not in pattern:
        return f"{pattern}-{n}"
    try:
        return pattern.format(n=n)
    except (KeyError, IndexError, ValueError) as e:
        raise TemplateError(f"bad name pattern {pattern!r}: {e}") from None


def script_lines(script: str, comment_prefixes: tuple[str, ...], routeros: bool) -> list[str]:
    """Turn a template into the commands to type, one per line, for any platform."""
    if routeros:
        return console_lines(script)
    out = []
    for raw in script.splitlines():
        line = raw.strip()
        if not line or line.startswith(comment_prefixes):
            continue
        out.append(line)
    return out


def console_lines(script: str) -> list[str]:
    """Split a .rsc script into commands that can be typed at a RouterOS prompt one by one.

    Comments and blank lines go, backslash continuations are joined, and a multi-line
    { ... } block is folded onto one line with ';' between its statements, because the
    console runs each line as soon as Enter is pressed.
    """
    logical: list[str] = []
    buf = ""
    for raw in script.splitlines():
        line = raw.rstrip()
        if not buf and line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            buf += line[:-1]
            continue
        buf += line
        if buf.strip():
            logical.append(buf.strip())
        buf = ""
    if buf.strip():
        logical.append(buf.strip())

    out: list[str] = []
    block: list[str] = []
    depth = 0
    for line in logical:
        depth += _brace_delta(line)
        block.append(line)
        if depth <= 0:
            out.append(_join_block(block))
            block, depth = [], 0
    if block:
        raise TemplateError("unbalanced { } in script")
    return out


def _join_block(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    joined = parts[0]
    for p in parts[1:]:
        sep = " " if joined.endswith("{") or p.startswith("}") else "; "
        joined += sep + p
    return joined


def _brace_delta(line: str) -> int:
    delta, in_str, esc = 0, False, False
    for ch in line:
        if esc:
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == '"':
            in_str = not in_str
        elif not in_str and ch == "{":
            delta += 1
        elif not in_str and ch == "}":
            delta -= 1
    return delta
