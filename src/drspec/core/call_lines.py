"""The line(s) where a function calls the one it is reached through, for `deps get` (`at`, `call_lines`, `context`).

The dependencies row keeps the call expression (`call_site`, several joined with "; "), not its line. The line is found at query time:
the caller's own span, read from its file as the file is now, holds the lines whose text contains a call expression of the row. Nothing is
stored, and no schema changes. A file that changed since the scan (the drift check `search --lines` uses) gives no lines, and so does a text
that is not found: the field is absent, never a guessed line. Each file is read once per command.

Callers: the lines are in the caller, for each function of the walk it calls (its `via`). Callees: only the target's own calls, since a
deeper callee's call line is in an intermediate function that may live in another file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

from drspec.core.live_search import _merge_windows, _read_lines
from drspec.core.staleness import drifted_file_paths
from drspec.db import get_artifact
from drspec.db.queries import stale_file_paths_among

#: How many call lines an entry shows; the rest are counted in `call_lines_more`.
CALL_LINES_LIMIT = 5
#: The separator of the call expressions one dependencies row holds.
SITE_SEPARATOR = "; "


class CallLines:
    """The call lines of one `deps get`: the drift check once for its files, each file read once, the call expression of each edge read once."""

    def __init__(self, conn: Any, root: Path, context: int = 0) -> None:
        self.conn = conn
        self.root = root
        self.context = context
        self._sources: dict[str, Optional[list[str]]] = {}
        self._stale: set[str] = set()

    def prepare(self, file_paths: Iterable[str]) -> None:
        """The drift check, once, for every file the answer may read."""
        paths = sorted(set(file_paths))
        if paths:
            self._stale = stale_file_paths_among(self.conn, paths) | drifted_file_paths(self.conn, paths, self.root)

    def source(self, file_path: str) -> Optional[list[str]]:
        """The file's lines as they are now, or None when it changed since the scan, is missing or is not text."""
        if file_path in self._stale:
            return None
        if file_path not in self._sources:
            try:
                self._sources[file_path] = _read_lines(self.root / file_path)
            except (OSError, UnicodeDecodeError):
                self._sources[file_path] = None
        return self._sources[file_path]

    def call_site(self, caller_id: str, callee_id: str) -> Optional[str]:
        row = self.conn.execute("SELECT call_site FROM dependencies WHERE caller_id = ? AND callee_id = ?", [caller_id, callee_id]).fetchone()
        return row[0] if row else None

    def lines_of(self, file_path: str, start: int, end: int, call_site: Optional[str]) -> list[int]:
        """The line numbers in `start`..`end` whose text contains one of the call expressions of `call_site`, in order."""
        pieces = [piece.strip() for piece in (call_site or "").split(SITE_SEPARATOR) if piece.strip()]
        source = self.source(file_path)
        if source is None or not pieces:
            return []
        return [number for number in range(max(1, start), min(end, len(source)) + 1) if any(piece in source[number - 1] for piece in pieces)]

    def context_text(self, file_path: str, numbers: list[int]) -> str:
        """The `context` lines around each line of `numbers` (as `search --lines` windows them, merged where they touch), one line each:
        `10 x += 4 | 11 int a = leafSet(v);`."""
        source = self.source(file_path)
        if not self.context or not numbers or source is None:
            return ""
        parts = []
        for start, end, _matched in _merge_windows([n - 1 for n in numbers], self.context, self.context, len(source) - 1):
            parts.extend(f"{index + 1} {source[index].strip()}" for index in range(start, end + 1))
        return " | ".join(parts)


def _record(entry: dict[str, Any], numbers: list[int], calls: CallLines, file_path: str) -> None:
    """Set the call fields of one entry: `call_lines` (JSON: the first numbers), `call_lines_more` (when more), `at` (the text: `11, 12`
    or `1, 2, 3, 4, 5 +2`) and `context` (when asked). Nothing is set when there is no line."""
    if not numbers:
        return
    shown = numbers[:CALL_LINES_LIMIT]
    more = len(numbers) - len(shown)
    entry["call_lines"] = shown
    if more:
        entry["call_lines_more"] = more
    entry["at"] = ", ".join(str(n) for n in shown) + (f" +{more}" if more else "")
    if calls.context:
        entry["context"] = calls.context_text(file_path, numbers)


def add_call_lines(
    conn: Any,
    root: Path,
    target: str,
    callees: list[dict[str, Any]],
    callers: list[dict[str, Any]],
    callee_parents: dict[str, set[str]],
    caller_parents: dict[str, set[str]],
    context: int = 0,
) -> None:
    """Add the call lines to the callers and callees of `target`. A caller's lines are in its own span, for each function of the walk it
    calls; a callee's lines are in the target's span, where the target calls it (the depth-1 callees only)."""
    calls = CallLines(conn, root, context)
    spans: dict[str, Any] = {}

    def span_of(function_id: str) -> Any:
        if function_id not in spans:
            spans[function_id] = get_artifact(conn, function_id)
        return spans[function_id]

    files = {entry["file_path"] for entry in callers if entry.get("file_path")}
    if span_of(target) is not None:
        files.add(span_of(target).file_path)
    calls.prepare(files)

    for entry in callers:
        if "start_line" not in entry or not entry.get("file_path"):
            continue
        numbers: set[int] = set()
        for parent in caller_parents.get(entry["function_id"], ()):
            site = calls.call_site(entry["function_id"], parent)
            numbers.update(calls.lines_of(entry["file_path"], entry["start_line"], entry["end_line"], site))
        _record(entry, sorted(numbers), calls, entry["file_path"])

    target_span = span_of(target)
    if target_span is None:
        return
    for entry in callees:
        if target not in callee_parents.get(entry["function_id"], ()):
            continue  # a deeper callee: its call is in an intermediate function, which may be in another file
        site = calls.call_site(target, entry["function_id"])
        numbers = calls.lines_of(target_span.file_path, target_span.start_line, target_span.end_line, site)
        _record(entry, numbers, calls, target_span.file_path)
