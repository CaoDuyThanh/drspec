"""`search --with-source N`: the bodies of the first N function rows, shaped as `source_get` gives its default answer (`source_view.shaped_body`).

A body is read from the live file, once per file, at the function's stored span. A file that changed since the last scan (queued as stale, or
drifted on disk) gives no body for its rows: the row says nothing it cannot back, and the note says why. A row with no stored span gets no body.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from drspec.core import source_view
from drspec.core.live_search import _read_lines
from drspec.core.staleness import drifted_file_paths
from drspec.db.queries import stale_file_paths_among

#: The most rows a search shows a body for (`--with-source` and `with_source`).
MAX_WITH_SOURCE = 5


def add_source(conn: Any, rows: list[dict[str, Any]], count: int, root: Path) -> Optional[str]:
    """Adds `source` (the shaped body text) and `source_lines` (the span shown) to the first `count` rows that have a stored span in a file
    that has not changed since the last scan. Returns a one-sentence note when some row's body was left out because its file changed or
    could not be read, else None."""
    shown = rows[:count]
    paths = sorted({row["file_path"] for row in shown})
    changed = (stale_file_paths_among(conn, paths) | drifted_file_paths(conn, paths, root)) if paths else set()
    lines_of: dict[str, Optional[list[str]]] = {}  # each file is read once
    left_out: set[str] = set()
    for row in shown:
        start, end = row.get("start_line"), row.get("end_line")
        if not start or not end:
            continue  # no stored span: no body
        path = row["file_path"]
        if path not in lines_of:
            lines_of[path] = None if path in changed else _readable(root / path)
        lines = lines_of[path]
        if lines is None or end > len(lines) or start < 1:
            left_out.add(path)
            continue
        row["source"], row["source_lines"] = source_view.shaped_body({"body": "\n".join(lines[start - 1 : end]), "start_line": start, "end_line": end})
    if not left_out:
        return None
    files = ", ".join(sorted(left_out))
    return f"No body is shown for the rows of {files}: the file changed since the last scan (run 'drspec scan')."


def _readable(path: Path) -> Optional[list[str]]:
    try:
        return _read_lines(path)
    except (OSError, UnicodeDecodeError):
        return None
