"""`search --with-source N` (MCP `with_source: N`): the bodies of the first N function rows, shaped as `source_get` gives its default answer
(the head and tail of a body longer than 60 lines, with the marker; the whole body otherwise). The text puts a body under its row, the
compact form writes it after its record (`body=N` lines), the JSON adds `source` and `source_lines`. A drifted file gives its rows no body,
and the note says so. The shaping is checked on synthetic functions; the command and the tool on a kept project."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.cli.output import render_text, success_response
from drspec.core import compact_format, source_view
from drspec.core.search_source import MAX_WITH_SOURCE, add_source

runner = CliRunner()


def _function(name: str, length: int, start: int) -> str:
    """A Python function of `length` lines at file line `start` (the file is written with blank lines before it)."""
    return "\n".join([f"def {name}(v):"] + [f"    v += step_{index}(v)" for index in range(length - 2)] + ["    return v"])


LONG = _function("big_work", 150, 1)  # lines 1 to 150
SHORT = _function("small_work", 20, 152)  # lines 152 to 171 (one blank line between)
PAIR = LONG + "\n\n" + SHORT + "\n"


class TestTheShapedBody:
    def _data(self, length: int, start: int = 6) -> dict:
        lines = [f"line {index}" for index in range(length)]
        return {"body": "\n".join(lines), "start_line": start, "end_line": start + length - 1}

    def test_a_body_within_the_cap_is_whole_and_unnumbered(self):
        text, shown = source_view.shaped_body(self._data(60))
        assert text == "\n".join(f"line {index}" for index in range(60)) and shown == "6-65"

    def test_a_longer_body_is_its_head_and_tail_numbered_as_in_the_file_with_the_marker(self):
        text, shown = source_view.shaped_body(self._data(152))
        lines = text.split("\n")
        assert shown == "6-35, 128-157"
        assert lines[0] == "6  line 0" and lines[29] == "35  line 29"
        assert lines[30] == '... 92 lines omitted (use around="<text>" context=N, lines="a-b", or full=true) ...'
        assert lines[31] == "128  line 122" and lines[-1] == "157  line 151" and len(lines) == 61


class TestTheCompactRecord:
    def test_a_row_with_a_body_is_followed_by_its_lines_and_counted(self):
        row = {"function_id": "a.py::f#1", "function_name": "f", "file_path": "a.py", "start_line": 1, "end_line": 3,
               "signature": "def f():", "possibly_stale": False, "status": "PENDING",
               "source": "1  def f():\nrecord-looking line\n3  return 1", "source_lines": "1-3"}
        text = compact_format.encode({"matches": [row]})
        assert "f#1" in text and "shown=1-3\tbody=3" in text
        lines = text.split("\n")
        at = next(index for index, line in enumerate(lines) if line.startswith("  f#1"))
        assert lines[at + 1 : at + 4] == ["1  def f():", "record-looking line", "3  return 1"]

    def test_a_row_without_a_body_has_no_body_cell(self):
        row = {"function_id": "a.py::g#2", "function_name": "g", "file_path": "a.py", "start_line": 1, "end_line": 2,
               "signature": "def g():", "possibly_stale": False, "status": "PENDING"}
        assert "body=" not in compact_format.encode({"matches": [row]})


class TestAddSource:
    @pytest.fixture
    def project(self, kept_project):
        Path("pair.py").write_text(PAIR)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        return kept_project

    @staticmethod
    def _rows() -> list:
        return [
            {"function_id": "pair.py::big_work#1", "file_path": "pair.py", "function_name": "big_work", "start_line": 1, "end_line": 150},
            {"function_id": "pair.py::small_work#2", "file_path": "pair.py", "function_name": "small_work", "start_line": 152, "end_line": 171},
        ]

    def test_the_first_rows_get_their_body_from_the_file_and_the_rest_get_none(self, project):
        conn = mcp_server._connect_readonly(project / "_drspec" / "contracts.db")
        rows = self._rows()
        assert add_source(conn, rows, 1, project) is None
        assert rows[0]["source_lines"] == "1-30, 121-150" and rows[0]["source"].split("\n")[0] == "1  def big_work(v):"
        assert "source" not in rows[1]

    def test_a_row_without_a_stored_span_gets_no_body(self, project):
        conn = mcp_server._connect_readonly(project / "_drspec" / "contracts.db")
        rows = [{"function_id": "pair.py::small_work#2", "file_path": "pair.py", "function_name": "small_work"}]
        assert add_source(conn, rows, 1, project) is None
        assert "source" not in rows[0]

    def test_a_changed_file_gives_no_body_and_a_note_that_says_so(self, project):
        conn = mcp_server._connect_readonly(project / "_drspec" / "contracts.db")
        Path("pair.py").write_text(PAIR + "\n\n# a line added since the scan\n")  # changed on disk, not scanned
        rows = self._rows()
        note = add_source(conn, rows, 2, project)
        assert all("source" not in row for row in rows)
        assert note == "No body is shown for the rows of pair.py: the file changed since the last scan (run 'drspec scan')."


class TestTheCommand:
    @pytest.fixture
    def pair(self, kept_project):
        Path("pair.py").write_text(PAIR)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        return kept_project

    def test_the_first_row_has_its_source_in_json_and_the_second_has_none(self, pair):
        rows = json.loads(runner.invoke(app, ["--json", "search", "work", "--with-source", "1"]).output)["data"]["matches"]
        assert rows[0]["source_lines"] == "1-30, 121-150" and rows[0]["source"].split("\n")[0] == "1  def big_work(v):"
        assert "source" not in rows[1]

    def test_the_text_puts_the_body_under_its_row_and_a_whole_body_unnumbered(self, pair):
        text = runner.invoke(app, ["search", "work", "--with-source", "2"]).output
        assert "Source (lines 1-30, 121-150):" in text and "        1  def big_work(v):" in text
        assert "Source (lines 152-171):" in text and "\n        def small_work(v):" in text  # whole: its lines as they are, unnumbered

    def test_the_limit_is_five_and_zero_is_off(self, pair):
        assert runner.invoke(app, ["search", "work", "--with-source", str(MAX_WITH_SOURCE + 1)]).exit_code == 1
        assert runner.invoke(app, ["search", "work", "--with-source", "-1"]).exit_code == 1
        rows = json.loads(runner.invoke(app, ["--json", "search", "work"]).output)["data"]["matches"]
        assert all("source" not in row for row in rows)

    @pytest.mark.parametrize("arguments", [
        ["--lines"], ["-c"], ["-l"], ["--semantic"], ["--lines", "--by-function"], ["--docs-only"], ["--undocumented"],
    ])
    def test_the_other_modes_refuse_it(self, pair, arguments):
        result = runner.invoke(app, ["search", "work", "--with-source", "1", *arguments])
        assert result.exit_code == 1 and "--with-source shows the bodies of function rows" in result.output

    def test_the_exclusion_goes_before_the_count(self, pair):
        # `aa_skip.py` sorts first: were the exclusion applied after the N rows, its function would take the first body
        Path("aa_skip.py").write_text("def work_skipped():\n    return 1\n")
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        rows = json.loads(runner.invoke(app, ["--json", "search", "work", "--with-source", "1", "--exclude-path", "aa_skip.py"]).output)["data"]["matches"]
        assert rows[0]["file_path"] == "pair.py" and rows[0]["source"].split("\n")[0] == "1  def big_work(v):"


class TestTheTool:
    @pytest.fixture
    def pair(self, kept_project):
        Path("pair.py").write_text(PAIR)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        return kept_project / "_drspec" / "contracts.db"

    def _call(self, db_path, arguments):
        response = mcp_server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": arguments}}, db_path,
        )
        return response["result"]

    def test_the_json_answer_carries_the_source_of_the_first_rows(self, pair):
        rows = json.loads(self._call(pair, {"pattern": "work", "with_source": 2, "format": "json"})["content"][0]["text"])["matches"]
        assert rows[0]["source_lines"] == "1-30, 121-150" and rows[1]["source_lines"] == "152-171"

    def test_the_compact_answer_has_the_body_after_the_record(self, pair):
        text = self._call(pair, {"pattern": "work", "with_source": 1, "format": "compact"})["content"][0]["text"]
        assert "shown=1-30, 121-150\tbody=61" in text and "1  def big_work(v):" in text

    @pytest.mark.parametrize("arguments, message", [
        ({"with_source": 6}, "a whole number from 0 to 5"),
        ({"with_source": True}, "a whole number from 0 to 5"),
        ({"with_source": 1, "lines": True}, "can't be combined with lines"),
        ({"with_source": 1, "count": True}, "can't be combined with lines, count"),
        ({"with_source": 1, "semantic": True}, "can't be combined"),
        ({"with_source": 1, "group_by": "function", "lines": True}, "can't be combined"),
    ])
    def test_the_combinations_are_refused(self, pair, arguments, message):
        result = self._call(pair, {"pattern": "work", **arguments})
        assert result["isError"] is True and message in result["content"][0]["text"]

    def test_the_schema_and_the_description_say_it_in_one_phrase(self):
        tool = next(tool for tool in mcp_server._TOOLS if tool["name"] == "search")
        assert tool["inputSchema"]["properties"]["with_source"]["maximum"] == 5
        assert "with_source: N returns the bodies of the first N hits (max 5)." in tool["description"]


def test_the_text_renderer_prints_nothing_for_a_row_without_a_body():
    text = render_text(success_response({"matches": [{"function_id": "a.py::f#1", "file_path": "a.py", "function_name": "f", "start_line": 1, "end_line": 2}]}))
    assert "Source" not in text
