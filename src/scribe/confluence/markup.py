"""Body preparation: a small Markdown subset to Confluence storage XHTML, and a safety check for raw storage XHTML.

Raw HTML in Markdown is escaped, never passed through. Supported: headings, paragraphs, bold, italic, inline and
fenced code, links (http, https, mailto, relative), block quotes, nested bullet/numbered lists, pipe tables and rules.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET

from scribe.confluence.errors import ConfluenceError
from scribe.constants import CONFLUENCE_FORMATS, CONFLUENCE_MAX_BODY_BYTES

_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(r"(?:-{3,}|\*{3,}|_{3,})\s*$")
_FENCE = re.compile(r"```\s*([A-Za-z0-9_+-]*)\s*$")
_BULLET = re.compile(r"(\s*)[-*+]\s+(.*)")
_NUMBER = re.compile(r"(\s*)\d+[.)]\s+(.*)")
_TABLE_SEP = re.compile(r"\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
# Bold may wrap balanced single-mark italics (`**a *b***`); the plain forms are the fallback.
_BOLD = re.compile(
    r"\*\*(?!\*\*)([^*]*(?:\*[^*\n]+\*[^*]*)*)\*\*|__(?!__)([^_]*(?:_[^_\n]+_[^_]*)*)__"
    r"|\*\*(.+?)\*\*|__(.+?)__"
)
_ITALIC = re.compile(r"(?<![\w*])\*([^*\n]+?)\*(?![\w*])|(?<![\w_])_([^_\n]+?)_(?![\w_])")
_SAFE_URL = re.compile(r"(?:https?://|mailto:|/|#)", re.IGNORECASE)
_NAMED_ENTITY = re.compile(r"&(?!(?:amp|lt|gt|quot|apos);)[A-Za-z][A-Za-z0-9]*;")
_XML_WRAP = '<root xmlns:ac="urn:scribe:ac" xmlns:ri="urn:scribe:ri">{}</root>'


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def _emphasis(escaped: str) -> str:
    escaped = _BOLD.sub(lambda m: f"<strong>{next(g for g in m.groups() if g)}</strong>", escaped)
    return _ITALIC.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", escaped)


def _inline_plain(text: str) -> str:
    """Format emphasis only inside text and link labels; link destinations are escaped and never reformatted."""
    out: list[str] = []
    last = 0
    for match in _LINK.finditer(text):
        out.append(_emphasis(_escape(text[last : match.start()])))
        label, url = match.group(1), match.group(2)
        if _SAFE_URL.match(url):
            href = html.escape(url, quote=True)
            out.append(f'<a href="{href}">{_emphasis(_escape(label))}</a>')
        else:
            out.append(_emphasis(_escape(label)))
        last = match.end()
    out.append(_emphasis(_escape(text[last:])))
    return "".join(out)


def _inline(text: str) -> str:
    parts = text.split("`")
    if len(parts) % 2 == 0:  # unbalanced backtick: treat all of it as plain text
        return _inline_plain(text)
    return "".join(
        f"<code>{_escape(part)}</code>" if index % 2 else _inline_plain(part) for index, part in enumerate(parts)
    )


def _code_macro(language: str, lines: list[str]) -> str:
    code = "\n".join(lines).replace("]]>", "]]]]><![CDATA[>")
    param = f'<ac:parameter ac:name="language">{_escape(language)}</ac:parameter>' if language else ""
    return (
        f'<ac:structured-macro ac:name="code">{param}'
        f"<ac:plain-text-body><![CDATA[{code}]]></ac:plain-text-body></ac:structured-macro>"
    )


def _list_marker(line: str) -> tuple[int, str, str] | None:
    for tag, pattern in (("ul", _BULLET), ("ol", _NUMBER)):
        match = pattern.fullmatch(line.expandtabs(4))
        if match:
            return len(match.group(1)), tag, match.group(2)
    return None


def _render_list(items: list[tuple[int, str, str]]) -> str:
    out: list[str] = []
    stack: list[tuple[int, str]] = []  # (indent, tag) of each open list
    for indent, tag, text in items:
        while stack and indent < stack[-1][0]:
            out.append(f"</li></{stack.pop()[1]}>")
        if stack and indent == stack[-1][0]:
            if stack[-1][1] != tag:
                out.append(f"</li></{stack.pop()[1]}>")
                out.append(f"<{tag}>")
                stack.append((indent, tag))
            else:
                out.append("</li>")
        else:
            out.append(f"<{tag}>")
            stack.append((indent, tag))
        out.append(f"<li>{_inline(text)}")
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _render_table(rows: list[str]) -> str:
    head = "".join(f"<th>{_inline(c)}</th>" for c in _cells(rows[0]))
    body = "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in _cells(r)) + "</tr>" for r in rows[2:])
    return f"<table><tbody><tr>{head}</tr>{body}</tbody></table>"


def markdown_to_storage(source: str) -> str:
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            out.append(f"<p>{_inline(' '.join(part.strip() for part in paragraph))}</p>")
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        fence = _FENCE.fullmatch(stripped)
        if fence:
            flush()
            code: list[str] = []
            index += 1
            while index < len(lines) and lines[index].strip() != "```":
                code.append(lines[index])
                index += 1
            out.append(_code_macro(fence.group(1), code))
            index += 1
            continue
        if not stripped:
            flush()
        elif _RULE.fullmatch(stripped):
            flush()
            out.append("<hr />")
        elif heading := _HEADING.fullmatch(stripped):
            flush()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif stripped.startswith(">"):
            flush()
            quote: list[str] = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quote.append(lines[index].strip().lstrip(">").strip())
                index += 1
            out.append(f"<blockquote><p>{_inline(' '.join(quote))}</p></blockquote>")
            continue
        elif _list_marker(line):
            flush()
            items: list[tuple[int, str, str]] = []
            while index < len(lines) and (marker := _list_marker(lines[index])):
                items.append(marker)
                index += 1
            out.append(_render_list(items))
            continue
        elif (
            "|" in stripped
            and index + 1 < len(lines)
            and "-" in lines[index + 1]
            and _TABLE_SEP.fullmatch(lines[index + 1])
        ):
            flush()
            rows = [line, lines[index + 1]]
            index += 2
            while index < len(lines) and "|" in lines[index]:
                rows.append(lines[index])
                index += 1
            out.append(_render_table(rows))
            continue
        else:
            paragraph.append(line)
        index += 1
    flush()
    return "".join(out)


def check_storage(value: str) -> str:
    """Refuse storage XHTML that is not well formed or that declares entities or a doctype."""
    lowered = value.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise ConfluenceError("Storage body must not declare a doctype or entities")
    try:
        ET.fromstring(_XML_WRAP.format(_NAMED_ENTITY.sub("&#160;", value)))
    except ET.ParseError as exc:
        raise ConfluenceError(f"Storage body is not well-formed XHTML: {exc}") from exc
    return value


def prepare_body(text: str, fmt: str) -> str:
    """Return validated storage XHTML for `text` in `fmt` ("markdown" or "storage")."""
    if fmt not in CONFLUENCE_FORMATS:
        raise ConfluenceError(f"Unknown body format {fmt!r}; use one of {CONFLUENCE_FORMATS}")
    storage = check_storage(markdown_to_storage(text) if fmt == "markdown" else text)
    if len(storage.encode("utf-8")) > CONFLUENCE_MAX_BODY_BYTES:
        raise ConfluenceError(f"Body exceeds {CONFLUENCE_MAX_BODY_BYTES} bytes")
    if not storage.strip():
        raise ConfluenceError("Body is empty")
    return storage
