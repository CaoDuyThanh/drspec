"""`refs get` for Python: the accesses of a member name, read from the project's Python files at query time (nothing is stored: a Python
attribute access is everywhere, so the files are looked at only when a name is asked for). A file is parsed only when its text holds
`.NAME`. The owner is known for `self`/`cls` in a method whose class declares the name (in its body, or by a method's `self.NAME`
assignment in the same file); any other receiver is unresolved, with its text and the reason `receiver_untyped` (a `self` whose class does
not declare the name: `member_not_in_owner`). Bases are not read for Python (the scan does not keep them). A method call (`x.NAME(...)`) is
not an access. A file with a syntax error is left out, and named."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence

import duckdb

from drspec.core.scanner import Scanner
from drspec.db.queries import list_scanned_file_paths

UNRESOLVED_RECEIVER = "receiver_untyped"
UNRESOLVED_SELF = "member_not_in_owner"
MODULE_LEVEL = "(module level)"
#: The most file names an answer lists as not parsing.
MAX_LISTED_UNPARSED = 10


@dataclass
class PythonAccesses:
    """The Python accesses of one name, in the shapes of the `member_references` rows `refs get` already groups: `rows` (resolved: caller,
    owner class, kind, file, line, site, None) and `unresolved_rows` (caller, file, line, site, receiver, kind, None, reason). The counts
    say what was read, and what was not parsed."""

    rows: List[tuple] = field(default_factory=list)
    unresolved_rows: List[tuple] = field(default_factory=list)
    files_considered: int = 0
    files_without_name: int = 0
    files_parsed: int = 0
    files_unparsed: List[str] = field(default_factory=list)


def _functions_by_file(conn: duckdb.DuckDBPyConnection, paths: Sequence[str]) -> dict:
    """The indexed functions of each file: `(start_line, end_line, function_id)`, to name the function a line is in."""
    found: dict = {}
    for start in range(0, len(paths), 400):
        part = list(paths[start : start + 400])
        marks = ", ".join("?" for _ in part)
        for path, start_line, end_line, function_id in conn.execute(
            f"SELECT file_path, start_line, end_line, function_id FROM artifacts WHERE file_path IN ({marks})", part
        ).fetchall():
            found.setdefault(path, []).append((start_line or 0, end_line or start_line or 0, function_id))
    return found


def _caller(functions: list, path: str, line: int) -> str:
    """The id of the innermost indexed function that holds `line`, or the file's module level."""
    best = None
    for start, end, function_id in functions:
        if start <= line <= end and (best is None or (end - start) < (best[1] - best[0])):
            best = (start, end, function_id)
    return best[2] if best else f"{path}::{MODULE_LEVEL}"


def python_accesses(
    conn: duckdb.DuckDBPyConnection,
    root: Path,
    member: str,
    owner: Optional[str] = None,
    prefix: str = "",
    kinds: Optional[Sequence[str]] = None,
) -> PythonAccesses:
    """The Python accesses of `member` in the project at `root`, read now. `owner` keeps the resolved rows of that class (the unresolved
    ones are kept whatever the owner, as the C++ side does); `prefix` keeps the files whose path starts with it; `kinds` keeps the kinds."""
    from drspec.parsers.python_parser import PythonParser  # (the tree-sitter grammar is loaded only when a name is asked for)

    scanner = Scanner()
    paths = sorted(path for path in list_scanned_file_paths(conn) if scanner.detect_language(path) == "python")
    answer = PythonAccesses(files_considered=len(paths))
    needle = f".{member}".encode("utf8")
    parser = None
    parsed: List[tuple] = []  # (path, facts)
    for path in paths:
        if prefix and not path.startswith(prefix):
            continue
        try:
            data = (root / path).read_bytes()
        except OSError:
            answer.files_unparsed.append(path)
            continue
        if needle not in data:
            answer.files_without_name += 1
            continue
        if parser is None:
            parser = PythonParser()
        facts = parser.member_accesses(data.decode("utf8", "replace"), member)
        answer.files_parsed += 1
        if facts is None:
            answer.files_unparsed.append(path)
            continue
        parsed.append((path, facts))
    functions = _functions_by_file(conn, [path for path, _facts in parsed])
    for path, facts in parsed:
        # the classes that declare the member here: their bodies, and the classes whose methods assign `self.<member>`
        declares = set(facts.declared) | {a.self_class for a in facts.accesses if a.self_class and a.kind in ("write", "readwrite", "delete")}
        for access in facts.accesses:
            if kinds and access.kind not in kinds:
                continue
            caller = _caller(functions.get(path, []), path, access.line)
            site = f"{access.receiver}.{member}"
            if access.self_class is not None and access.self_class in declares:
                if owner is not None and not (access.self_class == owner or access.self_class.endswith("::" + owner)):
                    continue
                answer.rows.append((caller, access.self_class, access.kind, path, access.line, site, None))
            else:
                reason = UNRESOLVED_SELF if access.self_class is not None else UNRESOLVED_RECEIVER
                answer.unresolved_rows.append((caller, path, access.line, site, access.receiver, access.kind, None, reason))
    return answer


def unparsed_note(answer: PythonAccesses) -> Optional[str]:
    """One sentence for a Python file that does not parse: its accesses are not in the answer."""
    if not answer.files_unparsed:
        return None
    shown = ", ".join(sorted(answer.files_unparsed)[:MAX_LISTED_UNPARSED])
    more = len(answer.files_unparsed) - MAX_LISTED_UNPARSED
    listed = shown + (f" and {more} more" if more > 0 else "")
    return f"{len(answer.files_unparsed)} Python file(s) do not parse (a syntax error, or unreadable) and are left out: {listed}."
