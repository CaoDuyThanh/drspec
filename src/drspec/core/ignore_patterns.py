"""`scan.ignore` as patterns: one match function, read by every path that reads the setting (the scan's listing, the worker's discovery,
the new-file notice, the live search's "not in the graph" check), so a file is never left out by one and offered by another.

The setting is a comma-separated list (so a pattern cannot contain a comma). Each entry:
- a plain name with no `/` (`generated`) matches a file or folder of that name at any depth, as .gitignore does;
- a plain entry with a `/` (`docs/archive`) is a folder (everything below it) or an exact file path, relative to the project;
- a glob (`*`, `?`, `[ab]`) with no `/` matches a name at any depth (`*.pb.cc`); with a `/` it is matched against the whole path, where
  `*` and `?` stay inside one segment, `**` crosses segments, `[ab]` is a set (`**/generated/**`);
- a trailing `/` means folders only (`build/`);
- a match on a folder leaves out every file below it; backslashes count as `/`; an empty entry is ignored.

Stdlib only. The compiled rules are cached per setting value (the setting is read on every pass).
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

GLOB_CHARACTERS = frozenset("*?[")
_CLASS_ESCAPES = {"[": "\\[", "&": "\\&", "~": "\\~", "|": "\\|"}


@dataclass(frozen=True)
class Entry:
    text: str  # the entry without its trailing `/`, with `/` separators
    folder_only: bool  # a trailing `/`
    anchored: bool  # it has a `/`: matched against the whole relative path, not a name
    pattern: Optional[re.Pattern]  # None for a plain entry (compared exactly)


def _translate(text: str) -> str:
    """A glob as a regular expression over relative paths: `**/` any folders, `**` anything, `*` and `?` within one segment, `[...]` a set."""
    out: list = []
    index = 0
    while index < len(text):
        if text.startswith("**", index):
            if text[index + 2 : index + 3] == "/":
                out.append("(?:.*/)?")
                index += 3
            else:
                out.append(".*")
                index += 2
            continue
        character = text[index]
        if character == "*":
            out.append("[^/]*")
        elif character == "?":
            out.append("[^/]")
        elif character == "[":
            start = index + 1
            if text[start : start + 1] in ("!", "^"):
                start += 1
            end = text.find("]", start + 1)
            if end != -1:
                body = text[index + 1 : end]
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                # `[`, `&`, `~`, `|` escaped inside a class: `[[]` would warn (FutureWarning) that it may be a nested set
                body = "".join(_CLASS_ESCAPES.get(character, character) for character in body.replace("\\", "\\\\"))
                out.append("[" + body + "]")
                index = end + 1
                continue
            out.append(re.escape(character))  # an unclosed `[` is a plain character
        else:
            out.append(re.escape(character))
        index += 1
    return "^" + "".join(out) + "$"


def normalize(path: str) -> str:
    """A project-relative path with `/` separators, no leading `./` or `/`, no trailing `/`."""
    text = str(path).replace("\\", "/").strip()
    if text.startswith("./"):
        text = text[2:]
    return text.strip("/")


def parse_entries(setting: Any) -> Tuple[Entry, ...]:
    """The entries of the setting's value (a comma-separated list), each parsed once. An entry that is not a valid pattern is skipped
    (it leaves out nothing); `bad_entries` names it."""
    entries = []
    for raw in str(setting or "").split(","):
        text = normalize(raw)
        folder_only = str(raw).strip().replace("\\", "/").endswith("/")
        if not text:
            continue
        glob = any(character in GLOB_CHARACTERS for character in text)
        try:
            pattern = re.compile(_translate(text)) if glob else None
        except re.error:
            continue
        entries.append(Entry(text, folder_only, "/" in text, pattern))
    return tuple(entries)


def bad_entries(setting: Any) -> List[str]:
    """One message per entry of the setting that is not a valid pattern, naming the entry (so one typo is said, not silently ignored)."""
    problems = []
    for raw in str(setting or "").split(","):
        text = normalize(raw)
        if not text or not any(character in GLOB_CHARACTERS for character in text):
            continue
        try:
            re.compile(_translate(text))
        except re.error as error:
            problems.append(f'scan.ignore entry "{raw.strip()}" is not a valid pattern ({error}): it leaves out nothing')
    return problems


def _matches(entry: Entry, prefix: str, name: str, folder: bool) -> bool:
    if entry.anchored:
        if entry.pattern is None:
            return prefix == entry.text
        # a folder also matches with its own `/`, so that `**/generated/**` takes the folder `generated` itself
        return bool(entry.pattern.match(prefix)) or (folder and bool(entry.pattern.match(prefix + "/")))
    if entry.pattern is None:
        return name == entry.text
    return bool(entry.pattern.match(name))


class Rules:
    """The `scan.ignore` entries of one setting value, with `ignored(path)` answering for one project-relative path."""

    def __init__(self, entries: Tuple[Entry, ...]) -> None:
        self.entries = entries

    def __bool__(self) -> bool:
        return bool(self.entries)

    def ignored(self, path: str) -> bool:
        """Whether `path` (a file's relative path) is left out: it, or a folder it is in, matches an entry."""
        parts = [part for part in normalize(path).split("/") if part]
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            name = parts[depth - 1]
            folder = depth < len(parts)
            for entry in self.entries:
                if entry.folder_only and not folder:
                    continue
                if _matches(entry, prefix, name, folder):
                    return True
        return False


@functools.lru_cache(maxsize=32)
def rules_for(setting: Optional[str]) -> Rules:
    """The rules of one value of `scan.ignore` (cached: the value is read on every pass, and changes rarely)."""
    return Rules(parse_entries(setting))


def ignored(path: str, setting: Optional[str]) -> bool:
    """Whether `path` is left out by the `scan.ignore` value `setting`. The one function every reader uses."""
    return rules_for(setting).ignored(path)
