"""`--exclude-path` and `--no-tests` (`core/path_filter.py`): an answer loses the entries of the excluded files, its totals go down by what
was removed, and one line in `note` says so. In memory: plain answers as dicts, and an in-memory database for the graph's test classifier
(it needs no tables, only the predicate)."""

from __future__ import annotations

import duckdb
import pytest

from drspec.core.path_filter import excluded_by_pattern, filter_answer, tests_among

pytestmark = pytest.mark.unit


@pytest.fixture
def conn():
    connection = duckdb.connect(":memory:")
    yield connection
    connection.close()


def _search(**extra):
    data = {
        "pattern": "leafSet",
        "total_matches": 3,
        "total_hits": 4,
        "note": None,
        "matches": [
            {"function_id": "src/chain.cpp::leafSet#b3", "file_path": "src/chain.cpp"},
            {"function_id": "tests/chain_test.cpp::testLeaf#d9", "file_path": "tests/chain_test.cpp"},
            {"function_id": "gen/gen_test.cpp::g#aa", "file_path": "gen/gen_test.cpp"},
        ],
        "hits": [
            {"file_path": "src/chain.cpp", "line": 1, "text": "int leafSet(int v)"},
            {"file_path": "tests/chain_test.cpp", "line": 2, "text": "return leafSet(1);"},
            {"file_path": "tests/chain_test.cpp", "line": 3, "text": "return leafSet(2);"},
            {"file_path": "src/chain.cpp", "line": 4, "text": "return leafSet(3);"},
        ],
    }
    data.update(extra)
    return data


class TestPrefixAndGlob:
    def test_a_prefix_matches_the_start_of_the_path(self):
        assert excluded_by_pattern("tests/chain_test.cpp", ["tests/"])
        assert not excluded_by_pattern("src/tests/chain.cpp", ["tests/"])

    def test_a_pattern_with_a_star_or_a_question_mark_is_a_glob(self):
        assert excluded_by_pattern("src/chain_test.cpp", ["src/*_test.cpp"])
        assert excluded_by_pattern("src/a1.cpp", ["src/a?.cpp"])
        assert not excluded_by_pattern("src/a10.cpp", ["src/a?.cpp"])


class TestTheGraphsTestClassifier:
    def test_the_same_predicate_as_unused_decides_what_a_test_file_is(self, conn):
        assert tests_among(conn, ["tests/chain_test.cpp", "src/chain.cpp", "app/x.test.ts", "src/test_util.py"]) == {
            "tests/chain_test.cpp", "app/x.test.ts", "src/test_util.py",
        }

    def test_no_path_gives_no_test(self, conn):
        assert tests_among(conn, []) == set()


class TestAnAnswerLosesTheExcludedEntries:
    def test_no_option_changes_nothing(self, conn):
        answer = _search()
        assert filter_answer(conn, answer, [], False) is answer

    def test_no_tests_drops_the_test_matches_and_hits_and_counts_them(self, conn):
        data = filter_answer(conn, _search(), [], True)
        assert [m["file_path"] for m in data["matches"]] == ["src/chain.cpp", "gen/gen_test.cpp"]  # (`_test.cpp` is no test to the graph)
        assert [h["file_path"] for h in data["hits"]] == ["src/chain.cpp", "src/chain.cpp"]
        assert data["total_hits"] == 2  # 4 hits, 2 of them in tests/
        assert data["total_matches"] == 2  # 3 matches, 1 of them in a test file

    def test_an_exclude_path_drops_the_matching_files_only(self, conn):
        data = filter_answer(conn, _search(), ["gen/"], False)
        assert [m["file_path"] for m in data["matches"]] == ["src/chain.cpp", "tests/chain_test.cpp"]
        assert data["total_matches"] == 2 and data["total_hits"] == 4  # the hits are in no gen/ file

    def test_a_glob_exclusion_works_too(self, conn):
        data = filter_answer(conn, _search(), ["tests/*_test.cpp"], False)
        assert [h["file_path"] for h in data["hits"]] == ["src/chain.cpp", "src/chain.cpp"]

    def test_the_answer_says_what_was_left_out_in_one_line_and_keeps_it_as_a_key(self, conn):
        data = filter_answer(conn, _search(), [], True)
        assert data["excluded"] == {"patterns": [], "tests": True, "removed": 3}
        assert data["note"] == "Excluded: tests (3 removed)"

    def test_the_line_is_added_to_a_note_that_is_there(self, conn):
        data = filter_answer(conn, _search(note="Showing 1 of 3."), ["gen/"], False)
        assert data["note"] == "Showing 1 of 3. Excluded: gen/ (1 removed)"

    def test_an_exclusion_that_matches_nothing_is_not_an_error_and_adds_nothing(self, conn):
        data = filter_answer(conn, _search(), ["nowhere/"], False)
        assert "excluded" not in data and data["total_hits"] == 4 and data["note"] is None


