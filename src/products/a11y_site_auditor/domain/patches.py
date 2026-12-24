"""Small edits in the source for problems with a mechanical fix. Formatting is left as it was."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bs4 import Tag

from .css import attr
from .page import Page, clean

if TYPE_CHECKING:
    from .audit import Finding

_CONTEXT = 3  # unchanged lines around a change in a patch file


@dataclass(frozen=True)
class Patch:
    start: int
    old: str
    new: str
    check: str  # what a person should confirm

    @property
    def end(self) -> int:
        return self.start + len(self.old)

    def apply(self, source: str) -> str:
        return source[: self.start] + self.new + source[self.end:]


def set_attr(tag: str, name: str, value: str) -> str:
    """Sets one attribute in an opening tag and leaves the rest untouched."""
    new = f'{name}="{html.escape(value, quote=True)}"'
    quoted = [m.span() for m in re.finditer(r""""[^"]*"|'[^']*'""", tag)]
    attribute = rf"""[\s"'/]{re.escape(name)}(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+))?(?=[\s/>"'])"""
    for m in re.finditer(attribute, tag, re.I):
        at = m.start() + 1
        if not any(a < at < b - 1 for a, b in quoted):
            return tag[:at] + new + tag[m.end():]
    start = re.match(r"<[^\s/>]+", tag)
    end = start.end() if start else 0
    return f"{tag[:end]} {new}{tag[end:]}"


def propose(page: Page, f: Finding, lang: str | None) -> Patch | None:
    """An edit that has not been tested yet."""
    if f.rule == "page-title":
        return _add_title(page)
    tag = page.tag_at(f.start)
    if tag is None:
        return None
    patch = _label_field(page, f, tag) if f.rule == "form-label" else _change_attribute(f, tag, lang)
    return patch if patch and patch.old != patch.new else None


def _add_title(page: Page) -> Patch | None:
    head, h1 = page.soup.find("head"), page.soup.find("h1")
    text = page.text(h1) if h1 else ""
    if head is None or not text or page.soup.find("title"):
        return None
    at = page.offset(head) + len(page.tag_source(head))
    title = f"\n<title>{html.escape(text, quote=False)}</title>"
    return Patch(at, "", title, "Taken from the main heading. Add the site name if titles repeat.")


def _change_attribute(f: Finding, tag: Tag, lang: str | None) -> Patch | None:
    def change(name: str, value: str, check: str) -> Patch:
        return Patch(f.start, f.snippet, set_attr(f.snippet, name, value), check)

    match f.rule:
        case "html-lang" if lang:
            return change("lang", lang, f"Confirm that this page is written in {lang}.")
        case "zoom-blocked":
            parts = [p.strip() for p in attr(tag, "content").split(",")]
            kept = [p for p in parts if p and not re.match(r"(user-scalable|maximum-scale)\s*=", p, re.I)]
            content = ", ".join(kept) or "width=device-width, initial-scale=1"
            return change("content", content, "Check the page layout when zoomed in.")
        case "tabindex-positive":
            return change("tabindex", "0", "Check that the tab order now follows the page.")
        case "autocomplete":
            check = "Right only if the field is about the person who fills in the form."
            return change("autocomplete", f.data["token"], check)
        case "contrast":
            style = attr(tag, "style")
            new = re.sub(
                r"((?:^|;)\s*color\s*:\s*)[^;!]+", lambda m: m[1] + f.data["suggested"], style, count=1, flags=re.I
            )
            return change("style", new, "Check that the new colour suits the design.") if new != style else None
    return None


def _label_field(page: Page, f: Finding, tag: Tag) -> Patch | None:
    label = tag.find_previous_sibling()
    if label is not None and label.name == "label" and not attr(label, "for") and page.text(label):
        if attr(tag, "id") and not label.find(["input", "select", "textarea"]):
            source = page.tag_source(label)
            new = set_attr(source, "for", attr(tag, "id"))
            return Patch(page.offset(label), source, new, "Check that the text in front belongs to this field.")
        return None
    if text := clean(attr(tag, "placeholder")):
        check = "Copied from the placeholder. A visible label is better for everyone."
        return Patch(f.start, f.snippet, set_attr(f.snippet, "aria-label", text), check)
    return None


def usable(source: str, patches: Sequence[Patch]) -> list[Patch]:
    """The patches that fit this source, in order. When two touch the same text, the first one wins."""
    kept: list[Patch] = []
    for p in sorted(patches, key=lambda p: p.start):
        if source[p.start: p.end] == p.old and (not kept or p.start >= max(kept[-1].end, kept[-1].start + 1)):
            kept.append(p)
    return kept


def apply_patches(source: str, patches: Sequence[Patch]) -> str:
    for p in reversed(usable(source, patches)):
        source = p.apply(source)
    return source


def unified_diff(name: str, source: str, patches: Sequence[Patch]) -> str:
    """A patch for `patch -p1` or `git apply`. The changes are known, so nothing has to be compared."""
    lines = re.findall(r"[^\n]*\n|[^\n]+", source)
    changes = _changed_lines(lines, usable(source, patches))
    if not changes:
        return ""
    end = "\t" if " " in name else ""
    out, shift = [f"--- a/{name}{end}\n", f"+++ b/{name}{end}\n"], 0
    for group in _hunks(changes):
        first = max(0, group[0][0] - _CONTEXT)
        last = min(len(lines), group[-1][1] + _CONTEXT)
        body, at, added = [], first, 0
        for start, stop, new in group:
            body += [f" {line}" for line in lines[at:start]]
            body += [f"-{line}" for line in lines[start:stop]] + [f"+{line}" for line in new]
            at, added = stop, added + len(new) - (stop - start)
        body += [f" {line}" for line in lines[at:last]]
        old_size = last - first
        out.append(f"@@ -{first + 1},{old_size} +{first + 1 + shift},{old_size + added} @@\n")
        out += [line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n" for line in body]
        shift += added
    return "".join(out)


type Change = tuple[int, int, list[str]]  # first line, line after the last, new lines


def _changed_lines(lines: Sequence[str], patches: Sequence[Patch]) -> list[Change]:
    changes: list[Change] = []
    waiting, at = list(reversed(patches)), 0
    number = 0
    while waiting and number < len(lines):
        first, start, end = number, at, at + len(lines[number])
        number, at = number + 1, end
        inside: list[Patch] = []
        while waiting and waiting[-1].start < end:
            inside.append(waiting.pop())
            while end < inside[-1].end:
                end += len(lines[number])
                number, at = number + 1, end
        if inside:
            text = "".join(lines[first:number])
            for p in reversed(inside):
                text = text[: p.start - start] + p.new + text[p.end - start:]
            changes.append((first, number, re.findall(r"[^\n]*\n|[^\n]+", text)))
    return changes


def _hunks(changes: Sequence[Change]) -> list[list[Change]]:
    groups = [[changes[0]]]
    for change in changes[1:]:
        if change[0] - groups[-1][-1][1] <= 2 * _CONTEXT:
            groups[-1].append(change)
        else:
            groups.append([change])
    return groups
