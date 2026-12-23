"""Output tidy, in the text and compact forms only (JSON keeps every key and the raw text):

- `search --lines`: a hit's line has no leading or trailing whitespace (its number says where it is); a context block loses only the
  indent its lines share, so they keep their indentation relative to each other.
- `deps get` for callers, in the MCP text: the partly-parsed caveat is printed on the first answer of the process and again only when the
  count of partly parsed files changes; the JSON keeps the caveat on every answer.
- the `search` tool description routes "who reads or writes a member" to `refs_get` and "who calls a function" to `deps_get`, in one sentence.

In memory: plain payloads, and a kept DuckDB project (one small C++ folder, scanned once) for the `deps get` calls; no process."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.cli.output import render_text, success_response, text_view
from drspec.core import partial

pytestmark = pytest.mark.unit

runner = CliRunner()
ROUTING = "Who reads or writes a member: refs_get; who calls a function: deps_get."


def _hit(text: str, line: int = 3) -> dict:
    return {"file_path": "a.cpp", "line": line, "text": text, "function_id": None}


def _search(hits=(), blocks=()) -> dict:
    data = {"pattern": "setParam", "semantic": False, "files_searched": 1, "total_hits": len(hits), "truncated": False}
    if hits:
        data["hits"] = list(hits)
    if blocks:
        data["blocks"] = list(blocks)
    return data


def _block(texts: list[str]) -> dict:
    context = [{"line": index + 1, "text": text} for index, text in enumerate(texts)]
    return {"file_path": "a.cpp", "start_line": 1, "end_line": len(texts), "matched_lines": [2], "functions": [], "context": context}


class TestSearchLinesInTheText:
    def test_a_hit_loses_its_indent_and_its_trailing_whitespace_in_the_text(self):
        payload = _search([_hit("            setParam(3);   ")])
        assert text_view(payload)["hits"][0]["text"] == "setParam(3);"
        assert "a.cpp:3:setParam(3);" in render_text(success_response(payload))

    def test_the_raw_text_is_kept_in_the_json(self):
        payload = _search([_hit("            setParam(3);   ")])
        assert payload["hits"][0]["text"] == "            setParam(3);   "  # the payload itself is not changed
        assert "            setParam(3);   " in mcp_server._render_tool_result(payload, "json")

    def test_a_block_keeps_its_indent_relative_to_its_own_lines(self):
        block = _block(["        if (x) {", "            y();", "        }"])
        assert [line["text"] for line in text_view(_search(blocks=[block]))["blocks"][0]["context"]] == ["if (x) {", "    y();", "}"]

    def test_blank_lines_are_empty_and_do_not_set_the_indent(self):
        block = _block(["        a", "", "          b"])
        assert [line["text"] for line in text_view(_search(blocks=[block]))["blocks"][0]["context"]] == ["a", "", "  b"]

    def test_a_block_with_no_common_indent_keeps_what_it_has(self):
        block = _block(["x", "  y"])
        assert [line["text"] for line in text_view(_search(blocks=[block]))["blocks"][0]["context"]] == ["x", "  y"]

    def test_the_compact_form_drops_the_indent_too(self):
        compact = mcp_server._render_tool_result(_search([_hit("            setParam(3);")]), "compact")
        assert "setParam(3);" in compact and "            setParam" not in compact


C_PROJECT = "int leaf(){return 1;}\nint top(){return leaf();}\n"


@pytest.fixture
def callers_project(kept_project, monkeypatch):
    """A scanned C++ folder with one caller, and a count of partly parsed files the test sets (the caveat's only input)."""
    (kept_project / "c.cpp").write_text(C_PROJECT)
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    count = {"value": 2}
    monkeypatch.setattr(partial, "partly_parsed_count", lambda conn: count["value"])
    monkeypatch.setattr(mcp_server, "_callers_note_shown", mcp_server._CallersNoteShown())  # a new MCP process
    return kept_project, count


def _callers(project, direction: str = "callers") -> dict:
    result, failed = mcp_server._tool_deps_get(project / "_drspec" / "contracts.db", {"function_id": "c.cpp::leaf", "direction": direction})
    assert not failed, result
    return result


class TestTheCallersCaveatInTheMcpText:
    def test_three_calls_caveat_none_then_caveat_after_the_count_changed(self, callers_project):
        project, count = callers_project

        first = mcp_server._render_tool_result(_callers(project), None)
        assert "2 file(s) in this project are partly parsed" in first

        second = mcp_server._render_tool_result(_callers(project), None)
        assert "partly parsed" not in second and "top" in second  # the caller is still listed

        count["value"] = 3
        third = mcp_server._render_tool_result(_callers(project), None)
        assert "3 file(s) in this project are partly parsed" in third

    def test_the_json_keeps_the_caveat_on_every_call(self, callers_project):
        project, _count = callers_project
        for _ in range(2):
            mcp_server._render_tool_result(_callers(project), None)  # the text: the caveat is shown once
            as_json = mcp_server._render_tool_result(_callers(project), "json")
            assert '"callers_note"' in as_json and '"partially_parsed_files": 2' in as_json

    def test_a_callees_answer_neither_shows_nor_uses_up_the_caveat(self, callers_project):
        project, _count = callers_project
        assert "partly parsed" in mcp_server._render_tool_result(_callers(project), None)
        callees = mcp_server._render_tool_result(_callers(project, "callees"), None)
        assert "partly parsed" not in callees
        assert "partly parsed" not in mcp_server._render_tool_result(_callers(project), None)  # same count: still not again

    def test_no_partly_parsed_file_starts_the_count_over(self, callers_project):
        project, count = callers_project
        assert "partly parsed" in mcp_server._render_tool_result(_callers(project), None)
        count["value"] = 0
        assert "partly parsed" not in mcp_server._render_tool_result(_callers(project), None)
        count["value"] = 2
        assert "2 file(s) in this project are partly parsed" in mcp_server._render_tool_result(_callers(project), None)


class TestTheSearchToolDescription:
    def test_one_sentence_routes_members_to_refs_get_and_callers_to_deps_get(self):
        description = next(tool for tool in mcp_server._TOOLS if tool["name"] == "search")["description"]
        assert ROUTING in description
        assert len(ROUTING) <= 140