class TestTheNestedAnswersOfRefsAndDeps:
    def test_refs_owners_lose_the_file_and_the_access_counts_follow(self, conn):
        answer = {
            "total_accesses": 3,
            "owners": [{
                "owner_class": "Ctx", "accesses": 3,
                "files": [
                    {"file_path": "src/a.cpp", "functions": [{"function_id": "src/a.cpp::f#1", "accesses": [{"line": 1}, {"line": 2}]}]},
                    {"file_path": "tests/t.cpp", "functions": [{"function_id": "tests/t.cpp::g#2", "accesses": [{"line": 9}]}]},
                ],
            }],
            "unresolved": {"count": 2, "files": [{"file_path": "tests/u.cpp", "accesses": 2, "functions": 1}]},
            "note": None,
        }
        data = filter_answer(conn, answer, [], True)
        assert [f["file_path"] for f in data["owners"][0]["files"]] == ["src/a.cpp"]
        assert data["total_accesses"] == 2
        assert data["unresolved"]["count"] == 0
        assert data["excluded"]["removed"] == 3

    def test_deps_callers_drop_test_callers_and_the_summary_follows(self, conn):
        answer = {
            "callers": [
                {"function_id": "src/chain.cpp::runLeaf#1", "file_path": "src/chain.cpp"},
                {"function_id": "tests/chain_test.cpp::testLeaf#2", "file_path": "tests/chain_test.cpp"},
            ],
            "callees": [],
            "summary": {"total_callers": 2, "total_callees": 0},
            "note": None,
        }
        data = filter_answer(conn, answer, [], True)
        assert [c["function_id"] for c in data["callers"]] == ["src/chain.cpp::runLeaf#1"]
        assert data["summary"] == {"total_callers": 1, "total_callees": 0}


# -- the limit is applied after the exclusion: one folder scanned in memory (four test files and one source file) --------------------------

LIMIT_FILES = {
    "lib/tests/t1.cpp": "int leafSet(int v);\nint testLeaf1() { return leafSet(1); }\n",
    "lib/tests/t2.cpp": "int leafSet(int v);\nint testLeaf2() { return leafSet(2); }\n",
    "lib/tests/t3.cpp": "int leafSet(int v);\nint testLeaf3() { return leafSet(3); }\n",
    "lib/tests/t4.cpp": "int leafSet(int v);\nint testLeaf4() { return leafSet(4); }\n",
    "src/a.cpp": "int leafSet(int v) { return v + 1; }\nint runA() { return leafSet(2); }\nint runB() { return leafSet(3); }\n",
    # a member read and written in a test file (first by path) and in a source file: `size` has four accesses, two of them in tests/
    "lib/tests/box_test.cpp": "struct Box { int size; };\nint testBox(Box& b) { b.size = 2; return b.size; }\n",
    "src/box.cpp": "struct Box { int size; };\nint grow(Box& b) { b.size += 1; return b.size; }\n",
}


