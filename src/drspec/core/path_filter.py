"""Leaving paths out of an answer: `--exclude-path` (a prefix, or a glob when it has `*` or `?`) and `--no-tests` (the files the graph
already treats as tests: the classifier of `db/queries.py`, `_TEST_FILE_PATH_SQL`, applied to each file, not a second one here).

`filter_answer` drops every entry of an answer that names an excluded file (a dict with a `file_path`), anywhere in the answer, and
counts what it dropped. The counts the answer carries (`total_matches`, `total_hits`, `total_accesses`) go down by the same number, so
an answer whose list was not cut at its limit reads the same as one that never had those paths. A list cut at its limit is counted in
full only when the cut is not in play: the removed numbers are then what the shown list lost. A line in `note` says what was left out.
"""

from __future__ import annotations

import fnmatch
from typing import Any, Callable, Iterable, Optional

#: The keys of an answer whose totals drop by what is removed from its lists.


def _matches(path: str, pattern: str) -> bool:
    if "*" in pattern or "?" in pattern:
        return fnmatch.fnmatchcase(path, pattern)
    return path.startswith(pattern)


def excluded_by_pattern(path: str, patterns: Iterable[str]) -> bool:
    return any(_matches(path, pattern) for pattern in patterns)


def tests_among(conn: Any, paths: Iterable[str]) -> set[str]:
    """Which of `paths` the graph treats as test files (the same predicate as `only_test_callers` and `unused`)."""
    from drspec.db.queries import _TEST_FILE_PATH_SQL

    unique = sorted({path for path in paths if path})
    if not unique:
        return set()
    values = ", ".join("(?)" for _ in unique)
    rows = conn.execute(f"SELECT p FROM (VALUES {values}) AS t(p) WHERE {_TEST_FILE_PATH_SQL.format(col='p')}", unique).fetchall()
    return {row[0] for row in rows}


def _file_paths(answer: Any, found: list[str]) -> None:
    if isinstance(answer, dict):
        if isinstance(answer.get("file_path"), str):
            found.append(answer["file_path"])
        for value in answer.values():
            _file_paths(value, found)
    elif isinstance(answer, list):
        for item in answer:
            _file_paths(item, found)


def _units(item: dict) -> int:
    """How many accesses (or hits, or matches) an entry stands for: its `accesses` count or list, its `lines`, its functions' accesses,
    or 1 for a single hit, match or caller."""
    accesses = item.get("accesses")
    if isinstance(accesses, int):
        return accesses
    if isinstance(accesses, list):
        return len(accesses)
    if isinstance(item.get("lines"), list):
        return len(item["lines"])
    if isinstance(item.get("functions"), list):
        return sum(_units(function) for function in item["functions"] if isinstance(function, dict))
    return 1


def _drop(answer: Any, dropped: Callable[[str], bool], counter: list[int]) -> Any:
    if isinstance(answer, dict):
        path = answer.get("file_path")
        if isinstance(path, str) and dropped(path):
            counter[0] += _units(answer)
            return None
        return {key: _drop(value, dropped, counter) for key, value in answer.items()}
    if isinstance(answer, list):
        kept = [_drop(item, dropped, counter) for item in answer]
        return [item for item in kept if item is not None]
    return answer


#: Each total of an answer, and the top-level entry whose removals it loses (`total_accesses` counts the owners' accesses, the
#: unresolved block its own count, `summary` the callers and callees of `deps get`).
TOTALS = (
    ("total_matches", "matches"),
    ("total_hits", "hits"),
    ("total_hits", "blocks"),
    ("total_accesses", "owners"),
    ("total_count", "functions"),  # `unused`
)


def filter_answer(conn: Any, data: dict, patterns: Optional[list[str]] = None, no_tests: bool = False) -> dict:
    """`data` without the entries of excluded files. Nothing changes (and no key is added) when no pattern is given and `no_tests` is
    off, or when nothing is removed; otherwise `excluded` says what was left out (`{patterns, tests, removed}`) and `note` gets one line."""
    patterns = [pattern for pattern in (patterns or []) if pattern]
    if not patterns and not no_tests:
        return data
    paths: list[str] = []
    _file_paths(data, paths)
    tests = tests_among(conn, paths) if no_tests else set()

    def dropped(path: str) -> bool:
        return (no_tests and path in tests) or excluded_by_pattern(path, patterns)

    filtered: dict = {}
    removed_in: dict[str, int] = {}
    for key, value in data.items():
        counter = [0]
        filtered[key] = _drop(value, dropped, counter)
        removed_in[key] = counter[0]
    removed = sum(removed_in.values())
    if removed == 0:
        return filtered
    for total_key, source in TOTALS:
        if isinstance(filtered.get(total_key), int):
            filtered[total_key] = max(0, filtered[total_key] - removed_in.get(source, 0))
    block = filtered.get("unresolved")  # `refs get`: the unresolved block has its own count
    if isinstance(block, dict) and isinstance(block.get("count"), int):
        block["count"] = max(0, block["count"] - removed_in.get("unresolved", 0))
    summary = filtered.get("summary")  # `deps get`: the summary counts its callers and callees
    if isinstance(summary, dict):
        for key, summary_key in (("callers", "total_callers"), ("callees", "total_callees")):
            if isinstance(summary.get(summary_key), int):
                summary[summary_key] = max(0, summary[summary_key] - removed_in.get(key, 0))
    which = ([*patterns, "tests"] if no_tests else patterns)
    filtered["excluded"] = {"patterns": list(patterns), "tests": bool(no_tests), "removed": removed}
    line = f"Excluded: {', '.join(which)} ({removed} removed)"
    filtered["note"] = f"{filtered['note']} {line}" if filtered.get("note") else line
    return filtered


class Exclusion:
    """What an answer leaves out, decided file by file while the answer is read (before any `--limit` is applied): `patterns` and
    `no_tests`. Calling it with a file path says whether that file is left out; `removed` counts what a reader left out, and is
    reported by `finish_excluded`. The test answer of each file is looked up once."""

    def __init__(self, conn: Any, patterns: Optional[Iterable[str]] = None, no_tests: bool = False) -> None:
        self.conn = conn
        self.patterns = [pattern for pattern in (patterns or []) if pattern]
        self.no_tests = bool(no_tests)
        self.removed = 0
        self._cache: dict[str, bool] = {}

    @property
    def active(self) -> bool:
        return bool(self.patterns or self.no_tests)

    def __call__(self, path: str) -> bool:
        if not self.active:
            return False
        if path not in self._cache:
            value = excluded_by_pattern(path, self.patterns)
            if not value and self.no_tests and self.conn is not None:
                value = bool(tests_among(self.conn, [path]))
            self._cache[path] = value
        return self._cache[path]


def finish_excluded(data: dict, exclusion: Exclusion) -> dict:
    """`data` with `excluded` and the one line in `note` for what `exclusion` left out (`removed` counts every match it dropped, not
    only the ones shown). Nothing is added when nothing was left out."""
    if not exclusion.active or exclusion.removed == 0:
        return data
    which = [*exclusion.patterns, *(["tests"] if exclusion.no_tests else [])]
    data["excluded"] = {"patterns": list(exclusion.patterns), "tests": exclusion.no_tests, "removed": exclusion.removed}
    line = f"Excluded: {', '.join(which)} ({exclusion.removed} removed)"
    data["note"] = f"{data['note']} {line}" if data.get("note") else line
    return data
