"""Enough CSS to judge text contrast in simple pages. Anything uncertain is unknown (None), never a guess."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from functools import cache, lru_cache
from urllib.parse import unquote, urlsplit

import soupsieve
from bs4 import BeautifulSoup, Tag

NAMED = {
    "black": "000000", "white": "ffffff", "red": "ff0000", "green": "008000", "blue": "0000ff", "yellow": "ffff00",
    "orange": "ffa500", "purple": "800080", "gray": "808080", "grey": "808080", "silver": "c0c0c0",
    "maroon": "800000", "navy": "000080", "teal": "008080", "olive": "808000", "lime": "00ff00", "aqua": "00ffff",
    "cyan": "00ffff", "fuchsia": "ff00ff", "magenta": "ff00ff", "pink": "ffc0cb", "brown": "a52a2a",
    "gold": "ffd700", "tomato": "ff6347", "crimson": "dc143c", "coral": "ff7f50", "salmon": "fa8072",
    "lightgray": "d3d3d3", "lightgrey": "d3d3d3", "darkgray": "a9a9a9", "darkgrey": "a9a9a9", "dimgray": "696969",
    "dimgrey": "696969", "whitesmoke": "f5f5f5", "beige": "f5f5dc", "ivory": "fffff0", "lightblue": "add8e6",
    "skyblue": "87ceeb", "steelblue": "4682b4", "darkblue": "00008b", "darkgreen": "006400", "darkred": "8b0000",
    "indigo": "4b0082", "rebeccapurple": "663399",
}
HEADING_SIZE = {"h1": 32.0, "h2": 24.0, "h3": 18.72, "h4": 16.0, "h5": 13.28, "h6": 10.72}
BOLD = {"h1", "h2", "h3", "h4", "h5", "h6", "b", "strong", "th"}
FIELDS = ("input", "select", "textarea")
WANTED = {
    "color", "background", "background-color", "background-image", "font", "font-size", "font-weight", "display",
    "visibility", "opacity",
}
MAX_VALUE = 500  # characters; longer values are unknown, so that variables cannot grow without end
_NUMBER = r"\d{0,9}\.?\d{1,9}"
_RGB = re.compile(rf"rgba?\(\s*(\d{{1,4}})[\s,]+(\d{{1,4}})[\s,]+(\d{{1,4}})\s*(?:[,/]\s*({_NUMBER})(%?)\s*)?\)")
_FONT_SIZE = re.compile(rf"(?:^|\s)({_NUMBER}(?:px|rem|em|%|pt))(?=[\s/]|$)", re.I)
_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]{1,300})""", re.I)
_VARIABLE = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)")
_STATE = re.compile(
    r"::|:(hover|focus|active|visited|target|disabled|checked|before|after|focus-visible|focus-within|placeholder)"
)

_ID_OR_CLASS = re.compile(r"[#.](?:[\w-]|\\.)+")

type Color = tuple[int, int, int]
type Declarations = dict[str, str]
type Rank = tuple[bool, int, int, int, int, int]


def attr(tag: Tag, name: str) -> str:
    value = tag.get(name)
    return value if isinstance(value, str) else " ".join(value or [])


def parse_color(value: str) -> Color | str | None:
    """A colour, "transparent", or None when it cannot be decided."""
    text = value.strip().lower()
    if text in ("transparent", "none"):
        return "transparent"
    text = "#" + NAMED[text] if text in NAMED else text
    if m := re.fullmatch(r"#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", text):
        digits = m[1] if len(m[1]) > 4 else "".join(c * 2 for c in m[1])
        if len(digits) == 8 and digits[6:] != "ff":
            return "transparent" if digits[6:] == "00" else None
        return int(digits[:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)
    if m := _RGB.fullmatch(text):
        alpha = float(m[4]) / (100 if m[5] else 1) if m[4] else 1
        if alpha < 1:
            return "transparent" if alpha == 0 else None
        return min(255, int(m[1])), min(255, int(m[2])), min(255, int(m[3]))
    return None


def luminance(color: Color) -> float:
    r, g, b = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in (c / 255 for c in color)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: Color, b: Color) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def to_hex(color: Color) -> str:
    return "#{:02x}{:02x}{:02x}".format(*color)


