"""The accessibility checks. Each yields what it finds and changes nothing."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import soupsieve
from bs4 import NavigableString, Tag

from .css import attr, contrast, nearest_passing, to_hex
from .page import Page, clean

INTERACTIVE = soupsieve.compile(
    "a[href], button, input:not([type=hidden]), select, textarea, summary, iframe, audio[controls], video[controls], "
    "[tabindex]:not([tabindex^='-']), [contenteditable=true]"
)
ROLES = set("""
alert alertdialog application article banner blockquote button caption cell checkbox code columnheader combobox
complementary contentinfo definition deletion dialog directory document emphasis feed figure form generic grid
gridcell group heading img image insertion link list listbox listitem log main marquee math menu menubar
menuitem menuitemcheckbox menuitemradio meter navigation none note option paragraph presentation progressbar
radio radiogroup region row rowgroup rowheader scrollbar search searchbox separator slider spinbutton status
strong subscript suggestion superscript switch tab table tablist tabpanel term textbox time timer toolbar
tooltip tree treegrid treeitem
""".split())
VAGUE = {
    "click here", "here", "read more", "more", "learn more", "link", "this", "details", "more info", "info",
    "this page", "go",
}
PLACEHOLDER_ALT = {
    "image", "img", "photo", "picture", "graphic", "icon", "logo", "banner", "untitled", "placeholder", "alt",
    "alt text",
}
FILENAME = re.compile(r"\S+\.(png|jpe?g|gif|webp|svg|avif)|(img|dsc|image)[-_ ]?\d+", re.I)
NATIVE = {
    "a", "button", "input", "select", "textarea", "summary", "label", "option", "area", "body", "html", "details",
}
NO_CONTRAST = {"script", "style", "title", "option", "noscript", "template", "textarea"}
AUTOCOMPLETE = {"email": "email", "tel": "tel"}
NAME_HINTS = {
    "email": "email", "e-mail": "email", "phone": "tel", "telephone": "tel", "mobile": "tel", "fname": "given-name",
    "firstname": "given-name", "first-name": "given-name", "lastname": "family-name", "lname": "family-name",
    "last-name": "family-name", "surname": "family-name", "fullname": "name", "full-name": "name",
    "postcode": "postal-code", "zip": "postal-code", "zipcode": "postal-code",
}


@dataclass
class Hit:
    tag: Tag | None  # None for a problem with the whole page
    message: str
    review: bool = False  # True when a person must decide whether it is a failure
    data: dict[str, Any] = field(default_factory=dict)


Check = Callable[[Page], Iterator[Hit]]
CHECKS: dict[str, Check] = {}


@dataclass(frozen=True)
class Rule:
    """What a rule is about, for people who fix the page."""

    title: str
    wcag: str
    level: str
    severity: str
    people: list[str]
    impact: str
    fix: str


@lru_cache
def metadata() -> dict[str, Rule]:
    raw = json.loads((Path(__file__).parents[1] / "data" / "rules.json").read_text(encoding="utf-8"))
    return {name: Rule(**values) for name, values in raw["rules"].items()}


def rule(name: str) -> Callable[[Check], Check]:
    def register(fn: Check) -> Check:
        CHECKS[name] = fn
        return fn
    return register


def visible(page: Page, *args: Any, **kwargs: Any) -> list[Tag]:
    return [t for t in page.soup.find_all(*args, **kwargs) if not page.hidden(t)]


@rule("img-alt")
def img_alt(page: Page) -> Iterator[Hit]:
    for t in visible(page, "img"):
        if not t.has_attr("alt") and attr(t, "role") not in ("presentation", "none") and not page.name_of(t):
            yield Hit(t, f"No alt attribute on image {attr(t, 'src') or '(no src)'}")
    for t in visible(page, "input", type="image"):
        if not page.name_of(t):
            yield Hit(t, "Image button has no alt text")


@rule("img-alt-quality")
def img_alt_quality(page: Page) -> Iterator[Hit]:
    for t in visible(page, "img", alt=True):
        alt = clean(attr(t, "alt"))
        if FILENAME.fullmatch(alt) or alt.lower() in PLACEHOLDER_ALT:
            yield Hit(t, f'Alt text is "{alt}"', review=True)


@rule("html-lang")
def html_lang(page: Page) -> Iterator[Hit]:
    if not page.is_document:
        return
    html = page.soup.find("html")
    lang = clean(attr(html, "lang")) if html else ""
    if not lang:
        yield Hit(html, "The html element has no lang attribute")
    elif not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", lang):
        yield Hit(html, f'"{lang}" is not a valid language code')


@rule("page-title")
def page_title(page: Page) -> Iterator[Hit]:
    titles = [t for t in page.soup.find_all("title") if not t.find_parent("svg")]
    if page.is_document and not any(clean(t.get_text()) for t in titles):
        yield Hit(None, "The page has no title text")


@rule("heading-empty")
def heading_empty(page: Page) -> Iterator[Hit]:
    for t in visible(page, re.compile(r"^h[1-6]$")):
        if not page.name_of(t):
            yield Hit(t, f"The {t.name} has no text")


@rule("heading-order")
def heading_order(page: Page) -> Iterator[Hit]:
    previous = None
    for t in visible(page, re.compile(r"^h[1-6]$")):
        level = int(t.name[1])
        if previous and level > previous + 1:
            yield Hit(t, f"h{previous} is followed by h{level}", review=True)
        previous = level


@rule("main-landmark")
def main_landmark(page: Page) -> Iterator[Hit]:
    if page.is_document and not page.soup.find("main") and not page.soup.find(True, attrs={"role": "main"}):
        yield Hit(None, "No <main> element was found", review=True)


@rule("form-label")
def form_label(page: Page) -> Iterator[Hit]:
    for t in visible(page, ["input", "select", "textarea"]):
        if t.name == "input" and attr(t, "type").lower() in ("hidden", "submit", "reset", "button", "image"):
            continue
        if not page.name_of(t):
            hint = " A placeholder is not a label: it disappears while typing." if attr(t, "placeholder") else ""
            yield Hit(t, f"The {t.name} field has no label.{hint}")


@rule("button-name")
def button_name(page: Page) -> Iterator[Hit]:
    inputs = visible(page, "input", type=re.compile("^(submit|button|reset)$", re.I))
    others = visible(page, lambda t: t.name == "button" or attr(t, "role") == "button")
    for t in others + [t for t in inputs if attr(t, "role") != "button"]:
        if not page.name_of(t):
            yield Hit(t, "The button has no text or label")


@rule("link-name")
def link_name(page: Page) -> Iterator[Hit]:
    for t in visible(page, "a", href=True):
        if attr(t, "role") != "button" and not page.name_of(t):  # Such a link is reported as a button.
            yield Hit(t, f"The link to {attr(t, 'href')} has no text or label")


@rule("link-vague")
def link_vague(page: Page) -> Iterator[Hit]:
    for t in visible(page, "a", href=True):
        name = page.name_of(t)
        if name.lower().strip(" .…>»→") in VAGUE:
            yield Hit(t, f'Link text is "{name}"', review=True)


@rule("aria-reference")
def aria_reference(page: Page) -> Iterator[Hit]:
    for name in ("aria-labelledby", "aria-describedby", "aria-controls"):
        controls = name == "aria-controls"
        for t in visible(page, True, attrs={name: True}):
            missing = [i for i in attr(t, name).split() if page.by_id(i) is None]
            if missing and not (controls and attr(t, "aria-expanded") == "false"):  # It may be created on opening.
                message = f'{name} refers to id "{", ".join(missing)}", which is not on the page'
                yield Hit(t, message, review=controls)
    for t in visible(page, "label", attrs={"for": True}):
        if page.by_id(attr(t, "for")) is None:
            yield Hit(t, f'The label is for id "{attr(t, "for")}", which is not on the page')


@rule("aria-role")
def aria_role(page: Page) -> Iterator[Hit]:
    for t in page.soup.find_all(True, attrs={"role": True}):
        tokens = attr(t, "role").lower().split()
        if tokens and not any(r in ROLES or r.startswith(("doc-", "graphics-")) for r in tokens):
            yield Hit(t, f'role="{attr(t, "role")}" is not a valid role')


@rule("hidden-focusable")
def hidden_focusable(page: Page) -> Iterator[Hit]:
    seen = set()
    for box in page.soup.find_all(True, attrs={"aria-hidden": "true"}):
        for t in [box, *box.find_all(True)]:
            if id(t) in seen or not INTERACTIVE.match(t):
                continue
            if t.has_attr("disabled") or attr(t, "tabindex").startswith("-"):
                continue
            around = (t, *t.parents)
            if any(p.has_attr("hidden") or p.has_attr("inert") or page.styles.not_rendered(p) for p in around):
                continue
            seen.add(id(t))
            yield Hit(t, f"This {t.name} can take focus but is inside aria-hidden")


@rule("tabindex-positive")
def tabindex_positive(page: Page) -> Iterator[Hit]:
    for t in page.soup.find_all(True, attrs={"tabindex": re.compile(r"^\s*\+?[1-9]\d*\s*$")}):
        yield Hit(t, f"tabindex is {clean(attr(t, 'tabindex'))}")


@rule("click-only")
def click_only(page: Page) -> Iterator[Hit]:
    for t in visible(page, True, attrs={"onclick": True}):
        if t.name in NATIVE and (t.name != "a" or t.has_attr("href")):
            continue
        if t.has_attr("tabindex") and any(t.has_attr(k) for k in ("onkeydown", "onkeyup", "onkeypress")):
            continue
        if t.select_one("a[href], button, input"):  # It can be a shortcut for a real control.
            message = f"This {t.name} responds to a click. Check that the control inside it does the same thing"
            yield Hit(t, message, review=True)
        else:
            yield Hit(t, f"This {t.name} responds to a click but not to the keyboard")


@rule("zoom-blocked")
def zoom_blocked(page: Page) -> Iterator[Hit]:
    for t in page.soup.find_all("meta", attrs={"name": re.compile("^viewport$", re.I)}):
        content = attr(t, "content").lower().replace(" ", "")
        scale = re.search(r"maximum-scale=(\d{0,9}\.?\d{1,9})", content)
        if re.search(r"user-scalable=(no|0)", content) or (scale and float(scale[1]) < 2):
            yield Hit(t, f'The viewport is "{attr(t, "content")}"')


@rule("timed-refresh")
def timed_refresh(page: Page) -> Iterator[Hit]:
    for t in page.soup.find_all("meta", attrs={"http-equiv": re.compile("^refresh$", re.I)}):
        m = re.match(r"\s*(\d{1,9})(?!\d)", attr(t, "content"))
        if m and 0 < int(m[1]) < 72000:
            yield Hit(t, f"The page reloads or redirects after {m[1]} seconds")


@rule("contrast")
def low_contrast(page: Page) -> Iterator[Hit]:
    s = page.styles
    for t in page.soup.find_all(True):
        own = "".join(str(c) for c in t.children if type(c) is NavigableString)
        if t.name in NO_CONTRAST or not re.search(r"\w", own) or page.hidden(t):
            continue
        if t.find_parent(["head", "svg"]) or t.has_attr("disabled") or s.translucent(t):
            continue
        fg, bg = s.color(t), s.background(t)
        if fg is None or bg is None:
            continue
        size, bold = s.font(t)
        large = size is not None and (size >= (18.66 if bold else 24))
        ratio, need = contrast(fg, bg), 3.0 if large or size is None else 4.5
        if ratio < need:
            better = nearest_passing(fg, bg, need)
            yield Hit(
                t, f"Contrast is {int(ratio * 100) / 100}:1 ({to_hex(fg)} on {to_hex(bg)}); it needs {need:g}:1. "
                f"{to_hex(better)} would pass", data={"suggested": to_hex(better)},
            )


@rule("table-headers")
def table_headers(page: Page) -> Iterator[Hit]:
    for t in visible(page, "table"):
        headers = t.find("th") or t.find(True, attrs={"role": re.compile("header$")})
        if headers or attr(t, "role") in ("presentation", "none"):
            continue
        rows = t.find_all("tr")
        if len(rows) > 1 and max(len(r.find_all("td")) for r in rows) > 1:
            yield Hit(t, f"A table with {len(rows)} rows has no header cells", review=True)


@rule("frame-title")
def frame_title(page: Page) -> Iterator[Hit]:
    for t in visible(page, "iframe"):
        if not page.name_of(t):
            yield Hit(t, f"No title on the frame for {attr(t, 'src') or '(no src)'}")


@rule("video-captions")
def video_captions(page: Page) -> Iterator[Hit]:
    for t in visible(page, "video"):
        if not t.find("track", kind=re.compile("^captions$", re.I)) and not t.has_attr("muted"):
            yield Hit(t, "The video has no caption track", review=True)


@rule("autoplay-sound")
def autoplay_sound(page: Page) -> Iterator[Hit]:
    for t in page.soup.find_all(["audio", "video"], autoplay=True):
        if not t.has_attr("muted"):
            yield Hit(t, f"This {t.name} starts by itself with sound", review=True)


@rule("list-structure")
def list_structure(page: Page) -> Iterator[Hit]:
    for t in visible(page, "li"):
        parent = t.parent
        while parent and parent.name == "li":  # HTML lets authors leave </li> out, and the parser then nests them.
            parent = parent.parent
        if page.is_document and parent and parent.name not in ("ul", "ol", "menu") and attr(parent, "role") != "list":
            yield Hit(t, f"The list item is inside <{parent.name}>")


def _visible_focus(name: str, value: str) -> bool:
    if name.startswith(("outline", "border")):
        return not re.match(r"(0(px)?|none)\b", value)
    return name.startswith(("box-shadow", "background")) and not value.startswith(("none", "transparent"))


@rule("focus-hidden")
def focus_hidden(page: Page) -> Iterator[Hit]:
    rules = page.styles.rules
    replaced = any(":focus" in sel and any(_visible_focus(k, v) for k, v in d.items()) for _, sel, d in rules)
    if replaced:
        return
    for where, selector, decl in rules:
        for name in ("outline", "outline-style", "outline-width"):
            if re.match(r"(0(px)?|none)\b", decl.get(name, "")):
                yield Hit(None, f'"{selector}" in {where} removes the focus outline', review=True)
                break


@rule("autocomplete")
def autocomplete(page: Page) -> Iterator[Hit]:
    for t in visible(page, "input"):
        if t.has_attr("autocomplete") or (attr(t, "type").lower() or "text") not in ("text", "email", "tel"):
            continue
        key = (attr(t, "name") or attr(t, "id")).lower().replace("_", "-")
        token = AUTOCOMPLETE.get(attr(t, "type").lower()) or NAME_HINTS.get(key)
        if token:
            message = f'The field looks like it collects "{token}" but has no autocomplete value'
            yield Hit(t, message, review=True, data={"token": token})
