"""`search --lines --by-function` (MCP `group_by: "function"`): one row per function that has a hit, with its hit count and its line numbers (the
first 20; the rest counted as `more_lines`), no hit text unless `--with-text`; a hit in no function is a row per file in `outside_functions`;
the limit counts the functions; the exclusions go before the limit; the combinations that make no sense are errors. The counting is checked
in memory, the command and the tool on a kept project."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.cli.output import render_text, success_response
from drspec.core import compact_format
from drspec.core.live_search import LINES_SHOWN, FunctionCounts

runner = CliRunner()

CHAIN = (
    "def leafSet():\n"  # 1
    "    return 1\n"  # 2
    "\n"  # 3
    "def longCaller(v):\n"  # 4
    "    a = leafSet()\n"  # 5
    "    a += leafSet()\n"  # 6
    "    return a\n"  # 7
    "\n"  # 8
    "def other(v):\n"  # 9
    "    return leafSet() + v\n"  # 10
)

HOT = "def hot(v):\n" + "".join("    a = heat(v)\n" for _ in range(45))  # 45 hits on lines 2 to 46


def _counts(pattern: str = "x", with_text: bool = False):
    return FunctionCounts(re.compile(re.escape(pattern)), with_text)


class TestTheCounts:
    def test_each_function_is_one_row_with_its_count_and_its_lines_in_order(self):
        counts = _counts("leafSet")
        counts.add("a.py", 1, "a.py::leafSet#1", "def leafSet():")
        counts.add("a.py", 5, "a.py::longCaller#2", "    a = leafSet()")
        counts.add("a.py", 6, "a.py::longCaller#2", "    a += leafSet()")
        counts.add("a.py", 10, "a.py::other#3", "    return leafSet() + v")
        functions, outside = counts.rows()
        assert [(row["function_id"], row["hits"], row["lines"]) for row in functions] == [
            ("a.py::leafSet#1", 1, [1]), ("a.py::longCaller#2", 2, [5, 6]), ("a.py::other#3", 1, [10]),
        ]
        assert outside == [] and counts.hits == 4
        assert all("more_lines" not in row and "text" not in row for row in functions)

    def test_a_function_with_more_than_twenty_hits_keeps_twenty_lines_and_counts_the_rest(self):
        counts = _counts("heat")
        for line in range(2, 47):  # 45 hits
            counts.add("a.py", line, "a.py::hot#1", "    a = heat(v)")
        (row,), _ = counts.rows()
        assert row["hits"] == 45 and row["lines"] == list(range(2, 2 + LINES_SHOWN)) and row["more_lines"] == 25

    def test_twenty_hits_are_all_kept_and_no_more_is_said(self):
        counts = _counts("heat")
        for line in range(1, 21):
            counts.add("a.py", line, "a.py::hot#1", "heat")
        (row,), _ = counts.rows()
        assert row["lines"] == list(range(1, 21)) and "more_lines" not in row

    def test_a_hit_in_no_function_is_a_row_per_file_with_its_kind(self):
        counts = _counts("x")
        counts.add("a.py", 1, None, "x = 1")
        counts.add("config/app.yaml", 3, None, "x: 1", kind="yaml")
        counts.add("config/app.yaml", 4, None, "x: 2", kind="yaml")
        functions, outside = counts.rows()
        assert functions == []
        assert outside == [
            {"file_path": "a.py", "hits": 1, "lines": [1]},
            {"file_path": "config/app.yaml", "hits": 2, "lines": [3, 4], "kind": "yaml"},
        ]

    def test_the_text_of_the_first_hit_is_kept_only_with_with_text(self):
        plain = _counts("f")
        plain.add("a.py", 3, "a.py::f#1", "    return f;")
        assert "text" not in plain.rows()[0][0]
        with_text = _counts("f", with_text=True)
        with_text.add("a.py", 3, "a.py::f#1", "    return f;")
        with_text.add("a.py", 4, "a.py::f#1", "    other line")
        assert with_text.rows()[0][0]["text"] == "    return f;"


class TestTheRowsInText:
    def test_the_text_groups_the_functions_under_their_file_with_the_count_and_the_lines(self):
        counts = _counts("leafSet")
        counts.add("a.py", 1, "a.py::leafSet#1", "def leafSet():")
        counts.add("a.py", 5, "a.py::longCaller#2", "    a = leafSet()")
        counts.add("a.py", 6, "a.py::longCaller#2", "    a += leafSet()")
        functions, outside = counts.rows()
        data = {"functions": functions, "outside_functions": outside, "total_functions": 2}
        text = render_text(success_response(data))
        assert "Functions:\n  a.py\n    leafSet#1  hits: 1  lines: 1\n    longCaller#2  hits: 2  lines: 5, 6" in text

    def test_a_function_with_more_hits_says_how_many_of_its_lines_are_shown(self):
        counts = _counts("heat")
        for line in range(2, 47):
            counts.add("a.py", line, "a.py::hot#1", "    a = heat(v)")
        functions, _ = counts.rows()
        text = render_text(success_response({"functions": functions}))
        assert f"hits: 45  lines: {', '.join(str(n) for n in range(2, 22))} (20 shown, +25)" in text

    def test_a_hit_in_no_function_is_named_with_its_file(self):
        counts = _counts("x")
        counts.add("a.py", 1, None, "x = 1")
        _, outside = counts.rows()
        assert "a.py (no function)  hits: 1  lines: 1" in render_text(success_response({"outside_functions": outside}))


class TestTheCommand:
    @pytest.fixture
    def chain(self, kept_project):
        Path("a.py").write_text(CHAIN)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        return kept_project

    def test_each_function_with_a_hit_is_one_row_with_its_hits(self, chain):
        data = json.loads(runner.invoke(app, ["--json", "search", "leafSet", "--lines", "--by-function"]).output)["data"]
        assert [(row["function_id"].split("::")[1].split("#")[0], row["hits"], row["lines"]) for row in data["functions"]] == [
            ("leafSet", 1, [1]), ("longCaller", 2, [5, 6]), ("other", 1, [10]),
        ]
        assert data["total_hits"] == 4 and data["truncated"] is False

    def test_the_text_says_the_count_and_the_lines_and_no_hit_text_unless_asked(self, chain):
        text = runner.invoke(app, ["search", "leafSet", "--lines", "--by-function"]).output
        assert "longCaller#" in text and "hits: 2  lines: 5, 6" in text
        assert "a = leafSet()" not in text and "return leafSet() + v" not in text
        with_text = runner.invoke(app, ["search", "leafSet", "--lines", "--by-function", "--with-text"]).output
        assert "a = leafSet()" in with_text and "return leafSet() + v" in with_text

    def test_a_function_with_more_than_twenty_hits_is_cut_in_json_text_and_compact(self, chain):
        Path("hot.py").write_text(HOT)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        row = json.loads(runner.invoke(app, ["--json", "search", "heat", "--lines", "--by-function"]).output)["data"]["functions"][0]
        assert row["hits"] == 45 and row["lines"] == list(range(2, 22)) and row["more_lines"] == 25
        text = runner.invoke(app, ["search", "heat", "--lines", "--by-function"]).output
        assert f"lines: {', '.join(str(n) for n in range(2, 22))} (20 shown, +25)" in text
        result = mcp_server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": {"pattern": "heat", "lines": True, "group_by": "function", "format": "compact"}}},
            chain / "_drspec" / "contracts.db",
        )["result"]
        assert "+25" in result["content"][0]["text"]  # (the compact form, or the text when that is shorter: this answer is text)

    def test_a_hit_in_no_function_is_a_row_per_file_in_outside_functions(self, chain):
        Path("consts.py").write_text("LEAF = leafSet\n")
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        data = json.loads(runner.invoke(app, ["--json", "search", "leafSet", "--lines", "--by-function"]).output)["data"]
        assert data["outside_functions"] == [{"file_path": "consts.py", "hits": 1, "lines": [1]}]
        assert "consts.py (no function)  hits: 1  lines: 1" in runner.invoke(app, ["search", "leafSet", "--lines", "--by-function"]).output

    def test_the_limit_counts_the_functions(self, chain):
        data = json.loads(runner.invoke(app, ["--json", "search", "leafSet", "--lines", "--by-function", "--limit", "2"]).output)["data"]
        assert len(data["functions"]) == 2 and data["truncated"] is True and data["total_functions"] == 3
        assert "showing the first 2" in data["note"]

    def test_the_exclusion_goes_before_the_limit(self, chain):
        # `aa_skip.py` sorts before `a.py`: were the exclusion applied after the limit, its function would take the one row
        Path("aa_skip.py").write_text("def skipped():\n    return leafSet()\n")
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        data = json.loads(runner.invoke(app, ["--json", "search", "leafSet", "--lines", "--by-function", "--limit", "1", "--exclude-path", "aa_skip.py"]).output)["data"]
        assert [row["function_id"].split("::")[0] for row in data["functions"]] == ["a.py"]
        assert data["functions"][0]["function_id"].split("::")[1].startswith("leafSet")

    @pytest.mark.parametrize("arguments, message", [
        (["--by-function"], "needs --lines"),
        (["--lines", "--by-function", "-C", "2"], "no hit text"),
        (["--lines", "--by-function", "-c"], "no hit text"),
        (["--lines", "--by-function", "--semantic"], "no hit text"),
        (["--lines", "--with-text"], "needs --by-function"),
    ])
    def test_the_combinations_that_make_no_sense_are_errors(self, chain, arguments, message):
        result = runner.invoke(app, ["search", "leafSet", *arguments])
        assert result.exit_code == 1 and message in result.output


class TestTheTool:
    @pytest.fixture
    def chain(self, kept_project):
        Path("a.py").write_text(CHAIN)
        assert runner.invoke(app, ["scan", "."]).exit_code == 0
        return kept_project / "_drspec" / "contracts.db"

    def _result(self, db_path, arguments):
        response = mcp_server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": arguments}}, db_path,
        )
        return response["result"]

    def test_group_by_function_gives_one_row_per_function_in_json_and_text(self, chain):
        data = json.loads(self._result(chain, {"pattern": "leafSet", "lines": True, "group_by": "function", "format": "json"})["content"][0]["text"])
        assert [row["hits"] for row in data["functions"]] == [1, 2, 1]
        text = self._result(chain, {"pattern": "leafSet", "lines": True, "group_by": "function", "format": "text"})["content"][0]["text"]
        assert "hits: 2  lines: 5, 6" in text

    def test_the_default_answer_carries_the_lines_of_each_function(self, chain):
        result = self._result(chain, {"pattern": "leafSet", "lines": True, "group_by": "function"})
        text = result["content"][0]["text"]  # (the compact form or the text, whichever is shorter: this small answer is text)
        assert result["isError"] is False and ("5,6" in text or "5, 6" in text)

    def test_with_text_adds_the_first_hit_line(self, chain):
        text = self._result(chain, {"pattern": "leafSet", "lines": True, "group_by": "function", "with_text": True, "format": "text"})["content"][0]["text"]
        assert "a = leafSet()" in text

    @pytest.mark.parametrize("arguments, message", [
        ({"group_by": "function"}, "needs lines: true"),
        ({"lines": True, "group_by": "file"}, "Unknown group_by"),
        ({"lines": True, "with_text": True}, "needs group_by: function"),
        ({"lines": True, "group_by": "function", "count": True}, "only apply to the default match-listing mode"),  # (the count check comes first)
        ({"lines": True, "group_by": "function", "context": 2}, "no hit text"),
    ])
    def test_the_combinations_are_refused(self, chain, arguments, message):
        result = self._result(chain, {"pattern": "leafSet", **arguments})
        assert result["isError"] is True and message in result["content"][0]["text"]

    def test_the_schema_has_group_by_and_with_text(self):
        properties = next(tool for tool in mcp_server._TOOLS if tool["name"] == "search")["inputSchema"]["properties"]
        assert properties["group_by"]["enum"] == ["function"] and properties["with_text"]["type"] == "boolean"


def test_the_compact_form_writes_the_lines_as_a_list_with_the_rest_after_them():
    counts = _counts("heat")
    for line in range(2, 47):
        counts.add("a.py", line, "a.py::hot#1", "    a = heat(v)")
    functions, _ = counts.rows()
    compact = compact_format.encode({"functions": functions})
    assert compact.startswith("~B") and f"hot#1\thits=45\tlines={','.join(str(n) for n in range(2, 22))},+25" in compact
