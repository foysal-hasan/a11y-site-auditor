"""One HTML page: the parsed tree, exact positions in the source, and accessible names."""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import cached_property

from bs4 import BeautifulSoup, NavigableString, Tag

from .css import FIELDS, Styles, attr


class Page:
    def __init__(self, name: str, source: str, sheets: Mapping[str, str] | None = None):
        self.name, self.source, self.sheets = name, source, sheets or {}
        self.soup = BeautifulSoup(source, "html.parser")
        self._lines = [0, *(m.end() for m in re.finditer("\n", source))]
        # Templates and includes have no document of their own, so rules about whole pages do not apply.
        self.is_document = re.search(r"<!doctype|<html|<body", source, re.I) is not None
        self._hidden: dict[int, bool] = {}

    @cached_property
    def styles(self) -> Styles:
        return Styles(self.soup, self.name, self.sheets)

    @cached_property
    def _ids(self) -> dict[str, Tag]:
        found: dict[str, Tag] = {}
        for tag in self.soup.find_all(id=True):
            found.setdefault(attr(tag, "id"), tag)
        return found

    @cached_property
    def _starts(self) -> dict[int, Tag]:
        return {self.offset(tag): tag for tag in self.soup.find_all(True)}

    @cached_property
    def _labels(self) -> dict[str, list[Tag]]:
        found: dict[str, list[Tag]] = {}
        for label in self.soup.find_all("label", attrs={"for": True}):
            found.setdefault(attr(label, "for"), []).append(label)
        return found

    def offset(self, tag: Tag) -> int:
        return self._lines[(tag.sourceline or 1) - 1] + (tag.sourcepos or 0)

    def tag_at(self, start: int) -> Tag | None:
        return self._starts.get(start)

    def tag_source(self, tag: Tag) -> str:
        """The opening tag exactly as written."""
        start = self.offset(tag)
        return self.source[start: tag_end(self.source, start)]

    def by_id(self, name: str) -> Tag | None:
        return self._ids.get(name)

    def hidden(self, tag: Tag) -> bool:
        """Hidden from everyone, or from assistive technology."""
        chain, known = [], False
        for t in (tag, *tag.parents):
            if id(t) in self._hidden:
                known = self._hidden[id(t)]
                break
            chain.append(t)
        for t in reversed(chain):
            known = known or t.has_attr("hidden") or attr(t, "aria-hidden") == "true" or self.styles.not_rendered(t)
            self._hidden[id(t)] = known
        return known

    def text(self, tag: Tag) -> str:
        """What a screen reader takes from the content, with the alt text of images."""
        return clean(" ".join(self._parts(tag)))

    def _parts(self, node: Tag) -> list[str]:
        out: list[str] = []
        for child in node.children:
            if type(child) is NavigableString:
                out.append(str(child))
            elif isinstance(child, Tag) and child.name not in ("script", "style", "template"):
                if child.has_attr("hidden") or attr(child, "aria-hidden") == "true" or self.styles.not_rendered(child):
                    continue
                if label := attr(child, "aria-label"):
                    out.append(label)
                elif child.name in ("img", "area"):
                    out.append(attr(child, "alt" if child.has_attr("alt") else "title"))
                elif child.name == "svg":
                    title = child.find("title")
                    out.append(title.get_text() if title else "")
                else:
                    out += self._parts(child)
        return out

    def name_of(self, tag: Tag) -> str:
        """A simplified accessible name. The full calculation needs a browser."""
        parts = [self.by_id(i) for i in attr(tag, "aria-labelledby").split()]
        referred = clean(" ".join(self.text(p) or attr(p, "aria-label") for p in parts if p))
        return referred or clean(attr(tag, "aria-label")) or self._own_name(tag) or clean(attr(tag, "title"))

    def _own_name(self, tag: Tag) -> str:
        if tag.name not in FIELDS:
            return clean(attr(tag, "alt")) if tag.name in ("img", "area") else self.text(tag)
        kind = attr(tag, "type").lower() if tag.name == "input" else ""
        if kind in ("submit", "reset") and not tag.has_attr("value"):
            return kind.capitalize()
        if kind in ("submit", "reset", "button"):
            return clean(attr(tag, "value"))
        if kind == "image":
            return clean(attr(tag, "alt"))
        labels = list(self._labels.get(attr(tag, "id"), [])) if tag.has_attr("id") else []
        if around := tag.find_parent("label"):
            labels.append(around)
        return clean(" ".join(self.text(label) for label in labels))


def clean(text: str) -> str:
    return " ".join(text.split())


_TAG = re.compile(r"""<(?:"[^"]*"|'[^']*'|[^'">])*+>""")


def tag_end(source: str, start: int) -> int:
    """Just past the ">" that closes the tag at `start`. A ">" inside quotes does not close it."""
    m = _TAG.match(source, start)
    return m.end() if m else len(source)