def nearest_passing(text: Color, background: Color, target: float) -> Color:
    """Moves the text colour towards black or white in small steps. One of them always reaches 4.5:1."""
    for i in range(1, 101):
        for end in (0, 255):
            r, g, b = (round(t + (end - t) * i / 100) for t in text)
            if contrast((r, g, b), background) >= target:
                return r, g, b
    raise ValueError(f"No colour reaches {target}:1")


def split_outside(text: str, separator: str) -> Iterator[str]:
    """Splits where the separator is not inside brackets."""
    depth, start = 0, 0
    for i, c in enumerate(text):
        if c in "([":
            depth += 1
        elif c in ")]":
            depth = max(0, depth - 1)
        elif c == separator and not depth:
            yield text[start:i]
            start = i + 1
    yield text[start:]


def declarations(body: str) -> Declarations:
    result = {}
    for part in split_outside(body, ";"):
        name, _, value = part.partition(":")
        name, value = name.strip(), value.strip()
        if not value:
            continue
        value, important, _ = value.partition("!")
        value = value.strip() if len(value) <= MAX_VALUE else "unknown"
        result[name if name.startswith("--") else name.lower()] = value + (" !important" if important else "")
    return result


def _without_comments(css: str) -> str:
    parts, at = [], 0
    while (start := css.find("/*", at)) >= 0:
        parts.append(css[at:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(parts)
        at = end + 2
    return "".join([*parts, css[at:]])


@lru_cache(maxsize=64)
def parse_rules(css: str) -> list[tuple[str, Declarations]]:
    """Top-level rules only. @media, @supports and similar blocks depend on the device, so they are skipped."""
    css = _without_comments(css)
    rules, at = [], 0
    while (brace := css.find("{", at)) >= 0:
        selector = css[at:brace].rpartition(";")[2].strip()
        own, at = _block(css, brace + 1)
        if not selector.startswith("@"):
            rules.append((selector, declarations(own)))
    return rules


def _block(css: str, start: int) -> tuple[str, int]:
    """The declarations of a block without its nested rules, and where the block ends."""
    own, depth, at = [], 1, start
    for m in re.compile(r"[{}]").finditer(css, start):
        if depth == 1:
            text = css[at:m.start()]
            own.append(text if m[0] == "}" else text.rpartition(";")[0] + ";")
        depth += 1 if m[0] == "{" else -1
        at = m.end()
        if not depth:
            return "".join(own), at
    return "".join(own), len(css)


@cache
def _compiled(selector: str) -> soupsieve.SoupSieve | None:
    try:
        return soupsieve.compile(selector)
    except (soupsieve.SelectorSyntaxError, NotImplementedError, ValueError):
        return None


def _unescape(name: str) -> str:
    return re.sub(r"\\(.)", r"\1", name)


def _specificity(selector: str) -> tuple[int, int, int]:
    s = re.sub(r"\[[^\]]*\]", "[", selector)
    return (
        s.count("#"), len(re.findall(r"\.|\[|(?<!:):(?!:)", s)), len(re.findall(r"(?:^|[\s>+~])[a-zA-Z]", s))
    )


def _font(value: str, important: bool) -> Declarations:
    """The size and weight in the `font` shorthand. A size that it does not say is unknown."""
    if value.lower() in ("inherit", "unset"):
        size = weight = "inherit"
    else:
        found = _FONT_SIZE.search(value)
        size = found[1] if found else "unknown"
        before = value[: found.start()] if found else ""
        weight = "bold" if re.search(r"\b(?:bold|bolder|[7-9]\d\d|1000)\b", before, re.I) else "normal"
    mark = " !important" if important else ""
    return {"font-size": size + mark, "font-weight": weight + mark}


class Styles:
    """The styles of one page. `sheets` holds the text of every stylesheet of the site by its path."""

    def __init__(self, soup: BeautifulSoup, page: str, sheets: Mapping[str, str]):
        self.missing: list[str] = []
        self.rules = [
            (where, selector, found)
            for where, css in self._sources(soup, page, sheets) for selector, found in parse_rules(css)
        ]  # (page or stylesheet, selector, declarations)
        self._variables: dict[str, str] = {}
        for _, selector, found in self.rules:
            if selector in (":root", "html"):
                self._variables |= {k: v.removesuffix(" !important") for k, v in found.items() if k.startswith("--")}
        self._styles: dict[int, dict[str, tuple[Rank, str]]] = {}
        self._elements = soup.find_all(True)
        self._index: dict[str, list[Tag]] = {}
        self._names: dict[int, frozenset[str]] = {}  # ids and classes of an element and everything around it
        for tag in self._elements:
            names = {f"#{attr(tag, 'id')}", *(f".{c}" for c in attr(tag, "class").split())}
            for key in (tag.name, *names):
                self._index.setdefault(key, []).append(tag)
            self._names[id(tag)] = self._names.get(id(tag.parent), frozenset()) | names
        self._cascade()

    def _sources(self, soup: BeautifulSoup, page: str, sheets: Mapping[str, str]) -> Iterator[tuple[str, str]]:
        for path, css in self._linked(soup, page, sheets):
            self.missing += [m[1] for m in _IMPORT.finditer(_without_comments(css))] if "@import" in css else []
            yield path, css

    def _linked(self, soup: BeautifulSoup, page: str, sheets: Mapping[str, str]) -> Iterator[tuple[str, str]]:
        for tag in soup.find_all(["style", "link"]):
            if attr(tag, "media").strip().lower() not in ("", "all", "screen"):
                continue
            if tag.name == "style":
                yield page, tag.string or ""
                continue
            rel, href = attr(tag, "rel").lower().split(), attr(tag, "href")
            if "stylesheet" not in rel or "alternate" in rel or not href:
                continue
            path = local_path(href, page)
            if path is not None and path in sheets:
                yield path, sheets[path]
            else:
                self.missing.append(href)

    def _cascade(self) -> None:
        order = 0
        for _, selectors, found in self.rules:
            wanted = {k: v for k, v in found.items() if k in WANTED}
            if not wanted:
                continue
            for part in split_outside(selectors, ","):
                selector, order = part.strip(), order + 1
                if not selector or _STATE.search(selector):
                    continue
                for tag in self._matches(selector):
                    self._apply(tag, wanted, (0, *_specificity(selector), order))
        for tag in self._elements:
            if style := attr(tag, "style"):
                self._apply(tag, {k: v for k, v in declarations(style).items() if k in WANTED}, (1, 0, 0, 0, 0))

    def _matches(self, selector: str) -> Iterator[Tag]:
        """Skips selectors that name an id or class the page does not have, and compares the others only with
        elements that have the id, class or name at their end. Most rules of a large stylesheet end here."""
        candidates: list[Tag] = self._elements
        if not re.search(r"[(\[]", selector):
            names = {_unescape(name) for name in _ID_OR_CLASS.findall(selector)}
            if any(name not in self._index for name in names):
                return
            last = re.split(r"(?<!\\)[\s>+~]", selector)[-1]
            if key := _ID_OR_CLASS.search(last) or re.match(r"[a-zA-Z][\w-]*", last):
                name = _unescape(key[0])
                candidates = self._index.get(name if name[0] in "#." else name.lower(), [])
            if not re.search(r"[+~]", selector):  # Without these, every name belongs to the element or one around it.
                candidates = [t for t in candidates if names <= self._names[id(t)]]
        if candidates and (compiled := _compiled(selector)):
            yield from (t for t in candidates if compiled.match(t))

    def _apply(self, tag: Tag, found: Declarations, priority: tuple[int, int, int, int, int]) -> None:
        own = self._styles.setdefault(id(tag), {})
        for name, value in found.items():
            rank = (value.endswith(" !important"), *priority)
            if name == "font":
                self._apply(tag, _font(self._resolve(value.removesuffix(" !important")), rank[0]), priority)
                continue
            if name == "background":
                name = "background-color"
                own.pop("background-image", None)
            if name not in own or rank >= own[name][0]:
                own[name] = (rank, self._resolve(value.removesuffix(" !important")))

    def _resolve(self, value: str) -> str:
        for _ in range(5):
            if "var(" not in value or len(value) > MAX_VALUE:
                break
            value = _VARIABLE.sub(lambda m: self._variables.get(m[1], m[2] or "unknown"), value)
        return value if len(value) <= MAX_VALUE else "unknown"

    def get(self, tag: Tag, name: str) -> str | None:
        found = self._styles.get(id(tag), {}).get(name)
        return found[1] if found else None

    def not_rendered(self, tag: Tag) -> bool:
        return self.get(tag, "display") == "none" or self.get(tag, "visibility") == "hidden"

    def color(self, tag: Tag) -> Color | None:
        for t in (tag, *tag.parents):
            value = self.get(t, "color")
            if value and value.lower() not in ("inherit", "currentcolor"):
                color = parse_color(value)
                return color if isinstance(color, tuple) else None
            if value is None and t.name == "a" and t.has_attr("href"):
                return 0, 0, 238  # the browser's own link colour
            if value is None and t.name in ("button", *FIELDS):
                return 0, 0, 0
        return 0, 0, 0

    def background(self, tag: Tag) -> Color | None:
        for t in (tag, *tag.parents):
            if self.get(t, "background-image") not in (None, "none"):
                return None
            value = self.get(t, "background-color")
            if value:
                if re.search(r"url\(|gradient\(|unknown", value):
                    return None
                colors = [parse_color(token) for token in re.findall(r"rgba?\([^)]*\)|[^\s]+", value)]
                solid = next((c for c in colors if isinstance(c, tuple)), None)
                if solid:
                    return solid
                if not all(c == "transparent" for c in colors):
                    return None
            elif t.name == "button" or (t.name == "input" and attr(t, "type") in ("submit", "button", "reset")):
                return 239, 239, 239
            elif t.name in FIELDS:
                return 255, 255, 255
        return 255, 255, 255

    def font(self, tag: Tag) -> tuple[float | None, bool]:
        """The size in CSS pixels, or None when it is unknown, and whether the text is bold."""
        size: float | None = 16.0
        bold = False
        for t in reversed([tag, *tag.parents]):
            value = (self.get(t, "font-size") or "").lower()
            if m := re.fullmatch(rf"({_NUMBER})(px|rem|em|%|pt)", value):
                n, relative = float(m[1]), {"em": 1.0, "%": 0.01}
                if m[2] in relative:
                    size = None if size is None else n * relative[m[2]] * size
                else:
                    size = n * {"px": 1.0, "pt": 4 / 3, "rem": 16.0}[m[2]]
            elif value and value != "inherit":
                size = None
            elif not value:
                size = HEADING_SIZE.get(t.name, size)
            weight = self.get(t, "font-weight")
            if weight is None:
                bold = bold or t.name in BOLD
            elif weight != "inherit":
                bold = weight in ("bold", "bolder") or re.fullmatch(r"[7-9]\d\d|1000", weight) is not None
        return size, bold

    def translucent(self, tag: Tag) -> bool:
        return any(self.get(t, "opacity") not in (None, "1", "1.0", "100%") for t in (tag, *tag.parents))


def local_path(href: str, page: str) -> str | None:
    """The path inside the site that an address points to, or None if it points somewhere else."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        return None
    base = "" if parts.path.startswith("/") else posixpath.dirname(page)
    path = posixpath.normpath(posixpath.join(base, unquote(parts.path).lstrip("/")))
    return None if path.startswith("..") else path
