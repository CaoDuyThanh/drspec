"""The line span of a function row (`search`, `deps get`, `refs get`): JSON `start_line` and `end_line`, text `Lines: a-b`, compact `lines=a-b`.
A `source_get` record, a document section and a line hit keep what they had. The CLI and MCP checks run on one small C++ folder scanned
once in memory (`KeptDuckDB`); the rendering checks are plain dictionaries."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.cli.output import output_pretty, text_view
from drspec.core import compact_format

pytestmark = pytest.mark.unit

runner = CliRunner()

#: leaf is on line 2, middle on 3, top on 4, and touch runs over lines 5 to 8 (Holder is on line 1).
CPP = """struct Holder { int count; };
int leaf(int v) { return v + 1; }
int middle(int v) { return leaf(v) * 2; }
int top(int v) { return middle(v) + leaf(v); }
int touch(Holder& h) {
  h.count += 1;
  return h.count;
}
"""


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    from drspec.db import init_schema
    from tests.fakes import KeptDuckDB

    with pytest.MonkeyPatch.context() as patch:
        folder = tmp_path_factory.mktemp("span")
        KeptDuckDB().install(patch)
        (folder / "_drspec").mkdir()
        (folder / "calls.cpp").write_text(CPP)
        connection = duckdb.connect(str(folder / "_drspec" / "contracts.db"))  # pattern-ok: duckdb-file kept in memory by `KeptDuckDB`
        init_schema(connection)
        connection.close()
        patch.chdir(folder)
        assert runner.invoke(app, ["--json", "scan", ".", "--full", "--code-only"]).exit_code == 0
        yield folder


def _cli(*args: str) -> dict:
    result = runner.invoke(app, ["--json", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["data"]


def _mcp(db_path: Path, name: str, arguments: dict) -> dict:
    response = mcp_server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        db_path,
    )
    return response["result"]


class TestTheSearchRows:
    def test_each_function_row_has_its_first_and_last_line_in_json(self, project):
        rows = {row["function_name"]: row for row in _cli("search", "leaf")["matches"]}
        assert (rows["leaf"]["start_line"], rows["leaf"]["end_line"]) == (2, 2)

    def test_the_status_listing_rows_carry_the_span_too(self, project):
        rows = _cli("search", "--status", "PENDING")["matches"]
        assert rows and all(isinstance(row["start_line"], int) and isinstance(row["end_line"], int) for row in rows)

    def test_the_text_shows_the_span_as_one_line(self, project):
        text = runner.invoke(app, ["search", "touch"]).output
        assert "Lines: 5-8" in text and "Start Line" not in text and "End Line" not in text


class TestTheDepsEntries:
    def test_the_target_and_each_callee_carry_their_span(self, project):
        data = _cli("deps", "get", "calls.cpp::top", "--direction", "callees", "--depth", "2")
        assert (data["start_line"], data["end_line"]) == (4, 4)
        callees = {entry["function_name"]: entry for entry in data["callees"]}
        assert (callees["middle"]["start_line"], callees["middle"]["end_line"]) == (3, 3)
        assert (callees["leaf"]["start_line"], callees["leaf"]["end_line"]) == (2, 2)

    def test_each_caller_shows_its_span_in_the_text(self, project):
        text = runner.invoke(app, ["deps", "get", "calls.cpp::leaf", "--direction", "callers", "--depth", "2"]).output
        assert "Lines: 3-3" in text and "Lines: 4-4" in text


class TestTheRefsFunctions:
    def test_each_function_of_the_accesses_has_its_span_in_json(self, project):
        functions = [function for owner in _cli("refs", "get", "Holder::count")["owners"] for file in owner["files"] for function in file["functions"]]
        assert [(function["function_name"], function["start_line"], function["end_line"]) for function in functions] == [("touch", 5, 8)]

    def test_the_text_shows_the_span_of_each_function(self, project):
        assert "Lines: 5-8" in runner.invoke(app, ["refs", "get", "Holder::count"]).output


class TestTheCompactForms:
    def test_a_search_row_is_one_lines_field_and_the_form_is_not_json(self, project):
        compact = compact_format.encode(text_view(_cli("search", "leaf")))
        assert compact.startswith("~B") and "lines=2-2" in compact and "start_line" not in compact

    def test_the_owner_table_keeps_its_table_form_with_the_span_of_each_function(self, project):
        compact = compact_format.encode(text_view(_cli("refs", "get", "Holder::count")))
        assert compact.startswith("~B") and "& owners" in compact and "lines=5-8" in compact and "~J" not in compact

    def test_the_default_mcp_answer_carries_the_span_too(self, project):
        db_path = project / "_drspec" / "contracts.db"
        text = _mcp(db_path, "deps_get", {"function_id": "calls.cpp::top", "direction": "callees"})["content"][0]["text"]
        assert text.startswith("~B")
        assert "lines: 4-4" in text  # the target: a top-level field, written as the other top-level fields are (`status: PENDING`)
        assert "lines=2-2" in text  # a callee: one record field


class TestWhichRecordsGetASpan:
    def test_a_function_row_loses_its_two_numbers_and_gains_one_field_in_its_place(self):
        view = text_view({"function_id": "a.py::f#00000001", "start_line": 10, "end_line": 20, "function_name": "f"})
        assert list(view) == ["function_id", "lines", "function_name"] and view["lines"] == "10-20"

    def test_a_record_with_its_body_keeps_its_numbers(self):
        record = {"function_id": "a.py::f#00000001", "start_line": 10, "end_line": 20, "body": "def f():"}
        assert text_view(record) == record

    def test_a_document_section_keeps_its_numbers(self):
        section = {"section_id": "docs/a.md#intro", "start_line": 1, "end_line": 9, "title": "Intro"}
        assert text_view(section) == section

    def test_the_rows_of_a_list_are_converted_wherever_the_list_is(self):
        payload = {"matches": [{"function_id": "a.py::f#00000001", "start_line": 1, "end_line": 2}], "total": 1}
        assert text_view(payload)["matches"] == [{"function_id": "a.py::f#00000001", "lines": "1-2"}]

    def test_the_text_renderer_prints_the_span_as_lines(self, capsys):
        output_pretty({"success": True, "data": {"function_id": "a.py::f#00000001", "start_line": 99, "end_line": 610}})
        assert "Lines: 99-610" in capsys.readouterr().out
