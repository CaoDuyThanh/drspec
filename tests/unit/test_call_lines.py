"""`deps get` says the line(s) where each caller calls the function it is reached through (`at`, `call_lines`), and where the target calls each
of its callees. The lines are found at query time in the file as it is now (`core/call_lines.py`): a file that changed since the scan gives
none. In memory: a kept DuckDB project with one small C++ folder, scanned once per test."""

from __future__ import annotations

import json

import duckdb
import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.core import call_lines
from drspec.core.dependency_info import get_dependency_info

pytestmark = pytest.mark.unit

runner = CliRunner()

# The repro: longCaller (lines 5-14) calls leafSet on lines 11 and 12; other (line 15) calls it once.
REPRO = """int leafSet(int v) { return v + 1; }



int longCaller(int v) {
  int x = v;
  x += 1;
  x += 2;
  x += 3;
  x += 4;
  int a = leafSet(v);
  int b = leafSet(v * 2);
  return x + a + b;
}
int other(int v) { return leafSet(v) * 2; }
"""

# manyCalls (lines 16-25) calls leafSet on lines 17 to 23: seven lines, so five are shown and two counted.
MANY = "int manyCalls(int v) {\n" + "".join(f"  leafSet({i});\n" for i in range(7)) + "  return 0;\n}\n"


@pytest.fixture
def project(kept_project):
    """The repro and the caller of seven calls, scanned once for the test (in the kept in-memory database)."""
    (kept_project / "src").mkdir()
    (kept_project / "src" / "chain.cpp").write_text(REPRO + MANY)
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    return kept_project


def _db(project):
    return project / "_drspec" / "contracts.db"


def _deps(project, name: str, direction: str, **arguments) -> dict:
    result, failed = mcp_server._tool_deps_get(_db(project), {"function_id": f"src/chain.cpp::{name}", "direction": direction, **arguments})
    assert not failed, result
    return result


def _by_name(entries) -> dict:
    return {entry["function_name"]: entry for entry in entries}


class TestTheCallersSayWhereTheyCallTheTarget:
    def test_each_caller_has_the_lines_of_its_calls_to_the_target(self, project):
        callers = _by_name(_deps(project, "leafSet", "callers")["callers"])
        assert callers["longCaller"]["call_lines"] == [11, 12] and callers["longCaller"]["at"] == "11, 12"
        assert callers["other"]["call_lines"] == [15] and callers["other"]["at"] == "15"

    def test_a_caller_with_more_than_five_lines_shows_five_and_counts_the_rest(self, project):
        many = _by_name(_deps(project, "leafSet", "callers")["callers"])["manyCalls"]
        assert many["call_lines"] == [17, 18, 19, 20, 21] and many["call_lines_more"] == 2
        assert many["at"] == "17, 18, 19, 20, 21 +2"

    def test_the_text_says_at_and_leaves_the_list_out(self, project):
        text = mcp_server._render_tool_result(_deps(project, "leafSet", "callers"), None)
        assert "At: 11, 12" in text and "At: 15" in text
        assert "call_lines" not in text


class TestTheCalleesSayWhereTheTargetCallsThem:
    def test_each_callee_has_the_lines_inside_the_target(self, project):
        callees = _by_name(_deps(project, "longCaller", "callees")["callees"])
        assert callees["leafSet"]["call_lines"] == [11, 12] and callees["leafSet"]["at"] == "11, 12"


class TestTheCompactFormHasAtInEveryRow:
    def test_the_compact_callers_table_has_at_as_a_column_and_the_lines_in_it(self, project):
        text = mcp_server._render_tool_result(_deps(project, "leafSet", "callers"), "compact")
        header = next(line for line in text.split("\n") if line.startswith("# callers"))
        assert text.startswith("~B\n") and "at" in header.split()
        assert "longCaller#" in text and "at=11,12" in text and "call_lines" not in text  # the compact cell has no space


class TestTheContext:
    def test_context_one_shows_the_line_before_and_after_each_call_line(self, project):
        longcaller = _by_name(_deps(project, "leafSet", "callers", context=1)["callers"])["longCaller"]
        assert longcaller["context"] == "10 x += 4; | 11 int a = leafSet(v); | 12 int b = leafSet(v * 2); | 13 return x + a + b;"

    def test_without_context_there_is_no_context_field(self, project):
        longcaller = _by_name(_deps(project, "leafSet", "callers")["callers"])["longCaller"]
        assert "context" not in longcaller


class TestAChangedFileGivesNoLine:
    def test_after_the_file_changed_since_the_scan_there_is_no_line_and_no_field(self, project):
        (project / "src" / "chain.cpp").write_text("// an edit after the scan\n" + REPRO + MANY)
        callers = _by_name(_deps(project, "leafSet", "callers")["callers"])
        assert "call_lines" not in callers["longCaller"] and "at" not in callers["longCaller"]


class TestTheFileIsReadOncePerCommand:
    def test_three_callers_in_one_file_read_it_once(self, project, monkeypatch):
        reads: list[str] = []
        real_read = call_lines._read_lines

        def counting_read(path):
            reads.append(str(path))
            return real_read(path)

        monkeypatch.setattr(call_lines, "_read_lines", counting_read)
        function_id = _deps(project, "leafSet", "both")["function_id"]  # (the reads of the call are counted below only)
        reads.clear()
        conn = duckdb.connect(str(_db(project)), read_only=True)
        try:
            get_dependency_info(conn, function_id, 1, root=project)
        finally:
            conn.close()
        assert len(reads) == 1 and reads[0].endswith("src/chain.cpp")


class TestWithoutARootThereAreNoLines:
    def test_the_dependency_info_without_a_root_has_no_call_fields(self, project):
        function_id = _deps(project, "leafSet", "both")["function_id"]
        conn = duckdb.connect(str(_db(project)), read_only=True)
        try:
            _callees, callers = get_dependency_info(conn, function_id, 1)
        finally:
            conn.close()
        assert callers and all("at" not in entry and "call_lines" not in entry for entry in callers)


def test_the_cli_json_has_the_numbers_as_a_list(project):
    result = runner.invoke(app, ["--json", "deps", "get", "src/chain.cpp::leafSet", "--direction", "callers"])
    assert result.exit_code == 0, result.output
    callers = _by_name(json.loads(result.output)["data"]["callers"])
    assert callers["longCaller"]["call_lines"] == [11, 12]