@pytest.fixture(scope="module")
def limit_project(tmp_path_factory):
    import json as _json

    from typer.testing import CliRunner

    from drspec.cli.app import app
    from drspec.db import init_schema
    from tests.fakes import KeptDuckDB

    runner = CliRunner()
    with pytest.MonkeyPatch.context() as patch:
        folder = tmp_path_factory.mktemp("limit")
        KeptDuckDB().install(patch)
        (folder / "_drspec").mkdir()
        for name, text in LIMIT_FILES.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        connection = duckdb.connect(str(folder / "_drspec" / "contracts.db"))  # pattern-ok: duckdb-file kept in memory by `KeptDuckDB`
        init_schema(connection)
        connection.close()
        patch.chdir(folder)
        assert runner.invoke(app, ["--json", "scan", ".", "--full", "--code-only"]).exit_code == 0

        def data(*args):
            result = runner.invoke(app, ["--json", *args])
            assert result.exit_code == 0, result.output
            return _json.loads(result.output)["data"]

        yield data


class TestTheLimitIsAppliedAfterTheExclusionThroughMcp:
    """The MCP handlers (the tool functions of `mcp_server`, the same code the stdio server calls) with the same folder."""

    @staticmethod
    def _db():
        from pathlib import Path

        return Path.cwd() / "_drspec" / "contracts.db"

    def test_search_lines_with_limit_three_is_the_three_source_hits(self, limit_project):
        from drspec import mcp_server

        data, failed = mcp_server._tool_search(self._db(), {"pattern": "leafSet", "lines": True, "tests": False, "limit": 3})
        assert not failed
        assert [h["file_path"] for h in data["hits"]] == ["src/a.cpp"] * 3
        assert data["truncated"] is False and data["excluded"]["removed"] == 8

    def test_count_leaves_the_test_matches_out_and_says_how_many(self, limit_project):
        from drspec import mcp_server

        data, failed = mcp_server._tool_search(self._db(), {"pattern": "leafSet", "count": True, "tests": False})
        assert not failed and data["count"] == 3
        assert data["excluded"]["removed"] == 4 and data["note"].endswith("Excluded: tests (4 removed)")

    def test_refs_get_with_limit_one_shows_the_first_source_access_not_a_test_access(self, limit_project):
        from drspec import mcp_server

        without, _ = mcp_server._tool_refs_get(self._db(), {"symbol": "size", "limit": 1, "unresolved": "files"})
        with_flag, failed = mcp_server._tool_refs_get(self._db(), {"symbol": "size", "limit": 1, "unresolved": "files", "tests": False})
        assert not failed
        assert all(not owner_file["file_path"].startswith("lib/tests") for owner in with_flag["owners"] for owner_file in owner["files"])
        shown = [a for owner in with_flag["owners"] for f in owner["files"] for fn in f["functions"] for a in fn["accesses"]]
        assert len(shown) == 1 and with_flag["truncated"] is True and with_flag["total_accesses"] == 2
        assert with_flag["excluded"]["removed"] == 2 and without["total_accesses"] == 4


class TestTheLimitIsAppliedAfterTheExclusion:
    def test_search_lines_with_limit_three_shows_the_three_source_hits_and_counts_every_test_hit(self, limit_project):
        data = limit_project("search", "leafSet", "--lines", "--no-tests", "--limit", "3")
        assert [h["file_path"] for h in data["hits"]] == ["src/a.cpp"] * 3
        assert data["total_hits"] == 3 and data["truncated"] is False
        assert data["excluded"]["removed"] == 8  # four test files, two matches each (the declaration and the call)
        assert data["note"].endswith("Excluded: tests (8 removed)")

    def test_without_the_flag_the_same_limit_is_truncated(self, limit_project):
        data = limit_project("search", "leafSet", "--lines", "--limit", "3")
        assert data["truncated"] is True and "excluded" not in data

    def test_function_search_with_limit_three_lists_the_source_functions(self, limit_project):
        data = limit_project("search", "leafSet", "--no-tests", "--limit", "3")
        assert sorted(m["file_path"] for m in data["matches"]) == ["src/a.cpp"] * 3
        assert data["excluded"]["removed"] == 4 and data["total_matches"] == 3
