"""Unpacks an upload. Files are read in memory and never written to disk, so a path in a zip cannot do harm.
Only HTML and CSS are read."""

from __future__ import annotations

import base64
import io
import re
import stat
import zipfile
import zlib
from collections.abc import Sequence
from typing import Any

from foundation.domain.errors import InvalidInput
from foundation.domain.files import decode_text

PAGES, STYLES = (".html", ".htm"), (".css",)
SKIPPED = {"node_modules", "vendor", "__pycache__", "__macosx"}
MAX_ENTRIES = 5_000
MAX_PAGES = 300
MAX_FILE = 1_000_000  # bytes, unpacked
MAX_STYLES = 3_000_000
MAX_TOTAL = 20_000_000
MAX_PROBLEMS = 100
NO_PAGES = "No HTML files were found. Upload .html files or a zip that contains them."


def pack(files: Sequence[tuple[str, bytes]]) -> bytes:
    """Any upload as one zip. Several files get the same checks as a zip that was uploaded."""
    if len(files) == 1 and files[0][0].lower().endswith(".zip"):
        return files[0][1]
    for name, _ in files:
        if not name.lower().endswith((*PAGES, *STYLES)):
            raise InvalidInput(f"“{name[:80]}” is not an HTML or CSS file. Upload those, or one zip.")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files:
            archive.writestr(re.split(r"[/\\]", name)[-1], data)
    return buffer.getvalue()


def unpack(encoded: str) -> dict[str, Any]:
    """Runs in a separate process: a zip can claim one size and have another."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded)))
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError) as e:
        raise InvalidInput("This zip file is damaged or is not a zip file.") from e
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise InvalidInput(f"This zip holds more than {MAX_ENTRIES:,} files. Pack only the HTML and CSS files.")
    unpacking = _Unpacking(archive)
    for entry in sorted(entries, key=lambda e: e.filename):
        unpacking.take(entry)
    return unpacking.result()


class _Unpacking:
    def __init__(self, archive: zipfile.ZipFile):
        self._archive = archive
        self._files: dict[str, str] = {}
        self._problems: list[str] = []
        self._pages = self._styles = self._total = self._pages_left_out = 0

    def take(self, entry: zipfile.ZipInfo) -> None:
        name = entry.filename.replace("\\", "/")
        folders = name.lower().split("/")[:-1]
        is_page = name.lower().endswith(PAGES)
        if not (is_page or name.lower().endswith(STYLES)) or SKIPPED & set(folders):
            return
        if name.split("/")[-1].startswith(".") or any(f.startswith(".") and f not in (".", "..") for f in folders):
            return
        if is_page and self._pages >= MAX_PAGES:
            self._pages_left_out += 1
            return
        reason = _refuse(entry, name) or ("two files have this name" if name in self._files else None)
        text, reason = (None, reason) if reason else self._read(entry)
        if text is None:
            self._problems.append(f"{_printable(name)} was not checked: {reason}.")
            return
        self._files[name] = text
        self._pages += is_page

    def _read(self, entry: zipfile.ZipInfo) -> tuple[str | None, str | None]:
        """The text, or the reason why there is none. The size in the zip's own list is not trusted."""
        try:
            with self._archive.open(entry) as f:
                data = f.read(MAX_FILE + 1)
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, OSError, ValueError):
            return None, "it is damaged"
        self._total += len(data)
        if self._total > MAX_TOTAL:
            raise InvalidInput(f"This upload unpacks to more than {MAX_TOTAL // 1_000_000} MB of pages.")
        if len(data) > MAX_FILE:
            return None, f"it is larger than {MAX_FILE // 1_000_000} MB"
        if entry.filename.lower().endswith(STYLES):
            self._styles += len(data)
            if self._styles > MAX_STYLES:
                return None, f"the stylesheets are larger than {MAX_STYLES // 1_000_000} MB together"
        try:
            text = decode_text(data)
        except InvalidInput:
            return None, "it is not UTF-8 text"
        if "\x00" in text:
            return None, "it is not text"
        if is_page(entry.filename) and not text.strip():
            return None, "it is empty"  # It would pass every check.
        return text, None

    def result(self) -> dict[str, Any]:
        if not self._pages and not self._problems:
            raise InvalidInput(NO_PAGES)
        if self._pages_left_out:
            self._problems.append(f"Only the first {MAX_PAGES} pages were checked. {self._pages_left_out} were not.")
        # The top folder often has the version in its name, which would make every finding look new.
        tops = {name.partition("/")[0] if "/" in name else "" for name in self._files}
        cut = len(tops.pop()) + 1 if len(tops) == 1 and "" not in tops else 0
        return {
            "files": {name[cut:]: text for name, text in self._files.items()},
            "problems": self._problems[:MAX_PROBLEMS],
        }


def _refuse(entry: zipfile.ZipInfo, name: str) -> str | None:
    if len(name) > 300 or not name.isprintable():
        return "its name is not usable"
    if name.startswith("/") or re.match(r"[A-Za-z]:", name) or {"..", ".", ""} & set(name.split("/")):
        return "its path is not safe"
    if stat.S_ISLNK(entry.external_attr >> 16):
        return "it is a link to another file"
    if entry.flag_bits & 0x1:
        return "it is protected with a password"
    # Other methods can unpack a small part to any size in one step.
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return "its compression is not supported"
    return None


def _printable(name: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in name[:120])


def is_page(name: str) -> bool:
    return name.lower().endswith(PAGES)
