"""The searches of `search` with `--exclude-path` / `--no-tests`, shared by the CLI and the MCP tool: each function here decides what is left
out of a match before any limit applies, and counts what it left out (`Exclusion.removed`, from `core/path_filter.py`). With nothing to
leave out, each one is the plain query of the database, as before.

- `function_matches`: the first `limit` functions that are left, and how many are left in all (the total of the answer).
- `count_matches`: how many functions are left (`--count`).
- `file_matches`: the files that have matches and are left (`--files-with-matches`).
- `semantic_matches`: the best `limit` functions that are left (`--semantic`): candidates are asked for, in growing numbers, until the
  limit is filled or the candidates end; the excluded ones among the candidates read are counted.
"""

from __future__ import annotations

from typing import Any, Optional


def function_matches(conn: Any, pattern: str, exclusion: Any, limit: int, **fetch: Any) -> tuple[list, Optional[int]]:
    from drspec.db.queries import count_search_artifacts, search_artifacts

    if not exclusion.active:
        return search_artifacts(conn, pattern, limit=limit, **fetch), None
    everything = search_artifacts(conn, pattern, limit=max(1, count_search_artifacts(conn, pattern, **fetch)), **fetch)
    left = [a for a in everything if not exclusion(a.file_path)]
    exclusion.removed += len(everything) - len(left)
    return left[:limit], len(left)


def count_matches(conn: Any, pattern: str, exclusion: Any, **fetch: Any) -> int:
    from drspec.db.queries import count_search_artifacts, search_artifacts

    if not exclusion.active:
        return count_search_artifacts(conn, pattern, **fetch)
    everything = search_artifacts(conn, pattern, limit=max(1, count_search_artifacts(conn, pattern, **fetch)), **fetch)
    left = [a for a in everything if not exclusion(a.file_path)]
    exclusion.removed += len(everything) - len(left)
    return len(left)


def file_matches(conn: Any, pattern: str, exclusion: Any, **fetch: Any) -> list[str]:
    from drspec.db.queries import list_search_file_paths

    paths = list_search_file_paths(conn, pattern, **fetch)
    if not exclusion.active:
        return paths
    left = [path for path in paths if not exclusion(path)]
    exclusion.removed += len(paths) - len(left)
    return left


def semantic_matches(conn: Any, embedding: Any, exclusion: Any, limit: int, **fetch: Any) -> list:
    from drspec.db.queries import search_artifacts_semantic

    if not exclusion.active:
        return search_artifacts_semantic(conn, embedding, limit=limit, **fetch)
    wanted = limit
    while True:
        candidates = search_artifacts_semantic(conn, embedding, limit=wanted, **fetch)
        left = [m for m in candidates if not exclusion(m.artifact.file_path)]
        if len(left) >= limit or len(candidates) < wanted:
            break
        wanted *= 2
    exclusion.removed += len(candidates) - len(left)
    return left[:limit]


def unused_candidates(conn: Any, path: Optional[str], exclusion: Any, limit: int) -> tuple[list, int]:
    """`unused` (the candidates of `deps unused`): the first `limit` that are left, and how many are left in all."""
    from drspec.db.queries import count_unused_artifacts, list_unused_artifacts

    if not exclusion.active:
        return list_unused_artifacts(conn, path_prefix=path, limit=limit), count_unused_artifacts(conn, path_prefix=path)
    everything = list_unused_artifacts(conn, path_prefix=path, limit=max(1, count_unused_artifacts(conn, path_prefix=path)))
    left = [a for a in everything if not exclusion(a.file_path)]
    exclusion.removed += len(everything) - len(left)
    return left[:limit], len(left)
